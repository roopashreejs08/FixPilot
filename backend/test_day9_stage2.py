"""
Focused Day 9 Stage 2 tests:
- durable webhook delivery deduplication (SQLite, atomic, restart/recovery-safe behavior)
- restart-safe repair persistence/hydration for repair flows
- investigation upsert remains one-per-run (no duplicates)

Uses temporary SQLite databases and mocks external APIs. Does NOT use real PR #1.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import investigation_store
import publish_manager
import repair_manager
import webhook_handler


@pytest.fixture
def temp_db(monkeypatch, tmp_path):
    db = tmp_path / "fixpilot-stage2.db"
    monkeypatch.setenv("FIXPILOT_DB_PATH", str(db))
    investigation_store.close_store()
    repair_manager._repairs.clear()
    investigation_store.init_store()
    yield db
    repair_manager._repairs.clear()
    investigation_store.close_store()


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


# ------------------------------------------------------------
# Webhook deduplication (durable, atomic, restart-safe)
# ------------------------------------------------------------


def test_first_delivery_claimed_and_duplicate_rejected(temp_db):
    assert webhook_handler.claim_delivery("del-1", event_name="workflow_run", repository="o/r", run_id=1) is True
    assert webhook_handler.claim_delivery("del-1", event_name="workflow_run", repository="o/r", run_id=1) is False


def test_duplicate_rejected_after_store_reinitialization(temp_db):
    assert webhook_handler.claim_delivery("del-restart", event_name="workflow_run", repository="o/r", run_id=2) is True
    # Simulate backend restart: close connection and clear in-memory repair cache (webhook claim is durable).
    investigation_store.close_store()
    investigation_store.init_store()
    assert webhook_handler.claim_delivery("del-restart", event_name="workflow_run", repository="o/r", run_id=2) is False


def test_different_delivery_ids_are_accepted(temp_db):
    assert webhook_handler.claim_delivery("del-a", event_name="workflow_run") is True
    assert webhook_handler.claim_delivery("del-b", event_name="workflow_run") is True


def test_concurrent_claims_same_delivery_allow_only_one_winner(temp_db):
    delivery_id = "del-concurrent"
    results: list[bool] = []
    lock = threading.Lock()
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait(timeout=5)
        ok = webhook_handler.claim_delivery(delivery_id, event_name="workflow_run", repository="o/r", run_id=9)
        with lock:
            results.append(ok)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert sorted(results) == [False, False, False, False, False, False, False, True]
    rec = investigation_store.get_webhook_delivery(delivery_id)
    assert rec is not None
    assert rec["status"] == "processing"


def test_failed_delivery_has_explicit_recoverable_state_and_can_be_retried(temp_db):
    assert webhook_handler.claim_delivery("del-fail", event_name="workflow_run", repository="o/r", run_id=3) is True
    webhook_handler.fail_delivery("del-fail", error="simulated investigation failure", event_name="workflow_run", repository="o/r", run_id=3)
    rec = investigation_store.get_webhook_delivery("del-fail")
    assert rec is not None
    assert rec["status"] == "failed"
    assert "simulated" in (rec.get("last_error") or "")
    # A failed delivery is recoverable: the same delivery ID may be retried
    # (e.g. GitHub redelivery). Exactly-one investigation is still enforced by
    # the repository+run_id upsert key, not by blocking the retry.
    assert webhook_handler.claim_delivery("del-fail", event_name="workflow_run", repository="o/r", run_id=3) is True
    retried = investigation_store.get_webhook_delivery("del-fail")
    assert retried is not None
    assert retried["status"] == "processing"
    assert int(retried.get("attempt_count") or 0) >= 2


def test_stale_processing_record_follows_recovery_policy(temp_db):
    # Insert a stale processing row directly (simulates crash mid-processing).
    stale = datetime.now(timezone.utc) - timedelta(hours=2)
    conn = investigation_store._get_conn()
    with investigation_store._DB_LOCK:
        conn.execute(
            """
            INSERT INTO webhook_deliveries
            (delivery_id, event_name, repository, run_id, status, claimed_at, updated_at, completed_at, attempt_count, last_error)
            VALUES (?, 'workflow_run', 'o/r', '5', 'processing', ?, ?, NULL, 1, NULL)
            """,
            ("del-stale", _iso(stale), _iso(stale)),
        )
        conn.commit()
    assert investigation_store.claim_webhook_delivery("del-stale", stale_seconds=60) is True
    rec = investigation_store.get_webhook_delivery("del-stale")
    assert rec is not None
    assert rec["status"] == "processing"
    assert int(rec.get("attempt_count") or 0) >= 2


def test_completed_delivery_never_reprocessed(temp_db):
    assert webhook_handler.claim_delivery("del-done", event_name="workflow_run", repository="o/r", run_id=6) is True
    webhook_handler.complete_delivery("del-done", event_name="workflow_run", repository="o/r", run_id=6)
    assert webhook_handler.claim_delivery("del-done", event_name="workflow_run", repository="o/r", run_id=6) is False
    investigation_store.close_store()
    investigation_store.init_store()
    assert webhook_handler.claim_delivery("del-done", event_name="workflow_run", repository="o/r", run_id=6) is False


def test_signature_verification_still_works(monkeypatch):
    # Signature verification is independent of dedupe/storage; preserve behavior.
    monkeypatch.setattr(webhook_handler, "WEBHOOK_SECRET", "test-secret")
    payload = b'{"action":"completed"}'
    sig = "sha256=" + __import__("hmac").new(b"test-secret", payload, __import__("hashlib").sha256).hexdigest()
    assert webhook_handler.verify_signature(payload, sig) is True
    assert webhook_handler.verify_signature(payload, "sha256=bad") is False
    monkeypatch.setattr(webhook_handler, "WEBHOOK_SECRET", "")
    assert webhook_handler.verify_signature(payload, sig) is False


def test_duplicate_webhook_delivery_does_not_create_duplicate_investigation_records(temp_db):
    # Durable delivery dedupe prevents processing the same delivery twice; investigation storage
    # remains one-per-run (upsert in place) as an additional safety invariant.
    run_id = 777
    repo = "example-owner/example-repo"
    inv = {"repository": repo, "run_id": run_id, "delivery_id": "del-inv", "status": "completed", "diagnosis": {"summary": "a"}}
    investigation_store.record_investigation(inv)
    investigation_store.record_investigation({**inv, "delivery_id": "del-inv-2", "diagnosis": {"summary": "b"}})
    history = investigation_store.get_investigation_history()
    matches = [r for r in history if str(r.get("run_id")) == str(run_id) and r.get("repository") == repo]
    assert len(matches) == 1
    assert matches[0].get("diagnosis", {}).get("summary") == "b"
    found = investigation_store.find_investigation_by_run_id(run_id)
    assert found is not None
    assert found.get("repository") == repo
    # Same delivery cannot be claimed twice.
    assert webhook_handler.claim_delivery("del-inv-once", event_name="workflow_run", repository=repo, run_id=run_id) is True
    assert webhook_handler.claim_delivery("del-inv-once", event_name="workflow_run", repository=repo, run_id=run_id) is False


# ------------------------------------------------------------
# Repair persistence and restart recovery
# ------------------------------------------------------------


def _repair_record(tmp_path: Path, **overrides):
    wt = tmp_path / "wt"
    wt.mkdir(exist_ok=True)
    (wt / ".git").mkdir(exist_ok=True)
    rec = {
        "repair_id": "repair_stage2_test",
        "run_id": 12345,
        "repository": "example-owner/example-repo",
        "commit_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "base_branch": "main",
        "branch": "fixpilot/repair-12345-aaaaaaa-test01",
        "worktree_path": str(wt),
        "status": "proposed",
        "verified": False,
        "human_approved": False,
        "publish_status": None,
        "pr_url": None,
        "pr_number": None,
        "last_verification": None,
        "ci_status": None,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    rec.update(overrides)
    return rec


def test_repair_persists_and_is_retrievable_after_restart(temp_db, tmp_path):
    rec = _repair_record(tmp_path)
    repair_manager._record_repair(rec)
    # Simulate restart: clear memory cache and reopen DB connection.
    repair_manager._repairs.clear()
    investigation_store.close_store()
    investigation_store.init_store()
    loaded = repair_manager.get_repair(rec["repair_id"])
    assert loaded is not None
    assert loaded["repair_id"] == rec["repair_id"]
    assert loaded["repository"] == rec["repository"]
    listed = repair_manager.list_repairs()
    assert any(r.get("repair_id") == rec["repair_id"] for r in listed)
    listed_by_run = repair_manager.list_repairs(run_id=12345)
    assert any(r.get("repair_id") == rec["repair_id"] for r in listed_by_run)


def test_repair_preserves_verification_approval_publish_pr_ci_after_restart(temp_db, tmp_path):
    rec = _repair_record(
        tmp_path,
        status="verified",
        verified=True,
        human_approved=True,
        approved_at=datetime.now(timezone.utc).isoformat(),
        publish_status="published",
        published=True,
        pr_url="https://example.invalid/pr/1",
        pr_number=1,
        pr_head_sha="deadbeef",
        ci_status={"state": "success", "aggregate": "success"},
        last_verification={"verified": True, "status": "verified", "command": {"display": "pytest -q"}},
    )
    investigation_store.save_repair_record(rec)
    repair_manager._repairs.clear()
    investigation_store.close_store()
    investigation_store.init_store()
    loaded = repair_manager.get_repair(rec["repair_id"])
    assert loaded is not None
    assert loaded["verified"] is True
    assert loaded["human_approved"] is True
    assert loaded["publish_status"] == "published"
    assert loaded["pr_url"] == "https://example.invalid/pr/1"
    assert loaded["pr_number"] == 1
    assert loaded["ci_status"]["state"] == "success"
    assert (loaded.get("last_verification") or {}).get("verified") is True


def test_unverified_repair_cannot_publish_after_restart(temp_db, tmp_path):
    rec = _repair_record(tmp_path, verified=False, human_approved=True, last_verification={"verified": False})
    investigation_store.save_repair_record(rec)
    repair_manager._repairs.clear()
    investigation_store.close_store()
    investigation_store.init_store()
    loaded = repair_manager.get_repair(rec["repair_id"])
    assert loaded is not None
    ok, reason = publish_manager.can_publish_repair(loaded)
    assert ok is False
    assert "verified" in (reason or "").lower() or "unverified" in (reason or "").lower()


def test_unapproved_repair_cannot_publish_after_restart(temp_db, tmp_path):
    rec = _repair_record(
        tmp_path,
        verified=True,
        human_approved=False,
        status="verified",
        last_verification={"verified": True, "status": "verified"},
    )
    investigation_store.save_repair_record(rec)
    repair_manager._repairs.clear()
    investigation_store.close_store()
    investigation_store.init_store()
    loaded = repair_manager.get_repair(rec["repair_id"])
    ok, reason = publish_manager.can_publish_repair(loaded)
    assert ok is False
    assert "approval" in (reason or "").lower()


def test_published_repair_cannot_be_published_again_after_restart(temp_db, tmp_path, monkeypatch):
    rec = _repair_record(
        tmp_path,
        verified=True,
        human_approved=True,
        status="verified",
        publish_status="published",
        pr_url="https://example.invalid/pr/2",
        pr_number=2,
        last_verification={"verified": True, "status": "verified"},
    )
    investigation_store.save_repair_record(rec)
    repair_manager._repairs.clear()
    investigation_store.close_store()
    investigation_store.init_store()

    # Idempotent: existing published repair should return without pushing/creating a new PR.
    async def _no_call(*args, **kwargs):
        raise AssertionError("external publish operations must not run for already-published repair")

    monkeypatch.setattr(publish_manager, "get_installation_access_token", _no_call)
    monkeypatch.setattr(publish_manager, "_ensure_worktree_committed", _no_call)
    monkeypatch.setattr(publish_manager, "_push_branch", _no_call)
    out = asyncio.run(publish_manager.publish_repair(rec["repair_id"]))
    assert out.get("publish_status") == "published"
    assert out.get("pr_number") == 2
    assert "already" in (out.get("publish_message") or "").lower()


def test_reject_and_cancel_restrictions_work_after_restart(temp_db, tmp_path):
    published = _repair_record(
        tmp_path,
        repair_id="repair_pub_restrict",
        verified=True,
        human_approved=True,
        publish_status="published",
        pr_url="https://example.invalid/pr/3",
    )
    investigation_store.save_repair_record(published)
    repair_manager._repairs.clear()
    investigation_store.close_store()
    investigation_store.init_store()
    with pytest.raises(ValueError):
        repair_manager.reject_repair("repair_pub_restrict")
    with pytest.raises(ValueError):
        repair_manager.cancel_repair("repair_pub_restrict")


def test_approval_restriction_for_failed_state_after_restart(temp_db, tmp_path):
    failed = _repair_record(tmp_path, repair_id="repair_failed_state", status="failed", verified=False, human_approved=False)
    investigation_store.save_repair_record(failed)
    repair_manager._repairs.clear()
    investigation_store.close_store()
    investigation_store.init_store()
    with pytest.raises(ValueError):
        repair_manager.approve_repair("repair_failed_state")
