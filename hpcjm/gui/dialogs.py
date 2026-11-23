"""Reusable dialogs and file viewers for the GUI."""

import posixpath
import re
import stat
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk
from tkinter.simpledialog import askstring

from hpcjm.core.sftp_ops import (
    download_file,
    make_directory_tree,
    read_remote_file_chunk,
)
from hpcjm.gui.constants import LOGGER, MONITOR_WATCH_INTERVAL_MS


class MonitorWatchWindow:
    """Display a monitor file and refresh its downloaded snapshot every 5 sec."""

    def __init__(
        self,
        app,
        job_id: str,
        remote_path: str,
        display_name: str,
    ) -> None:
        self.app = app
        self.job_id = job_id
        self.remote_path = remote_path
        self.display_name = display_name
        self.closed = False
        self.after_id = None
        safe_job_id = re.sub(r"[^A-Za-z0-9_.-]", "_", job_id)
        safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(display_name).name)
        self.local_path = app.paths["temp"] / (
            "{0}_watch_{1}".format(safe_job_id, safe_name)
        )

        self.window = tk.Toplevel(app.root)
        self.window.title("Watch monitor file - Job {0}".format(job_id))
        # self.window.geometry("900x600")
        self.window.minsize(500, 300)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(1, weight=1)

        self.status_var = tk.StringVar(value="Connecting to monitor file...")
        ttk.Label(self.window, textvariable=self.status_var).grid(
            row=0, column=0, sticky="ew", padx=10, pady=8
        )
        text_frame = ttk.Frame(self.window, padding=(10, 0, 10, 8))
        text_frame.grid(row=1, column=0, sticky="nsew")
        text_frame.columnconfigure(0, weight=1)
        text_frame.rowconfigure(0, weight=1)
        self.text = tk.Text(text_frame, wrap=tk.NONE, state=tk.DISABLED)
        self.text.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(
            text_frame, orient=tk.VERTICAL, command=self.text.yview
        )
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(
            text_frame, orient=tk.HORIZONTAL, command=self.text.xview
        )
        horizontal.grid(row=1, column=0, sticky="ew")
        self.text.configure(
            yscrollcommand=vertical.set,
            xscrollcommand=horizontal.set,
        )
        buttons = ttk.Frame(self.window, padding=(10, 0, 10, 10))
        buttons.grid(row=2, column=0, sticky="ew")
        ttk.Button(buttons, text="Refresh now", command=self.refresh).pack(
            side=tk.LEFT
        )
        ttk.Button(buttons, text="Close", command=self.close).pack(
            side=tk.RIGHT
        )

        self.refresh()

    def refresh(self):
        if self.closed:
            return
        if self.app.busy:
            self.status_var.set(
                "Another HPC operation is running; retrying shortly."
            )
            self._schedule_refresh()
            return
        self.status_var.set("Refreshing from HPC...")

        def operation():
            download_file(
                self.app.connection,
                self.remote_path,
                self.local_path,
            )
            with self.local_path.open(
                "r", encoding="utf-8", errors="replace"
            ) as monitor_file:
                return monitor_file.read()

        self.app._start_worker(
            "Refreshing monitor file...",
            operation,
            on_success=self._show_contents,
            on_error=self._show_refresh_error,
        )

    def _show_contents(self, contents):
        if self.closed or not self._is_open():
            return
        self.text.configure(state=tk.NORMAL)
        self.text.delete("1.0", tk.END)
        self.text.insert("1.0", contents)
        self.text.see(tk.END)
        self.text.configure(state=tk.DISABLED)
        self.status_var.set(
            "Updated {0}".format(datetime.now().strftime("%H:%M:%S"))
        )
        self._schedule_refresh()

    def _show_refresh_error(self, error):
        if self.closed or not self._is_open():
            return
        self.status_var.set(
            "Refresh failed: {0}. Retrying in 5 seconds.".format(error)
        )
        LOGGER.warning(
            "Could not refresh monitor file for job %s: %s",
            self.job_id,
            error,
        )
        self._schedule_refresh()

    def _schedule_refresh(self):
        if self.closed or not self._is_open():
            return
        if self.after_id is not None:
            try:
                self.window.after_cancel(self.after_id)
            except tk.TclError:
                pass
        self.after_id = self.window.after(
            MONITOR_WATCH_INTERVAL_MS, self._run_scheduled_refresh
        )

    def _run_scheduled_refresh(self):
        self.after_id = None
        self.refresh()

    def _is_open(self):
        try:
            return bool(self.window.winfo_exists())
        except tk.TclError:
            return False

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.after_id is not None:
            try:
                self.window.after_cancel(self.after_id)
            except tk.TclError:
                pass
            self.after_id = None
        if self._is_open():
            self.window.destroy()


