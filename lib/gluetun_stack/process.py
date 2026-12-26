"""Bounded subprocess capture with routing variables removed."""

from __future__ import annotations

import os
import signal
import sys
from typing import Any

from gluetun_stack.errors import CommandTimeout
from gluetun_stack.verb_args import strip_separator

_TRACKED_SIGNALS: tuple[int, ...] = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


def install_signal_handlers(
    handler: Any,
    signals: tuple[int, ...] = _TRACKED_SIGNALS,
) -> dict[int, Any]:
    """Install handler on each signal not already SIG_IGN; return saved handlers."""
    saved: dict[int, Any] = {}
    for sig in signals:
        prev = signal.getsignal(sig)
        if prev != signal.SIG_IGN:
            saved[sig] = signal.signal(sig, handler)
    return saved


def restore_signal_handlers(saved: dict[int, Any]) -> None:
    """Restore previously replaced signal handlers (idempotent)."""
    for sig, prev in list(saved.items()):
        signal.signal(sig, prev)
    saved.clear()


class _BoundedSignal(BaseException):
    def __init__(self, signum: int) -> None:
        self.signum = signum


ROUTING_ENV_VARS = (
    "CONTAINER_HOST",
    "CONTAINER_CONNECTION",
    "CONTAINER_SSHKEY",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
)


COMPOSE_SCRUB_VARS = (
    "COMPOSE_FILE",
    "COMPOSE_PROFILES",
    "COMPOSE_ENV_FILES",
    "COMPOSE_DISABLE_ENV_FILE",
    "COMPOSE_PATH_SEPARATOR",
    "COMPOSE_STATUS_STDOUT",
)


def clean_routing_env() -> dict[str, str]:
    """Copy of os.environ minus routing variables that could retarget the engine."""
    env = os.environ.copy()
    for name in ROUTING_ENV_VARS:
        env.pop(name, None)
    return env


def run_bounded(
    command: list[str],
    seconds: float,
    byte_limit: int,
    *,
    env: dict[str, str] | None = None,
    stderr: int | None = None,
    abort_on_parent_death: bool = False,
) -> tuple[int, bytes]:
    """Capture a subprocess's complete stdout within time and size limits."""
    import math
    import select
    import subprocess
    import threading
    import time
    from contextlib import suppress

    if (
        not command
        or not math.isfinite(seconds)
        or seconds <= 0
        or byte_limit < 1
    ):
        raise ValueError("expected positive limits and a command")
    deadline = time.monotonic() + seconds
    parent_pid = os.getppid() if abort_on_parent_death else 0
    tracked_signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    saved_handlers: dict[int, object] = {}

    def handle_signal(signum: int, _frame: object) -> None:
        # A stop reaches this process through its group and by its own ID. The
        # second signal must not interrupt the cleanup that the first one began.
        for sig in saved_handlers:
            signal.signal(sig, signal.SIG_IGN)
        raise _BoundedSignal(signum)

    on_main_thread = threading.current_thread() is threading.main_thread()
    if on_main_thread:
        for sig in tracked_signals:
            prev = signal.getsignal(sig)
            if prev != signal.SIG_IGN:
                saved_handlers[sig] = signal.signal(sig, handle_signal)
    process: subprocess.Popen[bytes] | None = None
    completed = False
    caught_signum: int | None = None
    try:
        try:
            process = subprocess.Popen(  # noqa: S603
                command,
                stdout=subprocess.PIPE,
                stderr=stderr,
                env=env,
                start_new_session=True,
            )
            if process.stdout is None:
                raise OSError("could not capture command output")
            descriptor = process.stdout.fileno()
            output = bytearray()
            while True:
                if parent_pid > 1 and os.getppid() != parent_pid:
                    raise _BoundedSignal(signal.SIGTERM)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CommandTimeout(seconds)
                wait_slice = min(remaining, 0.25) if parent_pid > 1 else remaining
                readable, _, _ = select.select([descriptor], [], [], wait_slice)
                if not readable:
                    if time.monotonic() >= deadline:
                        raise CommandTimeout(seconds)
                    continue
                chunk = os.read(
                    descriptor, min(65536, byte_limit + 1 - len(output))
                )
                if not chunk:
                    break
                output.extend(chunk)
                if len(output) > byte_limit:
                    raise ValueError(f"command output exceeds {byte_limit} bytes")
            while True:
                if parent_pid > 1 and os.getppid() != parent_pid:
                    raise _BoundedSignal(signal.SIGTERM)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CommandTimeout(seconds)
                wait_slice = min(remaining, 0.25) if parent_pid > 1 else remaining
                try:
                    status = process.wait(timeout=wait_slice)
                    break
                except subprocess.TimeoutExpired:
                    continue
            completed = True
        finally:
            if process is not None:
                if not completed:
                    with suppress(ProcessLookupError, PermissionError):
                        os.killpg(process.pid, signal.SIGKILL)
                    with suppress(OSError, subprocess.TimeoutExpired):
                        process.wait(timeout=5)
                if process.stdout is not None:
                    with suppress(OSError):
                        process.stdout.close()
        if status == 0 and b"\0" in output:
            raise ValueError("command output contains a NUL byte")
        return (128 + abs(status) if status < 0 else status), bytes(output)
    except _BoundedSignal as exc:
        caught_signum = exc.signum
    finally:
        if on_main_thread:
            for sig, prev in saved_handlers.items():
                signal.signal(sig, prev)  # type: ignore[arg-type]
    if caught_signum is not None:
        prev_handler = saved_handlers.get(caught_signum)
        if callable(prev_handler) and prev_handler is not signal.default_int_handler:
            prev_handler(caught_signum, None)
        return 128 + caught_signum, b""
    return 1, b""


