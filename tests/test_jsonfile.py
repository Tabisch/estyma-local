"""Atomic JSON state files (jsonfile.py)."""

import os
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from estyma_local import jsonfile as J


class JsonFileTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_round_trip_and_creates_dir(self):
        path = os.path.join(self.dir, "sub", "state.json")
        J.write_json(path, {"a": 1, "ü": "x"}, ensure_ascii=False, indent=1)
        self.assertEqual(J.read_json(path), {"a": 1, "ü": "x"})
        self.assertFalse(os.path.exists(path + ".tmp"))

    def test_private_file_mode(self):
        path = os.path.join(self.dir, "sessions.json")
        J.write_json(path, {}, private=True)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_failed_write_keeps_old_file(self):
        path = os.path.join(self.dir, "state.json")
        J.write_json(path, {"v": 1})
        with mock.patch("json.dump", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                J.write_json(path, {"v": 2})
        self.assertEqual(J.read_json(path), {"v": 1})

    def test_read_errors(self):
        with self.assertRaises(OSError):
            J.read_json(os.path.join(self.dir, "missing.json"))
        path = os.path.join(self.dir, "bad.json")
        with open(path, "w") as fh:
            fh.write("{not json")
        with self.assertRaises(ValueError):
            J.read_json(path)


if __name__ == "__main__":
    unittest.main()
