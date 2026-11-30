
import asyncio

from github_auth import (
    get_installation_access_token,
    get_repository_branches,
)


async def main():
    repository_name = "fixpilot-test-repo"

    credentials = await get_installation_access_token(
        repository_name
    )

    branches = await get_repository_branches(
        token=credentials["token"],
        owner=credentials["owner"],
        repository_name=repository_name,
    )

    print(
        f"Repository: {credentials['owner']}/{repository_name}"
    )
    print(f"Total branches retrieved: {len(branches)}")

    for branch in branches:
        print(f"\nBranch: {branch['name']}")
        print(f"Latest commit: {branch['commit_sha']}")
        print(f"Protected: {branch['protected']}")


if __name__ == "__main__":
    asyncio.run(main())
