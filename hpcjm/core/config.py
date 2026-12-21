"""YAML configuration defaults, loading, and validation."""

from pathlib import Path
from string import Formatter
from typing import Any, Dict, List, Optional, Set

import yaml


DEFAULT_CONFIG = {
    "version": 1,
    "connection": {
        "host": "",
        "port": 22,
        "username": "",
        "auth_method": "key",
        "key_path": "",
        "key_passphrase": "",
        "password_storage": "prompt",
        "connect_timeout_s": 15,
        "command_timeout_s": 30,
    },
    "defaults": {
        "local_workdir": "",
        "hpc_workdir": "",
        "poll_interval_s": 30,
        "notifications": True,
        "log_tail_lines": 200,
    },
    "partitions": [],
    "solvers": {
        "command": {
            "display_name": "Direct command",
            "versions": {"-": {"env_setup": [], "executable": ""}},
            "input_extensions": [],
            "command_template": "{custom_command}",
            "monitor_file": "",
            "retrieve": {"include": ["*"], "exclude": []},
        },
    },
    "hooks": {"post_job": None},
    "catalog": {"remote_path": ""},
}

ALLOWED_PLACEHOLDERS = {
    "executable",
    "input_file",
    "input_stem",
    "job_name",
    "nodes",
    "tasks_per_node",
    "threads",
    "total_tasks",
    "total_cpus",
    "custom_command",
}


class ConfigError(ValueError):
    """Raised when the config cannot be loaded or is invalid."""

    def __init__(self, issues: List[str]) -> None:
        self.issues = issues
        super().__init__("\n".join(issues))


def write_default_config(config_path: Path) -> None:
    """Write a starter YAML config without credentials or a guessed host."""
    config_path.parent.mkdir(parents=True, exist_ok=True)
    with config_path.open("w", encoding="utf-8", newline="\n") as config_file:
        yaml.safe_dump(DEFAULT_CONFIG, config_file, sort_keys=False)


def load_config(config_path: Path) -> Dict[str, Any]:
    """Load a YAML config and raise ConfigError containing every issue."""
    try:
        with config_path.open("r", encoding="utf-8") as config_file:
            config = yaml.safe_load(config_file)
    except yaml.YAMLError:
        raise ConfigError(
            ["Could not parse config file YAML syntax. Check its formatting."]
        )
    except OSError as exc:
        raise ConfigError(["Could not read config file: {0}".format(exc)])

    if not isinstance(config, dict):
        raise ConfigError(["The config root must be a YAML mapping."])

    issues = validate_config(config)
    if issues:
        raise ConfigError(issues)
    return config


