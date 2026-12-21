"""Job monitor view and monitor-specific actions."""

import posixpath
import re
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path, PurePosixPath
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4

from hpcjm.core.retrieval import (
    render_retrieval_patterns,
    retrieve_workdir,
)
from hpcjm.core.sftp_ops import (
    clean_remote_directories,
    download_file,
    inspect_remote_directory,
    remote_child_path,
)
from hpcjm.core.slurm import SlurmClient
from hpcjm.gui.constants import LOGGER, TERMINAL_STATES
from hpcjm.gui.dialogs import (
    MonitorWatchWindow,
    RemoteDirectoryBrowser,
    RemoteFileBrowser,
    SlurmLogWatchWindow,
)
from hpcjm.gui.notifications import notify_job_state


class MonitorWindowMixin:
    """Build the monitor screen and execute monitor actions."""

    def show_monitor(self):
        if self.busy:
            messagebox.showinfo(
                "Operation in progress",
                "Wait for the current HPC operation to finish before changing views.",
                parent=self.root,
            )
            return
        if self.monitor_timer is not None:
            self.root.after_cancel(self.monitor_timer)
            self.monitor_timer = None
        self._clear_content()
        self.root.title("HPC Job Manager - Monitor")
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(3, weight=1)
        heading = ttk.Frame(self.content)
        heading.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        ttk.Label(
            heading, text="Job monitor", font=("Segoe UI", 16, "bold")
        ).pack(side=tk.LEFT)
        ttk.Button(heading, text="Submit job", command=self.show_submit).pack(
            side=tk.RIGHT
        )
        controls = ttk.Frame(self.content)
        controls.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        self.filter_var = tk.StringVar(value="All")
        ttk.Label(controls, text="Show").pack(side=tk.LEFT)
        filter_combo = ttk.Combobox(
            controls,
            textvariable=self.filter_var,
            values=["All", "Active", "Completed"],
            state="readonly",
            width=12,
        )
        filter_combo.pack(side=tk.LEFT, padx=6)
        filter_combo.bind("<<ComboboxSelected>>", lambda _: self._populate_monitor())
        ttk.Button(controls, text="Refresh", command=self.refresh_monitor).pack(
            side=tk.LEFT, padx=6
        )
        ttk.Button(
            controls,
            text="HPC cleanup",
            command=self.clean_selected_directory,
        ).pack(side=tk.LEFT, padx=6)
        progress_frame = ttk.Frame(self.content)
        progress_frame.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        progress_frame.columnconfigure(0, weight=1)
        self.retrieval_progress_var = tk.StringVar(value="No retrieval in progress")
        ttk.Label(
            progress_frame, textvariable=self.retrieval_progress_var
        ).grid(row=0, column=0, sticky="w")
        self.retrieval_progress_bar = ttk.Progressbar(
            progress_frame, mode="determinate", maximum=1, value=0
        )
        self.retrieval_progress_bar.grid(
            row=1, column=0, sticky="ew", pady=(4, 0)
        )
        self.cancel_retrieval_button = ttk.Button(
            progress_frame,
            text="Cancel retrieval",
            command=self.cancel_retrieval,
            state=tk.DISABLED,
        )
        self.cancel_retrieval_button.grid(
            row=0, column=1, rowspan=2, sticky="e", padx=(8, 0)
        )
        columns = (
            "job_id", "job_name", "state", "solver", "partition",
            "nodes", "cpus", "elapsed", "submitted", "hpc_workdir", "retrieved",
            "actions",
        )
        self.tree = ttk.Treeview(
            self.content, columns=columns, show="headings", selectmode="browse"
        )
        headings = {
            "job_id": "Job ID",
            "job_name": "Name",
            "state": "State",
            "solver": "Solver",
            "partition": "Partition",
            "nodes": "Nodes",
            "cpus": "CPUs",
            "elapsed": "Elapsed",
            "submitted": "Submitted",
            "hpc_workdir": "HPC directory",
            "retrieved": "Retrieved",
            "actions": "Actions",
        }
        widths = {
            "job_id": 80, "job_name": 120, "state": 110, "solver": 100,
            "partition": 110, "nodes": 55, "cpus": 70, "elapsed": 90, "submitted": 140,
            "hpc_workdir": 240, "retrieved": 70, "actions": 90,
        }
        for column in columns:
            self.tree.heading(column, text=headings[column])
            self.tree.column(column, width=widths[column], minwidth=50)
        self.action_column = "#{0}".format(len(columns))
        self.tree.bind("<Button-1>", self._on_monitor_tree_click)
        self.tree.bind("<Button-3>", self._on_monitor_tree_context_click)
        scroll = ttk.Scrollbar(
            self.content, orient=tk.VERTICAL, command=self.tree.yview
        )
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=3, column=0, sticky="nsew")
        scroll.grid(row=3, column=1, sticky="ns")
        self.refresh_monitor()
        self._schedule_monitor_refresh()

    def _schedule_monitor_refresh(self):
        if not hasattr(self, "tree") or not self.tree.winfo_exists():
            return
        interval = max(
            10,
            int(self.config["defaults"].get("poll_interval_s", 30)),
        )
        self.monitor_timer = self.root.after(
            interval * 1000, self._auto_refresh_monitor
        )

    def _auto_refresh_monitor(self):
        self.monitor_timer = None
        if hasattr(self, "tree") and self.tree.winfo_exists():
            if not self.busy:
                self.refresh_monitor()
            self._schedule_monitor_refresh()

    def refresh_monitor(self):
        def operation():
            local_records = self.store.load_all()
            live_records = SlurmClient(self.connection).list_jobs()
            live_ids = {row["job_id"] for row in live_records}
            finished_ids = [
                record.job_id for record in local_records
                if record.job_id not in live_ids
            ]
            try:
                accounting = SlurmClient(self.connection).accounting(finished_ids)
            except Exception:
                LOGGER.exception("Could not retrieve Slurm accounting records")
                accounting = {}
            return local_records, live_records, accounting

        self._start_worker("Refreshing job list...", operation)

    def clean_selected_directory(self):
        if self.busy:
            messagebox.showinfo(
                "Operation in progress",
                "Wait for the current HPC operation before opening the directory browser.",
                parent=self.root,
            )
            return
        initial_path = self.config.get("defaults", {}).get("hpc_workdir", "")
        RemoteDirectoryBrowser(
            self,
            initial_path,
            on_select=self._inspect_directories_for_cleanup,
            multi_select=True,
        )

    def _inspect_directories_for_cleanup(self, remote_directories):
        directories = sorted(set(remote_directories))
        if not directories:
            messagebox.showinfo(
                "No folders selected",
                "Check one or more folders before starting cleanup.",
                parent=self.root,
            )
            return
        try:
            for index, directory in enumerate(directories):
                if (
                    not directory.startswith("/")
                    or posixpath.normpath(directory) != directory
                    or directory == "/"
                    or any(
                        _remote_directory_contains(directory, other)
                        for other in directories[index + 1:]
                    )
                ):
                    raise ValueError(
                        "Selected HPC directories must be normalized, "
                        "non-overlapping absolute paths."
                    )
            conflicts = [
                conflict
                for directory in directories
                for conflict in self._active_directory_conflicts(directory)
            ]
        except (OSError, TypeError, ValueError) as exc:
            messagebox.showerror(
                "Could not check HPC directories",
                "The directories were not scanned because their paths or "
                "local job records could not be checked:\n\n{0}".format(exc),
                parent=self.root,
            )
            return
        if conflicts:
            messagebox.showwarning(
                "Directory contains an active job",
                "Cleanup is blocked because a selected directory overlaps "
                "the work directory of an active or unknown-state job:\n\n{0}"
                .format("\n".join(sorted(set(conflicts)))),
                parent=self.root,
            )
            return

        def operation():
            return [
                (
                    directory,
                    inspect_remote_directory(self.connection, directory),
                )
                for directory in directories
            ]

        self._start_worker(
            "Scanning selected HPC directories...",
            operation,
            on_success=lambda snapshot: self._confirm_directory_cleanup(
                snapshot
            ),
        )

    def _active_directory_conflicts(self, remote_directory):
        target = posixpath.normpath(remote_directory)
        conflicts = []
        for record in self.store.load_all():
            row = self.last_records.get(record.job_id, {})
            state = _normalized_state(row.get("state", record.state))
            if state in TERMINAL_STATES and state != "UNKNOWN":
                continue
            workdir = record.hpc_workdir
            if not workdir or not workdir.startswith("/"):
                continue
            normalized_workdir = posixpath.normpath(workdir)
            overlaps = (
                _remote_directory_contains(target, normalized_workdir)
                or _remote_directory_contains(normalized_workdir, target)
            )
            if overlaps:
                conflicts.append(
                    "{0} ({1}): {2}".format(
                        record.job_id, state, normalized_workdir
                    )
                )
        return conflicts

    def _confirm_directory_cleanup(self, directory_snapshots):
        total_files = sum(
            snapshot.file_count for _directory, snapshot in directory_snapshots
        )
        total_bytes = sum(
            snapshot.total_bytes for _directory, snapshot in directory_snapshots
        )
        directory_list = "\n".join(
            directory for directory, _snapshot in directory_snapshots
        )
        size = _format_byte_size(total_bytes)
        message = (
            "This will permanently delete all files and subfolders in "
            "{0} selected directory(ies):\n\n"
            "{1}\n\n"
            "Files to remove: {2}\n"
            "Data size: {3}\n\n"
            "Every selected directory will also be deleted. "
            "This cannot be undone."
            .format(len(directory_snapshots), directory_list, total_files, size)
        )
        if not messagebox.askyesno(
            "Confirm HPC directory cleanup", message, parent=self.root
        ):
            self.status_var.set("HPC directory cleanup cancelled.")
            return

        def operation():
            for directory, _snapshot in directory_snapshots:
                conflicts = self._active_directory_conflicts(directory)
                if conflicts:
                    raise RuntimeError(
                        "Cleanup was stopped because a selected directory "
                        "now overlaps an active or unknown-state job: {0}"
                        .format("; ".join(conflicts))
                    )
            return clean_remote_directories(
                self.connection, directory_snapshots
            )

        def on_success(result):
            self.status_var.set(
                "Cleaned {0} HPC directory(ies).".format(len(result))
            )
            removed_files = sum(snapshot.file_count for snapshot in result)
            removed_bytes = sum(snapshot.total_bytes for snapshot in result)
            messagebox.showinfo(
                "HPC directory cleaned",
                "Removed {0} file(s), totaling {1}, from {2} directory(ies)."
                .format(
                    removed_files,
                    _format_byte_size(removed_bytes),
                    len(result),
                ),
                parent=self.root,
            )

        self._start_worker(
            "Cleaning selected HPC directories...",
            operation,
            on_success=on_success,
        )

    def _populate_monitor(self):
        if not hasattr(self, "tree"):
            return
        for item in self.tree.get_children():
            self.tree.delete(item)
        filter_name = self.filter_var.get()
        for job_id, row in sorted(
            self.last_records.items(),
            key=lambda item: item[1].get("submitted_at", ""),
            reverse=True,
        ):
            active = row.get("state", "UNKNOWN").split()[0] not in TERMINAL_STATES
            if filter_name == "Active" and not active:
                continue
            if filter_name == "Completed" and active:
                continue
            self.tree.insert(
                "",
                tk.END,
                iid=job_id,
                values=(
                    job_id,
                    row.get("job_name", ""),
                    row.get("state", "UNKNOWN"),
                    row.get("solver", "-"),
                    row.get("partition", ""),
                    row.get("nodes", ""),
                    _cpu_count(row),
                    row.get("elapsed") or "",
                    row.get("submitted_at", ""),
                    row.get("hpc_workdir", ""),
                    "Yes" if row.get("retrieved") else "No",
                    "Actions...",
                ),
            )

    def _on_monitor_tree_click(self, event):
        if (
            self.tree.identify_region(event.x, event.y) == "cell"
            and self.tree.identify_column(event.x) == self.action_column
        ):
            job_id = self.tree.identify_row(event.y)
            if job_id:
                self._show_job_action_menu(job_id, event.x_root, event.y_root)
                return "break"

    def _on_monitor_tree_context_click(self, event):
        job_id = self.tree.identify_row(event.y)
        if job_id:
            self._show_job_action_menu(job_id, event.x_root, event.y_root)
            return "break"

    def _show_job_action_menu(self, job_id, x, y):
        self.tree.selection_set(job_id)
        actions = self._job_actions(job_id)
        menu = tk.Menu(self.tree, tearoff=False)
        if actions:
            for label, callback in actions:
                menu.add_command(
                    label=label,
                    command=lambda action=callback, selected_id=job_id: (
                        self._invoke_job_action(selected_id, action)
                    ),
                )
        else:
            menu.add_command(label="No actions available", state=tk.DISABLED)
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _invoke_job_action(self, job_id, callback):
        if self.tree.exists(job_id):
            self.tree.selection_set(job_id)
            callback()

    def _job_actions(self, job_id):
        row = self.last_records.get(job_id, {})
        record = self.store.load(job_id)
        state = _normalized_state(row.get("state", "UNKNOWN"))
        active = state not in TERMINAL_STATES
        has_workdir = bool(
            row.get("hpc_workdir")
            or (record is not None and record.hpc_workdir)
        )
        actions = []
        if active:
            actions.append(("Cancel job", self.terminate_selected))
        if has_workdir:
            actions.extend([
                ("View Slurm log", self.view_slurm_log),
                ("Watch Slurm log", self.watch_slurm_log),
                ("Watch other file", self.watch_other_file),
            ])
        if record is not None and record.monitor_file:
            actions.append(("Watch monitor file", self.watch_monitor_file))
        if not active and record is not None:
            actions.append(("Retrieve files", self.retrieve_selected))
        if record is not None:
            actions.extend([
                ("Clone / resubmit", self.clone_selected),
                ("Remove local record", self.remove_selected),
            ])
        return actions

    def terminate_selected(self):
        job_id = self._selected_job_id()
        if not job_id:
            messagebox.showinfo("Select a job", "Select an active job first.")
            return
        row = self.last_records.get(job_id, {})
        if row.get("state", "").split()[0] in TERMINAL_STATES:
            messagebox.showinfo("Job is not active", "This job is already finished.")
            return
        if not messagebox.askyesno(
            "Terminate job",
            "Cancel job {0} ({1})?".format(job_id, row.get("job_name", "")),
            parent=self.root,
        ):
            return

        def operation():
            SlurmClient(self.connection).cancel(job_id)
            return job_id

        self._start_worker("Cancelling job {0}...".format(job_id), operation)

    def retrieve_selected(self):
        job_id = self._selected_job_id()
        if not job_id:
            messagebox.showinfo("Select a job", "Select a finished job first.")
            return
        row = self.last_records.get(job_id, {})
        state = row.get("state", "").split()
        if not state or state[0] not in TERMINAL_STATES:
            messagebox.showinfo(
                "Job is not finished",
                "Files can be retrieved after the job reaches a terminal state.",
                parent=self.root,
            )
            return
        record = self.store.load(job_id)
        if record is None:
            messagebox.showinfo(
                "External job",
                "This job has no local record, so there is no configured "
                "destination or solver file filter.",
                parent=self.root,
            )
            return
        solver = self.config["solvers"].get(record.solver, {})
        retrieval_config = solver.get("retrieve", {})
        try:
            include = render_retrieval_patterns(
                retrieval_config.get("include", ["*"]),
                record.main_input_file,
            )
            exclude = render_retrieval_patterns(
                retrieval_config.get("exclude", []),
                record.main_input_file,
            )
        except (TypeError, ValueError) as exc:
            messagebox.showerror(
                "Invalid retrieval pattern",
                str(exc),
                parent=self.root,
            )
            return
        options = self._retrieval_options_dialog(record, include, exclude)
        if options is None:
            return
        self._start_retrieval(job_id, options)

    def view_slurm_log(self):
        job_id = self._selected_job_id()
        if not job_id:
            messagebox.showinfo("Select a job", "Select a job to view its Slurm log.")
            return
        row = self.last_records.get(job_id, {})
        record = self.store.load(job_id)
        workdir = row.get("hpc_workdir") or (
            record.hpc_workdir if record is not None else ""
        )
        if not workdir:
            messagebox.showerror(
                "Unknown HPC directory",
                "This job has no known HPC working directory.",
                parent=self.root,
            )
            return
        remote_name = (
            record.slurm_out if record is not None and record.slurm_out
            else "slurm-{0}.out".format(job_id)
        )
        self._download_view_file(
            job_id, workdir, remote_name, "slurm"
        )

    def watch_slurm_log(self):
        job_id = self._selected_job_id()
        if not job_id:
            messagebox.showinfo(
                "Select a job", "Select a job to watch its Slurm output."
            )
            return
        row = self.last_records.get(job_id, {})
        record = self.store.load(job_id)
        workdir = row.get("hpc_workdir") or (
            record.hpc_workdir if record is not None else ""
        )
        if not workdir:
            messagebox.showerror(
                "Unknown HPC directory",
                "This job has no known HPC working directory.",
                parent=self.root,
            )
            return
        remote_name = (
            record.slurm_out if record is not None and record.slurm_out
            else "slurm-{0}.out".format(job_id)
        )
        try:
            remote_path = remote_child_path(workdir, remote_name)
        except ValueError as exc:
            messagebox.showerror(
                "Invalid remote file path", str(exc), parent=self.root
            )
            return
        viewer = SlurmLogWatchWindow(
            self,
            job_id,
            remote_path,
            remote_name,
            on_close=self._remove_log_watch_window,
        )
        self.log_watch_windows.append(viewer)

    def _remove_log_watch_window(self, viewer):
        if viewer in self.log_watch_windows:
            self.log_watch_windows.remove(viewer)

    def clone_selected(self):
        job_id = self._selected_job_id()
        if not job_id:
            messagebox.showinfo(
                "Select a job", "Select a locally recorded job to clone."
            )
            return
        record = self.store.load(job_id)
        if record is None:
            messagebox.showinfo(
                "External job",
                "Only jobs with a local record can be cloned.",
                parent=self.root,
            )
            return
        if record.solver not in self.config["solvers"]:
            messagebox.showerror(
                "Solver unavailable",
                "The solver '{0}' from this job is not in the current config."
                .format(record.solver),
                parent=self.root,
            )
            return

        self.show_submit()
        if not hasattr(self, "input_list"):
            return
        self.local_dir_var.set(record.local_workdir)
        input_source = record.input_source or "local"
        self.input_source_var.set(input_source)
        self.remote_dir_var.set(
            record.hpc_workdir if input_source == "hpc" else ""
        )
        self.solver_var.set(record.solver)
        self.version_var.set(record.solver_version)
        self.partition_var.set(record.partition)
        self.nodes_var.set(str(record.nodes))
        self.tasks_var.set(str(record.tasks_per_node))
        self.threads_var.set(str(record.threads))
        self.additional_solver_arguments_var.set(
            record.additional_solver_arguments
        )
        self.command_text.delete("1.0", tk.END)
        if record.solver == "command":
            self.command_text.insert("1.0", record.command)

        local_paths = {}
        missing_paths = []
        if input_source == "hpc":
            self.hpc_input_files = list(record.input_files)
            self.hpc_input_root = record.hpc_workdir.rstrip("/") or "/"
        else:
            for relative_path in record.input_files:
                relative = PurePosixPath(relative_path)
                if (
                    relative.is_absolute()
                    or not relative.parts
                    or "\\" in relative_path
                    or "\x00" in relative_path
                    or any(":" in part for part in relative.parts)
                    or any(part in ("", ".", "..") for part in relative.parts)
                ):
                    missing_paths.append(relative_path)
                    continue
                local_path = Path(record.local_workdir).joinpath(*relative.parts)
                local_paths[relative_path] = local_path
                self.local_input_files.append(str(local_path))
                if not local_path.is_file():
                    missing_paths.append(str(local_path))
        self._update_file_values()
        self._update_submit_review()
        if input_source == "hpc":
            self.main_file_var.set(record.main_input_file)
        elif record.main_input_file in local_paths:
            self.main_file_var.set(record.main_input_file)

        suffix = "_clone_" + uuid4().hex[:6]
        self.job_name_var.set(record.job_name[:64 - len(suffix)] + suffix)
        self._job_name_touched = True
        self.status_var.set(
            "Cloned job settings. Review inputs and submit when ready."
        )
        message = "The submission form is filled with this job's settings. "
        if input_source == "hpc":
            message += (
                "The existing HPC files and work directory will be reused. "
                "Review outputs carefully before submitting."
            )
        else:
            message += (
                "The HPC directory is blank so submission creates a separate "
                "job-named directory. Review the inputs before submitting."
            )
        if missing_paths:
            message += "\n\nMissing or unsafe local input paths:\n" + "\n".join(
                missing_paths
            )
        messagebox.showinfo("Clone job", message, parent=self.root)

    def watch_monitor_file(self):
        job_id = self._selected_job_id()
        if not job_id:
            messagebox.showinfo(
                "Select a job", "Select a job to watch its solver monitor file."
            )
            return
        record = self.store.load(job_id)
        if record is None or not record.monitor_file:
            messagebox.showinfo(
                "Monitor file unavailable",
                "This job has no local monitor-file path configured.",
                parent=self.root,
            )
            return
        try:
            remote_path = remote_child_path(
                record.hpc_workdir, record.monitor_file
            )
        except ValueError as exc:
            messagebox.showerror(
                "Invalid remote file path", str(exc), parent=self.root
            )
            return
        MonitorWatchWindow(
            self,
            job_id,
            remote_path,
            record.monitor_file,
        )

    def watch_other_file(self):
        job_id = self._selected_job_id()
        if not job_id:
            messagebox.showinfo(
                "Select a job", "Select a job before browsing HPC files.",
                parent=self.root,
            )
            return
        row = self.last_records.get(job_id, {})
        record = self.store.load(job_id)
        workdir = row.get("hpc_workdir") or (
            record.hpc_workdir if record is not None else ""
        )
        if not workdir:
            messagebox.showerror(
                "Unknown HPC directory",
                "This job has no known HPC working directory.",
                parent=self.root,
            )
            return
        if self.busy:
            messagebox.showinfo(
                "Operation in progress",
                "Wait for the current HPC operation before browsing files.",
                parent=self.root,
            )
            return
        RemoteFileBrowser(
            self,
            workdir,
            lambda files, root: self._watch_other_file_selected(
                job_id, files, root
            ),
            single_select=True,
        )

    def _watch_other_file_selected(self, job_id, files, root_path):
        if len(files) != 1:
            messagebox.showerror(
                "Select one file",
                "Choose exactly one file to watch.",
                parent=self.root,
            )
            return
        relative_path = files[0]
        try:
            remote_path = remote_child_path(root_path, relative_path)
        except ValueError as exc:
            messagebox.showerror(
                "Invalid remote file path", str(exc), parent=self.root
            )
            return
        MonitorWatchWindow(
            self,
            job_id,
            remote_path,
            relative_path,
        )

    def _download_view_file(self, job_id, workdir, remote_name, label):
        try:
            remote_path = remote_child_path(workdir, remote_name)
        except ValueError as exc:
            messagebox.showerror(
                "Invalid remote file path", str(exc), parent=self.root
            )
            return
        safe_job_id = re.sub(r"[^A-Za-z0-9_.-]", "_", job_id)
        local_path = self.paths["temp"] / (
            "{0}_{1}_{2}".format(safe_job_id, label, Path(remote_name).name)
        )

        def operation():
            download_file(self.connection, remote_path, local_path)
            return local_path

        self._start_worker("Downloading {0}...".format(label), operation)

    def _retrieval_options_dialog(self, record, include, exclude):
        dialog = tk.Toplevel(self.root)
        dialog.title("Retrieve job files")
        dialog.transient(self.root)
        dialog.resizable(True, False)
        dialog.columnconfigure(1, weight=1)
        result = {}

        ttk.Label(dialog, text="Local destination").grid(
            row=0, column=0, sticky="w", padx=12, pady=8
        )
        destination_var = tk.StringVar(value=record.local_workdir)
        ttk.Entry(dialog, textvariable=destination_var, width=55).grid(
            row=0, column=1, sticky="ew", padx=8, pady=8
        )

        def choose_destination():
            initial = destination_var.get()
            if not Path(initial).is_dir():
                initial = str(Path.home())
            selected = filedialog.askdirectory(
                initialdir=initial, parent=dialog
            )
            if selected:
                destination_var.set(selected)

        ttk.Button(
            dialog, text="Browse", command=choose_destination
        ).grid(row=0, column=2, padx=(0, 12), pady=8)
        ttk.Label(dialog, text="Include patterns").grid(
            row=1, column=0, sticky="w", padx=12, pady=8
        )
        include_var = tk.StringVar(value=", ".join(include))
        ttk.Entry(dialog, textvariable=include_var).grid(
            row=1, column=1, columnspan=2, sticky="ew", padx=8, pady=8
        )
        ttk.Label(dialog, text="Exclude patterns").grid(
            row=2, column=0, sticky="w", padx=12, pady=8
        )
        exclude_var = tk.StringVar(value=", ".join(exclude))
        ttk.Entry(dialog, textvariable=exclude_var).grid(
            row=2, column=1, columnspan=2, sticky="ew", padx=8, pady=8
        )
        ttk.Label(dialog, text="Overwrite policy").grid(
            row=3, column=0, sticky="w", padx=12, pady=8
        )
        policy_var = tk.StringVar(value="Skip unchanged")
        policy_values = {
            "Skip unchanged": "skip_unchanged",
            "Overwrite all": "overwrite_all",
            "Skip existing": "skip_existing",
        }
        ttk.Combobox(
            dialog,
            textvariable=policy_var,
            values=list(policy_values),
            state="readonly",
        ).grid(row=3, column=1, sticky="ew", padx=8, pady=8)
        ttk.Label(
            dialog,
            text="Patterns match relative paths or file names. "
                 "Remote symlinks are skipped.",
        ).grid(row=4, column=0, columnspan=3, sticky="w", padx=12, pady=4)

        def accept():
            destination = destination_var.get().strip()
            patterns = [
                value.strip()
                for value in include_var.get().split(",")
                if value.strip()
            ]
            excluded = [
                value.strip()
                for value in exclude_var.get().split(",")
                if value.strip()
            ]
            if not destination:
                messagebox.showerror(
                    "Destination required",
                    "Choose a local destination directory.",
                    parent=dialog,
                )
                return
            if not patterns:
                messagebox.showerror(
                    "Include pattern required",
                    "At least one include pattern is required.",
                    parent=dialog,
                )
                return
            result.update({
                "destination": Path(destination),
                "include": patterns,
                "exclude": excluded,
                "overwrite_policy": policy_values[policy_var.get()],
            })
            dialog.destroy()

        buttons = ttk.Frame(dialog)
        buttons.grid(row=5, column=0, columnspan=3, sticky="e", padx=12, pady=12)
        ttk.Button(buttons, text="Cancel", command=dialog.destroy).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(buttons, text="Download", command=accept).pack(side=tk.RIGHT)
        dialog.grab_set()
        self.root.wait_window(dialog)
        return result or None

    def _start_retrieval(self, job_id, options, only_files=None):
        if self.busy:
            self.status_var.set("Another operation is still running.")
            return
        record = self.store.load(job_id)
        if record is None:
            messagebox.showerror(
                "Job record missing", "The local job record no longer exists."
            )
            return
        self.retrieval_cancel = threading.Event()
        self.current_retrieval = {
            "job_id": job_id,
            "options": options,
            "only_files": only_files,
        }
        self.cancel_retrieval_button.configure(state=tk.NORMAL)
        self.retrieval_progress_bar.configure(maximum=1, value=0)
        self.retrieval_progress_var.set("Preparing remote file list...")

        def operation():
            return retrieve_workdir(
                self.connection,
                record.hpc_workdir,
                options["destination"],
                include_patterns=options["include"],
                exclude_patterns=options["exclude"],
                overwrite_policy=options["overwrite_policy"],
                cancel_event=self.retrieval_cancel,
                only_files=only_files,
                progress=lambda progress: self.events.put(
                    ("retrieval_progress", progress)
                ),
            )

        self._start_worker("Retrieving job files...", operation)

    def cancel_retrieval(self):
        if self.retrieval_cancel is not None:
            self.retrieval_cancel.set()
            self.retrieval_progress_var.set("Cancellation requested...")

    def remove_selected(self):
        job_id = self._selected_job_id()
        if not job_id:
            messagebox.showinfo("Select a job", "Select a job record first.")
            return
        if not self.store.load(job_id):
            messagebox.showinfo(
                "External job", "External jobs do not have a local record to remove."
            )
            return
        if messagebox.askyesno(
            "Remove local record",
            "Remove job {0} from the local list? HPC files will not be changed."
            .format(job_id),
            parent=self.root,
        ):
            self.store.remove(job_id)
            self.last_records.pop(job_id, None)
            self._populate_monitor()

    def _selected_job_id(self):
        if not hasattr(self, "tree"):
            return None
        selected = self.tree.selection()
        return selected[0] if selected else None

    def _handle_retrieval_result(self, summary):
        retrieval = self.current_retrieval
        self.current_retrieval = None
        if retrieval is None:
            return
        job_id = retrieval["job_id"]
        details = (
            "Downloaded: {0}\nSkipped: {1}\nFailed: {2}\n"
            "Data downloaded: {3:.2f} MB".format(
                summary.downloaded,
                summary.skipped,
                len(summary.failed),
                summary.bytes_downloaded / (1024.0 * 1024.0),
            )
        )
        if summary.cancelled:
            details += "\n\nRetrieval was cancelled."
        if summary.failed:
            details += "\n\nFailed files:\n" + "\n".join(summary.failed)
        if not summary.cancelled and not summary.failed:
            record = self.store.load(job_id)
            if record is not None:
                record.retrieved = True
                record.retrieved_at = datetime.now().isoformat(timespec="seconds")
                try:
                    self.store.save(record)
                except OSError as exc:
                    LOGGER.exception("Could not save retrieved state for job %s", job_id)
                    details += "\n\nFiles downloaded, but the job record could not "
                    details += "be updated: {0}".format(exc)
                else:
                    if job_id in self.last_records:
                        self.last_records[job_id]["retrieved"] = True
                    self._populate_monitor()
        if summary.failed:
            messagebox.showwarning(
                "Retrieval partially completed", details, parent=self.root
            )
            if messagebox.askyesno(
                "Retry failed files",
                "Retry the {0} failed file(s)?".format(len(summary.failed)),
                parent=self.root,
            ):
                self._start_retrieval(
                    job_id,
                    retrieval["options"],
                    only_files=set(summary.failed),
                )
                return
        elif summary.cancelled:
            messagebox.showinfo("Retrieval cancelled", details, parent=self.root)
        else:
            messagebox.showinfo("Retrieval complete", details, parent=self.root)
        self.status_var.set(
            "Retrieval cancelled." if summary.cancelled
            else "Retrieval completed with failures." if summary.failed
            else "Files retrieved."
        )

    def _finish_retrieval_ui(self):
        if self.retrieval_cancel is not None:
            self.retrieval_cancel = None
            if hasattr(self, "cancel_retrieval_button"):
                self.cancel_retrieval_button.configure(state=tk.DISABLED)

    def _show_monitor_result(self, result):
        local_records, live_records, accounting = result
        combined = {}
        live_by_id = {job["job_id"]: job for job in live_records}
        for record in local_records:
            row = record.to_dict()
            details = accounting.get(record.job_id)
            live = live_by_id.get(record.job_id)
            previous_state = _normalized_state(record.state)
            state_changed = False
            if details:
                row.update(details)
                state_changed = (
                    _normalized_state(row.get("state", ""))
                    != previous_state
                )
            elif live is not None:
                row["state"] = live["state"]
                row["elapsed"] = live.get("elapsed", row.get("elapsed"))
                state_changed = (
                    _normalized_state(row.get("state", ""))
                    != previous_state
                )
            if details or state_changed:
                if state_changed:
                    row["state_updated_at"] = datetime.now().isoformat(
                        timespec="seconds"
                    )
                try:
                    updated_record = type(record).from_dict(row)
                    self.store.save(updated_record)
                except (OSError, TypeError, ValueError):
                    LOGGER.exception(
                        "Could not update local state for job %s", record.job_id
                    )
                else:
                    if state_changed:
                        self._notify_job_state(
                            updated_record.job_name,
                            updated_record.job_id,
                            previous_state,
                            _normalized_state(updated_record.state),
                        )
            elif record.job_id not in live_by_id:
                row["state"] = "UNKNOWN"
            combined[record.job_id] = row
        for job in live_records:
            existing = combined.get(job["job_id"], {})
            combined[job["job_id"]] = dict(existing, **job)
        self.last_records = combined
        self._populate_monitor()
        self.status_var.set(
            "Updated {0} job(s) at {1}".format(
                len(combined), datetime.now().strftime("%H:%M:%S")
            )
        )

    def _notify_job_state(self, job_name, job_id, old_state, new_state):
        if not self.config.get("defaults", {}).get("notifications", True):
            return
        if getattr(self, "_notification_failure_reported", False):
            return
        try:
            notify_job_state(job_name, job_id, old_state, new_state)
        except Exception as exc:
            LOGGER.exception(
                "Could not display a desktop notification for job %s", job_id
            )
            self._notification_failure_reported = True
            messagebox.showwarning(
                "Desktop notifications unavailable",
                "Job status changed, but a desktop notification could not be "
                "displayed. Check the application log for details.\n\n{0}"
                .format(exc),
                parent=self.root,
            )


def _format_byte_size(value):
    mebibytes = value / (1024.0 * 1024.0)
    if mebibytes >= 1024:
        return "{0:.2f} GiB ({1:,} bytes)".format(
            mebibytes / 1024.0, value
        )
    return "{0:.2f} MiB ({1:,} bytes)".format(mebibytes, value)


def _remote_directory_contains(parent, child):
    return (
        parent == child
        or parent == "/"
        or child.startswith(parent.rstrip("/") + "/")
    )


def _cpu_count(row):
    cpus = str(row.get("cpus") or "").strip()
    if cpus:
        return cpus
    try:
        nodes = int(row.get("nodes") or 0)
        tasks = int(row.get("tasks_per_node") or 0)
        threads = int(row.get("threads") or 0)
        if nodes > 0 and tasks > 0 and threads > 0:
            return str(nodes * tasks * threads)
    except (TypeError, ValueError):
        pass
    return ""


def _normalized_state(value):
    return str(value or "UNKNOWN").split()[0].rstrip("+").upper()
