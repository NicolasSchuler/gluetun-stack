"""The permanent lifecycle guard and checker process entry points."""

from __future__ import annotations

import fcntl
import os
import time
from contextlib import suppress
from pathlib import Path

from gluetun_stack.fs_security import (
    check_private_owner,
    open_runtime_directory,
    open_runtime_file,
)
from gluetun_stack.verb_args import expect_args, strip_separator

LIFECYCLE_DESCRIPTOR = 9


LIFECYCLE_SCRIPTS = {"start-stack.sh", "stop-stack.sh", "stack-compose.sh"}


def lifecycle_guard(project: Path, *, create: bool) -> int:
    """Open .monitor/lifecycle.guard as an owner-checked fd; the caller closes it.

    With create, the directory is made mode 700 and the guard mode 600.
    """
    directory_path = project / ".monitor"
    if create:
        directory_path.mkdir(mode=0o700, exist_ok=True)
    directory = open_runtime_directory(directory_path)
    try:
        if create:
            os.fchmod(directory, 0o700)
        guard = open_runtime_file(directory, "lifecycle.guard", create=create)
        if create:
            os.fchmod(guard, 0o600)
        return guard
    finally:
        os.close(directory)


def inherited_lifecycle_guard(guard: int) -> bool:
    """Prove FD9 is the named guard and owns or can acquire its flock."""
    import fcntl

    try:
        inherited = os.fstat(LIFECYCLE_DESCRIPTOR)
        check_private_owner(inherited, regular=True)
        actual = os.fstat(guard)
        if (inherited.st_dev, inherited.st_ino) != (actual.st_dev, actual.st_ino):
            return False
        fcntl.flock(LIFECYCLE_DESCRIPTOR, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, ValueError):
        return False
    else:
        return True


def lifecycle_check(project: Path) -> bool:
    """True when inherited FD 9 is this project's guard and owns or takes its lock."""
    # Check FD9 first: opening the guard must never manufacture the inherited FD.
    try:
        os.fstat(LIFECYCLE_DESCRIPTOR)
        guard = lifecycle_guard(project, create=False)
    except (OSError, ValueError):
        return False
    try:
        return inherited_lifecycle_guard(guard)
    finally:
        os.close(guard)


def lifecycle_exec(
    code_dir: Path,
    script: str,
    arguments: list[str],
    *,
    state_dir: Path | None = None,
) -> None:
    """Exec an allowlisted lifecycle script with lifecycle.guard locked on FD 9.

    Reuses a verified inherited lock; raises ValueError for other scripts or when
    another lifecycle operation holds the guard. Does not return on success.
    """
    import fcntl
    from pathlib import Path as _Path

    code_root = code_dir.resolve()
    state_root = code_root if state_dir is None else state_dir.resolve()
    script_path = _Path(script)
    in_project = script_path == _Path(script_path.name) or (
        script_path.is_absolute() and script_path.parent.resolve() == code_root
    )
    if script_path.name not in LIFECYCLE_SCRIPTS or not in_project:
        raise ValueError("invalid lifecycle entry point")
    # Capture inherited identity before new opens could occupy a previously closed 9.
    inherited_valid = lifecycle_check(state_root)
    guard = lifecycle_guard(state_root, create=True)
    if inherited_valid and inherited_lifecycle_guard(guard):
        os.close(guard)
    else:
        import time

        acquired = False
        for attempt in range(5):
            try:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if attempt < 4:
                    time.sleep(0.01)
        if not acquired:
            os.close(guard)
            raise ValueError("another stack lifecycle operation is running") from None
        if guard != LIFECYCLE_DESCRIPTOR:
            os.dup2(guard, LIFECYCLE_DESCRIPTOR)
            os.close(guard)
    os.set_inheritable(LIFECYCLE_DESCRIPTOR, True)
    environment = os.environ.copy()
    environment["STACK_LIFECYCLE_PID"] = str(os.getpid())
    if state_root != code_root:
        environment["GLUETUN_STACK_HOME"] = str(state_root)
    os.execve(  # noqa: S606
        "/bin/sh",
        ["sh", str(code_root / script_path.name), *arguments],
        environment,
    )


def checker_exec(
    code_dir: Path, script: str, *, state_dir: Path | None = None
) -> None:
    """Exec check-connection.sh, in its own process group when possible.

    Raises ValueError for any other script; does not return on success.
    """
    from contextlib import suppress
    from pathlib import Path as _Path

    code_root = code_dir.resolve()
    state_root = code_root if state_dir is None else state_dir.resolve()
    script_path = _Path(script)
    in_project = script_path == _Path(script_path.name) or (
        script_path.is_absolute() and script_path.parent.resolve() == code_root
    )
    if script_path.name != "check-connection.sh" or not in_project:
        raise ValueError("invalid connection checker entry point")
    pgid_owned = False
    with suppress(PermissionError, OSError):
        os.setpgid(0, 0)
        pgid_owned = True
    environment = os.environ.copy()
    pid_str = str(os.getpid())
    environment["STACK_CHECKER_EXEC_PID"] = pid_str
    if state_root != code_root:
        environment["GLUETUN_STACK_HOME"] = str(state_root)
    if pgid_owned:
        environment["STACK_CHECKER_PGID"] = pid_str
    else:
        environment.pop("STACK_CHECKER_PGID", None)
    os.execve(  # noqa: S606
        "/bin/sh",
        ["sh", str(code_root / "check-connection.sh")],
        environment,
    )


