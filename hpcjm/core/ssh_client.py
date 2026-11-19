"""SSH and SFTP connection management with explicit host-key trust."""

import base64
import hashlib
import logging
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, Optional

import paramiko


LOGGER = logging.getLogger("hpcjm")


def host_fingerprint(key: paramiko.PKey) -> str:
    """Return the modern OpenSSH SHA-256 fingerprint for a server key."""
    digest = hashlib.sha256(key.asbytes()).digest()
    encoded = base64.b64encode(digest).decode("ascii").rstrip("=")
    return "SHA256:" + encoded


class HostKeyVerificationError(paramiko.SSHException):
    """Raised when a new or changed host key needs explicit user attention."""

    def __init__(
        self,
        hostname: str,
        key: paramiko.PKey,
        changed: bool = False,
        expected_key: Optional[paramiko.PKey] = None,
    ) -> None:
        self.hostname = hostname
        self.key = key
        self.changed = changed
        self.expected_key = expected_key
        self.fingerprint = host_fingerprint(key)
        self.expected_fingerprint = (
            host_fingerprint(expected_key) if expected_key is not None else None
        )
        reason = "changed" if changed else "not yet trusted"
        super().__init__(
            "The SSH host key for {0} is {1}. Presented fingerprint: {2}".format(
                hostname, reason, self.fingerprint
            )
        )


class _RejectUnknownHostKey(paramiko.MissingHostKeyPolicy):
    def missing_host_key(
        self, client: paramiko.SSHClient, hostname: str, key: paramiko.PKey
    ) -> None:
        raise HostKeyVerificationError(hostname, key)


