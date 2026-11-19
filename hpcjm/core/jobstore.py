"""Atomic local JSON storage for submitted jobs and batch scripts."""

import json
import os
import re
import tempfile
from pathlib import Path
from typing import List, Optional

from hpcjm.core.models import JobRecord


SAFE_JOB_ID = re.compile(r"^[A-Za-z0-9_.-]+$")


class JobStore:
    def __init__(self, jobs_directory: Path, scripts_directory: Path) -> None:
        self.jobs_directory = Path(jobs_directory)
        self.scripts_directory = Path(scripts_directory)
        self.jobs_directory.mkdir(parents=True, exist_ok=True)
        self.scripts_directory.mkdir(parents=True, exist_ok=True)

    def save(self, record: JobRecord) -> Path:
        job_path = self._job_path(record.job_id)
        self._atomic_write(
            job_path,
            json.dumps(record.to_dict(), indent=2, ensure_ascii=False) + "\n",
        )
        return job_path

    def load(self, job_id: str) -> Optional[JobRecord]:
        job_path = self._job_path(job_id)
        if not job_path.exists():
            return None
        with job_path.open("r", encoding="utf-8") as job_file:
            data = json.load(job_file)
        return JobRecord.from_dict(data)

    def load_all(self) -> List[JobRecord]:
        records = []
        for job_path in sorted(self.jobs_directory.glob("*.json")):
            with job_path.open("r", encoding="utf-8") as job_file:
                data = json.load(job_file)
            record = JobRecord.from_dict(data)
            if record.job_id != job_path.stem:
                raise ValueError(
                    "Job record filename does not match its job ID: {0}".format(
                        job_path.name
                    )
                )
            records.append(record)
        return records

    def remove(self, job_id: str) -> bool:
        job_path = self._job_path(job_id)
        if not job_path.exists():
            return False
        job_path.unlink()
        return True

    def save_script(self, job_id: str, script: str) -> Path:
        script_path = self.scripts_directory / (self._safe_job_id(job_id) + ".sbatch")
        self._atomic_write(script_path, script)
        return script_path

    def _job_path(self, job_id: str) -> Path:
        return self.jobs_directory / (self._safe_job_id(job_id) + ".json")

    @staticmethod
    def _safe_job_id(job_id: str) -> str:
        if (
            not isinstance(job_id, str)
            or not SAFE_JOB_ID.match(job_id)
            or job_id in (".", "..")
        ):
            raise ValueError("Invalid job ID for local storage.")
        return job_id

    @staticmethod
    def _atomic_write(destination: Path, contents: str) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                dir=str(destination.parent),
                prefix=destination.name + ".",
                suffix=".tmp",
                delete=False,
            ) as temporary_file:
                temporary_path = Path(temporary_file.name)
                temporary_file.write(contents)
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            os.replace(str(temporary_path), str(destination))
            temporary_path = None
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()
