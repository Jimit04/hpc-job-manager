"""Slurm batch-script rendering."""

import re
import shlex
import posixpath
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Optional

from jinja2 import Environment, StrictUndefined

from hpcjm.core.models import JobSpec
from hpcjm.core.validation import remote_relative_path


SAFE_SCHEDULER_TOKEN = re.compile(r"^[A-Za-z0-9_.-]+$")
DEFAULT_TEMPLATE_PATH = (
    Path(__file__).resolve().parents[2] / "templates" / "sbatch.sh.j2"
)


def render_job_script(
    spec: JobSpec,
    solver_config: Dict[str, Any],
    version_config: Dict[str, Any],
    template_path: Optional[Path] = None,
) -> str:
    """Render a UTF-8-ready, LF-only batch script for a validated job spec."""
    _validate_scheduler_token(spec.job_name, "job name")
    _validate_scheduler_token(spec.partition, "partition")
    if (
        not spec.hpc_workdir.startswith("/")
        or "\x00" in spec.hpc_workdir
        or ".." in spec.hpc_workdir.split("/")
    ):
        raise ValueError("HPC work directory must be a safe absolute POSIX path.")
    if posixpath.normpath(spec.hpc_workdir) != spec.hpc_workdir:
        raise ValueError("HPC work directory must be normalized.")
    if min(spec.nodes, spec.tasks_per_node, spec.threads) < 1:
        raise ValueError("Node, task, and thread counts must be positive.")
    command_template = solver_config.get("command_template")
    if not isinstance(command_template, str) or not command_template.strip():
        raise ValueError("Solver command_template must be non-empty.")

    command = build_command(spec, solver_config, version_config)

    template_file = template_path or DEFAULT_TEMPLATE_PATH
    template_text = template_file.read_text(encoding="utf-8")
    environment = Environment(
        undefined=StrictUndefined,
        autoescape=False,
        keep_trailing_newline=True,
    )
    template = environment.from_string(template_text)
    rendered = template.render(
        job_name=spec.job_name,
        partition=spec.partition,
        nodes=spec.nodes,
        tasks_per_node=spec.tasks_per_node,
        threads=spec.threads,
        hpc_workdir=shlex.quote(spec.hpc_workdir),
        env_setup=version_config.get("env_setup", []),
        command=command,
    )
    return rendered.replace("\r\n", "\n").replace("\r", "\n")


def build_command(
    spec: JobSpec,
    solver_config: Dict[str, Any],
    version_config: Dict[str, Any],
) -> str:
    """Render a solver command from the configured placeholders."""
    command_template = solver_config.get("command_template")
    if not isinstance(command_template, str) or not command_template.strip():
        raise ValueError("Solver command_template must be non-empty.")
    main_input = spec.main_input_file or (
        spec.input_files[0] if spec.input_files else None
    )
    input_name = ""
    if main_input:
        input_name = (
            PurePosixPath(str(main_input)).as_posix()
            if spec.input_source == "hpc"
            else remote_relative_path(
                Path(main_input), Path(spec.local_workdir)
            )
        )
    stem = PurePosixPath(input_name).stem if input_name else ""
    executable = version_config.get("executable", "")
    command_values = {
        "executable": shlex.quote(str(executable)) if executable else "",
        "input_file": shlex.quote(input_name) if input_name else "",
        "input_stem": shlex.quote(stem) if stem else "",
        "job_name": shlex.quote(spec.job_name),
        "nodes": str(spec.nodes),
        "tasks_per_node": str(spec.tasks_per_node),
        "threads": str(spec.threads),
        "total_tasks": str(spec.total_tasks),
        "total_cpus": str(spec.total_cpus),
        "custom_command": spec.custom_command,
    }
    try:
        command = command_template.format_map(command_values)
    except (KeyError, ValueError) as exc:
        raise ValueError("Invalid solver command_template: {0}".format(exc))
    if not command.strip():
        raise ValueError("Rendered job command is empty.")
    additional_arguments = spec.additional_solver_arguments.strip()
    if additional_arguments:
        command = "{0} {1}".format(command.rstrip(), additional_arguments)
    return command


def _validate_scheduler_token(value: str, label: str) -> None:
    if not value or not SAFE_SCHEDULER_TOKEN.match(value):
        raise ValueError("{0} must contain only letters, digits, dot, "
                         "underscore, and hyphen.".format(label))
