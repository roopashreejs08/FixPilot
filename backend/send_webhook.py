"""Local development fixture: send a signed workflow_run webhook to a running FixPilot backend.

NOT part of the autonomous agent runtime. For local testing only.
- Does not print webhook secrets.
- Defaults use placeholder fixture values (no real repository/run IDs).
- Configure via environment variables or CLI args.

Example (PowerShell):
  $env:FIXPILOT_FIXTURE_OWNER="owner"
  $env:FIXPILOT_FIXTURE_REPO="repo"
  $env:FIXPILOT_FIXTURE_RUN_ID="12345"
  $env:FIXPILOT_FIXTURE_COMMIT_SHA="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  python backend/send_webhook.py

Requires backend/.env to contain GITHUB_WEBHOOK_SECRET for signature generation.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

PLACEHOLDER = {
    "owner": "example-owner",
    "repo": "example-repo",
    "run_id": 1,
    "commit_sha": "0000000000000000000000000000000000000000",
    "branch": "main",
    "workflow_name": "CI",
    "run_url": "https://github.com/example-owner/example-repo/actions/runs/1",
}


def _env(name: str, default: str) -> str:
    v = os.getenv(name)
    return v.strip() if isinstance(v, str) and v.strip() else default


def build_payload(args: argparse.Namespace) -> dict:
    owner = args.owner
    repo = args.repo
    full = f"{owner}/{repo}"
    run_id = args.run_id
    commit_sha = args.commit_sha
    return {
        "action": "completed",
        "workflow_run": {
            "id": run_id,
            "name": args.workflow_name,
            "head_branch": args.branch,
            "head_sha": commit_sha,
            "conclusion": "failure",
            "status": "completed",
            "html_url": args.run_url or f"https://github.com/{full}/actions/runs/{run_id}",
            "event": "workflow_dispatch",
        },
        "repository": {
            "id": 1,
            "name": repo,
            "full_name": full,
            "owner": {"login": owner, "id": 1},
            "html_url": f"https://github.com/{full}",
            "private": False,
        },
    }


def main() -> int:
    p = argparse.ArgumentParser(description="Send a local signed workflow_run fixture webhook.")
    p.add_argument("--url", default=_env("FIXPILOT_WEBHOOK_URL", "http://127.0.0.1:8000/github/webhook"))
    p.add_argument("--owner", default=_env("FIXPILOT_FIXTURE_OWNER", PLACEHOLDER["owner"]))
    p.add_argument("--repo", default=_env("FIXPILOT_FIXTURE_REPO", PLACEHOLDER["repo"]))
    p.add_argument("--run-id", type=int, default=int(_env("FIXPILOT_FIXTURE_RUN_ID", str(PLACEHOLDER["run_id"]))))
    p.add_argument("--commit-sha", default=_env("FIXPILOT_FIXTURE_COMMIT_SHA", PLACEHOLDER["commit_sha"]))
    p.add_argument("--branch", default=_env("FIXPILOT_FIXTURE_BRANCH", PLACEHOLDER["branch"]))
    p.add_argument("--workflow-name", default=_env("FIXPILOT_FIXTURE_WORKFLOW_NAME", PLACEHOLDER["workflow_name"]))
    p.add_argument("--run-url", default=_env("FIXPILOT_FIXTURE_RUN_URL", ""))
    p.add_argument("--delivery-id", default=_env("FIXPILOT_FIXTURE_DELIVERY_ID", ""))
    args = p.parse_args()

    secret = os.getenv("GITHUB_WEBHOOK_SECRET", "").strip()
    if not secret:
        print("GITHUB_WEBHOOK_SECRET is missing in backend/.env; cannot sign fixture webhook.", file=sys.stderr)
        return 2

    if args.owner == PLACEHOLDER["owner"] or args.repo == PLACEHOLDER["repo"]:
        print(
            "WARNING: Using placeholder fixture owner/repo. Set --owner/--repo or FIXPILOT_FIXTURE_OWNER/REPO for a real local test.",
            file=sys.stderr,
        )

    payload = build_payload(args)
    payload_bytes = json.dumps(payload).encode("utf-8")
    sig = "sha256=" + hmac.new(secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()
    delivery_id = args.delivery_id or f"fixture-{args.owner}-{args.repo}-{args.run_id}"

    resp = requests.post(
        args.url,
        data=payload_bytes,
        headers={
            "X-GitHub-Event": "workflow_run",
            "X-GitHub-Delivery": delivery_id,
            "X-Hub-Signature-256": sig,
            "Content-Type": "application/json",
        },
        timeout=30,
    )
    print(f"status={resp.status_code}")
    # Print response body (JSON/text) for debugging; it should not contain secrets.
    try:
        print(json.dumps(resp.json(), indent=2)[:4000])
    except Exception:
        print((resp.text or "")[:4000])
    return 0 if 200 <= resp.status_code < 300 else 1


if __name__ == "__main__":
    raise SystemExit(main())
