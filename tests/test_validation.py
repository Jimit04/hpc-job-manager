"""Tests for job submission validation."""

import tempfile
import unittest
from pathlib import Path, PurePosixPath

from hpcjm.core.models import JobSpec
from hpcjm.core.validation import validate_job_spec


class ValidationTests(unittest.TestCase):
    def test_valid_job_and_resource_limit_errors(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            workdir = Path(temporary_directory)
            input_file = workdir / "case.py"
            input_file.write_text("print('ok')\n", encoding="utf-8")
            spec = JobSpec(
                job_name="case-01",
                solver="python",
                solver_version="3.11",
                partition="FEA_Norton",
                nodes=2,
                tasks_per_node=4,
                threads=2,
                local_workdir=workdir,
                hpc_workdir="/home/jimit/jobs/case",
                input_files=[input_file],
                main_input_file=input_file,
            )
            config = {
                "partitions": [
                    {
                        "name": "FEA_Norton",
                        "cores_per_node": 8,
                        "max_nodes": 4,
                    }
                ],
                "solvers": {
                    "python": {
                        "versions": {"3.11": {}},
                        "input_extensions": [".py"],
                        "command_template": "{executable} {input_file}",
                    }
                },
            }

            valid = validate_job_spec(spec, config)
            self.assertTrue(valid.is_valid, valid.errors)

            spec.hpc_workdir = ""
            blank_workdir = validate_job_spec(spec, config)
            self.assertTrue(blank_workdir.is_valid, blank_workdir.errors)

            spec.threads = 3
            invalid = validate_job_spec(spec, config)
            self.assertFalse(invalid.is_valid)
            self.assertTrue(any("cores per node" in issue for issue in invalid.errors))

    def test_duplicate_remote_names_and_parent_path_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workdir = root / "work"
            workdir.mkdir()
            one = root / "one" / "same.inp"
            two = root / "two" / "same.inp"
            one.parent.mkdir()
            two.parent.mkdir()
            one.write_text("one", encoding="utf-8")
            two.write_text("two", encoding="utf-8")
            spec = JobSpec(
                job_name="safe",
                solver="command",
                solver_version="-",
                partition="p",
                nodes=1,
                tasks_per_node=1,
                threads=1,
                local_workdir=workdir,
                hpc_workdir="/jobs/../unsafe",
                input_files=[one, two],
                custom_command="echo done",
            )
            config = {
                "partitions": [
                    {"name": "p", "cores_per_node": 1, "max_nodes": 1}
                ],
                "solvers": {
                    "command": {
                        "versions": {"-": {}},
                        "input_extensions": [],
                        "command_template": "{custom_command}",
                    }
                },
            }

            result = validate_job_spec(spec, config)

            self.assertFalse(result.is_valid)
            self.assertTrue(any("absolute POSIX path" in e for e in result.errors))
            self.assertTrue(any("same remote path" in e for e in result.errors))

    def test_main_input_must_be_in_uploaded_input_files(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workdir = root / "work"
            workdir.mkdir()
            main_file = root / "helper.py"
            main_file.write_text("print('helper')\n", encoding="utf-8")
            spec = JobSpec(
                job_name="safe",
                solver="python",
                solver_version="3",
                partition="p",
                nodes=1,
                tasks_per_node=1,
                threads=1,
                local_workdir=workdir,
                hpc_workdir="/jobs/safe",
                main_input_file=main_file,
            )
            config = {
                "partitions": [
                    {"name": "p", "cores_per_node": 1, "max_nodes": 1}
                ],
                "solvers": {
                    "python": {
                        "versions": {"3": {}},
                        "input_extensions": [".py"],
                        "command_template": "{executable} {input_file}",
                    }
                },
            }

            result = validate_job_spec(spec, config)

            self.assertTrue(
                any("Main input file must be in the input file list." == e
                    for e in result.errors)
            )

    def test_hpc_inputs_require_workdir_and_safe_relative_paths(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            workdir = Path(temporary_directory)
            spec = JobSpec(
                job_name="safe",
                solver="python",
                solver_version="3.11",
                partition="p",
                nodes=1,
                tasks_per_node=1,
                threads=1,
                local_workdir=workdir,
                hpc_workdir="/home/user/case",
                input_source="hpc",
                input_files=[PurePosixPath("inputs/case.inp")],
                main_input_file=PurePosixPath("inputs/case.inp"),
            )
            config = {
                "partitions": [
                    {"name": "p", "cores_per_node": 1, "max_nodes": 1}
                ],
                "solvers": {
                    "python": {
                        "versions": {"3.11": {}},
                        "input_extensions": [".inp"],
                        "command_template": "{executable} {input_file}",
                    }
                },
            }

            valid = validate_job_spec(spec, config)
            self.assertTrue(valid.is_valid, valid.errors)

            spec.hpc_workdir = ""
            no_workdir = validate_job_spec(spec, config)
            self.assertTrue(any("HPC work directory" in e for e in no_workdir.errors))

            spec.hpc_workdir = "/home/user/case"
            spec.input_files = [PurePosixPath("../outside.inp")]
            spec.main_input_file = PurePosixPath("../outside.inp")
            unsafe = validate_job_spec(spec, config)
            self.assertTrue(any("safe paths" in e for e in unsafe.errors))


if __name__ == "__main__":
    unittest.main()
