#!/usr/bin/env python3

"""Open host-only monitor state without following links into other files."""

from __future__ import annotations

import fcntl
import os
import stat
import struct
import sys
import time
from contextlib import suppress

if sys.version_info < (3, 11):  # noqa: UP036 - guards macOS /usr/bin/python3 3.9
    sys.stderr.write(
        "FAIL: Python 3.11 or newer is required "
        f"(found {sys.version_info.major}.{sys.version_info.minor}); "
        "install a current Python (for example, brew install python)\n"
    )
    raise SystemExit(1)

MONITOR_GUARD_FD = 8
LIFECYCLE_GUARD_FD = 9


def check_owner(descriptor: int, *, regular: bool = False) -> None:
    info = os.fstat(descriptor)
    if info.st_uid != os.getuid():
        raise ValueError("monitor state must belong to the current user")
    if regular and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise ValueError("monitor files must be regular, unshared files")


def open_directory(path: str, *, parent: int | None = None) -> int:
    descriptor = os.open(
        path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
    )
    try:
        check_owner(descriptor)
        os.fchmod(descriptor, 0o700)
    except (OSError, ValueError):
        os.close(descriptor)
        raise
    return descriptor


def open_file(
    directory: int, name: str, *, create: bool = False, append: bool = False
) -> int:
    # NONBLOCK also prevents a planted FIFO from hanging startup/teardown.
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    if create:
        flags |= os.O_CREAT
    if append:
        flags |= os.O_APPEND
    descriptor = os.open(name, flags, 0o600, dir_fd=directory)
    try:
        check_owner(descriptor, regular=True)
        os.fchmod(descriptor, 0o600)
    except (OSError, ValueError):
        os.close(descriptor)
        raise
    return descriptor


def check_lock(directory: int) -> None:
    try:
        lock = open_directory("lock", parent=directory)
    except FileNotFoundError:
        return
    try:
        for name in ("pid", "started", "checker-pid", "checker-started", "ready"):
            try:
                descriptor = open_file(lock, name)
            except FileNotFoundError:
                continue
            os.close(descriptor)
    finally:
        os.close(lock)


def clear_lock(directory: int) -> None:
    try:
        lock = open_directory("lock", parent=directory)
    except FileNotFoundError:
        return
    try:
        with os.scandir(lock) as entries:
            for entry in entries:
                os.unlink(entry.name, dir_fd=lock)
    finally:
        os.close(lock)
    with suppress(FileNotFoundError):
        os.rmdir("lock", dir_fd=directory)


def rotate_log(descriptor: int) -> None:
    # Keep the inode used by the running monitor's O_APPEND descriptor. Bound
    # bytes as well as lines, and never open a predictable temporary filename.
    with os.fdopen(os.dup(descriptor), "r+b") as handle:
        size = os.fstat(descriptor).st_size
        handle.seek(max(0, size - 1024 * 1024))
        content = handle.read(1024 * 1024)
        if size <= len(content) and content.count(b"\n") <= 2000:
            return
        retained = b"\n".join(content.split(b"\n")[-1001:])[-512 * 1024 :]
        handle.seek(0)
        handle.write(retained)
        handle.truncate()


