import base64
import json

import pytest
from fastapi.testclient import TestClient

import github_auth
import main
import publish_manager
import repair_manager


client = TestClient(main.app)


def _base_repair(**overrides):
    r = {
        "repair_id": "repair_test123",
        "run_id": 40912563407,
        "repository": "roopashreejs08/fixpilot-test-repo",
        "commit_sha": "173b7def3caf4fbda5f163337642aaa0de983f36",
        "base_branch": "main",
        "branch": "fixpilot/repair-40912563407-173b7de-199fd7",
        "worktree_path": r"C:\FixPilot\repos\worktrees\repair_test123",
        "status": "verified",
        "verified": True,
        "human_approved": True,
        "publish_status": None,
        "files_changed": ["data_processor.py"],
        "diff": "diff --git a/data_processor.py b/data_processor.py\n+fixed",
        "title": "Fix normalize_csv_row",
        "rationale": "Minimal fix",
        "last_verification": {
            "verified": True,
            "command": {"display": "python -m pytest -q --tb=short tests/test_data_processor.py"},
            "preparation": {"image": "fixpilot-verify:test"},
            "baseline": {"status": "failed", "exit_code": 1, "timed_out": False, "target": "failing_commit"},
            "repaired": {"status": "passed", "exit_code": 0, "timed_out": False, "target": "repair_worktree"},
            "comparison": {
                "original_failure_reproduced": True,
                "improved": True,
                "fix_verified": True,
                "same_environment": True,
                "environment_image": "fixpilot-verify:test",
            },
        },
    }
    r.update(overrides)
    return r


