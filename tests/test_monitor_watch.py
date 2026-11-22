"""Tests for monitor-file watch refresh scheduling."""

import unittest

from hpcjm.gui.app import MONITOR_WATCH_INTERVAL_MS, MonitorWatchWindow


class FakeWindow:
    def __init__(self):
        self.scheduled = []
        self.cancelled = []
        self.destroyed = False

    def after(self, delay, callback):
        self.scheduled.append((delay, callback))
        return "timer-1"

    def after_cancel(self, timer_id):
        self.cancelled.append(timer_id)

    def winfo_exists(self):
        return not self.destroyed

    def destroy(self):
        self.destroyed = True


class MonitorWatchTests(unittest.TestCase):
    def test_watch_schedules_refresh_every_five_seconds_and_cancels_on_close(self):
        viewer = MonitorWatchWindow.__new__(MonitorWatchWindow)
        viewer.closed = False
        viewer.after_id = None
        viewer.window = FakeWindow()

        viewer._schedule_refresh()

        self.assertEqual(
            viewer.window.scheduled[0][0],
            5000,
        )
        self.assertEqual(MONITOR_WATCH_INTERVAL_MS, 5000)
        viewer.close()
        self.assertEqual(viewer.window.cancelled, ["timer-1"])
        self.assertTrue(viewer.window.destroyed)


if __name__ == "__main__":
    unittest.main()
