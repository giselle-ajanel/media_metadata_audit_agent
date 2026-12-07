"""AWS Lambda entry point: nightly audits, the issue list, and the append-only decision log.

Ways in:
- EventBridge Scheduler (nightly), or `python cloud/client.py audit` for a run now: run the
  rules, have the agent investigate the next AUDIT_BATCH_SIZE issues it hasn't seen yet,
  store each proposal in DynamoDB, and write a run report to S3.
- GET  /issues     (public, read-only): the agent's proposals, optionally ?status=escalated.
- POST /decisions  (IAM-signed): record a reviewer's decision in the audit log.

The agent still never writes data. Only a human decision reaches the audit log, and the
function's IAM role can add audit entries but never change or delete them.
"""
import json
import os
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import agent
import rules
import tools

DATA_FILES = ["system_a_bands.csv", "system_a_memberships.csv", "system_a_provenance.csv",
              "system_b_bands.csv", "system_b_memberships.csv"]
TMP_DATA = Path("/tmp/data")
DECISIONS = {"approved", "edited", "rejected"}
SAFETY_MARGIN_MS = 120_000  # don't start an issue with less than 2 minutes left
ISSUE_FIELDS = ["issue_id", "type", "entity", "field", "value_a", "value_b", "classification",
                "proposed_fix", "confidence", "status", "route_reason", "reasoning", "evidence", "model"]

_cache: dict = {}


# ---------- AWS clients (created lazily so tests need no AWS) ----------

def _aws():
    if "aws" not in _cache:
        import boto3
        dynamodb = boto3.resource("dynamodb")
        _cache["aws"] = {
            "s3": boto3.client("s3"),
            "proposals": dynamodb.Table(os.environ["PROPOSALS_TABLE"]),
            "audit": dynamodb.Table(os.environ["AUDIT_TABLE"]),
            "ssm": boto3.client("ssm"),
        }
    return _cache["aws"]


def _gemini():
    if "gemini" not in _cache:
        from google import genai
        key = _aws()["ssm"].get_parameter(Name=os.environ["GEMINI_KEY_PARAM"],
                                          WithDecryption=True)["Parameter"]["Value"]
        # A hung request fails after 60s (and gets agent.py's one retry) instead of eating the run.
        _cache["gemini"] = genai.Client(api_key=key, http_options={"timeout": 60_000})
    return _cache["gemini"]


# ---------- helpers ----------

def to_dynamo(item: dict) -> dict:
    """DynamoDB stores numbers as Decimal, not float."""
    return json.loads(json.dumps(item, default=str), parse_float=Decimal)


def from_dynamo(item: dict) -> dict:
    return json.loads(json.dumps(item, default=lambda d: float(d) if isinstance(d, Decimal) else str(d)))


def scan_all(table, **kwargs) -> list[dict]:
    items, resp = [], table.scan(**kwargs)
    items += resp["Items"]
    while "LastEvaluatedKey" in resp:
        resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"], **kwargs)
        items += resp["Items"]
    return items


def response(status: int, body) -> dict:
    return {"statusCode": status, "headers": {"content-type": "application/json"},
            "body": json.dumps(body, default=str)}


# ---------- nightly audit ----------

