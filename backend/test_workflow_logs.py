import asyncio
from github_auth import (
    get_installation_access_token,
    get_workflow_run,
    get_workflow_run_jobs,
)


async def main():
    data = await get_installation_access_token("fixpilot-test-repo")
    token = data["token"]

    try:
        run = await get_workflow_run(
            token, "roopashreejs08", "fixpilot-test-repo", 40544328249
        )
        print("RUN DETAILS:", run)
    except Exception as e:
        print("RUN DETAILS ERROR:", repr(e))

    try:
        jobs = await get_workflow_run_jobs(
            token, "roopashreejs08", "fixpilot-test-repo", 40544328249
        )
        print("JOBS:", jobs)
    except Exception as e:
        print("JOBS ERROR:", repr(e))


asyncio.run(main())