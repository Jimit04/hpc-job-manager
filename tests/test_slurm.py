"""Tests for Slurm output parsing and command construction."""

import unittest

from hpcjm.core.slurm import SlurmClient, parse_sacct, parse_squeue


class FakeConnection:
    def __init__(self, result):
        self.result = result
        self.commands = []

    def run(self, command):
        self.commands.append(command)
        return self.result


class SlurmTests(unittest.TestCase):
    def test_parse_squeue_preserves_empty_and_pipe_bounded_fields(self):
        rows = parse_squeue(
            "125|mesh_job|RUNNING|FEA_Norton|2|00:12:30|2026-11-20T01:00:00|"
            "/home/jimit/jobs/mesh|64\n"
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["job_id"], "125")
        self.assertEqual(rows[0]["hpc_workdir"], "/home/jimit/jobs/mesh")
        self.assertEqual(rows[0]["cpus"], "64")

    def test_parse_sacct_ignores_step_rows(self):
        records = parse_sacct(
            "125.batch|COMPLETED|0:0|00:05:00|2026-11-20T01:05:00|64\n"
            "125|CANCELLED+|1:0|00:02:00|2026-11-20T01:02:00|32\n",
            ["125"],
        )

        self.assertEqual(records["125"]["state"], "CANCELLED")
        self.assertEqual(records["125"]["exit_code"], "1:0")
        self.assertEqual(records["125"]["cpus"], "32")

    def test_submit_quotes_workdir_and_extracts_job_id(self):
        connection = FakeConnection((0, "98765;cluster-a\n", ""))
        client = SlurmClient(connection)

        job_id = client.submit("/scratch/user's work", "test-job.sbatch")

        self.assertEqual(job_id, "98765")
        self.assertIn("sbatch --parsable test-job.sbatch", connection.commands[0])
        self.assertIn("user'\"'\"'s work", connection.commands[0])

    def test_submit_surfaces_scheduler_error_output(self):
        client = SlurmClient(FakeConnection((1, "", "invalid partition")))

        with self.assertRaisesRegex(RuntimeError, "sbatch failed") as context:
            client.submit("/scratch", "test.sbatch")

        self.assertEqual(context.exception.stderr, "invalid partition")

    def test_submit_rejects_parent_segments_in_workdir(self):
        client = SlurmClient(FakeConnection((0, "98765\n", "")))

        with self.assertRaises(ValueError):
            client.submit("/scratch/../other", "test.sbatch")


if __name__ == "__main__":
    unittest.main()
