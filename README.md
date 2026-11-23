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

### Submit a job

1. Choose a local work directory and an HPC work directory. Use **Browse** to
   navigate the HPC filesystem over SFTP, or create a folder from the browser.
2. Select a solver, version, partition, and resource values.
3. Add one or more files under **Input files** and select the primary file
   under **Main input**. All files in the list are uploaded.
4. Enter a job name, or load a saved per-solver preset. Use **Save** and
   **Delete** beside the preset list to manage reusable resource and command
   settings.
5. Test the connection if needed and preview the generated Slurm script.
6. Select **Submit** and confirm the submission.

If the HPC work directory is blank, submission creates a new directory named
after the job under the HPC account's home directory. Input files are uploaded
concurrently, up to four files at a time.

### Monitor and retrieve jobs

Use the **Monitor jobs** view to refresh and filter the job list. Select a job
to cancel it, remove its local record, view its Slurm output, watch its solver
monitor file, or retrieve files from a completed job. Retrieval supports
include/exclude patterns and overwrite policies, shows progress, and can be
cancelled or retried for failed files. Downloads run concurrently, up to four
files at a time. **Watch Slurm log** follows new output with a two-second
refresh; **View Slurm log** downloads and opens a snapshot. Cloning a local job
opens a prefilled Submit form with a new job name and a blank HPC directory, so
the next submission uses a separate work directory.

Desktop notifications are enabled by default and appear when Monitor detects a
state change for a locally recorded job. Change `defaults.notifications` in
`config.yaml` to `false` to disable them. Detection follows the Monitor polling
interval.

The application stores configuration, trusted host keys, job records, scripts,
logs, and temporary downloads under `%APPDATA%\HPCJobManager\`.

## Current features

- Submit Slurm jobs with form validation, resource checks, script preview,
  solver/version selection, and connection testing.
- Add multiple input files and choose one as the main input file.
- Browse and create HPC work directories through SFTP; create a job-named
  work directory automatically when none is specified.
- Upload job inputs concurrently (up to four files).
- Keep local job records and combine them with live Slurm queue and accounting
  status.
- Save, load, and delete reusable solver-specific presets for version,
  partition, resources, and custom command.
- Filter jobs, cancel active jobs, and remove local records without deleting
  HPC files.
- Clone local job settings into a new submission form and submit into a new
  job-named HPC directory.
- Retrieve completed-job work directories recursively with solver patterns,
  overwrite options, progress, cancellation, and retry of failed files;
  download up to four files concurrently.
- Download and open a job's Slurm output file.
- Follow live Slurm output in the GUI using bounded SFTP reads.
- Watch a solver monitor file in the GUI, refreshing it every five seconds.
- Show Windows desktop toast notifications when Monitor detects a job-state
  transition.
- Enforce explicit SSH host-key trust and log application activity.

## Upcoming features

- Optional automatic retrieval on job completion and post-job hooks.

The application currently targets Windows, Slurm, and one configured HPC
cluster. Job arrays, job dependencies, quota display, automatic HPC directory
cleanup, and Linux/macOS support are outside the current scope.