class HPCSSHClient:
    """A lazily connected Paramiko client; host keys are never auto-accepted."""

    def __init__(
        self,
        connection: Dict[str, Any],
        known_hosts_path: Path,
        password_provider=None,
    ) -> None:
        self.connection = dict(connection)
        self.known_hosts_path = Path(known_hosts_path)
        self.password_provider = password_provider
        self._client = None
        self._lock = threading.RLock()

    def connect(self) -> None:
        """Connect using configured authentication and strict host-key checks."""
        with self._lock:
            if self._client is not None:
                transport = self._client.get_transport()
                if transport and transport.is_active():
                    return
                self._client.close()
                self._client = None

            client = paramiko.SSHClient()
            if self.known_hosts_path.exists():
                client.load_host_keys(str(self.known_hosts_path))
            client.set_missing_host_key_policy(_RejectUnknownHostKey())

            auth_method = self.connection.get("auth_method", "key")
            options = {
                "hostname": self.connection["host"],
                "port": int(self.connection.get("port", 22)),
                "username": self.connection["username"],
                "timeout": int(self.connection.get("connect_timeout_s", 15)),
                "banner_timeout": int(self.connection.get("connect_timeout_s", 15)),
                "auth_timeout": int(self.connection.get("connect_timeout_s", 15)),
                "allow_agent": auth_method == "key",
                "look_for_keys": auth_method == "key",
            }
            if auth_method == "password":
                password = self._get_password()
                if password:
                    options["password"] = password
            elif self.connection.get("key_path"):
                options["key_filename"] = self.connection["key_path"]
                if self.connection.get("key_passphrase"):
                    options["passphrase"] = self.connection["key_passphrase"]
            else:
                options["look_for_keys"] = True

            try:
                client.connect(**options)
            except HostKeyVerificationError:
                client.close()
                raise
            except paramiko.BadHostKeyException as exc:
                client.close()
                raise HostKeyVerificationError(
                    exc.hostname,
                    exc.key,
                    changed=True,
                    expected_key=exc.expected_key,
                )
            except Exception:
                client.close()
                raise

            transport = client.get_transport()
            if transport:
                transport.set_keepalive(30)
            self._client = client
            LOGGER.info("SSH connection established to %s", self.connection["host"])

    def _get_password(self) -> Optional[str]:
        storage = self.connection.get("password_storage", "prompt")
        if storage == "config":
            password = self.connection.get("password")
            if not isinstance(password, str) or not password:
                raise ValueError(
                    "Password authentication is set to config storage, "
                    "but connection.password is empty."
                )
            return password
        if self.password_provider is None:
            raise ValueError(
                "Password authentication needs a password prompt callback."
            )
        password = self.password_provider()
        if not isinstance(password, str) or not password:
            raise ValueError("Password prompt did not provide a password.")
        return password

    def trust_host_key(self, error: HostKeyVerificationError) -> None:
        """Persist a first-seen key after explicit user confirmation.

        A changed key is deliberately not replaceable through this method.
        """
        with self._lock:
            if error.changed:
                raise HostKeyVerificationError(
                    error.hostname,
                    error.key,
                    changed=True,
                    expected_key=error.expected_key,
                )
            self.known_hosts_path.parent.mkdir(parents=True, exist_ok=True)
            host_keys = paramiko.HostKeys()
            if self.known_hosts_path.exists():
                host_keys.load(str(self.known_hosts_path))
            host_token = self._host_token()
            existing = host_keys.lookup(host_token)
            if existing:
                existing_key = existing.get(error.key.get_name())
                if existing_key and existing_key != error.key:
                    raise HostKeyVerificationError(
                        error.hostname,
                        error.key,
                        changed=True,
                        expected_key=existing_key,
                    )
                if existing_key:
                    return
            host_keys.add(host_token, error.key.get_name(), error.key)
            temporary_path = self.known_hosts_path.with_suffix(
                self.known_hosts_path.suffix + ".tmp"
            )
            try:
                host_keys.save(str(temporary_path))
                os.replace(str(temporary_path), str(self.known_hosts_path))
            finally:
                if temporary_path.exists():
                    temporary_path.unlink()
            LOGGER.info("Explicitly trusted SSH host key for %s", error.hostname)

    def _host_token(self) -> str:
        host = self.connection["host"]
        port = int(self.connection.get("port", 22))
        return host if port == 22 else "[{0}]:{1}".format(host, port)

    @contextmanager
    def open_sftp(self) -> Iterator[paramiko.SFTPClient]:
        """Open a serialized SFTP session and close it when the operation ends."""
        with self._lock:
            self.connect()
            if self._client is None:
                raise RuntimeError("SSH connection was not established.")
            session = self._client.open_sftp()
            try:
                yield session
            finally:
                session.close()

    def run(self, command: str, timeout: Optional[int] = None):
        """Run a command through a login shell and return status/stdout/stderr."""
        with self._lock:
            self.connect()
            if self._client is None:
                raise RuntimeError("SSH connection was not established.")
            login_command = "bash -lc {0}".format(
                _shell_quote(command)
            )
            LOGGER.info("Executing remote command")
            command_timeout = timeout or int(
                self.connection.get("command_timeout_s", 30)
            )
            stdin, stdout, stderr = self._client.exec_command(
                login_command,
                timeout=command_timeout,
            )
            stdin.close()
            channel = stdout.channel
            deadline = time.monotonic() + command_timeout
            output_chunks = []
            error_chunks = []
            while True:
                received_data = False
                while channel.recv_ready():
                    output_chunks.append(channel.recv(32768))
                    received_data = True
                while channel.recv_stderr_ready():
                    error_chunks.append(channel.recv_stderr(32768))
                    received_data = True
                if (
                    channel.exit_status_ready()
                    and not channel.recv_ready()
                    and not channel.recv_stderr_ready()
                ):
                    break
                if time.monotonic() >= deadline:
                    channel.close()
                    raise TimeoutError(
                        "Remote command timed out after {0} seconds.".format(
                            command_timeout
                        )
                    )
                if not received_data:
                    time.sleep(0.01)
            output = b"".join(output_chunks).decode("utf-8", errors="replace")
            error_output = b"".join(error_chunks).decode(
                "utf-8", errors="replace"
            )
            exit_status = channel.recv_exit_status()
            LOGGER.info("Remote command completed with status %s", exit_status)
            return exit_status, output, error_output

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None
                LOGGER.info("SSH connection closed")


def _shell_quote(value: str) -> str:
    """Quote one string for the POSIX shell used by the remote login shell."""
    import shlex

    return shlex.quote(value)
