"""End-to-end job submission orchestration, independent of Tkinter."""

import logging
import posixpath
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from hpcjm.core.jobscript import build_command, render_job_script
from hpcjm.core.jobstore import JobStore
from hpcjm.core.models import JobRecord, JobSpec
from hpcjm.core.sftp_ops import (
    create_directory,
    get_remote_home_directory,
    make_directory_tree,
    remote_child_path,
    upload_file,
)
from hpcjm.core.slurm import SlurmClient, SlurmError
from hpcjm.core.validation import remote_relative_path, validate_job_spec


LOGGER = logging.getLogger("hpcjm")


class SubmissionError(RuntimeError):
    """Raised with a clear step and details when submission fails."""

    def __init__(
        self,
        step: str,
        message: str,
        job_id: str = "",
        script_path: Path = None,
    ) -> None:
        self.step = step
        self.job_id = job_id
        self.script_path = script_path
        super().__init__(message)


def submit_job(
    spec: JobSpec,
    config: Dict[str, Any],
    connection,
    store: JobStore,
    progress=None,
) -> JobRecord:
    """Validate, upload and submit a job, then persist its local record."""

    def report(message: str) -> None:
        if progress is not None:
            progress(message)

    validation = validate_job_spec(spec, config)
    if validation.errors:
        raise SubmissionError(
            "validation",
            "Submission blocked:\n- " + "\n- ".join(validation.errors),
        )
    job_workdir = spec.hpc_workdir
    create_new_workdir = not job_workdir
    if not job_workdir:
        report_message = "Connecting to determine the HPC home directory..."
        if progress is not None:
            progress(report_message)
        connection.connect()
        remote_home = get_remote_home_directory(connection)
        job_workdir = remote_child_path(remote_home, spec.job_name)
    effective_spec = replace(spec, hpc_workdir=job_workdir)
    validation = validate_job_spec(effective_spec, config)
    if validation.errors:
        raise SubmissionError(
            "validation",
            "Submission blocked:\n- " + "\n- ".join(validation.errors),
        )
    solver = config["solvers"][spec.solver]
    version = solver["versions"][spec.solver_version]
    script = render_job_script(effective_spec, solver, version)
    command = build_command(spec, solver, version)
    temporary_script = Path(config["_paths"]["temp"]) / (
        spec.job_name + ".sbatch"
    )
    with temporary_script.open("w", encoding="utf-8", newline="\n") as script_file:
        script_file.write(script)
    preserve_temporary_script = False

    try:
        report("Connecting to HPC...")
        connection.connect()
        report("Creating remote work directory...")
        if create_new_workdir:
            create_directory(connection, job_workdir)
        else:
            make_directory_tree(connection, job_workdir)
        local_root = Path(spec.local_workdir)
        files = list(spec.input_files)
        total_files = len(files) + 1
        for index, local_file in enumerate(files, 1):
            relative = remote_relative_path(Path(local_file), local_root)
            remote_file = posixpath.join(job_workdir, relative)
            report("Uploading {0} ({1}/{2})".format(
                Path(local_file).name, index, total_files
            ))
            upload_file(connection, Path(local_file), remote_file)

        script_name = spec.job_name + ".sbatch"
        remote_script = posixpath.join(job_workdir, script_name)
        report("Uploading batch script...")
        upload_file(connection, temporary_script, remote_script)

        report("Submitting job to Slurm...")
        try:
            job_id = SlurmClient(connection).submit(job_workdir, script_name)
        except Exception as exc:
            preserve_temporary_script = True
            details = str(exc)
            if isinstance(exc, SlurmError):
                details = "\n".join(
                    part for part in (exc.stdout, exc.stderr) if part
                ) or details
            raise SubmissionError(
                "sbatch",
                details,
                script_path=temporary_script,
            )

        submitted_at = datetime.now().isoformat(timespec="seconds")
        input_names = [
            remote_relative_path(Path(path), local_root)
            for path in spec.input_files
        ]
        monitor_template = solver.get("monitor_file", "")
        monitor_values = {
            "executable": version.get("executable", ""),
            "input_file": (
                Path(spec.main_input_file).name if spec.main_input_file else ""
            ),
            "input_stem": (
                Path(spec.main_input_file).stem if spec.main_input_file else ""
            ),
            "job_name": spec.job_name,
            "nodes": spec.nodes,
            "tasks_per_node": spec.tasks_per_node,
            "threads": spec.threads,
            "total_tasks": spec.total_tasks,
            "total_cpus": spec.total_cpus,
            "custom_command": spec.custom_command,
        }
        try:
            monitor_file = monitor_template.format_map(monitor_values)
        except (KeyError, ValueError) as exc:
            preserve_temporary_script = True
            raise SubmissionError(
                "record",
                "Job {0} was submitted, but its local record could not be "
                "prepared: {1}".format(job_id, exc),
                job_id=job_id,
                script_path=temporary_script,
            )

        record = JobRecord(
            job_id=job_id,
            job_name=spec.job_name,
            submitted_at=submitted_at,
            solver=spec.solver,
            solver_version=spec.solver_version,
            partition=spec.partition,
            nodes=spec.nodes,
            tasks_per_node=spec.tasks_per_node,
            threads=spec.threads,
            command=command,
            local_workdir=str(spec.local_workdir),
            hpc_workdir=job_workdir,
            input_files=input_names,
            main_input_file=(
                remote_relative_path(spec.main_input_file, local_root)
                if spec.main_input_file else ""
            ),
            monitor_file=monitor_file,
            slurm_out="slurm-{0}.out".format(job_id),
            slurm_err="slurm-{0}.err".format(job_id),
            auto_retrieve=spec.auto_retrieve,
            state="PENDING",
            state_updated_at=submitted_at,
        )
        try:
            store.save(record)
            store.save_script(job_id, script)
        except OSError as exc:
            preserve_temporary_script = True
            LOGGER.exception("Job %s submitted but local persistence failed", job_id)
            raise SubmissionError(
                "record",
                "Job {0} was submitted, but its local record could not be saved: "
                "{1}".format(job_id, exc),
                job_id=job_id,
                script_path=temporary_script,
            )
        report("Job {0} submitted successfully.".format(job_id))
        return record
    finally:
        if not preserve_temporary_script and temporary_script.exists():
            try:
                temporary_script.unlink()
            except OSError:
                LOGGER.warning("Could not remove temporary script %s", temporary_script)