def run_unbounded_group(
    command: list[str],
    *,
    cwd: object = None,
    env: dict[str, str] | None = None,
    capture_stdout: bool = False,
    suppress_stdout: bool = False,
    stderr: int | None = None,
    kill_grace_seconds: float = 5.0,
) -> tuple[int, bytes]:
    """Run a command in its own process group, reaping the whole group on abort."""
    import subprocess
    from contextlib import suppress

    stdout_opt: int | None = (
        subprocess.PIPE
        if capture_stdout
        else (subprocess.DEVNULL if suppress_stdout else None)
    )
    proc = subprocess.Popen(  # noqa: S603
        command,
        cwd=cwd,  # type: ignore[arg-type]
        env=env,
        stdout=stdout_opt,
        stderr=stderr,
        start_new_session=True,
    )
    completed = False
    try:
        if capture_stdout:
            out, _ = proc.communicate()
            rc = proc.returncode
        else:
            out = b""
            rc = proc.wait()
        completed = True
        return (128 + abs(rc) if rc < 0 else rc), out
    finally:
        if not completed:
            with suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=kill_grace_seconds)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError, PermissionError, OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
                with suppress(OSError, subprocess.SubprocessError):
                    proc.wait(timeout=kill_grace_seconds)
            except OSError:
                pass
            # Ensure no orphaned grandchild remains in the interrupted process group.
            with suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(proc.pid, signal.SIGKILL)
        if proc.stdout is not None:
            with suppress(OSError):
                proc.stdout.close()


def bounded_output(
    command: list[str],
    seconds: float,
    byte_limit: int,
    *,
    env: dict[str, str] | None = None,
    always_output: bool = False,
) -> int:
    """Capture a subprocess's complete stdout within time and size limits."""
    status, output = run_bounded(
        command, seconds, byte_limit, env=env, abort_on_parent_death=True
    )
    if status == 0 or always_output:
        sys.stdout.buffer.write(output)
    return status


def verb_bounded_output(raw: list[str]) -> int:
    """`bounded-output [--always-output] SECONDS BYTES COMMAND...`: bounded capture."""
    clean = list(raw)
    always_out = False
    while clean and clean[0] == "--always-output":
        always_out = True
        clean.pop(0)
    clean = strip_separator(clean)
    if len(clean) < 2:
        raise ValueError("bounded-output requires seconds and byte_limit")
    return bounded_output(
        clean[2:], float(clean[0]), int(clean[1]), always_output=always_out
    )
