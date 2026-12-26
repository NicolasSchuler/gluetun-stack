"""Unified host .monitor/ state guard, POSIX lock, process-identity, and status IO."""

from __future__ import annotations

import fcntl
import os
import struct
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

from gluetun_stack.fs_security import (
    atomic_write_in_dir,
    check_private_owner,
    fchmod_if_needed,
    read_safe_text,
)
from gluetun_stack.verb_args import expect_args

LOCK_FILES: tuple[str, ...] = (
    "pid",
    "started",
    "checker-pid",
    "checker-started",
    "ready",
)
# Every check adds its whole transcript. After a bad night the log is what explains
# it, so the night must not push its own beginning out.
MAX_LOG_LINES = 20_000
MAX_LOG_READ_BYTES = 4 * 1024 * 1024
RETAINED_LOG_LINES = 10_000
RETAINED_LOG_BYTES = 2 * 1024 * 1024
MAX_STATUS_BYTES = 128 * 1024


def open_monitor_directory(path: str | Path, *, parent: int | None = None) -> int:
    """Open `.monitor` without following symlinks, enforcing owner and mode 0700."""
    descriptor = os.open(
        path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
    )
    try:
        info = os.fstat(descriptor)
        check_private_owner(info)
        fchmod_if_needed(descriptor, 0o700, info)
    except (OSError, ValueError):
        os.close(descriptor)
        raise
    return descriptor


def open_monitor_file(
    directory: int, name: str, *, create: bool = False, append: bool = False
) -> int:
    """Open a regular `.monitor` file via dir_fd, enforcing owner and mode 0600."""
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    if create:
        flags |= os.O_CREAT
    if append:
        flags |= os.O_APPEND
    descriptor = os.open(name, flags, 0o600, dir_fd=directory)
    try:
        info = os.fstat(descriptor)
        check_private_owner(info, regular=True)
        fchmod_if_needed(descriptor, 0o600, info)
    except (OSError, ValueError):
        os.close(descriptor)
        raise
    return descriptor


def check_lock_files(directory: int) -> None:
    """Validate ownership and non-symlink status of legacy `.monitor/lock/*` files."""
    try:
        lock = open_monitor_directory("lock", parent=directory)
    except FileNotFoundError:
        return
    try:
        for name in LOCK_FILES:
            try:
                descriptor = open_monitor_file(lock, name)
            except FileNotFoundError:
                continue
            os.close(descriptor)
    finally:
        os.close(lock)


def clear_lock_files(directory: int) -> None:
    """Remove stale `.monitor/lock/*` entries via dir_fd without following symlinks."""
    try:
        lock = open_monitor_directory("lock", parent=directory)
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


def rotate_log_fd(descriptor: int) -> None:
    """Keep monitor.log bounded in place without replacing its open inode."""
    size = os.fstat(descriptor).st_size
    # A file of N bytes cannot hold more than N newlines.
    if size <= MAX_LOG_LINES:
        return
    with os.fdopen(os.dup(descriptor), "r+b") as handle:
        handle.seek(max(0, size - MAX_LOG_READ_BYTES))
        content = handle.read(MAX_LOG_READ_BYTES)
        if size <= len(content) and content.count(b"\n") <= MAX_LOG_LINES:
            return
        retained = b"\n".join(content.split(b"\n")[-(RETAINED_LOG_LINES + 1) :])[
            -RETAINED_LOG_BYTES:
        ]
        handle.seek(0)
        handle.write(retained)
        handle.truncate()


def write_status_json_bytes(directory: int, payload: bytes) -> None:
    """Atomically write bounded mode-0600 `status.json` inside `.monitor`."""
    if len(payload) > MAX_STATUS_BYTES:
        raise ValueError(f"status.json payload exceeds {MAX_STATUS_BYTES} bytes")
    atomic_write_in_dir(
        directory,
        "status.json",
        payload,
        mode=0o600,
        check_existing_owner=True,
    )


