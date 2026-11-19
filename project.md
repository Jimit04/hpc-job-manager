# HPC Job Manager: Specification

Version: 1.0 (draft for coding)
Target: Python 3.8, Windows only
Scheduler: Slurm
Connectivity: SSH + SFTP (single host, static IP, port 22)

---

## 1. Purpose and scope

A desktop utility, written in Python with tkinter, to submit and monitor Slurm jobs on one HPC cluster without opening a terminal or an SFTP client.

It consists of two GUI utilities on top of one shared core library:

1. **Submit utility**: a form that uploads files, generates an sbatch script, submits it and records the job.
2. **Monitor utility**: a table of ongoing and completed jobs with actions (watch/view logs, view monitor file, terminate, retrieve files, clone/resubmit).

### 1.1 In scope (Phase 1 and 2)

- YAML config in appdata (connection, partitions, solvers, defaults)
- Key-based or password login
- Submit form with validation, SFTP remote folder browser, solver presets
- sbatch script generation from Jinja2 templates
- Job history stored locally, merged with live `squeue` data and `sacct` final states
- Log watching (streamed tail) and log viewing (download and open)
- Job termination (`scancel`)
- Manual file retrieval with include/exclude patterns
- Connection test, clone/resubmit, desktop notifications, application log

### 1.2 Explicitly out of scope for now

| Item | Status |
|---|---|
| Auto-retrieve of files on job completion | Deferred (design hooks left in place, see 11.1) |
| Auto-cleanup of HPC directories | Not needed; cleanup is manual |
| Walltime, memory, e-mail fields | Not needed |
| License handling | Handled by environment variables on the HPC; the tool ignores it |
| Job arrays, job dependencies, quota view | Not planned |
| Multiple clusters | Not needed (single HPC) |
| Linux/macOS support | Not needed (Windows only) |

---

## 2. Environment and technical constraints

- **Python 3.8** compatibility is mandatory. That means:
  - No `X | Y` type unions; use `typing.Optional`, `typing.Union`, `typing.List`, `typing.Dict`, etc.
  - No built-in generics such as `list[str]` or `dict[str, int]` in annotations that are evaluated at runtime.
  - No `match` statements, no `str.removeprefix`/`removesuffix` (3.9+), no `zoneinfo`.
  - `dataclasses`, f-strings and the walrus operator are allowed.
