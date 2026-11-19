"""Tests for SFTP path validation."""

import unittest

from hpcjm.core.sftp_ops import _require_absolute_remote_path


class SFTPOperationTests(unittest.TestCase):
    def test_rejects_relative_and_parent_traversal_paths(self):
        for path in ("relative/path", "/work/../outside", "/work/\x00file"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    _require_absolute_remote_path(path)

    def test_normalizes_absolute_posix_path(self):
        self.assertEqual(_require_absolute_remote_path("/work//case"), "/work/case")


if __name__ == "__main__":
    unittest.main()
