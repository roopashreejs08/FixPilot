
import json
from types import SimpleNamespace

import pytest

import ai_analyzer


TEST_LOGS = "AssertionError: expected 2, got 1"


def valid_response(**overrides):
    """Return a valid diagnosis for analyzer tests."""
    result = {
        "summary": "A CI test failed.",
        "failure_category": "test",
        "root_cause": "The test assertion failed.",
        "evidence": [TEST_LOGS],
        "suggested_fix": "Review the failing assertion.",
        "affected_files": ["tests/test_example.py"],
        "confidence": "high",
        "verification_steps": ["Run the failing test again."],
    }
    result.update(overrides)
    return result


def mock_gemini(monkeypatch, response_text):
    """Mock Gemini so tests do not make real API calls."""
    monkeypatch.setattr(
        ai_analyzer.client.models,
        "generate_content",
        lambda **kwargs: SimpleNamespace(text=response_text),
    )


def run_with_response(monkeypatch, payload, logs=TEST_LOGS):
    """Run the analyzer with a mocked JSON response."""
    mock_gemini(monkeypatch, json.dumps(payload))
    return ai_analyzer.analyze_failure(logs)


def assert_diagnosis_matches(result, payload):
    """The analyzer adds provenance keys; everything else must match exactly."""
    assert result["_provider"] == ai_analyzer.PROVIDER_NAME
    assert result["_model"] == ai_analyzer.MODEL_NAME
    comparable = {key: value for key, value in result.items() if not key.startswith("_")}
    assert comparable == payload


# --------------------------------------------------
# Successful responses
# --------------------------------------------------

def test_valid_response_is_accepted(monkeypatch):
    payload = valid_response()

    result = run_with_response(monkeypatch, payload)

    assert_diagnosis_matches(result, payload)
    assert result["failure_category"] == "test"
    assert result["confidence"] == "high"


def test_markdown_json_fences_are_accepted(monkeypatch):
    payload = valid_response()
    response = "```json\n" + json.dumps(payload) + "\n```"

    mock_gemini(monkeypatch, response)
    result = ai_analyzer.analyze_failure(TEST_LOGS)

    assert_diagnosis_matches(result, payload)


# --------------------------------------------------
# Input validation
# --------------------------------------------------

@pytest.mark.parametrize("logs", ["", "   ", "\n\t"])
def test_empty_logs_are_rejected(logs):
    with pytest.raises(ValueError, match="cannot be empty"):
        ai_analyzer.analyze_failure(logs)


def test_non_string_logs_are_rejected():
    with pytest.raises(ValueError, match="cannot be empty"):
        ai_analyzer.analyze_failure(None)


def test_non_string_source_code_is_rejected():
    with pytest.raises(ValueError, match="Source code must be a string"):
        ai_analyzer.analyze_failure(TEST_LOGS, source_code=None)


# --------------------------------------------------
# Gemini response validation
# --------------------------------------------------

def test_invalid_json_is_rejected(monkeypatch):
    mock_gemini(monkeypatch, "{invalid json")

    with pytest.raises(ValueError, match="did not return valid JSON"):
        ai_analyzer.analyze_failure(TEST_LOGS)


def test_json_array_is_rejected(monkeypatch):
    mock_gemini(monkeypatch, "[]")

    with pytest.raises(ValueError, match="JSON object"):
        ai_analyzer.analyze_failure(TEST_LOGS)


def test_empty_gemini_response_is_rejected(monkeypatch):
    mock_gemini(monkeypatch, "")

    with pytest.raises(ValueError, match="empty response"):
        ai_analyzer.analyze_failure(TEST_LOGS)


def test_missing_required_field_is_rejected(monkeypatch):
    payload = valid_response()
    del payload["root_cause"]

    mock_gemini(monkeypatch, json.dumps(payload))

    with pytest.raises(ValueError, match="missing fields"):
        ai_analyzer.analyze_failure(TEST_LOGS)


def test_unexpected_field_is_rejected(monkeypatch):
    payload = valid_response(extra_field="unexpected")

    mock_gemini(monkeypatch, json.dumps(payload))

    with pytest.raises(ValueError, match="unexpected fields"):
        ai_analyzer.analyze_failure(TEST_LOGS)


# --------------------------------------------------
# Category and confidence normalization
# --------------------------------------------------

def test_invalid_category_falls_back_to_unknown(monkeypatch):
    payload = valid_response(failure_category="made_up_category")

    result = run_with_response(monkeypatch, payload)

    assert result["failure_category"] == "unknown"


def test_invalid_confidence_falls_back_to_low(monkeypatch):
    payload = valid_response(confidence="certain")

    result = run_with_response(monkeypatch, payload)

    assert result["confidence"] == "low"


# --------------------------------------------------
# Field validation
# --------------------------------------------------

@pytest.mark.parametrize(
    "field",
    ["summary", "root_cause", "suggested_fix"],
)
def test_empty_required_text_field_is_rejected(monkeypatch, field):
    payload = valid_response(**{field: "   "})

    mock_gemini(monkeypatch, json.dumps(payload))

    with pytest.raises(ValueError, match="non-empty string"):
        ai_analyzer.analyze_failure(TEST_LOGS)


@pytest.mark.parametrize(
    "field",
    ["evidence", "affected_files", "verification_steps"],
)
def test_list_field_must_be_a_list(monkeypatch, field):
    payload = valid_response(**{field: "not a list"})

    mock_gemini(monkeypatch, json.dumps(payload))

    with pytest.raises(ValueError, match="must be a list"):
        ai_analyzer.analyze_failure(TEST_LOGS)


def test_empty_list_item_is_rejected(monkeypatch):
    payload = valid_response(verification_steps=[""])

    mock_gemini(monkeypatch, json.dumps(payload))

    with pytest.raises(ValueError, match="non-empty string"):
        ai_analyzer.analyze_failure(TEST_LOGS)


# --------------------------------------------------
# Evidence validation
# --------------------------------------------------

def test_evidence_not_present_in_logs_is_rejected(monkeypatch):
    payload = valid_response(
        evidence=["This text is not in the supplied logs"]
    )

    mock_gemini(monkeypatch, json.dumps(payload))

    with pytest.raises(ValueError, match="does not exactly match"):
        ai_analyzer.analyze_failure(TEST_LOGS)


def test_exact_log_evidence_is_accepted(monkeypatch):
    payload = valid_response(evidence=[TEST_LOGS])

    result = run_with_response(monkeypatch, payload)

    assert result["evidence"] == [TEST_LOGS]


# --------------------------------------------------
# Unsafe affected file paths
# Evidence must be valid first because the analyzer
# validates evidence before checking affected paths.
# --------------------------------------------------

@pytest.mark.parametrize(
    "unsafe_path",
    [
        "../outside.py",
        "tests/../../outside.py",
        "/etc/passwd",
        "C:\\outside.py",
    ],
)
def test_unsafe_affected_paths_are_rejected(
    monkeypatch, unsafe_path
):
    logs = "Build failed"

    payload = valid_response(
        evidence=[logs],
        affected_files=[unsafe_path],
    )

    mock_gemini(monkeypatch, json.dumps(payload))

    with pytest.raises(ValueError, match="Unsafe affected file path"):
        ai_analyzer.analyze_failure(logs)


def test_normal_repository_relative_path_is_accepted(monkeypatch):
    logs = "Build failed"

    payload = valid_response(
        evidence=[logs],
        affected_files=["tests/test_example.py"],
    )

    mock_gemini(monkeypatch, json.dumps(payload))

    result = ai_analyzer.analyze_failure(logs)

    assert result["affected_files"] == ["tests/test_example.py"]
