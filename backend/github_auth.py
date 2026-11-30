
import asyncio
import base64
import io
import os
import random
import re
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx
import jwt
from dotenv import load_dotenv


# --------------------------------------------------
# Configuration
# --------------------------------------------------

load_dotenv(Path(__file__).parent / ".env")

GITHUB_API_BASE_URL = os.getenv(
    "GITHUB_API_BASE_URL",
    "https://api.github.com",
).rstrip("/")

# Cache installation tokens in memory only. Never log or persist token values.
_TOKEN_CACHE: dict[tuple[int, int], dict] = {}

# Maximum permitted workflow log download: 5 MB by default.
DEFAULT_MAX_LOG_BYTES = 5_000_000
MAX_ALLOWED_LOG_BYTES = 20_000_000

# Only allow HTTPS redirects to these trusted download domains.
ALLOWED_LOG_DOWNLOAD_HOSTS = (
    "github.com",
    "githubusercontent.com",
    "amazonaws.com",
)

GITHUB_REQUEST_MAX_ATTEMPTS = int(os.getenv("FIXPILOT_GITHUB_REQUEST_MAX_ATTEMPTS", "3"))
GITHUB_REQUEST_TIMEOUT_SECONDS = float(os.getenv("FIXPILOT_GITHUB_REQUEST_TIMEOUT_SECONDS", "20"))


def _sanitize_github_error_text(text: Any, limit: int = 500) -> str:
    t = text if isinstance(text, str) else str(text or "")
    # Never include auth material if present.
    t = re.sub(r"(?i)(authorization\s*:\s*bearer\s+)[^\s,;\"']+", r"\1[REDACTED]", t)
    t = re.sub(r"\bgh[pousr]_[A-Za-z0-9_]+\b", "[REDACTED]", t)
    t = re.sub(r"\bgithub_pat_[A-Za-z0-9_]+\b", "[REDACTED]", t)
    t = re.sub(r"\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\b", "[REDACTED_JWT]", t)
    return t[:limit]


def _retry_after_seconds(response: httpx.Response) -> float | None:
    val = response.headers.get("retry-after")
    if not val:
        return None
    try:
        s = float(val)
        return max(0.0, min(s, 60.0))
    except Exception:
        return None


def _is_transient_github_status(status: int, response: httpx.Response | None = None) -> bool:
    if status in {429, 500, 502, 503, 504}:
        return True
    if status == 403 and response is not None:
        # Secondary rate limits often return 403 with guidance; treat as transient when safe to retry.
        txt = (response.text or "").lower()
        remaining = response.headers.get("x-ratelimit-remaining")
        if remaining == "0":
            return True
        if "rate limit" in txt or "secondary rate limit" in txt or "abuse detection" in txt:
            return True
    return False


async def _github_request_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict | None = None,
    params: dict | None = None,
    json_body: Any = None,
    max_attempts: int | None = None,
    idempotent: bool = True,
) -> httpx.Response:
    attempts = max(1, int(max_attempts or GITHUB_REQUEST_MAX_ATTEMPTS))
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            resp = await client.request(method, url, headers=headers, params=params, json=json_body)
            if resp.status_code >= 400 and _is_transient_github_status(resp.status_code, resp) and idempotent and attempt < attempts:
                delay = _retry_after_seconds(resp)
                if delay is None:
                    delay = min(8.0, 0.5 * (2 ** (attempt - 1))) + random.uniform(0, 0.2)
                await asyncio.sleep(delay)
                continue
            return resp
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = exc
            if not idempotent or attempt >= attempts:
                raise
            delay = min(8.0, 0.5 * (2 ** (attempt - 1))) + random.uniform(0, 0.2)
            await asyncio.sleep(delay)
    if last_exc:
        raise last_exc
    raise RuntimeError("GitHub request failed")


# --------------------------------------------------
# GitHub API helpers
# --------------------------------------------------

def github_headers(token: str) -> dict:
    """Build standard GitHub API request headers."""

    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def create_app_jwt() -> str:
    """Create a short-lived JWT for GitHub App authentication."""

    app_id = os.getenv("GITHUB_APP_ID")
    private_key_path = os.getenv("GITHUB_PRIVATE_KEY_PATH")

    if not app_id:
        raise RuntimeError("GITHUB_APP_ID is missing from backend/.env")

    if not private_key_path:
        raise RuntimeError(
            "GITHUB_PRIVATE_KEY_PATH is missing from backend/.env"
        )

    key_path = Path(private_key_path)

    if not key_path.is_absolute():
        key_path = Path(__file__).parent / key_path

    if not key_path.is_file():
        raise RuntimeError(
            f"GitHub private key file not found: {key_path}"
        )

    private_key = key_path.read_text(encoding="utf-8")
    now = int(time.time())

    payload = {
        "iat": now - 60,
        "exp": now + 540,
        "iss": app_id,
    }

    return jwt.encode(
        payload,
        private_key,
        algorithm="RS256",
    )


def _validate_run_id(run_id: int) -> None:
    """Reject invalid GitHub Actions workflow run IDs."""

    if (
        not isinstance(run_id, int)
        or isinstance(run_id, bool)
        or run_id <= 0
    ):
        raise ValueError("run_id must be a positive integer")


def _validate_repository(
    owner: str,
    repository_name: str,
) -> None:
    """Validate repository path components before building API URLs."""

    if (
        not isinstance(owner, str)
        or not owner.strip()
        or "/" in owner
        or "\\" in owner
    ):
        raise ValueError("owner must be a valid GitHub owner name")

    if (
        not isinstance(repository_name, str)
        or not repository_name.strip()
        or "/" in repository_name
        or "\\" in repository_name
    ):
        raise ValueError(
            "repository_name must be a valid repository name"
        )


