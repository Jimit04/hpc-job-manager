"""Tests for per-solver preset persistence."""

import tempfile
import unittest
from pathlib import Path

from hpcjm.core.presets import PresetStore


class PresetStoreTests(unittest.TestCase):
    def test_saves_loads_lists_and_deletes_presets_per_solver(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = PresetStore(Path(temporary_directory))
            values = {
                "solver_version": "2025.1",
                "partition": "FEA",
                "nodes": 2,
                "tasks_per_node": 8,
                "threads": 2,
                "custom_command": "",
            }

            store.save("optistruct", "Large model", values)

            self.assertEqual(store.list_names("optistruct"), ["Large model"])
            self.assertEqual(store.load("optistruct", "Large model"), values)
            self.assertEqual(store.list_names("abaqus"), [])
            self.assertTrue(store.delete("optistruct", "Large model"))
            self.assertFalse(store.delete("optistruct", "Large model"))
            self.assertEqual(store.list_names("optistruct"), [])

    def test_rejects_unsafe_solver_keys_and_unknown_fields(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = PresetStore(Path(temporary_directory))
            with self.assertRaises(ValueError):
                store.list_names("../outside")
            with self.assertRaises(ValueError):
                store.save("python", "Default", {"password": "secret"})

    def test_rejects_invalid_preset_names(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = PresetStore(Path(temporary_directory))
            with self.assertRaises(ValueError):
                store.save("python", "   ", {})


if __name__ == "__main__":
    unittest.main()
