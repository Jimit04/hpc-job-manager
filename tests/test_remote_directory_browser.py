"""Tests for selecting HPC directories from the SFTP browser."""

import unittest

from hpcjm.gui.dialogs import RemoteDirectoryBrowser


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
        browser.path_var = Value("/home/user/cleanup")
        browser.on_select = selected.append
        browser.window = Window()

        browser.select_folder()

        self.assertEqual(selected, ["/home/user/cleanup"])
        self.assertTrue(browser.window.destroyed)


if __name__ == "__main__":
    unittest.main()
