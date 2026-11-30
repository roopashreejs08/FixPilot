
import asyncio

from github_auth import (
    get_installation_access_token,
    get_workflow_runs,
)


async def main():
    credentials = await get_installation_access_token(
        "fixpilot-test-repo"
    )

    result = await get_workflow_runs(
        token=credentials["token"],
        owner=credentials["account"],
        repository_name="fixpilot-test-repo",
    )

    print("Repository:", credentials["account"] + "/fixpilot-test-repo")
    print("Total workflow runs:", result["total_count"])

    for run in result["workflow_runs"]:
        print("\nWorkflow:", run["name"])
        print("Status:", run["status"])
        print("Conclusion:", run["conclusion"])
        print("Branch:", run["branch"])
        print("URL:", run["html_url"])


if __name__ == "__main__":
    asyncio.run(main())
