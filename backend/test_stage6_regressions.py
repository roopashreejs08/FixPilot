"""Stage 6 regression coverage.

These tests lock in the generic, multi-language behavior added in Stages 2-5:

* workflow conclusion policy (failure vs. explicitly ignored conclusions),
* workflow metadata round-trip through storage and the dashboard API,
* bounded reconciliation pagination and the demo-reset baseline,
* stale-investigation recovery and claim/race prevention,
* ecosystem detection from real repository files (never workflow names),
* language-aware verification selection with explicit ``unsupported`` results.
"""
from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import ecosystem
import failure_policy
import github_auth
import investigation_store
import main
import reconciliation
import verification_manager


# ---------------------------------------------------------------------------
# Isolation
# ---------------------------------------------------------------------------


@pytest.fixture
def temp_db(monkeypatch, tmp_path):
    db = tmp_path / "fixpilot-stage6.db"
    monkeypatch.setenv("FIXPILOT_DB_PATH", str(db))
    investigation_store.close_store()
    investigation_store.init_store()
    yield db
    investigation_store.close_store()


def _iso(delta_seconds: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_seconds)).isoformat()


# ---------------------------------------------------------------------------
# 1. Conclusion policy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "startup_failure"])
def test_failure_conclusions_are_investigated(conclusion):
    decision = failure_policy.classify_conclusion(conclusion)

    assert decision["is_failure"] is True
    assert decision["failure_classification"] == conclusion
    assert decision["reason"] == "failure_conclusion"
    assert failure_policy.is_failure_conclusion(conclusion) is True


@pytest.mark.parametrize(
    "conclusion",
    ["cancelled", "canceled", "skipped", "neutral", "stale", "action_required", "success"],
)
def test_non_failure_conclusions_are_explicitly_ignored(conclusion):
    decision = failure_policy.classify_conclusion(conclusion)

    assert decision["is_failure"] is False
    assert decision["failure_classification"] is None
    assert decision["reason"].endswith("_not_investigated") or decision["reason"] == "workflow_not_failed"
    assert failure_policy.is_failure_conclusion(conclusion) is False


def test_conclusion_normalization_and_unknown_values():
    assert failure_policy.classify_conclusion("  FAILURE  ")["is_failure"] is True
    assert failure_policy.classify_conclusion(None)["is_failure"] is False
    unknown = failure_policy.classify_conclusion("something_new")
    assert unknown["is_failure"] is False
    assert unknown["reason"] == "unknown_or_incomplete_conclusion"


# ---------------------------------------------------------------------------
# 2. Workflow metadata round-trip
# ---------------------------------------------------------------------------


def _metadata_record(**overrides):
    record = {
        "repository": "acme/multi-lang",
        "full_name": "acme/multi-lang",
        "run_id": 987654321,
        "run_attempt": 2,
        "workflow_name": "Build and Test",
        "workflow_id": 424242,
        "workflow_path": ".github/workflows/build-test.yml",
        "branch": "feature/refactor",
        "commit_sha": "b" * 40,
        "event": "pull_request",
        "conclusion": "timed_out",
        "failure_classification": "timed_out",
        "status": "completed",
        "received_at": _iso(),
        "updated_at": _iso(),
        "completed_at": _iso(),
        "diagnosis": {"summary": "The build timed out."},
    }
    record.update(overrides)
    return record


def test_workflow_metadata_survives_storage_and_api(temp_db):
    record = _metadata_record()
    investigation_store.record_investigation(record)

    stored = investigation_store.get_investigation(
        "acme/multi-lang", 987654321, run_attempt=2
    )
    assert stored is not None
    for key in (
        "workflow_name",
        "workflow_id",
        "workflow_path",
        "branch",
        "commit_sha",
        "event",
        "run_attempt",
        "repository",
    ):
        assert stored[key] == record[key]

    client = TestClient(main.app)
    response = client.get("/github/investigations")
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    listed = body["investigations"][0]
    assert listed["workflow_name"] == "Build and Test"
    assert listed["workflow_path"] == ".github/workflows/build-test.yml"
    assert listed["run_attempt"] == 2


def test_re_run_attempts_are_distinct_investigations(temp_db):
    first = _metadata_record(run_attempt=1, branch="main", status="failed")
    second = _metadata_record(run_attempt=2, branch="main", status="completed")

    investigation_store.record_investigation(first)
    investigation_store.record_investigation(second)

    assert investigation_store.count_investigations() == 2
    assert investigation_store.get_investigation("acme/multi-lang", 987654321, run_attempt=1)["status"] == "failed"
    assert investigation_store.get_investigation("acme/multi-lang", 987654321, run_attempt=2)["status"] == "completed"


# ---------------------------------------------------------------------------
# 3. Pagination + baseline
# ---------------------------------------------------------------------------