- **Windows only.** Use `os.startfile` to open files; use `%APPDATA%` for app data; handle `\` versus `/` carefully (remote paths are always POSIX, using `posixpath`, never `os.path`).
- **Libraries** (pin versions that support Python 3.8 and verify at install time):

  | Purpose | Library |
  |---|---|
  | SSH/SFTP | `paramiko` |
  | YAML config | `PyYAML` |
  | sbatch templating | `Jinja2` |
  | Password in keyring (optional mode) | `keyring` |
  | Desktop notifications | `winotify` (fallback: tkinter popup) |
  | GUI | `tkinter` / `ttk` (standard library) |

- Standard library for everything else (`json`, `logging`, `threading`, `queue`, `fnmatch`, `dataclasses`, `pathlib`).

---

## 3. Architecture

### 3.1 Principles

- **Shared core library** holds all logic: config, SSH/SFTP, Slurm wrapper, job store, script generation, validation, retrieval, notifications. It has no tkinter imports.
- **GUIs are thin.** They collect input, call core functions and display results.
- **Two launchers** (`hpc_submit.py`, `hpc_monitor.py`). The submit form is implemented as a reusable class so the monitor can open it prefilled for clone/resubmit.
- **Threading rule:** all network operations run in worker threads. Workers never touch tkinter widgets; they post results to a `queue.Queue`, which the GUI polls using `root.after(...)`.
- **Connection handling:** one `SSHClient` wrapper per app instance, created lazily, reconnecting on failure, with an SFTP session opened from the same transport. A lock protects shared use between threads (or one connection per worker; see 3.4).

### 3.2 Project layout

```
hpc_job_manager/
├── hpc_submit.py                # launcher: Submit utility
├── hpc_monitor.py               # launcher: Monitor utility
├── hpcjm/
│   ├── __init__.py
│   ├── core/
│   │   ├── paths.py             # appdata paths, ensure folders exist
│   │   ├── logging_setup.py     # rotating file logger
│   │   ├── config.py            # load/validate/save config.yaml, defaults
│   │   ├── models.py            # dataclasses: JobSpec, JobRecord, Partition, Solver, Preset
│   │   ├── ssh_client.py        # paramiko wrapper: connect, run, sftp, host key handling
│   │   ├── sftp_ops.py          # upload, download, recursive download, listdir, progress
│   │   ├── slurm.py             # sbatch/squeue/sacct/scancel wrappers and output parsers
│   │   ├── jobscript.py         # Jinja2 rendering of sbatch scripts + command templates
│   │   ├── validation.py        # form validation rules
│   │   ├── jobstore.py          # read/write job JSON records, merge with live data
│   │   ├── presets.py           # per-solver preset load/save
│   │   ├── retrieval.py         # include/exclude filtering + download of workdir
│   │   └── notify.py            # desktop notifications
│   └── gui/
│       ├── common.py            # shared widgets, worker/queue helper, error dialogs
│       ├── remote_browser.py    # SFTP folder picker dialog
│       ├── submit_form.py       # Submit form class (reusable)
│       ├── monitor_window.py    # Monitor table window
│       └── log_viewer.py        # watch/view window
├── templates/
│   └── sbatch.sh.j2
├── requirements.txt
└── README.md
```

### 3.3 Application data folder

Location: `%APPDATA%\HPCJobManager\`

```
HPCJobManager/
├── config.yaml                  # permanent settings (see section 4)
├── known_hosts                  # accepted SSH host key (see 4.4)
├── presets/
│   ├── optistruct.yaml
│   ├── abaqus.yaml
│   └── python.yaml              # one file per solver key
├── jobs/
│   ├── 123456.json              # one record per submitted job (named by job ID)
│   └── ...
├── scripts/
│   └── 123456.sbatch            # local copy of every generated sbatch script (audit)
├── cache/
│   └── solvers_catalog.yaml     # local copy of the common solver file from HPC (see 4.3)
├── temp/                        # downloaded log files opened by "View"
└── logs/
    └── app.log                  # rotating application log (e.g. 5 files x 1 MB)
```

The folder and its subfolders are created on first launch. If `config.yaml` is missing, the app creates a template config and opens a "Settings required" message pointing to its location.

### 3.4 Connection and concurrency notes

- Keep-alive: set `transport.set_keepalive(30)`.
- For long operations (large downloads, log streaming), open a **separate connection** so that UI polling (`squeue`) is not blocked.
- Command execution always uses `exec_command` with a timeout (default 30 s) except for streaming commands.
- All remote commands are run through a login shell (`bash -lc "<cmd>"`) so that `sbatch`, `squeue` etc. are on PATH.

---

## 4. Configuration (`config.yaml`)

The config contains permanent defaults only. Per-job values live in presets and job records.

### 4.1 Schema

```yaml
version: 1

connection:
  host: 10.0.0.25                  # static IP
  port: 22
  username: jimit
  auth_method: key                 # key | password
  key_path: C:/Users/jimit/.ssh/id_rsa
  key_passphrase: ""               # optional; empty = none
  password: ""                     # used if auth_method = password (plaintext in file; see 4.5)
  password_storage: config         # config | keyring | prompt
  connect_timeout_s: 15
  command_timeout_s: 30

defaults:
  local_workdir: C:/CAE/work       # initial folder for the local picker
  hpc_workdir: /home/jimit/work    # initial folder for the SFTP picker
  poll_interval_s: 30              # Monitor auto-refresh
  notifications: true
  log_tail_lines: 200              # initial lines for "watch"

partitions:
  - name: standard
    cores_per_node: 48
    max_nodes: 8
  - name: highmem
    cores_per_node: 64
    max_nodes: 2
  # allowed partitions only; the form shows exactly this list

