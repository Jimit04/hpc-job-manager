"""Tests for persisted job-state notification behavior."""

import unittest
from unittest.mock import patch

from hpcjm.core.models import JobRecord
from hpcjm.gui.monitor_window import MonitorWindowMixin


def make_record(state="PENDING"):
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
        state=state,
    )


class FakeStore:
    def __init__(self):
        self.saved = []

    def save(self, record):
        self.saved.append(record)


class FakeStatus:
    def set(self, _value):
        pass


class FakeMonitor(MonitorWindowMixin):
    def _populate_monitor(self):
        pass


class MonitorNotificationTests(unittest.TestCase):
    def setUp(self):
        self.app = FakeMonitor()
        self.app.config = {"defaults": {"notifications": True}}
        self.app.store = FakeStore()
        self.app.status_var = FakeStatus()
        self.app.last_records = {}
        self.app._notification_failure_reported = False

    def test_notifies_once_when_live_state_changes_and_persists_it(self):
        record = make_record()
        live_job = {
            "job_id": record.job_id,
            "job_name": record.job_name,
            "state": "RUNNING",
            "partition": record.partition,
            "nodes": "1",
            "elapsed": "00:00:10",
            "submitted_at": record.submitted_at,
            "hpc_workdir": record.hpc_workdir,
        }
        with patch("hpcjm.gui.monitor_window.notify_job_state") as notify:
            self.app._show_monitor_result(([record], [live_job], {}))

        self.assertEqual(len(self.app.store.saved), 1)
        self.assertEqual(self.app.store.saved[0].state, "RUNNING")
        self.assertTrue(self.app.store.saved[0].state_updated_at)
        notify.assert_called_once_with("mesh", "12345", "PENDING", "RUNNING")

    def test_does_not_notify_for_unchanged_state_or_when_disabled(self):
        record = make_record("RUNNING")
        with patch("hpcjm.gui.monitor_window.notify_job_state") as notify:
            self.app._show_monitor_result((
                [record],
                [{
                    "job_id": record.job_id,
                    "state": "RUNNING",
                }],
                {},
            ))
            self.assertEqual(self.app.store.saved, [])
            self.app._show_monitor_result((
                [record],
                [],
                {"12345": {"state": "RUNNING"}},
            ))
            self.assertEqual(self.app.store.saved[-1].state_updated_at, "")
            self.app.config["defaults"]["notifications"] = False
            self.app._show_monitor_result((
                [record],
                [],
                {"12345": {"state": "COMPLETED"}},
            ))

        notify.assert_not_called()
        self.assertEqual(self.app.store.saved[-1].state, "COMPLETED")


if __name__ == "__main__":
    unittest.main()
