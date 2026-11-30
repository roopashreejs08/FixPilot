
import asyncio

from github_auth import (
    get_installation_access_token,
    list_installed_repositories,
)


async def main():
    print("Requesting installation access token...")

    result = await get_installation_access_token(
        "fixpilot-test-repo"
    )

    print("Token created successfully!")
    print("GitHub account:", result["account"])
    print("Installation ID:", result["installation_id"])
    print("Token expires at:", result["expires_at"])

    repositories = await list_installed_repositories(
        result["token"]
    )

    print("\nRepositories accessible to FixPilot:")
    for repo in repositories:
        print("-", repo["full_name"])


if __name__ == "__main__":
    asyncio.run(main())
