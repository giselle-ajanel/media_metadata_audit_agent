"""Talk to the deployed audit agent from your laptop, with your own AWS sign-in.

    python cloud/client.py issues [--status escalated]   list the agent's proposals (public, read-only)
    python cloud/client.py audit [--batch 5]             run an audit now (waits for it to finish)
    python cloud/client.py report                        the latest nightly run report
    python cloud/client.py decide C012 approved [--note "..."]
    python cloud/client.py decide C012 edited --value "Hard Rock" [--note "..."]
    python cloud/client.py decide C012 rejected [--note "..."]
    python cloud/client.py log                           every recorded decision

Sign in first with: aws login --profile media-audit --region us-east-2

POST /decisions only accepts requests signed with AWS credentials (SigV4), so a stranger
who finds the URL can read the proposals but can't write to the audit log.
"""
import argparse
import json
import os
import subprocess
import urllib.request
from pathlib import Path

import boto3
from botocore.auth import SigV4Auth
from botocore.config import Config
from botocore.awsrequest import AWSRequest

TF_DIR = Path(__file__).parent / "terraform"
os.environ.setdefault("AWS_PROFILE", "media-audit")      # from: aws login --profile media-audit
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-2")


def tf_output(name: str) -> str:
    return subprocess.run(["terraform", f"-chdir={TF_DIR}", "output", "-raw", name],
                          check=True, capture_output=True, text=True).stdout.strip()


def call(method: str, path: str, body: dict | None = None, sign: bool = False):
    session = boto3.Session()
    url = tf_output("api_url") + path
    data = json.dumps(body).encode() if body is not None else None
    headers = {"content-type": "application/json"}
    if sign:
        req = AWSRequest(method=method, url=url, data=data, headers=headers)
        SigV4Auth(session.get_credentials().get_frozen_credentials(), "execute-api",
                  session.region_name or "us-east-2").add_auth(req)
        headers = dict(req.headers)
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"{exc.code}: {exc.read().decode()}")


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("issues")
    p.add_argument("--status", choices=["recommended", "escalated"])
    p = sub.add_parser("audit")
    p.add_argument("--batch", type=int)
    sub.add_parser("report")
    sub.add_parser("log")
    p = sub.add_parser("decide")
    p.add_argument("issue_id")
    p.add_argument("decision", choices=["approved", "edited", "rejected"])
    p.add_argument("--value", default="")
    p.add_argument("--note", default="")
    args = parser.parse_args()

    if args.cmd == "issues":
        rows = call("GET", "/issues" + (f"?status={args.status}" if args.status else ""))
        for r in rows:
            print(f"{r['issue_id']}  {r['status']:<11} {r['confidence']:.2f}  {r['classification']:<19} "
                  f"{r['entity'][:30]:<30} {r['field']:<15} -> {str(r['proposed_fix'])[:30]}")
        print(f"{len(rows)} issues")
    elif args.cmd == "audit":
        payload = json.dumps({"batch": args.batch} if args.batch else {}).encode()
        resp = boto3.client("lambda", config=Config(read_timeout=910, retries={"max_attempts": 0})).invoke(FunctionName=tf_output("function_name"), Payload=payload)
        print(json.dumps(json.loads(resp["Payload"].read()), indent=2))
    elif args.cmd == "report":
        obj = boto3.client("s3").get_object(Bucket=tf_output("bucket"), Key="reports/latest.json")
        print(obj["Body"].read().decode())
    elif args.cmd == "log":
        table = boto3.resource("dynamodb").Table(tf_output("audit_table"))
        items = sorted(table.scan()["Items"], key=lambda i: i["timestamp"])
        for i in items:
            print(f"{i['timestamp']}  {i['issue_id']}  {i['decision']:<8} "
                  f"{i['value_before']!r} -> {i['value_after']!r}  {i.get('reviewer_note', '')}")
    else:
        body = {"issue_id": args.issue_id, "decision": args.decision, "value": args.value, "note": args.note}
        print(json.dumps(call("POST", "/decisions", body, sign=True), indent=2))


if __name__ == "__main__":
    main()
