"""Tests for explicit SSH host-key trust."""

import threading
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
    def test_sftp_contexts_use_independent_concurrent_channels(self):
        class FakeTransport:
            @staticmethod
            def is_active():
                return True

        class FakeSFTP:
            def __init__(self, client):
                self.client = client

            def close(self):
                with self.client.lock:
                    self.client.active -= 1

        class FakeClient:
            def __init__(self):
                self.lock = threading.Lock()
                self.active = 0
                self.max_active = 0

            @staticmethod
            def get_transport():
                return FakeTransport()

            def open_sftp(self):
                with self.lock:
                    self.active += 1
                    self.max_active = max(self.max_active, self.active)
                return FakeSFTP(self)

        client = HPCSSHClient(
            {"host": "10.0.0.5", "port": 22, "username": "user"},
            Path("unused-known-hosts"),
        )
        fake_client = FakeClient()
        client._client = fake_client
        barrier = threading.Barrier(2)

        def hold_channel():
            with client.open_sftp():
                barrier.wait(timeout=3)

        workers = [
            threading.Thread(target=hold_channel),
            threading.Thread(target=hold_channel),
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=4)

        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(fake_client.max_active, 2)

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
