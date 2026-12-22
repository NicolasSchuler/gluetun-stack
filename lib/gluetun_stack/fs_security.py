"""Symlink-safe, owner-checked dir_fd filesystem primitives and atomic writers."""

from __future__ import annotations

import os
import stat
from contextlib import suppress
from pathlib import Path


def check_private_owner(info: os.stat_result, *, regular: bool = False) -> None:
    """Verify file/directory is owned by current UID, regular, and unshared."""
    if info.st_uid != os.getuid():
        raise ValueError("runtime state must be owned by the current user")
    if regular:
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("runtime state must be a regular, unshared file")
        if info.st_nlink != 1:
            raise ValueError("runtime state must be a regular, unshared file")
    elif not stat.S_ISDIR(info.st_mode):
        raise ValueError("expected a directory")


def fchmod_if_needed(
    fd: int, target_mode: int, info: os.stat_result | None = None
) -> None:
    """Apply fchmod only when the descriptor's mode differs from target_mode."""
    st = os.fstat(fd) if info is None else info
    if stat.S_IMODE(st.st_mode) != target_mode:
        os.fchmod(fd, target_mode)


def open_dir_fd(name: str | Path, *, parent: int | None = None) -> int:
    """Open a private user-owned directory without following symlinks."""
    descriptor = os.open(
        name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
    )
    try:
        check_private_owner(os.fstat(descriptor))
    except (OSError, ValueError):
        os.close(descriptor)
        raise
    return descriptor


def _check_code_dir_stat(info: os.stat_result) -> None:
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("expected a directory")
    if info.st_uid != os.getuid() and (info.st_mode & 0o022) != 0:
        raise ValueError("code directory must not be group- or world-writable")


def open_code_dir_fd(name: str | Path, *, parent: int | None = None) -> int:
    """Open a code directory (user or root owned, non-group/world-writable)."""
    descriptor = os.open(
        name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
    )
    try:
        _check_code_dir_stat(os.fstat(descriptor))
    except (OSError, ValueError):
        os.close(descriptor)
        raise
    return descriptor


def ensure_owned_subdir(parent_fd: int, name: str, mode: int) -> int:
    """Ensure a direct child directory exists, is user-owned, and has mode."""
    with suppress(FileExistsError):
        os.mkdir(name, mode, dir_fd=parent_fd)
    child_fd = open_dir_fd(name, parent=parent_fd)
    try:
        fchmod_if_needed(child_fd, mode)
    except (OSError, ValueError):
        os.close(child_fd)
        raise
    return child_fd


def open_parent_directory(
    path: Path, *, base_dir: Path | None = None, allow_code_owner: bool = False
) -> tuple[int, str]:
    """Open path's parent directory without following symlinks in workspace paths."""
    if not path.name or path.name in (".", ".."):
        raise ValueError("expected a regular file path")
    opener = open_code_dir_fd if allow_code_owner else open_dir_fd
    parent = path.parent
    anchor = Path.cwd() if base_dir is None else base_dir
    rel_parts: tuple[str, ...] | None = None
    if not path.is_absolute():
        rel_parts = parent.parts
    elif parent.is_relative_to(anchor):
        if base_dir is not None:
            rel_parts = parent.relative_to(anchor).parts
        elif not allow_code_owner:
            try:
                anchor_is_private = os.lstat(anchor).st_uid == os.getuid()
            except OSError:
                anchor_is_private = False
            if anchor_is_private:
                rel_parts = parent.relative_to(anchor).parts
    if rel_parts is not None:
        if ".." in rel_parts:
            raise ValueError("parent traversal is not allowed")
        current = opener(anchor if base_dir is not None else ".")
        try:
            for part in rel_parts:
                if part == ".":
                    continue
                nxt = opener(part, parent=current)
                os.close(current)
                current = nxt
        except BaseException:
            os.close(current)
            raise
        return current, path.name
    return opener(parent), path.name


def read_safe_bytes(
    path: Path,
    *,
    max_bytes: int,
    tail: bool = False,
    base_dir: Path | None = None,
) -> bytes:
    """Read a regular, unshared, user-owned file without following symlinks.

    A larger file raises, or yields its last max_bytes when tail is set.
    """
    directory, name = open_parent_directory(path, base_dir=base_dir)
    try:
        descriptor = os.open(
            name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory,
        )
        with os.fdopen(descriptor, "rb") as handle:
            info = os.fstat(handle.fileno())
            check_private_owner(info, regular=True)
            if tail:
                handle.seek(max(0, info.st_size - max_bytes))
                return handle.read(max_bytes)
            data = handle.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError(f"{path} exceeds {max_bytes} bytes")
            return data
    finally:
        os.close(directory)


