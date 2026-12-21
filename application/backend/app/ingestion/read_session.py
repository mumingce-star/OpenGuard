"""Lifecycle-bound, descriptor-relative read capability for trusted parsers."""

from __future__ import annotations

import hashlib
import errno
import os
import stat
import threading
from dataclasses import dataclass
from typing import Callable, Generic, TypeVar

from app.ingestion.inventory import (
    Inventory,
    _DirectorySeal,
    _FileSeal,
    _InventorySnapshot,
    build_inventory_snapshot,
)
from app.security.archive_path import normalize_member_path
from app.security.errors import IngestionSecurityError
from app.security.limits import ZipSafetyLimits
from app.security.secure_dir import SecureWorkspace


T = TypeVar("T")
_CHUNK_SIZE = 64 * 1024
PREFIX_READ_MAX_BYTES = 256 * 1024
_OPEN_DIRECTORY = (
    os.O_RDONLY
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)
_OPEN_FILE = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)


@dataclass(frozen=True)
class ScanReadLimits:
    single_file_max_bytes: int | None = None
    total_max_bytes: int | None = None


@dataclass(frozen=True)
class ScanSessionResult(Generic[T]):
    inventory: Inventory
    consumer_result: T


def effective_limits(limits: ScanReadLimits | None, *, single: int, total: int) -> tuple[int, int]:
    """Resolve request-scoped limits without permitting a server limit increase."""

    requested = limits or ScanReadLimits()
    values = (requested.single_file_max_bytes, requested.total_max_bytes)
    if any(value is not None and (type(value) is not int or value <= 0) for value in values):
        raise IngestionSecurityError("scanner_failed", "scan_read_limit_invalid")
    resolved_single = single if values[0] is None else values[0]
    resolved_total = total if values[1] is None else values[1]
    if resolved_single > single or resolved_total > total or resolved_total < resolved_single:
        raise IngestionSecurityError("scanner_failed", "scan_read_limit_invalid")
    return resolved_single, resolved_total


def validate_inventory_snapshot(workspace: SecureWorkspace, expected: _InventorySnapshot) -> None:
    """Fail closed when any sealed directory, file identity, size, or byte changes."""

    try:
        current = build_inventory_snapshot(workspace)
    except IngestionSecurityError as error:
        raise IngestionSecurityError("scanner_failed", "scan_file_integrity_failed") from error
    if current != expected:
        raise IngestionSecurityError("scanner_failed", "scan_file_integrity_failed")


def _directory_matches(status: os.stat_result, seal: _DirectorySeal) -> bool:
    return (
        stat.S_ISDIR(status.st_mode)
        and stat.S_IFMT(status.st_mode) == seal.mode_type
        and status.st_dev == seal.dev
        and status.st_ino == seal.ino
    )


def _file_matches(status: os.stat_result, seal: _FileSeal) -> bool:
    return (
        stat.S_ISREG(status.st_mode)
        and stat.S_IFMT(status.st_mode) == seal.mode_type
        and status.st_dev == seal.dev
        and status.st_ino == seal.ino
        and status.st_size == seal.size
        and status.st_mtime_ns == seal.mtime_ns
        and status.st_ctime_ns == seal.ctime_ns
    )


def _integrity_error() -> IngestionSecurityError:
    return IngestionSecurityError("scanner_failed", "scan_file_integrity_failed")


@dataclass(frozen=True)
class _DeferredDescriptor:
    file_descriptor: int
    mode_type: int
    dev: int
    ino: int
    size: int | None


class _DeferredCloseError(IngestionSecurityError):
    """Retain ownership when close reports an ambiguous failure."""

    def __init__(self, descriptors: tuple[_DeferredDescriptor, ...]):
        super().__init__("scanner_failed", "scan_file_read_failed")
        self.descriptors = descriptors


def _deferred_file(file_descriptor: int, seal: _FileSeal) -> _DeferredDescriptor:
    return _DeferredDescriptor(file_descriptor, seal.mode_type, seal.dev, seal.ino, seal.size)