def _run(run_id: int, *, created_at: str = "2026-11-10T00:00:00Z", conclusion: str = "failure"):
    return {
        "id": run_id,
        "name": "CI",
        "status": "completed",
        "conclusion": conclusion,
        "event": "push",
        "branch": "main",
        "commit_sha": "a" * 40,
        "created_at": created_at,
        "run_attempt": 1,
        "html_url": f"https://example.test/runs/{run_id}",
    }


def test_reconciliation_paginates_beyond_one_page(temp_db, monkeypatch):
    monkeypatch.setattr(reconciliation, "github_configured", lambda: True)
    calls: list[tuple[int, int]] = []

    async def fake_get_runs(token, owner, repository_name, per_page=10, page=1):
        calls.append((per_page, page))
        if page == 1:
            return {"workflow_runs": [_run(10_000 + i) for i in range(per_page)]}
        return {"workflow_runs": [_run(20_000 + i) for i in range(per_page - 1)]}

    async def fake_investigate(event, delivery_id):
        return None

    async def fake_discover():
        return [
            {
                "repository_id": 1,
                "repository_name": "multi-lang",
                "full_name": "acme/multi-lang",
                "owner": "acme",
            }
        ]

    async def fake_token(repository_name, owner=None):
        return {"token": "test-token"}

    summary = asyncio.run(
        reconciliation.sync_recent_failed_runs(
            lookback_runs=150,
            max_runs=1,
            discover=fake_discover,
            get_token=fake_token,
            get_runs=fake_get_runs,
            investigate=fake_investigate,
        )
    )

    assert calls == [(100, 1), (100, 2)]
    # The recovery window is bounded by lookback_runs, not by raw page size.
    assert summary["runs_examined"] == 150
    # max_runs still bounds actual investigation work after pagination.
    assert summary["investigated"] == 1


def test_list_workflow_runs_window_is_bounded(monkeypatch):
    seen: list[tuple[int, int]] = []

    async def fake_get_workflow_runs(token, owner, repository_name, per_page=10, page=1):
        seen.append((per_page, page))
        count = 100 if page == 1 else 50
        return {"workflow_runs": [{"id": page * 1000 + i} for i in range(count)]}

    monkeypatch.setattr(github_auth, "get_workflow_runs", fake_get_workflow_runs)

    runs = asyncio.run(
        github_auth.list_workflow_runs_window(
            "token", "acme", "multi-lang", max_runs=150, page_size=100
        )
    )
    assert len(runs) == 150
    assert seen == [(100, 1), (100, 2)]


def test_reconciliation_skips_runs_older_than_the_reset_baseline(temp_db, monkeypatch):
    monkeypatch.setattr(reconciliation, "github_configured", lambda: True)
    baseline = datetime.now(timezone.utc)
    investigation_store.set_meta(
        investigation_store.RECONCILIATION_BASELINE_KEY, baseline.isoformat()
    )

    old_run = _run(1, created_at=(baseline - timedelta(days=1)).isoformat())
    new_run = _run(2, created_at=(baseline + timedelta(seconds=5)).isoformat())
    calls: list[int] = []

    async def fake_investigate(event, delivery_id):
        calls.append(event["run_id"])

    async def fake_discover():
        return [
            {
                "repository_id": 1,
                "repository_name": "multi-lang",
                "full_name": "acme/multi-lang",
                "owner": "acme",
            }
        ]

    async def fake_token(repository_name, owner=None):
        return {"token": "test-token"}

    async def fake_get_runs(token, owner, repository_name, per_page=10, page=1):
        return {"workflow_runs": [old_run, new_run]}

    summary = asyncio.run(
        reconciliation.sync_recent_failed_runs(
            lookback_runs=10,
            max_runs=10,
            discover=fake_discover,
            get_token=fake_token,
            get_runs=fake_get_runs,
            investigate=fake_investigate,
        )
    )

    assert calls == [2]
    assert summary["investigated"] == 1
    assert any(
        decision["reason"] == "before_reconciliation_baseline"
        for decision in summary["decisions"]
    )


# ---------------------------------------------------------------------------
# 4. Stale recovery
# ---------------------------------------------------------------------------


def test_stale_investigations_are_recovered_but_fresh_ones_are_not(temp_db):
    old = _iso(-3600)
    fresh = _iso()
    investigation_store.record_investigation(
        {
            "repository": "acme/multi-lang",
            "run_id": 1,
            "status": "investigating",
            "received_at": old,
            "updated_at": old,
        }
    )
    investigation_store.record_investigation(
        {
            "repository": "acme/multi-lang",
            "run_id": 2,
            "status": "investigating",
            "received_at": fresh,
            "updated_at": fresh,
        }
    )

    recovered = investigation_store.recover_stale_investigations(stale_seconds=900)

    assert recovered == 1
    stale = investigation_store.get_investigation("acme/multi-lang", 1)
    assert stale["status"] == "recovery_required"
    assert stale["recovery_reason"] == "stale_investigating_recovered_on_startup"
    assert investigation_store.get_investigation("acme/multi-lang", 2)["status"] == "investigating"


