"""SFTP primitives using POSIX remote paths."""

import errno
import os
import posixpath
import stat
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Tuple

import paramiko

from hpcjm.core.ssh_client import HostKeyVerificationError


ProgressCallback = Optional[Callable[[int, int], None]]
MAX_PARALLEL_TRANSFERS = 4


@dataclass(frozen=True)
class RemoteDirectorySnapshot:
    """Inventory of a remote directory's descendants, excluding its root."""

    entries: Tuple[Tuple[str, str, int, int], ...]
    file_count: int
    total_bytes: int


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


def validate_remote_input_files(
    connection,
    remote_workdir: str,
    relative_paths: Iterable[str],
) -> None:
    """Require the HPC work directory and its selected inputs to exist."""
    root = _require_absolute_remote_path(remote_workdir)
    with connection.open_sftp() as sftp:
        root_attributes = sftp.stat(root)
        if not stat.S_ISDIR(root_attributes.st_mode):
            raise NotADirectoryError(root)
        for relative_path in relative_paths:
            remote_path = remote_child_path(root, relative_path)
            attributes = sftp.stat(remote_path)
            if not stat.S_ISREG(attributes.st_mode):
                raise ValueError(
                    "HPC input is not a regular file: {0}".format(remote_path)
                )


def inspect_remote_directory(
    connection, remote_path: str
) -> RemoteDirectorySnapshot:
    """Count regular files and bytes below a directory without following links."""
    return inspect_remote_directories(connection, [remote_path])[0]


def inspect_remote_directories(
    connection, remote_paths: Iterable[str]
) -> List[RemoteDirectorySnapshot]:
    """Inventory multiple directories over one SFTP channel."""
    roots = [
        _require_cleanable_remote_directory(path) for path in remote_paths
    ]
    if not roots:
        return []
    if len(set(roots)) != len(roots):
        raise ValueError("A directory was selected more than once.")
    for index, root in enumerate(roots):
        if any(
            _remote_paths_overlap(root, other)
            for other in roots[index + 1:]
        ):
            raise ValueError(
                "Selected HPC directories cannot contain one another."
            )
    with connection.open_sftp() as sftp:
        return [
            _inspect_remote_directory_sftp(sftp, root) for root in roots
        ]


def _inspect_remote_directory_sftp(sftp, root):
    root_attributes = sftp.lstat(root)
    if not stat.S_ISDIR(root_attributes.st_mode):
        raise NotADirectoryError(root)
    entries = []

    def visit(directory, relative_directory):
        for entry in sftp.listdir_attr(directory):
            name = entry.filename
            if (
                not name
                or name in (".", "..")
                or "/" in name
                or "\x00" in name
            ):
                raise ValueError("HPC directory contains an invalid entry name.")
            relative_path = posixpath.join(relative_directory, name)
            remote_path = posixpath.join(directory, name)
            mode = entry.st_mode
            if stat.S_ISDIR(mode):
                kind = "directory"
            elif stat.S_ISREG(mode):
                kind = "file"
            elif stat.S_ISLNK(mode):
                kind = "symlink"
            else:
                raise ValueError(
                    "Cannot safely clean unsupported HPC entry: {0}"
                    .format(remote_path)
                )
            size = max(0, int(entry.st_size or 0)) if kind == "file" else 0
            modified = int(entry.st_mtime or 0)
            entries.append((relative_path, kind, size, modified))
            if kind == "directory":
                visit(remote_path, relative_path)

    visit(root, "")
    entries.sort()
    files = [entry for entry in entries if entry[1] == "file"]
    return RemoteDirectorySnapshot(
        entries=tuple(entries),
        file_count=len(files),
        total_bytes=sum(entry[2] for entry in files),
    )


def clean_remote_directory(
    connection,
    remote_path: str,
    expected_snapshot: RemoteDirectorySnapshot,
) -> RemoteDirectorySnapshot:
    """Remove a directory and its contents after verifying its inventory."""
    return clean_remote_directories(
        connection, [(remote_path, expected_snapshot)]
    )[0]


def clean_remote_directories(
    connection,
    directories: Iterable[Tuple[str, RemoteDirectorySnapshot]],
) -> List[RemoteDirectorySnapshot]:
    """Verify every selected directory, then remove each directory and contents."""
    requested = [
        (_require_cleanable_remote_directory(path), snapshot)
        for path, snapshot in directories
    ]
    if not requested:
        raise ValueError("Select at least one HPC directory to clean.")
    roots = [root for root, _snapshot in requested]
    if len(set(roots)) != len(roots):
        raise ValueError("A directory was selected more than once.")
    for index, root in enumerate(roots):
        if any(
            _remote_paths_overlap(root, other)
            for other in roots[index + 1:]
        ):
            raise ValueError(
                "Selected HPC directories cannot contain one another."
            )

    current_snapshots = inspect_remote_directories(
        connection, roots
    )
    current = list(zip(roots, current_snapshots))
    for (root, snapshot), (_current_root, current_snapshot) in zip(
        requested, current
    ):
        if current_snapshot != snapshot:
            raise RuntimeError(
                "The HPC directory contents changed after confirmation at "
                "{0}. Nothing was deleted; refresh and review the inventory."
                .format(root)
            )

    for root, snapshot in current:
        _remove_directory_contents(connection, root, snapshot)
    return [snapshot for _root, snapshot in current]


