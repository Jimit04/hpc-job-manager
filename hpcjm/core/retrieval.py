"""Filtered, atomic downloads of a job's remote work directory."""

import fnmatch
import logging
import os
import posixpath
import stat
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Set


LOGGER = logging.getLogger("hpcjm")
OVERWRITE_POLICIES = ("skip_unchanged", "overwrite_all", "skip_existing")


class RetrievalCancelled(Exception):
    """Raised internally when cancellation interrupts an SFTP transfer."""


@dataclass
class RetrievalProgress:
    current_file: str
    files_done: int
    files_total: int
    bytes_done: int
    bytes_total: int


@dataclass
class RetrievalSummary:
    downloaded: int = 0
    skipped: int = 0
    failed: List[str] = field(default_factory=list)
    bytes_downloaded: int = 0
    cancelled: bool = False


def retrieve_workdir(
    connection,
    hpc_workdir: str,
    local_workdir: Path,
    include_patterns: Optional[List[str]] = None,
    exclude_patterns: Optional[List[str]] = None,
    overwrite_policy: str = "skip_unchanged",
    cancel_event: Optional[threading.Event] = None,
    progress: Optional[Callable[[RetrievalProgress], None]] = None,
    only_files: Optional[Set[str]] = None,
) -> RetrievalSummary:
    """Recursively download filtered regular files without leaving partials.

    Remote symlinks and other non-regular file types are skipped. The relative
    path under the remote work directory is preserved locally.
    """
    root = _validate_remote_root(hpc_workdir)
    if overwrite_policy not in OVERWRITE_POLICIES:
        raise ValueError("Unsupported retrieval overwrite policy.")
    includes = include_patterns if include_patterns is not None else ["*"]
    excludes = exclude_patterns if exclude_patterns is not None else []
    if not includes:
        raise ValueError("At least one include pattern is required.")
    for pattern in includes + excludes:
        if not isinstance(pattern, str) or not pattern or "\x00" in pattern:
            raise ValueError("Retrieval patterns must be non-empty strings.")

    summary = RetrievalSummary()
    if _is_cancelled(cancel_event):
        summary.cancelled = True
        return summary
    destination_root = Path(local_workdir).resolve()
    destination_root.mkdir(parents=True, exist_ok=True)
    selected_files = []
    with connection.open_sftp() as sftp:
        attributes = sftp.stat(root)
        if not stat.S_ISDIR(attributes.st_mode):
            raise NotADirectoryError(root)
        _collect_files(
            sftp,
            root,
            root,
            includes,
            excludes,
            only_files,
            selected_files,
        )
        total_bytes = sum(max(0, int(entry.st_size or 0)) for _, _, entry in selected_files)
        total_files = len(selected_files)
        completed_bytes = 0

        for index, (remote_path, relative_path, entry) in enumerate(
            selected_files, 1
        ):
            if _is_cancelled(cancel_event):
                summary.cancelled = True
                break
            try:
                target = _destination_path(destination_root, relative_path)
                target.parent.mkdir(parents=True, exist_ok=True)
                if _should_skip(target, entry, overwrite_policy):
                    summary.skipped += 1
                    completed_bytes += max(0, int(entry.st_size or 0))
                    _report_progress(
                        progress, relative_path, index, total_files,
                        completed_bytes, total_bytes,
                    )
                    continue
                transferred = [0]
                temporary_path = None
                try:
                    with tempfile.NamedTemporaryFile(
                        prefix=target.name + ".",
                        suffix=".part",
                        dir=str(target.parent),
                        delete=False,
                    ) as temporary_file:
                        temporary_path = Path(temporary_file.name)
                    expected_size = max(0, int(entry.st_size or 0))

                    def transfer_progress(done, total):
                        if _is_cancelled(cancel_event):
                            raise RetrievalCancelled()
                        transferred[0] = done
                        _report_progress(
                            progress,
                            relative_path,
                            index,
                            total_files,
                            completed_bytes + done,
                            total_bytes,
                        )

                    sftp.get(remote_path, str(temporary_path), callback=transfer_progress)
                    if _is_cancelled(cancel_event):
                        raise RetrievalCancelled()
                    modified_time = getattr(entry, "st_mtime", None)
                    if modified_time is not None:
                        accessed_time = getattr(entry, "st_atime", modified_time)
                        os.utime(
                            str(temporary_path),
                            (accessed_time, modified_time),
                        )
                    os.replace(str(temporary_path), str(target))
                    temporary_path = None
                    summary.downloaded += 1
                    actual_size = transferred[0] or expected_size
                    summary.bytes_downloaded += actual_size
                    completed_bytes += expected_size
                finally:
                    if temporary_path is not None and temporary_path.exists():
                        temporary_path.unlink()
                _report_progress(
                    progress, relative_path, index, total_files,
                    completed_bytes, total_bytes,
                )
            except RetrievalCancelled:
                summary.cancelled = True
                break
            except Exception:
                LOGGER.exception("Could not retrieve remote file %s", relative_path)
                summary.failed.append(relative_path)
                completed_bytes += max(0, int(entry.st_size or 0))
                _report_progress(
                    progress, relative_path, index, total_files,
                    completed_bytes, total_bytes,
                )

    return summary


