"""Tests for Windows desktop notification payloads."""

import sys
import types
import unittest
from unittest.mock import patch

from hpcjm.gui.notifications import notify_job_state


class NotificationTests(unittest.TestCase):
    def test_shows_job_id_and_transition_in_toast(self):
        shown = []

        class FakeNotification:
            def __init__(self, **values):
                self.values = values

            def show(self):
                shown.append(self.values)

        fake_module = types.SimpleNamespace(Notification=FakeNotification)
        with patch.dict(sys.modules, {"winotify": fake_module}):
            notify_job_state("mesh", "12345", "PENDING", "RUNNING")

        self.assertEqual(len(shown), 1)
        self.assertEqual(shown[0]["title"], "mesh (Job 12345)")
        self.assertIn("PENDING -> RUNNING", shown[0]["msg"])


if __name__ == "__main__":
    unittest.main()