def query_posix_write_lock(fd: int) -> tuple[bool, int | None]:
    """Query whether another process holds an exclusive POSIX lock on fd."""
    if sys.platform == "darwin":
        query = struct.pack("qqihh", 0, 0, 0, fcntl.F_WRLCK, os.SEEK_SET)
        res = fcntl.fcntl(fd, fcntl.F_GETLK, query)
        _, _, holder_pid, ltype, _ = struct.unpack("qqihh", res)
        if ltype != fcntl.F_UNLCK:
            return True, (holder_pid if holder_pid > 0 else None)
        return False, None
    try:
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True, None
    else:
        fcntl.lockf(fd, fcntl.LOCK_UN)
        return False, None


def probe_monitor_live(state_dir: Path) -> tuple[bool, int | None, bool]:
    """Return (monitor_running, pid, ready_marker_exists) without spawning processes."""
    monitor_dir = state_dir / ".monitor"
    guard_path = monitor_dir / "monitor.guard"
    ready = (monitor_dir / "lock/ready").is_file()
    pid: int | None = None
    pid_file = monitor_dir / "lock/pid"
    if pid_file.is_file():
        with suppress(OSError, ValueError):
            pid_text = read_safe_text(pid_file, max_bytes=32).strip()
            if pid_text.isdigit() and int(pid_text) > 0:
                pid = int(pid_text)
    if not guard_path.exists():
        return False, None, False
    try:
        dir_fd = open_monitor_directory(monitor_dir)
    except (OSError, ValueError):
        return False, None, False
    try:
        try:
            fd = os.open(
                "monitor.guard",
                os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=dir_fd,
            )
        except OSError:
            return False, None, False
        try:
            check_private_owner(os.fstat(fd), regular=True)
            locked, kernel_pid = query_posix_write_lock(fd)
        except (OSError, ValueError):
            return False, None, False
        else:
            if locked:
                return True, (pid if pid is not None else kernel_pid), ready
            return False, None, False
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)