def _deferred_directory(file_descriptor: int, seal: _DirectorySeal) -> _DeferredDescriptor:
    return _DeferredDescriptor(file_descriptor, seal.mode_type, seal.dev, seal.ino, None)


def _deferred_matches(status: os.stat_result, descriptor: _DeferredDescriptor) -> bool:
    return (
        stat.S_IFMT(status.st_mode) == descriptor.mode_type
        and status.st_dev == descriptor.dev
        and status.st_ino == descriptor.ino
        and (descriptor.size is None or status.st_size == descriptor.size)
    )


def _resolve_file_seal(
    snapshot: _InventorySnapshot,
    relative_path: str,
    limits: ZipSafetyLimits,
) -> _FileSeal:
    if type(relative_path) is not str:
        raise IngestionSecurityError("scanner_failed", "scan_path_not_in_inventory")
    try:
        normalized = normalize_member_path(relative_path, is_directory=False, limits=limits)
    except IngestionSecurityError as error:
        raise IngestionSecurityError("scanner_failed", "scan_path_not_in_inventory") from error
    if normalized.relative_path != relative_path:
        raise IngestionSecurityError("scanner_failed", "scan_path_not_in_inventory")
    for seal in snapshot.file_seals:
        if seal.parts == normalized.parts:
            return seal
    raise IngestionSecurityError("scanner_failed", "scan_path_not_in_inventory")


