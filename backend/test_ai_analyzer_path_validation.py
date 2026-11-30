import json
from types import SimpleNamespace

import pytest

import ai_analyzer


TEST_LOGS = "AssertionError: expected 30, got 13"


def valid_response(**overrides):
    result = {
        "summary": "A unit test failed.",
        "failure_category": "test_failure",
        "root_cause": "The implementation returns the wrong value.",
        "evidence": [TEST_LOGS],
        "suggested_fix": "Update app/main.py to return the product.",
        "affected_files": ["app/main.py"],
        "confidence": "high",
        "verification_steps": ["Re-run the failing test."],
    }
    result.update(overrides)
    return result


def mock_gemini(monkeypatch, payload):
    monkeypatch.setattr(
        ai_analyzer.client.models,
        "generate_content",
        lambda **kwargs: SimpleNamespace(text=json.dumps(payload)),
    )


def analyze(monkeypatch, payload, repository_paths):
    mock_gemini(monkeypatch, payload)
    return ai_analyzer.analyze_failure(
        TEST_LOGS,
        "",
        None,
        repository_paths,
    )


def test_correct_filename_is_verified(monkeypatch):
    payload = valid_response(
        affected_files=["app/main.py"],
        suggested_fix="Update app/main.py to return the product.",
    )

    result = analyze(
        monkeypatch,
        payload,
        ["app/main.py", "app/util.py", "tests/test_main.py"],
    )

    assert result["affected_files"] == ["app/main.py"]
    assert result["unverified_affected_files"] == []
    assert result["affected_files_verification"] == "verified"
    assert result["path_validation_available"] is True
    assert result["prose_unverified_paths"] == []
    assert result["path_warnings"] == []


def test_nonexistent_filename_is_flagged_and_omitted(monkeypatch):
    payload = valid_response(
        affected_files=["app/missing.py"],
        suggested_fix="Update app/missing.py.",
    )

    result = analyze(monkeypatch, payload, ["app/main.py"])

    assert result["affected_files"] == []
    assert result["unverified_affected_files"] == ["app/missing.py"]
    assert result["affected_files_verification"] == "unverified"
    assert any("app/missing.py" in warning for warning in result["path_warnings"])
    assert result["prose_unverified_paths"] == ["app/missing.py"]


def test_conflicting_prose_filename_is_reported_without_rewriting(monkeypatch):
    prose = "Modify app/mian.py to multiply the values."
    payload = valid_response(
        affected_files=["app/main.py"],
        suggested_fix=prose,
    )

    result = analyze(monkeypatch, payload, ["app/main.py"])

    # Structured output stays grounded in the repository inventory.
    assert result["affected_files"] == ["app/main.py"]
    assert result["affected_files_verification"] == "verified"

    # The unverified prose path is surfaced, not silently corrected.
    assert result["prose_unverified_paths"] == ["app/mian.py"]
    assert result["suggested_fix"] == prose
    assert any("app/mian.py" in warning for warning in result["path_warnings"])


def test_missing_source_evidence_leaves_paths_unchanged(monkeypatch):
    payload = valid_response(
        affected_files=["app/main.py"],
        suggested_fix="Update app/main.py.",
    )

    result = analyze(monkeypatch, payload, [])

    assert result["affected_files"] == ["app/main.py"]
    assert result["unverified_affected_files"] == []
    assert result["affected_files_verification"] == "unavailable"
    assert result["path_validation_available"] is False
    assert result["path_warnings"] == []


def test_omitting_inventory_preserves_existing_behavior(monkeypatch):
    payload = valid_response()
    mock_gemini(monkeypatch, payload)

    result = ai_analyzer.analyze_failure(TEST_LOGS)

    assert result["affected_files"] == ["app/main.py"]
    assert "affected_files_verification" not in result
    assert "path_warnings" not in result


def test_partially_verified_structured_paths_keep_only_verified_ones(monkeypatch):
    payload = valid_response(
        affected_files=["app/main.py", "app/ghost.py"],
        suggested_fix="Update app/main.py and app/ghost.py.",
    )

    result = analyze(monkeypatch, payload, ["app/main.py"])

    assert result["affected_files"] == ["app/main.py"]
    assert result["unverified_affected_files"] == ["app/ghost.py"]
    assert result["affected_files_verification"] == "partially_verified"


def test_prose_path_extraction_ignores_urls_and_versions():
    assert ai_analyzer._extract_referenced_paths(
        "See https://example.com/docs/main.py and version 1.2.3."
    ) == []
    assert ai_analyzer._extract_referenced_paths(
        "Change ./app/main.py and app/util.py."
    ) == ["app/main.py", "app/util.py"]


def test_repository_inventory_accepts_path_records():
    inventory = ai_analyzer._build_repository_inventory(
        [{"path": "app/main.py"}, {"path": "./app/util.py"}, {"bad": True}, None]
    )

    assert inventory == {"app/main.py", "app/util.py"}


@pytest.mark.parametrize("value", [None, 3, object()])
def test_repository_inventory_tolerates_unexpected_values(value):
    assert ai_analyzer._build_repository_inventory(value) == set()
