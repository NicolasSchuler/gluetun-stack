"""Bounded subprocess capture with routing variables removed."""

from __future__ import annotations

import os
import sys

from gluetun_stack.errors import CommandTimeout
from gluetun_stack.verb_args import strip_separator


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
) -> tuple[int, bytes]:
    """Capture a subprocess's complete stdout within time and size limits."""
    import math
    import select
    import signal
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
    parent_pid = os.getppid()

    def handle_signal(signum: int, _frame: object) -> None:
        # A stop reaches this process through its group and by its own ID. The
        # second signal must not interrupt the cleanup that the first one began.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        raise _BoundedSignal(signum)

    on_main_thread = threading.current_thread() is threading.main_thread()
    previous_term = None
    previous_int = None
    previous_hup = None
    if on_main_thread:
        previous_term = signal.signal(signal.SIGTERM, handle_signal)
        previous_int = signal.signal(signal.SIGINT, handle_signal)
        previous_hup = signal.signal(signal.SIGHUP, handle_signal)
    process: subprocess.Popen[bytes] | None = None
    completed = False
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
                    with suppress(OSError):
                        process.wait(timeout=5)
                if process.stdout is not None:
                    with suppress(OSError):
                        process.stdout.close()
        if status == 0 and b"\0" in output:
            raise ValueError("command output contains a NUL byte")
        return (128 + abs(status) if status < 0 else status), bytes(output)
    except _BoundedSignal as exc:
        return 128 + exc.signum, b""
    finally:
        if on_main_thread:
            signal.signal(signal.SIGTERM, previous_term)
            signal.signal(signal.SIGINT, previous_int)
            signal.signal(signal.SIGHUP, previous_hup)


def bounded_output(
    command: list[str],
    seconds: float,
    byte_limit: int,
    *,
    env: dict[str, str] | None = None,
    always_output: bool = False,
) -> int:
    """Capture a subprocess's complete stdout within time and size limits."""
    status, output = run_bounded(command, seconds, byte_limit, env=env)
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
