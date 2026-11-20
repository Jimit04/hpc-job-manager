"""Tkinter Submit and Monitor workflows."""

import logging
import os
import re
import queue
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.simpledialog import askstring
import posixpath
import stat

from hpcjm.core.config import ConfigError, load_config, write_default_config
from hpcjm.core.jobscript import render_job_script
from hpcjm.core.jobstore import JobStore
from hpcjm.core.models import JobSpec
from hpcjm.core.paths import ensure_app_data_dirs
from hpcjm.core.retrieval import RetrievalSummary, retrieve_workdir
from hpcjm.core.sftp_ops import (
    download_file,
    list_directory,
    make_directory_tree,
    remote_child_path,
)
from hpcjm.core.slurm import SlurmClient
from hpcjm.core.ssh_client import HPCSSHClient, HostKeyVerificationError
from hpcjm.core.submission import SubmissionError, submit_job
from hpcjm.core.validation import validate_job_spec


LOGGER = logging.getLogger("hpcjm")
TERMINAL_STATES = {
    "COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "OUT_OF_MEMORY",
    "NODE_FAIL", "PREEMPTED", "BOOT_FAIL", "DEADLINE", "UNKNOWN",
}


def run(mode: str) -> None:
    """Initialize local application state and open Submit or Monitor."""
    paths = ensure_app_data_dirs()
    logger = _configure_logging(paths["logs"])
    if not paths["config"].exists():
        write_default_config(paths["config"])
        logger.info("Created starter config at %s", paths["config"])

    try:
        config = load_config(paths["config"])
    except ConfigError as exc:
        _show_config_error(mode, paths["config"], exc.issues, logger)
        return

    config["_paths"] = paths
    store = JobStore(paths["jobs"], paths["scripts"])
    password_provider = None
    connection = HPCSSHClient(
        config["connection"],
        paths["known_hosts"],
        password_provider=password_provider,
    )
    root = tk.Tk()
    root.title("HPC Job Manager - {0}".format(mode.title()))
    root.geometry("1000x820")
    root.minsize(800, 650)
    app = SubmitWindow(root, config, connection, store, paths)
    root.protocol("WM_DELETE_WINDOW", app.close)
    if mode == "monitor":
        app.show_monitor()
    try:
        root.mainloop()
    finally:
        connection.close()
        try:
            root.destroy()
        except tk.TclError:
            pass


def _configure_logging(log_directory: Path) -> logging.Logger:
    from hpcjm.core.logging_setup import configure_logging

    return configure_logging(log_directory)


def _show_config_error(mode, config_path, issues, logger) -> None:
    root = tk.Tk()
    root.title("HPC Job Manager - Configuration required")
    root.geometry("650x420")
    tk.Label(
        root,
        text="Fix these configuration issues before opening the {0} utility:"
             .format(mode),
        font=("Segoe UI", 11, "bold"),
        anchor="w",
    ).pack(fill=tk.X, padx=16, pady=(16, 8))
    text = tk.Text(root, height=12, wrap=tk.WORD)
    text.pack(fill=tk.BOTH, expand=True, padx=16, pady=8)
    text.insert("1.0", "\n".join("- " + issue for issue in issues))
    text.configure(state=tk.DISABLED)
    tk.Label(root, text="Configuration file: {0}".format(config_path)).pack(
        padx=16, pady=6, anchor="w"
    )
    buttons = tk.Frame(root)
    buttons.pack(pady=(4, 16))
    tk.Button(
        buttons,
        text="Open config",
        command=lambda: _open_config(config_path, logger),
    ).pack(side=tk.LEFT, padx=5)
    tk.Button(buttons, text="Close", command=root.destroy).pack(
        side=tk.LEFT, padx=5
    )
    root.mainloop()