solvers:
  optistruct:
    display_name: OptiStruct
    versions:
      "2022.3":
        env_setup:                 # lines placed before the command in the sbatch script
          - "module load altair/2022.3"
        executable: "optistruct"
      "2021.2":
        env_setup:
          - "module load altair/2021.2"
        executable: "optistruct"
    input_extensions: [".fem", ".parm"]
    command_template: "{executable} {input_file} -nt {threads} -np {total_tasks} -core in"
    monitor_file: "{input_stem}.monitor"      # optional
    retrieve:
      include: ["*"]
      exclude: ["*.scr", "*.tmp"]

  abaqus:
    display_name: Abaqus
    versions:
      "2023":
        env_setup:
          - "module load abaqus/2023"
        executable: "abaqus"
    input_extensions: [".inp"]
    command_template: "{executable} job={job_name} input={input_file} cpus={total_cpus} interactive"
    monitor_file: "{job_name}.sta"
    retrieve:
      include: ["*"]
      exclude: ["*.lck", "*.com", "*.prt"]

  python:
    display_name: Python script
    versions:
      "3.11":
        env_setup:
          - "module load python/3.11"
        executable: "python"
    input_extensions: [".py"]
    command_template: "{executable} {input_file}"
    monitor_file: ""                           # none
    retrieve:
      include: ["*"]
      exclude: ["__pycache__/*"]

  command:
    display_name: Direct command
    versions:
      "-":
        env_setup: []
        executable: ""
    input_extensions: []
    command_template: "{custom_command}"       # free text entered in the form
    monitor_file: ""
    retrieve:
      include: ["*"]
      exclude: []

hooks:
  post_job: null                   # reserved; see section 11.2

catalog:
  remote_path: /home/shared/hpc_tools/solvers_catalog.yaml   # optional common file on HPC (see 4.3)