# ---------------------------------------------------------------------------
# 5. Claim / race prevention
# ---------------------------------------------------------------------------


def test_only_one_concurrent_claim_wins(temp_db):
    record = {
        "repository": "acme/multi-lang",
        "run_id": 555,
        "workflow_name": "CI",
        "status": "failed",
        "received_at": _iso(),
    }
    results: list[tuple[bool, str]] = []
    lock = threading.Lock()

    def worker():
        claimed, _stored, reason = investigation_store.claim_investigation(record)
        with lock:
            results.append((claimed, reason))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    winners = [item for item in results if item[0] is True]
    assert len(winners) == 1
    assert winners[0][1] == "claimed"
    assert sum(1 for item in results if item[1] == "in_progress") == 7


def test_completed_investigations_are_never_reclaimed(temp_db):
    investigation_store.record_investigation(
        {
            "repository": "acme/multi-lang",
            "run_id": 556,
            "status": "completed",
            "received_at": _iso(),
            "completed_at": _iso(),
        }
    )

    claimed, stored, reason = investigation_store.claim_investigation(
        {"repository": "acme/multi-lang", "run_id": 556, "status": "failure"}
    )

    assert claimed is False
    assert reason == "already_completed"
    assert stored["status"] == "completed"


# ---------------------------------------------------------------------------
# 6. Ecosystem detection
# ---------------------------------------------------------------------------


def test_python_ecosystem_detected_from_real_files():
    detected = ecosystem.detect_ecosystems(
        ["requirements.txt", "src/app.py", "tests/test_app.py"]
    )
    assert detected
    assert detected[0]["id"] == "python"
    assert detected[0]["runner"] == "pytest"
    assert ecosystem.summarize_for_record(detected)["primary_runner"] == "pytest"


def test_node_go_and_rust_ecosystems_detected():
    node = ecosystem.detect_ecosystems(["package.json", "src/index.ts"])
    assert node[0]["id"] == "node"

    go = ecosystem.detect_ecosystems(["go.mod", "cmd/server/main.go"])
    assert go[0]["id"] == "go"

    rust = ecosystem.detect_ecosystems(["Cargo.toml", "src/main.rs"])
    assert rust[0]["id"] == "rust"


def test_workflow_names_do_not_imply_an_ecosystem():
    detected = ecosystem.detect_ecosystems(
        [
            ".github/workflows/python-tests.yml",
            ".github/workflows/node-ci.yaml",
            ".github/workflows/java-build.yml",
        ]
    )
    assert detected == []


def test_unknown_repository_has_no_ecosystem():
    assert ecosystem.detect_ecosystems(["README.md", "docs/guide.txt"]) == []
    assert ecosystem.summarize_for_record([])["primary_runner"] is None


# ---------------------------------------------------------------------------
# 7. Language-aware verification selection
# ---------------------------------------------------------------------------


def test_python_project_uses_pytest(tmp_path: Path):
    (tmp_path / "requirements.txt").write_text("pytest==8.0.0\n", encoding="utf-8")
    (tmp_path / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    plan = verification_manager.detect_verification_plan(tmp_path)

    assert plan["supported"] is True
    assert plan["runner"] == "pytest"
    assert plan["image"] == verification_manager.RUNNER_IMAGES["pytest"]
    assert any("pytest" in part for part in plan["argv"])


def test_node_project_never_uses_pytest(tmp_path: Path):
    (tmp_path / "package.json").write_text('{"name": "demo"}', encoding="utf-8")
    (tmp_path / "index.js").write_text("console.log('hi')\n", encoding="utf-8")

    plan = verification_manager.detect_verification_plan(tmp_path)

    assert plan["supported"] is True
    assert plan["runner"] == "node"
    assert plan["argv"] == ["npm", "test"]
    assert all("pytest" not in part for part in plan["argv"])


def test_explicit_pytest_on_non_python_project_is_unsupported(tmp_path: Path):
    (tmp_path / "package.json").write_text('{"name": "demo"}', encoding="utf-8")

    plan = verification_manager.detect_verification_plan(tmp_path, requested="pytest-q")

    assert plan["supported"] is False
    assert plan["argv"] == []
    assert "no Python project files" in plan["reason"]


def test_unknown_project_reports_verification_unsupported(tmp_path: Path):
    (tmp_path / "README.md").write_text("# docs only\n", encoding="utf-8")

    plan = verification_manager.detect_verification_plan(tmp_path)

    assert plan["supported"] is False
    assert plan["runner"] is None
    assert plan["argv"] == []
    assert "unsupported" in plan["reason"]
