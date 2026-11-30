import json
import os
import random
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_STORED_INVESTIGATIONS = 100

_DB_LOCK = threading.Lock()
_CONN: sqlite3.Connection | None = None

SQLITE_BUSY_MAX_ATTEMPTS = 5
SQLITE_BUSY_BASE_DELAY_SECONDS = 0.05


def _is_transient_sqlite_busy(exc: BaseException) -> bool:
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _run_with_sqlite_busy_retry(op, *, attempts: int = SQLITE_BUSY_MAX_ATTEMPTS):
    last: Exception | None = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            return op()
        except sqlite3.OperationalError as exc:
            last = exc
            if not _is_transient_sqlite_busy(exc) or attempt >= attempts:
                raise
            time.sleep(SQLITE_BUSY_BASE_DELAY_SECONDS * (2 ** (attempt - 1)) + random.uniform(0, 0.02))
    if last:
        raise last
    raise RuntimeError("SQLite operation failed")


def _default_db_path() -> Path:
    base = Path(__file__).resolve().parent / "data"
    base.mkdir(parents=True, exist_ok=True)
    return base / "fixpilot.db"


def _db_path() -> Path:
    p = os.getenv("FIXPILOT_DB_PATH", "").strip()
    if p:
        path = Path(p).expanduser().resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    return _default_db_path()


def _get_conn() -> sqlite3.Connection:
    global _CONN
    if _CONN is not None:
        return _CONN
    conn = sqlite3.connect(str(_db_path()), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS investigations (
            inv_key TEXT PRIMARY KEY,
            repository TEXT,
            run_id TEXT,
            run_attempt INTEGER,
            delivery_id TEXT,
            status TEXT,
            received_at TEXT,
            updated_at TEXT,
            record_json TEXT NOT NULL
        )
        """
    )
    # Additive migration for databases created before run-attempt tracking.
    try:
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(investigations)").fetchall()
        }
        if "run_attempt" not in cols:
            conn.execute("ALTER TABLE investigations ADD COLUMN run_attempt INTEGER")
    except Exception:
        pass
    conn.execute("CREATE INDEX IF NOT EXISTS idx_inv_run ON investigations(repository, run_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_inv_delivery ON investigations(delivery_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_inv_updated ON investigations(updated_at DESC)")
    # Day 8: persist repair records and publication metadata (durable across restarts for publish state).
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS repairs (
            repair_id TEXT PRIMARY KEY,
            run_id TEXT,
            repository TEXT,
            status TEXT,
            verified INTEGER,
            human_approved INTEGER,
            publish_status TEXT,
            updated_at TEXT,
            record_json TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_repairs_run ON repairs(run_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_repairs_updated ON repairs(updated_at DESC)")
    # Day 9 Stage 2: durable webhook delivery deduplication (additive, non-destructive).
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS webhook_deliveries (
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
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_webhook_deliveries_status_claimed ON webhook_deliveries(status, claimed_at)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_webhook_deliveries_updated ON webhook_deliveries(updated_at DESC)"
    )
    # Demo-reset metadata. Kept separate from investigations so resetting history
    # never touches GitHub configuration or repair/publication evidence.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS app_meta (
            key TEXT PRIMARY KEY,
            value TEXT,
            updated_at TEXT
        )
        """
    )
    conn.commit()
    _CONN = conn
    return conn


def init_store() -> None:
    _get_conn()


def _coerce_attempt(value: Any) -> int | None:
    try:
        attempt = int(value)
    except (TypeError, ValueError):
        return None
    return attempt if attempt > 0 else None


