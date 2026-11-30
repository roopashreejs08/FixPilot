"""Tests for GitHub-backed reconciliation of missed workflow_run webhooks."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import investigation_store
import main
import reconciliation


REPO = {
    "repository_id": 4242,
    "repository_name": "demo-repo",
    "full_name": "acme/demo-repo",
    "owner": "acme",
    "default_branch": "main",
}


@pytest.fixture
def temp_db(monkeypatch, tmp_path):
    db = tmp_path / "fixpilot-reconciliation.db"
    monkeypatch.setenv("FIXPILOT_DB_PATH", str(db))
    monkeypatch.setenv("FIXPILOT_SYNC_FAILED_RETRY_SECONDS", "30")
    investigation_store.close_store()
    investigation_store.init_store()
    monkeypatch.setattr(reconciliation, "github_configured", lambda: True)
    yield db
    investigation_store.close_store()


def _run(run_id, *, status="completed", conclusion="failure", name="CI", branch="main"):
    return {
        "id": run_id,
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "event": "push",
        "branch": branch,
        "commit_sha": "a" * 40,
        "created_at": "2026-11-10T00:00:00Z",
        "html_url": f"https://github.com/acme/demo-repo/actions/runs/{run_id}",
    }


def _fakes(runs, *, calls, complete=True):
    async def fake_discover():
        return [dict(REPO)]

    async def fake_token(repository_name, owner=None):
        return {"token": "test-token"}

    async def fake_runs(token, owner, repository_name, per_page=10):
        return {"total_count": len(runs), "workflow_runs": [dict(r) for r in runs]}

    async def fake_investigate(event, delivery_id):
        calls.append((event, delivery_id))
        if complete:
            investigation_store.record_investigation(
                {
                    **event,
                    "status": "completed",
                    "diagnosis": {"summary": "test diagnosis"},
                    "completed_at": datetime.now(timezone.utc).isoformat(),
                }
            )

    return {
        "discover": fake_discover,
        "get_token": fake_token,
        "get_runs": fake_runs,
        "investigate": fake_investigate,
    }


def _sync(runs, calls, **overrides):
    fakes = _fakes(runs, calls=calls)
    fakes.update(overrides)
    return asyncio.run(reconciliation.sync_recent_failed_runs(**fakes))


def test_missed_failed_run_is_investigated_exactly_once(temp_db):
    calls = []
    runs = [_run(1001)]

    first = _sync(runs, calls)
    assert first["failed_runs"] == 1
    assert first["investigated"] == 1
    assert len(calls) == 1
    assert calls[0][1] is None  # reconciliation does not fabricate a delivery ID
    assert calls[0][0]["source"] == "reconciliation"

    second = _sync(runs, calls)
    assert second["failed_runs"] == 1
    assert second["investigated"] == 0
    assert second["skipped"] == 1
    assert second["decisions"][0]["reason"] == "already_completed"
    assert len(calls) == 1

    history = investigation_store.get_investigation("acme/demo-repo", 1001)
    assert history is not None
    assert history["status"] == "completed"


def test_only_completed_failed_runs_are_investigated(temp_db):
    calls = []
    runs = [
        _run(2001, status="completed", conclusion="success"),
        _run(2002, status="in_progress", conclusion=None),
        _run(2003, status="queued", conclusion=None),
        _run(2004, status="completed", conclusion="failure"),
    ]
    summary = _sync(runs, calls)
    assert summary["runs_examined"] == 4
    assert summary["failed_runs"] == 1
    assert summary["investigated"] == 1
    assert [event["run_id"] for event, _ in calls] == [2004]


def test_failed_investigation_is_retried_after_cooldown(temp_db):
    calls = []
    old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    investigation_store.record_investigation(
        {
            "repository": "acme/demo-repo",
            "run_id": 3001,
            "status": "failed",
            "received_at": old,
            "updated_at": old,
            "completed_at": old,
            "error": "previous failure",
            "sync_attempts": 1,
        }
    )
    summary = _sync([_run(3001)], calls)
    assert summary["investigated"] == 1
    assert calls[0][0]["sync_attempt"] == 2
    assert investigation_store.get_investigation("acme/demo-repo", 3001)["status"] == "completed"


def test_failed_investigation_respects_retry_limit(temp_db):
    calls = []
    old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    investigation_store.record_investigation(
        {
            "repository": "acme/demo-repo",
            "run_id": 3002,
            "status": "failed",
            "updated_at": old,
            "completed_at": old,
            "sync_attempts": reconciliation.max_investigation_attempts(),
        }
    )
    summary = _sync([_run(3002)], calls)
    assert summary["investigated"] == 0
    assert summary["decisions"][0]["reason"] == "retry_limit"
    assert calls == []


def test_fresh_in_progress_investigation_is_not_duplicated(temp_db):
    investigation_store.record_investigation(
        {
            "repository": "acme/demo-repo",
            "run_id": 3003,
            "status": "investigating",
            "received_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    calls = []
    summary = _sync([_run(3003)], calls)
    assert summary["investigated"] == 0
    assert summary["decisions"][0]["reason"] == "in_progress"
    assert calls == []


def test_stale_in_progress_investigation_is_retried(temp_db):
    old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    investigation_store.record_investigation(
        {
            "repository": "acme/demo-repo",
            "run_id": 3004,
            "status": "investigating",
            "received_at": old,
        }
    )
    calls = []
    summary = _sync([_run(3004)], calls)
    assert summary["investigated"] == 1
    assert summary["decisions"][0]["reason"] == "stale_investigating"


def test_max_runs_bounds_a_single_sync_and_remaining_runs_are_picked_up_later(temp_db):
    calls = []
    runs = [_run(4001), _run(4002)]
    first = _sync(runs, calls, max_runs=1)
    assert first["investigated"] == 1
    assert any(d["reason"] == "max_runs_reached" for d in first["decisions"])

    second = _sync(runs, calls, max_runs=1)
    assert second["investigated"] == 1
    assert {event["run_id"] for event, _ in calls} == {4001, 4002}


def test_one_repository_failure_does_not_abort_the_sync(temp_db):
    calls = []

    async def fake_discover():
        return [
            {"repository_id": 1, "repository_name": "bad-repo", "full_name": "acme/bad-repo", "owner": "acme"},
            {"repository_id": 2, "repository_name": "good-repo", "full_name": "acme/good-repo", "owner": "acme"},
        ]

    async def fake_token(repository_name, owner=None):
        return {"token": "test-token"}

    async def fake_runs(token, owner, repository_name, per_page=10):
        if repository_name == "bad-repo":
            raise RuntimeError("upstream GitHub error")
        return {"workflow_runs": [_run(5001)]}

    async def fake_investigate(event, delivery_id):
        calls.append(event)

    summary = asyncio.run(
        reconciliation.sync_recent_failed_runs(
            discover=fake_discover,
            get_token=fake_token,
            get_runs=fake_runs,
            investigate=fake_investigate,
        )
    )
    assert summary["repositories"] == 2
    assert summary["investigated"] == 1
    assert len(summary["errors"]) == 1
    assert summary["errors"][0]["repository"] == "acme/bad-repo"


def test_sync_is_noop_when_github_is_not_configured(temp_db, monkeypatch):
    monkeypatch.setattr(reconciliation, "github_configured", lambda: False)
    calls = []
    summary = _sync([_run(6001)], calls)
    assert summary["skipped_reason"] == "github_app_not_configured"
    assert summary["investigated"] == 0
    assert calls == []


def test_sync_endpoint_persists_and_dashboard_api_returns_it(temp_db, monkeypatch):
    calls = []

    async def fake_investigate(event, delivery_id):
        calls.append(event)
        investigation_store.record_investigation(
            {
                **event,
                "repository": event["full_name"],
                "status": "completed",
                "diagnosis": {"summary": "reconciled diagnosis"},
                "completed_at": datetime.now(timezone.utc).isoformat(),
            }
        )

    monkeypatch.setattr(main, "investigate_failed_workflow", fake_investigate)
    monkeypatch.setattr(reconciliation, "discover_repositories", _fakes([_run(7001)], calls=calls)["discover"])
    monkeypatch.setattr(reconciliation, "get_installation_access_token", _fakes([], calls=[])["get_token"])
    monkeypatch.setattr(
        reconciliation,
        "get_workflow_runs",
        lambda token, owner, repository_name, per_page=10: _runs_payload([_run(7001)]),
    )

    client = TestClient(main.app)
    response = client.post("/github/sync")
    assert response.status_code == 200
    body = response.json()
    assert body["investigated"] == 1
    assert body["decisions"][0]["run_id"] == 7001

    listed = client.get("/github/investigations")
    assert listed.status_code == 200
    assert listed.json()["count"] == 1
    stored = listed.json()["investigations"][0]
    assert stored["run_id"] == 7001
    assert stored["repository"] == "acme/demo-repo"
    assert stored["status"] == "completed"

    # A second sync must not create a duplicate record.
    again = client.post("/github/sync")
    assert again.json()["investigated"] == 0
    assert client.get("/github/investigations").json()["count"] == 1


async def _runs_payload(runs):
    return {"total_count": len(runs), "workflow_runs": runs}
