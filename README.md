# HPC Job Manager

A Windows desktop application for submitting and monitoring Slurm jobs on a
single HPC cluster. The planned application uses Python and Tkinter, with SSH
and SFTP for file transfer and remote commands.

> **Current status:** the shared core now includes configuration and form
> validation, explicit SSH host-key handling, SFTP file primitives, Slurm
> command wrappers, sbatch script rendering, and atomic local job records.
> Submit now validates jobs, previews scripts, uploads selected files and
> submits to Slurm. Monitor refreshes and merges local records with live Slurm
> status, can cancel jobs, and can retrieve completed-job files using solver
> include/exclude patterns and an overwrite policy. Upload and retrieval run
> up to four file transfers concurrently. It can download and open
> Slurm output and solver monitor files; solver monitor files refresh every five
> seconds while watched. Submit includes an SFTP directory
> browser for selecting and creating remote work directories. Live log
> watching, clone/resubmit, presets, and notifications are still pending.

## Requirements

- Windows
- Python 3.8 or newer (the implementation is intended to remain compatible
  with Python 3.8)

Tkinter is included with the standard Windows Python installer. Install the
Python dependencies from the repository root:

```powershell
py -3.8 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

## First run

Start either launcher from the repository root:

```powershell
python hpc_submit.py
python hpc_monitor.py
```

If another desktop application's Python environment is used to launch
`hpcjm_runner.py`, the runner starts the Monitor in a separate Python process.
Closing the Monitor exits that child process without closing the host
application. If the host's `sys.executable` is not a regular Python executable,
set `HPCJM_PYTHON` to the Python executable where this project's dependencies
are installed.

On first launch, the application creates
`%APPDATA%\HPCJobManager\` with its config, logs, jobs, scripts, presets,
cache, and temporary-download directories. It also writes `config.yaml`.
Because connection settings are intentionally left blank, the initial
configuration validation asks you to open the file and set the connection
details before using the application.

The provided connection information contains two different addresses
(`10.4.0.90` and `10.4.0.70`). Confirm which address is the SSH/SFTP endpoint
with your HPC administrator, then set `connection.host` in `config.yaml`.
Set `connection.username` and `connection.key_path` for your account and SSH
key, and add the actual partition and solver settings for your cluster. The
starter does not guess cluster partitions or solver/module versions. Do not put
credentials in this README, source code, job records, or sbatch scripts.
Password authentication can use a prompt callback or a password in config.
Windows user-profile app data is normally private to your account, but storing
a plaintext password there carries risk.

Restart the launcher after editing the config. From Submit, choose the local
work directory, HPC directory, solver/version, resource settings, and files.
Preview the generated script or test the SSH/SFTP/Slurm connection before
submitting. Monitor refreshes on the configured interval and supports job
cancellation and removing local records.

On the Submit screen, add one or more files under **Input files**, then choose
the primary file in **Main input**. All files in the Input files list are
uploaded; **Job name** is editable and defaults to the primary file name.
If **HPC work directory** is blank when you submit, the app creates a new
directory named after the job under your HPC account's home directory.

## Configuration

The YAML config follows the schema and solver examples in [project.md](project.md).
It includes connection settings, resource partitions, solver presets, and
default directories. The application validates required connection values,
partitions, solver versions, and command-template placeholders, and reports
all detected problems together.

The application data directory is:

```text
%APPDATA%\HPCJobManager\
```

It contains:

```text
config.yaml
known_hosts
presets\
jobs\
scripts\
cache\
temp\
logs\app.log
```

## Development

Run the focused unit tests with:

```powershell
python -m unittest discover -s tests -v
```

The detailed requirements and delivery phases are in [project.md](project.md).
Submission, basic monitoring, recursive retrieval, static Slurm log viewing,
five-second monitor-file watching, and the SFTP work-directory browser are implemented, but the
end-to-end acceptance criteria are not complete. In particular, live log
watching, clone/resubmit, per-solver presets, and desktop notifications remain
to be implemented.

## Security

- No supplied password is included in this repository or starter config.
- The UI displays the presented fingerprint for unknown host keys and asks for
  explicit confirmation. Verify it with HPC IT before accepting it; changed
  keys are rejected.
- Remote command logging intentionally omits command text to avoid recording
  user-provided secrets.
- If an actual password was shared in an unintended place, rotate it through
  the HPC account process before using it.
