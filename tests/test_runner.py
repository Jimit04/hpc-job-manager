"""Tests for launching the monitor outside an embedding host process."""

import os
import sys
import unittest
from unittest.mock import patch

import hpcjm_runner


class RunnerTests(unittest.TestCase):
    def test_external_runner_starts_a_detached_monitor_process(self):
        with patch.dict(os.environ, {"HPCJM_PYTHON": sys.executable}):
            with patch("hpcjm_runner.subprocess.Popen") as popen:
                hpcjm_runner.launch_monitor()

        command = popen.call_args[0][0]
        options = popen.call_args[1]
        self.assertEqual(command[0], sys.executable)
        self.assertEqual(command[1], str(hpcjm_runner.PROJECT_ROOT / "hpc_monitor.py"))
        self.assertEqual(options["cwd"], str(hpcjm_runner.PROJECT_ROOT))
        self.assertEqual(options["stdin"], hpcjm_runner.subprocess.DEVNULL)
        if os.name == "nt":
            self.assertNotEqual(options["creationflags"], 0)
        else:
            self.assertTrue(options["start_new_session"])

    def test_configured_python_path_must_exist(self):
        with patch.dict(os.environ, {"HPCJM_PYTHON": "missing-python.exe"}):
            with self.assertRaises(FileNotFoundError):
                hpcjm_runner.launch_monitor()


if __name__ == "__main__":
    unittest.main()
