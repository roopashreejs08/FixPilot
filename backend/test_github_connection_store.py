
import asyncio
import tempfile
import unittest
from pathlib import Path

from connection_store import get_connection, save_connection
from github_auth import get_installation_access_token


class TestGitHubConnectionStore(unittest.TestCase):

    def test_github_repository_metadata_can_be_saved(self):
        async def run_test():
            # Use a temporary file so this test does not alter
            # FixPilot's normal local connection store.
            with tempfile.TemporaryDirectory() as temp_dir:
                store_path = Path(temp_dir) / "connections.json"

                # Use the existing test repository explicitly for this
                # integration test. Production selection will be dynamic.
                installation = await get_installation_access_token(
                    "fixpilot-test-repo"
                )

                metadata = {
                    "repository_id": installation["repository_id"],
                    "repository_name": installation["repository_name"],
                    "owner": installation["owner"],
                    "account": installation["account"],
                    "installation_id": installation["installation_id"],
                }

                saved = save_connection(metadata, store_path)
                loaded = get_connection(
                    installation["repository_id"],
                    store_path,
                )

                self.assertIsNotNone(loaded)
                self.assertEqual(
                    loaded["repository_id"],
                    installation["repository_id"],
                )
                self.assertEqual(
                    loaded["repository_name"],
                    installation["repository_name"],
                )
                self.assertEqual(loaded["owner"], installation["owner"])
                self.assertEqual(
                    loaded["installation_id"],
                    installation["installation_id"],
                )
                self.assertEqual(saved["status"], "connected")

                # The returned authentication token must not be persisted.
                contents = store_path.read_text(encoding="utf-8")
                self.assertNotIn(installation["token"], contents)

                print("\nGitHub-to-storage integration passed.")
                print(f"Repository: {loaded['owner']}/{loaded['repository_name']}")
                print(f"Repository ID: {loaded['repository_id']}")
                print(f"Installation ID: {loaded['installation_id']}")
                print(f"Status: {loaded['status']}")

        asyncio.run(run_test())


if __name__ == "__main__":
    unittest.main(verbosity=2)
