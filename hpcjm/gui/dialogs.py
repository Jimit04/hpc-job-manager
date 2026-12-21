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
    inspect_remote_directories,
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
        self.window.title("Watch file - Job {0}".format(job_id))
        # self.window.geometry("900x600")
        self.window.minsize(500, 300)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(1, weight=1)

        self.status_var = tk.StringVar(value="Connecting to remote file...")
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
            "Refreshing remote file...",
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
            "Could not refresh remote file for job %s: %s",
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
    """Asynchronous SFTP directory picker with an optional selection callback."""

    def __init__(
        self, app, initial_path: str, on_select=None, multi_select=False
    ) -> None:
        self.app = app
        self.on_select = on_select
        self.multi_select = multi_select
        self.selected_directories = set()
        self.window = tk.Toplevel(app.root)
        self.window.title(
            "Select HPC directories" if multi_select
            else "Select HPC directory" if on_select
            else "Browse HPC directories"
        )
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
        if on_select is None:
            ttk.Button(
                actions, text="New folder", command=self.create_folder
            ).pack(side=tk.LEFT)
        self.status_var = tk.StringVar(value="Connect to HPC to list directories.")
        ttk.Label(actions, textvariable=self.status_var).pack(
            side=tk.RIGHT, padx=4
        )

        list_frame = ttk.Frame(self.window, padding=(10, 4))
        list_frame.grid(row=2, column=0, sticky="nsew")
        list_frame.columnconfigure(0, weight=1)
        if self.multi_select:
            list_frame.rowconfigure(1, weight=1)
            self.directory_header = ttk.Frame(list_frame)
            self.directory_header.grid(row=0, column=0, sticky="ew")
            ttk.Label(self.directory_header, text="Select").grid(
                row=0, column=0, sticky="w", padx=(4, 8)
            )
            ttk.Label(self.directory_header, text="Folder").grid(
                row=0, column=1, sticky="w"
            )
            ttk.Label(self.directory_header, text="Files").grid(
                row=0, column=2, sticky="e", padx=8
            )
            ttk.Label(self.directory_header, text="Size").grid(
                row=0, column=3, sticky="e", padx=(8, 12)
            )
            self.directory_header.columnconfigure(1, weight=1)
            self.directory_canvas = tk.Canvas(
                list_frame, highlightthickness=0
            )
            self.directory_canvas.grid(row=1, column=0, sticky="nsew")
            self.directory_rows = ttk.Frame(self.directory_canvas)
            self.directory_rows_window = self.directory_canvas.create_window(
                (0, 0), window=self.directory_rows, anchor="nw"
            )
            self.directory_rows.bind(
                "<Configure>", self._update_directory_scrollregion
            )
            self.directory_canvas.bind(
                "<Configure>", self._resize_directory_rows
            )
            scrollbar = ttk.Scrollbar(
                list_frame,
                orient=tk.VERTICAL,
                command=self.directory_canvas.yview,
            )
            scrollbar.grid(row=1, column=1, sticky="ns")
            self.directory_canvas.configure(yscrollcommand=scrollbar.set)
        else:
            list_frame.rowconfigure(0, weight=1)
            self.directories = tk.Listbox(list_frame, activestyle="dotbox")
            self.directories.grid(row=0, column=0, sticky="nsew")
            scrollbar = ttk.Scrollbar(
                list_frame,
                orient=tk.VERTICAL,
                command=self.directories.yview,
            )
            self.directories.configure(yscrollcommand=scrollbar.set)
            scrollbar.grid(row=0, column=1, sticky="ns")
        if not self.multi_select:
            self.directories.bind("<Double-Button-1>", self.enter_selected)

        buttons = ttk.Frame(self.window, padding=10)
        buttons.grid(row=3, column=0, sticky="ew")
        ttk.Button(buttons, text="Cancel", command=self.window.destroy).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(
            buttons,
            text=(
                "Select checked folders" if multi_select
                else "Select folder" if on_select
                else "Select this folder"
            ),
            command=self.select_folder,
        ).pack(side=tk.RIGHT)
        self.window.grab_set()
        self.refresh()

    def refresh(self):
        requested_path = self.path_var.get().strip() or "."
        self.status_var.set(
            "Loading folders and calculating sizes..."
            if self.multi_select else "Loading remote directories..."
        )
        if self.multi_select:
            for child in self.directory_rows.winfo_children():
                child.destroy()
        else:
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
            if self.multi_select:
                folder_paths = [
                    posixpath.join(current_path, name) for name in folders
                ]
                snapshots = inspect_remote_directories(
                    self.app.connection, folder_paths
                )
                folders = list(zip(folders, snapshots))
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
        if self.multi_select:
            self._show_directory_checkboxes(current_path, folders)
            self.status_var.set(
                "{0} folder(s) here; {1} selected".format(
                    len(folders), len(self.selected_directories)
                )
            )
        else:
            self.directories.delete(0, tk.END)
            for folder in folders:
                self.directories.insert(tk.END, folder)
            self.status_var.set("{0} folder(s)".format(len(folders)))

    def _show_directory_checkboxes(self, current_path, folders):
        self.visible_folders = list(folders)
        for child in self.directory_rows.winfo_children():
            child.destroy()
        for row, (folder, snapshot) in enumerate(folders):
            folder_path = posixpath.normpath(
                posixpath.join(current_path, folder)
            )
            selected = folder_path in self.selected_directories
            covered_by_parent = any(
                _remote_path_is_within(selected_path, folder_path)
                and selected_path != folder_path
                for selected_path in self.selected_directories
            )
            selected_var = tk.BooleanVar(value=selected or covered_by_parent)
            check = ttk.Checkbutton(
                self.directory_rows,
                variable=selected_var,
                state=tk.DISABLED if covered_by_parent else tk.NORMAL,
                command=lambda path=folder_path, value=selected_var: (
                    self._toggle_directory(path, value.get())
                ),
            )
            check.grid(row=row, column=0, sticky="w")
            ttk.Button(
                self.directory_rows,
                text=folder,
                command=lambda name=folder: self._enter_directory(name),
            ).grid(row=row, column=1, sticky="ew")
            ttk.Label(
                self.directory_rows, text=str(snapshot.file_count)
            ).grid(row=row, column=2, sticky="e", padx=8)
            ttk.Label(
                self.directory_rows,
                text=_format_remote_size(snapshot.total_bytes),
            ).grid(row=row, column=3, sticky="e", padx=(8, 12))
        self.directory_rows.columnconfigure(1, weight=1)

    def _toggle_directory(self, folder_path, selected):
        if selected:
            if any(
                _remote_path_is_within(parent, folder_path)
                for parent in self.selected_directories
                if parent != folder_path
            ):
                return
            self.selected_directories = {
                path for path in self.selected_directories
                if not _remote_path_is_within(folder_path, path)
                or path == folder_path
            }
            self.selected_directories.add(folder_path)
        else:
            self.selected_directories.discard(folder_path)
        current_path = self.path_var.get().strip()
        self._show_directory_checkboxes(current_path, self.visible_folders)
        self.status_var.set(
            "{0} folder(s) selected".format(len(self.selected_directories))
        )

    def _enter_directory(self, folder_name):
        self.path_var.set(
            posixpath.join(self.path_var.get().strip(), folder_name)
        )
        self.refresh()

    def _update_directory_scrollregion(self, _event=None):
        self.directory_canvas.configure(
            scrollregion=self.directory_canvas.bbox("all")
        )

    def _resize_directory_rows(self, event):
        self.directory_canvas.itemconfigure(
            self.directory_rows_window, width=event.width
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
        if self.multi_select:
            if not self.selected_directories:
                messagebox.showinfo(
                    "No folders selected",
                    "Check one or more folders before continuing.",
                    parent=self.window,
                )
                return
            self.on_select(sorted(self.selected_directories))
            self.window.destroy()
            return
        current_path = self.path_var.get().strip()
        if not current_path or not current_path.startswith("/"):
            messagebox.showerror(
                "Invalid directory",
                "Select an absolute remote directory.",
                parent=self.window,
            )
            return
        if self.on_select is not None:
            self.on_select(current_path)
        else:
            self.app.remote_dir_var.set(current_path)
        self.window.destroy()

    def _is_open(self):
        try:
            return bool(self.window.winfo_exists())
        except tk.TclError:
            return False


class RemoteFileBrowser:
    """Select existing files below an HPC working directory over SFTP."""

    def __init__(
        self, app, root_path: str, on_select, single_select=False
    ) -> None:
        self.app = app
        self.root_path = root_path
        self.on_select = on_select
        self.single_select = single_select
        self.current_path = root_path
        self.entries = []
        self.selected_files = []
        self.window = tk.Toplevel(app.root)
        self.window.title(
            "Select HPC file" if single_select else "Select HPC input files"
        )
        self.window.minsize(520, 360)
        self.window.transient(app.root)
        self.window.protocol("WM_DELETE_WINDOW", self._cancel)
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(2, weight=1)

        path_frame = ttk.Frame(self.window, padding=(10, 10, 10, 4))
        path_frame.grid(row=0, column=0, sticky="ew")
        path_frame.columnconfigure(1, weight=1)
        self.up_button = ttk.Button(path_frame, text="Up", command=self.go_up)
        self.up_button.grid(row=0, column=0, padx=(0, 6))
        self.path_var = tk.StringVar(value=root_path)
        self.path_entry = ttk.Entry(
            path_frame, textvariable=self.path_var, state="readonly"
        )
        self.path_entry.grid(row=0, column=1, sticky="ew")
        ttk.Button(path_frame, text="Refresh", command=self.refresh).grid(
            row=0, column=2, padx=(6, 0)
        )

        self.status_var = tk.StringVar(value="Loading HPC files...")
        ttk.Label(
            self.window, textvariable=self.status_var, padding=(10, 4)
        ).grid(row=1, column=0, sticky="ew")
        list_frame = ttk.Frame(self.window, padding=(10, 4))
        list_frame.grid(row=2, column=0, sticky="nsew")
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)
        self.file_list = tk.Listbox(
            list_frame,
            selectmode=tk.BROWSE if single_select else tk.EXTENDED,
            activestyle="dotbox",
        )
        self.file_list.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(
            list_frame, orient=tk.VERTICAL, command=self.file_list.yview
        )
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.file_list.configure(yscrollcommand=scrollbar.set)
        self.file_list.bind("<Double-Button-1>", self.enter_selected)

        buttons = ttk.Frame(self.window, padding=10)
        buttons.grid(row=3, column=0, sticky="ew")
        ttk.Button(buttons, text="Cancel", command=self._cancel).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(
            buttons,
            text="Select file" if single_select else "Done",
            command=self._finish,
        ).pack(side=tk.RIGHT)
        if not single_select:
            ttk.Button(
                buttons, text="Add selected files", command=self.add_selected
            ).pack(side=tk.LEFT)
        self.window.grab_set()
        self.refresh()

    def refresh(self):
        requested_path = self.current_path
        self.status_var.set("Loading HPC files...")
        self.file_list.delete(0, tk.END)

        def operation():
            with self.app.connection.open_sftp() as sftp:
                root = sftp.normalize(self.root_path)
                current = sftp.normalize(requested_path)
                if (
                    not root.startswith("/")
                    or not current.startswith("/")
                    or not _remote_path_is_within(root, current)
                ):
                    raise ValueError(
                        "HPC file browsing must remain inside the selected "
                        "HPC work directory."
                    )
                attributes = sftp.listdir_attr(current)
            entries = []
            for entry in attributes:
                if entry.filename in (".", "..") or stat.S_ISLNK(entry.st_mode):
                    continue
                if stat.S_ISDIR(entry.st_mode):
                    entries.append((entry.filename, True))
                elif stat.S_ISREG(entry.st_mode):
                    entries.append((entry.filename, False))
            entries.sort(key=lambda item: (not item[1], item[0].lower()))
            return root, current, entries

        self.app._start_worker(
            "Browsing HPC input files...",
            operation,
            on_success=self._show_directory,
        )

    def _show_directory(self, result):
        if not self._is_open():
            return
        self.root_path, self.current_path, self.entries = result
        self.path_var.set(self.current_path)
        self.file_list.delete(0, tk.END)
        for name, is_directory in self.entries:
            prefix = "[Folder] " if is_directory else "[File] "
            self.file_list.insert(tk.END, prefix + name)
        self.up_button.configure(
            state=(
                tk.DISABLED if self.current_path == self.root_path
                else tk.NORMAL
            )
        )
        self._update_status()

    def go_up(self):
        if self.current_path == self.root_path:
            return
        parent = posixpath.dirname(self.current_path.rstrip("/")) or "/"
        if not _remote_path_is_within(self.root_path, parent):
            parent = self.root_path
        self.current_path = parent
        self.refresh()

    def enter_selected(self, _event=None):
        selection = self.file_list.curselection()
        if not selection:
            return
        name, is_directory = self.entries[selection[0]]
        if is_directory:
            self.current_path = posixpath.join(self.current_path, name)
            self.refresh()
        elif self.single_select:
            self._finish()

    def add_selected(self):
        for index in self.file_list.curselection():
            name, is_directory = self.entries[index]
            if is_directory:
                continue
            full_path = posixpath.join(self.current_path, name)
            relative_path = posixpath.relpath(full_path, self.root_path)
            if relative_path not in self.selected_files:
                self.selected_files.append(relative_path)
        self._update_status()

    def _update_status(self):
        self.status_var.set(
            "{0} item(s) here; {1} file(s) selected".format(
                len(self.entries), len(self.selected_files)
            )
        )

    def _finish(self):
        if self.single_select:
            selection = self.file_list.curselection()
            if not selection or self.entries[selection[0]][1]:
                self.status_var.set("Select a file to watch.")
                return
            name, _is_directory = self.entries[selection[0]]
            full_path = posixpath.join(self.current_path, name)
            relative_path = posixpath.relpath(full_path, self.root_path)
            self.on_select([relative_path], self.root_path)
            self.window.destroy()
            return
        self.add_selected()
        if self.on_select is not None:
            self.on_select(list(self.selected_files), self.root_path)
        self.window.destroy()

    def _cancel(self):
        self.window.destroy()

    def _is_open(self):
        try:
            return bool(self.window.winfo_exists())
        except tk.TclError:
            return False


def _remote_path_is_within(root: str, path: str) -> bool:
    normalized_root = posixpath.normpath(root)
    normalized_path = posixpath.normpath(path)
    return (
        normalized_path == normalized_root
        or normalized_root == "/"
        or normalized_path.startswith(normalized_root.rstrip("/") + "/")
    )


def _format_remote_size(value: int) -> str:
    if value >= 1024 ** 3:
        return "{0:.2f} GiB".format(value / float(1024 ** 3))
    if value >= 1024 ** 2:
        return "{0:.2f} MiB".format(value / float(1024 ** 2))
    if value >= 1024:
        return "{0:.2f} KiB".format(value / float(1024))
    return "{0} B".format(value)
