"""Submit form view and its form-specific interactions."""

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from hpcjm.core.jobscript import render_job_script
from hpcjm.core.models import JobSpec
from hpcjm.core.slurm import SlurmClient
from hpcjm.core.submission import submit_job
from hpcjm.core.validation import validate_job_spec
from hpcjm.gui.dialogs import RemoteDirectoryBrowser


class SubmitFormMixin:
    """Build and manage the submission form on the application controller."""

    def _build_submit(self):
        self._clear_content()
        if self.monitor_timer is not None:
            self.root.after_cancel(self.monitor_timer)
            self.monitor_timer = None
        self.root.title("HPC Job Manager - Submit")
        self.content.columnconfigure(1, weight=1)
        self.content.rowconfigure(14, weight=1)
        ttk.Label(
            self.content,
            text="Submit a Slurm job",
            font=("Segoe UI", 16, "bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 12))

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
        self.command_var = tk.StringVar()
        self.main_file_var = tk.StringVar()
        self.local_dir_var.trace_add("write", self._update_local_dir_hint)
        self.solver_var.trace_add("write", self._solver_changed)
        self.main_file_var.trace_add("write", self._main_input_changed)
        self.job_name_var.trace_add("write", self._job_name_edited)
        self._job_name_touched = False
        self._updating_job_name = False

        row = 1
        row = self._entry_row(
            row, "Local work directory", self.local_dir_var,
            self._browse_local_dir,
        )
        row = self._entry_row(
            row, "HPC work directory", self.remote_dir_var,
            self._browse_remote_dir,
        )

        ttk.Label(self.content, text="Solver").grid(
            row=row, column=0, sticky="w", pady=4
        )
        solver_keys = list(self.config["solvers"].keys())
        self.solver_combo = ttk.Combobox(
            self.content, textvariable=self.solver_var, values=solver_keys,
            state="readonly",
        )
        self.solver_combo.grid(row=row, column=1, sticky="ew", pady=4)
        if solver_keys:
            self.solver_var.set(solver_keys[0])
        row += 1

        ttk.Label(self.content, text="Solver version").grid(
            row=row, column=0, sticky="w", pady=4
        )
        self.version_combo = ttk.Combobox(
            self.content, textvariable=self.version_var, state="readonly"
        )
        self.version_combo.grid(row=row, column=1, sticky="ew", pady=4)
        row += 1

        self.input_list = self._file_list_row(row, "Input files")
        row += 1
        ttk.Label(self.content, text="Main input").grid(
            row=row, column=0, sticky="w", pady=4
        )
        self.main_combo = ttk.Combobox(
            self.content, textvariable=self.main_file_var, state="readonly"
        )
        self.main_combo.grid(row=row, column=1, sticky="ew", pady=4)
        row += 1
        row = self._entry_row(row, "Job name", self.job_name_var)
        ttk.Label(self.content, text="Slurm partition").grid(
            row=row, column=0, sticky="w", pady=4
        )
        partition_values = [item["name"] for item in self.config["partitions"]]
        self.partition_combo = ttk.Combobox(
            self.content,
            textvariable=self.partition_var,
            values=partition_values,
            state="readonly",
        )
        self.partition_combo.grid(row=row, column=1, sticky="ew", pady=4)
        if partition_values:
            self.partition_var.set(partition_values[0])
        row += 1
        row = self._entry_row(row, "Nodes", self.nodes_var)
        row = self._entry_row(row, "Tasks per node", self.tasks_var)
        row = self._entry_row(row, "Threads per task", self.threads_var)
        self.command_row = row
        row = self._entry_row(row, "Custom command", self.command_var)
        self.command_label = self.content.grid_slaves(row=row - 1, column=0)[0]
        self.command_entry = self.content.grid_slaves(row=row - 1, column=1)[0]

        self.summary_var = tk.StringVar()
        ttk.Label(
            self.content, textvariable=self.summary_var, foreground="#245b2a"
        ).grid(row=row, column=0, columnspan=3, sticky="w", pady=6)
        row += 1
        self.nodes_var.trace_add("write", self._update_summary)
        self.tasks_var.trace_add("write", self._update_summary)
        self.threads_var.trace_add("write", self._update_summary)
        self.partition_var.trace_add("write", self._update_summary)

        self.log_box = tk.Text(
            self.content, height=6, state=tk.DISABLED, wrap=tk.WORD
        )
        self.log_box.grid(
            row=row, column=0, columnspan=3, sticky="nsew", pady=(6, 8)
        )
        row += 1
        buttons = ttk.Frame(self.content)
        buttons.grid(row=row, column=0, columnspan=3, sticky="ew")
        ttk.Button(
            buttons, text="Test connection", command=self.test_connection
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            buttons, text="Preview script", command=self.preview_script
        ).pack(side=tk.LEFT, padx=6)
        self.submit_button = ttk.Button(buttons, text="Submit", command=self.submit)
        self.submit_button.pack(side=tk.RIGHT, padx=6)
        ttk.Button(
            buttons, text="Monitor jobs", command=self.show_monitor
        ).pack(side=tk.RIGHT, padx=6)
        self._solver_changed()
        self._update_summary()

    def _entry_row(self, row, label, variable, browse=None):
        ttk.Label(self.content, text=label).grid(
            row=row, column=0, sticky="w", pady=4
        )
        entry = ttk.Entry(self.content, textvariable=variable)
        entry.grid(row=row, column=1, sticky="ew", pady=4)
        if browse:
            ttk.Button(
                self.content, text="Browse", command=browse
            ).grid(row=row, column=2, padx=(6, 0), pady=4)
        return row + 1

    def _file_list_row(self, row, label):
        ttk.Label(self.content, text=label).grid(
            row=row, column=0, sticky="nw", pady=4
        )
        frame = ttk.Frame(self.content)
        frame.grid(row=row, column=1, columnspan=2, sticky="ew", pady=4)
        frame.columnconfigure(0, weight=1)
        listing = tk.Listbox(frame, height=3, selectmode=tk.EXTENDED)
        listing.grid(row=0, column=0, rowspan=2, sticky="nsew")
        ttk.Button(
            frame, text="Add", command=lambda: self._add_files(listing, label)
        ).grid(row=0, column=1, padx=5, pady=2)
        ttk.Button(
            frame, text="Remove", command=lambda: self._remove_files(listing)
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

    def _update_local_dir_hint(self, *_):
        if hasattr(self, "main_combo"):
            self._update_file_values()

    def _add_files(self, listing, group):
        local_dir = self.local_dir_var.get() or str(Path.home())
        solver = self.config["solvers"].get(self.solver_var.get(), {})
        extensions = solver.get("input_extensions", [])
        if group == "Input files" and extensions:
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
        current = set(listing.get(0, tk.END))
        for path in paths:
            if path not in current:
                listing.insert(tk.END, path)
                current.add(path)
        self._update_file_values()

    def _remove_files(self, listing):
        for index in reversed(listing.curselection()):
            listing.delete(index)
        self._update_file_values()

    def _update_file_values(self):
        if not hasattr(self, "input_list"):
            return
        values = list(self.input_list.get(0, tk.END))
        self.main_combo.configure(values=values)
        if self.main_file_var.get() not in values:
            self.main_file_var.set(values[0] if values else "")

    def _solver_changed(self, *_):
        if not hasattr(self, "version_combo") or not self.version_combo.winfo_exists():
            return
        solver = self.config["solvers"].get(self.solver_var.get(), {})
        versions = list(solver.get("versions", {}).keys())
        self.version_combo.configure(values=versions)
        if self.version_var.get() not in versions:
            self.version_var.set(versions[0] if versions else "")
        if hasattr(self, "command_entry"):
            is_command = self.solver_var.get() == "command"
            if is_command:
                self.command_label.grid()
                self.command_entry.grid()
            else:
                self.command_label.grid_remove()
                self.command_entry.grid_remove()
        self._update_summary()

    def _main_input_changed(self, *_):
        if not self._job_name_touched and self.main_file_var.get():
            self._updating_job_name = True
            self.job_name_var.set(Path(self.main_file_var.get()).stem)
            self._updating_job_name = False

    def _job_name_edited(self, *_):
        if not self._updating_job_name:
            self._job_name_touched = True

    def _update_summary(self, *_):
        try:
            nodes = int(self.nodes_var.get())
            tasks = int(self.tasks_var.get())
            threads = int(self.threads_var.get())
            cpus = tasks * threads
            partition = next(
                (p for p in self.config["partitions"]
                 if p["name"] == self.partition_var.get()),
                None,
            )
            status = (
                "OK" if partition and nodes <= partition["max_nodes"]
                and cpus <= partition["cores_per_node"]
                else "Exceeds configured cores/node"
            )
            self.summary_var.set(
                "Total tasks = {0}, total CPUs = {1}, cores/node check: {2}"
                .format(nodes * tasks, nodes * cpus, status)
            )
        except (ValueError, KeyError):
            self.summary_var.set("Enter valid positive resource counts.")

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
            input_files=[
                Path(path) for path in self.input_list.get(0, tk.END)
            ],
            main_input_file=(
                Path(self.main_file_var.get()) if self.main_file_var.get() else None
            ),
            custom_command=self.command_var.get().strip(),
        )

    def preview_script(self):
        try:
            spec = self._collect_spec()
            if not spec.hpc_workdir:
                raise ValueError(
                    "The HPC work directory is blank. On submission, the app "
                    "will create <HPC home>/<job name>. Enter or browse a "
                    "directory to preview its exact batch-script path."
                )
            solver = self.config["solvers"][spec.solver]
            version = solver["versions"][spec.solver_version]
            script = render_job_script(spec, solver, version)
        except (KeyError, ValueError, OSError) as exc:
            messagebox.showerror("Cannot preview script", str(exc), parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Batch script preview")
        # dialog.geometry("800x600")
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
        warnings.append(
            "Files with matching names in the HPC work directory may be "
            "overwritten. Review the selected remote folder before continuing."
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
                "Wait for the current HPC operation to finish before changing views.",
                parent=self.root,
            )
            return
        self._build_submit()