def read_snapshot_file(
    workspace: SecureWorkspace,
    snapshot: _InventorySnapshot,
    relative_path: str,
    limits: ZipSafetyLimits,
    *,
    prefix_bytes: int | None = None,
) -> bytes:
    """Read from a sealed file under its descriptor-relative ancestry."""

    file_seal = _resolve_file_seal(snapshot, relative_path, limits)
    directory_index = {seal.parts: seal for seal in snapshot.directory_seals}
    root_seal = directory_index.get(())
    if root_seal is None:
        raise _integrity_error()

    directory_fd: int | None = None
    directory_fds: list[tuple[int, _DirectorySeal]] = []
    file_fd: int | None = None
    try:
        try:
            try:
                directory_fd = workspace.open_directory(("tree",))
            except IngestionSecurityError as error:
                # Session pre-validation already observed the sealed tree. A
                # transient descriptor-open failure is an I/O failure; a real
                # replacement remains caught by final full-tree validation.
                raise IngestionSecurityError("scanner_failed", "scan_file_read_failed") from error
            if not _directory_matches(os.fstat(directory_fd), root_seal):
                raise _integrity_error()
            directory_fds.append((directory_fd, root_seal))
            prefix: tuple[str, ...] = ()
            for part in file_seal.parts[:-1]:
                prefix = (*prefix, part)
                expected_directory = directory_index.get(prefix)
                if expected_directory is None:
                    raise _integrity_error()
                before = os.stat(part, dir_fd=directory_fd, follow_symlinks=False)
                if not _directory_matches(before, expected_directory):
                    raise _integrity_error()
                child_fd = os.open(part, _OPEN_DIRECTORY, dir_fd=directory_fd)
                directory_fds.append((child_fd, expected_directory))
                opened = os.fstat(child_fd)
                if not _directory_matches(opened, expected_directory):
                    raise _integrity_error()
                directory_fd = child_fd

            filename = file_seal.parts[-1]
            before_file = os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
            if not _file_matches(before_file, file_seal):
                raise _integrity_error()
            file_fd = os.open(filename, _OPEN_FILE, dir_fd=directory_fd)
            opened_file = os.fstat(file_fd)
            if not _file_matches(opened_file, file_seal):
                raise _integrity_error()
        except IngestionSecurityError:
            raise
        except OSError as error:
            raise IngestionSecurityError("scanner_failed", "scan_file_read_failed") from error

        length = file_seal.size if prefix_bytes is None else min(file_seal.size, prefix_bytes)
        limit = length + 1 if prefix_bytes is None else length
        digest = hashlib.sha256() if prefix_bytes is None else None
        data = bytearray()
        try:
            while len(data) < limit:
                chunk = os.read(file_fd, min(_CHUNK_SIZE, limit - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                if digest is not None:
                    digest.update(chunk)
            after_file = os.fstat(file_fd)
            named_file = os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
        except OSError as error:
            raise IngestionSecurityError("scanner_failed", "scan_file_read_failed") from error

        if (
            not _file_matches(after_file, file_seal)
            or not _file_matches(named_file, file_seal)
            or len(data) != length
            or (digest is not None and digest.hexdigest() != file_seal.sha256)
        ):
            raise _integrity_error()
        return bytes(data)
    finally:
        deferred: list[_DeferredDescriptor] = []
        if file_fd is not None:
            try:
                os.close(file_fd)
            except OSError:
                # Do not blindly retry close: POSIX may have closed and reused
                # the number. Transfer the uncertain ownership to the session,
                # which re-checks identity after the callback before cleanup.
                deferred.append(_deferred_file(file_fd, file_seal))
        for opened_directory_fd, directory_seal in reversed(directory_fds):
            try:
                os.close(opened_directory_fd)
            except OSError:
                deferred.append(_deferred_directory(opened_directory_fd, directory_seal))
        if deferred:
            raise _DeferredCloseError(tuple(deferred))


class ReadOnlyScanSession:
    """Narrow capability; this is not a sandbox for untrusted Python callbacks."""

    __slots__ = (
        "_active",
        "_failure",
        "_failure_lock",
        "_deferred_closes",
        "_inventory",
        "_limits",
        "_owner",
        "_reading",
        "_single",
        "_snapshot",
        "_total",
        "_used",
        "_validate",
        "_workspace",
    )

    def __init__(
        self,
        snapshot: _InventorySnapshot,
        workspace: SecureWorkspace,
        limits: ZipSafetyLimits,
        single: int,
        total: int,
        validate: Callable[[], None],
    ):
        self._inventory = snapshot.inventory
        self._snapshot = snapshot
        self._workspace = workspace
        self._limits = limits
        self._single = single
        self._total = total
        self._used = 0
        self._owner = threading.get_ident()
        self._active = True
        self._reading = False
        self._failure: IngestionSecurityError | None = None
        self._failure_lock = threading.Lock()
        self._deferred_closes: list[_DeferredDescriptor] = []
        self._validate = validate

    @property
    def inventory(self) -> Inventory:
        if not self._active:
            raise IngestionSecurityError("scanner_failed", "scan_session_expired")
        return self._inventory

    @property
    def _get_internal_failure(self) -> IngestionSecurityError | None:
        return self._failure

    @property
    def remaining_read_bytes(self) -> int:
        """Expose remaining quota, never paths or a way to replenish it."""
        if not self._active:
            raise IngestionSecurityError("scanner_failed", "scan_session_expired")
        if threading.get_ident() != self._owner:
            self._fail("scan_session_thread_violation")
        if self._failure is not None:
            raise self._failure
        return self._total - self._used

    def _expire(self) -> None:
        self._active = False

    def _recover_deferred_closes(self) -> None:
        """Close only descriptors that still match the ownership seal."""

        pending, self._deferred_closes = self._deferred_closes, []
        for deferred in pending:
            try:
                status = os.fstat(deferred.file_descriptor)
            except OSError as error:
                if error.errno == errno.EBADF:
                    continue
                raise IngestionSecurityError("scanner_failed", "scan_file_read_failed") from error
            if not _deferred_matches(status, deferred):
                raise IngestionSecurityError("scanner_failed", "scan_file_read_failed")
            try:
                os.close(deferred.file_descriptor)
            except OSError as error:
                raise IngestionSecurityError("scanner_failed", "scan_file_read_failed") from error

    def _fail(self, reason: str) -> None:
        with self._failure_lock:
            if self._failure is None:
                self._failure = IngestionSecurityError("scanner_failed", reason)
            error = self._failure
        raise error

    def _run_validation(self) -> None:
        try:
            self._validate()
        except IngestionSecurityError as error:
            self._fail(error.reason)

    def read_bytes(self, relative_path: str, *, max_bytes: int | None = None) -> bytes:
        return self.read_many_bytes((relative_path,), max_bytes=max_bytes)[relative_path]

    def read_prefix_bytes(self, relative_path: str, *, max_bytes: int = PREFIX_READ_MAX_BYTES) -> bytes:
        """Read only a sealed prefix. The consumer boundary still validates the entire tree."""
        if not self._active:
            raise IngestionSecurityError("scanner_failed", "scan_session_expired")
        if threading.get_ident() != self._owner:
            self._fail("scan_session_thread_violation")
        if self._reading:
            self._fail("scan_session_reentrant")
        if self._failure is not None:
            raise self._failure
        if type(max_bytes) is not int or not 0 < max_bytes <= min(PREFIX_READ_MAX_BYTES, self._single):
            self._fail("scan_read_limit_invalid")
        try:
            seal = _resolve_file_seal(self._snapshot, relative_path, self._limits)
        except IngestionSecurityError as error:
            self._fail(error.reason)
        reserved = min(max_bytes, seal.size)
        if self._used + reserved > self._total:
            self._fail("scan_read_limit_exceeded")
        self._used += reserved
        self._reading = True
        try:
            # The open path, inode, size, mtime and ctime are compared before
            # and after the bounded read. No full-tree reread is hidden here.
            return read_snapshot_file(self._workspace, self._snapshot, relative_path, self._limits,
                                      prefix_bytes=max_bytes)
        except _DeferredCloseError as error:
            self._deferred_closes.extend(error.descriptors)
            self._fail(error.reason)
        except IngestionSecurityError as error:
            self._fail(error.reason)
        finally:
            self._reading = False

    def read_many_bytes(self, relative_paths: tuple[str, ...], *, max_bytes: int | None = None) -> dict[str, bytes]:
        """Return a bounded batch only after every file and the tree validate."""
        if not self._active:
            raise IngestionSecurityError("scanner_failed", "scan_session_expired")
        if threading.get_ident() != self._owner:
            self._fail("scan_session_thread_violation")
        if self._reading:
            self._fail("scan_session_reentrant")
        if max_bytes is not None and (type(max_bytes) is not int or max_bytes <= 0 or max_bytes > self._single):
            self._fail("scan_read_limit_invalid")

        if (type(relative_paths) is not tuple or len(relative_paths) > 4096
                or any(type(path) is not str for path in relative_paths)):
            self._fail("scan_path_not_in_inventory")
        if len(set(relative_paths)) != len(relative_paths):
            self._fail("scan_read_limit_invalid")
        try:
            seals = [_resolve_file_seal(self._snapshot, path, self._limits) for path in relative_paths]
        except IngestionSecurityError:
            self._fail("scan_path_not_in_inventory")
        allowed = self._single if max_bytes is None else max_bytes
        size = sum(seal.size for seal in seals)
        if any(seal.size > allowed for seal in seals) or self._used + size > self._total:
            self._fail("scan_read_limit_exceeded")

        # Reserve the entire batch before opening; failures never refund quota.
        self._used += size
        self._reading = True
        try:
            self._run_validation()
            try:
                data = {path: read_snapshot_file(self._workspace, self._snapshot, path, self._limits)
                        for path in relative_paths}
            except _DeferredCloseError as error:
                self._deferred_closes.extend(error.descriptors)
                self._fail(error.reason)
            except IngestionSecurityError as error:
                self._fail(error.reason)
            self._run_validation()
            return data
        finally:
            self._reading = False
