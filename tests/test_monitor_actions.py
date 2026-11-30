"""Tests for state-aware actions in the monitor job table."""

import unittest

from hpcjm.core.models import JobRecord
from hpcjm.gui.monitor_window import MonitorWindowMixin


def make_record(state="PENDING", monitor_file=""):
    return JobRecord(
        job_id="12345",
        job_name="mesh",
        submitted_at="2026-11-23T12:00:00",
        solver="python",
        solver_version="3.11",
        partition="standard",
        nodes=1,
        tasks_per_node=1,
        threads=1,
        command="python mesh.py",
        local_workdir="C:/work",
        hpc_workdir="/home/user/mesh",
        monitor_file=monitor_file,
        state=state,
    )


class FakeStore:
    def __init__(self, records=()):
        self.records = {record.job_id: record for record in records}

    def load(self, job_id):
        return self.records.get(job_id)


class MonitorActionsTests(unittest.TestCase):
    def setUp(self):
        self.app = MonitorWindowMixin()
        self.app.last_records = {}
        self.app.store = FakeStore()

    def action_labels(self, job_id):
        return [
            label for label, _callback in self.app._job_actions(job_id)
        ]

    def test_active_local_job_has_cancel_logs_clone_and_remove_actions(self):
        record = make_record(monitor_file="solver.monitor")
        self.app.store = FakeStore([record])
        self.app.last_records[record.job_id] = {
            "state": "RUNNING",
            "hpc_workdir": record.hpc_workdir,
        }

        self.assertEqual(
            self.action_labels(record.job_id),
            [
                "Cancel job",
                "View Slurm log",
                "Watch Slurm log",
                "Watch monitor file",
                "Clone / resubmit",
                "Remove local record",
            ],
        )

    def test_completed_local_job_has_retrieval_but_not_cancel(self):
        record = make_record(state="COMPLETED")
        self.app.store = FakeStore([record])
        self.app.last_records[record.job_id] = {
            "state": "COMPLETED",
            "hpc_workdir": record.hpc_workdir,
        }

        labels = self.action_labels(record.job_id)

        self.assertIn("Retrieve files", labels)
        self.assertIn("Clone / resubmit", labels)
        self.assertIn("Remove local record", labels)
        self.assertNotIn("Cancel job", labels)

    def test_external_job_only_offers_actions_supported_without_local_record(self):
        self.app.last_records["67890"] = {
            "state": "RUNNING",
            "hpc_workdir": "/home/user/external",
        }

        self.assertEqual(
            self.action_labels("67890"),
            ["Cancel job", "View Slurm log", "Watch Slurm log"],
        )

    def test_jobs_without_working_directory_do_not_offer_log_actions(self):
        self.app.last_records["67890"] = {"state": "COMPLETED"}

        self.assertEqual(self.action_labels("67890"), [])


if __name__ == "__main__":
    unittest.main()
