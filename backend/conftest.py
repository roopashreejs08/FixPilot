"""Shared test configuration.

Automatic GitHub reconciliation is disabled for the test suite so tests never
make real GitHub API / Gemini calls. Individual tests can still call
``sync_recent_failed_runs`` with injected fakes, or hit ``POST /github/sync``
with mocked collaborators.
"""
import pytest


@pytest.fixture(autouse=True)
def _disable_automatic_reconciliation(monkeypatch):
    monkeypatch.setenv("FIXPILOT_SYNC_ENABLED", "false")
    yield
