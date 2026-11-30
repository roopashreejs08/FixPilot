import hashlib
import hmac
import json
from pathlib import Path

import pytest

import investigation_store
import webhook_handler as webhook


@pytest.fixture(autouse=True)
def configure_secret_and_temp_db(monkeypatch, tmp_path):
    monkeypatch.setattr(webhook, "WEBHOOK_SECRET", "test-secret")
    # Day 9 Stage 2: durable dedupe uses SQLite. Use an isolated temp DB per test.
    monkeypatch.setenv("FIXPILOT_DB_PATH", str(tmp_path / "fixpilot-test.db"))
    investigation_store.close_store()
    investigation_store.init_store()
    yield
    investigation_store.close_store()


def make_signature(payload: bytes) -> str:
    digest = hmac.new(
        b"test-secret",
        payload,
        hashlib.sha256,
    ).hexdigest()
    return f"sha256={digest}"


def make_failure_payload(conclusion="failure"):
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


def test_valid_signature():
    payload = b'{"action":"completed"}'
    assert webhook.verify_signature(
        payload, make_signature(payload)
    )


def test_invalid_signature():
    assert not webhook.verify_signature(
        b'{"action":"completed"}',
        "sha256=invalid",
    )


def test_missing_signature():
    assert not webhook.verify_signature(b"{}", None)


def test_missing_secret_rejects_signature(monkeypatch):
    monkeypatch.setattr(webhook, "WEBHOOK_SECRET", "")
    assert not webhook.verify_signature(b"{}", make_signature(b"{}"))


def test_failed_workflow_is_extracted():
    result = webhook.parse_workflow_run_event(
        make_failure_payload()
    )
    assert result["ignored"] is False
    assert result["run_id"] == 67890
    assert result["full_name"] == "example-owner/example-repo"
    assert result["repository_name"] == "example-repo"
    assert result["repository_id"] == 12345


def test_missing_repository_id_is_rejected():
    payload = json.dumps({
        "action": "completed",
        "repository": {
            "name": "example-repo",
            "owner": {"login": "example-owner"},
        },
        "workflow_run": {
            "id": 67890,
            "conclusion": "failure",
        },
    }).encode()

    with pytest.raises(webhook.WebhookError):
        webhook.parse_workflow_run_event(payload)


def test_successful_workflow_is_ignored():
    result = webhook.parse_workflow_run_event(
        make_failure_payload("success")
    )
    assert result["ignored"] is True
    assert result["reason"] == "workflow_not_failed"


def test_duplicate_delivery_is_rejected():
    assert webhook.claim_delivery("delivery-123") is True
    assert webhook.claim_delivery("delivery-123") is False


def test_missing_delivery_id_is_rejected():
    with pytest.raises(webhook.WebhookError):
        webhook.claim_delivery("")


def test_malformed_json_is_rejected():
    with pytest.raises(webhook.WebhookError):
        webhook.parse_workflow_run_event(b"not-json")


def test_invalid_repository_metadata_is_rejected():
    payload = json.dumps({
        "action": "completed",
        "repository": {},
        "workflow_run": {
            "id": "not-an-integer",
            "conclusion": "failure",
        },
    }).encode()

    with pytest.raises(webhook.WebhookError):
        webhook.parse_workflow_run_event(payload)
