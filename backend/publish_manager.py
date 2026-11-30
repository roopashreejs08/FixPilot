import base64
import json
import logging
import os
import re
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from github_auth import (
    create_pull_request,
    find_open_pull_request_for_head,
    get_combined_check_status,
    get_installation_access_token,
    get_pull_request,
    get_repository,
    get_safe_token_diagnostics,
)
from investigation_store import find_investigation_by_run_id, get_repair_record, save_repair_record
from logging_utils import get_logger, log_event, redact_secrets, safe_error_payload
from repair_manager import _run_git, get_repair, _record_repair, get_repo_path_for_repair

_publish_locks: dict[str, threading.Lock] = {}
_publish_locks_guard = threading.Lock()

MAX_PR_BODY_DIFF_CHARS = 12000
MAX_PUBLISH_ATTEMPTS = int(os.getenv("FIXPILOT_MAX_PUBLISH_ATTEMPTS", "4"))
_log = get_logger("publish_manager")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _lock_for(repair_id: str) -> threading.Lock:
    with _publish_locks_guard:
        lock = _publish_locks.get(repair_id)
        if lock is None:
            lock = threading.Lock()
            _publish_locks[repair_id] = lock
        return lock


def _split_owner_repo(full_name: str) -> tuple[str, str]:
    if not isinstance(full_name, str) or "/" not in full_name:
        raise ValueError("Repository full name (owner/repo) is required")
    owner, repo = full_name.split("/", 1)
    if not owner or not repo:
        raise ValueError("Invalid repository full name")
    return owner, repo


def _sync_repair(record: dict[str, Any]) -> dict[str, Any]:
    # Persist to SQLite and keep in-memory repair manager state aligned (Day 6/7 compatibility).
    try:
        save_repair_record(record)
    except Exception:
        pass
    try:
        return _record_repair(record)
    except Exception:
        return record


def _get_effective_repair(repair_id: str) -> dict[str, Any] | None:
    rec = get_repair(repair_id)
    if rec:
        return rec
    persisted = get_repair_record(repair_id)
    if persisted:
        try:
            _record_repair(persisted)
        except Exception:
            pass
        return persisted
    return None


def _verification_verified(repair: dict[str, Any]) -> bool:
    if repair.get("verified") is True:
        return True
    lv = repair.get("last_verification") or {}
    if isinstance(lv, dict) and lv.get("verified") is True:
        return True
    return False


def _human_approved(repair: dict[str, Any]) -> bool:
    if repair.get("human_approved") is True:
        return True
    # Backward compatibility for Day 6 records that used status=approved without explicit flag.
    if repair.get("status") == "approved" and repair.get("approved_at") and not _verification_verified(repair):
        return True
    return False


def can_publish_repair(repair: dict[str, Any]) -> tuple[bool, str | None]:
    if not isinstance(repair, dict):
        return False, "Repair record missing"
    if repair.get("status") in {"rejected", "cancelled", "failed"}:
        return False, f"Repair status '{repair.get('status')}' cannot be published"
    if repair.get("publish_status") == "published" and repair.get("pr_url"):
        return True, None
    if not _verification_verified(repair):
        return False, "Repair must be verified by Docker evidence before publishing (approved but unverified repairs are never published)"
    if not _human_approved(repair):
        return False, "Human approval is required before publishing"
    if not repair.get("branch"):
        return False, "Repair branch is missing"
    if not repair.get("worktree_path") or not Path(repair["worktree_path"]).exists():
        return False, "Repair worktree is missing; propose/verify a new repair"
    base = repair.get("base_branch") or "main"
    if repair.get("branch") == base:
        return False, "Refusing to publish: head branch equals base branch"
    return True, None


