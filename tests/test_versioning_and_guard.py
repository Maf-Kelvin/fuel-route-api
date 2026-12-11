"""Dataset versioning and the test-database guard. No database needed."""

import unittest

from config.guard import ensure_test_database
from routing.services.versioning import dataset_version, file_sha256

BASE = {"file_hash": "a", "gazetteer_hash": "b", "overrides_hash": "c",
        "boundary_hash": "d", "logic_version": "1"}


class VersioningTests(unittest.TestCase):
    def test_every_input_changes_the_version(self):
        original = dataset_version(**BASE)
        for key in BASE:
            with self.subTest(key=key):
                self.assertNotEqual(dataset_version(**{**BASE, key: "changed"}), original)

    def test_absent_file_hashes_as_empty(self):
        self.assertEqual(file_sha256(None), file_sha256("/nonexistent/file"))


class GuardTests(unittest.TestCase):
    def test_only_the_scratch_database_is_allowed(self):
        ensure_test_database({"HOST": "db_test"})
        for host in ("db", "localhost", "", None):
            with self.subTest(host=host), self.assertRaises(RuntimeError):
                ensure_test_database({"HOST": host})


if __name__ == "__main__":
    unittest.main()
