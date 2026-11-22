"""SFTP primitives using POSIX remote paths."""

import errno
import os
import posixpath
import stat
import tempfile
from pathlib import Path
from typing import Callable, List, Optional

import paramiko


ProgressCallback = Optional[Callable[[int, int], None]]


def list_directory(connection, remote_path: str) -> List[paramiko.SFTPAttributes]:
    """List a remote directory, keeping directories before regular files."""
    _require_absolute_remote_path(remote_path)
    with connection.open_sftp() as sftp:
        entries = sftp.listdir_attr(remote_path)
    return sorted(
        entries,
        key=lambda entry: (
            not stat.S_ISDIR(entry.st_mode),
            entry.filename.lower(),
        ),
    )


def get_remote_home_directory(connection) -> str:
    """Return the connected account's absolute home directory from SFTP."""
    with connection.open_sftp() as sftp:
        home = sftp.normalize(".")
    normalized = _require_absolute_remote_path(home)
    if normalized != home:
        raise ValueError("SFTP server returned a non-normalized home directory.")
    return normalized


def make_directory_tree(connection, remote_path: str) -> None:
    """Create an absolute POSIX directory path, failing on non-directory parts."""
    normalized = _require_absolute_remote_path(remote_path)
    if normalized == "/":
        return
    with connection.open_sftp() as sftp:
        current = ""
        for component in normalized.strip("/").split("/"):
            current += "/" + component
            try:
                attributes = sftp.stat(current)
            except IOError as exc:
                if getattr(exc, "errno", None) != errno.ENOENT:
                    raise
                try:
                    sftp.mkdir(current)
                except IOError as mkdir_error:
                    if getattr(mkdir_error, "errno", None) != errno.EEXIST:
                        raise
                    attributes = sftp.stat(current)
                    if not stat.S_ISDIR(attributes.st_mode):
                        raise NotADirectoryError(current)
            else:
                if not stat.S_ISDIR(attributes.st_mode):
                    raise NotADirectoryError(current)


def create_directory(connection, remote_path: str) -> None:
    """Create exactly one new remote directory; fail if it already exists."""
    normalized = _require_absolute_remote_path(remote_path)
    if normalized == "/":
        raise ValueError("The remote root directory cannot be created as a job folder.")
    with connection.open_sftp() as sftp:
        sftp.mkdir(normalized)


def upload_file(
    connection,
    local_path: Path,
    remote_path: str,
    callback: ProgressCallback = None,
) -> None:
    """Upload a file, creating its remote parent directory if necessary."""
    source = Path(local_path)
    if not source.is_file():
        raise FileNotFoundError(str(source))
    target = _require_absolute_remote_path(remote_path)
    parent = posixpath.dirname(target)
    make_directory_tree(connection, parent)
    with connection.open_sftp() as sftp:
        sftp.put(str(source), target, callback=callback, confirm=True)


def download_file(
    connection,
    remote_path: str,
    local_path: Path,
    callback: ProgressCallback = None,
) -> None:
    """Download to a temporary file and atomically replace the destination."""
    source = _require_absolute_remote_path(remote_path)
    destination = Path(local_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with connection.open_sftp() as sftp:
            attributes = sftp.stat(source)
            handle = tempfile.NamedTemporaryFile(
                prefix=destination.name + ".",
                suffix=".part",
                dir=str(destination.parent),
                delete=False,
            )
            temporary_path = Path(handle.name)
            handle.close()
            sftp.get(source, str(temporary_path), callback=callback)
        modified_time = getattr(attributes, "st_mtime", None)
        if modified_time is not None:
            accessed_time = getattr(attributes, "st_atime", None)
            if accessed_time is None:
                accessed_time = modified_time
            os.utime(str(temporary_path), (accessed_time, modified_time))
        os.replace(str(temporary_path), str(destination))
        temporary_path = None
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def remote_child_path(remote_directory: str, relative_path: str) -> str:
    """Join a safe relative file path to an absolute remote work directory."""
    root = _require_absolute_remote_path(remote_directory)
    if (
        not isinstance(relative_path, str)
        or not relative_path
        or relative_path.startswith("/")
        or "\x00" in relative_path
        or "\\" in relative_path
        or any(part in ("", ".", "..") for part in relative_path.split("/"))
        or posixpath.normpath(relative_path) != relative_path
    ):
        raise ValueError("Remote file path must be a normalized relative path.")
    target = posixpath.join(root, relative_path)
    if root != "/" and not target.startswith(root + "/"):
        raise ValueError("Remote file path escapes the work directory.")
    return target


def _require_absolute_remote_path(remote_path: str) -> str:
    if not isinstance(remote_path, str) or not remote_path.startswith("/"):
        raise ValueError("Remote paths must be absolute POSIX paths.")
    if "\x00" in remote_path:
        raise ValueError("Remote paths cannot contain NUL characters.")
    normalized = posixpath.normpath(remote_path)
    if any(part == ".." for part in remote_path.split("/")):
        raise ValueError("Remote paths cannot contain parent-directory segments.")
    return normalized
