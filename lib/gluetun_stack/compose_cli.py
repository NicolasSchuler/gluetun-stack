"""Single-process implementation for direct `stack-compose.sh` execution.

Replaces the chain of shell helper invocations (`resolve-state-dir`,
`lifecycle-exec`, `runtime-init`, `verified-engine`, `docker-loopback-version`,
`stage-assets`, `compose-ready`, `compose-files`) with one Python process while
preserving the exact CLI contract, `lifecycle.guard` serialization, pinned
runtime verification, and scrubbed Compose environment.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack.compose import verify_docker_loopback_version
from gluetun_stack.errors import CommandTimeout
from gluetun_stack.host_paths import resolve_state_dir, stage_assets
from gluetun_stack.lifecycle import (
    inherited_lifecycle_guard,
    lifecycle_check,
    lifecycle_guard,
)
from gluetun_stack.process import install_signal_handlers, restore_signal_handlers
from gluetun_stack.runtime import (
    EngineAccess,
    prepare_compose_invocation,
    probe_compose_ready,
    resolve_runtime_init,
    runtime_error,
    verified_engine_command,
    verify_live_endpoint,
)
from gluetun_stack.verb_args import strip_separator

if TYPE_CHECKING:
    from collections.abc import Iterator


class _ComposeSignal(BaseException):
    def __init__(self, signum: int) -> None:
        self.signum = signum


_DEFAULT_ACCESS = EngineAccess()

READ_ONLY_SUBCOMMANDS = frozenset(
    {
        "config",
        "ps",
        "logs",
        "images",
        "ls",
        "version",
        "help",
        "top",
        "port",
        "events",
        "stats",
        "volumes",
    }
)
NO_LOOPBACK_SUBCOMMANDS = frozenset({"down", "stop", "rm", "kill", "pause", "pull"})


@contextlib.contextmanager
def hold_lifecycle_guard(state_dir: Path) -> Iterator[None]:
    """Acquire or reuse lifecycle.guard for a serialized lifecycle operation."""
    inherited_valid = lifecycle_check(state_dir)
    guard = lifecycle_guard(state_dir, create=True)
    if inherited_valid and inherited_lifecycle_guard(guard):
        os.close(guard)
        yield
        return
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
    try:
        yield
    finally:
        os.close(guard)


def _run_pinned_engine_query(
    engine: str,
    name: str,
    endpoint: str,
    args: list[str],
    *,
    access: EngineAccess = _DEFAULT_ACCESS,
) -> tuple[int, str]:
    status, cmd = verified_engine_command(
        engine, name, endpoint, args, access=access
    )
    if status != 0:
        return status, ""
    try:
        rc, raw = access.run(cmd, 10.0, 65536, env=access.clean_env())
    except (CommandTimeout, OSError, ValueError) as exc:
        access.report(f"stack-helpers: {exc}")
        return 2, ""
    return rc, raw.decode("utf-8", errors="replace").strip()


def runtime_preflight(
    engine: str,
    name: str,
    endpoint: str,
    *,
    access: EngineAccess = _DEFAULT_ACCESS,
) -> int:
    """Validate rootless Podman or Linux Docker containers; 0 pass, 1 fail, 2 error."""
    if engine == "podman":
        rc, rootless = _run_pinned_engine_query(
            engine,
            name,
            endpoint,
            ["info", "--format", "{{.Host.Security.Rootless}}"],
            access=access,
        )
        if rc != 0:
            return 2
        if rootless == "true":
            print(f"PASS: selected Podman connection is rootless ({name})")
            return 0
        if rootless == "false":
            print("FAIL: selected Podman connection is rootful", file=sys.stderr)
            return 1
        return runtime_error("could not read Podman rootless status")

    rc, os_type = _run_pinned_engine_query(
        engine, name, endpoint, ["info", "--format", "{{.OSType}}"], access=access
    )
    if rc != 0:
        return 2
    if os_type == "linux":
        print(f"PASS: selected Docker context serves Linux containers ({name})")
        return 0
    if not os_type:
        return runtime_error("could not read Docker server OS")
    print("FAIL: Docker must run Linux containers", file=sys.stderr)
    return 1


def _require_docker_loopback_version(engine: str, name: str, endpoint: str) -> int:
    if engine != "docker":
        return 0
    rc, version = _run_pinned_engine_query(
        engine, name, endpoint, ["version", "--format", "{{.Server.Version}}"]
    )
    if rc != 0:
        return 2
    ok, err_msg, err_rc = verify_docker_loopback_version(version)
    if not ok:
        print(f"stack-helpers: {err_msg}", file=sys.stderr)
        return err_rc
    return 0


def verb_compose_cli(raw: list[str]) -> int:
    """`compose-cli -- CODE_DIR [SUBCOMMAND ARGS...]`: run Compose for this stack."""
    clean = strip_separator(raw)
    if not clean:
        raise ValueError("compose-cli requires a code directory")
    code_dir = Path(clean[0])
    compose_args = clean[1:]
    prog = os.environ.get("GLUETUN_STACK_PROG") or "stack-compose.sh"

    if not compose_args:
        print(f"Usage: {prog} SUBCOMMAND [ARGS...]", file=sys.stderr)
        return 1
    subcommand = compose_args[0]
    if subcommand.startswith("-"):
        print(
            "Supply a Compose subcommand first; project and file selection are fixed",
            file=sys.stderr,
        )
        return 1

    mutating = subcommand not in READ_ONLY_SUBCOMMANDS
    home_raw = os.environ.get("GLUETUN_STACK_HOME")
    state_dir = resolve_state_dir(home_raw, create=mutating) if home_raw else code_dir
    if not mutating and not state_dir.is_dir():
        print(
            f"FAIL: stack state directory does not exist: {state_dir}",
            file=sys.stderr,
        )
        return 1
    os.chdir(state_dir)

    lock_cm = hold_lifecycle_guard(state_dir) if mutating else contextlib.nullcontext()
    active_proc: list[subprocess.Popen[bytes] | None] = [None]
    saved_signals: dict[int, object] = {}

    def _on_signal(signum: int, _frame: object) -> None:
        for sig in saved_signals:
            signal.signal(sig, signal.SIG_IGN)
        proc_now = active_proc[0]
        if proc_now is not None:
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(proc_now.pid, signal.SIGTERM)
        raise _ComposeSignal(signum)

    saved_signals = install_signal_handlers(_on_signal)
    try:
        with lock_cm:
            try:
                init_status, selected, _, _ = resolve_runtime_init(
                    str(state_dir), "", ""
                )
            except OSError:
                print(
                    "stack-helpers: runtime-init: could not access safe runtime state",
                    file=sys.stderr,
                )
                return 1
            except ValueError as exc:
                print(f"stack-helpers: runtime-init: {exc}", file=sys.stderr)
                return 1
            if init_status == 3:
                return 2
            if init_status != 0 or selected is None:
                return 1
            engine = selected["engine"]
            name = selected["name"]
            endpoint = selected["endpoint"]
            os.environ["STACK_RUNTIME_TARGET"] = json.dumps(
                selected, separators=(",", ":")
            )
            os.environ["STACK_RUNTIME_PROJECT"] = str(state_dir)

            same_dir = code_dir.resolve() == state_dir.resolve()
            assets_dir = str(code_dir if same_dir else state_dir / "assets")
            if mutating:
                if runtime_preflight(engine, name, endpoint) != 0:
                    return 1
                if subcommand not in NO_LOOPBACK_SUBCOMMANDS:
                    if _require_docker_loopback_version(engine, name, endpoint) != 0:
                        return 1
                    if not same_dir:
                        assets_dir = str(stage_assets(code_dir, state_dir))

            env_file = state_dir / ".env"
            if not env_file.is_file():
                print(
                    "FAIL: .env is missing; copy .env.example and set DOWNLOADS_PATH",
                    file=sys.stderr,
                )
                return 1

            ready_rc, provider, _, podman_machine = probe_compose_ready(
                engine, name, endpoint, env_file=env_file
            )
            if ready_rc != 0:
                return 1
            if verify_live_endpoint(engine, name, endpoint) != 0:
                return 2

            prepared = prepare_compose_invocation(
                provider=provider,
                engine=engine,
                name=name,
                expected_endpoint=endpoint,
                podman_machine=podman_machine,
                code_dir=code_dir,
                state_dir=state_dir,
                assets_dir=assets_dir,
                env_file=str(env_file),
                arguments=compose_args,
                topology_environ=None,
            )
            if prepared is None:
                return 2
            command, compose_env = prepared
            proc = subprocess.Popen(  # noqa: S603
                command,
                cwd=state_dir,
                env=compose_env,
                start_new_session=True,
            )
            active_proc[0] = proc
            try:
                rc = proc.wait()
                return 128 + abs(rc) if rc < 0 else rc
            except _ComposeSignal as exc:
                with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                    os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(
                        ProcessLookupError, PermissionError, OSError
                    ):
                        os.killpg(proc.pid, signal.SIGKILL)
                    with contextlib.suppress(OSError, subprocess.SubprocessError):
                        proc.wait(timeout=5)
                except OSError:
                    pass
                with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
                return 128 + exc.signum
            finally:
                active_proc[0] = None
    except _ComposeSignal as exc:
        return 128 + exc.signum
    finally:
        restore_signal_handlers(saved_signals)
