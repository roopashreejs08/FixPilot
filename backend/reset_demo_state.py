"""Back up and reset the FixPilot demo database investigation history.

What this script does
---------------------
1. Refuses to run against anything except a file named ``fixpilot-demo.db``
   (the production database ``fixpilot.db`` is explicitly forbidden).
2. Takes a consistent online SQLite backup into ``backend/data/backups`` and
   verifies the backup's integrity and row counts before deleting anything.
3. Deletes investigation rows only. Repairs/publication evidence, webhook
   deduplication rows, and GitHub App configuration are left untouched.
4. Stores a reconciliation baseline so the periodic GitHub reconciliation loop
   does not immediately re-import the runs that were just cleared. Newly
   created workflow runs are still investigated normally.

Usage (from ``backend``)::

    .\\.venv\\Scripts\\python.exe reset_demo_state.py --dry-run
    .\\.venv\\Scripts\\python.exe reset_demo_state.py
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
DATA_DIR = BACKEND_DIR / "data"
DEFAULT_DEMO_DB = DATA_DIR / "fixpilot-demo.db"
FORBIDDEN_DB = DATA_DIR / "fixpilot.db"
BACKUP_DIR = DATA_DIR / "backups"
DEMO_DB_NAME = "fixpilot-demo.db"
BASELINE_KEY = "reconciliation_since"
COUNTED_TABLES = ("investigations", "repairs", "webhook_deliveries")


class ResetError(RuntimeError):
    """Raised when the reset cannot be performed safely."""


def resolve_db_path(cli_value: str | None = None) -> Path:
    raw = (cli_value or os.getenv("FIXPILOT_DB_PATH") or "").strip()
    path = Path(raw).expanduser() if raw else DEFAULT_DEMO_DB
    if not path.is_absolute():
        path = BACKEND_DIR / path
    return path.resolve()


def validate_demo_db(path: Path) -> None:
    if path.name.lower() != DEMO_DB_NAME:
        raise ResetError(
            f"Refusing to reset '{path.name}': only '{DEMO_DB_NAME}' may be cleared."
        )
    if path == FORBIDDEN_DB.resolve():
        raise ResetError("Refusing to touch the original fixpilot.db database.")
    if not path.is_file():
        raise ResetError(f"Demo database not found: {path}")


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=10)
    conn.execute("PRAGMA busy_timeout=10000")
    conn.row_factory = sqlite3.Row
    return conn


def inspect_db(path: Path) -> dict:
    conn = _connect(path)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        counts = {}
        for table in COUNTED_TABLES:
            if table in tables:
                counts[table] = int(
                    conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                )
            else:
                counts[table] = 0
        meta = {}
        if "app_meta" in tables:
            meta = {
                row["key"]: row["value"]
                for row in conn.execute("SELECT key, value FROM app_meta")
            }
        return {
            "path": str(path),
            "integrity": integrity,
            "tables": sorted(tables),
            "counts": counts,
            "meta": meta,
        }
    finally:
        conn.close()


def backup_database(source: Path, backup_dir: Path = BACKUP_DIR) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    destination = backup_dir / f"fixpilot-demo-backup-{stamp}.db"

    source_conn = _connect(source)
    try:
        destination_conn = sqlite3.connect(str(destination))
        try:
            source_conn.backup(destination_conn)
        finally:
            destination_conn.close()
    finally:
        source_conn.close()

    return destination


def _github_configuration() -> dict:
    """Report configuration presence only; never print values or secrets."""
    env_file = BACKEND_DIR / ".env"
    env: dict[str, str] = {}
    if env_file.is_file():
        try:
            from dotenv import dotenv_values

            env = {
                key: str(value)
                for key, value in dotenv_values(env_file).items()
                if value is not None
            }
        except Exception:
            env = {}

    def _value(name: str) -> str:
        return (os.getenv(name) or env.get(name) or "").strip()

    key_path_raw = _value("GITHUB_PRIVATE_KEY_PATH")
    key_path = Path(key_path_raw) if key_path_raw else None
    if key_path is not None and not key_path.is_absolute():
        key_path = (BACKEND_DIR / key_path).resolve()

    return {
        "env_file_present": env_file.is_file(),
        "github_app_id_configured": bool(_value("GITHUB_APP_ID")),
        "github_private_key_present": bool(key_path and key_path.is_file()),
        "gemini_key_configured": bool(_value("GEMINI_API_KEY")),
    }


def reset(demo_db: Path, *, dry_run: bool = False, backup_dir: Path = BACKUP_DIR) -> dict:
    validate_demo_db(demo_db)
    before = inspect_db(demo_db)

    report: dict = {
        "database": str(demo_db),
        "dry_run": dry_run,
        "backup": None,
        "deleted_investigations": 0,
        "before": before,
        "after": None,
        "github_configuration": _github_configuration(),
    }

    if dry_run:
        return report

    backup = backup_database(demo_db, backup_dir)
    backup_state = inspect_db(backup)
    if backup_state["integrity"] != "ok":
        raise ResetError(f"Backup failed integrity check: {backup}")
    if backup_state["counts"] != before["counts"]:
        raise ResetError(
            "Backup row counts do not match the source database; refusing to delete."
        )
    report["backup"] = {
        "path": str(backup),
        "integrity": backup_state["integrity"],
        "counts": backup_state["counts"],
    }

    baseline = datetime.now(timezone.utc).isoformat()
    conn = _connect(demo_db)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_meta (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at TEXT
            )
            """
        )
        deleted = conn.execute("DELETE FROM investigations").rowcount or 0
        conn.execute(
            """
            INSERT INTO app_meta (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value=excluded.value,
                updated_at=excluded.updated_at
            """,
            (BASELINE_KEY, baseline, baseline),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    after = inspect_db(demo_db)
    report["deleted_investigations"] = int(deleted)
    report["baseline"] = baseline
    report["after"] = after

    if after["counts"]["investigations"] != 0:
        raise ResetError("Investigation rows remain after reset.")
    for table in ("repairs", "webhook_deliveries"):
        if after["counts"][table] != before["counts"][table]:
            raise ResetError(f"Reset unexpectedly modified the '{table}' table.")
    if after["integrity"] != "ok":
        raise ResetError("Demo database failed integrity check after reset.")

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db",
        help=(
            "Path to the demo database. Defaults to FIXPILOT_DB_PATH or "
            "backend/data/fixpilot-demo.db. Only a file named fixpilot-demo.db "
            "is accepted."
        ),
    )
    parser.add_argument(
        "--backup-dir",
        default=str(BACKUP_DIR),
        help="Directory that receives the verified backup.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report counts and configuration without backing up or deleting.",
    )
    args = parser.parse_args(argv)

    try:
        report = reset(
            resolve_db_path(args.db),
            dry_run=args.dry_run,
            backup_dir=Path(args.backup_dir).resolve(),
        )
    except ResetError as exc:
        print(f"RESET REFUSED: {exc}", file=sys.stderr)
        return 2

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