def _build_pr_body(repair: dict[str, Any], investigation: dict[str, Any] | None) -> str:
    inv = investigation or {}
    diag = inv.get("diagnosis") or {}
    verification = repair.get("last_verification") or {}
    baseline = (verification.get("baseline") or {}) if isinstance(verification, dict) else {}
    repaired_run = (verification.get("repaired") or {}) if isinstance(verification, dict) else {}
    comparison = (verification.get("comparison") or {}) if isinstance(verification, dict) else {}
    prep = (verification.get("preparation") or {}) if isinstance(verification, dict) else {}

    files_changed = repair.get("files_changed") or []
    files_lines = "\n".join(f"- `{f}`" for f in files_changed) if files_changed else "- (none recorded)"
    evidence_lines = "\n".join(f"- {e}" for e in (diag.get("evidence") or [])[:8]) if isinstance(diag.get("evidence"), list) else "- (none)"
    diff = repair.get("diff") or ""
    if len(diff) > MAX_PR_BODY_DIFF_CHARS:
        diff = diff[:MAX_PR_BODY_DIFF_CHARS] + "\n... [diff truncated for PR description; see full diff in FixPilot/dashboard]"
    diff_block = f"```diff\n{diff}\n```" if diff.strip() else "_No diff captured._"

    body = f"""## FixPilot automated repair (human-approved)

> **Safety:** This PR was created only after Docker verification evidence and explicit human approval in FixPilot. **Do not auto-merge.** Human review and merge decision required.

### Original GitHub Actions failure
- **Repository:** {inv.get('repository') or repair.get('repository') or 'unknown'}
- **Workflow:** {inv.get('workflow_name') or 'unknown'}
- **Run:** [{inv.get('run_id') or repair.get('run_id')}]({inv.get('run_url') or ''})
- **Failing commit (base context):** `{repair.get('commit_sha') or inv.get('commit_sha') or ''}`
- **Branch (failing context):** `{inv.get('branch') or ''}`

### AI investigation and root cause
- **Summary:** {diag.get('summary') or 'N/A'}
- **Root cause:** {diag.get('root_cause') or 'N/A'}
- **Suggested fix (guidance):** {diag.get('suggested_fix') or 'N/A'}
- **Confidence:** {diag.get('confidence') or 'N/A'}

**Evidence excerpts:**
{evidence_lines}

### Repair rationale (FixPilot)
{repair.get('rationale') or 'N/A'}

### Files changed
{files_lines}

### Repair diff
{diff_block}

### Docker verification results (evidence-based)
- **Verified:** `{verification.get('verified') if isinstance(verification, dict) else repair.get('verified')}`
- **Command:** `{((verification.get('command') or {}).get('display') if isinstance(verification, dict) else '') or 'N/A'}`
- **Environment/image:** `{comparison.get('environment_image') or prep.get('image') or 'N/A'}`
- **Same environment:** `{comparison.get('same_environment')}`
- **Baseline ({baseline.get('target') or 'failing commit'}):** status=`{baseline.get('status')}`, exit=`{baseline.get('exit_code')}`, timed_out=`{baseline.get('timed_out')}`
- **Repaired ({repaired_run.get('target') or 'repair worktree'}):** status=`{repaired_run.get('status')}`, exit=`{repaired_run.get('exit_code')}`, timed_out=`{repaired_run.get('timed_out')}`
- **Original failure reproduced:** `{comparison.get('original_failure_reproduced')}`
- **Improved/fix verified:** improved=`{comparison.get('improved')}`, fix_verified=`{comparison.get('fix_verified')}`

---
*Generated by FixPilot. Please review carefully before merging.*
"""
    return body


def _ensure_worktree_committed(repair: dict[str, Any]) -> str:
    worktree = Path(repair["worktree_path"])
    if not worktree.exists():
        raise RuntimeError("Repair worktree not found")
    branch = repair["branch"]
    # Ensure git identity exists locally for commit (non-destructive config in worktree not needed; use -c).
    status = _run_git(["status", "--porcelain"], worktree, check=False)
    if (status.stdout or "").strip():
        _run_git(["add", "-A"], worktree)
        title = (repair.get("title") or "FixPilot repair").strip().replace("\n", " ")[:120]
        msg = f"fixpilot: {title}\n\nRepair: {repair.get('repair_id')}\nRun: {repair.get('run_id')}"
        commit = _run_git(
            ["-c", "user.name=FixPilot", "-c", "user.email=fixpilot@local", "commit", "-m", msg],
            worktree,
            check=False,
        )
        if commit.returncode != 0:
            # If nothing to commit, continue; otherwise fail
            out = ((commit.stderr or "") + "\n" + (commit.stdout or "")).lower()
            if "nothing to commit" not in out:
                raise RuntimeError(f"Failed to commit repair changes: {(commit.stderr or commit.stdout or '')[:600]}")
    sha = _run_git(["rev-parse", "HEAD"], worktree)
    head_sha = (sha.stdout or "").strip()
    # Safety: never operate on base branch
    cur = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], worktree)
    cur_branch = (cur.stdout or "").strip()
    if cur_branch and repair.get("base_branch") and cur_branch == repair.get("base_branch"):
        raise RuntimeError("Refusing to publish from the base branch")
    if cur_branch != branch:
        # worktree should already be on repair branch; do not switch to base
        if cur_branch == "HEAD":
            pass
        elif cur_branch == (repair.get("base_branch") or "main"):
            raise RuntimeError("Repair worktree is on base branch; refusing to publish")
    return head_sha


