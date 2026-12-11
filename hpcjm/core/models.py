"""Typed data structures shared by the core and user interface."""

from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Union


InputPath = Union[Path, PurePosixPath]


@dataclass
class JobSpec:
    job_name: str
    solver: str
    solver_version: str
    partition: str
    nodes: int
    tasks_per_node: int
    threads: int
    local_workdir: Path
    hpc_workdir: str
    input_files: List[InputPath] = field(default_factory=list)
    main_input_file: Optional[InputPath] = None
    custom_command: str = ""
    additional_solver_arguments: str = ""
    auto_retrieve: bool = False
    input_source: str = "local"

    @property
    def total_tasks(self) -> int:
        return self.nodes * self.tasks_per_node

    @property
    def total_cpus(self) -> int:
        return self.total_tasks * self.threads


@dataclass
class JobRecord:
    job_id: str
    job_name: str
    submitted_at: str
    solver: str
    solver_version: str
    partition: str
    nodes: int
    tasks_per_node: int
    threads: int
    command: str
    local_workdir: str
    hpc_workdir: str
    input_files: List[str] = field(default_factory=list)
    main_input_file: str = ""
    input_source: str = "local"
    monitor_file: str = ""
    additional_solver_arguments: str = ""
    cpus: str = ""
    slurm_out: str = ""
    slurm_err: str = ""
    auto_retrieve: bool = False
    state: str = "PENDING"
    state_updated_at: str = ""
    exit_code: Optional[str] = None
    elapsed: Optional[str] = None
    end_time: Optional[str] = None
    retrieved: bool = False
    retrieved_at: Optional[str] = None
    notified: bool = False
    notes: str = ""
    schema_version: int = 1

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "JobRecord":
        """Create a record from JSON data, rejecting unsupported schemas."""
        if data.get("schema_version", 1) != 1:
            raise ValueError("Unsupported job record schema version.")
        values = dict(data)
        values.pop("schema_version", None)
        values.pop("additional_files", None)
        return cls(**values)

    def to_dict(self) -> Dict[str, Any]:
        """Return the JSON-serializable job record."""
        return asdict(self)
