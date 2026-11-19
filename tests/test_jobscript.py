"""Tests for safe Slurm job-script rendering."""

import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
