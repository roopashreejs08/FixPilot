
import asyncio
import unittest

from github_discovery import discover_repositories


class TestGitHubDiscovery(unittest.TestCase):

    def test_discovers_installed_repositories(self):
        repositories = asyncio.run(discover_repositories())

        self.assertIsInstance(repositories, list)
        self.assertGreater(len(repositories), 0)

        for repository in repositories:
            self.assertIn("repository_id", repository)
            self.assertIn("repository_name", repository)
            self.assertIn("owner", repository)
            self.assertIn("installation_id", repository)
            self.assertIn("full_name", repository)

            self.assertNotIn("token", repository)
            self.assertNotIn("private_key", repository)

        print(f"\nDiscovered {len(repositories)} accessible repository(s):")

        for repository in repositories:
            print(
                f"- {repository['full_name']} "
                f"(ID: {repository['repository_id']})"
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
