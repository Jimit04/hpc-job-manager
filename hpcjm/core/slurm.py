"""Slurm command wrappers and parsers."""

import re
import shlex
import posixpath
from typing import Dict, Iterable, List, Optional


JOB_ID_PATTERN = re.compile(r"^[0-9]+$")
SBATCH_OUTPUT_PATTERN = re.compile(r"^([0-9]+)(?:;[A-Za-z0-9_.-]+)?$")
JOB_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+$")


class SlurmError(RuntimeError):
    """Raised when a Slurm command fails or returns malformed output."""

    def __init__(self, message: str, stdout: str = "", stderr: str = "") -> None:
        self.stdout = stdout
        self.stderr = stderr
        super().__init__(message)


class SlurmClient:
    """Run Slurm commands using an SSH client with an established connection."""

    def __init__(self, connection) -> None:
        self.connection = connection

    def submit(self, workdir: str, script_name: str) -> str:
        if (
            not isinstance(workdir, str)
            or not workdir.startswith("/")
            or "\x00" in workdir
            or ".." in workdir.split("/")
            or posixpath.normpath(workdir) != workdir
        ):
            raise ValueError("Working directory must be a normalized absolute path.")
        if not JOB_NAME_PATTERN.match(script_name) or not script_name.endswith(
            ".sbatch"
        ):
            raise ValueError("Script name must be a simple .sbatch filename.")
        command = "cd -- {0} && sbatch --parsable {1}".format(
            shlex.quote(workdir),
            shlex.quote(script_name),
        )
        status, stdout, stderr = self._run(command)
        if status != 0:
            raise SlurmError("sbatch failed.", stdout, stderr)
        match = SBATCH_OUTPUT_PATTERN.match(stdout.strip())
        if not match:
            raise SlurmError("sbatch returned an invalid job ID.", stdout, stderr)
        return match.group(1)

    def list_jobs(self) -> List[Dict[str, str]]:
        command = 'squeue --me -h -o "%i|%j|%T|%P|%D|%M|%V|%Z|%C"'
        status, stdout, stderr = self._run(command)
        if status != 0:
            raise SlurmError("squeue failed.", stdout, stderr)
        return parse_squeue(stdout)

    def accounting(self, job_ids: Iterable[str]) -> Dict[str, Dict[str, str]]:
        ids = list(job_ids)
        if not ids:
            return {}
        for job_id in ids:
            if not JOB_ID_PATTERN.match(job_id):
                raise ValueError("Invalid Slurm job ID: {0}".format(job_id))
        command = (
            "sacct -n -P -j {0} "
            "-o JobID,State,ExitCode,Elapsed,End,AllocCPUS"
        ).format(",".join(ids))
        status, stdout, stderr = self._run(command)
        if status != 0:
            raise SlurmError("sacct failed.", stdout, stderr)
        return parse_sacct(stdout, ids)

    def cancel(self, job_id: str) -> None:
        if not JOB_ID_PATTERN.match(job_id):
            raise ValueError("Invalid Slurm job ID: {0}".format(job_id))
        status, stdout, stderr = self._run("scancel {0}".format(job_id))
        if status != 0:
            raise SlurmError("scancel failed.", stdout, stderr)

    def test_commands(self) -> Dict[str, Dict[str, object]]:
        """Check scheduler commands and return their status/output."""
        results = {}
        for name, command in (
            ("sbatch", "sbatch --version"),
            ("squeue", "squeue --version"),
            ("sinfo", 'sinfo -h -o "%P"'),
        ):
            status, stdout, stderr = self._run(command)
            results[name] = {
                "ok": status == 0,
                "stdout": stdout,
                "stderr": stderr,
            }
        return results

    def _run(self, command: str):
        result = self.connection.run(command)
        if len(result) != 3:
            raise RuntimeError(
                "SSH command runner must return (status, stdout, stderr)."
            )
        return result


def parse_squeue(output: str) -> List[Dict[str, str]]:
    jobs = []
    for line in output.splitlines():
        if not line.strip():
            continue
        fields = line.rstrip("\r\n").split("|", 8)
        if len(fields) != 9:
            raise ValueError("Malformed squeue line: expected 9 fields.")
        job_id, name, state, partition, nodes, elapsed, submitted, workdir, cpus = fields
        jobs.append({
            "job_id": job_id,
            "job_name": name,
            "state": state,
            "partition": partition,
            "nodes": nodes,
            "elapsed": elapsed,
            "submitted_at": submitted,
            "hpc_workdir": workdir,
            "cpus": _normalize_cpu_count(cpus),
        })
    return jobs


def parse_sacct(
    output: str, requested_job_ids: Iterable[str]
) -> Dict[str, Dict[str, str]]:
    requested = set(requested_job_ids)
    results = {}
    for line in output.splitlines():
        if not line.strip():
            continue
        fields = line.rstrip("\r\n").split("|")
        if len(fields) < 6:
            raise ValueError("Malformed sacct line: expected at least 6 fields.")
        job_id, state, exit_code, elapsed, end_time, cpus = fields[:6]
        if job_id not in requested:
            continue
        if not state:
            raise ValueError("Malformed sacct line: state field is empty.")
        results[job_id] = {
            "state": state.split()[0].rstrip("+"),
            "exit_code": exit_code,
            "elapsed": elapsed,
            "end_time": end_time,
            "cpus": _normalize_cpu_count(cpus),
        }
    return results


def _normalize_cpu_count(value: str) -> str:
    stripped = str(value or "").strip()
    if stripped.isdigit():
        return str(int(stripped))
    return ""