def checker_worker(
    code_dir: Path, phase: str, *, state_dir: Path | None = None
) -> None:
    """Exec one check-connection.sh phase: prepare, qbittorrent, ipv6, or ipv4.

    Raises ValueError for an unknown phase; does not return on success.
    """
    from contextlib import suppress

    if phase not in ("prepare", "qbittorrent", "ipv6", "ipv4"):
        raise ValueError("invalid checker worker phase")
    code_root = code_dir.resolve()
    state_root = code_root if state_dir is None else state_dir.resolve()
    with suppress(PermissionError, OSError):
        os.setpgid(0, 0)
    environment = os.environ.copy()
    pid_str = str(os.getpid())
    environment["STACK_CHECKER_EXEC_PID"] = pid_str
    environment["STACK_CHECKER_PHASE"] = phase
    if state_root != code_root:
        environment["GLUETUN_STACK_HOME"] = str(state_root)
    if os.getpgrp() == os.getpid():
        environment["STACK_CHECKER_PGID"] = pid_str
    else:
        environment.pop("STACK_CHECKER_PGID", None)
    os.execve(  # noqa: S606
        "/bin/sh",
        ["sh", str(code_root / "check-connection.sh")],
        environment,
    )


def acquire_lifecycle_flock(guard: int) -> None:
    """Take guard's exclusive lock, retrying briefly; ValueError if still held."""
    for attempt in range(5):
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if attempt < 4:
                time.sleep(0.01)
        else:
            return
    raise ValueError("another stack lifecycle operation is running")


def probe_lifecycle_lock(state_dir: Path) -> bool:
    """True when another process holds lifecycle.guard; False if absent or unsafe."""
    guard_path = state_dir / ".monitor/lifecycle.guard"
    if not guard_path.exists():
        return False
    try:
        guard = lifecycle_guard(state_dir, create=False)
    except (OSError, ValueError):
        return False
    try:
        try:
            fcntl.flock(guard, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        else:
            fcntl.flock(guard, fcntl.LOCK_UN)
            return False
    finally:
        os.close(guard)


def acquire_lifecycle_fd9(state_dir: Path) -> int:
    """Lock lifecycle.guard and move it to inheritable FD 9 for child scripts."""
    guard = lifecycle_guard(state_dir, create=True)
    try:
        acquire_lifecycle_flock(guard)
    except BaseException:
        os.close(guard)
        raise
    if guard != LIFECYCLE_DESCRIPTOR:
        os.dup2(guard, LIFECYCLE_DESCRIPTOR)
        os.close(guard)
    os.set_inheritable(LIFECYCLE_DESCRIPTOR, True)
    return LIFECYCLE_DESCRIPTOR


def close_lifecycle_fd9() -> None:
    """Close FD 9; the lock lasts while an inheriting child still holds it."""
    with suppress(OSError):
        os.close(LIFECYCLE_DESCRIPTOR)


def verb_checker_exec(raw: list[str]) -> int:
    """`checker-exec [--state-dir D] PROJECT SCRIPT`: exec the checker."""
    clean = list(raw)
    state_dir_opt: Path | None = None
    if clean[:1] == ["--state-dir"]:
        if len(clean) < 2:
            raise ValueError("--state-dir requires a path")
        state_dir_opt = Path(clean[1])
        clean = clean[2:]
    project, script = expect_args("checker-exec", clean, 2)
    checker_exec(Path(project), script, state_dir=state_dir_opt)
    return 0


def verb_checker_worker(raw: list[str]) -> int:
    """`checker-worker [--state-dir D] PROJECT PHASE`: exec one phase."""
    clean = list(raw)
    state_dir_opt = None
    if clean[:1] == ["--state-dir"]:
        if len(clean) < 2:
            raise ValueError("--state-dir requires a path")
        state_dir_opt = Path(clean[1])
        clean = clean[2:]
    project, phase = expect_args("checker-worker", clean, 2)
    checker_worker(Path(project), phase, state_dir=state_dir_opt)
    return 0


def verb_lifecycle_check(raw: list[str]) -> int:
    """`lifecycle-check PROJECT`: exit 0 when FD 9 holds the guard."""
    (project,) = expect_args("lifecycle-check", raw, 1)
    return 0 if lifecycle_check(Path(project)) else 1


def verb_lifecycle_exec(raw: list[str]) -> int:
    """`lifecycle-exec [--state-dir D] PROJECT SCRIPT ARGS...`: exec under the guard."""
    clean = list(raw)
    state_dir_opt: Path | None = None
    if clean[:1] == ["--state-dir"]:
        if len(clean) < 2:
            raise ValueError("--state-dir requires a path")
        state_dir_opt = Path(clean[1])
        clean = clean[2:]
    clean = strip_separator(clean)
    if len(clean) < 2:
        raise ValueError("lifecycle-exec requires project and script")
    lifecycle_exec(Path(clean[0]), clean[1], clean[2:], state_dir=state_dir_opt)
    return 0
