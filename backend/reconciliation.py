"""GitHub-backed reconciliation for missed workflow_run webhooks.

GitHub does not retry a webhook delivery that failed because the receiver was
offline. Without reconciliation such a run is never investigated. This module
lists recent workflow runs for every connected repository and investigates the
failed runs that have no active/completed investigation.

It is intentionally generic: no run ID, repository, branch, commit, workflow
name, or failure text is hardcoded. All data comes from the GitHub API.
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from failure_policy import RETRYABLE_STATUSES, is_failure_conclusion
from github_auth import get_installation_access_token, get_workflow_runs
from github_discovery import discover_repositories
from investigation_store import (
    RECONCILIATION_BASELINE_KEY,
    get_investigation,
    get_meta,
)
from logging_utils import get_logger, log_event, safe_error_payload

_log = get_logger("reconciliation")

DEFAULT_LOOKBACK_RUNS = 100
DEFAULT_MAX_RUNS_PER_SYNC = 10
DEFAULT_INTERVAL_SECONDS = 60
DEFAULT_STARTUP_DELAY_SECONDS = 3
DEFAULT_STALE_INVESTIGATION_SECONDS = 900
DEFAULT_FAILED_RETRY_SECONDS = 900
DEFAULT_MAX_ATTEMPTS = 3

InvestigateCallable = Callable[[dict, str | None], Awaitable[None]]


def _env_bool(name: str, default: bool) -> bool:
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def sync_enabled() -> bool:
    return _env_bool("FIXPILOT_SYNC_ENABLED", True)


def sync_interval_seconds() -> int:
    return _env_int(
        "FIXPILOT_SYNC_INTERVAL_SECONDS",
        DEFAULT_INTERVAL_SECONDS,
        minimum=15,
        maximum=86_400,
    )


def sync_on_startup() -> bool:
    return _env_bool("FIXPILOT_SYNC_ON_STARTUP", True)


def sync_startup_delay_seconds() -> int:
    return _env_int(
        "FIXPILOT_SYNC_STARTUP_DELAY_SECONDS",
        DEFAULT_STARTUP_DELAY_SECONDS,
        minimum=0,
        maximum=3_600,
    )


def sync_lookback_runs() -> int:
    return _env_int(
        "FIXPILOT_SYNC_LOOKBACK_RUNS",
        DEFAULT_LOOKBACK_RUNS,
        minimum=1,
        maximum=1000,
    )


def sync_max_runs() -> int:
    return _env_int(
        "FIXPILOT_SYNC_MAX_RUNS",
        DEFAULT_MAX_RUNS_PER_SYNC,
        minimum=1,
        maximum=100,
    )


def stale_investigation_seconds() -> int:
    return _env_int(
        "FIXPILOT_INVESTIGATION_STALE_SECONDS",
        DEFAULT_STALE_INVESTIGATION_SECONDS,
        minimum=60,
        maximum=86_400,
    )


def failed_retry_seconds() -> int:
    return _env_int(
        "FIXPILOT_SYNC_FAILED_RETRY_SECONDS",
        DEFAULT_FAILED_RETRY_SECONDS,
        minimum=30,
        maximum=86_400,
    )


def max_investigation_attempts() -> int:
    return _env_int(
        "FIXPILOT_SYNC_MAX_ATTEMPTS",
        DEFAULT_MAX_ATTEMPTS,
        minimum=1,
        maximum=10,
    )


def github_configured() -> bool:
    from pathlib import Path

    app_id = (os.getenv("GITHUB_APP_ID") or "").strip()
    key_path_raw = (os.getenv("GITHUB_PRIVATE_KEY_PATH") or "").strip()
    if not app_id or not key_path_raw:
        return False
    key_path = Path(key_path_raw)
    if not key_path.is_absolute():
        key_path = Path(__file__).resolve().parent / key_path
    return key_path.is_file()


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _is_failed_run(run: dict) -> bool:
    run_id = run.get("id")
    if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
        return False
    if str(run.get("status") or "").strip().lower() != "completed":
        return False
    return is_failure_conclusion(run.get("conclusion"))


def _run_reference_time(run: dict) -> datetime | None:
    """Return the earliest usable GitHub timestamp for a workflow run."""
    for key in ("created_at", "run_started_at", "updated_at"):
        parsed = _parse_iso(run.get(key))
        if parsed is not None:
            return parsed
    return None


def reconciliation_baseline() -> datetime | None:
    """Return the cut-off recorded by the demo reset, if any.

    A reset clears investigation history; without a cut-off the next
    reconciliation cycle would re-import the same historical failed runs. The
    baseline is an operational timestamp, not a hardcoded run/repository value.
    """
    try:
        raw = get_meta(RECONCILIATION_BASELINE_KEY)
    except Exception:
        return None
    return _parse_iso(raw)


def _investigation_decision(
    record: dict | None,
    *,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Decide whether a failed run still needs an investigation."""
    now = now or datetime.now(timezone.utc)
    if not record:
        return True, "missing"

    status = str(record.get("status") or "").strip().lower()
    if status == "completed":
        return False, "already_completed"

    if status == "investigating":
        reference = _parse_iso(record.get("received_at") or record.get("updated_at"))
        if reference is None:
            return True, "stale_investigating"
        age = (now - reference).total_seconds()
        if age >= stale_investigation_seconds():
            return True, "stale_investigating"
        return False, "in_progress"

    if status in RETRYABLE_STATUSES:
        attempts = record.get("sync_attempts")
        try:
            attempts = int(attempts or 0)
        except (TypeError, ValueError):
            attempts = 0
        if attempts >= max_investigation_attempts():
            return False, "retry_limit"
        # Startup recovery should be retried promptly; ordinary failures respect
        # a cooldown so a permanently broken run does not spin every cycle.
        if status != "recovery_required":
            reference = _parse_iso(
                record.get("updated_at")
                or record.get("completed_at")
                or record.get("received_at")
            )
            if reference is not None:
                if (now - reference).total_seconds() < failed_retry_seconds():
                    return False, "retry_cooldown"
        return True, "retry_" + status

    return True, "unknown_status"


