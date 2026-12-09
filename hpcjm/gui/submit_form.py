"""Submit form view and its form-specific interactions."""

import posixpath
import tkinter as tk
from dataclasses import replace
from pathlib import Path, PurePosixPath
from tkinter import filedialog, messagebox, ttk

from hpcjm.core.jobscript import render_job_script
from hpcjm.core.models import JobSpec
from hpcjm.core.sftp_ops import get_remote_home_directory, remote_child_path
from hpcjm.core.slurm import SlurmClient
from hpcjm.core.submission import submit_job
from hpcjm.core.validation import validate_job_spec, remote_relative_path
from hpcjm.gui.dialogs import RemoteDirectoryBrowser, RemoteFileBrowser


class SubmitFormMixin:
    """Build and manage the submission form on the application controller."""

    def _build_submit(self):
        self._clear_content()
        if self.monitor_timer is not None:
            self.root.after_cancel(self.monitor_timer)
            self.monitor_timer = None
        self.root.title("HPC Job Manager - Submit")
        for row in range(20):
            self.content.rowconfigure(row, weight=0)
        for column in range(4):
            self.content.columnconfigure(column, weight=0)
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(5, weight=1)

        self.local_dir_var = tk.StringVar(
            value=self.config["defaults"].get("local_workdir", "")
        )
        self.remote_dir_var = tk.StringVar(
            value=self.config["defaults"].get("hpc_workdir", "")
        )
        self.solver_var = tk.StringVar()
        self.version_var = tk.StringVar()
        self.partition_var = tk.StringVar()
        self.job_name_var = tk.StringVar()
        self.nodes_var = tk.StringVar(value="1")
        self.tasks_var = tk.StringVar(value="8")
        self.threads_var = tk.StringVar(value="8")
        self.main_file_var = tk.StringVar()
        self.input_source_var = tk.StringVar(value="local")
        self.summary_var = tk.StringVar()
        self.submit_review_var = tk.StringVar()
        self.source_hint_var = tk.StringVar()
        self.local_input_files = []
        self.hpc_input_files = []
        self.hpc_input_root = ""
        self.main_inputs = {"local": "", "hpc": ""}
        self._last_input_source = "local"
        self._job_name_touched = False
        self._updating_job_name = False

        self.local_dir_var.trace_add("write", self._local_workdir_changed)
        self.remote_dir_var.trace_add("write", self._update_submit_review)
        self.solver_var.trace_add("write", self._solver_changed)
        self.input_source_var.trace_add("write", self._input_source_changed)
        self.main_file_var.trace_add("write", self._main_input_changed)
        self.job_name_var.trace_add("write", self._job_name_edited)
        self.job_name_var.trace_add("write", self._update_submit_review)
        self.solver_var.trace_add("write", self._update_submit_review)
        self.version_var.trace_add("write", self._update_submit_review)
        self.nodes_var.trace_add("write", self._update_summary)
        self.tasks_var.trace_add("write", self._update_summary)
        self.threads_var.trace_add("write", self._update_summary)
        self.partition_var.trace_add("write", self._update_summary)

        heading = ttk.Frame(self.content)
        heading.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        heading.columnconfigure(0, weight=1)
        ttk.Label(
            heading, text="Submit a Slurm job", font=("Segoe UI", 16, "bold")
        ).grid(row=0, column=0, sticky="w")
        ttk.Button(
            heading, text="Monitor jobs", command=self.show_monitor
        ).grid(row=0, column=1, sticky="e")

        workdirs = ttk.LabelFrame(
            self.content, text="Working directories", padding=8
        )
        workdirs.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        workdirs.columnconfigure(1, weight=1)
        self._entry_row(
            workdirs, 0, "Local work directory", self.local_dir_var,
            self._browse_local_dir,
        )
        self._entry_row(
            workdirs, 1, "HPC work directory", self.remote_dir_var,
            self._browse_remote_dir,
        )
        ttk.Label(
            workdirs,
            text="Leave HPC directory blank to create a job-named folder "
                 "when using local inputs.",
            foreground="#555555",
        ).grid(row=2, column=1, sticky="w", pady=(0, 2))

        inputs = ttk.LabelFrame(self.content, text="Input files", padding=8)
        inputs.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        inputs.columnconfigure(1, weight=1)
        inputs.columnconfigure(3, weight=1)
        solver_keys = list(self.config["solvers"].keys())
        ttk.Label(inputs, text="Solver").grid(
            row=0, column=0, sticky="w", padx=(0, 6), pady=4
        )
        self.solver_combo = ttk.Combobox(
            inputs,
            textvariable=self.solver_var,
            values=solver_keys,
            state="readonly",
        )
        self.solver_combo.grid(row=0, column=1, sticky="ew", pady=4)
        ttk.Label(inputs, text="Version").grid(
            row=0, column=2, sticky="w", padx=(12, 6), pady=4
        )
        self.version_combo = ttk.Combobox(
            inputs, textvariable=self.version_var, state="readonly"
        )
        self.version_combo.grid(row=0, column=3, sticky="ew", pady=4)
        if solver_keys:
            self.solver_var.set(solver_keys[0])

        source_frame = ttk.Frame(inputs)
        source_frame.grid(row=1, column=0, columnspan=4, sticky="w", pady=4)
        ttk.Label(source_frame, text="Select files from:").pack(side=tk.LEFT)
        ttk.Radiobutton(
            source_frame,
            text="Local",
            variable=self.input_source_var,
            value="local",
        ).pack(side=tk.LEFT, padx=(8, 4))
        ttk.Radiobutton(
            source_frame,
            text="HPC",
            variable=self.input_source_var,
            value="hpc",
        ).pack(side=tk.LEFT, padx=4)
        ttk.Label(
            inputs, textvariable=self.source_hint_var, foreground="#555555"
        ).grid(row=2, column=0, columnspan=4, sticky="w", pady=(0, 4))
        self.input_list = self._file_list_row(inputs, 3, "Files")

        ttk.Label(inputs, text="Main input").grid(
            row=4, column=0, sticky="w", padx=(0, 6), pady=4
        )
        self.main_combo = ttk.Combobox(
            inputs, textvariable=self.main_file_var, state="readonly"
        )
        self.main_combo.grid(row=4, column=1, sticky="ew", pady=4)
        ttk.Label(inputs, text="Job name").grid(
            row=4, column=2, sticky="w", padx=(12, 6), pady=4
        )
        ttk.Entry(inputs, textvariable=self.job_name_var).grid(
            row=4, column=3, sticky="ew", pady=4
        )
        self._input_source_changed()

        resources = ttk.LabelFrame(
            self.content, text="Solver command and resources", padding=8
        )
        resources.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        resources.columnconfigure(1, weight=1)
        resources.columnconfigure(3, weight=1)
        ttk.Label(resources, text="Slurm partition").grid(
            row=0, column=0, sticky="w", padx=(0, 6), pady=4
        )
        partition_values = [
            item["name"] for item in self.config["partitions"]
        ]
        self.partition_combo = ttk.Combobox(
            resources,
            textvariable=self.partition_var,
            values=partition_values,
            state="readonly",
        )
        self.partition_combo.grid(row=0, column=1, sticky="ew", pady=4)
        if partition_values:
            self.partition_var.set(partition_values[0])
        ttk.Label(resources, text="Nodes").grid(
            row=0, column=2, sticky="w", padx=(12, 6), pady=4
        )
        ttk.Entry(resources, textvariable=self.nodes_var, width=8).grid(
            row=0, column=3, sticky="w", pady=4
        )
        ttk.Label(resources, text="Tasks per node").grid(
            row=1, column=0, sticky="w", padx=(0, 6), pady=4
        )
        ttk.Entry(resources, textvariable=self.tasks_var, width=8).grid(
            row=1, column=1, sticky="w", pady=4
        )
        ttk.Label(resources, text="Threads per task").grid(
            row=1, column=2, sticky="w", padx=(12, 6), pady=4
        )
        ttk.Entry(resources, textvariable=self.threads_var, width=8).grid(
            row=1, column=3, sticky="w", pady=4
        )

        self.custom_command_frame = ttk.Frame(resources)
        self.custom_command_frame.grid(
            row=2, column=0, columnspan=4, sticky="ew", pady=(6, 2)
        )
        self.custom_command_frame.columnconfigure(1, weight=1)
        ttk.Label(
            self.custom_command_frame, text="Custom command"
        ).grid(row=0, column=0, sticky="nw", padx=(0, 6))
        self.command_text = tk.Text(
            self.custom_command_frame, height=4, wrap=tk.WORD
        )
        self.command_text.grid(row=0, column=1, sticky="ew")
        ttk.Label(
            self.custom_command_frame,
            text="Use multiple lines for shell commands or setup steps.",
            foreground="#555555",
        ).grid(row=1, column=1, sticky="w", pady=(2, 0))

        self.additional_solver_arguments_var = tk.StringVar()
        self.additional_solver_arguments_frame = ttk.Frame(resources)
        self.additional_solver_arguments_frame.grid(
            row=3, column=0, columnspan=4, sticky="ew", pady=(6, 2)
        )
        self.additional_solver_arguments_frame.columnconfigure(1, weight=1)
        ttk.Label(
            self.additional_solver_arguments_frame,
            text="Additional solver arguments",
        ).grid(row=0, column=0, sticky="w", padx=(0, 6))
        ttk.Entry(
            self.additional_solver_arguments_frame,
            textvariable=self.additional_solver_arguments_var,
        ).grid(row=0, column=1, sticky="ew")
        ttk.Label(
            self.additional_solver_arguments_frame,
            text="Optional arguments appended to the configured solver command.",
            foreground="#555555",
        ).grid(row=1, column=1, sticky="w", pady=(2, 0))

        summary = ttk.Frame(self.content)
        summary.grid(row=4, column=0, sticky="ew", pady=(0, 4))
        ttk.Label(
            summary, textvariable=self.submit_review_var, wraplength=900
        ).pack(anchor="w")
        ttk.Label(
            summary, textvariable=self.summary_var, foreground="#245b2a"
        ).pack(anchor="w", pady=(3, 0))

        self.log_box = tk.Text(
            self.content, height=3, state=tk.DISABLED, wrap=tk.WORD
        )
        self.log_box.grid(row=5, column=0, sticky="nsew", pady=(2, 6))
        buttons = ttk.Frame(self.content)
        buttons.grid(row=6, column=0, sticky="ew")
        ttk.Button(
            buttons, text="Test connection", command=self.test_connection
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            buttons, text="Preview script", command=self.preview_script
        ).pack(side=tk.LEFT, padx=6)
        self.submit_button = ttk.Button(buttons, text="Submit", command=self.submit)
        self.submit_button.pack(side=tk.RIGHT, padx=6)
        self._solver_changed()
        self._update_file_values()
        self._update_summary()
        self._update_submit_review()

    def _entry_row(self, parent, row, label, variable, browse=None):
        ttk.Label(parent, text=label).grid(
            row=row, column=0, sticky="w", padx=(0, 6), pady=4
        )
        ttk.Entry(parent, textvariable=variable).grid(
            row=row, column=1, sticky="ew", pady=4
        )
        if browse:
            ttk.Button(parent, text="Browse", command=browse).grid(
                row=row, column=2, padx=(6, 0), pady=4
            )

    def _file_list_row(self, parent, row, label):
        ttk.Label(parent, text=label).grid(
            row=row, column=0, sticky="nw", padx=(0, 6), pady=4
        )
        frame = ttk.Frame(parent)
        frame.grid(row=row, column=1, columnspan=3, sticky="ew", pady=4)
        frame.columnconfigure(0, weight=1)
        listing = tk.Listbox(frame, height=4, selectmode=tk.EXTENDED)
        listing.grid(row=0, column=0, rowspan=2, sticky="nsew")
        self.add_files_button = ttk.Button(
            frame, text="Add files", command=self._browse_input_files
        )
        self.add_files_button.grid(row=0, column=1, padx=5, pady=2)
        ttk.Button(
            frame, text="Remove", command=self._remove_input_files
        ).grid(row=1, column=1, padx=5, pady=2)
        return listing

    def _browse_local_dir(self):
        selected = filedialog.askdirectory(
            initialdir=self.local_dir_var.get() or str(Path.home())
        )
        if selected:
            self.local_dir_var.set(selected)

    def _browse_remote_dir(self):
        if self.busy:
            messagebox.showinfo(
                "Operation in progress",
                "Wait for the current HPC operation before browsing.",
                parent=self.root,
            )
            return
        initial_path = self.remote_dir_var.get().strip()
        if not initial_path:
            initial_path = self.config["defaults"].get("hpc_workdir", "").strip()
        RemoteDirectoryBrowser(self, initial_path)

    def _browse_input_files(self):
        if self.input_source_var.get() == "hpc":
            workdir = self.remote_dir_var.get().strip()
            if not workdir or not workdir.startswith("/"):
                messagebox.showinfo(
                    "HPC work directory required",
                    "Choose an absolute HPC work directory before browsing "
                    "for HPC input files.",
                    parent=self.root,
                )
                return
            RemoteFileBrowser(
                self, workdir, self._hpc_files_selected
            )
            return

        local_dir = self.local_dir_var.get().strip() or str(Path.home())
        solver = self.config["solvers"].get(self.solver_var.get(), {})
        extensions = solver.get("input_extensions", [])
        if extensions:
            filetypes = [
                ("Solver inputs", " ".join("*" + ext for ext in extensions)),
                ("All files", "*.*"),
            ]
        else:
            filetypes = [("All files", "*.*")]
        paths = filedialog.askopenfilenames(
            initialdir=local_dir,
            filetypes=filetypes,
        )
        for path in paths:
            if path not in self.local_input_files:
                self.local_input_files.append(path)
        self._update_file_values()

    def _hpc_files_selected(self, paths, root_path):
        root_path = posixpath.normpath(root_path)
        if self.hpc_input_files and self.hpc_input_root != root_path:
            if not messagebox.askyesno(
                "Replace HPC file selection",
                "The HPC work directory changed. Replace the previous HPC "
                "file selection?",
                parent=self.root,
            ):
                return
            self.hpc_input_files = []
            self.main_inputs["hpc"] = ""
        self.hpc_input_root = root_path
        for path in paths:
            if path not in self.hpc_input_files:
                self.hpc_input_files.append(path)
        self._update_file_values()

    def _remove_input_files(self):
        selected_indices = list(self.input_list.curselection())
        active_files = (
            self.local_input_files
            if self.input_source_var.get() == "local"
            else self.hpc_input_files
        )
        for index in reversed(selected_indices):
            del active_files[index]
        self._update_file_values()

    def _local_workdir_changed(self, *_):
        self._update_file_values()
        self._update_submit_review()

    def _input_source_changed(self, *_):
        source = self.input_source_var.get()
        previous_source = getattr(self, "_last_input_source", source)
        if source != previous_source:
            self.main_inputs[previous_source] = self.main_file_var.get()
            self._last_input_source = source
        if not hasattr(self, "source_hint_var"):
            return
        if source == "local":
            self.source_hint_var.set(
                "Local files are shown relative to the local work directory "
                "and uploaded when you submit."
            )
            if self.add_files_button is not None:
                self.add_files_button.configure(text="Add local files")
        else:
            self.source_hint_var.set(
                "Choose existing files under the HPC work directory. They "
                "are used in place and are not uploaded."
            )
            if self.add_files_button is not None:
                self.add_files_button.configure(text="Browse HPC files")
        self._update_file_values()

    def _display_input_paths(self):
        if self.input_source_var.get() == "local":
            local_workdir = self.local_dir_var.get().strip() or "."
            return [
                remote_relative_path(Path(path), Path(local_workdir))
                for path in self.local_input_files
            ]
        return list(self.hpc_input_files)

    def _update_file_values(self):
        if not hasattr(self, "input_list") or not self.input_list.winfo_exists():
            return
        displayed_paths = self._display_input_paths()
        self.input_list.delete(0, tk.END)
        for path in displayed_paths:
            self.input_list.insert(tk.END, path)
        self.main_combo.configure(values=displayed_paths)
        source = self.input_source_var.get()
        main_input = self.main_inputs.get(source, "")
        if main_input not in displayed_paths:
            main_input = displayed_paths[0] if displayed_paths else ""
        if self.main_file_var.get() != main_input:
            self.main_file_var.set(main_input)
        self.main_inputs[source] = main_input
        self._update_submit_review()

    def _solver_changed(self, *_):
        solver = self.config["solvers"].get(self.solver_var.get(), {})
        versions = list(solver.get("versions", {}).keys())
        if hasattr(self, "version_combo") and self.version_combo.winfo_exists():
            self.version_combo.configure(values=versions)
            if self.version_var.get() not in versions:
                self.version_var.set(versions[0] if versions else "")
        if (
            hasattr(self, "custom_command_frame")
            and self.custom_command_frame.winfo_exists()
        ):
            if self.solver_var.get() == "command":
                self.custom_command_frame.grid()
                self.additional_solver_arguments_frame.grid_remove()
            else:
                self.custom_command_frame.grid_remove()
                self.additional_solver_arguments_frame.grid()
        self._update_summary()
        self._update_submit_review()

    def _main_input_changed(self, *_):
        if hasattr(self, "input_source_var"):
            source = self.input_source_var.get()
            self.main_inputs[source] = self.main_file_var.get()
        if not self._job_name_touched and self.main_file_var.get():
            self._updating_job_name = True
            self.job_name_var.set(
                PurePosixPath(self.main_file_var.get()).stem
            )
            self._updating_job_name = False

    def _job_name_edited(self, *_):
        if not self._updating_job_name:
            self._job_name_touched = True

    def _update_summary(self, *_):
        if not hasattr(self, "summary_var"):
            return
        try:
            nodes = int(self.nodes_var.get())
            tasks = int(self.tasks_var.get())
            threads = int(self.threads_var.get())
            cpus = tasks * threads
            partition = next(
                (
                    item for item in self.config["partitions"]
                    if item["name"] == self.partition_var.get()
                ),
                None,
            )
            valid = (
                partition
                and nodes <= partition["max_nodes"]
                and cpus <= partition["cores_per_node"]
            )
            status = "OK" if valid else "Exceeds configured cores/node"
            self.summary_var.set(
                "Total tasks = {0}, total CPUs = {1}, cores/node check: {2}"
                .format(nodes * tasks, nodes * cpus, status)
            )
        except (ValueError, KeyError):
            self.summary_var.set("Enter valid positive resource counts.")

    def _update_submit_review(self, *_):
        if not hasattr(self, "submit_review_var"):
            return
        job_name = self.job_name_var.get().strip() or "(enter a job name)"
        solver = self.solver_var.get() or "(choose a solver)"
        version = self.version_var.get()
        solver_display = "{0} {1}".format(solver, version).strip()
        source = self.input_source_var.get()
        files = (
            self.local_input_files if source == "local"
            else self.hpc_input_files
        )
        destination = self.remote_dir_var.get().strip()
        if not destination:
            destination = "Create '{0}' under HPC home".format(job_name)
        main_input = self.main_file_var.get() or "(none)"
        warning = ""
        if source == "hpc" and self.hpc_input_files:
            current_root = posixpath.normpath(destination)
            if current_root != self.hpc_input_root:
                warning = " | Reselect HPC files after changing work directory"
        self.submit_review_var.set(
            "Job: {0} | Solver: {1} | Source: {2} | Files: {3} | "
            "Main: {4}\nHPC destination: {5}{6}".format(
                job_name,
                solver_display,
                source.upper(),
                len(files),
                main_input,
                destination,
                warning,
            )
        )

    def _collect_spec(self):
        local_workdir = self.local_dir_var.get().strip()
        if not local_workdir:
            raise ValueError("Choose a local work directory.")
        try:
            nodes = int(self.nodes_var.get())
            tasks = int(self.tasks_var.get())
            threads = int(self.threads_var.get())
        except ValueError:
            raise ValueError("Nodes, tasks, and threads must be whole numbers.")

        source = self.input_source_var.get()
        displayed_paths = self._display_input_paths()
        selected_main = self.main_file_var.get()
        if source == "local":
            local_paths = dict(zip(displayed_paths, self.local_input_files))
            input_files = [Path(path) for path in self.local_input_files]
            main_input_file = (
                Path(local_paths[selected_main]) if selected_main in local_paths
                else None
            )
        else:
            input_files = [
                PurePosixPath(path) for path in self.hpc_input_files
            ]
            main_input_file = (
                PurePosixPath(selected_main) if selected_main else None
            )
        return JobSpec(
            job_name=self.job_name_var.get().strip(),
            solver=self.solver_var.get(),
            solver_version=self.version_var.get(),
            partition=self.partition_var.get(),
            nodes=nodes,
            tasks_per_node=tasks,
            threads=threads,
            local_workdir=Path(local_workdir),
            hpc_workdir=self.remote_dir_var.get().strip(),
            input_files=input_files,
            main_input_file=main_input_file,
            custom_command=self.command_text.get("1.0", "end-1c").strip(),
            additional_solver_arguments=(
                self.additional_solver_arguments_var.get().strip()
                if self.solver_var.get() != "command"
                else ""
            ),
            input_source=source,
        )

    def _hpc_input_root_error(self, spec):
        if spec.input_source != "hpc" or not spec.input_files:
            return None
        if posixpath.normpath(spec.hpc_workdir) != self.hpc_input_root:
            return (
                "The HPC work directory changed after selecting files. "
                "Browse and select the HPC input files again."
            )
        return None

    def preview_script(self):
        try:
            spec = self._collect_spec()
        except (KeyError, ValueError, OSError) as exc:
            messagebox.showerror("Cannot preview script", str(exc), parent=self.root)
            return
        root_error = self._hpc_input_root_error(spec)
        if root_error:
            messagebox.showerror("HPC input selection changed", root_error, parent=self.root)
            return
        validation = validate_job_spec(spec, self.config)
        if validation.errors:
            messagebox.showerror(
                "Cannot preview script",
                "\n".join("- " + error for error in validation.errors),
                parent=self.root,
            )
            return

        if not spec.hpc_workdir:
            def operation():
                self.connection.connect()
                home = get_remote_home_directory(self.connection)
                preview_spec = replace(
                    spec,
                    hpc_workdir=remote_child_path(home, spec.job_name),
                )
                return self._render_script_preview(preview_spec)

            self._start_worker(
                "Resolving the HPC home directory for preview...",
                operation,
                on_success=self._show_script_preview,
            )
            return
        try:
            script = self._render_script_preview(spec)
        except (KeyError, ValueError, OSError) as exc:
            messagebox.showerror("Cannot preview script", str(exc), parent=self.root)
            return
        self._show_script_preview(script)

    def _render_script_preview(self, spec):
        solver = self.config["solvers"][spec.solver]
        version = solver["versions"][spec.solver_version]
        return render_job_script(spec, solver, version)

    def _show_script_preview(self, script):
        dialog = tk.Toplevel(self.root)
        dialog.title("Batch script preview")
        text = tk.Text(dialog, wrap=tk.NONE)
        text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        text.insert("1.0", script)
        text.configure(state=tk.DISABLED)

    def test_connection(self):
        def operation():
            self.connection.connect()
            with self.connection.open_sftp() as sftp:
                home_entries = sftp.listdir(".")
            checks = SlurmClient(self.connection).test_commands()
            partitions = []
            if checks["sinfo"]["ok"]:
                partitions = [
                    item.strip().rstrip("*")
                    for item in checks["sinfo"]["stdout"].splitlines()
                    if item.strip()
                ]
            return home_entries, checks, partitions

        self._start_worker("Testing connection...", operation)

    def submit(self):
        try:
            spec = self._collect_spec()
        except ValueError as exc:
            messagebox.showerror("Invalid submission", str(exc), parent=self.root)
            return
        root_error = self._hpc_input_root_error(spec)
        if root_error:
            messagebox.showerror(
                "HPC input selection changed", root_error, parent=self.root
            )
            return
        result = validate_job_spec(spec, self.config)
        if result.errors:
            messagebox.showerror(
                "Please fix submission errors",
                "\n".join("- " + issue for issue in result.errors),
                parent=self.root,
            )
            return
        warnings = list(result.warnings)
        if not spec.hpc_workdir:
            warnings.append(
                "The HPC work directory is blank. A new directory named "
                "'{0}' will be created under your HPC home directory."
                .format(spec.job_name)
            )
        if spec.input_source == "hpc":
            warnings.append(
                "Selected HPC input files will be used in place and will not "
                "be uploaded."
            )
        elif spec.hpc_workdir:
            warnings.append(
                "Input files and the batch script may replace files with "
                "matching names in the HPC work directory."
            )
        if not messagebox.askyesno(
            "Confirm submission",
            "Continue with this submission?\n\n" + "\n".join(
                "- " + warning for warning in warnings
            ),
            parent=self.root,
        ):
            return

        def operation():
            return submit_job(
                spec,
                self.config,
                self.connection,
                self.store,
                progress=lambda message: self.events.put(("progress", message)),
            )

        self._start_worker("Submitting job...", operation)

    def show_submit(self):
        if self.busy:
            messagebox.showinfo(
                "Operation in progress",
                "Wait for the current HPC operation before changing views.",
                parent=self.root,
            )
            return
        self._build_submit()
