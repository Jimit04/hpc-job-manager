"""Tests for local application data directory creation."""

import tempfile
import unittest
from pathlib import Path

from hpcjm.core.paths import ensure_app_data_dirs


class PathsTests(unittest.TestCase):
    def test_ensure_app_data_dirs_creates_all_expected_folders(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "HPCJobManager"
            paths = ensure_app_data_dirs(root)

            self.assertEqual(paths["root"], root)
            self.assertTrue(paths["config"].name == "config.yaml")
            for directory_name in ("presets", "jobs", "scripts", "cache",
                                   "temp", "logs"):
                self.assertTrue(paths[directory_name].is_dir())


if __name__ == "__main__":
    unittest.main()