# --------------------------------------------------
# Verify GitHub App authentication
# --------------------------------------------------

async def get_app_details() -> dict:
    """Return details of the authenticated GitHub App."""

    app_jwt = create_app_jwt()

    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(
            f"{GITHUB_API_BASE_URL}/app",
            headers=github_headers(app_jwt),
        )

    if response.status_code != 200:
        raise RuntimeError(
            f"GitHub App authentication failed "
            f"({response.status_code}): {response.text[:500]}"
        )

    return response.json()


# --------------------------------------------------
# Find the installation and selected repository
# --------------------------------------------------

async def _get_installation(repository_name: str, owner: str | None = None) -> dict:
    """Find the GitHub App installation containing a repository.

    Matches by repository name for backward compatibility; when ``owner`` is
    provided, requires the repository owner/login to match (case-insensitive).
    Returns non-sensitive installation/repository metadata.
    """

    if not isinstance(repository_name, str) or not repository_name.strip():
        raise ValueError("repository_name cannot be empty")
    owner_norm = owner.strip().lower() if isinstance(owner, str) and owner.strip() else None

    app_jwt = create_app_jwt()

    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(
            f"{GITHUB_API_BASE_URL}/app/installations",
            headers=github_headers(app_jwt),
        )

        if response.status_code != 200:
            raise RuntimeError(
                f"Could not list installations "
                f"({response.status_code}): {response.text[:500]}"
            )

        installations = response.json()

        if not installations:
            raise RuntimeError(
                "No installation found. Install FixPilot on GitHub first."
            )

        configured_account = os.getenv(
            "GITHUB_ACCOUNT_LOGIN",
            "",
        ).strip().lower()

        for installation in installations:
            account = installation.get(
                "account", {}
            ).get("login", "")

            if (
                configured_account
                and account.lower() != configured_account
            ):
                continue

            installation_id = installation["id"]

            token_response = await client.post(
                f"{GITHUB_API_BASE_URL}/app/installations/"
                f"{installation_id}/access_tokens",
                headers=github_headers(app_jwt),
                json={},
            )

            if token_response.status_code != 201:
                continue

            installation_token = token_response.json()["token"]

            repo_response = await client.get(
                f"{GITHUB_API_BASE_URL}/installation/repositories",
                headers=github_headers(installation_token),
                params={"per_page": 100},
            )

            if repo_response.status_code != 200:
                continue

            for repo in repo_response.json().get(
                "repositories", []
            ):
                if (
                    repo.get("name", "").lower()
                    == repository_name.lower()
                ):
                    repo_owner = (repo.get("owner") or {}).get("login", "")
                    if owner_norm and repo_owner.lower() != owner_norm:
                        continue
                    return {
                        "installation_id": installation_id,
                        "account": account or "unknown",
                        "repository_id": repo["id"],
                        "repository_name": repo["name"],
                        "owner": repo_owner,
                        "full_name": repo.get("full_name"),
                    }

    if owner_norm:
        raise RuntimeError(
            f"Repository '{owner_norm}/{repository_name}' was not found in an accessible "
            "installation. Check the app's selected repositories and "
            "GITHUB_ACCOUNT_LOGIN in backend/.env."
        )
    raise RuntimeError(
        f"Repository '{repository_name}' was not found in an accessible "
        "installation. Check the app's selected repositories and "
        "GITHUB_ACCOUNT_LOGIN in backend/.env."
    )


# --------------------------------------------------
# Installation token management
# --------------------------------------------------

async def get_installation_access_token(
    repository_name: str = "fixpilot-test-repo",
    owner: str | None = None,
    force_refresh: bool = False,
) -> dict:
    """Return a cached repository-scoped token or create a new one.

    Optional ``owner`` improves installation/repository selection diagnostics
    (the installation lookup is still repository-name based for compatibility).
    ``force_refresh=True`` bypasses the in-memory cache for diagnostics; it must
    not be used to retry pushes/PR creation loops.

    The returned dict may include the sensitive ``token`` field for authenticated
    operations. Never log, persist, or return ``token`` in API responses.
    Non-sensitive metadata (permissions/scope/installation IDs) is included for
    safe diagnostics.
    """

    if (
        not isinstance(repository_name, str)
        or not repository_name.strip()
    ):
        raise ValueError("repository_name cannot be empty")
    if owner is not None and (not isinstance(owner, str) or not owner.strip()):
        owner = None
    owner_norm = owner.strip() if isinstance(owner, str) and owner.strip() else None

    installation = await _get_installation(repository_name, owner_norm)

    cache_key = (
        installation["installation_id"],
        installation["repository_id"],
    )

    cached = _TOKEN_CACHE.get(cache_key)
    if not force_refresh and cached and cached.get("expires_epoch", 0) > time.time() + 300:
        meta = dict(cached.get("token_meta") or {})
        meta["cache_hit"] = True
        if owner_norm:
            meta["requested_owner"] = owner_norm
            meta["selected_owner_matches_request"] = (
                str(installation.get("owner", "")).lower() == owner_norm.lower()
            )
        return {
            **{k: v for k, v in cached.items() if k != "token_meta"},
            **installation,
            **meta,
        }

    app_jwt = create_app_jwt()

    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.post(
            f"{GITHUB_API_BASE_URL}/app/installations/"
            f"{installation['installation_id']}/access_tokens",
            headers=github_headers(app_jwt),
            json={
                "repository_ids": [
                    installation["repository_id"]
                ]
            },
        )

    if response.status_code != 201:
        raise RuntimeError(
            f"Could not create installation token "
            f"({response.status_code}): {response.text[:500]}"
        )

    data = response.json()
    expires_at = data["expires_at"]

    expires_epoch = datetime.fromisoformat(
        expires_at.replace("Z", "+00:00")
    ).timestamp()

    token_data = {
        "token": data["token"],
        "expires_at": expires_at,
        "expires_epoch": expires_epoch,
    }

    # Include non-sensitive token metadata for diagnostics (never log the token).
    token_meta = {
        "token_permissions": data.get("permissions") if isinstance(data.get("permissions"), dict) else None,
        "repository_selection": data.get("repository_selection"),
        "token_repositories_count": len(data.get("repositories") or []) if isinstance(data.get("repositories"), list) else None,
        "cache_hit": False,
        "token_created_at": datetime.now(timezone.utc).isoformat(),
    }
    if owner_norm:
        token_meta["requested_owner"] = owner_norm
        token_meta["selected_owner_matches_request"] = (
            str(installation.get("owner", "")).lower() == owner_norm.lower()
        )
    token_data["token_meta"] = token_meta
    _TOKEN_CACHE[cache_key] = token_data

    return {
        **{k: v for k, v in token_data.items() if k != "token_meta"},
        **installation,
        **token_meta,
    }


