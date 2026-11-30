"""Central policy for GitHub Actions workflow-run conclusions.

A non-success conclusion is not automatically an investigation candidate. Only
conclusions that represent an actual failed execution are investigated:

* ``failure``        - the run failed.
* ``timed_out``      - the run exceeded its time limit (still a failure).
* ``startup_failure`` - the workflow could not start (configuration/runtime failure).

The remaining conclusions are explicitly classified instead of being treated as
failures:

* ``cancelled`` / ``stale``      - cancelled (often user/CI initiated).
* ``skipped``                    - the run was skipped.
* ``neutral``                    - neutral result.
* ``action_required``            - waiting on a manual action.
* ``success``                    - successful run.

Keeping this in one module means the webhook path, reconciliation path, storage
layer and dashboard all agree on what "failed" means.
"""
from __future__ import annotations

from typing import Any

FAILURE_CONCLUSIONS = frozenset({"failure", "timed_out", "startup_failure"})

# Conclusions that are deliberately NOT investigated, with a stable reason code.
NON_INVESTIGATED_CONCLUSIONS: dict[str, str] = {
    "success": "workflow_not_failed",
    "cancelled": "workflow_cancelled_not_investigated",
    "canceled": "workflow_cancelled_not_investigated",
    "skipped": "workflow_skipped_not_investigated",
    "neutral": "workflow_neutral_not_investigated",
    "stale": "workflow_stale_not_investigated",
    "action_required": "workflow_action_required_not_investigated",
}

# Investigation statuses that may be retried by reconciliation.
RETRYABLE_STATUSES = frozenset(
    {"failed", "incomplete", "retrying", "recovery_required"}
)

# Terminal investigation statuses that must never be re-run automatically.
TERMINAL_STATUSES = frozenset({"completed"})


def normalize_conclusion(conclusion: Any) -> str:
    if conclusion is None:
        return ""
    return str(conclusion).strip().lower()


def is_failure_conclusion(conclusion: Any) -> bool:
    """Return True only for conclusions that warrant a failure investigation."""
    return normalize_conclusion(conclusion) in FAILURE_CONCLUSIONS


def classify_conclusion(conclusion: Any) -> dict[str, Any]:
    """Return a structured, dashboard-friendly decision for a conclusion.

    The returned mapping always contains ``is_failure`` and ``reason`` so callers
    never have to guess why a run was accepted or ignored.
    """
    normalized = normalize_conclusion(conclusion)
    if normalized in FAILURE_CONCLUSIONS:
        return {
            "conclusion": normalized,
            "is_failure": True,
            "failure_classification": normalized,
            "reason": "failure_conclusion",
        }
    if normalized in NON_INVESTIGATED_CONCLUSIONS:
        return {
            "conclusion": normalized,
            "is_failure": False,
            "failure_classification": None,
            "reason": NON_INVESTIGATED_CONCLUSIONS[normalized],
        }
    return {
        "conclusion": normalized or None,
        "is_failure": False,
        "failure_classification": None,
        "reason": "unknown_or_incomplete_conclusion",
    }