def _get_remote_url(repo_path: Path | None = None, repair: dict[str, Any] | None = None, investigation: dict[str, Any] | None = None) -> str:
    candidate = repo_path
    # Backward compatibility: older callers passed no args and expected REPAIR_REPO_PATH.
    if candidate is None and repair is None and investigation is None:
        try:
            import repair_manager as _rm
            candidate = getattr(_rm, "REPAIR_REPO_PATH", None)
        except Exception:
            candidate = None
    if candidate is None and repair is not None:
        try:
            wt = repair.get("worktree_path")
            if wt and Path(wt).exists():
                candidate = Path(wt)
        except Exception:
            candidate = None
    if candidate is None and repair is not None:
        try:
            candidate = get_repo_path_for_repair(repair, investigation)
        except Exception:
            candidate = None
    if candidate is None or not Path(candidate).exists():
        raise RuntimeError(
            "Could not resolve a local repository/worktree to determine git remote. "
            "Configure the correct local clone for this repository."
        )
    r = _run_git(["remote", "get-url", "origin"], Path(candidate), check=False)
    url = (r.stdout or "").strip()
    if not url:
        raise RuntimeError(
            "Git remote 'origin' is not configured for the resolved repair repository. "
            "Configure a valid origin remote; FixPilot does not guess repository targets."
        )
    # Best-effort safety: if investigation repo is known, ensure remote points to same owner/repo.
    expected = None
    if repair and isinstance(repair.get("repository"), str):
        expected = repair.get("repository")
    if not expected and investigation:
        expected = investigation.get("repository") or investigation.get("full_name")
    if isinstance(expected, str) and "/" in expected:
        try:
            from repair_manager import _parse_repo_from_remote_url  # local helper
        except Exception:
            _parse_repo_from_remote_url = None
        if _parse_repo_from_remote_url:
            remote_name = _parse_repo_from_remote_url(url)
            if remote_name and remote_name.lower() != expected.strip().lower():
                raise RuntimeError(
                    f"Refusing to push: git remote resolves to '{remote_name}' but repair targets '{expected}'."
                )
    return url


def _sanitize_sensitive_text(text: Any, secrets: list[str] | None = None) -> str:
    if text is None:
        return ""
    s = text if isinstance(text, str) else str(text)
    for secret in secrets or []:
        if isinstance(secret, str) and secret:
            s = s.replace(secret, "***")
    # Redact common credential patterns defensively (never log tokens).
    s = re.sub(r"(x-access-token:)([^@\s'\"\\]+)", r"\1***", s, flags=re.IGNORECASE)
    s = re.sub(r"(AUTHORIZATION:\s*basic\s+)[A-Za-z0-9+/=]+", r"\1***", s, flags=re.IGNORECASE)
    s = re.sub(r"(AUTHORIZATION:\s*bearer\s+)[A-Za-z0-9._\-]+", r"\1***", s, flags=re.IGNORECASE)
    s = re.sub(r"(ghs_[A-Za-z0-9]+)", "***", s)
    s = re.sub(r"(github_pat_[A-Za-z0-9_]+)", "***", s)
    s = re.sub(r"(AIza[0-9A-Za-z\-_]+)", "***", s)
    return redact_secrets(s)[:1200]


def build_github_installation_git_auth_header(token: str) -> str:
    """Build GitHub-supported HTTPS Basic auth for Git smart HTTP using an installation token.

    GitHub App installation tokens authenticate git operations over HTTPS as:
      username: x-access-token
      password: <installation access token>
    """
    if not isinstance(token, str) or not token.strip():
        raise ValueError("Installation token is required for git authentication")
    raw = f"x-access-token:{token}".encode("utf-8")
    return "AUTHORIZATION: basic " + base64.b64encode(raw).decode("ascii")


def _git_auth_env(token: str) -> dict[str, str]:
    """Pass http.extraheader via GIT_CONFIG_* env vars to avoid placing token in argv."""
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_COUNT"] = "1"
    env["GIT_CONFIG_KEY_0"] = "http.extraheader"
    env["GIT_CONFIG_VALUE_0"] = build_github_installation_git_auth_header(token)
    return env