def _investigation_key(record: dict) -> str:
    run_id = record.get("run_id")
    repository = record.get("repository") or record.get("full_name") or record.get("repository_full_name")
    if run_id is not None and repository:
        attempt = _coerce_attempt(record.get("run_attempt"))
        # GitHub keeps the same run ID across re-run attempts. Attempts greater
        # than one are distinct investigations; attempt 1 keeps the stable key.
        if attempt and attempt > 1:
            return f"{repository}:{run_id}:attempt-{attempt}"
        return f"{repository}:{run_id}"
    delivery_id = record.get("delivery_id")
    if delivery_id:
        return f"delivery:{delivery_id}"
    return f"tmp:{datetime.now(timezone.utc).timestamp()}:{id(record)}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_to_record(row: sqlite3.Row) -> dict[str, Any]:
    try:
        rec = json.loads(row["record_json"])
        if isinstance(rec, dict):
            rec.pop("_key", None)
            return rec
    except Exception:
        pass
    return {}


def _find_existing_key(conn: sqlite3.Connection, record: dict, key: str) -> str | None:
    # Prefer exact key
    row = conn.execute("SELECT inv_key FROM investigations WHERE inv_key = ?", (key,)).fetchone()
    if row:
        return row["inv_key"]
    run_id = record.get("run_id")
    repository = record.get("repository") or record.get("full_name")
    attempt = _coerce_attempt(record.get("run_attempt"))
    if run_id is not None and repository:
        if attempt and attempt > 1:
            row = conn.execute(
                "SELECT inv_key FROM investigations WHERE repository = ? AND run_id = ? "
                "AND run_attempt = ? ORDER BY updated_at DESC LIMIT 1",
                (str(repository), str(run_id), attempt),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT inv_key FROM investigations WHERE repository = ? AND run_id = ? "
                "AND (run_attempt IS NULL OR run_attempt = 1) "
                "ORDER BY updated_at DESC LIMIT 1",
                (str(repository), str(run_id)),
            ).fetchone()
        if row:
            return row["inv_key"]
    delivery_id = record.get("delivery_id")
    if delivery_id:
        row = conn.execute(
            "SELECT inv_key FROM investigations WHERE delivery_id = ? ORDER BY updated_at DESC LIMIT 1",
            (str(delivery_id),),
        ).fetchone()
        if row:
            return row["inv_key"]
    return None


