#!/usr/bin/env python3

"""Open host-only monitor state without following links into other files."""

from __future__ import annotations

import fcntl
import os
import stat
import sys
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
    if action not in ("prepare", "inspect-lock", "clear-lock", "run", "rotate"):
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
                try:
                    fcntl.lockf(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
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
                        if require_unlocked:
                            try:
                                fcntl.lockf(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            except BlockingIOError:
                                raise ValueError(
                                    "a monitor still owns the process lock"
                                ) from None
                    finally:
                        os.close(guard)
                check_lock(directory)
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
                    environment["STACK_MONITOR_LOGGED_PID"] = str(os.getpid())
                    script = Path(__file__).resolve().parents[1] / "monitor-stack.sh"
                    # Fixed repository script; no command text from log/state.
                    os.execve("/bin/sh", ["sh", str(script)], environment)  # noqa: S606
            finally:
                if descriptor_open:
                    os.close(descriptor)
        finally:
            if directory_open:
                os.close(directory)
    except (OSError, ValueError) as exc:
        print(f"FAIL: could not open private monitor state: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