def test_can_publish_requires_verified_and_human_approved(tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    repair = _base_repair(worktree_path=str(wt))
    ok, reason = publish_manager.can_publish_repair(repair)
    assert ok is True
    assert reason is None

    unverified = _base_repair(worktree_path=str(wt), verified=False, last_verification={"verified": False})
    ok, reason = publish_manager.can_publish_repair(unverified)
    assert ok is False
    assert "unverified" in (reason or "").lower()

    no_approval = _base_repair(worktree_path=str(wt), human_approved=False, status="verified")
    ok, reason = publish_manager.can_publish_repair(no_approval)
    assert ok is False
    assert "human approval" in (reason or "").lower()


def test_can_publish_rejects_base_branch(tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    repair = _base_repair(worktree_path=str(wt), branch="main")
    ok, reason = publish_manager.can_publish_repair(repair)
    assert ok is False
    assert "base" in (reason or "").lower()


def test_pr_body_includes_required_sections():
    repair = _base_repair()
    investigation = {
        "repository": "roopashreejs08/fixpilot-test-repo",
        "run_id": 40912563407,
        "workflow_name": "CI",
        "run_url": "https://github.com/x/y/actions/runs/1",
        "commit_sha": "173b7def3caf4fbda5f163337642aaa0de983f36",
        "branch": "main",
        "diagnosis": {
            "summary": "sum",
            "root_cause": "cause",
            "suggested_fix": "fix",
            "confidence": "high",
            "evidence": ["AssertionError: assert ..."],
        },
    }
    body = publish_manager._build_pr_body(repair, investigation)
    for marker in [
        "Original GitHub Actions failure",
        "AI investigation and root cause",
        "Files changed",
        "Repair diff",
        "Docker verification results",
        "Human review and merge decision required",
        "data_processor.py",
        "sum",
        "cause",
    ]:
        assert marker in body
    assert "auto-merge" in body.lower() or "Do not auto-merge" in body


def test_git_auth_header_uses_x_access_token_basic_auth():
    token = "ghs_example_installation_token_1234567890"
    header = publish_manager.build_github_installation_git_auth_header(token)
    assert header.startswith("AUTHORIZATION: basic ")
    encoded = header.split(" ", 2)[2]
    decoded = base64.b64decode(encoded).decode("utf-8")
    assert decoded == f"x-access-token:{token}"
    assert "bearer" not in header.lower()


def test_git_auth_env_does_not_put_token_in_argv_config(tmp_path):
    token = "ghs_secret_token_value"
    env = publish_manager._git_auth_env(token)
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_CONFIG_COUNT"] == "1"
    assert env["GIT_CONFIG_KEY_0"] == "http.extraheader"
    assert "x-access-token" in base64.b64decode(env["GIT_CONFIG_VALUE_0"].split(" ", 2)[2]).decode("utf-8")


def test_sanitize_sensitive_text_redacts_credentials():
    token = "ghs_verysecrettoken"
    msg = f"fatal: Authentication failed for https://x-access-token:{token}@github.com/o/r.git and AUTHORIZATION: basic QUJDREVGRw== and bearer ghs_verysecrettoken"
    out = publish_manager._sanitize_sensitive_text(msg, [token])
    assert token not in out
    assert "ghs_verysecrettoken" not in out
    assert "***" in out


@pytest.mark.anyio
async def test_publish_duplicate_pr_prevented(tmp_path, monkeypatch):
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").mkdir()
    repair = _base_repair(worktree_path=str(wt))
    monkeypatch.setattr(publish_manager, "_get_effective_repair", lambda rid: dict(repair))
    saved = []
    monkeypatch.setattr(publish_manager, "_sync_repair", lambda r: saved.append(dict(r)) or r)
    monkeypatch.setattr(publish_manager, "find_investigation_by_run_id", lambda rid: {"repository": repair["repository"], "diagnosis": {}})

    async def fake_token(repo, owner=None, force_refresh=False):
        return {"token": "tok", "repository_name": "fixpilot-test-repo", "owner": owner or "roopashreejs08",
                "installation_id": 1, "token_permissions": {"contents": "write", "pull_requests": "write"},
                "repository_selection": "selected", "cache_hit": False}
    async def fake_repo(token, owner, repo_name):
        return {"default_branch": "main", "owner": owner, "name": repo_name}
    async def fake_find(token, owner, repo_name, head_branch, head_owner=None):
        return {"number": 42, "html_url": "https://github.com/roopashreejs08/fixpilot-test-repo/pull/42", "state": "open", "head": head_branch, "head_sha": "abc", "base": "main"}

    monkeypatch.setattr(publish_manager, "get_installation_access_token", fake_token)
    monkeypatch.setattr(publish_manager, "get_repository", fake_repo)
    monkeypatch.setattr(publish_manager, "find_open_pull_request_for_head", fake_find)

    out = await publish_manager.publish_repair(repair["repair_id"])
    assert out["publish_status"] == "published"
    assert out["pr_number"] == 42
    assert "duplicate" in (out.get("publish_message") or "").lower()


def test_push_branch_sanitizes_auth_failure(monkeypatch, tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    token = "ghs_topsecret"
    monkeypatch.setattr(publish_manager, "_get_remote_url", lambda: "https://github.com/roopashreejs08/fixpilot-test-repo.git")

    class R:
        returncode = 128
        stdout = ""
        stderr = f"remote: invalid credentials\nfatal: Authentication failed for 'https://x-access-token:{token}@github.com/roopashreejs08/fixpilot-test-repo.git/'"

    monkeypatch.setattr(publish_manager.subprocess, "run", lambda *a, **k: R())
    out = publish_manager._push_branch(wt, "fixpilot/repair-test", token)
    assert out["ok"] is False
    assert token not in out["error"]
    assert token not in out.get("stderr", "")
    assert "Contents: Read and write" in out["error"] or "Authentication failed" in out["error"]


def test_publish_api_gates_unverified(monkeypatch):
    async def fake_publish(repair_id):
        raise ValueError("Repair must be verified by Docker evidence before publishing (approved but unverified repairs are never published)")
    monkeypatch.setattr(main, "publish_repair", fake_publish)
    resp = client.post("/repairs/repair_x/publish")
    assert resp.status_code == 400
    assert "unverified" in resp.json()["detail"].lower()


def test_pr_status_api_error_shape(monkeypatch):
    async def fake(repair_id):
        raise ValueError("Repair not found")
    monkeypatch.setattr(main, "get_repair_pr_status", fake)
    resp = client.get("/repairs/repair_missing/pr-status")
    assert resp.status_code == 400


def test_get_safe_token_diagnostics_never_includes_secrets():
    token_data = {
        "token": "ghs_SUPERSECRET_SHOULD_NEVER_APPEAR",
        "installation_id": 12345,
        "account": "roopashreejs08",
        "repository_id": 999,
        "repository_name": "fixpilot-test-repo",
        "owner": "roopashreejs08",
        "full_name": "roopashreejs08/fixpilot-test-repo",
        "token_permissions": {"contents": "write", "pull_requests": "write", "checks": "read", "metadata": "read"},
        "repository_selection": "selected",
        "token_repositories_count": 1,
        "expires_at": "2099-01-01T00:00:00Z",
        "cache_hit": True,
    }
    diag = github_auth.get_safe_token_diagnostics(token_data)
    dumped = json.dumps(diag)
    assert "ghs_SUPERSECRET_SHOULD_NEVER_APPEAR" not in dumped
    assert "token" not in diag
    assert diag["installation_id"] == 12345
    assert diag["owner"] == "roopashreejs08"
    assert diag["repository_name"] == "fixpilot-test-repo"
    assert diag["contents_permission"] == "write"
    assert diag["pull_requests_permission"] == "write"
    assert diag["repository_selection"] == "selected"
    assert diag["token_repositories_count"] == 1
    assert diag["cache_hit"] is True


def test_get_safe_token_diagnostics_handles_missing_permissions():
    diag = github_auth.get_safe_token_diagnostics({"installation_id": 1, "token_permissions": None})
    assert diag["token_permissions"] is None
    assert diag["contents_permission"] is None
    assert "token" not in diag


@pytest.mark.anyio
async def test_get_installation_token_diagnostics_reports_has_token_without_secret(monkeypatch):
    async def fake_get_token(repository_name, owner=None, force_refresh=False):
        return {
            "token": "ghs_NEVER_LEAK",
            "installation_id": 77,
            "owner": owner or "roopashreejs08",
            "repository_name": repository_name,
            "token_permissions": {"contents": "read"},
            "repository_selection": "selected",
            "cache_hit": force_refresh is False,
        }
    monkeypatch.setattr(github_auth, "get_installation_access_token", fake_get_token)
    diag = await github_auth.get_installation_token_diagnostics("fixpilot-test-repo", owner="roopashreejs08", force_refresh=True)
    dumped = json.dumps(diag)
    assert "ghs_NEVER_LEAK" not in dumped
    assert diag["has_token"] is True
    assert diag["contents_permission"] == "read"
    assert diag["installation_id"] == 77
    assert "token" not in diag


def test_debug_token_diagnostics_api_never_returns_token(monkeypatch):
    async def fake_diag(repository_name, owner=None, force_refresh=False):
        return {"installation_id": 1, "contents_permission": "write", "has_token": True, "owner": owner}
    monkeypatch.setattr(main, "get_installation_token_diagnostics", fake_diag)
    monkeypatch.setenv("FIXPILOT_ENABLE_DEBUG_ENDPOINTS", "1")
    resp = client.get("/debug/github/token-diagnostics?repository=fixpilot-test-repo&owner=roopashreejs08&force_refresh=false")
    assert resp.status_code == 200
    body = resp.json()
    dumped = json.dumps(body)
    assert body["ok"] is True
    assert "ghs_" not in dumped
    assert "github_pat_" not in dumped
    assert "token" not in (body.get("diagnostics") or {})  # no secret token key; has_token bool is fine
    assert body["diagnostics"]["contents_permission"] == "write"


def test_derive_combined_ci_state_completed_success_check_run_is_success_when_no_pending_contexts():
    # Real reported case shape: check run completed successfully; do not report pending
    # unless an actual pending/in-progress indicator exists in scoped ref data.
    statuses = []
    check_runs = [{"name": "test", "status": "completed", "conclusion": "success"}]
    assert github_auth._derive_combined_ci_state(statuses, check_runs) == "success"


def test_derive_combined_ci_state_pending_commit_status_context_keeps_pending():
    # A still-pending commit status context is incomplete evidence; never fabricate success.
    statuses = [{"context": "legacy", "state": "pending"}]
    check_runs = [{"name": "test", "status": "completed", "conclusion": "success"}]
    assert github_auth._derive_combined_ci_state(statuses, check_runs) == "pending"


def test_derive_combined_ci_state_in_progress_is_pending():
    check_runs = [{"name": "test", "status": "in_progress", "conclusion": None}]
    assert github_auth._derive_combined_ci_state([], check_runs) == "pending"


def test_derive_combined_ci_state_failure_is_failure():
    check_runs = [
        {"name": "lint", "status": "completed", "conclusion": "success"},
        {"name": "test", "status": "completed", "conclusion": "failure"},
    ]
    assert github_auth._derive_combined_ci_state([], check_runs) == "failure"


def test_derive_combined_ci_state_neutral_skipped_can_be_success_when_no_failures():
    check_runs = [
        {"name": "lint", "status": "completed", "conclusion": "skipped"},
        {"name": "test", "status": "completed", "conclusion": "neutral"},
    ]
    assert github_auth._derive_combined_ci_state([], check_runs) == "success"


def test_derive_combined_ci_state_missing_data_is_unknown():
    assert github_auth._derive_combined_ci_state([], []) == "unknown"


def test_derive_combined_ci_state_commit_status_failure_reported():
    statuses = [{"context": "ci", "state": "failure"}]
    check_runs = [{"name": "test", "status": "completed", "conclusion": "success"}]
    assert github_auth._derive_combined_ci_state(statuses, check_runs) == "failure"


@pytest.mark.anyio
async def test_publish_push_failure_records_safe_auth_diagnostics(tmp_path, monkeypatch):
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").mkdir()
    repair = _base_repair(worktree_path=str(wt))
    monkeypatch.setattr(publish_manager, "_get_effective_repair", lambda rid: dict(repair))
    saved = []
    monkeypatch.setattr(publish_manager, "_sync_repair", lambda r: saved.append(dict(r)) or r)
    monkeypatch.setattr(publish_manager, "find_investigation_by_run_id", lambda rid: {"repository": repair["repository"], "diagnosis": {}})
    monkeypatch.setattr(publish_manager, "_ensure_worktree_committed", lambda r: "deadbeef")
    monkeypatch.setattr(publish_manager, "_push_branch", lambda wt, branch, token: {"ok": False, "error": "403 denied", "stderr": "403", "stdout": ""})

    async def fake_token(repo, owner=None):
        return {"token": "ghs_secret", "repository_name": repo, "owner": owner or "roopashreejs08", "installation_id": 55,
                "token_permissions": {"contents": "read"}, "repository_selection": "selected", "cache_hit": True}
    async def fake_repo(token, owner, repo_name):
        return {"default_branch": "main", "owner": owner, "name": repo_name}
    async def fake_find(*a, **k):
        return None

    monkeypatch.setattr(publish_manager, "get_installation_access_token", fake_token)
    monkeypatch.setattr(publish_manager, "get_repository", fake_repo)
    monkeypatch.setattr(publish_manager, "find_open_pull_request_for_head", fake_find)

    out = await publish_manager.publish_repair(repair["repair_id"])
    assert out["publish_status"] == "publish_failed"
    assert "contents permission" in (out.get("publish_error") or "")
    assert "read" in (out.get("publish_error") or "")
    diag = out.get("publish_auth_diagnostics") or {}
    assert diag.get("contents_permission") == "read"
    assert "ghs_secret" not in json.dumps(out)