def validate_config(config: Dict[str, Any]) -> List[str]:
    """Return all currently detectable config issues."""
    issues = []
    defaults = config.get("defaults", {})
    if not isinstance(defaults, dict):
        issues.append("defaults must be a mapping.")
    elif (
        "notifications" in defaults
        and not isinstance(defaults["notifications"], bool)
    ):
        issues.append("defaults.notifications must be true or false.")

    connection = config.get("connection")
    if not isinstance(connection, dict):
        issues.append("connection must be a mapping.")
        connection = {}

    if not connection.get("host"):
        issues.append("connection.host is required.")
    if not connection.get("username"):
        issues.append("connection.username is required.")
    auth_method = connection.get("auth_method", "key")
    if auth_method not in ("key", "password"):
        issues.append("connection.auth_method must be 'key' or 'password'.")
    port = connection.get("port", 22)
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        issues.append("connection.port must be an integer between 1 and 65535.")
    if auth_method == "password":
        storage = connection.get("password_storage", "prompt")
        if storage not in ("config", "prompt"):
            issues.append(
                "connection.password_storage must be 'config' or 'prompt'."
            )
        elif storage == "config":
            password = connection.get("password")
            if not isinstance(password, str) or not password:
                issues.append(
                    "connection.password is required when password_storage "
                    "is 'config'."
                )
    for timeout_field in ("connect_timeout_s", "command_timeout_s"):
        timeout = connection.get(timeout_field, 30)
        if (
            not isinstance(timeout, int)
            or isinstance(timeout, bool)
            or timeout < 1
        ):
            issues.append(
                "connection.{0} must be a positive integer.".format(timeout_field)
            )

    partitions = config.get("partitions")
    if not isinstance(partitions, list) or not partitions:
        issues.append("At least one partition is required.")
        partitions = []

    partition_names = set()
    for index, partition in enumerate(partitions):
        label = "partitions[{0}]".format(index)
        if not isinstance(partition, dict):
            issues.append("{0} must be a mapping.".format(label))
            continue
        name = partition.get("name")
        if not name:
            issues.append("{0}.name is required.".format(label))
        elif name in partition_names:
            issues.append("Partition names must be unique: {0}.".format(name))
        else:
            partition_names.add(name)
        for field in ("cores_per_node", "max_nodes"):
            value = partition.get(field)
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                issues.append("{0}.{1} must be an integer of at least 1.".format(
                    label, field
                ))

    solvers = config.get("solvers")
    if not isinstance(solvers, dict) or not solvers:
        issues.append("At least one solver is required.")
        solvers = {}

    for solver_key, solver in solvers.items():
        label = "solvers.{0}".format(solver_key)
        if not isinstance(solver, dict):
            issues.append("{0} must be a mapping.".format(label))
            continue
        versions = solver.get("versions")
        if not isinstance(versions, dict) or not versions:
            issues.append("{0} must define at least one version.".format(label))
        command_template = solver.get("command_template")
        if not isinstance(command_template, str) or not command_template.strip():
            issues.append("{0}.command_template must be non-empty.".format(label))
        else:
            issues.extend(_placeholder_issues(
                command_template, "{0}.command_template".format(label)
            ))
        monitor_file = solver.get("monitor_file", "")
        if isinstance(monitor_file, str) and monitor_file:
            issues.extend(_placeholder_issues(
                monitor_file, "{0}.monitor_file".format(label)
            ))
        retrieval = solver.get("retrieve", {})
        if not isinstance(retrieval, dict):
            issues.append("{0}.retrieve must be a mapping.".format(label))
            continue
        for field, default in (("include", ["*"]), ("exclude", [])):
            patterns = retrieval.get(field, default)
            pattern_label = "{0}.retrieve.{1}".format(label, field)
            if not isinstance(patterns, list):
                issues.append("{0} must be a list.".format(pattern_label))
                continue
            if field == "include" and not patterns:
                issues.append(
                    "{0} must contain at least one pattern.".format(
                        pattern_label
                    )
                )
            for index, pattern in enumerate(patterns):
                item_label = "{0}[{1}]".format(pattern_label, index)
                if not isinstance(pattern, str) or not pattern:
                    issues.append("{0} must be a non-empty string.".format(
                        item_label
                    ))
                    continue
                issues.extend(_placeholder_issues(
                    pattern, item_label, {"input_stem"}
                ))

    return issues


def _placeholder_issues(
    template: str,
    label: str,
    allowed_placeholders: Optional[Set[str]] = None,
) -> List[str]:
    issues = []
    allowed = (
        ALLOWED_PLACEHOLDERS
        if allowed_placeholders is None else allowed_placeholders
    )
    try:
        parsed_fields = list(Formatter().parse(template))
        placeholders: Set[str] = {
            field_name for _, field_name, _, _ in parsed_fields
            if field_name is not None
        }
    except ValueError as exc:
        return ["{0} has invalid formatting: {1}".format(label, exc)]

    if allowed_placeholders is not None and any(
        format_spec or conversion
        for _, field_name, format_spec, conversion in parsed_fields
        if field_name is not None
    ):
        issues.append(
            "{0} placeholders do not support format specifiers or "
            "conversions.".format(label)
        )
    unknown = sorted(placeholders - allowed)
    if unknown:
        issues.append(
            "{0} contains unknown placeholder(s): {1}.".format(
                label, ", ".join(unknown)
            )
        )
    return issues