def _enforce_max(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        DELETE FROM investigations
        WHERE inv_key IN (
            SELECT inv_key FROM investigations
            ORDER BY COALESCE(updated_at, received_at, '') DESC
            LIMIT -1 OFFSET ?
        )
        """,
        (MAX_STORED_INVESTIGATIONS,),
    )


def upsert_investigation(record: dict) -> None:
    key = _investigation_key(record)
    record_copy = dict(record)
    record_copy.pop("_key", None)

    def _op():
        with _DB_LOCK:
            conn = _get_conn()
            try:
                existing_key = _find_existing_key(conn, record_copy, key)
                if existing_key:
                    row = conn.execute("SELECT record_json FROM investigations WHERE inv_key = ?", (existing_key,)).fetchone()
                    existing = {}
                    if row:
                        try:
                            existing = json.loads(row["record_json"]) or {}
                        except Exception:
                            existing = {}
                    merged = {**existing, **record_copy}
                    merged.pop("_key", None)
                    final_key = _investigation_key(merged)
                    # if key changes, move row
                    if final_key != existing_key:
                        conn.execute("DELETE FROM investigations WHERE inv_key = ?", (existing_key,))
                    record_to_store = merged
                    store_key = final_key
                else:
                    record_to_store = record_copy
                    store_key = key

                updated_at = record_to_store.get("completed_at") or record_to_store.get("updated_at") or record_to_store.get("received_at") or _now_iso()
                conn.execute(
                    """
                    INSERT INTO investigations (inv_key, repository, run_id, run_attempt, delivery_id, status, received_at, updated_at, record_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(inv_key) DO UPDATE SET
                        repository=excluded.repository,
                        run_id=excluded.run_id,
                        run_attempt=COALESCE(excluded.run_attempt, investigations.run_attempt),
                        delivery_id=excluded.delivery_id,
                        status=excluded.status,
                        received_at=COALESCE(excluded.received_at, investigations.received_at),
                        updated_at=excluded.updated_at,
                        record_json=excluded.record_json
                    """,
                    (
                        store_key,
                        record_to_store.get("repository") or record_to_store.get("full_name"),
                        str(record_to_store.get("run_id")) if record_to_store.get("run_id") is not None else None,
                        _coerce_attempt(record_to_store.get("run_attempt")),
                        record_to_store.get("delivery_id"),
                        record_to_store.get("status"),
                        record_to_store.get("received_at"),
                        str(updated_at),
                        json.dumps(record_to_store, ensure_ascii=False, default=str),
                    ),
                )
                _enforce_max(conn)
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise

    _run_with_sqlite_busy_retry(_op)


def record_investigation(record: dict) -> None:
    upsert_investigation(record)


def get_investigation_history() -> list[dict]:
    with _DB_LOCK:
        conn = _get_conn()
        rows = conn.execute(
            "SELECT record_json FROM investigations ORDER BY COALESCE(received_at, updated_at, '') DESC, rowid DESC LIMIT ?",
            (MAX_STORED_INVESTIGATIONS,),
        ).fetchall()
    result = []
    for row in rows:
        try:
            rec = json.loads(row["record_json"])
            if isinstance(rec, dict):
                rec.pop("_key", None)
                result.append(rec)
        except Exception:
            continue
    return result


def get_investigation(repository: str, run_id: str | int, run_attempt: int | str | None = None) -> dict | None:
    """Return the stored investigation for a repository + workflow run.

    When ``run_attempt`` is supplied, the lookup is attempt-specific (re-runs of
    the same GitHub run ID are distinct investigations). Without it, the most
    recent attempt is returned for backwards compatibility.
    """
    if not isinstance(repository, str) or not repository.strip():
        return None
    if run_id is None:
        return None
    attempt = _coerce_attempt(run_attempt)
    with _DB_LOCK:
        conn = _get_conn()
        if attempt is not None:
            if attempt > 1:
                row = conn.execute(
                    "SELECT record_json FROM investigations WHERE repository = ? AND run_id = ? "
                    "AND run_attempt = ? ORDER BY COALESCE(updated_at, received_at, '') DESC LIMIT 1",
                    (repository.strip(), str(run_id), attempt),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT record_json FROM investigations WHERE repository = ? AND run_id = ? "
                    "AND (run_attempt IS NULL OR run_attempt = 1) "
                    "ORDER BY COALESCE(updated_at, received_at, '') DESC LIMIT 1",
                    (repository.strip(), str(run_id)),
                ).fetchone()
        else:
            row = conn.execute(
                "SELECT record_json FROM investigations WHERE repository = ? AND run_id = ? "
                "ORDER BY COALESCE(updated_at, received_at, '') DESC LIMIT 1",
                (repository.strip(), str(run_id)),
            ).fetchone()
    if not row:
        return None
    return _row_to_record(row) or None


def find_investigation_by_run_id(run_id: str | int) -> dict | None:
    rid = str(run_id)
    with _DB_LOCK:
        conn = _get_conn()
        row = conn.execute(
            "SELECT record_json FROM investigations WHERE run_id = ? ORDER BY COALESCE(updated_at, received_at, '') DESC LIMIT 1",
            (rid,),
        ).fetchone()
    if not row:
        return None
    try:
        rec = json.loads(row["record_json"])
        if isinstance(rec, dict):
            rec.pop("_key", None)
            return rec
    except Exception:
        return None
    return None

def claim_investigation(
    record: dict,
    *,
    stale_seconds: int = 900,
) -> tuple[bool, dict[str, Any], str]:
    """Atomically claim an investigation before doing any external work.

    Returns ``(claimed, stored_record, reason)``. This is the race guard between
    the webhook path and reconciliation: only one caller can move a run into an
    active ``investigating`` state. Completed runs are never re-claimed, and a
    fresh in-progress run is left alone.
    """
    if not isinstance(record, dict):
        raise ValueError("record must be a dict")
    repository = record.get("repository") or record.get("full_name")
    run_id = record.get("run_id")
    if not repository or run_id is None:
        raise ValueError("repository and run_id are required to claim an investigation")

    now = _now_iso()
    received_at = record.get("received_at") or now
    incoming = dict(record)
    incoming["status"] = "investigating"
    incoming.setdefault("received_at", received_at)
    incoming["updated_at"] = now
    key = _investigation_key(incoming)
    stale_s = max(0, int(stale_seconds))

    def _op() -> tuple[bool, dict[str, Any], str]:
        with _DB_LOCK:
            conn = _get_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing_key = _find_existing_key(conn, incoming, key)
                if not existing_key:
                    conn.execute(
                        """
                        INSERT INTO investigations
                        (inv_key, repository, run_id, run_attempt, delivery_id, status, received_at, updated_at, record_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            key,
                            repository,
                            str(run_id),
                            _coerce_attempt(incoming.get("run_attempt")),
                            incoming.get("delivery_id"),
                            "investigating",
                            received_at,
                            now,
                            json.dumps(incoming, ensure_ascii=False, default=str),
                        ),
                    )
                    conn.commit()
                    return True, incoming, "claimed"

                row = conn.execute(
                    "SELECT record_json FROM investigations WHERE inv_key = ?",
                    (existing_key,),
                ).fetchone()
                existing: dict[str, Any] = {}
                if row:
                    try:
                        existing = json.loads(row["record_json"]) or {}
                    except Exception:
                        existing = {}
                status = str(existing.get("status") or "").strip().lower()

                if status == "completed":
                    conn.commit()
                    return False, existing, "already_completed"

                if status == "investigating":
                    reference = _parse_iso_local(existing.get("updated_at") or existing.get("received_at"))
                    age = (datetime.now(timezone.utc) - reference).total_seconds() if reference else None
                    if age is not None and age < stale_s:
                        conn.commit()
                        return False, existing, "in_progress"
                    reason = "stale_investigating"
                elif status in {"failed", "incomplete", "retrying", "recovery_required"}:
                    reason = "retry_" + status
                else:
                    reason = "retry_unknown_status"

                try:
                    attempts = int(existing.get("attempts") or 0)
                except (TypeError, ValueError):
                    attempts = 0
                merged = {
                    **existing,
                    **incoming,
                    "status": "investigating",
                    "received_at": existing.get("received_at") or received_at,
                    "attempts": attempts + 1,
                    "retry_reason": reason,
                    "previous_status": status or None,
                    "updated_at": now,
                }
                # Preserve any sync_attempts from the caller (reconciliation caps retries).
                if incoming.get("sync_attempts") is not None:
                    merged["sync_attempts"] = incoming["sync_attempts"]
                elif existing.get("sync_attempts") is not None:
                    merged["sync_attempts"] = existing["sync_attempts"]

                store_key = _investigation_key(merged)
                if store_key != existing_key:
                    conn.execute("DELETE FROM investigations WHERE inv_key = ?", (existing_key,))
                conn.execute(
                    """
                    INSERT INTO investigations
                    (inv_key, repository, run_id, run_attempt, delivery_id, status, received_at, updated_at, record_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(inv_key) DO UPDATE SET
                        repository=excluded.repository,
                        run_id=excluded.run_id,
                        run_attempt=COALESCE(excluded.run_attempt, investigations.run_attempt),
                        delivery_id=excluded.delivery_id,
                        status=excluded.status,
                        received_at=COALESCE(excluded.received_at, investigations.received_at),
                        updated_at=excluded.updated_at,
                        record_json=excluded.record_json
                    """,
                    (
                        store_key,
                        merged.get("repository") or repository,
                        str(merged.get("run_id") if merged.get("run_id") is not None else run_id),
                        _coerce_attempt(merged.get("run_attempt")),
                        merged.get("delivery_id"),
                        "investigating",
                        merged.get("received_at") or received_at,
                        now,
                        json.dumps(merged, ensure_ascii=False, default=str),
                    ),
                )
                conn.commit()
                return True, merged, reason
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise

    return _run_with_sqlite_busy_retry(_op)


def _parse_iso_local(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def recover_stale_investigations(stale_seconds: int = 900) -> int:
    """Mark investigations abandoned mid-flight as ``recovery_required``.

    Called on startup so a crash/restart never leaves rows stuck in
    ``investigating``. Reconciliation will then retry them.
    """
    from datetime import timedelta

    cutoff = (
        datetime.now(timezone.utc) - timedelta(seconds=max(0, int(stale_seconds)))
    ).isoformat()
    now = _now_iso()
    recovered = 0

    def _op() -> int:
        nonlocal recovered
        with _DB_LOCK:
            conn = _get_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    "SELECT inv_key, record_json FROM investigations WHERE status = 'investigating'"
                ).fetchall()
                for row in rows:
                    try:
                        rec = json.loads(row["record_json"]) or {}
                    except Exception:
                        rec = {}
                    reference = rec.get("updated_at") or rec.get("received_at") or ""
                    if reference and str(reference) >= cutoff:
                        continue
                    rec.update(
                        {
                            "status": "recovery_required",
                            "recovery_reason": "stale_investigating_recovered_on_startup",
                            "error": rec.get("error")
                            or "Investigation was interrupted (backend restart or task cancellation).",
                            "recovered_at": now,
                            "updated_at": now,
                        }
                    )
                    conn.execute(
                        "UPDATE investigations SET status = ?, updated_at = ?, record_json = ? WHERE inv_key = ?",
                        ("recovery_required", now, json.dumps(rec, ensure_ascii=False, default=str), row["inv_key"]),
                    )
                    recovered += 1
                conn.commit()
                return recovered
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise

    return _run_with_sqlite_busy_retry(_op)


RECONCILIATION_BASELINE_KEY = "reconciliation_since"


def set_meta(key: str, value: str) -> None:
    """Store a small operational value (never secrets) in the database."""
    if not key:
        return

    def _op() -> None:
        with _DB_LOCK:
            conn = _get_conn()
            try:
                conn.execute(
                    """
                    INSERT INTO app_meta (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value=excluded.value,
                        updated_at=excluded.updated_at
                    """,
                    (str(key), str(value), _now_iso()),
                )
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise

    _run_with_sqlite_busy_retry(_op)


def get_meta(key: str, default: str | None = None) -> str | None:
    if not key:
        return default
    try:
        with _DB_LOCK:
            conn = _get_conn()
            row = conn.execute(
                "SELECT value FROM app_meta WHERE key = ?", (str(key),)
            ).fetchone()
    except Exception:
        return default
    if not row:
        return default
    value = row["value"]
    return value if value is not None else default


def clear_investigation_history(*, since: str | None = None) -> int:
    """Delete investigation rows only (used by the demo reset script).

    ``since`` optionally records a reconciliation baseline so GitHub
    reconciliation does not immediately backfill the runs that were just
    cleared. Repair evidence, webhook dedupe rows and configuration are
    intentionally preserved.
    """
    def _op() -> int:
        with _DB_LOCK:
            conn = _get_conn()
            try:
                cur = conn.execute("DELETE FROM investigations")
                if since:
                    conn.execute(
                        """
                        INSERT INTO app_meta (key, value, updated_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET
                            value=excluded.value,
                            updated_at=excluded.updated_at
                        """,
                        (RECONCILIATION_BASELINE_KEY, str(since), _now_iso()),
                    )
                conn.commit()
                return int(cur.rowcount or 0)
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise

    return _run_with_sqlite_busy_retry(_op)


def count_investigations() -> int:
    with _DB_LOCK:
        conn = _get_conn()
        row = conn.execute("SELECT COUNT(*) AS n FROM investigations").fetchone()
    return int(row["n"] if row else 0)


# ============================================================
# Day 8: repair/publication metadata persistence (SQLite)
# ============================================================

def _repair_row_to_record(row: sqlite3.Row) -> dict[str, Any]:
    try:
        rec = json.loads(row["record_json"])
        if isinstance(rec, dict):
            return rec
    except Exception:
        pass
    return {}


def save_repair_record(record: dict[str, Any]) -> None:
    if not isinstance(record, dict) or not record.get("repair_id"):
        return
    rec = dict(record)

    def _op():
        with _DB_LOCK:
            conn = _get_conn()
            try:
                conn.execute(
                    """
                    INSERT INTO repairs (repair_id, run_id, repository, status, verified, human_approved, publish_status, updated_at, record_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(repair_id) DO UPDATE SET
                        run_id=excluded.run_id,
                        repository=excluded.repository,
                        status=excluded.status,
                        verified=excluded.verified,
                        human_approved=excluded.human_approved,
                        publish_status=excluded.publish_status,
                        updated_at=excluded.updated_at,
                        record_json=excluded.record_json
                    """,
                    (
                        rec.get("repair_id"),
                        str(rec.get("run_id")) if rec.get("run_id") is not None else None,
                        rec.get("repository"),
                        rec.get("status"),
                        1 if rec.get("verified") is True else (0 if rec.get("verified") is False else None),
                        1 if rec.get("human_approved") is True else (0 if rec.get("human_approved") is False else None),
                        rec.get("publish_status"),
                        rec.get("updated_at") or _now_iso(),
                        json.dumps(rec, ensure_ascii=False, default=str),
                    ),
                )
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise

    _run_with_sqlite_busy_retry(_op)


def get_repair_record(repair_id: str) -> dict[str, Any] | None:
    if not repair_id:
        return None
    with _DB_LOCK:
        conn = _get_conn()
        row = conn.execute("SELECT record_json FROM repairs WHERE repair_id = ?", (repair_id,)).fetchone()
    return _repair_row_to_record(row) if row else None


def list_repair_records(run_id: str | int | None = None) -> list[dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_conn()
        if run_id is not None:
            rows = conn.execute(
                "SELECT record_json FROM repairs WHERE run_id = ? ORDER BY COALESCE(updated_at, '') DESC, rowid DESC",
                (str(run_id),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT record_json FROM repairs ORDER BY COALESCE(updated_at, '') DESC, rowid DESC LIMIT 100"
            ).fetchall()
    out = []
    for row in rows:
        rec = _repair_row_to_record(row)
        if rec:
            out.append(rec)
    return out


# ------------------------------------------------------------
# Day 9 Stage 2: durable webhook delivery deduplication
# ------------------------------------------------------------

WEBHOOK_DELIVERY_STALE_PROCESSING_SECONDS = int(
    os.getenv("FIXPILOT_WEBHOOK_DELIVERY_STALE_SECONDS", "900").strip() or "900"
)


def close_store() -> None:
    """Close the shared SQLite connection (test/restart simulation helper)."""
    global _CONN
    with _DB_LOCK:
        conn = _CONN
        _CONN = None
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def claim_webhook_delivery(
    delivery_id: str,
    *,
    event_name: str | None = None,
    repository: str | None = None,
    run_id: Any = None,
    stale_seconds: int | None = None,
) -> bool:
    """Atomically claim a webhook delivery for processing.

    Returns True if this caller claimed it (process now), False if duplicate/already handled.
    Raises ValueError if delivery_id is missing/invalid.
    """
    if not isinstance(delivery_id, str) or not delivery_id.strip():
        raise ValueError("Missing delivery ID")
    delivery_id = delivery_id.strip()
    now = _now_iso()
    stale_s = WEBHOOK_DELIVERY_STALE_PROCESSING_SECONDS if stale_seconds is None else int(stale_seconds)
    # Compute stale cutoff as ISO-ish by comparing seconds via datetime when possible.
    try:
        from datetime import timedelta
        stale_cutoff = (datetime.now(timezone.utc) - timedelta(seconds=max(0, stale_s))).isoformat()
    except Exception:
        stale_cutoff = now

    run_id_s = str(run_id) if run_id is not None else None

    def _op() -> bool:
        with _DB_LOCK:
            conn = _get_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                # Fast path: insert new delivery as processing.
                try:
                    conn.execute(
                        """
                        INSERT INTO webhook_deliveries
                        (delivery_id, event_name, repository, run_id, status, claimed_at, updated_at, completed_at, attempt_count, last_error)
                        VALUES (?, ?, ?, ?, 'processing', ?, ?, NULL, 1, NULL)
                        """,
                        (delivery_id, event_name, repository, run_id_s, now, now),
                    )
                    conn.commit()
                    return True
                except sqlite3.IntegrityError:
                    pass

                row = conn.execute(
                    "SELECT status, claimed_at, attempt_count FROM webhook_deliveries WHERE delivery_id = ?",
                    (delivery_id,),
                ).fetchone()
                if row is None:
                    conn.commit()
                    return False
                status = (row["status"] or "").strip().lower()
                if status == "completed":
                    conn.commit()
                    return False
                if status == "failed":
                    # Recoverable state: allow an explicit retry (GitHub redelivery or
                    # reconciliation) to reclaim the same delivery. Exactly-one
                    # investigation is still guaranteed by the repository+run upsert key.
                    cur = conn.execute(
                        """
                        UPDATE webhook_deliveries
                        SET status='processing', claimed_at=?, updated_at=?,
                            event_name=COALESCE(?, event_name),
                            repository=COALESCE(?, repository),
                            run_id=COALESCE(?, run_id),
                            attempt_count=COALESCE(attempt_count, 1) + 1,
                            last_error=NULL
                        WHERE delivery_id=? AND status='failed'
                        """,
                        (now, now, event_name, repository, run_id_s, delivery_id),
                    )
                    conn.commit()
                    return cur.rowcount > 0
                if status == "processing":
                    claimed_at = row["claimed_at"] or ""
                    # Reclaim only if stale (crash recovery). String ISO compare works for UTC ISO timestamps.
                    if claimed_at and claimed_at < stale_cutoff:
                        cur = conn.execute(
                            """
                            UPDATE webhook_deliveries
                            SET status='processing', claimed_at=?, updated_at=?,
                                event_name=COALESCE(?, event_name),
                                repository=COALESCE(?, repository),
                                run_id=COALESCE(?, run_id),
                                attempt_count=COALESCE(attempt_count, 1) + 1,
                                last_error=NULL
                            WHERE delivery_id=? AND status='processing'
                            """,
                            (now, now, event_name, repository, run_id_s, delivery_id),
                        )
                        conn.commit()
                        return cur.rowcount > 0
                    conn.commit()
                    return False
                # Unknown status: be safe and do not duplicate-process.
                conn.commit()
                return False
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise

    return _run_with_sqlite_busy_retry(_op)


def mark_webhook_delivery_completed(
    delivery_id: str,
    *,
    event_name: str | None = None,
    repository: str | None = None,
    run_id: Any = None,
) -> None:
    if not isinstance(delivery_id, str) or not delivery_id.strip():
        return
    delivery_id = delivery_id.strip()
    now = _now_iso()
    run_id_s = str(run_id) if run_id is not None else None

    def _op():
        with _DB_LOCK:
            conn = _get_conn()
            try:
                conn.execute(
                    """
                    INSERT INTO webhook_deliveries
                    (delivery_id, event_name, repository, run_id, status, claimed_at, updated_at, completed_at, attempt_count, last_error)
                    VALUES (?, ?, ?, ?, 'completed', ?, ?, ?, 1, NULL)
                    ON CONFLICT(delivery_id) DO UPDATE SET
                        status='completed',
                        updated_at=excluded.updated_at,
                        completed_at=COALESCE(excluded.completed_at, webhook_deliveries.completed_at),
                        event_name=COALESCE(excluded.event_name, webhook_deliveries.event_name),
                        repository=COALESCE(excluded.repository, webhook_deliveries.repository),
                        run_id=COALESCE(excluded.run_id, webhook_deliveries.run_id),
                        last_error=NULL
                    """,
                    (delivery_id, event_name, repository, run_id_s, now, now, now),
                )
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise

    _run_with_sqlite_busy_retry(_op)


def mark_webhook_delivery_failed(
    delivery_id: str,
    *,
    error: str | None = None,
    event_name: str | None = None,
    repository: str | None = None,
    run_id: Any = None,
) -> None:
    if not isinstance(delivery_id, str) or not delivery_id.strip():
        return
    delivery_id = delivery_id.strip()
    now = _now_iso()
    run_id_s = str(run_id) if run_id is not None else None
    err = (error or "")[:500] if isinstance(error, str) else None

    def _op():
        with _DB_LOCK:
            conn = _get_conn()
            try:
                conn.execute(
                    """
                    INSERT INTO webhook_deliveries
                    (delivery_id, event_name, repository, run_id, status, claimed_at, updated_at, completed_at, attempt_count, last_error)
                    VALUES (?, ?, ?, ?, 'failed', ?, ?, NULL, 1, ?)
                    ON CONFLICT(delivery_id) DO UPDATE SET
                        status='failed',
                        updated_at=excluded.updated_at,
                        event_name=COALESCE(excluded.event_name, webhook_deliveries.event_name),
                        repository=COALESCE(excluded.repository, webhook_deliveries.repository),
                        run_id=COALESCE(excluded.run_id, webhook_deliveries.run_id),
                        last_error=COALESCE(excluded.last_error, webhook_deliveries.last_error)
                    """,
                    (delivery_id, event_name, repository, run_id_s, now, now, err),
                )
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise

    _run_with_sqlite_busy_retry(_op)


def recover_stale_webhook_deliveries(stale_seconds: int | None = None) -> int:
    """Mark abandoned ``processing`` deliveries as recoverable ``failed`` rows.

    A delivery left in ``processing`` means the backend stopped mid-investigation
    (crash/restart). Without recovery it blocks retries forever. Returns the
    number of rows recovered.
    """
    from datetime import timedelta

    stale_s = (
        WEBHOOK_DELIVERY_STALE_PROCESSING_SECONDS
        if stale_seconds is None
        else int(stale_seconds)
    )
    cutoff = (
        datetime.now(timezone.utc) - timedelta(seconds=max(0, stale_s))
    ).isoformat()
    now = _now_iso()

    def _op() -> int:
        with _DB_LOCK:
            conn = _get_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    """
                    UPDATE webhook_deliveries
                    SET status='failed',
                        updated_at=?,
                        last_error=COALESCE(last_error, 'stale_processing_recovered')
                    WHERE status='processing' AND COALESCE(claimed_at, '') < ?
                    """,
                    (now, cutoff),
                )
                conn.commit()
                return int(cur.rowcount or 0)
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise

    return _run_with_sqlite_busy_retry(_op)


def get_webhook_delivery(delivery_id: str) -> dict[str, Any] | None:
    if not isinstance(delivery_id, str) or not delivery_id.strip():
        return None
    with _DB_LOCK:
        conn = _get_conn()
        row = conn.execute(
            "SELECT delivery_id, event_name, repository, run_id, status, claimed_at, updated_at, completed_at, attempt_count, last_error FROM webhook_deliveries WHERE delivery_id = ?",
            (delivery_id.strip(),),
        ).fetchone()
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}
