"""Tests for end-to-end job submission orchestration."""

import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from unittest.mock import patch

from hpcjm.core.jobstore import JobStore
from hpcjm.core.models import JobSpec
from hpcjm.core.slurm import SlurmError
from hpcjm.core.submission import SubmissionError, submit_job


class FakeConnection:
    def __init__(self, result):
        self.result = result
        self.connected = False
        self.commands = []

    def connect(self):
        self.connected = True

    def run(self, command):
        self.commands.append(command)
        return self.result

    @contextmanager
    def open_sftp(self):
        connection = self

        class FakeSFTP:
            @staticmethod
            def normalize(path):
                connection.normalized_path = path
                return "/home/user"

        yield FakeSFTP()


class SubmissionTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.local_dir = self.root / "work"
        self.local_dir.mkdir()
        self.input_file = self.local_dir / "case.py"
        self.input_file.write_text("print('ok')\n", encoding="utf-8")
        self.second_input_file = self.local_dir / "material.inc"
        self.second_input_file.write_text("material data\n", encoding="utf-8")
        self.paths = {
            "temp": self.root / "temp",
        }
        self.paths["temp"].mkdir()
        self.store = JobStore(self.root / "jobs", self.root / "scripts")
        self.config = {
            "_paths": self.paths,
            "partitions": [
                {"name": "partition", "cores_per_node": 4, "max_nodes": 2}
            ],
            "solvers": {
                "python": {
                    "versions": {
                        "3.11": {
                            "executable": "python",
                            "env_setup": [],
                        }
                    },
                    "input_extensions": [".py"],
                    "command_template": "{executable} {input_file}",
                    "monitor_file": "{input_stem}.monitor",
                }
            },
        }
        self.spec = JobSpec(
            job_name="case",
            solver="python",
            solver_version="3.11",
            partition="partition",
            nodes=1,
            tasks_per_node=2,
            threads=2,
            local_workdir=self.local_dir,
            hpc_workdir="/home/user/case",
            input_files=[self.input_file, self.second_input_file],
            main_input_file=self.input_file,
        )

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_submit_uploads_files_and_saves_job_record(self):
        self.spec.additional_solver_arguments = "--fast-mode"
        connection = FakeConnection((0, "45678\n", ""))
        with patch("hpcjm.core.submission.make_directory_tree") as make_dirs, \
                patch("hpcjm.core.submission.upload_files") as upload, \
                patch("hpcjm.core.submission.upload_file") as upload_script:
            record = submit_job(
                self.spec, self.config, connection, self.store
            )

        make_dirs.assert_called_once_with(connection, "/home/user/case")
        upload.assert_called_once()
        self.assertEqual(len(upload.call_args.args[1]), 2)
        self.assertEqual(
            {str(local) for local, _remote in upload.call_args.args[1]},
            {
                str(self.input_file),
                str(self.second_input_file),
            },
        )
        upload_script.assert_called_once_with(
            connection,
            self.paths["temp"] / "case.sbatch",
            "/home/user/case/case.sbatch",
        )
        self.assertEqual(record.job_id, "45678")
        self.assertEqual(record.command, "python case.py --fast-mode")
        self.assertEqual(record.additional_solver_arguments, "--fast-mode")
        self.assertEqual(
            record.input_files,
            ["case.py", "material.inc"],
        )
        self.assertEqual(self.store.load("45678").job_name, "case")
        self.assertEqual(record.monitor_file, "case.monitor")
        self.assertEqual(
            self.store.load("45678").monitor_file, "case.monitor"
        )
        self.assertEqual(
            self.store.load("45678").additional_solver_arguments,
            "--fast-mode",
        )
        self.assertTrue((self.root / "scripts" / "45678.sbatch").exists())

    def test_sbatch_error_preserves_troubleshooting_script(self):
        connection = FakeConnection((1, "", "invalid partition"))
        with patch("hpcjm.core.submission.make_directory_tree"), \
                patch("hpcjm.core.submission.upload_files"), \
                patch("hpcjm.core.submission.upload_file"):
            with self.assertRaises(SubmissionError) as context:
                submit_job(self.spec, self.config, connection, self.store)

        self.assertIn("invalid partition", str(context.exception))
        self.assertTrue(context.exception.script_path.exists())
        self.assertEqual(self.store.load_all(), [])

    def test_blank_hpc_workdir_creates_job_named_directory_under_remote_home(self):
        self.spec.hpc_workdir = ""
        connection = FakeConnection((0, "45679\n", ""))
        with patch("hpcjm.core.submission.create_directory") as make_dirs, \
                patch("hpcjm.core.submission.upload_files"), \
                patch("hpcjm.core.submission.upload_file"):
            record = submit_job(
                self.spec, self.config, connection, self.store
            )

        self.assertTrue(connection.connected)
        self.assertEqual(connection.normalized_path, ".")
        make_dirs.assert_called_once_with(connection, "/home/user/case")
        self.assertEqual(record.hpc_workdir, "/home/user/case")
        self.assertEqual(
            connection.commands,
            ["cd -- /home/user/case && sbatch --parsable case.sbatch"],
        )

    def test_hpc_inputs_are_validated_and_not_uploaded(self):
        self.spec.input_source = "hpc"
        self.spec.input_files = [PurePosixPath("inputs/case.py")]
        self.spec.main_input_file = PurePosixPath("inputs/case.py")
        connection = FakeConnection((0, "45680\n", ""))
        with patch(
            "hpcjm.core.submission.validate_remote_input_files"
        ) as validate_remote, patch(
            "hpcjm.core.submission.make_directory_tree"
        ) as make_dirs, patch(
            "hpcjm.core.submission.upload_files"
        ) as upload, patch(
            "hpcjm.core.submission.upload_file"
        ) as upload_script:
            record = submit_job(
                self.spec, self.config, connection, self.store
            )

        validate_remote.assert_called_once_with(
            connection, "/home/user/case", ["inputs/case.py"]
        )
        make_dirs.assert_not_called()
        upload.assert_not_called()
        upload_script.assert_called_once()
        self.assertEqual(record.input_source, "hpc")
        self.assertEqual(record.input_files, ["inputs/case.py"])
        self.assertEqual(record.main_input_file, "inputs/case.py")
        self.assertEqual(record.monitor_file, "case.monitor")


if __name__ == "__main__":
    unittest.main()