class SlurmLogWatchWindow:
    """Follow appended Slurm output by polling bounded SFTP chunks."""

    REFRESH_INTERVAL_MS = 2000
    MAX_DISPLAY_LINES = 10000

    def __init__(
        self,
        app,
        job_id: str,
        remote_path: str,
        display_name: str,
        on_close=None,
    ) -> None:
        self.app = app
        self.job_id = job_id
        self.remote_path = remote_path
        self.display_name = display_name
        self.on_close = on_close
        self.closed = False
        self.after_id = None
        self.offset = None
        self.last_error = None
        self.window = tk.Toplevel(app.root)
        self.window.title("Watch Slurm log - Job {0}".format(job_id))
        self.window.minsize(600, 350)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(1, weight=1)

        self.status_var = tk.StringVar(value="Connecting to Slurm output...")
        ttk.Label(self.window, textvariable=self.status_var).grid(
            row=0, column=0, sticky="ew", padx=10, pady=8
        )
        text_frame = ttk.Frame(self.window, padding=(10, 0, 10, 8))
        text_frame.grid(row=1, column=0, sticky="nsew")
        text_frame.columnconfigure(0, weight=1)
        text_frame.rowconfigure(0, weight=1)
        self.text = tk.Text(text_frame, wrap=tk.NONE, state=tk.DISABLED)
        self.text.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(
            text_frame, orient=tk.VERTICAL, command=self.text.yview
        )
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(
            text_frame, orient=tk.HORIZONTAL, command=self.text.xview
        )
        horizontal.grid(row=1, column=0, sticky="ew")
        self.text.configure(
            yscrollcommand=vertical.set,
            xscrollcommand=horizontal.set,
        )
        buttons = ttk.Frame(self.window, padding=(10, 0, 10, 10))
        buttons.grid(row=2, column=0, sticky="ew")
        ttk.Button(buttons, text="Close", command=self.close).pack(
            side=tk.RIGHT
        )
        self.refresh()

    def refresh(self):
        if self.closed or not self._is_open():
            return
        if self.app.busy:
            self.status_var.set("Waiting for another HPC operation...")
            self._schedule_refresh()
            return
        self.status_var.set("Streaming {0}...".format(self.display_name))

        def operation():
            contents, offset, restarted = read_remote_file_chunk(
                self.app.connection,
                self.remote_path,
                offset=self.offset,
                tail_lines=int(
                    self.app.config["defaults"].get("log_tail_lines", 200)
                ),
            )
            return contents.decode("utf-8", errors="replace"), offset, restarted

        self.app._start_worker(
            "Reading Slurm output...",
            operation,
            on_success=self._append_contents,
            on_error=self._show_refresh_error,
        )

    def _append_contents(self, result):
        if self.closed or not self._is_open():
            return
        contents, self.offset, restarted = result
        self.text.configure(state=tk.NORMAL)
        if restarted:
            self.text.insert(tk.END, "\n[Log was truncated; reading from start]\n")
        if contents:
            self.text.insert(tk.END, contents)
        line_count = int(self.text.index("end-1c").split(".")[0])
        if line_count > self.MAX_DISPLAY_LINES:
            self.text.delete(
                "1.0", "{0}.0".format(line_count - self.MAX_DISPLAY_LINES)
            )
        self.text.see(tk.END)
        self.text.configure(state=tk.DISABLED)
        self.last_error = None
        self.status_var.set(
            "Following {0} - updated {1}".format(
                self.display_name, datetime.now().strftime("%H:%M:%S")
            )
        )
        self._schedule_refresh()

    def _show_refresh_error(self, error):
        if self.closed or not self._is_open():
            return
        error_text = str(error)
        if error_text != self.last_error:
            LOGGER.warning(
                "Could not read Slurm output for job %s: %s",
                self.job_id,
                error,
            )
            self.last_error = error_text
        self.status_var.set(
            "Log unavailable: {0}. Retrying...".format(error_text)
        )
        self._schedule_refresh()

    def _schedule_refresh(self):
        if self.closed or not self._is_open():
            return
        if self.after_id is not None:
            try:
                self.window.after_cancel(self.after_id)
            except tk.TclError:
                pass
        self.after_id = self.window.after(
            self.REFRESH_INTERVAL_MS, self._run_scheduled_refresh
        )

    def _run_scheduled_refresh(self):
        self.after_id = None
        self.refresh()

    def _is_open(self):
        try:
            return bool(self.window.winfo_exists())
        except tk.TclError:
            return False

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.after_id is not None:
            try:
                self.window.after_cancel(self.after_id)
            except tk.TclError:
                pass
            self.after_id = None
        if self._is_open():
            self.window.destroy()
        if self.on_close is not None:
            self.on_close(self)


class RemoteDirectoryBrowser:
    """Asynchronous SFTP directory picker for the Submit form."""

    def __init__(self, app, initial_path: str) -> None:
        self.app = app
        self.window = tk.Toplevel(app.root)
        self.window.title("Browse HPC directories")
        # self.window.geometry("620x480")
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
        self.status_var.set("{0} folder(s)".format(len(folders)))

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
