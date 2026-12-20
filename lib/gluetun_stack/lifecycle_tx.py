"""Shared lifecycle transaction primitives for upgrade_images and reconnect_stack."""

from __future__ import annotations

import signal
import subprocess
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from gluetun_stack.compose import verify_docker_loopback_version
from gluetun_stack.progress import emit_progress_event


def verify_pinned_docker_version(
    run_verified_engine: Callable[..., tuple[int, bytes]],
    engine: str,
    name: str,
    endpoint: str,
    *,
    timeout: float = 10.0,
) -> str | None:
    """Return an error string if a Docker Engine target is <28 or unreadable."""
    if engine != "docker":
        return None
    try:
        v_rc, v_raw = run_verified_engine(
            engine,
            name,
            endpoint,
            ["version", "--format", "{{.Server.Version}}"],
            timeout=timeout,
            byte_limit=16384,
        )
    except Exception as exc:
        return str(exc)
    if v_rc != 0:
        return "could not determine the Docker server version"
    ver_txt = v_raw.decode("utf-8", errors="replace").strip()
    ok, err_msg, _ = verify_docker_loopback_version(ver_txt)
    return None if ok else err_msg


class LifecycleTransaction:
    """Manage FD-9 lifecycle lock, signal handling, and structured progress events."""

    def __init__(
        self,
        state_dir: Path,
        *,
        stage_name: str,
        acquire_fd9: Callable[[Path], int],
        close_fd9: Callable[[], None],
        shield_stop_phase: bool = False,
    ) -> None:
        self.state_dir = state_dir
        self.stage_name = stage_name
        self._acquire_fd9 = acquire_fd9
        self._close_fd9 = close_fd9
        self._shield_stop_phase = shield_stop_phase
        self.fd9_held = False
        self.phase: list[str] = ["preflight"]
        self.active_proc: list[subprocess.Popen[str] | None] = [None]
        self.interrupted_sig: list[int | None] = [None]
        self._prev_sigint: Any = None
        self._prev_sigterm: Any = None

    def _on_signal(self, signum: int, _frame: Any) -> None:
        self.interrupted_sig[0] = signum
        if self._shield_stop_phase and self.phase[0] == "stop":
            return
        proc = self.active_proc[0]
        if proc is not None and proc.poll() is None:
            with suppress(OSError):
                proc.terminate()

    def set_phase(self, step: str, detail: str = "") -> None:
        self.phase[0] = step
        emit_progress_event(self.stage_name, step, detail)

    def release_fd9(self) -> None:
        if self.fd9_held:
            self._close_fd9()
            self.fd9_held = False

    def __enter__(self) -> LifecycleTransaction:
        self._acquire_fd9(self.state_dir)
        self.fd9_held = True
        self._prev_sigint = signal.getsignal(signal.SIGINT)
        self._prev_sigterm = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGINT, self._on_signal)
        signal.signal(signal.SIGTERM, self._on_signal)
        return self

    def __exit__(self, *_: object) -> None:
        signal.signal(signal.SIGINT, self._prev_sigint)
        signal.signal(signal.SIGTERM, self._prev_sigterm)
        self.release_fd9()
