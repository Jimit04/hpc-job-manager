"""Tests for atomic local job persistence."""

import tempfile
import unittest
from pathlib import Path

from hpcjm.core.jobstore import JobStore
from hpcjm.core.models import JobRecord


def make_record(job_id="12345"):
    return JobRecord(
        job_id=job_id,
        job_name="mesh",
        submitted_at="2026-11-20T00:00:00",
        solver="python",
        solver_version="3.11",
        partition="FEA_Norton",
        nodes=1,
        tasks_per_node=1,
        threads=1,
        command="python mesh.py",
        local_workdir="C:/work",
        hpc_workdir="/home/user/work",
    )


class JobStoreTests(unittest.TestCase):
    def test_save_load_and_remove_record(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            store = JobStore(root / "jobs", root / "scripts")

            saved_path = store.save(make_record())

            self.assertEqual(saved_path.name, "12345.json")
            self.assertEqual(store.load("12345").job_name, "mesh")
            self.assertEqual(len(store.load_all()), 1)
            self.assertTrue(store.remove("12345"))
            self.assertIsNone(store.load("12345"))

    def test_job_id_cannot_escape_storage_directory(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            store = JobStore(root / "jobs", root / "scripts")

            with self.assertRaises(ValueError):
                store.save(make_record("..\\outside"))

    def test_load_ignores_legacy_additional_files_field(self):
        data = make_record().to_dict()
        data["additional_files"] = ["legacy-helper.inc"]
        data.pop("additional_solver_arguments")

        loaded = JobRecord.from_dict(data)

        self.assertEqual(loaded.job_id, "12345")
        self.assertFalse(hasattr(loaded, "additional_files"))
        self.assertEqual(loaded.additional_solver_arguments, "")


if __name__ == "__main__":
    unittest.main()