def get_safe_token_diagnostics(token_data: dict) -> dict:
    """Return non-sensitive diagnostics from a token payload. NEVER includes token/JWT/private key."""
    if not isinstance(token_data, dict):
        return {}
    perms = token_data.get("token_permissions")
    if not isinstance(perms, dict):
        perms = None
    return {
        "app_id": str(os.getenv("GITHUB_APP_ID") or ""),
        "installation_id": token_data.get("installation_id"),
        "installation_account": token_data.get("account"),
        "repository_id": token_data.get("repository_id"),
        "repository_name": token_data.get("repository_name"),
        "owner": token_data.get("owner"),
        "full_name": token_data.get("full_name") or (
            f"{token_data.get('owner')}/{token_data.get('repository_name')}"
            if token_data.get("owner") and token_data.get("repository_name") else None
        ),
        "requested_owner": token_data.get("requested_owner"),
        "selected_owner_matches_request": token_data.get("selected_owner_matches_request"),
        "token_permissions": perms,
        "contents_permission": (perms or {}).get("contents") if isinstance(perms, dict) else None,
        "pull_requests_permission": (perms or {}).get("pull_requests") if isinstance(perms, dict) else None,
        "repository_selection": token_data.get("repository_selection"),
        "token_repositories_count": token_data.get("token_repositories_count"),
        "expires_at": token_data.get("expires_at"),
        "cache_hit": token_data.get("cache_hit"),
        "token_created_at": token_data.get("token_created_at"),
    }


async def get_installation_token_diagnostics(
    repository_name: str,
    owner: str | None = None,
    force_refresh: bool = False,
) -> dict:
    """Safe diagnostics for installation-token generation. No secrets returned."""
    if not isinstance(repository_name, str) or not repository_name.strip():
        raise ValueError("repository_name is required (explicit repository; no default).")
    token_data = await get_installation_access_token(
        repository_name.strip(), owner=owner, force_refresh=force_refresh
    )
    diag = get_safe_token_diagnostics(token_data)
    diag["has_token"] = isinstance(token_data.get("token"), str) and bool(token_data.get("token"))
    return diag


# --------------------------------------------------
# List accessible repositories
# --------------------------------------------------

async def list_installed_repositories(token: str) -> list:
    """List repositories accessible to the installation token."""

    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(
            f"{GITHUB_API_BASE_URL}/installation/repositories",
            headers=github_headers(token),
            params={"per_page": 100},
        )

    if response.status_code != 200:
        raise RuntimeError(
            f"Could not list repositories ({response.status_code}): {_sanitize_github_error(response)}"
        )

    return response.json().get("repositories", [])


# --------------------------------------------------
# Retrieve GitHub Actions workflow runs
# --------------------------------------------------

async def get_workflow_runs(
    token: str,
    owner: str,
    repository_name: str,
    per_page: int = 10,
    page: int = 1,
) -> dict:
    """Retrieve recent GitHub Actions workflow runs (one page).

    ``page`` enables bounded pagination for callers that need a larger recovery
    window without exceeding GitHub's 100-per-page limit.
    """

    _validate_repository(owner, repository_name)

    if not 1 <= per_page <= 100:
        raise ValueError("per_page must be between 1 and 100")
    if not isinstance(page, int) or page < 1:
        raise ValueError("page must be a positive integer")

    url = (
        f"{GITHUB_API_BASE_URL}/repos/"
        f"{owner}/{repository_name}/actions/runs"
    )

    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(
            url,
            headers=github_headers(token),
            params={"per_page": per_page, "page": page},
        )

    if response.status_code != 200:
        raise RuntimeError(
            f"Could not retrieve workflow runs "
            f"({response.status_code}): {response.text[:500]}"
        )

    data = response.json()

    return {
        "total_count": data.get("total_count", 0),
        "page": page,
        "per_page": per_page,
        "workflow_runs": [
            {
                "id": run.get("id"),
                "name": run.get("name"),
                "workflow_id": run.get("workflow_id"),
                "workflow_path": run.get("path"),
                "event": run.get("event"),
                "status": run.get("status"),
                "conclusion": run.get("conclusion"),
                "branch": run.get("head_branch"),
                "commit_sha": run.get("head_sha"),
                "run_attempt": run.get("run_attempt"),
                "created_at": run.get("created_at"),
                "html_url": run.get("html_url"),
            }
            for run in data.get("workflow_runs", [])
        ],
    }