def read_safe_code_bytes(
    path: Path, *, max_bytes: int, base_dir: Path | None = None
) -> bytes:
    """Read an immutable template/script from code_dir without following symlinks."""
    directory, name = open_parent_directory(
        path, base_dir=base_dir, allow_code_owner=True
    )
    try:
        descriptor = os.open(
            name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory,
        )
        with os.fdopen(descriptor, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("code file must be a regular file")
            if info.st_uid != os.getuid() and (info.st_mode & 0o022) != 0:
                raise ValueError("code file must not be group- or world-writable")
            data = handle.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError(f"{path} exceeds {max_bytes} bytes")
            return data
    finally:
        os.close(directory)


def read_safe_text(
    path: Path, *, max_bytes: int, base_dir: Path | None = None
) -> str:
    """Read a symlink-free, owner-verified private file as bounded UTF-8 text."""
    return read_safe_bytes(
        path, max_bytes=max_bytes, base_dir=base_dir
    ).decode("utf-8")


def read_safe_code_text(
    path: Path, *, max_bytes: int, base_dir: Path | None = None
) -> str:
    """Read a symlink-free bundled code/asset file as bounded UTF-8 text."""
    return read_safe_code_bytes(path, max_bytes=max_bytes, base_dir=base_dir).decode(
        "utf-8"
    )


def atomic_write_in_dir(
    directory_fd: int,
    filename: str,
    data: bytes,
    *,
    mode: int = 0o600,
    check_existing_owner: bool = True,
) -> None:
    """Atomically write bytes inside directory_fd via O_EXCL temp + fsync."""
    if check_existing_owner:
        try:
            existing = os.open(
                filename,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=directory_fd,
            )
        except FileNotFoundError:
            pass
        else:
            try:
                check_private_owner(os.fstat(existing), regular=True)
            finally:
                os.close(existing)
    prefix = filename if filename.startswith(".") else f".{filename}"
    temp_name = f"{prefix}-{os.urandom(12).hex()}"
    fd = os.open(
        temp_name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        mode,
        dir_fd=directory_fd,
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            fchmod_if_needed(handle.fileno(), mode)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(
            temp_name, filename, src_dir_fd=directory_fd, dst_dir_fd=directory_fd
        )
        os.fsync(directory_fd)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temp_name, dir_fd=directory_fd)


def atomic_write_private(
    path: Path,
    data: bytes,
    mode: int = 0o600,
    *,
    base_dir: Path | None = None,
) -> None:
    """Atomically write a private user-owned file at path."""
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    directory, name = open_parent_directory(path, base_dir=base_dir)
    try:
        atomic_write_in_dir(directory, name, data, mode=mode)
    finally:
        os.close(directory)


def write_secret_atomically(secrets_fd: int, filename: str, value: str) -> None:
    """Atomically write a mode-0600 secret line inside an opened secrets dir_fd."""
    atomic_write_in_dir(
        secrets_fd,
        filename,
        (value + "\n").encode("utf-8"),
        mode=0o600,
        check_existing_owner=True,
    )


def open_runtime_directory(path: Path) -> int:
    """Open a user-owned directory without following symlinks; caller closes it."""
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        check_private_owner(os.fstat(descriptor))
    except (OSError, ValueError):
        os.close(descriptor)
        raise
    return descriptor


def open_runtime_file(directory: int, name: str, *, create: bool = False) -> int:
    """Open name as a user-owned, single-link regular file (created mode 600).

    O_NOFOLLOW and O_NONBLOCK keep a planted symlink or FIFO from being used.
    """
    # NONBLOCK prevents a planted FIFO from hanging a lifecycle operation.
    flags = (os.O_RDWR if create else os.O_RDONLY) | os.O_NOFOLLOW | os.O_NONBLOCK
    if create:
        flags |= os.O_CREAT
    descriptor = os.open(name, flags, 0o600, dir_fd=directory)
    try:
        check_private_owner(os.fstat(descriptor), regular=True)
    except (OSError, ValueError):
        os.close(descriptor)
        raise
    return descriptor
