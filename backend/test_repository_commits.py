
import asyncio

from github_auth import (
    get_installation_access_token,
    get_repository_commits,
)


async def main():
    repository_name = "fixpilot-test-repo"

    credentials = await get_installation_access_token(
        repository_name
    )

    commits = await get_repository_commits(
        token=credentials["token"],
        owner=credentials["owner"],
        repository_name=repository_name,
        per_page=10,
    )

    print(
        f"Repository: {credentials['owner']}/{repository_name}"
    )
    print(f"Total commits retrieved: {len(commits)}")

    for commit in commits:
        print(f"\nSHA: {commit['sha']}")
        print(f"Message: {commit['message']}")
        print(f"Author: {commit['author']}")
        print(f"Date: {commit['date']}")
        print(f"URL: {commit['html_url']}")


if __name__ == "__main__":
    asyncio.run(main())
