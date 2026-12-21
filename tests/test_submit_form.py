"""Tests for submit-form input path handling."""

import tempfile
import unittest
from pathlib import Path, PurePosixPath

from hpcjm.gui.dialogs import RemoteFileBrowser
from hpcjm.gui.submit_form import SubmitFormMixin


class Value:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


class CommandText:
    def __init__(self, value=""):
        self.value = value

    def get(self, _start, _end):
        return self.value


class SelectionList:
    def curselection(self):
        return (0,)


class StatusValue:
    def set(self, _value):
        pass


class Window:
    def destroy(self):
        pass


class SubmitFormTests(unittest.TestCase):
    def _form(self, local_dir):
        form = SubmitFormMixin()
        form.local_dir_var = Value(str(local_dir))
        form.remote_dir_var = Value("/home/user/case")
        form.solver_var = Value("python")
        form.version_var = Value("3.11")
        form.partition_var = Value("standard")
        form.job_name_var = Value("case")
        form.nodes_var = Value("1")
        form.tasks_var = Value("8")
        form.threads_var = Value("2")
        form.additional_solver_arguments_var = Value("")
        form.command_text = CommandText()
        form.main_file_var = Value("")
        form.input_source_var = Value("local")
        form.local_input_files = []
        form.hpc_input_files = []
        return form

    def test_local_input_spec_uses_full_paths_but_displays_relative_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            local_dir = Path(directory)
            input_file = local_dir / "nested" / "case.inp"
            input_file.parent.mkdir()
            input_file.write_text("model")
            form = self._form(local_dir)
            form.local_input_files = [str(input_file)]
            form.main_file_var = Value("nested/case.inp")

            spec = form._collect_spec()

            self.assertEqual(spec.input_source, "local")
            self.assertEqual(spec.input_files, [input_file])
            self.assertEqual(spec.main_input_file, input_file)
            self.assertEqual(form._display_input_paths(), ["nested/case.inp"])

    def test_hpc_input_spec_keeps_paths_relative_and_uses_them_in_place(self):
        with tempfile.TemporaryDirectory() as directory:
            form = self._form(Path(directory))
            form.input_source_var = Value("hpc")
            form.hpc_input_files = ["inputs/case.inp", "materials/alloy.inc"]
            form.main_file_var = Value("inputs/case.inp")

            spec = form._collect_spec()

            self.assertEqual(spec.input_source, "hpc")
            self.assertEqual(
                spec.input_files,
                [
                    PurePosixPath("inputs/case.inp"),
                    PurePosixPath("materials/alloy.inc"),
                ],
            )
            self.assertEqual(
                spec.main_input_file, PurePosixPath("inputs/case.inp")
            )
            self.assertEqual(
                form._display_input_paths(),
                ["inputs/case.inp", "materials/alloy.inc"],
            )

    def test_multiline_custom_command_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            form = self._form(Path(directory))
            form.command_text = CommandText("module load solver\nrun model.inp")

            self.assertEqual(
                form._collect_spec().custom_command,
                "module load solver\nrun model.inp",
            )

    def test_additional_solver_arguments_are_collected_for_configured_solver(self):
        with tempfile.TemporaryDirectory() as directory:
            form = self._form(Path(directory))
            form.additional_solver_arguments_var = Value("-core in -screen")

            self.assertEqual(
                form._collect_spec().additional_solver_arguments,
                "-core in -screen",
            )

            form.solver_var = Value("command")
            self.assertEqual(
                form._collect_spec().additional_solver_arguments, ""
            )

    def test_hpc_picker_done_adds_highlighted_file(self):
        selected = []
        browser = RemoteFileBrowser.__new__(RemoteFileBrowser)
        browser.root_path = "/home/user/case"
        browser.current_path = "/home/user/case/inputs"
        browser.single_select = False
        browser.entries = [("case.inp", False)]
        browser.selected_files = []
        browser.file_list = SelectionList()
        browser.status_var = StatusValue()
        browser.on_select = lambda paths, root: selected.append((paths, root))
        browser.window = Window()

        browser._finish()

        self.assertEqual(
            selected,
            [(["inputs/case.inp"], "/home/user/case")],
        )

    def test_single_file_picker_selects_file_inside_job_workdir(self):
        selected = []
        browser = RemoteFileBrowser.__new__(RemoteFileBrowser)
        browser.root_path = "/home/user/job"
        browser.current_path = "/home/user/job/output"
        browser.single_select = True
        browser.entries = [("solver.log", False)]
        browser.file_list = SelectionList()
        browser.status_var = StatusValue()
        browser.on_select = lambda paths, root: selected.append((paths, root))
        browser.window = Window()

        browser._finish()

        self.assertEqual(
            selected,
            [(["output/solver.log"], "/home/user/job")],
        )


if __name__ == "__main__":
    unittest.main()