async def list_workflow_runs_window(
    token: str,
    owner: str,
    repository_name: str,
    *,
    max_runs: int = 100,
    page_size: int = 100,
) -> list[dict]:
    """List up to ``max_runs`` workflow runs using bounded pagination."""
    if not isinstance(max_runs, int) or max_runs < 1:
        raise ValueError("max_runs must be a positive integer")
    page_size = max(1, min(int(page_size), 100))
    max_runs = max(1, min(int(max_runs), 1000))
    pages = max(1, (max_runs + page_size - 1) // page_size)

    collected: list[dict] = []
    for page in range(1, pages + 1):
        payload = await get_workflow_runs(
            token, owner, repository_name, per_page=page_size, page=page
        )
        runs = payload.get("workflow_runs") or []
        if not isinstance(runs, list):
            break
        collected.extend(runs)
        if len(runs) < page_size or len(collected) >= max_runs:
            break
    return collected[:max_runs]


# --------------------------------------------------
# Retrieve repository branches
# --------------------------------------------------

async def get_repository_branches(
    token: str,
    owner: str,
    repository_name: str,
) -> list:
    """Retrieve branches from a GitHub repository."""

    _validate_repository(owner, repository_name)

    url = (
        f"{GITHUB_API_BASE_URL}/repos/"
        f"{owner}/{repository_name}/branches"
    )

    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(
            url,
            headers=github_headers(token),
            params={"per_page": 100},
        )

    if response.status_code != 200:
        raise RuntimeError(
            f"Could not retrieve branches "
            f"({response.status_code}): {response.text[:500]}"
        )

    return [
        {
            "name": branch.get("name"),
            "commit_sha": branch.get("commit", {}).get("sha"),
            "protected": branch.get("protected"),
        }
        for branch in response.json()
    ]


# --------------------------------------------------
# Retrieve repository commits
# --------------------------------------------------

async def get_repository_commits(
    token: str,
    owner: str,
    repository_name: str,
    per_page: int = 10,
    branch: str | None = None,
) -> list:
    """Retrieve recent commits from a GitHub repository."""

    _validate_repository(owner, repository_name)

    if not 1 <= per_page <= 100:
        raise ValueError("per_page must be between 1 and 100")

    url = (
        f"{GITHUB_API_BASE_URL}/repos/"
        f"{owner}/{repository_name}/commits"
    )

    params = {"per_page": per_page}

    if branch:
        params["sha"] = branch

    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(
            url,
            headers=github_headers(token),
            params=params,
        )

    if response.status_code != 200:
        raise RuntimeError(
            f"Could not retrieve commits "
            f"({response.status_code}): {response.text[:500]}"
        )

    commits = response.json()

    return [
        {
            "sha": commit.get("sha"),
            "message": (
                commit.get("commit", {})
                .get("message", "")
            ),
            "author": (
                commit.get("commit", {})
                .get("author", {})
                .get("name")
            ),
            "date": (
                commit.get("commit", {})
                .get("author", {})
                .get("date")
            ),
            "html_url": commit.get("html_url"),
        }
        for commit in commits
    ]


# --------------------------------------------------
# Retrieve repository files for AI investigation
# --------------------------------------------------

async def get_repository_file_contents(
    token: str,
    owner: str,
    repository_name: str,
    commit_sha: str,
    paths: list[str],
    max_files: int = 5,
    max_file_bytes: int = 20_000,
) -> list[dict]:
    """
    Retrieve bounded text files from a specific repository commit.

    The caller supplies candidate paths. This function does not choose
    which files are relevant to a failure; that selection is handled by
    the investigation workflow.

    Returns:
        A list of dictionaries containing "path" and "content".
        Missing, binary, unsupported, or empty files are skipped.
    """

    _validate_repository(owner, repository_name)

    if (
        not isinstance(commit_sha, str)
        or not re.fullmatch(r"[0-9a-fA-F]{40}", commit_sha)
    ):
        raise ValueError("commit_sha must be a 40-character Git commit SHA")

    if not isinstance(paths, list):
        raise ValueError("paths must be a list")

    if (
        not isinstance(max_files, int)
        or isinstance(max_files, bool)
        or not 1 <= max_files <= 10
    ):
        raise ValueError("max_files must be between 1 and 10")

    if (
        not isinstance(max_file_bytes, int)
        or isinstance(max_file_bytes, bool)
        or not 1 <= max_file_bytes <= 100_000
    ):
        raise ValueError("max_file_bytes must be between 1 and 100000")

    results = []
    seen = set()

    for candidate_path in paths:
        if len(results) >= max_files:
            break

        if not isinstance(candidate_path, str):
            continue

        path = candidate_path.strip().replace("\\", "/")

        # Reject unsafe paths before constructing the API URL.
        if (
            not path
            or path.startswith("/")
            or (len(path) >= 2 and path[1] == ":")
            or ".." in path.split("/")
            or "\x00" in path
            or path in seen
        ):
            continue

        seen.add(path)

        encoded_path = quote(path, safe="/")

        url = (
            f"{GITHUB_API_BASE_URL}/repos/"
            f"{owner}/{repository_name}/contents/{encoded_path}"
        )

        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.get(
                url,
                headers=github_headers(token),
                params={"ref": commit_sha},
            )

        # A missing file is not necessarily a fatal error.
        if response.status_code == 404:
            continue

        if response.status_code != 200:
            raise RuntimeError(
                "Could not retrieve repository file "
                f"({response.status_code})."
            )

        try:
            data = response.json()

            if not isinstance(data, dict):
                continue

            if data.get("type") != "file":
                continue

            if data.get("encoding") != "base64":
                continue

            encoded_content = data.get("content", "")

            if not isinstance(encoded_content, str):
                continue

            # GitHub's content field may contain whitespace/newlines.
            content_bytes = base64.b64decode(
                encoded_content,
                validate=False,
            )

            # Reject oversized files instead of silently truncating
            # source code and potentially misleading the AI analysis.
            if len(content_bytes) > max_file_bytes:
                continue

            # Skip likely binary content.
            if b"\x00" in content_bytes:
                continue

            content = content_bytes.decode(
                "utf-8",
                errors="replace",
            )

        except (ValueError, TypeError):
            continue

        if not content.strip():
            continue

        results.append({
            "path": path,
            "content": content,
        })

    return results


async def get_repository_tree(
    token: str,
    owner: str,
    repository_name: str,
    commit_sha: str,
    *,
    max_paths: int = 20_000,
) -> list[str]:
    """Return the repository-relative file paths at a commit (recursive tree).

    This is used for ecosystem detection and for grounding AI file references in
    the real repository inventory. It never returns blob contents.
    """
    _validate_repository(owner, repository_name)

    if (
        not isinstance(commit_sha, str)
        or not re.fullmatch(r"[0-9a-fA-F]{40}", commit_sha)
    ):
        raise ValueError("commit_sha must be a 40-character Git commit SHA")
    if not isinstance(max_paths, int) or not 1 <= max_paths <= 100_000:
        raise ValueError("max_paths must be between 1 and 100000")

    url = (
        f"{GITHUB_API_BASE_URL}/repos/"
        f"{owner}/{repository_name}/git/trees/{commit_sha}"
    )

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.get(
            url,
            headers=github_headers(token),
            params={"recursive": "1"},
        )

    if response.status_code == 404:
        return []
    if response.status_code != 200:
        raise RuntimeError(
            f"Could not retrieve repository tree ({response.status_code})."
        )

    data = response.json()
    tree = data.get("tree") if isinstance(data, dict) else None
    if not isinstance(tree, list):
        return []

    paths: list[str] = []
    for entry in tree:
        if not isinstance(entry, dict):
            continue
        if entry.get("type") != "blob":
            continue
        path = entry.get("path")
        if not isinstance(path, str) or not path.strip():
            continue
        path = path.replace("\\", "/").strip()
        if path.startswith("/") or ".." in path.split("/") or "\x00" in path:
            continue
        paths.append(path)
        if len(paths) >= max_paths:
            break
    return paths


# --------------------------------------------------
# Retrieve a specific workflow run
# --------------------------------------------------

async def get_workflow_run(
    token: str,
    owner: str,
    repository_name: str,
    run_id: int,
) -> dict:
    """Retrieve details for a specific GitHub Actions workflow run."""

    _validate_repository(owner, repository_name)
    _validate_run_id(run_id)

    url = (
        f"{GITHUB_API_BASE_URL}/repos/"
        f"{owner}/{repository_name}/actions/runs/{run_id}"
    )

    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(
            url,
            headers=github_headers(token),
        )

    if response.status_code != 200:
        raise RuntimeError(
            f"Could not retrieve workflow run "
            f"({response.status_code}). Check repository access and run ID."
        )

    run = response.json()

    return {
        "id": run.get("id"),
        "name": run.get("name"),
        "workflow_id": run.get("workflow_id"),
        "workflow_path": run.get("path"),
        "status": run.get("status"),
        "conclusion": run.get("conclusion"),
        "event": run.get("event"),
        "branch": run.get("head_branch"),
        "commit_sha": run.get("head_sha"),
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
        "html_url": run.get("html_url"),
        "run_attempt": run.get("run_attempt"),
    }


# --------------------------------------------------
# Retrieve jobs and steps for a workflow run
# --------------------------------------------------

async def get_workflow_run_jobs(
    token: str,
    owner: str,
    repository_name: str,
    run_id: int,
    per_page: int = 100,
) -> dict:
    """Retrieve jobs and step outcomes for a workflow run."""

    _validate_repository(owner, repository_name)
    _validate_run_id(run_id)

    if not 1 <= per_page <= 100:
        raise ValueError("per_page must be between 1 and 100")

    url = (
        f"{GITHUB_API_BASE_URL}/repos/"
        f"{owner}/{repository_name}/actions/runs/{run_id}/jobs"
    )

    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(
            url,
            headers=github_headers(token),
            params={"per_page": per_page},
        )

    if response.status_code != 200:
        raise RuntimeError(
            f"Could not retrieve workflow jobs "
            f"({response.status_code}). Check repository access and run ID."
        )

    data = response.json()

    jobs = []

    for job in data.get("jobs", []):
        jobs.append({
            "id": job.get("id"),
            "name": job.get("name"),
            "status": job.get("status"),
            "conclusion": job.get("conclusion"),
            "started_at": job.get("started_at"),
            "completed_at": job.get("completed_at"),
            "html_url": job.get("html_url"),
            "steps": [
                {
                    "name": step.get("name"),
                    "status": step.get("status"),
                    "conclusion": step.get("conclusion"),
                    "number": step.get("number"),
                }
                for step in job.get("steps", [])
            ],
        })

    return {
        "total_count": data.get("total_count", len(jobs)),
        "jobs": jobs,
    }


# --------------------------------------------------
# Workflow log download security helpers
# --------------------------------------------------

def _validate_log_download_url(download_url: str) -> None:
    """Allow only HTTPS redirects to configured trusted download hosts."""

    parsed_url = urlparse(download_url)
    hostname = (parsed_url.hostname or "").lower()

    trusted_host = any(
        hostname == allowed_host
        or hostname.endswith("." + allowed_host)
        for allowed_host in ALLOWED_LOG_DOWNLOAD_HOSTS
    )

    if (
        parsed_url.scheme != "https"
        or not hostname
        or not trusted_host
        or parsed_url.username is not None
        or parsed_url.password is not None
        or parsed_url.port not in (None, 443)
    ):
        raise RuntimeError(
            "GitHub returned an untrusted log download URL"
        )


# --------------------------------------------------
# Download and extract workflow logs safely
# --------------------------------------------------

async def get_workflow_run_logs(
    token: str,
    owner: str,
    repository_name: str,
    run_id: int,
    max_log_bytes: int = DEFAULT_MAX_LOG_BYTES,
) -> bytes:
    """Download a bounded GitHub workflow-log ZIP and return extracted text."""

    _validate_repository(owner, repository_name)
    _validate_run_id(run_id)

    if (
        not isinstance(max_log_bytes, int)
        or isinstance(max_log_bytes, bool)
        or not 1 <= max_log_bytes <= MAX_ALLOWED_LOG_BYTES
    ):
        raise ValueError(
            "max_log_bytes must be between 1 and 20,000,000"
        )

    url = (
        f"{GITHUB_API_BASE_URL}/repos/"
        f"{owner}/{repository_name}/actions/runs/{run_id}/logs"
    )

    archive_bytes = None

    for attempt in range(4):
        async with httpx.AsyncClient(
            timeout=30.0,
            follow_redirects=False,
        ) as client:
            response = await client.get(
                url,
                headers=github_headers(token),
            )

        if response.status_code == 200:
            archive_bytes = response.content

            if len(archive_bytes) > max_log_bytes:
                raise RuntimeError(
                    "Workflow log archive exceeds the configured size limit"
                )
            break

        elif response.status_code == 202:
            if attempt < 3:
                await asyncio.sleep(2 * (attempt + 1))
                continue

            raise RuntimeError(
                "Workflow logs are not yet available (202). Try again later."
            )

        elif response.status_code in (301, 302, 303, 307, 308):
            download_url = response.headers.get("location")

            if not download_url:
                raise RuntimeError(
                    "GitHub returned no workflow-log download URL"
                )

            _validate_log_download_url(download_url)

            # Use a fresh client without GitHub Authorization headers.
            # Redirects remain disabled so we do not follow unvalidated URLs.
            async with httpx.AsyncClient(
                timeout=60.0,
                follow_redirects=False,
            ) as download_client:
                async with download_client.stream(
                    "GET",
                    download_url,
                ) as download_response:
                    if download_response.status_code != 200:
                        raise RuntimeError(
                            "Workflow log download failed "
                            f"({download_response.status_code})"
                        )

                    chunks = []
                    total_bytes = 0

                    async for chunk in download_response.aiter_bytes():
                        total_bytes += len(chunk)

                        if total_bytes > max_log_bytes:
                            raise RuntimeError(
                                "Workflow log archive exceeds the configured "
                                "size limit"
                            )

                        chunks.append(chunk)

                    archive_bytes = b"".join(chunks)

            break

        elif response.status_code == 404:
            perm = response.headers.get(
                "x-accepted-github-permissions"
            )

            if perm:
                raise RuntimeError(
                    f"Could not request workflow logs (404). "
                    f"Check Actions permissions (required: {perm})."
                )

            raise RuntimeError(
                "Could not request workflow logs (404). "
                "Check Actions permissions."
            )

        elif response.status_code in (401, 403):
            perm = response.headers.get(
                "x-accepted-github-permissions"
            )

            if perm:
                raise RuntimeError(
                    f"Could not request workflow logs "
                    f"({response.status_code}). "
                    f"Check Actions permissions (required: {perm})."
                )

            raise RuntimeError(
                f"Could not request workflow logs ({response.status_code}). "
                "Check Actions permissions."
            )

        else:
            raise RuntimeError(
                f"Could not request workflow logs ({response.status_code}). "
                "Check Actions permissions."
            )

    if archive_bytes is None:
        raise RuntimeError("Failed to download workflow logs.")

    # GitHub normally returns a ZIP archive containing text log files.
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            log_files = [
                item
                for item in archive.infolist()
                if not item.is_dir()
                and item.filename.lower().endswith(".txt")
            ]

            if not log_files:
                raise RuntimeError(
                    "The workflow log archive contains no .txt log files"
                )

            uncompressed_size = sum(
                item.file_size for item in log_files
            )

            if uncompressed_size > max_log_bytes:
                raise RuntimeError(
                    "Extracted workflow logs exceed the configured size limit"
                )

            parts = []

            for item in log_files:
                with archive.open(item) as log_file:
                    content = log_file.read(max_log_bytes + 1)

                if len(content) > max_log_bytes:
                    raise RuntimeError(
                        "An extracted workflow log exceeds the size limit"
                    )

                parts.append(
                    f"\n--- Log file: {item.filename} ---\n".encode("utf-8")
                    + content
                )

    except zipfile.BadZipFile as exc:
        raise RuntimeError(
            "GitHub returned an invalid workflow-log ZIP archive"
        ) from exc

    return b"\n".join(parts)

# --------------------------------------------------
# Day 8: Pull request and CI/check status operations
# --------------------------------------------------

def _validate_branch_name(name: str, field: str = "branch") -> None:
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{field} must be a non-empty string")
    n = name.strip()
    if len(n) > 255 or "\x00" in n or " " in n or ".." in n or n.startswith("/") or n.endswith("/") or n.endswith(".lock") or "@{" in n or "\\" in n:
        raise ValueError(f"{field} contains unsafe characters")
    # conservative ref component check
    if not re.fullmatch(r"[A-Za-z0-9._/\-]+", n):
        raise ValueError(f"{field} contains unsupported characters")


def _validate_pull_number(pull_number: int) -> None:
    if not isinstance(pull_number, int) or isinstance(pull_number, bool) or pull_number <= 0:
        raise ValueError("pull_number must be a positive integer")


async def get_repository(token: str, owner: str, repository_name: str) -> dict:
    """Retrieve repository metadata (including default branch)."""
    _validate_repository(owner, repository_name)
    url = f"{GITHUB_API_BASE_URL}/repos/{owner}/{repository_name}"
    async with httpx.AsyncClient(timeout=GITHUB_REQUEST_TIMEOUT_SECONDS) as client:
        response = await _github_request_with_retry(client, "GET", url, headers=github_headers(token), idempotent=True)
    if response.status_code != 200:
        perm = response.headers.get("x-accepted-github-permissions")
        hint = f" (accepted permissions: {perm})" if perm else ""
        if response.status_code == 401:
            raise RuntimeError("Could not retrieve repository (401): installation token invalid or expired.")
        if response.status_code == 404:
            raise RuntimeError("Could not retrieve repository (404): repository not found or not accessible.")
        raise RuntimeError(f"Could not retrieve repository ({response.status_code}).{hint} {_sanitize_github_error_text(response.text)}")
    repo = response.json()
    return {
        "id": repo.get("id"),
        "name": repo.get("name"),
        "full_name": repo.get("full_name"),
        "default_branch": repo.get("default_branch"),
        "html_url": repo.get("html_url"),
        "private": repo.get("private"),
        "owner": (repo.get("owner") or {}).get("login"),
    }


async def find_open_pull_request_for_head(
    token: str,
    owner: str,
    repository_name: str,
    head_branch: str,
    head_owner: str | None = None,
) -> dict | None:
    """Find an open PR whose head matches the given branch (duplicate prevention)."""
    _validate_repository(owner, repository_name)
    _validate_branch_name(head_branch, "head_branch")
    head_qual = f"{(head_owner or owner)}:{head_branch}"
    url = f"{GITHUB_API_BASE_URL}/repos/{owner}/{repository_name}/pulls"
    async with httpx.AsyncClient(timeout=GITHUB_REQUEST_TIMEOUT_SECONDS) as client:
        response = await _github_request_with_retry(
            client, "GET", url, headers=github_headers(token),
            params={"state": "open", "head": head_qual, "per_page": 10},
            idempotent=True,
        )
    if response.status_code != 200:
        perm = response.headers.get("x-accepted-github-permissions")
        hint = f" (accepted permissions: {perm})" if perm else ""
        if response.status_code == 401:
            raise RuntimeError("Could not list pull requests (401): installation token invalid or expired.")
        raise RuntimeError(f"Could not list pull requests ({response.status_code}).{hint} {_sanitize_github_error_text(response.text)}")
    pulls = response.json() or []
    for pr in pulls if isinstance(pulls, list) else []:
        head = (pr.get("head") or {}).get("ref")
        if head == head_branch:
            return _normalize_pull_request(pr)
    return None


def _normalize_pull_request(pr: dict) -> dict:
    if not isinstance(pr, dict):
        return {}
    return {
        "number": pr.get("number"),
        "html_url": pr.get("html_url"),
        "state": pr.get("state"),
        "title": pr.get("title"),
        "head": (pr.get("head") or {}).get("ref"),
        "head_sha": (pr.get("head") or {}).get("sha"),
        "base": (pr.get("base") or {}).get("ref"),
        "draft": pr.get("draft"),
        "merged": pr.get("merged"),
        "mergeable_state": pr.get("mergeable_state"),
        "created_at": pr.get("created_at"),
        "updated_at": pr.get("updated_at"),
    }


async def create_pull_request(
    token: str,
    owner: str,
    repository_name: str,
    title: str,
    head: str,
    base: str,
    body: str,
    draft: bool = False,
) -> dict:
    """Create a real pull request. Never targets auto-merge. Non-idempotent: no automatic retry."""
    _validate_repository(owner, repository_name)
    _validate_branch_name(head, "head")
    _validate_branch_name(base, "base")
    if head == base:
        raise ValueError("Pull request head and base branches must differ")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("Pull request title is required")
    if not isinstance(body, str):
        body = ""
    url = f"{GITHUB_API_BASE_URL}/repos/{owner}/{repository_name}/pulls"
    payload = {
        "title": title.strip()[:250],
        "head": head,
        "base": base,
        "body": body[:60000],
        "draft": bool(draft),
        "maintainer_can_modify": True,
    }
    async with httpx.AsyncClient(timeout=GITHUB_REQUEST_TIMEOUT_SECONDS) as client:
        # Do not auto-retry POST: callers must handle uncertainty and check for existing PR.
        response = await client.post(url, headers=github_headers(token), json=payload)
    if response.status_code not in (200, 201):
        detail = _sanitize_github_error_text(response.text, 500)
        perm = response.headers.get("x-accepted-github-permissions")
        hint = f" Accepted permissions: {perm}." if perm else ""
        if response.status_code == 401:
            raise RuntimeError("Could not create pull request (401): installation token invalid or expired.")
        if response.status_code == 403:
            raise RuntimeError(f"Could not create pull request (403): forbidden or rate limited.{hint} {detail}")
        if response.status_code == 404:
            raise RuntimeError("Could not create pull request (404): repository or branch not found.")
        if response.status_code == 409:
            raise RuntimeError(f"Could not create pull request (409): conflict.{hint} {detail}")
        if response.status_code == 422 and "already exists" in detail.lower():
            raise RuntimeError(f"A pull request already exists for this head branch. {detail}")
        if response.status_code == 422:
            raise RuntimeError(f"Could not create pull request (422): validation failed.{hint} {detail}")
        if response.status_code >= 500:
            raise RuntimeError(f"Could not create pull request ({response.status_code}): GitHub server error.{hint} {detail}")
        raise RuntimeError(f"Could not create pull request ({response.status_code}).{hint} {detail}")
    return _normalize_pull_request(response.json())


async def get_pull_request(token: str, owner: str, repository_name: str, pull_number: int) -> dict:
    """Retrieve pull request details."""
    _validate_repository(owner, repository_name)
    _validate_pull_number(pull_number)
    url = f"{GITHUB_API_BASE_URL}/repos/{owner}/{repository_name}/pulls/{pull_number}"
    async with httpx.AsyncClient(timeout=GITHUB_REQUEST_TIMEOUT_SECONDS) as client:
        response = await _github_request_with_retry(client, "GET", url, headers=github_headers(token), idempotent=True)
    if response.status_code != 200:
        if response.status_code == 401:
            raise RuntimeError("Could not retrieve pull request (401): installation token invalid or expired.")
        if response.status_code == 404:
            raise RuntimeError("Could not retrieve pull request (404): pull request not found.")
        raise RuntimeError(f"Could not retrieve pull request ({response.status_code}). {_sanitize_github_error_text(response.text)}")
    return _normalize_pull_request(response.json())


def _derive_combined_ci_state(statuses: list[dict], check_runs: list[dict]) -> str:
    """Derive an aggregate CI/check state from commit status contexts and check runs.

    Both inputs are scoped to the same ref/SHA (GitHub APIs). The aggregate reflects
    actual reported data: pending/in-progress takes precedence over success, failures are
    surfaced, and success requires no pending/failing items with at least one positive
    completion/success signal when data is present.
    """
    status_states = [str(s.get("state") or "").lower() for s in (statuses or [])]
    run_statuses = [str(c.get("status") or "").lower() for c in (check_runs or [])]
    completed_conclusions = [
        str(c.get("conclusion") or "").lower()
        for c in (check_runs or [])
        if str(c.get("status") or "").lower() == "completed"
    ]

    has_pending = any(
        s in {"queued", "in_progress", "pending", "waiting", "requested", "expected"}
        for s in run_statuses
    ) or any(s == "pending" for s in status_states)

    failure_conclusions = {
        "failure",
        "timed_out",
        "cancelled",
        "action_required",
        "startup_failure",
        "stale",
    }
    has_failure = any(c in failure_conclusions for c in completed_conclusions) or any(
        s in {"failure", "error"} for s in status_states
    )

    success_conclusions = {"success", "neutral", "skipped"}
    has_success_signal = any(c in success_conclusions for c in completed_conclusions) or any(
        s == "success" for s in status_states
    )

    if has_pending:
        return "pending"
    if has_failure:
        return "failure"
    if has_success_signal:
        # If every completed check run is a non-failing conclusion and statuses are non-failing.
        if completed_conclusions and all(c in success_conclusions for c in completed_conclusions):
            if not any(s in {"failure", "error", "pending"} for s in status_states):
                return "success"
        if any(s == "success" for s in status_states) and not status_states or not any(
            s in {"failure", "error", "pending"} for s in status_states
        ):
            return "success"
        return "success"
    if check_runs or statuses:
        # Data present but no recognized terminal/pending signal.
        return "pending" if has_pending else "unknown"
    return "unknown"


async def get_combined_check_status(token: str, owner: str, repository_name: str, ref: str) -> dict:
    """Retrieve commit statuses and check runs for a ref (CI/check status)."""
    _validate_repository(owner, repository_name)
    if not isinstance(ref, str) or not ref.strip() or len(ref) > 512:
        raise ValueError("ref must be a non-empty string")
    ref_q = quote(ref.strip(), safe="")
    headers = github_headers(token)
    async with httpx.AsyncClient(timeout=GITHUB_REQUEST_TIMEOUT_SECONDS) as client:
        status_url = f"{GITHUB_API_BASE_URL}/repos/{owner}/{repository_name}/commits/{ref_q}/status"
        checks_url = f"{GITHUB_API_BASE_URL}/repos/{owner}/{repository_name}/commits/{ref_q}/check-runs"

        async def _get(u, h):
            return await _github_request_with_retry(client, "GET", u, headers=h, idempotent=True)

        status_resp, checks_resp = await asyncio.gather(
            _get(status_url, headers),
            _get(checks_url, {**headers, "Accept": "application/vnd.github+json"}),
            return_exceptions=True,
        )

    combined = {"state": "unknown", "statuses": [], "check_runs": [], "total_count": 0, "status_contexts_count": 0}
    status_ok = isinstance(status_resp, httpx.Response) and status_resp.status_code == 200
    checks_ok = isinstance(checks_resp, httpx.Response) and checks_resp.status_code == 200
    if isinstance(status_resp, httpx.Response) and status_resp.status_code == 401:
        raise RuntimeError("Could not retrieve CI status (401): installation token invalid or expired.")
    if isinstance(checks_resp, httpx.Response) and checks_resp.status_code == 401:
        raise RuntimeError("Could not retrieve CI status (401): installation token invalid or expired.")

    if status_ok:
        sdata = status_resp.json() or {}
        statuses = sdata.get("statuses") or []
        combined["status_contexts_count"] = len(statuses)
        for s in statuses[:30]:
            combined["statuses"].append({
                "context": s.get("context"),
                "state": s.get("state"),
                "description": (s.get("description") or "")[:200],
                "target_url": s.get("target_url"),
            })
    elif isinstance(status_resp, Exception):
        combined["statuses_error"] = str(status_resp)[:200]

    if checks_ok:
        cdata = checks_resp.json() or {}
        combined["total_count"] = cdata.get("total_count", 0)
        for c in (cdata.get("check_runs") or [])[:30]:
            combined["check_runs"].append({
                "name": c.get("name"),
                "status": c.get("status"),
                "conclusion": c.get("conclusion"),
                "html_url": c.get("html_url"),
                "app": ((c.get("app") or {}).get("slug") if isinstance(c.get("app"), dict) else None),
            })
    elif isinstance(checks_resp, Exception):
        combined["checks_error"] = str(checks_resp)[:200]

    # Aggregate from both sources scoped to this ref (do not treat commit-status-only
    # top-level state as authoritative when check runs provide concrete results).
    if status_ok or checks_ok:
        combined["state"] = _derive_combined_ci_state(combined["statuses"], combined["check_runs"])
    return combined
