#!/usr/bin/env python3

"""Open host-only monitor state without following links into other files."""

from __future__ import annotations

import fcntl
import json
import os
import sys
import time
from contextlib import suppress
from pathlib import Path

if sys.version_info < (3, 11):  # noqa: UP036 - guards macOS /usr/bin/python3 3.9
    sys.stderr.write(
        "FAIL: Python 3.11 or newer is required "
        f"(found {sys.version_info.major}.{sys.version_info.minor}); "
        "install a current Python (for example, brew install python)\n"
    )
    raise SystemExit(1)

_LIB_DIR = str(Path(__file__).resolve().parent)
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

from gluetun_stack import monitor_state as _ms  # noqa: E402

check_lock = _ms.check_lock_files
clear_lock = _ms.clear_lock_files
open_directory = _ms.open_monitor_directory
open_file = _ms.open_monitor_file
_query_posix_write_lock = _ms.query_posix_write_lock
rotate_log = _ms.rotate_log_fd
write_status_json_bytes = _ms.write_status_json_bytes

MONITOR_GUARD_FD = 8
LIFECYCLE_GUARD_FD = 9


def write_status_json(directory: int, payload: bytes) -> None:
    """Atomically write mode-0600 status.json inside the private monitor dir."""
    parsed = json.loads(payload.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise TypeError("status.json payload must be a JSON object")
    encoded = (json.dumps(parsed, indent=2, sort_keys=True) + "\n").encode("utf-8")
    if len(encoded) > 65536:
        raise ValueError("status.json exceeds 64 KiB limit")
    write_status_json_bytes(directory, encoded)


def _is_posix_write_locked(descriptor: int) -> bool:
    locked, _ = _query_posix_write_lock(descriptor)
    return locked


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