def _push_branch(worktree: Path, branch: str, token: str, repair: dict[str, Any] | None = None, investigation: dict[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(branch, str) or not branch or branch in {"main", "master"}:
        raise RuntimeError("Refusing to push unsafe/base branch")
    try:
        remote = _get_remote_url(worktree, repair=repair, investigation=investigation)
    except TypeError:
        # Backward compatibility with older monkeypatches/callers.
        remote = _get_remote_url()
    secrets = [token]
    cmd = ["git", "push", remote, f"HEAD:refs/heads/{branch}"]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(worktree),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_git_auth_env(token),
        )
    except Exception as exc:
        return {"ok": False, "error": _sanitize_sensitive_text(exc, secrets), "stdout": "", "stderr": _sanitize_sensitive_text(exc, secrets)}

    stdout = _sanitize_sensitive_text(proc.stdout or "", secrets)
    stderr = _sanitize_sensitive_text(proc.stderr or "", secrets)
    if proc.returncode != 0:
        err = (stderr + "\n" + stdout).strip() or "git push failed"
        low = err.lower()
        if "authentication failed" in low or "invalid credentials" in low or "403" in low:
            err += (
                "\n[FixPilot hint] GitHub rejected git credentials. Verify the GitHub App is installed on the target "
                "repository and has repository permission Contents: Read and write (then accept updated installation permissions). "
                "FixPilot uses a repository-scoped installation token with x-access-token Basic auth; it never pushes to the base branch."
            )
        return {"ok": False, "error": err[:1200], "stdout": stdout, "stderr": stderr}
    return {"ok": True, "stdout": stdout, "stderr": stderr}


async def publish_repair(repair_id: str) -> dict[str, Any]:
    lock = _lock_for(repair_id)
    with lock:
        repair = _get_effective_repair(repair_id)
        if not repair:
            raise ValueError("Repair not found")
        # Idempotent: already published
        if repair.get("publish_status") == "published" and repair.get("pr_url") and repair.get("pr_number"):
            repair["publish_message"] = "Pull request already published."
            return _sync_repair(repair)

        ok, reason = can_publish_repair(repair)
        if not ok:
            raise ValueError(reason or "Repair is not eligible for publishing")

        attempts = int(repair.get("publish_attempts") or 0)
        if attempts >= MAX_PUBLISH_ATTEMPTS and repair.get("publish_status") == "publish_failed":
            raise ValueError(f"Publish retry cap reached ({MAX_PUBLISH_ATTEMPTS}). Review the error and create a new repair if needed.")

        repair["publish_attempts"] = attempts + 1
        repair["publish_status"] = "publishing"
        repair["publish_error"] = None
        repair["publish_started_at"] = _now_iso()
        repair["updated_at"] = _now_iso()
        _sync_repair(repair)
        log_event(
            _log,
            20,
            "publish_started",
            "Repair publish started",
            component="publish_manager",
            repair_id=repair_id,
            repository=repair.get("repository"),
            run_id=repair.get("run_id"),
            operation="publish_repair",
            status="publishing",
        )

    # Perform network/git operations outside lock except state transitions
    try:
        repair = _get_effective_repair(repair_id) or repair
        investigation = find_investigation_by_run_id(repair.get("run_id")) if repair.get("run_id") is not None else None
        full_name = repair.get("repository") or (investigation or {}).get("repository") or (investigation or {}).get("full_name") or ""
        owner, repo_name = _split_owner_repo(full_name)
        branch = repair["branch"]
        worktree = Path(repair["worktree_path"])

        # Get installation token (existing GitHub App flow). Pass owner for precise
        # installation/repository selection and safe diagnostics.
        token_data = await get_installation_access_token(repo_name, owner=owner)
        token = token_data["token"]
        repair["publish_auth_diagnostics"] = get_safe_token_diagnostics(token_data)
        repo_info = await get_repository(token, owner, repo_name)
        base_branch = repo_info.get("default_branch") or repair.get("base_branch") or "main"
        if branch == base_branch:
            raise RuntimeError("Refusing to publish: repair branch equals repository base branch")
        repair["base_branch"] = base_branch
        repair["repo_owner"] = owner
        repair["repo_name"] = repo_name

        # Duplicate PR prevention
        existing_pr = await find_open_pull_request_for_head(token, owner, repo_name, branch, head_owner=owner)
        if existing_pr and existing_pr.get("number"):
            repair["publish_status"] = "published"
            repair["publish_error"] = None
            repair["pr_number"] = existing_pr.get("number")
            repair["pr_url"] = existing_pr.get("html_url")
            repair["pr_state"] = existing_pr.get("state")
            repair["pr_head_sha"] = existing_pr.get("head_sha")
            repair["pr_base"] = existing_pr.get("base") or base_branch
            repair["published_at"] = repair.get("published_at") or _now_iso()
            repair["publish_message"] = "Existing open pull request found; duplicate PR creation prevented."
            repair["updated_at"] = _now_iso()
            log_event(_log, 20, "publish_completed", "Existing PR found; duplicate prevented", component="publish_manager", repair_id=repair_id, repository=full_name, run_id=repair.get("run_id"), status="published", data={"pr_number": repair.get("pr_number")})
            return _sync_repair(repair)

        # Commit locally (if needed) then push repair branch only
        head_sha = _ensure_worktree_committed(repair)
        repair["head_sha"] = head_sha
        repair["publish_status"] = "pushing"
        repair["updated_at"] = _now_iso()
        _sync_repair(repair)

        try:
            push_result = _push_branch(worktree, branch, token, repair=repair, investigation=investigation)
        except TypeError:
            push_result = _push_branch(worktree, branch, token)
        if not push_result.get("ok"):
            err_msg = f"Branch push failed: {push_result.get('error','unknown error')}"
            auth_diag = repair.get("publish_auth_diagnostics") or get_safe_token_diagnostics(token_data)
            if isinstance(auth_diag, dict):
                contents = auth_diag.get("contents_permission")
                repo_sel = auth_diag.get("repository_selection")
                if contents != "write":
                    err_msg += f"\n[FixPilot diagnostics] Installation token contents permission={contents!r} (expected 'write'), repository_selection={repo_sel!r}, installation_id={auth_diag.get('installation_id')}, cache_hit={auth_diag.get('cache_hit')}. A cached pre-permission token or unaccepted updated permissions can cause 403. Safe metadata only; token not included."
            raise RuntimeError(err_msg)
        repair["remote_branch"] = branch
        repair["pushed_at"] = _now_iso()
        repair["publish_status"] = "creating_pr"
        repair["updated_at"] = _now_iso()
        _sync_repair(repair)

        # Re-check duplicate PR after push (race/retry safety)
        existing_pr = await find_open_pull_request_for_head(token, owner, repo_name, branch, head_owner=owner)
        if existing_pr and existing_pr.get("number"):
            pr = existing_pr
            repair["publish_message"] = "Pull request already exists after push; duplicate creation prevented."
        else:
            title = f"FixPilot: {(repair.get('title') or 'automated repair').strip()}"[:240]
            body = _build_pr_body(repair, investigation)
            try:
                pr = await create_pull_request(token, owner, repo_name, title=title, head=branch, base=base_branch, body=body)
                repair["publish_message"] = "Pull request created."
                log_event(_log, 20, "pr_created", "Pull request created", component="publish_manager", repair_id=repair_id, repository=full_name, run_id=repair.get("run_id"), status="created", data={"pr_number": pr.get("number")})
            except Exception as pr_exc:
                # Uncertain/non-idempotent outcome: never create a duplicate. Check for existing PR.
                recovered = None
                try:
                    recovered = await find_open_pull_request_for_head(token, owner, repo_name, branch, head_owner=owner)
                except Exception:
                    recovered = None
                if recovered and recovered.get("number"):
                    pr = recovered
                    repair["publish_message"] = "Pull request create response was uncertain/failed; existing PR found and adopted (duplicate prevented)."
                    log_event(_log, 30, "pr_create_recovered", "PR create failed but existing PR found", component="publish_manager", repair_id=repair_id, repository=full_name, run_id=repair.get("run_id"), status="recovered", data={"pr_number": pr.get("number"), **safe_error_payload(pr_exc, category="create_pr")})
                else:
                    raise

        repair["publish_status"] = "published"
        repair["publish_error"] = None
        repair["pr_number"] = pr.get("number")
        repair["pr_url"] = pr.get("html_url")
        repair["pr_state"] = pr.get("state")
        repair["pr_head_sha"] = pr.get("head_sha") or head_sha
        repair["pr_base"] = pr.get("base") or base_branch
        repair["published_at"] = _now_iso()
        repair["updated_at"] = _now_iso()

        # Fetch initial CI/check status (best effort)
        try:
            checks = await get_combined_check_status(token, owner, repo_name, repair["pr_head_sha"] or branch)
            repair["ci_status"] = checks
            repair["ci_status_updated_at"] = _now_iso()
            log_event(_log, 20, "pr_ci_status_refreshed", "PR CI status refreshed after publish", component="publish_manager", repair_id=repair_id, repository=full_name, run_id=repair.get("run_id"), status="ok")
        except Exception as e:
            repair["ci_status_error"] = _sanitize_sensitive_text(str(e), [token])[:300]
        log_event(_log, 20, "publish_completed", "Repair publish completed", component="publish_manager", repair_id=repair_id, repository=full_name, run_id=repair.get("run_id"), status="published", data={"pr_number": repair.get("pr_number")})
        return _sync_repair(repair)
    except Exception as exc:
        err = str(exc)
        # sanitize token if somehow present
        try:
            token
        except Exception:
            token = None
        try:
            token_data
        except Exception:
            token_data = None
        if token:
            err = err.replace(token, "***")
        repair = _get_effective_repair(repair_id) or repair
        if isinstance(token_data, dict) and not repair.get("publish_auth_diagnostics"):
            try:
                repair["publish_auth_diagnostics"] = get_safe_token_diagnostics(token_data)
            except Exception:
                pass
        repair["publish_status"] = "publish_failed"
        repair["publish_error"] = _sanitize_sensitive_text(err, [token] if token else None)[:1600]
        repair["updated_at"] = _now_iso()
        log_event(
            _log,
            logging.ERROR,
            "publish_failed",
            "Repair publish failed",
            component="publish_manager",
            repair_id=repair_id,
            repository=repair.get("repository"),
            run_id=repair.get("run_id"),
            operation="publish_repair",
            status="failed",
            data=safe_error_payload(exc, category="publish"),
        )
        return _sync_repair(repair)


async def get_repair_pr_status(repair_id: str) -> dict[str, Any]:
    repair = _get_effective_repair(repair_id)
    if not repair:
        raise ValueError("Repair not found")
    investigation = find_investigation_by_run_id(repair.get("run_id")) if repair.get("run_id") is not None else None
    full_name = repair.get("repository") or (investigation or {}).get("repository") or (investigation or {}).get("full_name") or ""
    owner, repo_name = _split_owner_repo(full_name)
    token_data = await get_installation_access_token(repo_name, owner=owner)
    token = token_data["token"]
    if not repair.get("pr_number"):
        # best-effort: find by head
        if repair.get("branch"):
            pr = await find_open_pull_request_for_head(token, owner, repo_name, repair["branch"], head_owner=owner)
            if pr and pr.get("number"):
                repair["pr_number"] = pr.get("number")
                repair["pr_url"] = pr.get("html_url")
                repair["pr_state"] = pr.get("state")
                repair["pr_head_sha"] = pr.get("head_sha")
                repair["publish_status"] = "published"
    pr = None
    if repair.get("pr_number"):
        pr = await get_pull_request(token, owner, repo_name, int(repair["pr_number"]))
        repair["pr_url"] = pr.get("html_url") or repair.get("pr_url")
        repair["pr_state"] = pr.get("state")
        repair["pr_head_sha"] = pr.get("head_sha") or repair.get("pr_head_sha")
        repair["pr_mergeable_state"] = pr.get("mergeable_state")
        if pr.get("merged"):
            repair["pr_state"] = "merged"
    ref = repair.get("pr_head_sha") or repair.get("head_sha") or repair.get("branch")
    if ref:
        try:
            checks = await get_combined_check_status(token, owner, repo_name, ref)
            repair["ci_status"] = checks
            repair["ci_status_updated_at"] = _now_iso()
            repair["ci_status_error"] = None
        except Exception as exc:
            # Preserve previously valid status; never fabricate success.
            repair["ci_status_error"] = _sanitize_sensitive_text(str(exc), [token])[:300]
            log_event(_log, 30, "pr_ci_status_refresh_failed", "PR CI status refresh failed; preserving prior status", component="publish_manager", repair_id=repair_id, repository=full_name, run_id=repair.get("run_id"), status="warning", data=safe_error_payload(exc, category="ci_status"))
    repair["updated_at"] = _now_iso()
    _sync_repair(repair)
    log_event(_log, 20, "pr_ci_status_refreshed", "PR/CI status refresh attempted", component="publish_manager", repair_id=repair_id, repository=full_name, run_id=repair.get("run_id"), status="ok" if not repair.get("ci_status_error") else "partial")
    return {"repair": repair, "pull_request": pr, "ci_status": repair.get("ci_status")}
