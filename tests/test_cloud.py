"""Tests for the AWS Lambda handler. S3, DynamoDB, and Gemini are faked: no network, no AWS."""
import json
import shutil
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cloud"))

import config  # noqa: E402
import handler  # noqa: E402
from test_agent import FakeClient  # noqa: E402

VALID = json.dumps({"classification": "conflict", "proposed_fix": "Hard Rock", "confidence": 0.97,
                    "evidence": [{"source": "compare_records", "detail": "catalog says Hard Rock"}],
                    "reasoning": "catalog is the system of record"})


class FakeS3:
    def __init__(self, data_dir):
        self.data_dir, self.objects = data_dir, {}

    def download_file(self, bucket, key, dest):
        shutil.copy(self.data_dir / key.removeprefix("data/"), dest)

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objects[Key] = json.loads(Body)


class FakeTable:
    """Enough of a DynamoDB table: put (with the append-only condition), get, and paged scan."""
    def __init__(self, keys=("issue_id",)):
        self.keys, self.items = keys, {}

    def _key(self, item):
        return tuple(item[k] for k in self.keys)

    def put_item(self, Item, ConditionExpression=None, ExpressionAttributeNames=None):
        assert not any(isinstance(v, float) for v in Item.values()), "floats must be Decimal"
        if ConditionExpression and self._key(Item) in self.items:
            raise RuntimeError("ConditionalCheckFailedException")
        self.items[self._key(Item)] = Item

    def get_item(self, Key):
        item = self.items.get(self._key(Key))
        return {"Item": item} if item else {}

    def scan(self, ExclusiveStartKey=None, ProjectionExpression=None):
        items = list(self.items.values())
        start = ExclusiveStartKey or 0
        page = items[start:start + 50]  # force paging past 50 items
        resp = {"Items": page}
        if start + 50 < len(items):
            resp["LastEvaluatedKey"] = start + 50
        return resp


@pytest.fixture(autouse=True)
def setup(data_dir, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "REQUEST_DELAY_SECONDS", 0)
    monkeypatch.setattr(handler, "TMP_DATA", tmp_path / "lambda_tmp")


def answers(n):
    """For each issue: one model call that asks for no tools, then a valid JSON decision."""
    return [step for _ in range(n) for step in ([], VALID)]


def test_audit_investigates_a_batch_and_resumes(data_dir):
    s3, proposals = FakeS3(data_dir), FakeTable()
    first = handler.run_audit(s3, proposals, FakeClient(answers(3)), "bucket", batch=3)
    assert first["investigated_this_run"] == 3 and len(proposals.items) == 3
    assert first["remaining"] == first["candidates_found_by_rules"] - 3
    assert s3.objects["reports/latest.json"]["investigated_total"] == 3

    second = handler.run_audit(s3, proposals, FakeClient(answers(2)), "bucket", batch=2)
    assert second["investigated_total"] == 5
    assert {i["issue_id"] for i in first["issues_this_run"]}.isdisjoint(
        i["issue_id"] for i in second["issues_this_run"])


def test_audit_stops_before_running_out_of_time(data_dir):
    proposals = FakeTable()
    report = handler.run_audit(FakeS3(data_dir), proposals, FakeClient([]), "bucket", batch=5,
                               time_left_ms=lambda: 60_000)
    assert report["investigated_this_run"] == 0 and "out of time" in report["stopped_early"]


def test_audit_stops_cleanly_when_the_daily_quota_runs_out(data_dir, monkeypatch):
    def quota(*_):
        raise handler.agent.QuotaExhausted("PerDay")
    monkeypatch.setattr(handler.agent, "investigate_candidate", quota)
    report = handler.run_audit(FakeS3(data_dir), FakeTable(), FakeClient([]), "bucket", batch=5)
    assert report["investigated_this_run"] == 0 and "quota" in report["stopped_early"]


def proposal(**over):
    p = {"issue_id": "C001", "entity": "Heart", "field": "genre", "value_a": "Hard Rock", "value_b": "Pop",
         "classification": "conflict", "proposed_fix": "Hard Rock", "confidence": Decimal("0.97"),
         "status": "recommended"}
    return {**p, **over}


def tables():
    proposals, audit = FakeTable(), FakeTable(keys=("issue_id", "timestamp"))
    proposals.put_item(Item=proposal())
    return proposals, audit


def test_approved_decision_uses_the_stored_proposal_not_the_request():
    proposals, audit = tables()
    status, entry = handler.record_decision(
        proposals, audit, {"issue_id": "C001", "decision": "approved", "value": "Disco"}, reviewer="me")
    assert status == 201 and entry["value_after"] == "Hard Rock" and entry["value_before"] == "Pop"
    assert entry["agent_proposal"]["proposed_fix"] == "Hard Rock" and len(audit.items) == 1


@pytest.mark.parametrize("body,code", [
    ({"decision": "approved"}, 400),                                     # no issue_id
    ({"issue_id": "C001", "decision": "merge"}, 400),                    # unknown decision
    ({"issue_id": "C999", "decision": "approved"}, 404),                 # no proposal
    ({"issue_id": "C001", "decision": "edited"}, 400),                   # edit with no value
])
def test_bad_decisions_are_refused_and_not_logged(body, code):
    proposals, audit = tables()
    status, _ = handler.record_decision(proposals, audit, body, reviewer="me")
    assert status == code and not audit.items


def test_an_edit_that_breaks_policy_is_refused():
    proposals, audit = tables()
    proposals.put_item(Item=proposal(issue_id="C002", field="formed_year", value_b="1975", proposed_fix="1975"))
    status, body = handler.record_decision(
        proposals, audit, {"issue_id": "C002", "decision": "edited", "value": "2099"}, reviewer="me")
    assert status == 400 and "policy" in body["error"] and not audit.items


def test_audit_entries_are_never_overwritten():
    proposals, audit = tables()
    entry = {"issue_id": "C001", "timestamp": "2026-12-07T10:00:00.000+00:00"}
    audit.put_item(Item=entry, ConditionExpression="x")
    with pytest.raises(RuntimeError):
        audit.put_item(Item=entry, ConditionExpression="x")


def test_issue_list_filters_and_converts_numbers():
    proposals, _ = tables()
    proposals.put_item(Item=proposal(issue_id="C002", status="escalated", confidence=Decimal("0.4")))
    rows = handler.list_issues(proposals, "escalated")
    assert [r["issue_id"] for r in rows] == ["C002"] and rows[0]["confidence"] == 0.4


def test_api_routes(monkeypatch):
    proposals, audit = tables()
    monkeypatch.setattr(handler, "_aws", lambda: {"proposals": proposals, "audit": audit})
    monkeypatch.setenv("DATA_BUCKET", "bucket")

    resp = handler.lambda_handler({"routeKey": "GET /issues"}, None)
    assert resp["statusCode"] == 200 and json.loads(resp["body"])[0]["issue_id"] == "C001"

    event = {"routeKey": "POST /decisions", "body": json.dumps({"issue_id": "C001", "decision": "rejected"}),
             "requestContext": {"authorizer": {"iam": {"userArn": "arn:aws:iam::1:user/giselle"}}}}
    resp = handler.lambda_handler(event, None)
    assert resp["statusCode"] == 201 and json.loads(resp["body"])["reviewer"].endswith("giselle")

    assert handler.lambda_handler({"routeKey": "POST /decisions", "body": "{"}, None)["statusCode"] == 400
    assert handler.lambda_handler({"routeKey": "DELETE /issues"}, None)["statusCode"] == 404