def _ps_process_info(pid: int, *, utc: bool) -> tuple[str, str, str] | None:
    """Inspect a process's state, lstart (5 tokens), and command in ONE `ps` call."""
    env = os.environ.copy()
    if utc:
        env["LC_ALL"] = "C"
        env["TZ"] = "UTC"
    try:
        proc = subprocess.run(  # noqa: S603
            ["/bin/ps", "-p", str(pid), "-o", "state=,lstart=,command="],
            env=env,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    line = proc.stdout.strip()
    if not line:
        return None
    parts = line.split(None, 6)
    if len(parts) < 7:
        return None
    proc_state = parts[0]
    started = " ".join(parts[1:6])
    command = parts[6]
    return proc_state, started, command


CHECKER_COMMAND_MARKERS: tuple[str, ...] = ("check-connection.sh", "check-cli")


def find_process_holder(
    pid_file: Path,
    started_file: Path,
    expected_command: str | tuple[str, ...],
) -> int | None:
    """Return live non-zombie PID if pid/started files match command + kernel lstart."""
    if not pid_file.is_file() or not started_file.is_file():
        return None
    try:
        pid_text = read_safe_text(pid_file, max_bytes=32).strip()
        expected_started = read_safe_text(started_file, max_bytes=128).strip()
    except (OSError, ValueError):
        return None
    if not pid_text.isdigit() or int(pid_text) <= 0 or not expected_started:
        return None
    pid = int(pid_text)
    try:
        os.kill(pid, 0)
    except PermissionError:
        pass
    except OSError:
        return None

    utc_info = _ps_process_info(pid, utc=True)
    if utc_info is None:
        return None
    proc_state, utc_started, command = utc_info
    if not proc_state or proc_state.startswith("Z"):
        return None
    markers = (
        (expected_command,)
        if isinstance(expected_command, str)
        else expected_command
    )
    if not any(marker in command for marker in markers):
        return None

    if expected_started.startswith("UTC:"):
        return pid if f"UTC:{utc_started}" == expected_started else None
    if utc_started == expected_started:
        return pid
    local_info = _ps_process_info(pid, utc=False)
    if local_info is not None and local_info[1] == expected_started:
        return pid
    return None


def assert_monitor_and_checker_inactive(state_dir: Path) -> None:
    """Verify no monitor guard lock or live monitor/checker process exists."""
    mon_live, _, _ = probe_monitor_live(state_dir)
    if mon_live:
        raise ValueError(
            "a monitor is still active; stop the stack before switching"
        )
    monitor_dir = state_dir / ".monitor"
    if monitor_dir.exists() or monitor_dir.is_symlink():
        try:
            dir_fd = open_monitor_directory(monitor_dir)
        except (OSError, ValueError) as exc:
            raise ValueError(
                "monitor lock metadata indicates an active monitor or checker; "
                "stop the stack before switching"
            ) from exc
        try:
            check_lock_files(dir_fd)
            try:
                guard_fd = open_monitor_file(dir_fd, "monitor.guard")
            except FileNotFoundError:
                guard_fd = None
            if guard_fd is not None:
                try:
                    locked, _ = query_posix_write_lock(guard_fd)
                    if locked:
                        raise ValueError(
                            "monitor lock metadata indicates an active monitor "
                            "or checker; stop the stack before switching"
                        )
                finally:
                    os.close(guard_fd)
        except (OSError, ValueError) as exc:
            if "active monitor" in str(exc):
                raise
            raise ValueError(
                "monitor lock metadata indicates an active monitor or checker; "
                "stop the stack before switching"
            ) from exc
        finally:
            os.close(dir_fd)

    lock_dir = monitor_dir / "lock"
    if lock_dir.is_dir() and (
        find_process_holder(
            lock_dir / "pid", lock_dir / "started", "monitor-stack.sh"
        )
        is not None
        or find_process_holder(
            lock_dir / "checker-pid",
            lock_dir / "checker-started",
            CHECKER_COMMAND_MARKERS,
        )
        is not None
    ):
        raise ValueError(
            "a monitor or checker is still active; "
            "stop the stack before switching"
        )


def ensure_private_monitor_dir(state_dir: Path) -> int:
    """Ensure .monitor/ exists with mode 0700 and return its verified dir_fd."""
    monitor_dir = state_dir / ".monitor"
    if monitor_dir.is_symlink():
        raise ValueError(".monitor must not be a symbolic link")
    if not monitor_dir.exists():
        monitor_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    return open_monitor_directory(monitor_dir)


def save_container_log(state_dir: Path, raw_text: str) -> None:
    """Save a redacted tail of container logs to .monitor/gluetun-last.log."""
    from gluetun_stack.diagnose_redact import (
        build_diagnostic_path_replacements,
        collect_local_secret_scrub_values,
        redact_diagnostic_text,
    )

    secret_literals: set[str] = set()
    path_replacements: list[tuple[str, str]] = []
    with suppress(OSError, ValueError):
        secret_literals = collect_local_secret_scrub_values(state_dir)
    with suppress(OSError, ValueError):
        path_replacements = build_diagnostic_path_replacements(state_dir, state_dir)
    log_text = redact_diagnostic_text(
        raw_text[:262144],
        path_replacements=path_replacements,
        secret_literals=secret_literals,
    ).strip()
    if log_text:
        mon_fd = ensure_private_monitor_dir(state_dir)
        try:
            atomic_write_in_dir(
                mon_fd,
                "gluetun-last.log",
                (log_text + "\n").encode("utf-8", "replace"),
                mode=0o600,
                check_existing_owner=True,
            )
        finally:
            os.close(mon_fd)


def verb_save_container_log(raw: list[str]) -> int:
    """`save-container-log STATE_DIR`: keep stdin's redacted log."""
    (state_arg,) = expect_args("save-container-log", raw, 1)
    save_container_log(Path(state_arg), sys.stdin.read(262144))
    return 0
