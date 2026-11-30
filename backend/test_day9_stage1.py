"""
Focused Day 9 Stage 1 tests:
- lazy/safe Gemini init (import without GEMINI_API_KEY)
- structured logging redaction
- repository targeting safety (no silent wrong-repo selection)
- dev webhook fixture parameterization

These tests do not call real Gemini, GitHub, or Docker.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


# Ensure backend package dir is importable when running from repo root.
BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _run_import_check(code: str, env_overrides: dict[str, str]) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    # Clear Gemini key by default for safety tests; caller can override.
    env.pop("GEMINI_API_KEY", None)
    env.update(env_overrides)
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(BACKEND_DIR.parent),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=60,
    )


# ------------------------------------------------------------
# Gemini lazy/safe initialization
# ------------------------------------------------------------


def test_ai_analyzer_import_succeeds_without_gemini_api_key():
    proc = _run_import_check(
        "import sys; sys.path.insert(0,'backend'); "
        "import ai_analyzer; "
        "assert hasattr(ai_analyzer,'analyze_failure'); "
        "assert hasattr(ai_analyzer,'_generate_response'); "
        "assert hasattr(ai_analyzer,'client'); "
        "print('ok')",
        {"GEMINI_API_KEY": ""},
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "ok" in proc.stdout


def test_backend_main_import_succeeds_without_gemini_api_key():
    # Importing FastAPI app should not require Gemini credentials.
    proc = _run_import_check(
        "import sys; sys.path.insert(0,'backend'); "
        "import main; "
        "assert hasattr(main,'app'); "
        "print('ok')",
        {"GEMINI_API_KEY": "", "GITHUB_WEBHOOK_SECRET": ""},
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "ok" in proc.stdout


def test_analyze_failure_without_key_fails_clearly_and_safely(monkeypatch):
    import ai_analyzer

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(RuntimeError) as exc:
        ai_analyzer.analyze_failure("AssertionError: expected 1, got 2")
    msg = str(exc.value)
    assert "GEMINI_API_KEY" in msg
    # Sanitized/config guidance; must not fabricate output.
    assert "AIza" not in msg
    assert "ghs_" not in msg


def test_lazy_client_initialization_uses_real_client_when_key_present(monkeypatch):
    import ai_analyzer

    created = {}

    class FakeModels:
        def generate_content(self, **kwargs):
            return type("R", (), {"text": json.dumps({
                "summary": "s", "failure_category": "test", "root_cause": "r",
                "evidence": ["boom"], "suggested_fix": "fix",
                "affected_files": [], "confidence": "low",
                "verification_steps": ["v"],
            })})()

    class FakeClient:
        def __init__(self, api_key):
            created["api_key"] = api_key
            self.models = FakeModels()

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-for-lazy-init")
    monkeypatch.setattr(ai_analyzer, "_real_client", None)
    monkeypatch.setattr(ai_analyzer, "_real_client_key", None)
    monkeypatch.setattr(ai_analyzer, "genai", type("G", (), {"Client": FakeClient}))
    result = ai_analyzer.analyze_failure("boom")
    assert created.get("api_key") == "test-key-for-lazy-init"
    assert result["summary"] == "s"
    assert result["_provider"] == "google_genai"


def test_mocked_client_path_still_works(monkeypatch):
    # Existing tests patch ai_analyzer.client.models.generate_content.
    import ai_analyzer

    monkeypatch.setenv("GEMINI_API_KEY", "dummy")  # runtime gate
    payload = {
        "summary": "A CI test failed.",
        "failure_category": "test",
        "root_cause": "Assertion mismatch.",
        "evidence": ["AssertionError: x"],
        "suggested_fix": "Fix it.",
        "affected_files": ["tests/test_x.py"],
        "confidence": "high",
        "verification_steps": ["Run tests."],
    }

    monkeypatch.setattr(
        ai_analyzer.client.models,
        "generate_content",
        lambda **kwargs: type("R", (), {"text": json.dumps(payload)})(),
    )
    result = ai_analyzer.analyze_failure("AssertionError: x")
    assert result["summary"] == payload["summary"]
    assert result["evidence"] == payload["evidence"]
    assert result["_model"] == ai_analyzer.MODEL_NAME


# ------------------------------------------------------------
# Structured logging / secret redaction
# ------------------------------------------------------------


def test_redact_secrets_masks_common_credentials():
    from logging_utils import redact_secrets

    sample = {
        "token": "ghs_abcdefghijklmnopqrstuvwxyz123456",
        "auth": "Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123456789",
        "url": "https://x-access-token:ghs_secretsecretsecretsecret@github.com/o/r.git",
        "google": "AIzaSyA1234567890123456789012345678901",
        "nested": {"cookie": "session=abc"},
    }
    out = redact_secrets(sample)
    text = json.dumps(out)
    assert "ghs_abcdefghijklmnopqrstuvwxyz123456" not in text
    assert "abcdefghijklmnopqrstuvwxyz0123456789" not in text
    assert "ghs_secretsecretsecretsecret" not in text
    assert "AIzaSyA1234567890123456789012345678901" not in text
    assert out["token"] == "[REDACTED]"
    assert out["nested"]["cookie"] == "[REDACTED]"
    assert "ghs_[REDACTED]" in text or "[REDACTED]" in text


def test_redact_secrets_masks_jwt_and_basic_auth_and_pem():
    from logging_utils import redact_secrets

    pem = "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----"
    text = (
        "Authorization: Basic QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo=\n"
        "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiIxMjMifQ.signaturepart1234567890\n"
        + pem
    )
    out = redact_secrets(text)
    assert "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo" not in out
    assert "BEGIN PRIVATE KEY" not in out
    assert "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9" not in out
    assert "[REDACTED" in out


# ------------------------------------------------------------
# Repository targeting
# ------------------------------------------------------------


def test_resolve_repo_rejects_missing_repository_metadata():
    import repair_manager

    with pytest.raises(ValueError):
        repair_manager.resolve_repo_for_full_name("")
    with pytest.raises(ValueError):
        repair_manager.resolve_repo_for_investigation({})


def test_resolve_repo_rejects_nonexistent_path(monkeypatch, tmp_path):
    import repair_manager

    missing = tmp_path / "nope-repo"
    monkeypatch.setenv("FIXPILOT_REPAIR_REPO_PATH", str(missing))
    monkeypatch.delenv("FIXPILOT_REPAIR_REPO_MAP", raising=False)
    monkeypatch.delenv("FIXPILOT_REPAIR_TARGET_REPO", raising=False)
    with pytest.raises(RuntimeError) as exc:
        repair_manager.resolve_repo_for_full_name("example-owner/example-repo", require_exists=True)
    assert "does not exist" in str(exc.value) or "not a git repository" in str(exc.value).lower()


def test_resolve_repo_rejects_remote_mismatch(monkeypatch, tmp_path):
    import repair_manager

    repo = tmp_path / "repo-a"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/owner-a/repo-a.git"], cwd=repo, check=True, capture_output=True)
    monkeypatch.setenv("FIXPILOT_REPAIR_REPO_PATH", str(repo))
    monkeypatch.delenv("FIXPILOT_REPAIR_REPO_MAP", raising=False)
    monkeypatch.delenv("FIXPILOT_REPAIR_TARGET_REPO", raising=False)
    with pytest.raises(RuntimeError) as exc:
        repair_manager.resolve_repo_for_full_name("owner-b/repo-b", require_exists=True)
    assert "mismatch" in str(exc.value).lower() or "refuses" in str(exc.value).lower()


def test_resolve_repo_accepts_matching_remote_and_env_override(monkeypatch, tmp_path):
    import repair_manager

    repo = tmp_path / "repo-a"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/owner-a/repo-a.git"], cwd=repo, check=True, capture_output=True)
    monkeypatch.setenv("FIXPILOT_REPAIR_REPO_PATH", str(repo))
    monkeypatch.delenv("FIXPILOT_REPAIR_REPO_MAP", raising=False)
    monkeypatch.delenv("FIXPILOT_REPAIR_TARGET_REPO", raising=False)
    resolved = repair_manager.resolve_repo_for_full_name("owner-a/repo-a", require_exists=True)
    assert resolved.resolve() == repo.resolve()


def test_resolve_repo_map_override(monkeypatch, tmp_path):
    import repair_manager

    repo = tmp_path / "mapped"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/mapped-org/mapped-repo.git"], cwd=repo, check=True, capture_output=True)
    monkeypatch.setenv("FIXPILOT_REPAIR_REPO_MAP", json.dumps({"mapped-org/mapped-repo": str(repo)}))
    monkeypatch.setenv("FIXPILOT_REPAIR_REPO_PATH", str(tmp_path / "wrong-default"))
    resolved = repair_manager.resolve_repo_for_full_name("mapped-org/mapped-repo", require_exists=True)
    assert resolved.resolve() == repo.resolve()


def test_different_investigation_cannot_silently_use_test_repo_default(monkeypatch, tmp_path):
    # Simulate the legacy default path pointing at repo A; investigation asks for repo B.
    import repair_manager

    repo_a = tmp_path / "test-repo-a"
    repo_a.mkdir()
    subprocess.run(["git", "init"], cwd=repo_a, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/test-owner/test-repo-a.git"], cwd=repo_a, check=True, capture_output=True)
    monkeypatch.setenv("FIXPILOT_REPAIR_REPO_PATH", str(repo_a))
    monkeypatch.delenv("FIXPILOT_REPAIR_REPO_MAP", raising=False)
    monkeypatch.delenv("FIXPILOT_REPAIR_TARGET_REPO", raising=False)
    with pytest.raises(RuntimeError):
        repair_manager.resolve_repo_for_investigation({"repository": "other-owner/other-repo", "full_name": "other-owner/other-repo"})


@pytest.mark.skipif(
    not Path(r"C:\FixPilot\repos\fixpilot-test-repo\.git").exists(),
    reason="Local FixPilot test repo clone not present in this workspace",
)
def test_current_configured_local_test_repo_resolves(monkeypatch):
    # Backward compatibility: existing local setup must keep working via config + remote validation.
    import repair_manager

    # Use explicit env overrides matching the known local setup (safe, no silent wrong-repo selection).
    monkeypatch.setenv("FIXPILOT_REPAIR_REPO_PATH", r"C:\FixPilot\repos\fixpilot-test-repo")
    monkeypatch.delenv("FIXPILOT_REPAIR_REPO_MAP", raising=False)
    monkeypatch.delenv("FIXPILOT_REPAIR_TARGET_REPO", raising=False)
    resolved = repair_manager.resolve_repo_for_full_name("roopashreejs08/fixpilot-test-repo", require_exists=True)
    assert resolved.exists()
    assert (resolved / ".git").exists()


def test_publish_remote_fallback_does_not_guess_hardcoded_repo(monkeypatch, tmp_path):
    from publish_manager import _get_remote_url

    # No valid repo/worktree context -> must fail clearly, not build a hardcoded remote.
    with pytest.raises(RuntimeError) as exc:
        _get_remote_url(repo_path=tmp_path / "missing", repair=None, investigation=None)
    assert "roopashreejs08/fixpilot-test-repo" not in str(exc.value)


# ------------------------------------------------------------
# Dev fixture parameterization (no real repo/run IDs as defaults)
# ------------------------------------------------------------


def test_send_webhook_fixture_defaults_are_placeholders():
    # Importing send_webhook is fine (no side effects except dotenv load).
    import send_webhook

    assert send_webhook.PLACEHOLDER["owner"] == "example-owner"
    assert send_webhook.PLACEHOLDER["repo"] == "example-repo"
    assert send_webhook.PLACEHOLDER["run_id"] == 1
    assert "roopashreejs08" not in json.dumps(send_webhook.PLACEHOLDER)
    assert "40912563407" not in json.dumps(send_webhook.PLACEHOLDER)


def test_send_webhook_fixture_builds_configured_payload():
    import send_webhook

    args = type("A", (), {
        "owner": "acme", "repo": "widgets", "run_id": 42,
        "commit_sha": "b" * 40, "branch": "dev", "workflow_name": "Build", "run_url": "",
    })()
    payload = send_webhook.build_payload(args)
    assert payload["repository"]["full_name"] == "acme/widgets"
    assert payload["workflow_run"]["id"] == 42
    assert payload["workflow_run"]["head_sha"] == "b" * 40
    assert "roopashreejs08" not in json.dumps(payload)
