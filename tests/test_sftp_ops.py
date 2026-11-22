"""Tests for SFTP path validation."""

import unittest
import stat
from contextlib import contextmanager

import paramiko

from hpcjm.core.sftp_ops import (
    _require_absolute_remote_path,
    create_directory,
    get_remote_home_directory,
    remote_child_path,
)


class SFTPOperationTests(unittest.TestCase):
    def test_rejects_relative_and_parent_traversal_paths(self):
        for path in ("relative/path", "/work/../outside", "/work/\x00file"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    _require_absolute_remote_path(path)

    def test_normalizes_absolute_posix_path(self):
        self.assertEqual(_require_absolute_remote_path("/work//case"), "/work/case")

    def test_builds_safe_child_paths_and_rejects_escape_paths(self):
        self.assertEqual(
            remote_child_path("/work/job", "logs/solver.monitor"),
            "/work/job/logs/solver.monitor",
        )
        for path in ("/etc/passwd", "../outside", "logs/../outside", r"..\outside"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    remote_child_path("/work/job", path)

    def test_list_directory_returns_folders_before_files(self):
        class FakeSFTP:
            def listdir_attr(self, remote_path):
                directory = paramiko.SFTPAttributes()
                directory.filename = "subdir"
                directory.st_mode = stat.S_IFDIR | 0o755
                file_entry = paramiko.SFTPAttributes()
                file_entry.filename = "output.txt"
                file_entry.st_mode = stat.S_IFREG | 0o644
                return [file_entry, directory]

        class FakeConnection:
            @contextmanager
            def open_sftp(self):
                yield FakeSFTP()

        from hpcjm.core.sftp_ops import list_directory

        entries = list_directory(FakeConnection(), "/work")

        self.assertEqual([entry.filename for entry in entries], [
            "subdir", "output.txt"
        ])

    def test_get_remote_home_directory_uses_normalized_sftp_home(self):
        class FakeSFTP:
            @staticmethod
            def normalize(path):
                self.assertEqual(path, ".")
                return "/home/user"

        class FakeConnection:
            @contextmanager
            def open_sftp(self):
                yield FakeSFTP()

        self.assertEqual(
            get_remote_home_directory(FakeConnection()),
            "/home/user",
        )

    def test_create_directory_does_not_silently_reuse_existing_folder(self):
        class FakeSFTP:
            def mkdir(self, remote_path):
                raise FileExistsError(remote_path)

        class FakeConnection:
            @contextmanager
            def open_sftp(self):
                yield FakeSFTP()

        with self.assertRaises(FileExistsError):
            create_directory(FakeConnection(), "/home/user/job")


if __name__ == "__main__":
    unittest.main()
