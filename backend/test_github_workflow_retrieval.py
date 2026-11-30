
import httpx
import pytest

import github_auth


class FakeResponse:
    def __init__(
        self,
        status_code=200,
        data=None,
        headers=None,
        content=b"",
    ):
        self.status_code = status_code
        self._data = data or {}
        self.headers = headers or {}
        self.content = content

    def json(self):
        return self._data


class FakeAsyncClient:
    response = None
    requested_urls = []
    requested_headers = []

    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, headers=None, params=None):
        self.requested_urls.append(url)
        self.requested_headers.append(headers)
        return self.response


def reset_fake_client(monkeypatch, response):
    FakeAsyncClient.response = response
    FakeAsyncClient.requested_urls = []
    FakeAsyncClient.requested_headers = []
    monkeypatch.setattr(
        github_auth.httpx,
        "AsyncClient",
        FakeAsyncClient,
    )


@pytest.mark.asyncio
async def test_get_workflow_run_returns_run_details(monkeypatch):
    reset_fake_client(
        monkeypatch,
        FakeResponse(
            data={
                "id": 67890,
                "name": "CI",
                "status": "completed",
                "conclusion": "failure",
                "head_branch": "main",
                "head_sha": "abc123",
                "run_attempt": 1,
            }
        ),
    )

    result = await github_auth.get_workflow_run(
        "fake-token", "example-owner", "example-repo", 67890
    )

    assert result["id"] == 67890
    assert result["conclusion"] == "failure"
    assert result["commit_sha"] == "abc123"


@pytest.mark.asyncio
async def test_get_workflow_run_rejects_invalid_id():
    with pytest.raises(ValueError):
        await github_auth.get_workflow_run(
            "fake-token", "owner", "repo", 0
        )


@pytest.mark.asyncio
async def test_get_workflow_run_handles_api_error(monkeypatch):
    reset_fake_client(
        monkeypatch,
        FakeResponse(status_code=404),
    )

    with pytest.raises(RuntimeError, match="Could not retrieve workflow run"):
        await github_auth.get_workflow_run(
            "fake-token", "owner", "repo", 123
        )


@pytest.mark.asyncio
async def test_get_workflow_run_jobs_returns_failed_step(monkeypatch):
    reset_fake_client(
        monkeypatch,
        FakeResponse(
            data={
                "total_count": 1,
                "jobs": [
                    {
                        "id": 77,
                        "name": "Build",
                        "status": "completed",
                        "conclusion": "failure",
                        "steps": [
                            {
                                "name": "Install dependencies",
                                "status": "completed",
                                "conclusion": "success",
                                "number": 1,
                            },
                            {
                                "name": "Run tests",
                                "status": "completed",
                                "conclusion": "failure",
                                "number": 2,
                            },
                        ],
                    }
                ],
            }
        ),
    )

    result = await github_auth.get_workflow_run_jobs(
        "fake-token", "owner", "repo", 67890
    )

    assert result["total_count"] == 1
    assert result["jobs"][0]["name"] == "Build"
    assert result["jobs"][0]["steps"][1]["conclusion"] == "failure"


@pytest.mark.asyncio
async def test_get_workflow_run_jobs_rejects_invalid_id():
    with pytest.raises(ValueError):
        await github_auth.get_workflow_run_jobs(
            "fake-token", "owner", "repo", -1
        )


@pytest.mark.asyncio
async def test_get_workflow_run_jobs_handles_api_error(monkeypatch):
    reset_fake_client(
        monkeypatch,
        FakeResponse(status_code=403),
    )

    with pytest.raises(RuntimeError, match="Could not retrieve workflow jobs"):
        await github_auth.get_workflow_run_jobs(
            "fake-token", "owner", "repo", 123
        )


@pytest.mark.asyncio
async def test_get_workflow_run_logs_rejects_invalid_id():
    with pytest.raises(ValueError):
        await github_auth.get_workflow_run_logs(
            "fake-token", "owner", "repo", 0
        )


@pytest.mark.asyncio
async def test_get_workflow_run_logs_rejects_invalid_size_limit():
    with pytest.raises(ValueError):
        await github_auth.get_workflow_run_logs(
            "fake-token", "owner", "repo", 123, max_log_bytes=0
        )


@pytest.mark.asyncio
async def test_get_workflow_run_logs_handles_api_error(monkeypatch):
    reset_fake_client(
        monkeypatch,
        FakeResponse(status_code=403),
    )

    with pytest.raises(RuntimeError, match="Could not request workflow logs"):
        await github_auth.get_workflow_run_logs(
            "fake-token", "owner", "repo", 123
        )


@pytest.mark.asyncio
async def test_get_workflow_run_logs_rejects_oversized_response(monkeypatch):
    reset_fake_client(
        monkeypatch,
        FakeResponse(
            status_code=200,
            content=b"123456",
        ),
    )

    with pytest.raises(RuntimeError, match="exceeds the configured size limit"):
        await github_auth.get_workflow_run_logs(
            "fake-token",
            "owner",
            "repo",
            123,
            max_log_bytes=5,
        )
