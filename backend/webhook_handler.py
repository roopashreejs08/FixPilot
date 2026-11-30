import hashlib
import hmac
import json
import os
import threading
from pathlib import Path

from dotenv import load_dotenv

from failure_policy import classify_conclusion
from investigation_store import claim_webhook_delivery, mark_webhook_delivery_completed, mark_webhook_delivery_failed
from logging_utils import get_logger, log_event, safe_error_payload

_log = get_logger("webhook_handler")

load_dotenv(Path(__file__).parent / ".env")

WEBHOOK_SECRET = os.getenv("GITHUB_WEBHOOK_SECRET", "").strip()

# Deprecated in-memory compatibility shim (Day 9 Stage 2 uses durable SQLite dedupe).
# Kept only so older monkeypatch patterns don't raise AttributeError unexpectedly.
_seen_delivery_ids: set[str] = set()
_delivery_lock = threading.Lock()


class WebhookError(Exception):
    """Raised when a webhook cannot be safely processed."""


def verify_signature(payload: bytes, signature_header: str | None) -> bool:
    """Verify GitHub's HMAC-SHA256 signature."""

    if not WEBHOOK_SECRET or not signature_header:
        return False

    if not signature_header.startswith("sha256="):
        return False

    expected = "sha256=" + hmac.new(
        WEBHOOK_SECRET.encode("utf-8"),
        payload,
        hashlib.sha256,
    ).hexdigest()

    return hmac.compare_digest(expected, signature_header)


def claim_delivery(
    delivery_id: str,
    *,
    event_name: str | None = None,
    repository: str | None = None,
    run_id: str | int | None = None,
) -> bool:
    """Claim a webhook delivery for processing (durable, atomic, restart-safe).

    Returns True if the delivery should be processed, False if it is a duplicate/already handled.
    Raises WebhookError for missing/invalid delivery ID.
    """
    if not isinstance(delivery_id, str) or not delivery_id.strip():
        raise WebhookError("Missing delivery ID")
    try:
        return claim_webhook_delivery(
            delivery_id,
            event_name=event_name,
            repository=repository,
            run_id=run_id,
        )
    except ValueError as exc:
        raise WebhookError(str(exc)) from exc


def complete_delivery(
    delivery_id: str,
    *,
    event_name: str | None = None,
    repository: str | None = None,
    run_id: str | int | None = None,
) -> None:
    try:
        mark_webhook_delivery_completed(
            delivery_id, event_name=event_name, repository=repository, run_id=run_id
        )
    except Exception as exc:
        # Best effort; dedupe state is still durable for claimed/completed paths where possible.
        try:
            log_event(_log, 40, "webhook_delivery_complete_mark_failed", "Failed to mark webhook delivery completed", component="webhook_handler", delivery_id=delivery_id, repository=repository, run_id=run_id, operation="complete_delivery", status="failed", data=safe_error_payload(exc, category="webhook_delivery"))
        except Exception:
            pass


def fail_delivery(
    delivery_id: str,
    *,
    error: str | None = None,
    event_name: str | None = None,
    repository: str | None = None,
    run_id: str | int | None = None,
) -> None:
    try:
        mark_webhook_delivery_failed(
            delivery_id,
            error=error,
            event_name=event_name,
            repository=repository,
            run_id=run_id,
        )
    except Exception as exc:
        try:
            log_event(_log, 40, "webhook_delivery_fail_mark_failed", "Failed to mark webhook delivery failed", component="webhook_handler", delivery_id=delivery_id, repository=repository, run_id=run_id, operation="fail_delivery", status="failed", data=safe_error_payload(exc, category="webhook_delivery"))
        except Exception:
            pass


def parse_workflow_run_event(payload: bytes) -> dict:
    """Extract a normalized failed workflow_run event."""

    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise WebhookError("Invalid JSON payload") from exc

    if data.get("action") != "completed":
        return {"ignored": True, "reason": "action_not_completed"}

    workflow_run = data.get("workflow_run") or {}
    repository = data.get("repository") or {}

    decision = classify_conclusion(workflow_run.get("conclusion"))
    if not decision["is_failure"]:
        return {
            "ignored": True,
            "reason": decision["reason"],
            "conclusion": decision["conclusion"],
            "failure_classification": decision["failure_classification"],
            "action": data.get("action"),
        }

    run_id = workflow_run.get("id")
    if not isinstance(run_id, int):
        raise WebhookError("Invalid workflow run ID")

    owner = (repository.get("owner") or {}).get("login")
    repo_name = repository.get("name")
    repository_id = repository.get("id")

    if not owner or not repo_name:
        raise WebhookError("Missing repository metadata")

    if (
        isinstance(repository_id, bool)
        or not isinstance(repository_id, int)
        or repository_id <= 0
    ):
        raise WebhookError("Missing repository ID")

    return {
        "ignored": False,
        "action": data.get("action"),
        "run_id": run_id,
        "workflow_name": workflow_run.get("name"),
        "workflow_id": workflow_run.get("workflow_id"),
        "workflow_path": workflow_run.get("path"),
        "event": workflow_run.get("event"),
        "run_attempt": workflow_run.get("run_attempt"),
        "repository_name": repo_name,
        "repository_id": repository_id,
        "owner": owner,
        "full_name": f"{owner}/{repo_name}",
        "branch": workflow_run.get("head_branch"),
        "commit_sha": workflow_run.get("head_sha"),
        "run_url": workflow_run.get("html_url"),
        "conclusion": workflow_run.get("conclusion"),
        "failure_classification": decision["failure_classification"],
    }
