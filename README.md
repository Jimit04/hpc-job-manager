# HPC Job Manager

A Windows desktop application for submitting and monitoring Slurm jobs on a
configured HPC cluster. It uses SSH for remote commands and SFTP for file
transfer.

## How to use

### Requirements and installation

- Windows
- Python 3.8 or newer

Create and activate a virtual environment, then install the dependencies:

```powershell
py -3.8 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

### Configure the HPC connection

On first launch the application creates
`%APPDATA%\HPCJobManager\config.yaml` with starter settings. Open that file and
set the SSH host, username, authentication method, at least one Slurm
partition, and the solver(s) and version(s) available on your cluster.
Connection and partition values are intentionally not guessed. Keep passwords
and other credentials out of this repository.

For SSH key authentication, set `connection.auth_method` to `key` and provide
`connection.key_path`. For password authentication, use the password prompt
(`connection.auth_method: password` and `connection.password_storage: prompt`)
or configure password storage deliberately; storing a password directly in
the YAML file is plaintext.

The application asks you to verify an unknown SSH host-key fingerprint before
trusting it. Verify the fingerprint with your HPC administrator; changed host
keys are rejected.

### Start the application

Run either command from the repository root:

```powershell
python hpc_submit.py
python hpc_monitor.py
```

### Open an HPC terminal

Choose **Tools > Open HPC terminal** to open an interactive SSH shell in a
separate Windows console. The app verifies the connection first and the
terminal uses the same trusted-host database and configured SSH host, port,
username, and authentication method. The terminal stays open if SSH exits so
you can inspect errors or retry. Windows OpenSSH Client must be installed.
Passwords and key passphrases are prompted for by the SSH clients and are not
passed as command-line arguments; password authentication may prompt once in
the app and again in the terminal.

### Submit a job

The Submit window is a single form. Choose the required local work directory,
the HPC work directory (or leave it blank to create a new job-named folder
under HPC home), solver/version, partition, and resource values. Select the
primary input file and review or edit the suggested job name.

Choose **Local** to select input files from the local work directory; they are
uploaded to the HPC work directory before submission. Choose **HPC** to browse
for files already under the selected HPC work directory; these files are used
in place and are not uploaded. The input list shows paths relative to its
respective work directory. Changing the HPC work directory after selecting
HPC inputs requires selecting those inputs again.

Custom solver commands accept multiple lines. Review the job summary, test the
connection or preview the generated Slurm script if needed, then select
**Submit** and confirm. Local input uploads run concurrently, up to four files
at a time. For configured solvers, the optional **Additional solver
arguments** field appends extra options to the generated solver invocation.
The **Direct command** solver continues to use its multiline **Custom command**
field.

### Monitor and retrieve jobs

Use the **Monitor jobs** view to refresh and filter the job list. Open a row's
**Actions** menu (or right-click the row) to access actions for that specific
job, including cancel, log viewing, monitor watching, retrieval, cloning, and
local-record removal when applicable. The table includes allocated CPUs when
Slurm reports them. **Watch other file** lets you browse the job's HPC working
directory, select a file, and follow its updates. Retrieval supports
include/exclude patterns and overwrite policies, shows progress, and can be
cancelled or retried for failed files. Retrieval patterns support the
`{input_stem}` placeholder, which is replaced with the main input filename
without its extension (for example, `{input_stem}*`). Downloads run
concurrently, up to four files at a time. **Watch Slurm log** follows new
output with a two-second refresh; **View Slurm log** downloads and opens a
snapshot. Cloning a local job opens a prefilled Submit form with a new job name.
Local-input jobs use a blank HPC directory, so the next submission uses a
separate work directory; HPC-input jobs retain their selected HPC work
directory and existing input paths.

To clear space, choose **HPC cleanup** beside **Refresh**, check one or more
folders in the HPC directory browser, and choose **Select checked folders**.
Each folder row shows its recursive regular-file count and total size; you can
navigate into subfolders and keep selections from different locations.
The app shows the combined regular-file count and total size before deleting
the selected directories and their contents. Cleanup is blocked if any selected
path overlaps a recorded active or unknown-state job directory; if a selected
directory changes after confirmation, cleanup stops and asks you to review the
inventory again.

Desktop notifications are enabled by default and appear when Monitor detects a
state change for a locally recorded job. Change `defaults.notifications` in
`config.yaml` to `false` to disable them. Detection follows the Monitor polling
interval.

The application stores configuration, trusted host keys, job records, scripts,
logs, and temporary downloads under `%APPDATA%\HPCJobManager\`.

## Current features

- Submit Slurm jobs with form validation, resource checks, script preview,
  solver/version selection, and connection testing.
- Choose multiple local input files to upload or existing files under an HPC
  work directory to use in place; choose one as the main input file.
- Enter multiline custom solver commands.
- Append optional extra arguments to configured solver commands.
- Browse and create HPC work directories through SFTP; create a job-named
  work directory automatically when none is specified.
- Upload job inputs concurrently (up to four files).
- Keep local job records and combine them with live Slurm queue and accounting
  status.
- Filter jobs, cancel active jobs, and remove local records without deleting
  HPC files.
- Clone local job settings into a new submission form and submit into a new
  job-named HPC directory.
- Retrieve completed-job work directories recursively with solver patterns,
  overwrite options, progress, cancellation, and retry of failed files;
  download up to four files concurrently.
- Clean a selected HPC directory after showing its file count and total size
  for confirmation; nested contents and the selected directory are removed.
- Download and open a job's Slurm output file.
- Follow live Slurm output in the GUI using bounded SFTP reads.
- Watch a solver monitor file in the GUI, refreshing it every five seconds.
- Show Windows desktop toast notifications when Monitor detects a job-state
  transition.
- Open an interactive HPC shell in a separate Windows console using the
  configured SSH connection and trusted host keys.
- Enforce explicit SSH host-key trust and log application activity.

## Upcoming features

- Optional automatic retrieval on job completion and post-job hooks.

The application currently targets Windows, Slurm, and one configured HPC
cluster. Job arrays, job dependencies, quota display, automatic HPC directory
cleanup on job completion, and Linux/macOS support are outside the current scope.
