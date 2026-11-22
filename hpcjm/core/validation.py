"""Submit-form validation independent of Tkinter."""

import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
import logging

from hpcjm.core.models import JobSpec


JOB_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
LARGE_FILE_WARNING_BYTES = 500 * 1024 * 1024


@dataclass
class ValidationResult:
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return not self.errors


def validate_job_spec(
    spec: JobSpec,
    config: Dict[str, Any],
    remote_existing_files: Optional[Iterable[str]] = None,
) -> ValidationResult:
    """Validate form data and return all errors and non-blocking warnings."""
    result = ValidationResult()
    solvers = config.get("solvers", {})
    partitions = config.get("partitions", [])
    solver = solvers.get(spec.solver) if isinstance(solvers, dict) else None
    partition = next(
        (
            item for item in partitions
            if isinstance(item, dict) and item.get("name") == spec.partition
        ),
        None,
    )

    local_workdir = Path(spec.local_workdir)
    if not str(spec.local_workdir) or not local_workdir.is_dir():
        result.errors.append("Local work directory does not exist.")
    if spec.hpc_workdir and not _is_safe_absolute_posix_path(spec.hpc_workdir):
        result.errors.append(
            "HPC work directory must be an absolute POSIX path without '..', "
            "or be left blank to create a job directory under the HPC home."
        )

    if solver is None:
        result.errors.append("Selected solver is not configured.")
        solver = {}
    versions = solver.get("versions", {})
    if not isinstance(versions, dict) or spec.solver_version not in versions:
        result.errors.append("Selected solver version is not configured.")

    if partition is None:
        result.errors.append("Selected partition is not configured.")
    else:
        max_nodes = partition.get("max_nodes", 0)
        cores_per_node = partition.get("cores_per_node", 0)
        logging.debug(
            "Partition %s: max_nodes=%s, cores_per_node=%s",)
        if not _positive_integer(max_nodes) or not _positive_integer(cores_per_node):
            result.errors.append("Selected partition has invalid resource limits.")
        if not _positive_integer(spec.nodes):
            result.errors.append("Nodes must be a positive integer.")
        elif _positive_integer(max_nodes) and spec.nodes > max_nodes:
            result.errors.append("Nodes exceed the partition maximum.")
        if not _positive_integer(spec.tasks_per_node):
            result.errors.append("Tasks per node must be a positive integer.")
        if not _positive_integer(spec.threads):
            result.errors.append("Threads per task must be a positive integer.")
        if (
            _positive_integer(spec.tasks_per_node)
            and _positive_integer(spec.threads)
            and _positive_integer(cores_per_node)
            and spec.tasks_per_node * spec.threads > cores_per_node
        ):
            result.errors.append(
                "Tasks per node multiplied by threads exceeds cores per node."
            )

    input_files = list(spec.input_files)

    is_direct_command = spec.solver == "command"
    if not input_files and not is_direct_command:
        result.errors.append("At least one input file is required.")
    if is_direct_command and not spec.custom_command.strip():
        result.errors.append("Custom command cannot be empty.")

    all_files = []
    existing_input_paths = set()
    for source in input_files:
        path = Path(source)
        if path.is_file():
            existing_input_paths.add(_normalized_local_path(path))

    for source in input_files:
        path = Path(source)
        if not path.is_file():
            result.errors.append("File does not exist: {0}".format(path))
            continue
        all_files.append(path)
        try:
            if path.stat().st_size > LARGE_FILE_WARNING_BYTES:
                result.warnings.append(
                    "Large file may take time to upload: {0}".format(path.name)
                )
        except OSError:
            result.errors.append("Could not read file metadata: {0}".format(path))

    if spec.main_input_file is not None:
        if (
            _normalized_local_path(Path(spec.main_input_file))
            not in existing_input_paths
        ):
            result.errors.append("Main input file must be in the input file list.")
    elif input_files and not is_direct_command:
        result.errors.append("Select a main input file.")

    remote_targets: Dict[str, Path] = {}
    for path in all_files:
        target = remote_relative_path(path, local_workdir)
        existing_source = remote_targets.get(target)
        if existing_source is not None:
            result.errors.append(
                "Multiple local files map to the same remote path: {0}".format(
                    target
                )
            )
        else:
            remote_targets[target] = path

    if (
        not JOB_NAME_PATTERN.match(spec.job_name or "")
        or spec.job_name in (".", "..")
    ):
        result.errors.append(
            "Job name must be 1-64 letters, digits, dots, underscores, or hyphens."
        )
    if not isinstance(solver.get("command_template"), str) or not solver.get(
        "command_template"
    ).strip():
        result.errors.append("Solver command template is missing.")
    allowed_extensions = solver.get("input_extensions", [])
    for path in input_files:
        if (
            allowed_extensions
            and path.suffix.lower() not in
            [extension.lower() for extension in allowed_extensions]
        ):
            result.warnings.append(
                "Input extension is not listed for this solver: {0}".format(
                    path.name
                )
            )

    existing = set(remote_existing_files or [])
    overwrites = sorted(set(remote_targets).intersection(existing))
    if overwrites:
        result.warnings.append(
            "Remote files will be overwritten: {0}".format(", ".join(overwrites))
        )
    return result


def remote_relative_path(local_file: Path, local_workdir: Path) -> str:
    """Preserve local workdir-relative paths; upload other files by basename."""
    source = Path(local_file).resolve()
    root = Path(local_workdir).resolve()
    try:
        relative = source.relative_to(root)
    except ValueError:
        relative = Path(source.name)
    return relative.as_posix()


def _normalized_local_path(path: Path) -> str:
    return str(path.resolve()).casefold()


def _positive_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_safe_absolute_posix_path(value: str) -> bool:
    if not isinstance(value, str) or not value.startswith("/") or "\x00" in value:
        return False
    return (
        not any(part == ".." for part in value.split("/"))
        and posixpath.normpath(value) == value
    )
