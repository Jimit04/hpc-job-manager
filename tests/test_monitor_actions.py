"""Tests for state-aware actions in the monitor job table."""

import unittest
from unittest.mock import Mock, patch

from hpcjm.core.models import JobRecord
from hpcjm.gui.monitor_window import (
    MonitorWindowMixin,
    _cpu_count,
)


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

    def load_all(self):
        return list(self.records.values())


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
                "Watch other file",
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
            [
                "Cancel job",
                "View Slurm log",
                "Watch Slurm log",
                "Watch other file",
            ],
        )

    def test_watch_other_file_browses_job_workdir_and_opens_selected_file(self):
        record = make_record()
        self.app.store = FakeStore([record])
        self.app.last_records[record.job_id] = {
            "state": "RUNNING",
            "hpc_workdir": record.hpc_workdir,
        }
        self.app.busy = False
        self.app.root = object()

        with patch(
            "hpcjm.gui.monitor_window.RemoteFileBrowser"
        ) as browser, patch(
            "hpcjm.gui.monitor_window.MonitorWatchWindow"
        ) as watcher:
            self.app._selected_job_id = Mock(return_value=record.job_id)
            self.app.watch_other_file()

            browser.assert_called_once()
            args, kwargs = browser.call_args
            self.assertEqual(args[:2], (self.app, record.hpc_workdir))
            self.assertTrue(kwargs["single_select"])
            args[2](["nested/status.log"], record.hpc_workdir)

        watcher.assert_called_once_with(
            self.app,
            record.job_id,
            "/home/user/mesh/nested/status.log",
            "nested/status.log",
        )

    def test_watch_other_file_rejects_paths_outside_job_workdir(self):
        self.app.root = object()
        with patch(
            "hpcjm.gui.monitor_window.MonitorWatchWindow"
        ) as watcher, patch(
            "hpcjm.gui.monitor_window.messagebox.showerror"
        ) as error:
            self.app._watch_other_file_selected(
                "12345", ["../outside.log"], "/home/user/mesh"
            )

        watcher.assert_not_called()
        error.assert_called_once()

    def test_jobs_without_working_directory_do_not_offer_log_actions(self):
        self.app.last_records["67890"] = {"state": "COMPLETED"}

        self.assertEqual(self.action_labels("67890"), [])

    def test_cleanup_opens_multi_select_directory_browser(self):
        self.app.busy = False
        self.app.root = object()
        self.app.config = {"defaults": {"hpc_workdir": "/home/user"}}

        with patch("hpcjm.gui.monitor_window.RemoteDirectoryBrowser") as browser:
            self.app.clean_selected_directory()

        browser.assert_called_once_with(
            self.app,
            "/home/user",
            on_select=self.app._inspect_directories_for_cleanup,
            multi_select=True,
        )

    def test_cleanup_refuses_directories_overlapping_active_or_unknown_jobs(self):
        record = make_record()
        self.app.store = FakeStore([record])
        self.app.root = object()
        self.app.last_records[record.job_id] = {"state": "RUNNING"}
        self.app._start_worker = Mock()

        with patch("hpcjm.gui.monitor_window.messagebox.showwarning") as warning:
            self.app._inspect_directories_for_cleanup([record.hpc_workdir])

        warning.assert_called_once()
        self.app._start_worker.assert_not_called()

        self.app.last_records[record.job_id] = {"state": "UNKNOWN"}
        with patch("hpcjm.gui.monitor_window.messagebox.showwarning") as warning:
            self.app._inspect_directories_for_cleanup([record.hpc_workdir])

        warning.assert_called_once()
        self.app._start_worker.assert_not_called()

    def test_cleanup_rejects_overlapping_checked_directories(self):
        self.app.root = object()
        self.app.store = FakeStore()
        self.app._start_worker = Mock()

        with patch("hpcjm.gui.monitor_window.messagebox.showerror") as error:
            self.app._inspect_directories_for_cleanup(
                ["/home/user", "/home/user/job"]
            )

        error.assert_called_once()
        self.app._start_worker.assert_not_called()

    def test_cleanup_blocks_directory_overlapping_active_job_workdir(self):
        record = make_record()
        self.app.store = FakeStore([record])
        self.app.last_records[record.job_id] = {"state": "RUNNING"}

        self.assertEqual(
            self.app._active_directory_conflicts("/home/user/mesh"),
            ["12345 (RUNNING): /home/user/mesh"],
        )
        self.assertEqual(
            self.app._active_directory_conflicts("/home/user"),
            ["12345 (RUNNING): /home/user/mesh"],
        )
        self.assertEqual(
            self.app._active_directory_conflicts("/home/user/mesh/subdir"),
            ["12345 (RUNNING): /home/user/mesh"],
        )
        self.assertEqual(
            self.app._active_directory_conflicts("/home/user/other"),
            [],
        )

    def test_cpu_count_prefers_slurm_value_then_submission_fallback(self):
        self.assertEqual(_cpu_count({"cpus": "64"}), "64")
        self.assertEqual(
            _cpu_count({
                "nodes": "2",
                "tasks_per_node": "4",
                "threads": "8",
            }),
            "64",
        )
        self.assertEqual(_cpu_count({}), "")


if __name__ == "__main__":
    unittest.main()
