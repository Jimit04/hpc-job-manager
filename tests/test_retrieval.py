"""Tests for recursive, filtered HPC work-directory retrieval."""

import stat
import threading
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

import paramiko

from hpcjm.core.retrieval import (
    render_retrieval_patterns,
    retrieve_workdir,
)


class FakeSFTP:
    def __init__(self):
        self.directories = {"/remote", "/remote/sub"}
        self.files = {
            "/remote/result.txt": b"result contents",
            "/remote/sub/mesh.dat": b"mesh contents",
            "/remote/sub/ignored.tmp": b"temporary",
        }
        self.symlinks = {"/remote/link.txt"}
        self.transfer_barrier = None

    def _attributes(self, path, name=None):
        attributes = paramiko.SFTPAttributes()
        attributes.filename = name or Path(path).name
        attributes.st_mode = (
            stat.S_IFDIR | 0o755 if path in self.directories
            else stat.S_IFLNK | 0o777 if path in self.symlinks
            else stat.S_IFREG | 0o644
        )
        contents = self.files.get(path, b"")
        attributes.st_size = len(contents)
        attributes.st_mtime = 1000000000
        attributes.st_atime = 1000000000
        return attributes

    def stat(self, path):
        if path not in self.directories and path not in self.files:
            raise FileNotFoundError(path)
        return self._attributes(path)

    def listdir_attr(self, directory):
        entries = []
        for path in self.directories | set(self.files) | self.symlinks:
            if path == directory:
                continue
            parent = str(Path(path).parent).replace("\\", "/")
            if parent == directory:
                entries.append(self._attributes(path))
        return entries

    def get(self, remote_path, local_path, callback=None):
        if remote_path not in self.files:
            raise FileNotFoundError(remote_path)
        if self.transfer_barrier is not None:
            self.transfer_barrier.wait(timeout=3)
        contents = self.files[remote_path]
        with open(local_path, "wb") as target:
            target.write(contents)
        if callback:
            callback(len(contents), len(contents))

    def close(self):
        pass


class FakeConnection:
    def __init__(self):
        self.sftp = FakeSFTP()

    @contextmanager
    def open_sftp(self):
        yield self.sftp


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.destination = Path(self.temporary_directory.name) / "download"
        self.connection = FakeConnection()

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_downloads_recursively_with_include_and_exclude_patterns(self):
        summary = retrieve_workdir(
            self.connection,
            "/remote",
            self.destination,
            include_patterns=["*"],
            exclude_patterns=["*.tmp"],
        )

        self.assertEqual(summary.downloaded, 2)
        self.assertEqual(summary.failed, [])
        self.assertEqual(
            (self.destination / "result.txt").read_bytes(),
            b"result contents",
        )
        self.assertEqual(
            (self.destination / "sub" / "mesh.dat").read_bytes(),
            b"mesh contents",
        )
        self.assertFalse((self.destination / "sub" / "ignored.tmp").exists())
        self.assertFalse((self.destination / "link.txt").exists())

    def test_renders_input_stem_in_retrieval_patterns(self):
        self.connection.sftp.files["/remote/model.out"] = b"matching"
        self.connection.sftp.files["/remote/other.out"] = b"not matching"
        include = render_retrieval_patterns(
            ["{input_stem}*"], "input/model.inp"
        )

        summary = retrieve_workdir(
            self.connection,
            "/remote",
            self.destination,
            include_patterns=include,
        )

        self.assertEqual(include, ["model*"])
        self.assertEqual(summary.downloaded, 1)
        self.assertTrue((self.destination / "model.out").exists())
        self.assertFalse((self.destination / "other.out").exists())

    def test_input_stem_placeholder_requires_a_main_input_file(self):
        with self.assertRaisesRegex(ValueError, "requires a main input file"):
            render_retrieval_patterns(["{input_stem}*"], "")

    def test_retrieval_patterns_reject_unsupported_placeholders(self):
        with self.assertRaisesRegex(ValueError, "only the \\{input_stem\\}"):
            render_retrieval_patterns(["{job_name}*"], "model.inp")

    def test_downloads_multiple_files_concurrently(self):
        self.connection.sftp.transfer_barrier = threading.Barrier(2)
        summary = retrieve_workdir(
            self.connection,
            "/remote",
            self.destination,
            include_patterns=["*"],
            exclude_patterns=["*.tmp"],
        )

        self.assertEqual(summary.downloaded, 2)
        self.assertEqual(summary.failed, [])

    def test_skip_existing_and_overwrite_all_policies(self):
        self.destination.mkdir(parents=True)
        existing = self.destination / "result.txt"
        existing.write_bytes(b"locally changed")

        skipped = retrieve_workdir(
            self.connection,
            "/remote",
            self.destination,
            include_patterns=["result.txt"],
            overwrite_policy="skip_existing",
        )
        self.assertEqual(skipped.skipped, 1)
        self.assertEqual(existing.read_bytes(), b"locally changed")

        overwritten = retrieve_workdir(
            self.connection,
            "/remote",
            self.destination,
            include_patterns=["result.txt"],
            overwrite_policy="overwrite_all",
        )
        self.assertEqual(overwritten.downloaded, 1)
        self.assertEqual(existing.read_bytes(), b"result contents")

    def test_cancelled_retrieval_does_not_create_partial_files(self):
        import threading

        cancelled = threading.Event()
        cancelled.set()
        summary = retrieve_workdir(
            self.connection,
            "/remote",
            self.destination,
            cancel_event=cancelled,
        )

        self.assertTrue(summary.cancelled)
        self.assertEqual(summary.downloaded, 0)
        self.assertFalse(self.destination.exists())

    def test_rejects_unsafe_remote_root(self):
        with self.assertRaises(ValueError):
            retrieve_workdir(
                self.connection,
                "/remote/../outside",
                self.destination,
            )


if __name__ == "__main__":
    unittest.main()