def _next_attempt(record: dict | None) -> int:
    if not record:
        return 1
    try:
        return int(record.get("sync_attempts") or 0) + 1
    except (TypeError, ValueError):
        return 1


def _event_from_run(repository: dict, run: dict, attempt: int) -> dict:
    owner = repository.get("owner")
    repository_name = repository.get("repository_name")
    full_name = repository.get("full_name")
    if not full_name:
        full_name = f"{owner}/{repository_name}"
    return {
        "run_id": int(run["id"]),
        "workflow_name": run.get("name"),
        "workflow_id": run.get("workflow_id"),
        "workflow_path": run.get("workflow_path"),
        "event": run.get("event"),
        "run_attempt": run.get("run_attempt"),
        "repository_name": repository_name,
        "repository_id": repository.get("repository_id"),
        "owner": owner,
        "full_name": full_name,
        "branch": run.get("branch"),
        "commit_sha": run.get("commit_sha"),
        "run_url": run.get("html_url"),
        "conclusion": run.get("conclusion"),
        "failure_classification": str(run.get("conclusion") or "").strip().lower() or None,
        "source": "reconciliation",
        "sync_attempt": attempt,
    }


async def _default_investigate(event: dict, delivery_id: str | None) -> None:
    # Imported lazily to avoid a circular import with main.py.
    from main import run_investigation_with_timeout

    await run_investigation_with_timeout(event, delivery_id)


