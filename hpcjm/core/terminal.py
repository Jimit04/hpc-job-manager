"""Launch an interactive OpenSSH terminal for the configured HPC."""

import base64
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional


def build_ssh_terminal_command(
    connection: Dict[str, Any],
    known_hosts_path: Path,
    ssh_executable: Optional[str] = None,
) -> List[str]:
    """Build an OpenSSH command using the application's host-key database."""
    executable = ssh_executable or shutil.which("ssh")
    if not executable:
        raise FileNotFoundError(
            "OpenSSH was not found. Install the Windows OpenSSH Client "
            "feature and try again."
        )

    host = connection["host"]
    username = connection["username"]
    if (
        not isinstance(host, str)
        or not host.strip()
        or "\x00" in host
        or not isinstance(username, str)
        or not username.strip()
        or "\x00" in username
    ):
        raise ValueError("The configured SSH host or username is invalid.")
    configured_port = connection.get("port", 22)
    if (
        not isinstance(configured_port, int)
        or isinstance(configured_port, bool)
        or not 1 <= configured_port <= 65535
    ):
        raise ValueError("The configured SSH host, username, or port is invalid.")
    port = configured_port
    auth_method = connection.get("auth_method", "key")
    if auth_method not in ("key", "password"):
        raise ValueError("The configured SSH authentication method is invalid.")

    command = [
        executable,
        "-p",
        str(port),
        "-l",
        username,
        "-o",
        "UserKnownHostsFile=" + str(Path(known_hosts_path).resolve()),
        "-o",
        "StrictHostKeyChecking=yes",
    ]

    if auth_method == "password":
        command.extend(
            ["-o", "PreferredAuthentications=password,keyboard-interactive"]
        )
        command.extend(["-o", "PubkeyAuthentication=no"])
    elif connection.get("key_path"):
        command.extend(["-i", str(connection["key_path"])])

    command.append("--")
    command.append(host)
    return command


def launch_ssh_terminal(command: List[str]) -> subprocess.Popen:
    """Open SSH in a persistent PowerShell console to retain failure output."""
    if not hasattr(subprocess, "CREATE_NEW_CONSOLE"):
        raise OSError("Opening an HPC terminal is supported on Windows only.")
    payload = base64.b64encode(
        json.dumps(command).encode("utf-8")
    ).decode("ascii")
    script = (
        "$json = [Text.Encoding]::UTF8.GetString("
        "[Convert]::FromBase64String('{0}')); "
        "$ssh = ConvertFrom-Json $json; "
        "$executable = $ssh[0]; "
        "$arguments = @($ssh | Select-Object -Skip 1); "
        "& $executable @arguments; "
        "$status = $LASTEXITCODE; "
        "Write-Host \"`nSSH exited with status $status. "
        "This window remains open.\""
    ).format(payload)
    encoded_script = base64.b64encode(
        script.encode("utf-16le")
    ).decode("ascii")
    return subprocess.Popen(
        [
            "powershell.exe",
            "-NoExit",
            "-NoProfile",
            "-EncodedCommand",
            encoded_script,
        ],
        creationflags=subprocess.CREATE_NEW_CONSOLE,
        close_fds=True,
    )
