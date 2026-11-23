"""Atomic storage for reusable, per-solver submission presets."""

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Dict, List


SAFE_KEY = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
SAFE_PRESET_NAME = re.compile(r"^[^\x00-\x1f\x7f]{1,64}$")
PRESET_FIELDS = {
    "solver_version",
    "partition",
    "nodes",
    "tasks_per_node",
    "threads",
    "custom_command",
}


class PresetStore:
    """Persist named submission settings in one JSON file per solver."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def list_names(self, solver: str) -> List[str]:
        return sorted(self._load(solver))

    def load(self, solver: str, name: str) -> Dict[str, object]:
        try:
            return dict(self._load(solver)[self._validate_name(name)])
        except KeyError:
            raise KeyError("Preset '{0}' does not exist for '{1}'.".format(
                name, solver
            ))

    def save(self, solver: str, name: str, values: Dict[str, object]) -> None:
        name = self._validate_name(name)
        if not isinstance(values, dict):
            raise ValueError("Preset values must be a mapping.")
        self._validate_values(values)
        presets = self._load(solver)
        presets[name] = dict(values)
        self._write(solver, presets)

    def delete(self, solver: str, name: str) -> bool:
        name = self._validate_name(name)
        presets = self._load(solver)
        if name not in presets:
            return False
        del presets[name]
        self._write(solver, presets)
        return True

    def _load(self, solver: str) -> Dict[str, Dict[str, object]]:
        path = self._path(solver)
        if not path.exists():
            return {}
        with path.open("r", encoding="utf-8") as preset_file:
            document = json.load(preset_file)
        if (
            not isinstance(document, dict)
            or document.get("version") != 1
            or not isinstance(document.get("presets"), dict)
        ):
            raise ValueError("Preset file has an unsupported or invalid format.")
        presets = document["presets"]
        if any(
            not isinstance(name, str) or not isinstance(values, dict)
            for name, values in presets.items()
        ):
            raise ValueError("Preset file contains invalid entries.")
        for name, values in presets.items():
            if self._validate_name(name) != name:
                raise ValueError("Preset file contains a non-normalized name.")
            self._validate_values(values)
        return presets

    def _write(self, solver: str, presets: Dict[str, Dict[str, object]]) -> None:
        destination = self._path(solver)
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
                json.dump(
                    {"version": 1, "presets": presets},
                    temporary_file,
                    indent=2,
                    ensure_ascii=False,
                )
                temporary_file.write("\n")
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            os.replace(str(temporary_path), str(destination))
            temporary_path = None
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()

    def _path(self, solver: str) -> Path:
        return self.directory / (
            self._validate_key(solver, "solver key") + ".json"
        )

    @staticmethod
    def _validate_key(value: str, label: str) -> str:
        if not isinstance(value, str) or not SAFE_KEY.match(value):
            raise ValueError(
                "{0} must contain 1-64 letters, digits, dots, underscores, "
                "or hyphens.".format(label.capitalize())
            )
        if value in (".", ".."):
            raise ValueError("Invalid {0}.".format(label))
        return value

    @staticmethod
    def _validate_name(value: str) -> str:
        if (
            not isinstance(value, str)
            or not SAFE_PRESET_NAME.match(value.strip())
            or not value.strip()
        ):
            raise ValueError(
                "Preset names must contain 1-64 printable characters."
            )
        return value.strip()

    @staticmethod
    def _validate_values(values: Dict[str, object]) -> None:
        unknown = set(values) - PRESET_FIELDS
        if unknown:
            raise ValueError(
                "Unsupported preset field(s): {0}".format(
                    ", ".join(sorted(unknown))
                )
            )
        for field in ("solver_version", "partition", "custom_command"):
            if field in values and not isinstance(values[field], str):
                raise ValueError("Preset field '{0}' must be text.".format(field))
        for field in ("nodes", "tasks_per_node", "threads"):
            if field in values and (
                not isinstance(values[field], int)
                or isinstance(values[field], bool)
                or values[field] < 1
            ):
                raise ValueError(
                    "Preset field '{0}' must be a positive integer.".format(field)
                )
