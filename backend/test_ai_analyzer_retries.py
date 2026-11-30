
import json
from types import SimpleNamespace

import pytest

import ai_analyzer


VALID_DIAGNOSIS = {
    "summary": "A test failed because of an assertion.",
    "failure_category": "test",
    "root_cause": "The assertion did not match the expected result.",
    "evidence": ["AssertionError: expected 2, got 1"],
    "suggested_fix": "Review the assertion and implementation.",
    "affected_files": ["tests/test_example.py"],
    "confidence": "high",
    "verification_steps": ["Run the test again."],
}


def test_temporary_gemini_error_retries_then_succeeds(monkeypatch):
    """A temporary provider failure should be retried."""

    responses = [
        RuntimeError("503 UNAVAILABLE"),
        SimpleNamespace(text=json.dumps(VALID_DIAGNOSIS)),
    ]
    calls = []

    def fake_generate_content(**kwargs):
        calls.append(kwargs)
        result = responses.pop(0)

        if isinstance(result, Exception):
            raise result

        return result

    sleeps = []

    monkeypatch.setattr(
        ai_analyzer.client.models,
        "generate_content",
        fake_generate_content,
    )
    monkeypatch.setattr(ai_analyzer.time, "sleep", sleeps.append)

    result = ai_analyzer.analyze_failure(
        logs="AssertionError: expected 2, got 1",
        source_code="",
    )

    assert result["failure_category"] == "test"
    assert len(calls) == 2
    assert len(sleeps) == 1


def test_permanent_gemini_error_is_not_retried(monkeypatch):
    """A non-retryable provider error should fail immediately."""

    calls = []
    sleeps = []

    def fake_generate_content(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("Invalid API key")

    monkeypatch.setattr(
        ai_analyzer.client.models,
        "generate_content",
        fake_generate_content,
    )
    monkeypatch.setattr(ai_analyzer.time, "sleep", sleeps.append)

    with pytest.raises(RuntimeError, match="Invalid API key"):
        ai_analyzer.analyze_failure(
            logs="A sample failure",
            source_code="",
        )

    assert len(calls) == 1
    assert sleeps == []


def test_repeated_temporary_errors_stop_after_retry_limit(monkeypatch):
    """Repeated temporary errors must not cause unlimited retries."""

    calls = []
    sleeps = []

    def fake_generate_content(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("503 UNAVAILABLE")

    monkeypatch.setattr(
        ai_analyzer.client.models,
        "generate_content",
        fake_generate_content,
    )
    monkeypatch.setattr(ai_analyzer.time, "sleep", sleeps.append)

    with pytest.raises(RuntimeError, match="503 UNAVAILABLE"):
        ai_analyzer.analyze_failure(
            logs="A sample failure",
            source_code="",
        )

    # The current analyzer is configured for three total attempts.
    assert len(calls) == 3
    assert len(sleeps) == 2
