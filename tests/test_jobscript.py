"""Tests for safe Slurm job-script rendering."""

import unittest
from pathlib import Path, PurePosixPath

from hpcjm.core.jobscript import render_job_script
from hpcjm.core.models import JobSpec


class JobScriptTests(unittest.TestCase):
    def test_renders_derived_resources_and_quotes_remote_path(self):
        spec = JobSpec(
            job_name="model_01",
            solver="python",
            solver_version="3.11",
            partition="FEA_Norton",
            nodes=2,
            tasks_per_node=4,
            threads=2,
            local_workdir=Path("."),
            hpc_workdir="/home/jimit/O'Brien",
            input_files=[Path("input file.py")],
            main_input_file=Path("input file.py"),
        )
        solver = {"command_template": "{executable} {input_file} --name {job_name}"}
        version = {
            "executable": "python",
            "env_setup": ["module load python/3.11"],
        }

        script = render_job_script(spec, solver, version)

        self.assertIn("#SBATCH --ntasks-per-node=4", script)
        self.assertIn("#SBATCH --cpus-per-task=2", script)
        self.assertIn("cd -- '/home/jimit/O'\"'\"'Brien' || exit 1", script)
        self.assertIn("'input file.py'", script)
        self.assertIn("python", script)
        self.assertNotIn("\r", script)

    def test_rejects_unsafe_job_name(self):
        spec = JobSpec(
            job_name="bad name",
            solver="command",
            solver_version="-",
            partition="FEA_Norton",
            nodes=1,
            tasks_per_node=1,
            threads=1,
            local_workdir=Path("."),
            hpc_workdir="/scratch/jobs",
            custom_command="echo hello",
        )

        with self.assertRaises(ValueError):
            render_job_script(
                spec,
                {"command_template": "{custom_command}"},
                {"executable": "", "env_setup": []},
            )

    def test_hpc_main_input_keeps_relative_subdirectory(self):
        spec = JobSpec(
            job_name="model",
            solver="python",
            solver_version="3.11",
            partition="partition",
            nodes=1,
            tasks_per_node=1,
            threads=1,
            local_workdir=Path("."),
            hpc_workdir="/home/user/model",
            input_source="hpc",
            input_files=[PurePosixPath("inputs/case file.py")],
            main_input_file=PurePosixPath("inputs/case file.py"),
        )

        script = render_job_script(
            spec,
            {"command_template": "{executable} {input_file}"},
            {"executable": "python", "env_setup": []},
        )

        self.assertIn("'inputs/case file.py'", script)

    def test_local_main_input_keeps_uploaded_subdirectory(self):
        spec = JobSpec(
            job_name="model",
            solver="python",
            solver_version="3.11",
            partition="partition",
            nodes=1,
            tasks_per_node=1,
            threads=1,
            local_workdir=Path("."),
            hpc_workdir="/home/user/model",
            input_files=[Path("nested/case.py")],
            main_input_file=Path("nested/case.py"),
        )

        script = render_job_script(
            spec,
            {"command_template": "{executable} {input_file}"},
            {"executable": "python", "env_setup": []},
        )

        self.assertIn("python nested/case.py", script)

    def test_additional_solver_arguments_append_to_configured_command(self):
        spec = JobSpec(
            job_name="model",
            solver="optistruct",
            solver_version="2025",
            partition="partition",
            nodes=1,
            tasks_per_node=1,
            threads=1,
            local_workdir=Path("."),
            hpc_workdir="/home/user/model",
            additional_solver_arguments="-core in -screen",
        )

        script = render_job_script(
            spec,
            {"command_template": "{executable} -i"},
            {"executable": "solver", "env_setup": []},
        )

        self.assertIn("solver -i -core in -screen", script)


if __name__ == "__main__":
    unittest.main()