def _open_config(config_path: Path, logger: logging.Logger) -> None:
    if not hasattr(os, "startfile"):
        messagebox.showerror(
            "Unsupported platform",
            "Opening the config from the application is supported on Windows.",
        )
        return
    try:
        os.startfile(str(config_path))
    except OSError:
        logger.exception("Could not open config file")
        messagebox.showerror(
            "Could not open config",
            "Open this file manually:\n{0}".format(config_path),
        )


class SubmitWindow:
    """Shared window controller for Submit and Monitor screens."""

    def __init__(self, root, config, connection, store, paths) -> None:
        self.root = root
        self.config = config
        self.connection = connection
        self.store = store
        self.paths = paths
        self.events = queue.Queue()
        self.connection.password_provider = self._request_password
        self.busy = False
        self.current_operation = None
        self.last_records = {}
        self.monitor_timer = None
        self.retrieval_cancel = None
        self.current_retrieval = None

        self._build_menu()
        self.container = ttk.Frame(root, padding=12)
        self.container.pack(fill=tk.BOTH, expand=True)
        self.status_var = tk.StringVar(value="Ready")
        ttk.Label(self.container, textvariable=self.status_var).pack(
            side=tk.BOTTOM, fill=tk.X, pady=(10, 0)
        )
        self.content = ttk.Frame(self.container)
        self.content.pack(fill=tk.BOTH, expand=True)
        self._build_submit()
        self.root.after(100, self._poll_events)

    def _build_menu(self):
        menu = tk.Menu(self.root)
        view_menu = tk.Menu(menu, tearoff=False)
        view_menu.add_command(label="Submit job", command=self.show_submit)
        view_menu.add_command(label="Monitor jobs", command=self.show_monitor)
        menu.add_cascade(label="View", menu=view_menu)
        menu.add_command(label="Open config", command=lambda: _open_config(
            self.paths["config"], LOGGER
        ))
        self.root.configure(menu=menu)

    def _clear_content(self):
        for child in self.content.winfo_children():
            child.destroy()

    def _build_submit(self):
        self._clear_content()
        if self.monitor_timer is not None:
            self.root.after_cancel(self.monitor_timer)
            self.monitor_timer = None
        self.root.title("HPC Job Manager - Submit")
        self.content.columnconfigure(1, weight=1)
        self.content.rowconfigure(15, weight=1)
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
        self.tasks_var = tk.StringVar(value="1")
        self.threads_var = tk.StringVar(value="1")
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
        self.additional_list = self._file_list_row(row, "Additional files")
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
        self.partition_combo.grid(row=row - 1, column=1, sticky="ew", pady=4)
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

        self.log_box = tk.Text(self.content, height=6, state=tk.DISABLED, wrap=tk.WORD)
        self.log_box.grid(
            row=row, column=0, columnspan=3, sticky="nsew", pady=(6, 8)
        )
        row += 1
        buttons = ttk.Frame(self.content)
        buttons.grid(row=row, column=0, columnspan=3, sticky="ew")
        ttk.Button(buttons, text="Test connection", command=self.test_connection).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        ttk.Button(buttons, text="Preview script", command=self.preview_script).pack(
            side=tk.LEFT, padx=6
        )
        self.submit_button = ttk.Button(
            buttons, text="Submit", command=self.submit
        )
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
                "OK" if partition and nodes <= partition["max_nodes"] and cpus <= partition["cores_per_node"]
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
            additional_files=[
                Path(path) for path in self.additional_list.get(0, tk.END)
            ],
            custom_command=self.command_var.get().strip(),
        )

    def preview_script(self):
        try:
            spec = self._collect_spec()
            solver = self.config["solvers"][spec.solver]
            version = solver["versions"][spec.solver_version]
            script = render_job_script(spec, solver, version)
        except (KeyError, ValueError, OSError) as exc:
            messagebox.showerror("Cannot preview script", str(exc), parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Batch script preview")
        dialog.geometry("800x600")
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
            controls, text="Terminate selected", command=self.terminate_selected
        ).pack(side=tk.LEFT, padx=6)
        ttk.Button(
            controls, text="Remove local record", command=self.remove_selected
        ).pack(side=tk.LEFT, padx=6)
        ttk.Button(
            controls, text="Retrieve files", command=self.retrieve_selected
        ).pack(side=tk.LEFT, padx=6)
        ttk.Button(
            controls, text="View Slurm log", command=self.view_slurm_log
        ).pack(side=tk.LEFT, padx=6)
        ttk.Button(
            controls, text="View monitor file", command=self.view_monitor_file
        ).pack(side=tk.LEFT, padx=6)
        self.cancel_retrieval_button = ttk.Button(
            controls,
            text="Cancel retrieval",
            command=self.cancel_retrieval,
            state=tk.DISABLED,
        )
        self.cancel_retrieval_button.pack(side=tk.LEFT, padx=6)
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
        columns = (
            "job_id", "job_name", "state", "solver", "partition",
            "nodes", "elapsed", "submitted", "hpc_workdir", "retrieved",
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
            "elapsed": "Elapsed",
            "submitted": "Submitted",
            "hpc_workdir": "HPC directory",
            "retrieved": "Retrieved",
        }
        widths = {
            "job_id": 80, "job_name": 120, "state": 110, "solver": 100,
            "partition": 110, "nodes": 55, "elapsed": 90, "submitted": 140,
            "hpc_workdir": 240, "retrieved": 70,
        }
        for column in columns:
            self.tree.heading(column, text=headings[column])
            self.tree.column(column, width=widths[column], minwidth=50)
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
                    row.get("elapsed") or "",
                    row.get("submitted_at", ""),
                    row.get("hpc_workdir", ""),
                    "Yes" if row.get("retrieved") else "No",
                ),
            )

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
        options = self._retrieval_options_dialog(
            record,
            retrieval_config.get("include", ["*"]),
            retrieval_config.get("exclude", []),
        )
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

    def view_monitor_file(self):
        job_id = self._selected_job_id()
        if not job_id:
            messagebox.showinfo(
                "Select a job", "Select a job to view its solver monitor file."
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
        self._download_view_file(
            job_id,
            record.hpc_workdir,
            record.monitor_file,
            "monitor",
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

    def _start_worker(self, status, operation, on_success=None):
        if self.busy:
            self.status_var.set("Another operation is still running.")
            return
        self.busy = True
        self.current_operation = operation
        self.current_success_callback = on_success
        self.status_var.set(status)

        def worker():
            try:
                result = operation()
            except Exception as exc:
                self.events.put(("error", exc))
            else:
                self.events.put(("result", result))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "password_prompt":
                    request = event[1]
                    request["password"] = simpledialog.askstring(
                        "HPC password",
                        "Password for {0}@{1}:".format(
                            self.config["connection"]["username"],
                            self.config["connection"]["host"],
                        ),
                        show="*",
                        parent=self.root,
                    )
                    request["event"].set()
                    continue
                if event[0] == "progress":
                    self.status_var.set(event[1])
                    self._append_log(event[1])
                    continue
                if event[0] == "retrieval_progress":
                    progress = event[1]
                    self.retrieval_progress_bar.configure(
                        maximum=max(1, progress.files_total),
                        value=progress.files_done,
                    )
                    self.retrieval_progress_var.set(
                        "{0}/{1} files: {2} ({3:.1f}/{4:.1f} MB)"
                        .format(
                            progress.files_done,
                            progress.files_total,
                            progress.current_file,
                            progress.bytes_done / (1024.0 * 1024.0),
                            progress.bytes_total / (1024.0 * 1024.0),
                        )
                    )
                    continue
                self.busy = False
                if event[0] == "error":
                    self._finish_retrieval_ui()
                    self._handle_error(event[1])
                else:
                    self._finish_retrieval_ui()
                    callback = getattr(self, "current_success_callback", None)
                    self.current_success_callback = None
                    if callback is not None:
                        try:
                            callback(event[1])
                        except Exception as exc:
                            LOGGER.exception("Background result handler failed")
                            self._handle_error(exc)
                    else:
                        self._handle_result(event[1])
        except queue.Empty:
            pass
        self.root.after(100, self._poll_events)

    def _request_password(self):
        request = {"event": threading.Event(), "password": None}
        self.events.put(("password_prompt", request))
        request["event"].wait()
        return request["password"]

    def _handle_error(self, error):
        if isinstance(error, HostKeyVerificationError):
            if error.changed:
                messagebox.showerror(
                    "SSH host key changed",
                    "{0}\n\nExpected: {1}\nPresented: {2}\n\n"
                    "Do not continue until you verify the change with HPC IT."
                    .format(
                        error,
                        error.expected_fingerprint or "unknown",
                        error.fingerprint,
                    ),
                    parent=self.root,
                )
                self.status_var.set("Connection stopped: host key changed.")
                return
            accepted = messagebox.askyesno(
                "Confirm HPC host key",
                "The server presented this new host key:\n\n{0}\n\n"
                "Confirm this fingerprint with HPC IT before trusting it.\n"
                "Trust and retry?".format(error.fingerprint),
                parent=self.root,
            )
            if accepted:
                try:
                    self.connection.trust_host_key(error)
                except Exception as trust_error:
                    messagebox.showerror(
                        "Could not save host key",
                        str(trust_error),
                        parent=self.root,
                    )
                    self.status_var.set("Could not save host key.")
                    return
                operation = self.current_operation
                self._start_worker(
                    "Retrying after host-key confirmation...",
                    operation,
                    getattr(self, "current_success_callback", None),
                )
                return
            self.status_var.set("Connection cancelled; host key not trusted.")
            return

        LOGGER.exception("Background operation failed", exc_info=(
            type(error), error, error.__traceback__
        ))
        self.status_var.set("Operation failed: {0}".format(error))
        details = str(error)
        if isinstance(error, SubmissionError):
            if error.job_id:
                details = (
                    "Slurm accepted job {0}, but a later local step failed.\n\n"
                    .format(error.job_id) + details
                )
            if error.script_path:
                details += "\nTroubleshooting script: {0}".format(
                    error.script_path
                )
        messagebox.showerror("Operation failed", details, parent=self.root)

    def _handle_result(self, result):
        if (
            isinstance(result, tuple) and len(result) == 3
            and isinstance(result[1], dict)
        ):
            self._show_connection_result(result)
            return
        if (
            isinstance(result, tuple) and len(result) == 3
            and isinstance(result[0], list)
        ):
            self._show_monitor_result(result)
            return
        if hasattr(result, "job_id"):
            self.status_var.set("Job {0} submitted.".format(result.job_id))
            self._append_log("Job {0} submitted successfully.".format(result.job_id))
            messagebox.showinfo(
                "Job submitted",
                "Slurm job ID: {0}\n\nThe job is now available in Monitor."
                .format(result.job_id),
                parent=self.root,
            )
            return
        if isinstance(result, Path):
            self.status_var.set("Downloaded {0}".format(result.name))
            if hasattr(os, "startfile"):
                try:
                    os.startfile(str(result))
                except OSError as exc:
                    LOGGER.exception("Could not open downloaded file %s", result)
                    messagebox.showerror(
                        "Could not open downloaded file",
                        "{0}\n\nOpen this downloaded copy manually:\n{1}"
                        .format(exc, result),
                        parent=self.root,
                    )
            else:
                messagebox.showinfo(
                    "File downloaded",
                    "Downloaded file:\n{0}".format(result),
                    parent=self.root,
                )
            return
        if isinstance(result, RetrievalSummary):
            self._handle_retrieval_result(result)
            return
        if isinstance(result, str):
            self.status_var.set("Job {0} cancelled.".format(result))
            self.refresh_monitor()
            return
        self.status_var.set("Operation completed.")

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

    def _show_connection_result(self, result):
        home_entries, checks, partitions = result
        lines = [
            "SSH authentication: PASS",
            "SFTP home directory listing: PASS ({0} entries)".format(
                len(home_entries)
            ),
        ]
        for name in ("sbatch", "squeue", "sinfo"):
            check = checks[name]
            lines.append(
                "{0}: {1}".format(name, "PASS" if check["ok"] else "FAIL")
            )
            if check["stderr"].strip():
                lines.append("  " + check["stderr"].strip())
        cluster_partitions = {name.rstrip("*") for name in partitions}
        missing = [
            partition["name"] for partition in self.config["partitions"]
            if partition["name"] not in cluster_partitions
        ]
        if missing:
            lines.append("Configured partitions absent from sinfo: " +
                         ", ".join(missing))
        self.status_var.set("Connection test completed.")
        messagebox.showinfo(
            "Connection test",
            "\n".join(lines),
            parent=self.root,
        )

    def _show_monitor_result(self, result):
        local_records, live_records, accounting = result
        combined = {}
        for record in local_records:
            row = record.to_dict()
            details = accounting.get(record.job_id)
            if details:
                row.update(details)
                row["state_updated_at"] = datetime.now().isoformat(
                    timespec="seconds"
                )
                try:
                    self.store.save(
                        type(record).from_dict(row)
                    )
                except (OSError, TypeError, ValueError):
                    LOGGER.exception(
                        "Could not update local state for job %s", record.job_id
                    )
            elif record.job_id not in {item["job_id"] for item in live_records}:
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

    def _append_log(self, message):
        if not hasattr(self, "log_box") or not self.log_box.winfo_exists():
            return
        self.log_box.configure(state=tk.NORMAL)
        self.log_box.insert(tk.END, message + "\n")
        self.log_box.see(tk.END)
        self.log_box.configure(state=tk.DISABLED)

    def close(self):
        if self.busy:
            messagebox.showinfo(
                "Operation in progress",
                "Wait for the current HPC operation to finish before closing.",
                parent=self.root,
            )
            return
        self.connection.close()
        self.root.quit()
        self.root.destroy()


class RemoteDirectoryBrowser:
    """Asynchronous SFTP directory picker for the Submit form."""

    def __init__(self, app: SubmitWindow, initial_path: str) -> None:
        self.app = app
        self.window = tk.Toplevel(app.root)
        self.window.title("Browse HPC directories")
        self.window.geometry("620x480")
        self.window.minsize(480, 340)
        self.window.transient(app.root)
        self.window.protocol("WM_DELETE_WINDOW", self.window.destroy)
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(2, weight=1)

        self.path_var = tk.StringVar(value=initial_path)
        path_frame = ttk.Frame(self.window, padding=(10, 10, 10, 4))
        path_frame.grid(row=0, column=0, sticky="ew")
        path_frame.columnconfigure(1, weight=1)
        ttk.Button(path_frame, text="Up", command=self.go_up).grid(
            row=0, column=0, padx=(0, 6)
        )
        self.path_entry = ttk.Entry(path_frame, textvariable=self.path_var)
        self.path_entry.grid(row=0, column=1, sticky="ew")
        self.path_entry.bind("<Return>", lambda _: self.refresh())
        ttk.Button(path_frame, text="Go", command=self.refresh).grid(
            row=0, column=2, padx=(6, 0)
        )

        actions = ttk.Frame(self.window, padding=(10, 4))
        actions.grid(row=1, column=0, sticky="ew")
        ttk.Button(actions, text="Refresh", command=self.refresh).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        ttk.Button(actions, text="New folder", command=self.create_folder).pack(
            side=tk.LEFT
        )
        self.status_var = tk.StringVar(value="Connect to HPC to list directories.")
        ttk.Label(actions, textvariable=self.status_var).pack(
            side=tk.RIGHT, padx=4
        )

        list_frame = ttk.Frame(self.window, padding=(10, 4))
        list_frame.grid(row=2, column=0, sticky="nsew")
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)
        self.directories = tk.Listbox(list_frame, activestyle="dotbox")
        self.directories.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(
            list_frame,
            orient=tk.VERTICAL,
            command=self.directories.yview,
        )
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.directories.configure(yscrollcommand=scrollbar.set)
        self.directories.bind("<Double-Button-1>", self.enter_selected)

        buttons = ttk.Frame(self.window, padding=10)
        buttons.grid(row=3, column=0, sticky="ew")
        ttk.Button(buttons, text="Cancel", command=self.window.destroy).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(
            buttons, text="Select this folder", command=self.select_folder
        ).pack(side=tk.RIGHT)
        self.window.grab_set()
        self.refresh()

    def refresh(self):
        requested_path = self.path_var.get().strip() or "."
        self.status_var.set("Loading remote directories...")
        self.directories.delete(0, tk.END)

        def operation():
            with self.app.connection.open_sftp() as sftp:
                current_path = sftp.normalize(requested_path)
                if not current_path.startswith("/"):
                    raise ValueError(
                        "The SFTP server returned a non-absolute directory path."
                    )
                entries = sftp.listdir_attr(current_path)
            folders = sorted(
                [
                    entry.filename
                    for entry in entries
                    if entry.filename not in (".", "..")
                    and stat.S_ISDIR(entry.st_mode)
                    and not stat.S_ISLNK(entry.st_mode)
                ],
                key=lambda name: name.lower(),
            )
            return current_path, folders

        self.app._start_worker(
            "Browsing HPC directories...",
            operation,
            on_success=self._show_directory,
        )

    def _show_directory(self, result):
        if not self._is_open():
            return
        current_path, folders = result
        self.path_var.set(current_path)
        self.directories.delete(0, tk.END)
        for folder in folders:
            self.directories.insert(tk.END, folder)
        self.status_var.set(
            "{0} folder(s)".format(len(folders))
        )

    def go_up(self):
        current_path = self.path_var.get().strip()
        if current_path and current_path != "/":
            parent = posixpath.dirname(current_path.rstrip("/")) or "/"
            self.path_var.set(parent)
        self.refresh()

    def enter_selected(self, _event=None):
        selection = self.directories.curselection()
        if not selection:
            return
        folder_name = self.directories.get(selection[0])
        self.path_var.set(
            posixpath.join(self.path_var.get().strip(), folder_name)
        )
        self.refresh()

    def create_folder(self):
        folder_name = askstring(
            "Create remote folder",
            "New folder name:",
            parent=self.window,
        )
        if folder_name is None:
            return
        folder_name = folder_name.strip()
        if (
            not folder_name
            or folder_name in (".", "..")
            or "/" in folder_name
            or "\\" in folder_name
            or "\x00" in folder_name
        ):
            messagebox.showerror(
                "Invalid folder name",
                "Enter a single folder name without path separators.",
                parent=self.window,
            )
            return
        current_path = self.path_var.get().strip()
        if not current_path:
            messagebox.showerror(
                "Directory required",
                "Load or enter a remote directory first.",
                parent=self.window,
            )
            return
        target = posixpath.join(current_path, folder_name)
        self.status_var.set("Creating remote folder...")
        self.app._start_worker(
            "Creating HPC folder...",
            lambda: make_directory_tree(self.app.connection, target),
            on_success=self._folder_created,
        )

    def _folder_created(self, _result):
        if self._is_open():
            self.refresh()

    def select_folder(self):
        current_path = self.path_var.get().strip()
        if not current_path or not current_path.startswith("/"):
            messagebox.showerror(
                "Invalid directory",
                "Select an absolute remote directory.",
                parent=self.window,
            )
            return
        self.app.remote_dir_var.set(current_path)
        self.window.destroy()

    def _is_open(self):
        try:
            return bool(self.window.winfo_exists())
        except tk.TclError:
            return False


if __name__ == "__main__":
    run("submit")
