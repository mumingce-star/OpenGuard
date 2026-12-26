"""Shared no-follow filesystem boundaries for the offline CLI, standard library only."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path
import sys
import unicodedata

_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


class HeadlessScanError(RuntimeError):
    """A fixed error code for the CLI, without host paths or source data."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _absolute_path(path: Path) -> Path:
    absolute = Path(os.path.abspath(path))
    # macOS exposes these two fixed system aliases. Rewrite only descendants
    # of the stock aliases and still open every component of the physical path
    # without following links. A symlink selected as the target stays invalid.
    if sys.platform == "darwin" and len(absolute.parts) > 2 and absolute.parts[1] in {"tmp", "var"}:
        alias = absolute.parts[1]
        try:
            destination = os.readlink(f"/{alias}")
        except OSError:
            destination = ""
        if destination in {f"private/{alias}", f"/private/{alias}"}:
            return Path("/private").joinpath(*absolute.parts[1:])
    return absolute


def _path_key(path: Path) -> tuple[str, ...]:
    return tuple(unicodedata.normalize("NFC", part).casefold() for part in path.parts)


def _at_or_below(path: Path, root: Path) -> bool:
    key = _path_key(root)
    return _path_key(path)[:len(key)] == key


def _signature(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _directory_identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _is_package_runtime(parent: int, name: str, package: tuple[int, int]) -> bool:
    # The parent descriptor provides the same identity through APFS firmlinks
    # and mount aliases. No lookup of the protected entry is needed.
    return name.casefold() == "runtime" and _directory_identity(os.fstat(parent)) == package


@contextmanager
def _open_directory(path: Path, *, protected_package: tuple[int, int] | None = None) -> Iterator[int]:
    """Pin every ancestor without following symlinks."""
    descriptor = os.open(path.anchor, _DIRECTORY_FLAGS)
    try:
        for part in path.parts[1:]:
            if protected_package is not None and _is_package_runtime(descriptor, part, protected_package):
                raise HeadlessScanError("invalid_input_path")
            child = os.open(part, _DIRECTORY_FLAGS, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def _open_member(parent: int, name: str, info: os.stat_result, *, is_directory: bool) -> Iterator[int]:
    flags = _DIRECTORY_FLAGS if is_directory else _FILE_FLAGS
    descriptor = os.open(name, flags, dir_fd=parent)
    try:
        if _signature(os.fstat(descriptor)) != _signature(info):
            raise HeadlessScanError("input_changed")
        yield descriptor
        if _signature(os.fstat(descriptor)) != _signature(info):
            raise HeadlessScanError("input_changed")
    finally:
        os.close(descriptor)
