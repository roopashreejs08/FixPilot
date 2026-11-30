"""Safety and behavior tests for the demo-state reset (Stage 5)."""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import investigation_store
import reconciliation
import reset_demo_state


SCHEMA = """
CREATE TABLE investigations (
    inv_key TEXT PRIMARY KEY,
    repository TEXT,
    run_id TEXT,
    run_attempt INTEGER,
    delivery_id TEXT,
    status TEXT,
    received_at TEXT,
    updated_at TEXT,
    record_json TEXT NOT NULL
);
CREATE TABLE repairs (
    repair_id TEXT PRIMARY KEY,
    run_id TEXT,
    repository TEXT,
    status TEXT,
    verified INTEGER,
    human_approved INTEGER,
    publish_status TEXT,
    updated_at TEXT,
    record_json TEXT NOT NULL
);
CREATE TABLE webhook_deliveries (
    delivery_id TEXT PRIMARY KEY,
    event_name TEXT,
    repository TEXT,
    run_id TEXT,
    status TEXT NOT NULL,
    claimed_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 1,
    last_error TEXT
);
"""


def _seed_demo_db(path: Path, investigation_count: int = 2) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(SCHEMA)
        for index in range(investigation_count):
            conn.execute(
                "INSERT INTO investigations (inv_key, repository, run_id, status, record_json)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    f"repo:run-{index}",
                    "acme/demo",
                    str(1000 + index),
                    "completed",
                    '{"run_id": %d, "status": "completed"}' % (1000 + index),
                ),
            )
        conn.execute(
            "INSERT INTO repairs (repair_id, run_id, repository, status, record_json)"
            " VALUES (?, ?, ?, ?, ?)",
            ("repair-1", "1000", "acme/demo", "verified", '{"repair_id": "repair-1"}'),
        )
        conn.execute(
            "INSERT INTO webhook_deliveries (delivery_id, status, claimed_at, updated_at)"
            " VALUES (?, ?, ?, ?)",
            ("delivery-1", "completed", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        conn.commit()
    finally:
        conn.close()


def _counts(path: Path) -> dict:
    conn = sqlite3.connect(str(path))
    try:
        return {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("investigations", "repairs", "webhook_deliveries")
        }
    finally:
        conn.close()


def test_reset_refuses_the_production_database():
    with pytest.raises(reset_demo_state.ResetError):
        reset_demo_state.validate_demo_db(reset_demo_state.FORBIDDEN_DB)

    with pytest.raises(reset_demo_state.ResetError):
        reset_demo_state.validate_demo_db(
            reset_demo_state.BACKEND_DIR / "data" / "some-other.db"
        )


def test_reset_backs_up_then_clears_only_investigations(tmp_path):
    demo_db = tmp_path / "data" / "fixpilot-demo.db"
    backup_dir = tmp_path / "backups"
    _seed_demo_db(demo_db)
    before = _counts(demo_db)

    report = reset_demo_state.reset(demo_db, backup_dir=backup_dir)

    assert report["deleted_investigations"] == before["investigations"]
    assert _counts(demo_db) == {
        "investigations": 0,
        "repairs": before["repairs"],
        "webhook_deliveries": before["webhook_deliveries"],
    }
    assert report["after"]["integrity"] == "ok"
    assert report["github_configuration"]["env_file_present"] in (True, False)

    backup_path = Path(report["backup"]["path"])
    assert backup_path.is_file()
    assert backup_path.parent == backup_dir.resolve()
    assert report["backup"]["integrity"] == "ok"
    assert _counts(backup_path) == before
    assert report["backup"]["counts"] == before


def test_reset_is_idempotent_and_records_reconciliation_baseline(tmp_path):
    demo_db = tmp_path / "fixpilot-demo.db"
    _seed_demo_db(demo_db, investigation_count=1)

    first = reset_demo_state.reset(demo_db, backup_dir=tmp_path / "backups")
    second = reset_demo_state.reset(demo_db, backup_dir=tmp_path / "backups")

    assert first["deleted_investigations"] == 1
    assert second["deleted_investigations"] == 0
    state = reset_demo_state.inspect_db(demo_db)
    assert state["counts"]["investigations"] == 0
    baseline = state["meta"][investigation_store.RECONCILIATION_BASELINE_KEY]
    assert datetime.fromisoformat(baseline) is not None


def test_dry_run_changes_nothing(tmp_path):
    demo_db = tmp_path / "fixpilot-demo.db"
    _seed_demo_db(demo_db, investigation_count=2)
    before = _counts(demo_db)

    report = reset_demo_state.reset(demo_db, dry_run=True)

    assert report["dry_run"] is True
    assert report["backup"] is None
    assert _counts(demo_db) == before


@pytest.fixture
def store_db(monkeypatch, tmp_path):
    db = tmp_path / "fixpilot-reset-metadata.db"
    monkeypatch.setenv("FIXPILOT_DB_PATH", str(db))
    investigation_store.close_store()
    investigation_store.init_store()
    yield db
    investigation_store.close_store()


def test_reconciliation_skips_runs_created_before_the_reset_baseline(store_db):
    baseline = datetime.now(timezone.utc)
    investigation_store.set_meta(
        investigation_store.RECONCILIATION_BASELINE_KEY, baseline.isoformat()
    )
    investigated: list[int] = []

    async def fake_token(repository_name, owner=None):
        return {"token": "test-token"}

    async def fake_runs(token, owner, repository_name, per_page=100, page=1):
        return {
            "workflow_runs": [
                {
                    "id": 111,
                    "name": "Old workflow",
                    "status": "completed",
                    "conclusion": "failure",
                    "created_at": (baseline - timedelta(days=1)).isoformat(),
                    "event": "push",
                    "branch": "main",
                },
                {
                    "id": 222,
                    "name": "New workflow",
                    "status": "completed",
                    "conclusion": "failure",
                    "created_at": (baseline + timedelta(hours=1)).isoformat(),
                    "event": "push",
                    "branch": "main",
                },
            ]
        }

    async def fake_investigate(event, delivery_id):
        investigated.append(event["run_id"])

    summary = asyncio.run(
        reconciliation.sync_recent_failed_runs(
            repositories=[
                {
                    "repository_id": 1,
                    "repository_name": "demo",
                    "full_name": "acme/demo",
                    "owner": "acme",
                }
            ],
            investigate=fake_investigate,
            get_runs=fake_runs,
            get_token=fake_token,
        )
    )

    assert investigated == [222]
    assert summary["baseline"] == baseline.isoformat()
    assert any(
        decision.get("reason") == "before_reconciliation_baseline"
        and decision.get("run_id") == 111
        for decision in summary["decisions"]
    )
