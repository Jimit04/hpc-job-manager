"""Tests for launching the configured HPC terminal."""

import base64
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hpcjm.core.terminal import (
    build_ssh_terminal_command,
    launch_ssh_terminal,
)


class TerminalTests(unittest.TestCase):
    def test_builds_key_auth_command_with_app_host_key_database(self):
        with tempfile.TemporaryDirectory() as directory:
            known_hosts = Path(directory) / "known_hosts"
            known_hosts.touch()
            command = build_ssh_terminal_command(
                {
                    "host": "hpc.example.org",
                    "port": 2222,
                    "username": "researcher",
                    "auth_method": "key",
                    "key_path": "C:\\keys\\hpc key",
                },
                known_hosts,
                ssh_executable="ssh.exe",
            )
            self.assertEqual(command[0], "ssh.exe")
            self.assertIn("-p", command)
            self.assertIn("2222", command)
            self.assertIn("-l", command)
            self.assertIn("researcher", command)
            known_hosts_argument = next(
                item for item in command
                if item.startswith("UserKnownHostsFile=")
            )
            self.assertTrue(
                Path(known_hosts_argument.split("=", 1)[1]).samefile(
                    known_hosts
                )
            )
            self.assertIn("StrictHostKeyChecking=yes", command)
            self.assertIn("C:\\keys\\hpc key", command)
            self.assertNotIn("IdentitiesOnly=yes", command)
            self.assertEqual(command[-2:], ["--", "hpc.example.org"])

    def test_password_auth_never_places_password_in_command(self):
        command = build_ssh_terminal_command(
            {
                "host": "hpc.example.org",
                "username": "researcher",
                "auth_method": "password",
                "password": "do-not-pass-this",
            },
            Path("known_hosts"),
            ssh_executable="ssh.exe",
        )

        self.assertIn(
            "PreferredAuthentications=password,keyboard-interactive", command
        )
        self.assertIn("PubkeyAuthentication=no", command)
        self.assertNotIn("do-not-pass-this", command)

    def test_launch_opens_a_new_console_without_shell_interpolation(self):
        with patch("hpcjm.core.terminal.subprocess.Popen") as popen:
            popen.return_value = object()
            with patch.object(subprocess, "CREATE_NEW_CONSOLE", 16, create=True):
                process = launch_ssh_terminal(
                    ["ssh.exe", "-l", "researcher", "--", "hpc.example.org"]
                )

        self.assertIs(process, popen.return_value)
        command = popen.call_args.args[0]
        self.assertEqual(command[:4], [
            "powershell.exe", "-NoExit", "-NoProfile", "-EncodedCommand"
        ])
        script = base64.b64decode(command[4]).decode("utf-16le")
        payload = script.split("FromBase64String('", 1)[1].split("')", 1)[0]
        self.assertEqual(
            json.loads(base64.b64decode(payload).decode("utf-8")),
            ["ssh.exe", "-l", "researcher", "--", "hpc.example.org"],
        )
        self.assertIn("This window remains open", script)
        self.assertEqual(popen.call_args.kwargs["creationflags"], 16)
        self.assertTrue(popen.call_args.kwargs["close_fds"])


if __name__ == "__main__":
    unittest.main()
