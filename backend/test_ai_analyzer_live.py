"""
Opt-in integration test for live Gemini calls.

Run with:
    pytest backend/test_ai_analyzer_live.py -v -m integration

This test is skipped by default and only runs when GEMINI_INTEGRATION_TEST=1
and a valid GEMINI_API_KEY are configured. It does not log API keys.
"""

import os

import pytest

import ai_analyzer


pytestmark = pytest.mark.integration


def _should_run_live():
    return os.getenv("GEMINI_INTEGRATION_TEST") == "1" and os.getenv("GEMINI_API_KEY")


@pytest.mark.skipif(
    not _should_run_live(),
    reason="Set GEMINI_INTEGRATION_TEST=1 with a valid GEMINI_API_KEY to run live tests",
)
def test_live_gemini_distinct_failures_produce_different_diagnoses():
    logs_syntax = "SyntaxError: invalid syntax in main.py line 10"
    logs_import = "ModuleNotFoundError: No module named 'requests'"

    result_syntax = ai_analyzer.analyze_failure(logs_syntax)
    result_import = ai_analyzer.analyze_failure(logs_import)

    provider_info = {
        "model": ai_analyzer.MODEL_NAME,
        "success": True,
    }
    print("LIVE_GEMINI_INFO:", provider_info)

    assert isinstance(result_syntax, dict)
    assert isinstance(result_import, dict)
    assert result_syntax["failure_category"]
    assert result_import["failure_category"]

    # Different inputs should produce different diagnoses
    assert result_syntax != result_import
    # Evidence must match actual logs
    assert any(logs_syntax in e for e in result_syntax["evidence"])
    assert any(logs_import in e for e in result_import["evidence"])
