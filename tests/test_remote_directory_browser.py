"""Tests for selecting HPC directories from the SFTP browser."""

import unittest

from hpcjm.gui.dialogs import RemoteDirectoryBrowser, _format_remote_size


class Value:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


class Window:
    def __init__(self):
        self.destroyed = False

    def destroy(self):
        self.destroyed = True


class RemoteDirectoryBrowserTests(unittest.TestCase):
    def test_selection_callback_receives_folder_without_submit_form_state(self):
        selected = []
        browser = RemoteDirectoryBrowser.__new__(RemoteDirectoryBrowser)
        browser.multi_select = False
        browser.path_var = Value("/home/user/cleanup")
        browser.on_select = selected.append
        browser.window = Window()

        browser.select_folder()

        self.assertEqual(selected, ["/home/user/cleanup"])
        self.assertTrue(browser.window.destroyed)

    def test_multi_selection_returns_all_checked_directories(self):
        selected = []
        browser = RemoteDirectoryBrowser.__new__(RemoteDirectoryBrowser)
        browser.multi_select = True
        browser.selected_directories = {
            "/home/user/first",
            "/home/user/nested/second",
        }
        browser.on_select = selected.append
        browser.window = Window()

        browser.select_folder()

        self.assertEqual(
            selected,
            [[
                "/home/user/first",
                "/home/user/nested/second",
            ]],
        )
        self.assertTrue(browser.window.destroyed)

    def test_folder_size_format_uses_readable_binary_units(self):
        self.assertEqual(_format_remote_size(0), "0 B")
        self.assertEqual(_format_remote_size(1536), "1.50 KiB")
        self.assertEqual(_format_remote_size(2 * 1024 ** 2), "2.00 MiB")


if __name__ == "__main__":
    unittest.main()
