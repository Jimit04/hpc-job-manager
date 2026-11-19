"""Application data paths."""

import os
from pathlib import Path
from typing import Dict, Optional


APP_DIRECTORY_NAME = "HPCJobManager"
DATA_SUBDIRECTORIES = ("presets", "jobs", "scripts", "cache", "temp", "logs")


def get_app_data_dir() -> Path:
    """Return the per-user Windows application data directory."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / APP_DIRECTORY_NAME
    return Path.home() / "AppData" / "Roaming" / APP_DIRECTORY_NAME


def ensure_app_data_dirs(
    app_data_dir: Optional[Path] = None,
) -> Dict[str, Path]:
    """Create the application data directory structure and return its paths."""
    root = app_data_dir or get_app_data_dir()
    root.mkdir(parents=True, exist_ok=True)

    paths = {"root": root}
    for directory_name in DATA_SUBDIRECTORIES:
        directory = root / directory_name
        directory.mkdir(parents=True, exist_ok=True)
        paths[directory_name] = directory

    paths["config"] = root / "config.yaml"
    paths["known_hosts"] = root / "known_hosts"
    return paths