```

> The command templates above are **examples**. Exact OptiStruct/Abaqus flags and module names must be confirmed against the cluster before coding is finalized.

### 4.2 Command template placeholders

Available in `command_template` and `monitor_file`:

| Placeholder | Meaning |
|---|---|
| `{executable}` | Executable of the selected solver version |
| `{input_file}` | Primary input file name (as on HPC, relative to workdir) |
| `{input_stem}` | Primary input file name without extension |
| `{job_name}` | Job name from the form |
| `{nodes}` | Number of nodes |
| `{tasks_per_node}` | Tasks per node |
| `{threads}` | Threads per task |
| `{total_tasks}` | `nodes * tasks_per_node` |
| `{total_cpus}` | `nodes * tasks_per_node * threads` |
| `{custom_command}` | Free-text command (Direct command solver only) |

Unknown placeholders are a config error reported on load (not at submit time).

### 4.3 Common solver catalog on HPC (optional)

If `catalog.remote_path` is set, a menu action **Settings → Sync solver catalog from HPC** downloads that YAML file to `cache/solvers_catalog.yaml`. Its `solvers:` section is merged into the local config at runtime:

- Entries in the local `config.yaml` **override** catalog entries with the same solver key and version.
- The catalog is never written back to the HPC by the app.
- The last sync time is shown in the Settings dialog.

### 4.4 Host key handling

The host is a single static IP. On first connection the app shows the server fingerprint and asks for confirmation; once accepted, it is saved in `known_hosts` (appdata). Later connections reject a changed key with a clear error ("Host key changed. Contact IT before continuing."). It must never silently auto-accept.

### 4.5 Credentials

- Supported modes: `key`, `password` (stored in config as requested), and optionally `keyring` or `prompt` for those who prefer not to keep it in the file.
- The app warns once in the log if a plaintext password is stored.
- The password is never written to logs, job records or sbatch scripts.
- The config file is created with default user-profile permissions; the README should note that appdata is user-private on Windows.

### 4.6 Config validation (on load)

- Required: `connection.host`, `connection.username`, at least one partition, at least one solver with at least one version.
- Partition: `cores_per_node >= 1`, `max_nodes >= 1`, unique names.
- Solver: valid placeholders, `command_template` non-empty.
- Errors are shown in a dialog listing every issue (not just the first), then the app exits or opens Settings.

---

## 5. Submit utility

### 5.1 Form layout

| # | Field | Control | Notes |
|---|---|---|---|
| 1 | Local work directory | Entry + Browse | Standard directory picker; starts at `defaults.local_workdir` |
| 2 | HPC work directory | Entry + Browse | Opens the SFTP folder browser (5.3); jobs run directly in this folder |
| 3 | Solver | Combobox | From config `solvers` |
| 4 | Solver version | Combobox | Filled from the selected solver's versions |
| 5 | Input files | Listbox + Add/Remove | File dialog starts in local work dir; extension filter from the solver's `input_extensions` |
| 6 | Main input file | Combobox | Chosen from the input files; defaults to the first; used for `{input_file}`/`{input_stem}` |
| 7 | Additional files | Listbox + Add/Remove | Any files to upload (includes, material cards, helper scripts, etc.) |
| 8 | Job name | Entry | Optional; default is the main input file stem |
| 9 | Slurm partition | Combobox | From config `partitions` |
| 10 | Nodes | Spinbox | 1 to partition `max_nodes` |
| 11 | Tasks per node | Spinbox | 1 to `cores_per_node` |
| 12 | Threads per task | Spinbox | 1 to `cores_per_node` |
| 13 | Custom command | Entry | Visible only for the **Direct command** solver |
| 14 | Auto-retrieve on completion | Checkbox | **Stored in the job record, but not acted on yet** (Phase 3); shown disabled with a tooltip "Coming later" |
| 15 | Preset | Combobox + Save/Delete | Per solver (5.5) |

Buttons: **Test connection**, **Preview script**, **Submit**, **Close**.
A status bar and a progress bar show upload and submit progress; the log of the submission steps appears in a read-only text area at the bottom.

A live read-only summary line shows the derived values: `Total tasks = N, total CPUs = M, cores/node check OK`.

### 5.2 Behaviour

- Changing the solver reloads the version list, the file-extension filter, and loads that solver's **last-used preset** (if any).
- Changing the partition clamps spinbox limits.
- Job name default updates live from the main input file until the user types a name.
- **Preview script** renders the sbatch script in a read-only dialog (no remote access needed).
- **Test connection** runs the connection test (5.6).

### 5.3 SFTP folder browser

A modal dialog for picking a remote directory:

- Tree or list view of the remote folder; double-click to enter, "Up" button, editable path bar.
- **New folder** button (`mkdir`) and **Refresh**.
- Starts at the current field value, else `defaults.hpc_workdir`, else the remote home.
- Directory listing runs in a worker thread with a busy indicator.
- Shows folders first, then files (files greyed out; this is a folder picker only).

### 5.4 Validation rules (run on Submit; errors listed together)

| Rule | Type |
|---|---|
| Local work dir exists | Error |
| HPC work dir is set and is an absolute POSIX path | Error |
| At least one input file (except Direct command solver) | Error |
| All listed local files exist | Error |
| Main input file belongs to the input list | Error |
| Two files that would land on the same remote path | Error |
| Job name matches `[A-Za-z0-9_.-]+`, max 64 chars | Error |
| `nodes <= partition.max_nodes` | Error |
| `tasks_per_node * threads <= partition.cores_per_node` | Error |
| Solver and version exist in config | Error |
| Custom command not empty (Direct command only) | Error |
| Files with the same name already exist in the HPC workdir | **Warning** with the list; the user confirms overwrite |
| Input file extension not in the solver's `input_extensions` | **Warning** |
| Files over a size threshold (e.g. 500 MB) | **Warning** (informational) |

### 5.5 Presets (per solver)

- Stored at `presets/<solver_key>.yaml` as a map of preset name → values.
- Saved fields: solver version, partition, nodes, tasks per node, threads per task, HPC work directory, local work directory, custom command (if applicable), auto-retrieve flag.
- **Not** saved: file lists and job name (job-specific).
- A special entry `__last_used__` is updated on every successful submit and loaded automatically.
- Save asks for a name and confirms before overwriting an existing one.

### 5.6 Connection test

Triggered from a button in both utilities. Steps, each with a pass/fail line:

1. TCP connect to host and port.
2. Host key check.
3. Authentication.
4. SFTP session opened and home directory listed.
5. `sbatch --version` and `squeue --version`.
6. `sinfo -h -o "%P"`: compare the cluster's partition names with the config and **warn about any configured partition that the cluster does not list**.
7. If `catalog.remote_path` is set, check that the file exists.

Result is shown in a dialog and written to the log. Passwords are never displayed.

### 5.7 Submit sequence

1. Validate (5.4); confirm warnings.
2. Render the sbatch script (6.1) and save the local copy to a temp name.
3. Connect (or reuse the connection).
4. Create the HPC work dir if it does not exist (`mkdir -p`, recursive over SFTP).
5. Upload the input and additional files with progress; preserve each file's relative path if it is inside the local work dir, otherwise upload flat by file name. Create sub-folders as needed.
6. Upload the sbatch script as `<job_name>.sbatch` into the HPC work dir.
7. Run `cd <hpc_workdir> && sbatch --parsable <job_name>.sbatch`.
8. Parse the job ID (`jobid` or `jobid;cluster` → take the part before `;`).
9. Write `jobs/<jobid>.json` and `scripts/<jobid>.sbatch`.
10. Show a success dialog with the job ID and an **Open Monitor** button.

Failure handling:

- If an upload fails: stop, report which file failed, do **not** submit. Files already uploaded stay on the HPC (manual cleanup).
- If `sbatch` fails: show its stderr verbatim; nothing is saved to the job store, but the sbatch script copy is kept in `temp/` for troubleshooting.
- If `sbatch` succeeds but the record cannot be written locally: show the job ID prominently and log the error, so the job can still be tracked (it will appear as an "external" job in the monitor).

---

## 6. Job script generation

### 6.1 sbatch template (`templates/sbatch.sh.j2`)

```jinja
#!/bin/bash
#SBATCH --job-name={{ job_name }}
#SBATCH --partition={{ partition }}
#SBATCH --nodes={{ nodes }}
#SBATCH --ntasks-per-node={{ tasks_per_node }}
#SBATCH --cpus-per-task={{ threads }}
#SBATCH --output=slurm-%j.out
#SBATCH --error=slurm-%j.err

