"""Tkinter application controller for Submit and Monitor workflows."""

import logging
import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

from hpcjm.core.config import ConfigError, load_config, write_default_config
from hpcjm.core.jobstore import JobStore
from hpcjm.core.models import JobRecord
from hpcjm.core.paths import ensure_app_data_dirs
from hpcjm.core.retrieval import RetrievalSummary
from hpcjm.core.ssh_client import HPCSSHClient, HostKeyVerificationError
from hpcjm.core.submission import SubmissionError
from hpcjm.core.terminal import build_ssh_terminal_command, launch_ssh_terminal
from hpcjm.gui.constants import LOGGER, MONITOR_WATCH_INTERVAL_MS
from hpcjm.gui.dialogs import MonitorWatchWindow
from hpcjm.gui.monitor_window import MonitorWindowMixin
from hpcjm.gui.submit_form import SubmitFormMixin


__all__ = [
    "MONITOR_WATCH_INTERVAL_MS",
    "MonitorWatchWindow",
    "SubmitWindow",
    "run",
]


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
    connection = HPCSSHClient(
        config["connection"],
        paths["known_hosts"],
        password_provider=None,
    )
    root = tk.Tk()
    root.title("HPC Job Manager - {0}".format(mode.title()))
    # root.geometry("1000x820")
    # root.minsize(800, 650)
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


class SubmitWindow(SubmitFormMixin, MonitorWindowMixin):
    """Shared application controller composed with feature-specific views."""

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
        self.current_success_callback = None
        self.current_error_callback = None
        self.last_records = {}
        self.monitor_timer = None
        self.retrieval_cancel = None
        self.current_retrieval = None
        self.log_watch_windows = []
        self._notification_failure_reported = False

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
        tools_menu = tk.Menu(menu, tearoff=False)
        tools_menu.add_command(
            label="Open HPC terminal", command=self.open_hpc_terminal
        )
        menu.add_cascade(label="Tools", menu=tools_menu)
        menu.add_command(
            label="Open config",
            command=lambda: _open_config(self.paths["config"], LOGGER),
        )
        self.root.configure(menu=menu)

    def open_hpc_terminal(self):
        if self.busy:
            messagebox.showinfo(
                "Operation in progress",
                "Wait for the current HPC operation before opening a terminal.",
                parent=self.root,
            )
            return
        try:
            command = build_ssh_terminal_command(
                self.config["connection"], self.paths["known_hosts"]
            )
        except (FileNotFoundError, KeyError, TypeError, ValueError, OSError) as exc:
            messagebox.showerror(
                "Could not open HPC terminal", str(exc), parent=self.root
            )
            return

        def operation():
            self.connection.connect()
            return launch_ssh_terminal(command)

        self._start_worker(
            "Verifying HPC connection and opening terminal...",
            operation,
            on_success=lambda _process: self.status_var.set(
                "HPC terminal opened in a separate console."
            ),
        )

    def _clear_content(self):
        for child in self.content.winfo_children():
            child.destroy()

    def _start_worker(self, status, operation, on_success=None, on_error=None):
        if self.busy:
            self.status_var.set("Another operation is still running.")
            return
        self.busy = True
        self.current_operation = operation
        self.current_success_callback = on_success
        self.current_error_callback = on_error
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
                    error = event[1]
                    error_callback = self.current_error_callback
                    if isinstance(error, HostKeyVerificationError):
                        self._handle_error(error)
                    elif error_callback is not None:
                        self.current_success_callback = None
                        self.current_error_callback = None
                        error_callback(error)
                    else:
                        self.current_success_callback = None
                        self.current_error_callback = None
                        self._handle_error(error)
                else:
                    self._finish_retrieval_ui()
                    callback = self.current_success_callback
                    self.current_success_callback = None
                    self.current_error_callback = None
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
                    self.current_success_callback,
                    self.current_error_callback,
                )
                return
            self.status_var.set("Connection cancelled; host key not trusted.")
            error_callback = self.current_error_callback
            self.current_success_callback = None
            self.current_error_callback = None
            if error_callback is not None:
                error_callback(error)
            return

        LOGGER.exception(
            "Background operation failed",
            exc_info=(type(error), error, error.__traceback__),
        )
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
        if isinstance(result, JobRecord):
            if (
                result.hpc_workdir
                and hasattr(self, "remote_dir_var")
                and not self.remote_dir_var.get().strip()
            ):
                self.remote_dir_var.set(result.hpc_workdir)
            self.status_var.set("Job {0} submitted.".format(result.job_id))
            self._append_log(
                "Job {0} submitted successfully.".format(result.job_id)
            )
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
            lines.append(
                "Configured partitions absent from sinfo: " +
                ", ".join(missing)
            )
        self.status_var.set("Connection test completed.")
        messagebox.showinfo(
            "Connection test",
            "\n".join(lines),
            parent=self.root,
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
        for viewer in list(self.log_watch_windows):
            viewer.close()
        self.connection.close()
        self.root.quit()
        self.root.destroy()


if __name__ == "__main__":
    run("submit")