def run_audit(s3, proposals, client, bucket: str, batch: int, time_left_ms=lambda: 900_000) -> dict:
    TMP_DATA.mkdir(parents=True, exist_ok=True)
    for name in DATA_FILES:
        s3.download_file(bucket, f"data/{name}", str(TMP_DATA / name))
    tools.use_data(TMP_DATA)
    candidates = rules.run(TMP_DATA)

    done = {item["issue_id"] for item in scan_all(proposals, ProjectionExpression="issue_id")}
    todo = [c for c in candidates if c["issue_id"] not in done][:batch]
    graph = agent.build_graph(client)
    print(f"{len(candidates)} candidates, {len(done)} already investigated, {len(todo)} to do now")

    investigated, stopped = [], None
    for candidate in todo:
        if time_left_ms() < SAFETY_MARGIN_MS:
            stopped = "out of time; the next run picks up here"
            break
        try:
            result = agent.investigate_candidate(graph, candidate)
        except agent.QuotaExhausted:
            stopped = "Gemini daily quota used up; the next run picks up here"
            break
        result["model"] = agent.config.GEMINI_MODEL
        result["investigated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        proposals.put_item(Item=to_dynamo(result))
        investigated.append(result)
        print(f"{candidate['issue_id']} {result['classification']} -> {result['proposed_fix']} "
              f"({result['confidence']:.2f}, {result['status']})")

    run_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    report = {
        "run_at": run_at,
        "candidates_found_by_rules": len(candidates),
        "investigated_this_run": len(investigated),
        "investigated_total": len(done) + len(investigated),
        "remaining": len(candidates) - len(done) - len(investigated),
        "status_this_run": dict(Counter(r["status"] for r in investigated)),
        "issues_this_run": [{k: r.get(k) for k in ("issue_id", "entity", "field", "classification",
                                                     "proposed_fix", "confidence", "status")}
                            for r in investigated],
        "stopped_early": stopped,
    }
    body = json.dumps(report, indent=2, default=str).encode()
    for key in (f"reports/{run_at}.json", "reports/latest.json"):
        s3.put_object(Bucket=bucket, Key=key, Body=body, ContentType="application/json")
    return report


# ---------- API ----------

def list_issues(proposals, status: str | None = None) -> list[dict]:
    items = [from_dynamo(i) for i in scan_all(proposals)]
    if status:
        items = [i for i in items if i.get("status") == status]
    return sorted(({k: i.get(k) for k in ISSUE_FIELDS} for i in items), key=lambda i: i["issue_id"])


def record_decision(proposals, audit, body: dict, reviewer: str) -> tuple[int, dict]:
    """Append one reviewer decision. The agent's proposal is read from DynamoDB, never from the request."""
    issue_id, decision = body.get("issue_id"), body.get("decision")
    value, note = str(body.get("value", "")).strip(), str(body.get("note", ""))[:1000]
    if not issue_id or decision not in DECISIONS:
        return 400, {"error": f"need issue_id and decision in {sorted(DECISIONS)}"}
    proposal = proposals.get_item(Key={"issue_id": issue_id}).get("Item")
    if proposal is None:
        return 404, {"error": f"no agent proposal for {issue_id}"}
    proposal = from_dynamo(proposal)
    if decision == "edited" and not value:
        return 400, {"error": "an edited decision needs the corrected value"}
    if decision == "approved":
        value = proposal["proposed_fix"]
    if decision in ("approved", "edited") and rules.fix_violates_policy(proposal["field"], value):
        return 400, {"error": f"'{value}' breaks the {proposal['field']} policy"}

    entry = {
        "issue_id": issue_id,
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "decision": decision,
        "value_before": proposal["value_b"],
        "value_after": value if decision != "rejected" else proposal["value_b"],
        "agent_proposal": {"classification": proposal["classification"],
                           "proposed_fix": proposal["proposed_fix"]},
        "confidence": proposal["confidence"],
        "reviewer": reviewer,
        "reviewer_note": note,
    }
    # Never overwrite an entry, even one written in the same millisecond.
    audit.put_item(Item=to_dynamo(entry),
                   ConditionExpression="attribute_not_exists(issue_id) AND attribute_not_exists(#ts)",
                   ExpressionAttributeNames={"#ts": "timestamp"})
    return 201, entry


def lambda_handler(event, context):
    time_left = context.get_remaining_time_in_millis if context else (lambda: 900_000)
    aws = _aws()
    bucket, batch = os.environ["DATA_BUCKET"], int(os.environ.get("AUDIT_BATCH_SIZE", "10"))

    route = event.get("routeKey")
    if route is None:  # EventBridge Scheduler, or a direct invoke from client.py
        size = min(int(event.get("batch", batch)), 25)
        report = run_audit(aws["s3"], aws["proposals"], _gemini(), bucket, size, time_left)
        print(json.dumps({k: v for k, v in report.items() if k != "issues_this_run"}))
        return report

    if route == "GET /issues":
        status = (event.get("queryStringParameters") or {}).get("status")
        return response(200, list_issues(aws["proposals"], status))

    if route == "POST /decisions":
        try:
            body = json.loads(event.get("body") or "{}")
        except json.JSONDecodeError:
            return response(400, {"error": "body must be JSON"})
        caller = (event.get("requestContext", {}).get("authorizer", {}).get("iam", {}) or {})
        status, result = record_decision(aws["proposals"], aws["audit"], body,
                                         reviewer=caller.get("userArn", "unknown"))
        return response(status, result)

    return response(404, {"error": f"no route {route}"})


def _main():  # local smoke test: python cloud/handler.py (needs the env vars above and AWS access)
    print(json.dumps(lambda_handler({}, None), indent=2, default=str))


if __name__ == "__main__":
    _main()