cd "{{ hpc_workdir }}" || exit 1

export OMP_NUM_THREADS={{ threads }}

{% for line in env_setup %}
{{ line }}
{% endfor %}

echo "Job $SLURM_JOB_ID started on $(hostname) at $(date)"
{{ command }}
rc=$?
echo "Job $SLURM_JOB_ID finished with exit code $rc at $(date)"
exit $rc
```

Notes:

- `--output` and `--error` are fixed in the template so the monitor always knows where the Slurm log is: `<hpc_workdir>/slurm-<jobid>.out`.
- The command is built from the solver's `command_template` after placeholder substitution.
- All user-supplied strings are validated or quoted. The job name is restricted by regex; paths are double-quoted; a custom command is inserted verbatim (it is the user's own command), but this is noted in the Preview dialog.
- Line endings of the generated script must be **LF** (not CRLF), written in binary or with `newline="\n"`.

### 6.2 Derived values

```
total_tasks = nodes * tasks_per_node
total_cpus  = nodes * tasks_per_node * threads
```

---

## 7. Job record (`jobs/<jobid>.json`)

```json
{
  "schema_version": 1,
  "job_id": "123456",
  "job_name": "bracket_v3",
  "submitted_at": "2026-11-19T14:32:05",
  "solver": "optistruct",
  "solver_version": "2022.3",
  "partition": "standard",
  "nodes": 2,
  "tasks_per_node": 4,
  "threads": 6,
  "command": "optistruct bracket_v3.fem -nt 6 -np 8 -core in",
  "local_workdir": "C:/CAE/work/bracket_v3",
  "hpc_workdir": "/home/jimit/work/bracket_v3",
  "input_files": ["bracket_v3.fem"],
  "main_input_file": "bracket_v3.fem",
  "additional_files": ["materials.inc"],
  "monitor_file": "bracket_v3.monitor",
  "slurm_out": "slurm-123456.out",
  "slurm_err": "slurm-123456.err",
  "auto_retrieve": false,
  "state": "PENDING",
  "state_updated_at": "2026-11-19T14:32:05",
  "exit_code": null,
  "elapsed": null,
  "end_time": null,
  "retrieved": false,
  "retrieved_at": null,
  "notified": false,
  "notes": ""
}
```

- Timestamps use local time in ISO 8601 (no timezone library needed).
- Writes are atomic (write to a temp file, then `os.replace`).
- `state` holds the last known Slurm state; `exit_code`, `elapsed`, `end_time` are filled from `sacct` once the job is finished.

---

## 8. Monitor utility

### 8.1 Data sources and merging

1. **Live:** `squeue --me -h -o "%i|%j|%T|%P|%D|%M|%V|%Z"` gives job ID, name, state, partition, nodes, elapsed, submit time and working directory.
2. **Local:** all `jobs/*.json`.
3. **Final state:** for local jobs not in `squeue`, run `sacct -n -P -j <ids> -o JobID,State,ExitCode,Elapsed,End`; update the records. If `sacct` is unavailable or returns nothing, mark the state as `UNKNOWN (finished)` and still allow retrieval.

Merge rules:

| Case | Display |
|---|---|
| In `squeue` and in local records | Live state; record updated |
| In `squeue`, not in local records | Shown as **external** (submitted elsewhere); log/terminate actions available if the workdir is known; clone not available |
| In local records, not in `squeue` | Finished; state from `sacct`, else `UNKNOWN` |

Note: `squeue --me` shows only active or very recently finished jobs; completed history comes from local records and `sacct`.

### 8.2 Table

Two views via tabs or a filter combobox: **Active** (PENDING, RUNNING, COMPLETING, etc.) and **Completed** (COMPLETED, FAILED, CANCELLED, TIMEOUT, OUT_OF_MEMORY, UNKNOWN). A third tab, **All**, shows both.

| Column | Source |
|---|---|
| Job ID | squeue / record |
| Name | squeue / record |
| State | squeue / sacct (colour-coded: green completed, blue running, orange pending, red failed/cancelled) |
| Solver | record (`-` for external) |
| Partition | squeue / record |
| Nodes | squeue / record |
| Elapsed | squeue / sacct |
| Submitted | squeue / record |
| HPC dir | record / squeue `%Z` |
| Local dir | record |
| Retrieved | record (Yes/No/-) |
| Actions | See 8.3 |

Sorting by any column (default: submitted time, newest first); text filter box (name, ID, solver); ttk `Treeview` with scrollbars.

### 8.3 Actions

Actions apply to the selected row via a right-click menu and a toolbar. The row's **Actions** column shows the most relevant buttons.

| Action | Available for | Behaviour |
|---|---|---|
| **Watch Slurm log** | Running, finished | Opens the log window and streams `tail -n <N> -F <hpc_workdir>/slurm-<id>.out` live (see 8.4) |
| **View Slurm log** | Any with a known workdir | Downloads the file via SFTP into `temp/` and opens it locally (`os.startfile`) |
| **Watch monitor file** | If the solver defines a `monitor_file` | Same as watch, for the monitor file |
| **View monitor file** | If the solver defines a `monitor_file` | Same as view, for the monitor file |
| **Terminate** | Active jobs | Confirmation dialog (shows ID and name), then `scancel <id>`; the table refreshes |
| **Retrieve files** | Finished jobs | Recursive SFTP download of the HPC workdir into the local workdir (see 9) |
| **Clone / resubmit** | Jobs with a local record | Opens the Submit form prefilled from the record (see 10) |
| **Open local folder** | Jobs with a local workdir | `os.startfile(local_workdir)` |
| **Open HPC folder in browser** | Any | Opens the SFTP browser at the HPC workdir |
| **Edit notes** | Any with a record | Free-text note saved to the record |
| **Remove from list** | Any with a record | Deletes the local record only, after confirmation; the HPC data is untouched |

Disabled actions are greyed out with a tooltip explaining why.

### 8.4 Log window: watch and view

- **Watch:** open an `exec_command("tail -n N -F <path>")` channel on a dedicated connection. A worker thread reads chunks and posts them to the GUI queue. The window has:
  - an auto-scroll toggle,
  - **Pause/Resume** (stops appending, does not close the stream),
  - **Clear**, **Copy**, **Find**,
  - a buffer limit (e.g. 50,000 lines; older lines are dropped),
  - closing the window must close the channel and stop the thread.
  - If the file does not exist yet (job pending), show "Waiting for file..." and retry every few seconds.
- **View:** download the file to `temp/<jobid>_<filename>` (overwriting) and open it using the Windows default editor. Show a progress dialog for large files.

### 8.5 Refresh

- Auto-refresh every `poll_interval_s` seconds (configurable, minimum 10) using a background worker, plus a manual **Refresh** button.
- A "Last updated HH:MM:SS" label and a small connection indicator (green/red).
- A failed refresh does not clear the table; it shows the connection state and keeps the last known data.
- Refresh is skipped while a previous refresh is still running.

### 8.6 Desktop notifications

- On each refresh, if a job in the local records changes from an active state to a terminal state and `notified` is `false`, send a notification: `"Job 123456 (bracket_v3) COMPLETED (elapsed 01:12:05)"` (failed states use a different title) and set `notified: true`.
- Uses `winotify` (Windows toast); if unavailable, falls back to a small non-modal tkinter popup.
- Controlled by `defaults.notifications`.
- Notifications fire only while the Monitor is open (see 11.1 for background/tray later).

---

## 9. File retrieval

- Source: the job's HPC work directory; destination: the job's local work directory (editable in a confirm dialog before starting).
- **Default:** download the whole HPC work directory recursively.
- **Filtering:** per-solver `retrieve.include` and `retrieve.exclude` lists of glob patterns (`fnmatch`), matched against the path relative to the workdir (and the file name alone):
  1. A file is considered only if it matches at least one `include` pattern (default `["*"]`).
  2. It is then dropped if it matches any `exclude` pattern.
- The confirm dialog shows the patterns with an option to edit them for this retrieval only.
- **Overwrite policy** (selectable in the dialog): *Skip unchanged* (same size and modification time; default), *Overwrite all*, *Skip existing*.
- Progress: overall bar (files and bytes), the current file name, and a **Cancel** button. Downloads go to a `.part` temporary name and are renamed on success so a cancelled or failed download leaves no corrupt files.
- Remote symlinks are skipped (logged); remote dates are preserved on the local files where possible.
- On success: set `retrieved: true` and `retrieved_at` in the record, show a summary (files downloaded, skipped, failed, total size), and fire the post-job hook if configured (11.2).
- On partial failure: list the failed files; offer **Retry failed**.
- No remote deletion after download (cleanup is manual).

---

## 10. Clone / resubmit

- Available from the Monitor's table for any job with a local record.
- Opens the Submit form with all fields prefilled from the record: solver, version, partition, nodes, tasks, threads, work dirs, input and additional file lists, custom command.
- Job name is prefilled with the original name (the user can change it).
- Since jobs run directly in the chosen HPC directory, validation will **warn** about files that would be overwritten (5.4). The user can change the HPC work directory first.
- If local files no longer exist, they are flagged in the lists (red) and validation fails until they are removed or replaced.
- Submitting creates a **new** record with a new job ID; the old record is untouched.

---

## 11. Deferred and reserved features

### 11.1 Auto-retrieve on completion (deferred)

Not implemented now. Prepared by:

- storing `auto_retrieve` in the job record,
- showing the checkbox in the Submit form disabled,
- structuring the notification code so that "job reached a terminal state" is one function that can later also trigger retrieval.

When implemented, retrieval will start from the Monitor's refresh loop (the Monitor must be running), and a "pending retrievals" list will be processed on Monitor startup for jobs that finished while it was closed.

### 11.2 Post-job hook (details to be confirmed)

The intended behaviour needs confirmation (see Open items). Reserved design:

```yaml
hooks:
  post_job:
    enabled: false
    command: 'python "C:/CAE/scripts/make_report.py" --dir "{local_workdir}" --job "{job_name}"'
    run_on: retrieved          # retrieved | completed
    only_if_state: [COMPLETED]
    timeout_s: 3600
    show_output: true
```

- Placeholders available: `{job_id}`, `{job_name}`, `{local_workdir}`, `{hpc_workdir}`, `{solver}`, `{state}`, `{main_input_file}`.
- Runs on the local machine via `subprocess` in a worker thread, with stdout/stderr written to the app log and optionally to a window.
- Fires after a successful manual retrieval (and later after auto-retrieve).
- Can be overridden per solver.

---

## 12. Logging and error handling

- Rotating log at `logs/app.log` (5 files x 1 MB), format `timestamp | level | module | message`.
- Level INFO by default; a config key `logging.level` can set DEBUG.
- Log: connection events, each remote command (with the command text, but with credentials never included), exit status, durations, file transfer summaries, exceptions with stack traces.
- GUI errors show a clear message with a **Show details** button and the log path; no raw tracebacks to the user by default.
- Typical error cases to handle explicitly: authentication failure, host unreachable/timeouts, host key mismatch, permission denied on remote path, disk quota exceeded (upload fails), `sbatch` rejection (invalid partition/resources), config errors.
- The app never exits on a network error; operations fail gracefully and can be retried.

---

## 13. Packaging and deployment

- Run as `python hpc_submit.py` and `python hpc_monitor.py` initially.
- `requirements.txt` pinned for Python 3.8.
- Optional later: a PyInstaller one-folder build for Windows with the Jinja2 template bundled as a data file. (Packaging style to be confirmed.)

---

## 14. Delivery phases

| Phase | Content |
|---|---|
| **1: Core and submit** | paths, logging, config load/validation, SSH/SFTP wrapper with host key handling, connection test, Slurm wrapper, sbatch template, validation, SFTP folder browser, Submit form, job records |
| **2: Monitor** | squeue/sacct merge, table with filters, refresh, watch/view logs, terminate, retrieval with patterns, clone/resubmit, presets, notifications, solver catalog sync |
| **3: Later** | auto-retrieve, post-job hook (when confirmed), background/tray notifications |

Within Phase 1, the recommended coding order is: `paths` → `logging_setup` → `config` → `ssh_client` → `sftp_ops` → `slurm` → `jobscript` → `validation` → `jobstore` → GUI.

---

## 15. Acceptance criteria (summary)

1. A fresh install creates the appdata structure and a template config; invalid config shows all errors.
2. Connection test verifies network, host key, auth, SFTP, Slurm commands and configured partitions.
3. A job can be submitted for each of Optistruct, Abaqus, Python script and Direct command; files are uploaded, the job ID is captured, and a record and script copy are saved.
4. Validation blocks invalid resource requests and warns about overwrites.
5. The Monitor lists active and completed jobs with correct states, merging `squeue`, local records and `sacct`.
6. Watch streams a running job's log live and stops cleanly on close; View opens a local copy.
7. Terminate asks for confirmation and cancels the job.
8. Retrieval downloads the HPC workdir honouring include/exclude patterns, with progress, cancel and retry.
9. Clone/resubmit opens the form prefilled and creates a new job record.
10. A desktop notification appears when a tracked job finishes while the Monitor is open.
11. The UI never freezes during network operations.
12. All of the above runs on Python 3.8 on Windows.

---

## 16. Open items to confirm before or during coding

1. **Post-job hook:** what should it do, when should it run (after manual retrieve, on completion), and should it be global or per solver?
2. **Exact solver commands and module names** for OptiStruct and Abaqus on your cluster (and whether MPI/`-np` options are used), plus the executable paths if modules are not used.
3. **Monitor file** for Python and Direct command jobs: assumed none.
4. **Two launchers vs one app with tabs:** this spec assumes two launchers sharing the core, with the Monitor opening the Submit form for clone.
5. **Password storage:** this spec follows your instruction to allow a plaintext password in the config; `keyring` and `prompt` are optional alternatives.
6. **Packaging:** whether a PyInstaller `.exe` is wanted later.
7. **`sacct` availability** on your cluster (job accounting enabled?), which decides how detailed the completed-job info can be.