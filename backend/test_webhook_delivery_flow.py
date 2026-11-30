"""End-to-end webhook delivery tests: success, failure/redelivery, duplicates,
invalid signature, unsupported events, and dashboard persistence."""
from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

import investigation_store
import main
import webhook_handler

SECRET = "webhook-flow-test-secret"
DELIVERY_ID = "delivery-flow-test"
REPOSITORY = "acme/demo-repo"
RUN_ID = 9001


@pytest.fixture
def temp_db(monkeypatch, tmp_path):
    db = tmp_path / "fixpilot-webhook-flow.db"
    monkeypatch.setenv("FIXPILOT_DB_PATH", str(db))
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(webhook_handler, "WEBHOOK_SECRET", SECRET)
    investigation_store.close_store()
    investigation_store.init_store()
    yield db
    investigation_store.close_store()


def _payload(conclusion="failure", action="completed", run_id=RUN_ID):
    return json.dumps(
        {
            "action": action,
            "repository": {
                "id": 4242,
                "name": "demo-repo",
                "owner": {"login": "acme"},
            },
            "workflow_run": {
                "id": run_id,
                "name": "CI",
                "conclusion": conclusion,
                "head_branch": "main",
                "head_sha": "a" * 40,
                "html_url": f"https://github.com/{REPOSITORY}/actions/runs/{run_id}",
            },
        }
    ).encode()


def _sign(payload: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), payload, hashlib.sha256).hexdigest()


def _post(client, payload, *, event="workflow_run", delivery=DELIVERY_ID, signature=None):
    return client.post(
        "/github/webhook",
        content=payload,
        headers={
            "X-GitHub-Event": event,
            "X-GitHub-Delivery": delivery,
            "X-Hub-Signature-256": signature or _sign(payload),
        },
    )


def _fake_github_success(monkeypatch):
    async def fake_token(repository_name, owner=None):
        return {"token": "test-token"}

    async def fake_run(token, owner, repository_name, run_id):
        return {
            "id": run_id,
            "name": "CI",
            "conclusion": "failure",
            "commit_sha": "a" * 40,
            "html_url": f"https://github.com/{REPOSITORY}/actions/runs/{run_id}",
        }

    async def fake_jobs(token, owner, repository_name, run_id):
        return []

    async def fake_logs(token, owner, repository_name, run_id, max_log_bytes=0):
        return "FAILED test_calculator.py::test_total - AssertionError: expected 6 got 5\n"

    async def fake_files(**kwargs):
        return []

    def fake_analyze(
        logs, source_code, historical_context, retrieved_paths, project_context=None
    ):
        return {
            "summary": "Multiplication bug",
            "failure_category": "test",
            "root_cause": "Addition used instead of multiplication.",
            "affected_files": ["calculator.py"],
            "evidence": ["AssertionError: expected 6 got 5"],
            "confidence": "high",
        }

    monkeypatch.setattr(main, "get_installation_access_token", fake_token)
    monkeypatch.setattr(main, "get_workflow_run", fake_run)
    monkeypatch.setattr(main, "get_workflow_run_jobs", fake_jobs)
    monkeypatch.setattr(main, "get_workflow_run_logs", fake_logs)
    monkeypatch.setattr(main, "get_repository_file_contents", fake_files)
    monkeypatch.setattr(main, "analyze_failure", fake_analyze)
    monkeypatch.setattr(main, "find_similar_investigations", lambda current: [])


def _fake_github_failure(monkeypatch):
    async def failing_token(repository_name, owner=None):
        raise RuntimeError("GitHub is unreachable")

    monkeypatch.setattr(main, "get_installation_access_token", failing_token)


def _investigations_for_run(client):
    records = client.get("/github/investigations").json()["investigations"]
    return [r for r in records if str(r.get("run_id")) == str(RUN_ID)]


def test_successful_delivery_creates_exactly_one_investigation_and_dashboard_returns_it(temp_db, monkeypatch):
    _fake_github_success(monkeypatch)
    client = TestClient(main.app)

    response = _post(client, _payload())
    assert response.status_code == 200
    assert response.json()["accepted"] is True

    records = _investigations_for_run(client)
    assert len(records) == 1
    assert records[0]["status"] == "completed"
    assert records[0]["delivery_id"] == DELIVERY_ID

    delivery = investigation_store.get_webhook_delivery(DELIVERY_ID)
    assert delivery is not None and delivery["status"] == "completed"


def test_duplicate_delivery_is_rejected_and_does_not_duplicate_investigation(temp_db, monkeypatch):
    _fake_github_success(monkeypatch)
    client = TestClient(main.app)

    first = _post(client, _payload())
    second = _post(client, _payload())
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["duplicate"] is True

    assert len(_investigations_for_run(client)) == 1
    delivery = investigation_store.get_webhook_delivery(DELIVERY_ID)
    assert int(delivery["attempt_count"]) == 1


def test_failed_delivery_can_be_redelivered_and_completes_without_duplicates(temp_db, monkeypatch):
    _fake_github_failure(monkeypatch)
    client = TestClient(main.app)

    first = _post(client, _payload())
    assert first.status_code == 200
    failed_delivery = investigation_store.get_webhook_delivery(DELIVERY_ID)
    assert failed_delivery is not None
    assert failed_delivery["status"] == "failed"
    failed_records = _investigations_for_run(client)
    assert len(failed_records) == 1
    assert failed_records[0]["status"] == "failed"

    # Same GUID retried while GitHub is still down: still exactly one record.
    second = _post(client, _payload())
    assert second.status_code == 200
    assert second.json().get("duplicate") is not True
    assert investigation_store.get_webhook_delivery(DELIVERY_ID)["status"] == "failed"
    assert len(_investigations_for_run(client)) == 1

    # GitHub recovers; redelivery (same GUID) now produces the missing investigation.
    _fake_github_success(monkeypatch)
    third = _post(client, _payload())
    assert third.status_code == 200
    assert third.json().get("duplicate") is not True

    records = _investigations_for_run(client)
    assert len(records) == 1
    assert records[0]["status"] == "completed"
    assert investigation_store.get_webhook_delivery(DELIVERY_ID)["status"] == "completed"


def test_invalid_signature_is_rejected_and_persists_nothing(temp_db, monkeypatch):
    _fake_github_success(monkeypatch)
    client = TestClient(main.app)

    response = _post(client, _payload(), signature="sha256=not-a-real-signature")
    assert response.status_code == 401
    assert client.get("/github/investigations").json()["count"] == 0
    assert investigation_store.get_webhook_delivery(DELIVERY_ID) is None


def test_unsupported_event_is_acknowledged_and_ignored(temp_db, monkeypatch):
    _fake_github_success(monkeypatch)
    client = TestClient(main.app)

    response = _post(client, _payload(), event="push")
    assert response.status_code == 200
    assert response.json()["ignored"] is True
    assert response.json()["reason"] == "unsupported_event"
    assert client.get("/github/investigations").json()["count"] == 0


def test_successful_workflow_is_ignored(temp_db, monkeypatch):
    _fake_github_success(monkeypatch)
    client = TestClient(main.app)

    response = _post(client, _payload(conclusion="success"))
    assert response.status_code == 200
    assert response.json()["ignored"] is True
    assert client.get("/github/investigations").json()["count"] == 0
