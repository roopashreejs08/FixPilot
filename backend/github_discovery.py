
import os
from pathlib import Path

import httpx
from dotenv import load_dotenv

from github_auth import create_app_jwt, github_headers, GITHUB_API_BASE_URL


load_dotenv(Path(__file__).parent / ".env")


async def discover_repositories() -> list[dict]:
    """
    Discover repositories accessible through the installed GitHub App.

    Returns repository metadata only. Installation access tokens
    are never returned or persisted by this function.
    """

    app_jwt = create_app_jwt()
    headers = github_headers(app_jwt)
    configured_account = os.getenv(
        "GITHUB_ACCOUNT_LOGIN", ""
    ).strip().lower()

    discovered = {}

    async with httpx.AsyncClient(timeout=30.0) as client:
        # Retrieve all installations visible to this GitHub App.
        installations = []
        page = 1

        while True:
            response = await client.get(
                f"{GITHUB_API_BASE_URL}/app/installations",
                headers=headers,
                params={"per_page": 100, "page": page},
            )

            if response.status_code != 200:
                raise RuntimeError(
                    "Could not discover GitHub App installations "
                    f"({response.status_code}): {response.text[:300]}"
                )

            batch = response.json()
            installations.extend(batch)

            if len(batch) < 100:
                break

            page += 1

        if not installations:
            raise RuntimeError(
                "No GitHub App installations found. "
                "Install FixPilot on at least one repository."
            )

        for installation in installations:
            account = installation.get("account") or {}
            account_login = account.get("login", "")

            if (
                configured_account
                and account_login.lower() != configured_account
            ):
                continue

            installation_id = installation["id"]

            token_response = await client.post(
                f"{GITHUB_API_BASE_URL}/app/installations/"
                f"{installation_id}/access_tokens",
                headers=headers,
                json={},
            )

            if token_response.status_code != 201:
                raise RuntimeError(
                    "Could not obtain a temporary installation token "
                    f"for installation {installation_id} "
                    f"({token_response.status_code})."
                )

            installation_token = token_response.json()["token"]
            installation_headers = github_headers(installation_token)

            # Retrieve all repositories for this installation.
            repo_page = 1

            while True:
                repo_response = await client.get(
                    f"{GITHUB_API_BASE_URL}/installation/repositories",
                    headers=installation_headers,
                    params={
                        "per_page": 100,
                        "page": repo_page,
                    },
                )

                if repo_response.status_code != 200:
                    raise RuntimeError(
                        "Could not list repositories for installation "
                        f"{installation_id} "
                        f"({repo_response.status_code})."
                    )

                payload = repo_response.json()
                repositories = payload.get("repositories", [])

                for repo in repositories:
                    owner = repo.get("owner") or {}
                    full_name = repo.get("full_name")

                    if not full_name:
                        continue

                    discovered[str(repo["id"])] = {
                        "repository_id": repo["id"],
                        "repository_name": repo["name"],
                        "full_name": full_name,
                        "owner": owner.get("login", ""),
                        "account": account_login or "unknown",
                        "installation_id": installation_id,
                        "private": repo.get("private", False),
                        "default_branch": repo.get("default_branch"),
                        "html_url": repo.get("html_url"),
                    }

                if len(repositories) < 100:
                    break

                repo_page += 1

    return sorted(
        discovered.values(),
        key=lambda repo: repo["full_name"].lower(),
    )
