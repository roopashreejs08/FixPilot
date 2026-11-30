"""FixPilot structured logging with secret redaction (stdlib only).

Stage 1 (Day 9): centralized logger + redaction. Does not change business logic.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
from datetime import datetime, timezone
from typing import Any

_CONFIG_LOCK = threading.Lock()
_CONFIGURED = False

# Common secret/credential patterns (best-effort redaction; never log secrets intentionally).
_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # GitHub installation/PAT tokens
    (re.compile(r"\bghs_[A-Za-z0-9]{20,}\b"), "ghs_[REDACTED]"),
    (re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"), "ghp_[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "github_pat_[REDACTED]"),
    # Google/Gemini API keys (common AIza prefix)
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), "AIza[REDACTED]"),
    # Authorization headers / bearer/basic
    (re.compile(r"(Authorization\s*:\s*Bearer\s+)[^\s,;\"']+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(Authorization\s*:\s*Basic\s+)[A-Za-z0-9+/=]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{20,}\b", re.IGNORECASE), "Bearer [REDACTED]"),
    # Git extraheader / x-access-token credentials
    (re.compile(r"(x-access-token:)([^@\s'\"\\]+)", re.IGNORECASE), r"\1[REDACTED]"),
    # PEM private keys (never log)
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
            re.DOTALL,
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    # JWT-like compact tokens (three base64url segments) - conservative
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_JWT]"),
    # Generic credential-bearing URLs (userinfo)
    (re.compile(r"(https?://)([^/\s@:]+):([^@\s/]+)@"), r"\1[REDACTED]:[REDACTED]@"),
]

_SENSITIVE_KEYS = {
    "authorization",
    "cookie",
    "set-cookie",
    "x-hub-signature-256",
    "x-hub-signature",
    "token",
    "access_token",
    "installation_token",
    "api_key",
    "gemini_api_key",
    "github_token",
    "private_key",
    "secret",
    "webhook_secret",
    "password",
    "jwt",
}


def _is_sensitive_key(key: Any) -> bool:
    if not isinstance(key, str):
        return False
    k = key.lower().replace("-", "_")
    if k in _SENSITIVE_KEYS:
        return True
    return any(
        s in k
        for s in ("secret", "token", "password", "authorization", "cookie", "private_key", "api_key")
    )


def redact_secrets(value: Any, *, _depth: int = 0) -> Any:
    """Redact known secret patterns from strings and nested structures (best effort)."""
    if _depth > 6:
        return "[REDACTED_DEPTH]"
    if value is None:
        return None
    if isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, bytes):
        return f"<bytes len={len(value)}>"
    if isinstance(value, str):
        out = value
        for pattern, repl in _SECRET_PATTERNS:
            out = pattern.sub(repl, out)
        # Extra safety: env secrets if present in process env (values only; never log env names+values)
        for env_name in ("GEMINI_API_KEY", "GITHUB_WEBHOOK_SECRET", "GITHUB_PRIVATE_KEY"):
            secret = os.getenv(env_name)
            if secret and len(secret) >= 8 and secret in out:
                out = out.replace(secret, f"[REDACTED_{env_name}]")
        return out
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if _is_sensitive_key(k):
                out[str(k)] = "[REDACTED]"
            else:
                out[str(k)] = redact_secrets(v, _depth=_depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_secrets(v, _depth=_depth + 1) for v in value]
    if isinstance(value, BaseException):
        return redact_secrets(str(value), _depth=_depth + 1)
    return redact_secrets(str(value), _depth=_depth + 1)


def safe_error_payload(exc: BaseException | None, *, category: str = "error") -> dict[str, Any]:
    """Return a sanitized error summary safe for logs/API details."""
    if exc is None:
        return {"error_type": "unknown", "message": "Unknown error", "category": category}
    msg = redact_secrets(str(exc))
    if isinstance(msg, str) and len(msg) > 500:
        msg = msg[:500] + "..."
    return {
        "error_type": type(exc).__name__,
        "message": msg,
        "category": category,
    }


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "severity": record.levelname,
            "logger": record.name,
            "message": redact_secrets(record.getMessage()),
        }
        # Structured event fields attached via extra={}
        for key in (
            "event",
            "component",
            "status",
            "repository",
            "run_id",
            "repair_id",
            "delivery_id",
            "operation",
            "error_type",
            "error_category",
        ):
            if hasattr(record, key):
                val = getattr(record, key)
                if val is not None and val != "":
                    payload[key] = redact_secrets(val)
        data = getattr(record, "data", None)
        if isinstance(data, dict):
            payload["data"] = redact_secrets(data)
        if record.exc_info:
            payload["exception"] = redact_secrets(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(*, force: bool = False) -> None:
    global _CONFIGURED
    with _CONFIG_LOCK:
        if _CONFIGURED and not force:
            return
        level_name = os.getenv("FIXPILOT_LOG_LEVEL", "INFO").strip().upper() or "INFO"
        level = getattr(logging, level_name, logging.INFO)
        root = logging.getLogger("fixpilot")
        root.setLevel(level)
        root.propagate = False
        # Avoid duplicate handlers in reload/test scenarios
        if not root.handlers or force:
            root.handlers.clear()
            handler = logging.StreamHandler(sys.stdout)
            handler.setFormatter(_JsonFormatter())
            root.addHandler(handler)
        _CONFIGURED = True


def get_logger(component: str) -> logging.Logger:
    configure_logging()
    name = component if component.startswith("fixpilot.") else f"fixpilot.{component}"
    return logging.getLogger(name)


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    message: str,
    *,
    component: str | None = None,
    status: str | None = None,
    repository: str | None = None,
    run_id: Any = None,
    repair_id: str | None = None,
    delivery_id: str | None = None,
    operation: str | None = None,
    error_type: str | None = None,
    error_category: str | None = None,
    data: dict[str, Any] | None = None,
) -> None:
    extra: dict[str, Any] = {"event": event}
    if component:
        extra["component"] = component
    if status:
        extra["status"] = status
    if repository:
        extra["repository"] = repository
    if run_id is not None:
        extra["run_id"] = str(run_id)
    if repair_id:
        extra["repair_id"] = repair_id
    if delivery_id:
        extra["delivery_id"] = delivery_id
    if operation:
        extra["operation"] = operation
    if error_type:
        extra["error_type"] = error_type
    if error_category:
        extra["error_category"] = error_category
    if data:
        extra["data"] = data
    logger.log(level, message, extra=extra)