def _remove_directory_contents(
    connection,
    root: str,
    current_snapshot: RemoteDirectorySnapshot,
) -> None:
    directories = [
        entry[0]
        for entry in current_snapshot.entries
        if entry[1] == "directory"
    ]
    leaves = [
        entry[0]
        for entry in current_snapshot.entries
        if entry[1] != "directory"
    ]
    removed_leaves = 0
    removed_directories = 0
    try:
        with connection.open_sftp() as sftp:
            for relative_path in leaves:
                sftp.remove(posixpath.join(root, relative_path))
                removed_leaves += 1
            for relative_path in sorted(
                directories, key=lambda value: value.count("/"), reverse=True
            ):
                sftp.rmdir(posixpath.join(root, relative_path))
                removed_directories += 1
            sftp.rmdir(root)
    except Exception as exc:
        raise RuntimeError(
            "HPC cleanup stopped at {0} after removing {1} file/link(s) and "
            "{2} subdirectory(ies); the selected directory may still exist: "
            "{3}".format(root, removed_leaves, removed_directories, exc)
        ) from exc


def _remote_paths_overlap(first: str, second: str) -> bool:
    return (
        first == second
        or first.startswith(second.rstrip("/") + "/")
        or second.startswith(first.rstrip("/") + "/")
    )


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


def upload_files(
    connection,
    transfers: Iterable[Tuple[Path, str]],
    progress: Optional[Callable[[Path, int, int], None]] = None,
    max_workers: int = MAX_PARALLEL_TRANSFERS,
) -> None:
    """Upload multiple files concurrently, reporting each completed file."""
    jobs = [
        (Path(local_path), _require_absolute_remote_path(remote_path))
        for local_path, remote_path in transfers
    ]
    if not jobs:
        return
    if max_workers < 1:
        raise ValueError("max_workers must be positive.")
    remote_paths = [remote_path for _, remote_path in jobs]
    if len(set(remote_paths)) != len(remote_paths):
        raise ValueError("Each concurrent upload must have a unique remote path.")

    def transfer(local_path, remote_path):
        try:
            upload_file(connection, local_path, remote_path)
        except HostKeyVerificationError:
            raise
        except Exception as exc:
            raise RuntimeError(
                "Could not upload {0} to {1}: {2}".format(
                    local_path, remote_path, exc
                )
            ) from exc
        return local_path

    failures = []
    completed = 0
    with ThreadPoolExecutor(max_workers=min(max_workers, len(jobs))) as executor:
        futures = {
            executor.submit(transfer, local_path, remote_path): local_path
            for local_path, remote_path in jobs
        }
        for future in as_completed(futures):
            try:
                local_path = future.result()
            except HostKeyVerificationError:
                raise
            except Exception as exc:
                failures.append(str(exc))
                continue
            completed += 1
            if progress is not None:
                progress(local_path, completed, len(jobs))

    if failures:
        raise RuntimeError(
            "One or more files could not be uploaded:\n- "
            + "\n- ".join(failures)
        )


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


def read_remote_file_chunk(
    connection,
    remote_path: str,
    offset: Optional[int] = None,
    tail_lines: int = 200,
    max_bytes: int = 262144,
    max_initial_bytes: int = 1048576,
) -> Tuple[bytes, int, bool]:
    """Read an initial tail or the next bounded chunk of a remote file."""
    source = _require_absolute_remote_path(remote_path)
    if offset is not None and (
        not isinstance(offset, int) or isinstance(offset, bool) or offset < 0
    ):
        raise ValueError("File read offset must be a non-negative integer.")
    if tail_lines < 1 or max_bytes < 1 or max_initial_bytes < 1:
        raise ValueError("Log read limits must be positive.")
    with connection.open_sftp() as sftp:
        attributes = sftp.stat(source)
        size = max(0, int(attributes.st_size or 0))
        restarted = offset is not None and size < offset
        if offset is None:
            start = max(0, size - max_initial_bytes)
            read_size = size - start
        else:
            start = 0 if restarted else offset
            read_size = min(max(0, size - start), max_bytes)
        with sftp.open(source, "rb") as remote_file:
            remote_file.seek(start)
            contents = remote_file.read(read_size)
    new_offset = start + len(contents)
    if offset is None:
        if start:
            newline = contents.find(b"\n")
            if newline >= 0:
                contents = contents[newline + 1:]
        lines = contents.splitlines(keepends=True)
        contents = b"".join(lines[-tail_lines:])
        new_offset = size
    return contents, new_offset, restarted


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


def _require_cleanable_remote_directory(remote_path: str) -> str:
    normalized = _require_absolute_remote_path(remote_path)
    if normalized != remote_path or normalized == "/":
        raise ValueError(
            "HPC cleanup requires a normalized absolute directory path "
            "other than the filesystem root."
        )
    return normalized
