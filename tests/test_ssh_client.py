"""Tests for explicit SSH host-key trust."""

import tempfile
import unittest
from pathlib import Path

import paramiko

from hpcjm.core.ssh_client import (
    HPCSSHClient,
    HostKeyVerificationError,
    host_fingerprint,
)


class SSHClientTests(unittest.TestCase):
    def test_first_host_key_is_saved_only_after_explicit_trust(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            known_hosts = Path(temporary_directory) / "known_hosts"
            client = HPCSSHClient(
                {"host": "10.0.0.5", "port": 22, "username": "user"},
                known_hosts,
            )
            key = paramiko.RSAKey.generate(1024)
            error = HostKeyVerificationError("10.0.0.5", key)

            client.trust_host_key(error)

            loaded = paramiko.HostKeys(str(known_hosts))
            self.assertEqual(loaded.lookup("10.0.0.5")["ssh-rsa"], key)
            self.assertTrue(host_fingerprint(key).startswith("SHA256:"))

    def test_changed_host_key_cannot_be_trusted_over_existing_key(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            known_hosts = Path(temporary_directory) / "known_hosts"
            original = paramiko.RSAKey.generate(1024)
            replacement = paramiko.RSAKey.generate(1024)
            host_keys = paramiko.HostKeys()
            host_keys.add("10.0.0.5", "ssh-rsa", original)
            host_keys.save(str(known_hosts))
            client = HPCSSHClient(
                {"host": "10.0.0.5", "port": 22, "username": "user"},
                known_hosts,
            )

            with self.assertRaises(HostKeyVerificationError):
                client.trust_host_key(
                    HostKeyVerificationError("10.0.0.5", replacement)
                )

            self.assertEqual(
                paramiko.HostKeys(str(known_hosts)).lookup("10.0.0.5")["ssh-rsa"],
                original,
            )


if __name__ == "__main__":
    unittest.main()
