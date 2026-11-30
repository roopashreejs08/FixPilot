
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from main import app


class TestRepositoryEndpoint(unittest.TestCase):

    def setUp(self):
        self.client = TestClient(app)

    @patch(
        "main.discover_repositories",
        new_callable=AsyncMock,
    )
    def test_returns_discovered_repositories(self, mock_discovery):
        mock_discovery.return_value = [
            {
                "repository_id": 12345,
                "repository_name": "sample-project",
                "full_name": "sample-owner/sample-project",
                "owner": "sample-owner",
                "account": "sample-owner",
                "installation_id": 67890,
                "private": True,
                "default_branch": "main",
                "html_url": (
                    "https://github.com/"
                    "sample-owner/sample-project"
                ),
            }
        ]

        response = self.client.get("/github/repositories")

        self.assertEqual(response.status_code, 200)

        data = response.json()

        self.assertEqual(data["count"], 1)
        self.assertEqual(len(data["repositories"]), 1)
        self.assertEqual(
            data["repositories"][0]["full_name"],
            "sample-owner/sample-project",
        )

        mock_discovery.assert_awaited_once()

    @patch(
        "main.discover_repositories",
        new_callable=AsyncMock,
    )
    def test_returns_empty_list_when_no_repositories(
        self,
        mock_discovery,
    ):
        mock_discovery.return_value = []

        response = self.client.get("/github/repositories")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 0)
        self.assertEqual(response.json()["repositories"], [])

        mock_discovery.assert_awaited_once()

    @patch(
        "main.discover_repositories",
        new_callable=AsyncMock,
    )
    def test_handles_discovery_failure(self, mock_discovery):
        mock_discovery.side_effect = RuntimeError(
            "Sensitive internal error"
        )

        response = self.client.get("/github/repositories")

        self.assertEqual(response.status_code, 502)
        self.assertNotIn(
            "Sensitive internal error",
            response.text,
        )

        mock_discovery.assert_awaited_once()

    def test_health_endpoint_still_works(self):
        response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")
        self.assertEqual(response.json()["project"], "FixPilot")
        self.assertEqual(response.json()["version"], app.version)

    def test_analyze_route_still_exists(self):
        routes = {
            route.path
            for route in app.routes
        }

        self.assertIn("/analyze", routes)
        self.assertIn("/health", routes)
        self.assertIn("/github/repositories", routes)


if __name__ == "__main__":
    unittest.main(verbosity=2)