def _collect_files(
    sftp,
    root: str,
    remote_directory: str,
    includes: List[str],
    excludes: List[str],
    only_files: Optional[Set[str]],
    selected_files: list,
) -> None:
    for entry in sftp.listdir_attr(remote_directory):
        name = entry.filename
        if name in (".", "..") or "/" in name or "\\" in name:
            continue
        remote_path = posixpath.join(remote_directory, name)
        mode = entry.st_mode or 0
        if stat.S_ISLNK(mode):
            LOGGER.info("Skipping remote symlink %s", remote_path)
            continue
        if stat.S_ISDIR(mode):
            _collect_files(
                sftp, root, remote_path, includes, excludes,
                only_files, selected_files,
            )
            continue
        if not stat.S_ISREG(mode):
            LOGGER.info("Skipping non-regular remote file %s", remote_path)
            continue

        relative = posixpath.relpath(remote_path, root)
        if only_files is not None and relative not in only_files:
            continue
        basename = posixpath.basename(relative)
        if not any(
            fnmatch.fnmatchcase(relative, pattern)
            or fnmatch.fnmatchcase(basename, pattern)
            for pattern in includes
        ):
            continue
        if any(
            fnmatch.fnmatchcase(relative, pattern)
            or fnmatch.fnmatchcase(basename, pattern)
            for pattern in excludes
        ):
            continue
        selected_files.append((remote_path, relative, entry))


def _destination_path(destination_root: Path, relative_path: str) -> Path:
    parts = relative_path.split("/")
    if (
        not relative_path
        or relative_path.startswith("/")
        or any(part in ("", ".", "..") or ":" in part for part in parts)
        or any("\x00" in part or "\\" in part for part in parts)
    ):
        raise ValueError("Unsafe relative path in remote directory listing.")
    target = destination_root.joinpath(*parts).resolve()
    try:
        target.relative_to(destination_root)
    except ValueError:
        raise ValueError("Remote file path escapes the local destination.")
    return target


def _should_skip(target: Path, entry, policy: str) -> bool:
    if not target.exists():
        return False
    if not target.is_file():
        return False
    if policy == "skip_existing":
        return True
    if policy == "overwrite_all":
        return False
    try:
        return (
            target.is_file()
            and target.stat().st_size == int(entry.st_size or 0)
            and int(target.stat().st_mtime) == int(entry.st_mtime or 0)
        )
    except OSError:
        return False


def _validate_remote_root(remote_root: str) -> str:
    if (
        not isinstance(remote_root, str)
        or not remote_root.startswith("/")
        or "\x00" in remote_root
        or any(part == ".." for part in remote_root.split("/"))
    ):
        raise ValueError("Remote work directory must be a safe absolute POSIX path.")
    normalized = posixpath.normpath(remote_root)
    if normalized != remote_root:
        raise ValueError("Remote work directory must be normalized.")
    return normalized


def _is_cancelled(cancel_event: Optional[threading.Event]) -> bool:
    return cancel_event is not None and cancel_event.is_set()


def _report_progress(
    callback,
    current_file,
    files_done,
    files_total,
    bytes_done,
    bytes_total,
) -> None:
    if callback is not None:
        callback(
            RetrievalProgress(
                current_file=current_file,
                files_done=files_done,
                files_total=files_total,
                bytes_done=bytes_done,
                bytes_total=bytes_total,
            )
        )