def write_status_json(directory: int, payload: bytes) -> None:
    """Atomically write mode-0600 status.json inside the private monitor dir."""
    import json
    import secrets

    parsed = json.loads(payload.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise TypeError("status.json payload must be a JSON object")
    encoded = (json.dumps(parsed, indent=2, sort_keys=True) + "\n").encode("utf-8")
    if len(encoded) > 65536:
        raise ValueError("status.json exceeds 64 KiB limit")
    # Refuse replacing a symlink or hard-linked status.json.
    try:
        existing = os.open(
            "status.json",
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory,
        )
    except FileNotFoundError:
        pass
    else:
        try:
            check_owner(existing, regular=True)
        finally:
            os.close(existing)
    temp_name = f".status.tmp-{secrets.token_hex(12)}"
    fd = os.open(
        temp_name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
        dir_fd=directory,
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, "status.json", src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temp_name, dir_fd=directory)


def _is_posix_write_locked(descriptor: int) -> bool:
    if sys.platform == "darwin":
        query = struct.pack("qqihh", 0, 0, 0, fcntl.F_WRLCK, os.SEEK_SET)
        res = fcntl.fcntl(descriptor, fcntl.F_GETLK, query)
        _, _, _, ltype, _ = struct.unpack("qqihh", res)
        return ltype != fcntl.F_UNLCK
    try:
        fcntl.lockf(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    else:
        fcntl.lockf(descriptor, fcntl.LOCK_UN)
        return False


def _acquire_posix_write_lock(descriptor: int) -> bool:
    for attempt in range(5):
        try:
            fcntl.lockf(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if attempt < 4:
                time.sleep(0.01)
        else:
            return True
    return False


def _parse_monitor_args(argv: list[str]) -> tuple[str, str, bool, bool]:
    require_unlocked = False
    detach = False
    positional: list[str] = []
    for item in argv:
        if item == "--require-unlocked":
            require_unlocked = True
        elif item == "--detach":
            detach = True
        elif item in ("-h", "--help"):
            print(
                "Usage: monitor-files.py DIRECTORY ACTION "
                "[--require-unlocked] [--detach]"
            )
            raise SystemExit(0)
        elif item.startswith("-"):
            raise ValueError(f"unknown option: {item}")
        else:
            positional.append(item)
    if len(positional) != 2:
        raise ValueError("expected DIRECTORY and ACTION")
    directory_arg, action = positional
    if action not in (
        "prepare",
        "inspect-lock",
        "clear-lock",
        "run",
        "rotate",
        "write-status",
    ):
        raise ValueError(f"unsupported action: {action}")
    if detach and action != "run":
        raise ValueError("--detach is only supported with the run action")
    return directory_arg, action, require_unlocked, detach


def main() -> int:
    try:
        directory_arg, action, require_unlocked, detach = _parse_monitor_args(
            sys.argv[1:]
        )
        os.makedirs(directory_arg, mode=0o700, exist_ok=True)  # noqa: PTH103
        directory = open_directory(directory_arg)
        if directory in (MONITOR_GUARD_FD, LIFECYCLE_GUARD_FD):
            moved = fcntl.fcntl(directory, fcntl.F_DUPFD_CLOEXEC, 10)
            os.close(directory)
            directory = moved
        directory_open = True
        try:
            if action in ("run", "clear-lock"):
                # POSIX record locks survive exec but are not inherited by children.
                # Keep this file permanently: unlinking it would allow two owners
                # to lock different inodes. Pin the descriptor before locking so
                # closing the original FD never drops the record lock.
                guard = open_file(directory, "monitor.guard", create=True)
                if action == "run" and guard != MONITOR_GUARD_FD:
                    os.dup2(guard, MONITOR_GUARD_FD)
                    os.close(guard)
                    guard = MONITOR_GUARD_FD
                if not _acquire_posix_write_lock(guard):
                    os.close(guard)
                    if action == "clear-lock":
                        raise ValueError(
                            "a monitor still owns the process lock"
                        ) from None
                    print("PASS: a stack monitor already owns the process lock")
                    return 0
                if action == "clear-lock":
                    try:
                        check_lock(directory)
                        clear_lock(directory)
                    finally:
                        os.close(guard)
                    return 0
                os.set_inheritable(guard, True)
            if action == "inspect-lock":
                try:
                    guard = open_file(directory, "monitor.guard")
                except FileNotFoundError:
                    guard = None
                if guard is not None:
                    try:
                        if require_unlocked and _is_posix_write_locked(guard):
                            raise ValueError("a monitor still owns the process lock")
                    finally:
                        os.close(guard)
                check_lock(directory)
                return 0
            if action == "write-status":
                write_status_json(directory, sys.stdin.buffer.read(65537))
                return 0
            check_lock(directory)
            descriptor = open_file(
                directory, "monitor.log", create=True, append=action == "run"
            )
            descriptor_open = True
            try:
                if action == "rotate":
                    rotate_log(descriptor)
                elif action == "run":
                    from pathlib import Path

                    resolved_dir = Path(directory_arg).resolve()
                    if resolved_dir.name != ".monitor":
                        raise ValueError("monitor directory must be named .monitor")
                    state_dir = resolved_dir.parent
                    existing_home = os.environ.get("GLUETUN_STACK_HOME")
                    if (
                        existing_home
                        and Path(existing_home).resolve(strict=False) != state_dir
                    ):
                        raise ValueError(
                            "GLUETUN_STACK_HOME disagrees with monitor directory"
                        )

                    os.dup2(descriptor, 1)
                    os.dup2(descriptor, 2)
                    if descriptor not in (1, 2):
                        os.close(descriptor)
                        descriptor_open = False
                    os.close(directory)
                    directory_open = False
                    with suppress(OSError):
                        os.close(LIFECYCLE_GUARD_FD)
                    if detach and os.getsid(0) != os.getpid():
                        os.setsid()
                    environment = os.environ.copy()
                    environment.pop("STACK_LIFECYCLE_PID", None)
                    environment.pop("SHOW_IPS", None)
                    environment["STACK_MONITOR_LOGGED_PID"] = str(os.getpid())
                    code_dir = Path(__file__).resolve().parents[1]
                    if state_dir != code_dir:
                        environment["GLUETUN_STACK_HOME"] = str(state_dir)
                    script = code_dir / "monitor-stack.sh"
                    # Fixed repository script; no command text from log/state.
                    os.execve("/bin/sh", ["sh", str(script)], environment)  # noqa: S606
            finally:
                if descriptor_open:
                    os.close(descriptor)
        finally:
            if directory_open:
                os.close(directory)
    except (OSError, ValueError, TypeError) as exc:
        print(f"FAIL: could not open private monitor state: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
