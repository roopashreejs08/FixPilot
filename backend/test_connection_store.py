
import json
import tempfile
import unittest
from pathlib import Path

from connection_store import (
    get_connection,
    list_connections,
    remove_connection,
    save_connection,
)


class TestConnectionStore(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store_path = Path(self.temp_dir.name) / "connections.json"

        self.connection = {
            "repository_id": 12345,
            "repository_name": "example-project",
            "owner": "example-owner",
            "account": "example-owner",
            "installation_id": 67890,
        }

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_save_and_retrieve_connection(self):
        saved = save_connection(
            self.connection,
            self.store_path,
        )

        self.assertEqual(saved["repository_id"], 12345)
        self.assertEqual(saved["repository_name"], "example-project")
        self.assertEqual(saved["status"], "connected")
        self.assertIn("last_verified_at", saved)

        retrieved = get_connection(12345, self.store_path)

        self.assertIsNotNone(retrieved)
        self.assertEqual(retrieved["owner"], "example-owner")

    def test_sensitive_fields_are_not_saved(self):
        connection_with_secrets = {
            **self.connection,
            "token": "test-token-must-not-be-saved",
            "private_key": "test-private-key-must-not-be-saved",
        }

        save_connection(
            connection_with_secrets,
            self.store_path,
        )

        contents = self.store_path.read_text(encoding="utf-8")

        self.assertNotIn("test-token-must-not-be-saved", contents)
        self.assertNotIn("test-private-key-must-not-be-saved", contents)
        self.assertNotIn('"token"', contents)
        self.assertNotIn('"private_key"', contents)

    def test_saving_same_repository_updates_metadata(self):
        first = save_connection(self.connection, self.store_path)

        updated_connection = {
            **self.connection,
            "repository_name": "renamed-project",
        }

        second = save_connection(
            updated_connection,
            self.store_path,
        )

        self.assertEqual(second["repository_name"], "renamed-project")
        self.assertEqual(second["created_at"], first["created_at"])
        self.assertEqual(len(list_connections(self.store_path)), 1)

    def test_list_connections(self):
        save_connection(self.connection, self.store_path)

        another = {
            **self.connection,
            "repository_id": 54321,
            "repository_name": "another-project",
        }

        save_connection(another, self.store_path)

        connections = list_connections(self.store_path)

        self.assertEqual(len(connections), 2)

    def test_remove_connection(self):
        save_connection(self.connection, self.store_path)

        removed = remove_connection(12345, self.store_path)

        self.assertTrue(removed)
        self.assertIsNone(get_connection(12345, self.store_path))
        self.assertFalse(remove_connection(12345, self.store_path))

    def test_missing_fields_are_rejected(self):
        with self.assertRaises(ValueError):
            save_connection(
                {"repository_id": 12345},
                self.store_path,
            )

    def test_invalid_repository_id_is_rejected(self):
        with self.assertRaises(ValueError):
            get_connection("not-a-repository-id", self.store_path)

    def test_saved_file_is_valid_json(self):
        save_connection(self.connection, self.store_path)

        with self.store_path.open("r", encoding="utf-8") as file:
            payload = json.load(file)

        self.assertEqual(payload["schema_version"], 1)
        self.assertIn("12345", payload["connections"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
