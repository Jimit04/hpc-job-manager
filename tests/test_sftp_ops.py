"""Tests for SFTP path validation."""

import io
import posixpath
import unittest
import stat
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import paramiko

from hpcjm.core.sftp_ops import (
    _require_absolute_remote_path,
    clean_remote_directory,
    clean_remote_directories,
    create_directory,
    get_remote_home_directory,
    inspect_remote_directory,
    inspect_remote_directories,
    read_remote_file_chunk,
    remote_child_path,
    upload_files,
    validate_remote_input_files,
)


class SFTPOperationTests(unittest.TestCase):
    class MemorySFTP:
        def __init__(self):
            self.directories = {
                "/work": {
                    "job": (stat.S_IFDIR | 0o755, 0),
                    "other": (stat.S_IFDIR | 0o755, 0),
                },
                "/work/job": {
                    "nested": (stat.S_IFDIR | 0o755, 0),
                    "empty": (stat.S_IFDIR | 0o755, 0),
                    "top.dat": (stat.S_IFREG | 0o644, 7),
                },
                "/work/job/nested": {
                    "case.inp": (stat.S_IFREG | 0o644, 5),
                    "link": (stat.S_IFLNK | 0o777, 0),
                },
                "/work/job/empty": {},
                "/work/other": {
                    "another.dat": (stat.S_IFREG | 0o644, 3),
                },
            }
        def lstat(self, path):
            if path not in self.directories:
                raise FileNotFoundError(path)
            attributes = paramiko.SFTPAttributes()
            attributes.st_mode = stat.S_IFDIR | 0o755
            return attributes

        def listdir_attr(self, path):
            entries = []
            for name, (mode, size) in self.directories[path].items():
                attributes = paramiko.SFTPAttributes()
                attributes.filename = name
                attributes.st_mode = mode
                attributes.st_size = size
                attributes.st_mtime = 100
                entries.append(attributes)
            return entries

        def remove(self, path):
            parent, name = posixpath.split(path)
            del self.directories[parent][name]

        def rmdir(self, path):
            if self.directories[path]:
                raise OSError("directory is not empty")
            del self.directories[path]
            parent, name = posixpath.split(path)
            del self.directories[parent][name]

    class MemoryConnection:
        def __init__(self):
            self.sftp = SFTPOperationTests.MemorySFTP()
            self.open_count = 0

        @contextmanager
        def open_sftp(self):
            self.open_count += 1
            yield self.sftp

    def test_inspects_and_cleans_contents_recursively_including_root(self):
        connection = self.MemoryConnection()

        snapshot = inspect_remote_directory(connection, "/work/job")

        self.assertEqual(snapshot.file_count, 2)
        self.assertEqual(snapshot.total_bytes, 12)
        cleaned = clean_remote_directory(connection, "/work/job", snapshot)

        self.assertEqual(cleaned, snapshot)
        self.assertNotIn("/work/job", connection.sftp.directories)
        self.assertNotIn("/work/job/nested", connection.sftp.directories)
        self.assertNotIn("/work/job/empty", connection.sftp.directories)

    def test_cleans_multiple_non_overlapping_directories(self):
        connection = self.MemoryConnection()
        snapshots = [
            (
                path,
                inspect_remote_directory(connection, path),
            )
            for path in ("/work/job", "/work/other")
        ]

        cleaned = clean_remote_directories(connection, snapshots)

        self.assertEqual(len(cleaned), 2)
        self.assertEqual([item.file_count for item in cleaned], [2, 1])
        self.assertNotIn("/work/job", connection.sftp.directories)
        self.assertNotIn("/work/other", connection.sftp.directories)

    def test_inventories_multiple_directories_over_one_sftp_channel(self):
        connection = self.MemoryConnection()

        snapshots = inspect_remote_directories(
            connection, ["/work/job", "/work/other"]
        )

        self.assertEqual([item.file_count for item in snapshots], [2, 1])
        self.assertEqual([item.total_bytes for item in snapshots], [12, 3])
        self.assertEqual(connection.open_count, 1)

    def test_multi_cleanup_rejects_overlapping_directories(self):
        connection = self.MemoryConnection()
        snapshot = inspect_remote_directory(connection, "/work/job")

        with self.assertRaisesRegex(ValueError, "cannot contain one another"):
            clean_remote_directories(
                connection,
                [
                    ("/work", snapshot),
                    ("/work/job", snapshot),
                ],
            )

    def test_multi_cleanup_checks_every_snapshot_before_deleting_anything(self):
        connection = self.MemoryConnection()
        snapshots = [
            (
                path,
                inspect_remote_directory(connection, path),
            )
            for path in ("/work/job", "/work/other")
        ]
        connection.sftp.directories["/work/other"]["another.dat"] = (
            stat.S_IFREG | 0o644,
            4,
        )

        with self.assertRaisesRegex(RuntimeError, "changed after confirmation"):
            clean_remote_directories(connection, snapshots)

        self.assertIn("/work/job", connection.sftp.directories)
        self.assertIn("/work/other", connection.sftp.directories)

    def test_cleanup_refuses_to_delete_when_inventory_changes(self):
        connection = self.MemoryConnection()
        snapshot = inspect_remote_directory(connection, "/work/job")
        connection.sftp.directories["/work/job"]["top.dat"] = (
            stat.S_IFREG | 0o644,
            8,
        )

        with self.assertRaisesRegex(RuntimeError, "changed after confirmation"):
            clean_remote_directory(connection, "/work/job", snapshot)

        self.assertIn("top.dat", connection.sftp.directories["/work/job"])

    def test_cleanup_refuses_filesystem_root_and_non_normalized_paths(self):
        connection = self.MemoryConnection()
        for path in ("/", "/work//job"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    inspect_remote_directory(connection, path)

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

    def test_validates_hpc_input_directory_and_regular_files(self):
        class FakeSFTP:
            def stat(self, path):
                attributes = paramiko.SFTPAttributes()
                if path == "/work/job":
                    attributes.st_mode = stat.S_IFDIR | 0o755
                else:
                    attributes.st_mode = stat.S_IFREG | 0o644
                return attributes

        class FakeConnection:
            @contextmanager
            def open_sftp(self):
                yield FakeSFTP()

        validate_remote_input_files(
            FakeConnection(), "/work/job", ["nested/case.inp"]
        )

        with self.assertRaises(ValueError):
            validate_remote_input_files(
                FakeConnection(), "/work/job", ["../outside.inp"]
            )

    def test_rejects_hpc_input_workdir_that_is_not_a_directory(self):
        class FakeSFTP:
            def stat(self, _path):
                attributes = paramiko.SFTPAttributes()
                attributes.st_mode = stat.S_IFREG | 0o644
                return attributes

        class FakeConnection:
            @contextmanager
            def open_sftp(self):
                yield FakeSFTP()

        with self.assertRaises(NotADirectoryError):
            validate_remote_input_files(
                FakeConnection(), "/work/job", ["case.inp"]
            )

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

    def test_upload_files_runs_multiple_transfers_concurrently(self):
        barrier = threading.Barrier(2)
        progress = []

        def fake_upload(_connection, _local_path, _remote_path):
            barrier.wait(timeout=3)

        transfers = [
            (Path("first.dat"), "/work/first.dat"),
            (Path("second.dat"), "/work/second.dat"),
        ]
        with patch("hpcjm.core.sftp_ops.upload_file", side_effect=fake_upload):
            upload_files(
                object(),
                transfers,
                progress=lambda path, done, total: progress.append(
                    (path.name, done, total)
                ),
            )

        self.assertEqual(len(progress), 2)
        self.assertEqual({item[2] for item in progress}, {2})

    def test_remote_file_chunk_starts_at_tail_then_follows_appends_and_truncation(self):
        class FakeSFTP:
            contents = b"line 1\nline 2\nline 3\nline 4\n"

            def stat(self, _path):
                attributes = paramiko.SFTPAttributes()
                attributes.st_size = len(self.contents)
                return attributes

            def open(self, _path, _mode):
                return io.BytesIO(self.contents)

        sftp = FakeSFTP()

        class FakeConnection:
            @contextmanager
            def open_sftp(self):
                yield sftp

        connection = FakeConnection()
        contents, offset, restarted = read_remote_file_chunk(
            connection, "/work/slurm.out", tail_lines=2
        )
        self.assertEqual(contents, b"line 3\nline 4\n")
        self.assertEqual(offset, len(sftp.contents))
        self.assertFalse(restarted)

        sftp.contents += b"line 5\n"
        contents, offset, restarted = read_remote_file_chunk(
            connection, "/work/slurm.out", offset=offset
        )
        self.assertEqual(contents, b"line 5\n")
        self.assertFalse(restarted)

        sftp.contents = b"new log\n"
        contents, offset, restarted = read_remote_file_chunk(
            connection, "/work/slurm.out", offset=offset
        )
        self.assertEqual(contents, b"new log\n")
        self.assertEqual(offset, len(sftp.contents))
        self.assertTrue(restarted)


if __name__ == "__main__":
    unittest.main()