async def _list_runs(
    get_runs: Callable[..., Awaitable[dict]],
    token: str,
    owner: str,
    repository_name: str,
    lookback: int,
) -> list[dict]:
    """List up to ``lookback`` runs, paginating when the fetcher supports it.

    Test doubles that only accept ``per_page`` keep working unchanged.
    """
    import inspect

    try:
        parameters = inspect.signature(get_runs).parameters
    except (TypeError, ValueError):
        parameters = {}
    supports_page = "page" in parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values()
    )

    page_size = max(1, min(100, lookback))
    pages = max(1, (lookback + page_size - 1) // page_size)
    collected: list[dict] = []

    for page in range(1, pages + 1):
        if supports_page:
            payload = await get_runs(
                token, owner, repository_name, per_page=page_size, page=page
            )
        else:
            payload = await get_runs(token, owner, repository_name, per_page=page_size)
        runs = (payload or {}).get("workflow_runs") or []
        if not isinstance(runs, list):
            break
        collected.extend(run for run in runs if isinstance(run, dict))
        if not supports_page or len(runs) < page_size:
            break
        if len(collected) >= lookback:
            break
    return collected[:lookback]


async def sync_recent_failed_runs(
    *,
    lookback_runs: int | None = None,
    max_runs: int | None = None,
    repositories: list[dict] | None = None,
    investigate: InvestigateCallable | None = None,
    discover: Callable[[], Awaitable[list[dict]]] | None = None,
    get_runs: Callable[..., Awaitable[dict]] | None = None,
    get_token: Callable[..., Awaitable[dict]] | None = None,
) -> dict:
    """Investigate failed workflow runs that no webhook ever delivered.

    Returns a summary suitable for an API response. Per-repository/per-run
    errors are collected (sanitized) instead of aborting the whole sync.
    """
    started = time.monotonic()
    investigate = investigate or _default_investigate
    discover = discover or discover_repositories
    get_runs = get_runs or get_workflow_runs
    get_token = get_token or get_installation_access_token

    lookback = lookback_runs if lookback_runs is not None else sync_lookback_runs()
    max_to_investigate = max_runs if max_runs is not None else sync_max_runs()
    lookback = max(1, min(int(lookback), 1000))
    max_to_investigate = max(1, min(int(max_to_investigate), 100))
    baseline = reconciliation_baseline()

    summary: dict[str, Any] = {
        "source": "github_reconciliation",
        "repositories": 0,
        "runs_examined": 0,
        "failed_runs": 0,
        "investigated": 0,
        "skipped": 0,
        "lookback_runs": lookback,
        "max_runs": max_to_investigate,
        "baseline": baseline.isoformat() if baseline else None,
        "decisions": [],
        "errors": [],
    }

    if not github_configured():
        summary["skipped_reason"] = "github_app_not_configured"
        return summary

    try:
        repo_list = repositories if repositories is not None else await discover()
    except Exception as exc:
        message = safe_error_payload(exc, category="reconciliation")["message"][:300]
        summary["errors"].append({"stage": "discover_repositories", "error": message})
        log_event(
            _log,
            40,
            "reconciliation_discovery_failed",
            "Reconciliation could not discover repositories",
            component="reconciliation",
            operation="sync_recent_failed_runs",
            status="failed",
            data=safe_error_payload(exc, category="reconciliation"),
        )
        return summary

    if not isinstance(repo_list, list):
        repo_list = []

    summary["repositories"] = len(repo_list)

    for repository in repo_list:
        if not isinstance(repository, dict):
            continue
        owner = repository.get("owner")
        repository_name = repository.get("repository_name")
        full_name = repository.get("full_name")
        repository_id = repository.get("repository_id")
        if not owner or not repository_name or not full_name:
            summary["errors"].append(
                {"stage": "repository_metadata", "repository": full_name}
            )
            continue
        if (
            isinstance(repository_id, bool)
            or not isinstance(repository_id, int)
            or repository_id <= 0
        ):
            summary["errors"].append(
                {"stage": "repository_metadata", "repository": full_name}
            )
            continue

        try:
            token_data = await get_token(repository_name, owner=owner)
            token = token_data["token"]
            runs = await _list_runs(
                get_runs, token, owner, repository_name, lookback
            )
        except Exception as exc:
            message = safe_error_payload(exc, category="reconciliation")["message"][:300]
            summary["errors"].append(
                {"stage": "list_workflow_runs", "repository": full_name, "error": message}
            )
            log_event(
                _log,
                40,
                "reconciliation_repository_failed",
                "Reconciliation could not list workflow runs for a repository",
                component="reconciliation",
                repository=full_name,
                operation="sync_recent_failed_runs",
                status="failed",
                data=safe_error_payload(exc, category="reconciliation"),
            )
            continue

        summary["runs_examined"] += len(runs)

        for run in runs:
            if not isinstance(run, dict) or not _is_failed_run(run):
                continue
            summary["failed_runs"] += 1
            run_id = int(run["id"])
            run_attempt = run.get("run_attempt") or 1

            if baseline is not None:
                reference = _run_reference_time(run)
                if reference is None or reference < baseline:
                    summary["skipped"] += 1
                    summary["decisions"].append(
                        {
                            "repository": full_name,
                            "run_id": run_id,
                            "decision": "skipped",
                            "reason": "before_reconciliation_baseline",
                        }
                    )
                    continue

            record = get_investigation(full_name, run_id, run_attempt=run_attempt)
            should_investigate, reason = _investigation_decision(record)

            if not should_investigate:
                summary["skipped"] += 1
                summary["decisions"].append(
                    {
                        "repository": full_name,
                        "run_id": run_id,
                        "decision": "skipped",
                        "reason": reason,
                    }
                )
                continue

            if summary["investigated"] >= max_to_investigate:
                summary["skipped"] += 1
                summary["decisions"].append(
                    {
                        "repository": full_name,
                        "run_id": run_id,
                        "decision": "skipped",
                        "reason": "max_runs_reached",
                    }
                )
                continue

            event = _event_from_run(repository, run, _next_attempt(record))
            try:
                await investigate(event, None)
                summary["investigated"] += 1
                summary["decisions"].append(
                    {
                        "repository": full_name,
                        "run_id": run_id,
                        "decision": "investigated",
                        "reason": reason,
                    }
                )
                log_event(
                    _log,
                    20,
                    "reconciliation_investigation",
                    "Reconciliation investigated a previously missed workflow run",
                    component="reconciliation",
                    repository=full_name,
                    run_id=run_id,
                    operation="sync_recent_failed_runs",
                    status="investigated",
                    data={"reason": reason, "attempt": event.get("sync_attempt")},
                )
            except Exception as exc:
                message = safe_error_payload(exc, category="reconciliation")[
                    "message"
                ][:300]
                summary["errors"].append(
                    {
                        "stage": "investigate",
                        "repository": full_name,
                        "run_id": run_id,
                        "error": message,
                    }
                )
                log_event(
                    _log,
                    40,
                    "reconciliation_investigation_failed",
                    "Reconciliation investigation failed",
                    component="reconciliation",
                    repository=full_name,
                    run_id=run_id,
                    operation="sync_recent_failed_runs",
                    status="failed",
                    data=safe_error_payload(exc, category="reconciliation"),
                )

    summary["duration_ms"] = int((time.monotonic() - started) * 1000)
    return summary
