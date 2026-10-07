#!/usr/bin/env python3

"""Open host-only monitor state without following links into other files."""

from __future__ import annotations

import argparse
import fcntl
import os
import shutil
import stat
import sys
from contextlib import suppress
from pathlib import Path


def check_owner(descriptor: int, *, regular: bool = False) -> None:
    info = os.fstat(descriptor)
    if info.st_uid != os.getuid():
        raise ValueError("monitor state must belong to the current user")
    if regular and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise ValueError("monitor files must be regular, unshared files")


def open_directory(path: str | Path, *, parent: int | None = None) -> int:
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "action", choices=("prepare", "inspect-lock", "clear-lock", "run", "rotate")
    )
    args = parser.parse_args()
    try:
        args.directory.mkdir(mode=0o700, exist_ok=True)
        directory = open_directory(args.directory)
        try:
            if args.action in ("run", "clear-lock"):
                # POSIX record locks survive exec but are not inherited by children.
                # Keep this file permanently: unlinking it would allow two owners
                # to lock different inodes. The shell retains our open descriptor.
                guard = open_file(directory, "monitor.guard", create=True)
                try:
                    fcntl.lockf(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(guard)
                    if args.action == "clear-lock":
                        raise ValueError(
                            "a monitor still owns the process lock"
                        ) from None
                    print("PASS: a stack monitor already owns the process lock")
                    return 0
                os.set_inheritable(guard, True)
            check_lock(directory)
            if args.action == "inspect-lock":
                return 0
            if args.action == "clear-lock":
                with suppress(FileNotFoundError):
                    shutil.rmtree(args.directory / "lock")
                os.close(guard)
                return 0
            descriptor = open_file(
                directory, "monitor.log", create=True, append=args.action == "run"
            )
            try:
                if args.action == "rotate":
                    rotate_log(descriptor)
                elif args.action == "run":
                    os.dup2(descriptor, 1)
                    os.dup2(descriptor, 2)
                    environment = os.environ.copy()
                    environment["STACK_MONITOR_LOGGED_PID"] = str(os.getpid())
                    script = Path(__file__).resolve().parents[1] / "monitor-stack.sh"
                    # Fixed repository script; no command text from log/state.
                    os.execve("/bin/sh", ["sh", str(script)], environment)  # noqa: S606
            finally:
                os.close(descriptor)
        finally:
            os.close(directory)
    except (OSError, ValueError) as exc:
        print(f"FAIL: could not open private monitor state: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
