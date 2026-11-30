import hashlib
import hmac
import json

from fastapi.testclient import TestClient

import investigation_store
import main
import webhook_handler


client = TestClient(main.app)


def sign_payload(payload: bytes) -> str:
    return "sha256=" + hmac.new(
        b"endpoint-test-secret",
        payload,
        hashlib.sha256,
    ).hexdigest()


def make_payload(conclusion="failure"):
    return json.dumps({
        "action": "completed",
        "repository": {
            "id": 12345,
            "name": "example-repo",
            "owner": {"login": "example-owner"},
        },
        "workflow_run": {
            "id": 67890,
            "name": "CI",
            "conclusion": conclusion,
            "head_branch": "main",
            "head_sha": "abc123",
            "html_url": "https://github.com/example-owner/example-repo/actions/runs/67890",
        },
    }).encode()


def test_webhook_rejects_invalid_signature(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "endpoint-test-secret")
    monkeypatch.setenv("FIXPILOT_DB_PATH", str(tmp_path / "fixpilot-webhook.db"))
    investigation_store.close_store()
    investigation_store.init_store()

    response = client.post(
        "/github/webhook",
        content=make_payload(),
        headers={
            "X-GitHub-Event": "workflow_run",
            "X-GitHub-Delivery": "invalid-signature-test",
            "X-Hub-Signature-256": "sha256=invalid",
        },
    )

    assert response.status_code == 401
    investigation_store.close_store()


def test_webhook_accepts_signed_failure(monkeypatch, tmp_path):
    secret = "endpoint-test-secret"
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", secret)
    monkeypatch.setattr(webhook_handler, "WEBHOOK_SECRET", secret)
    monkeypatch.setenv("FIXPILOT_DB_PATH", str(tmp_path / "fixpilot-webhook.db"))
    investigation_store.close_store()
    investigation_store.init_store()

    # Avoid real background investigation/network in this API contract test.
    async def _noop_investigation(event, delivery_id=None):
        return None

    monkeypatch.setattr(main, "run_investigation_with_timeout", _noop_investigation)

    payload = make_payload()
    response = client.post(
        "/github/webhook",
        content=payload,
        headers={
            "X-GitHub-Event": "workflow_run",
            "X-GitHub-Delivery": "valid-failure-test",
            "X-Hub-Signature-256": sign_payload(payload),
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["accepted"] is True
    assert body["failure"]["run_id"] == 67890
    assert body["failure"]["repository_id"] == 12345
    investigation_store.close_store()


def test_webhook_ignores_successful_workflow(monkeypatch, tmp_path):
    secret = "endpoint-test-secret"
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", secret)
    monkeypatch.setattr(webhook_handler, "WEBHOOK_SECRET", secret)
    monkeypatch.setenv("FIXPILOT_DB_PATH", str(tmp_path / "fixpilot-webhook.db"))
    investigation_store.close_store()
    investigation_store.init_store()

    payload = make_payload("success")
    response = client.post(
        "/github/webhook",
        content=payload,
        headers={
            "X-GitHub-Event": "workflow_run",
            "X-GitHub-Delivery": "successful-workflow-test",
            "X-Hub-Signature-256": sign_payload(payload),
        },
    )

    assert response.status_code == 200
    assert response.json()["ignored"] is True
    investigation_store.close_store()
