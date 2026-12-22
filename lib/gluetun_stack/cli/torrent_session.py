"""Access to the verified, running qBittorrent Web API."""

from __future__ import annotations

import os
import subprocess
from contextlib import contextmanager
from typing import TYPE_CHECKING

from gluetun_stack.cli.status import collect_stack_status
from gluetun_stack.compose import resolve_stack_topology, resolve_tracker_mode
from gluetun_stack.constants import DEFAULT_TRACKER_MODE
from gluetun_stack.netns import port_in_use
from gluetun_stack.qbt_client import (
    TORRENT_MIN_HASH_PREFIX,
    TORRENT_WEBUI_PORT,
    QbtLoopbackClient,
    read_qbt_password_secret,
)
from gluetun_stack.text_sanitize import printable

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path
    from typing import Any


TORRENT_ACTIVE_STATES = frozenset(
    {
        "downloading",
        "uploading",
        "metaDL",
        "forcedDL",
        "forcedUP",
        "forcedMetaDL",
        "checkingDL",
        "checkingUP",
        "checkingResumeData",
        "allocating",
        "moving",
        "stalledDL",
        "queuedDL",
    }
)


def require_verified_qbt_running(
    code_dir: Path,
    state_dir: Path,
    *,
    run_live_check: bool = False,
    qbt_port: int = TORRENT_WEBUI_PORT,
) -> None:
    """Raise ValueError unless the full-profile stack is monitored, ready, listening.

    With run_live_check, check-connection.sh must also pass.
    """
    env_path = state_dir / ".env" if (state_dir / ".env").is_file() else None
    profile, _, _ = resolve_stack_topology(env_path, environ={})
    if profile != "full":
        raise ValueError(
            "qBittorrent is unavailable in STACK_PROFILE=vpn-only; "
            "switch to STACK_PROFILE=full to manage torrents"
        )
    status = collect_stack_status(
        code_dir, state_dir, probe=False, include_telemetry=False
    )
    if status.get("profile", "full") != "full":
        raise ValueError(
            "qBittorrent is unavailable in STACK_PROFILE=vpn-only; "
            "switch to STACK_PROFILE=full to manage torrents"
        )
    if (
        status["state"] != "running"
        or not status["monitor"]["running"]
        or not status["monitor"]["ready"]
    ):
        raise ValueError(
            "refusing to access qBittorrent: stack is not verified and running "
            f"(state: {status['state']}); run gluetun-stack start"
        )
    if not port_in_use(qbt_port):
        raise ValueError(
            f"refusing to access qBittorrent: Web UI is not listening on "
            f"127.0.0.1:{qbt_port}"
        )
    if run_live_check:
        check_env = os.environ.copy()
        if code_dir.resolve() != state_dir.resolve():
            check_env["GLUETUN_STACK_HOME"] = str(state_dir)
        check_res = subprocess.run(  # noqa: S603
            [str(code_dir / "check-connection.sh")],
            cwd=state_dir,
            env=check_env,
            check=False,
        )
        if check_res.returncode != 0:
            raise ValueError(
                f"refusing to access qBittorrent: live verification failed "
                f"(exit {check_res.returncode})"
            )


def resolve_torrent_hashes(
    items: list[dict[str, Any]], queries: Sequence[str]
) -> list[dict[str, Any]]:
    """Map hash prefixes to unique torrents in query order, dropping repeats.

    Raises ValueError on short or non-hex, unmatched, or ambiguous prefixes.
    """
    resolved: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw_query in queries:
        query = raw_query.strip().lower()
        if (
            len(query) < TORRENT_MIN_HASH_PREFIX
            or not all(ch in "0123456789abcdef" for ch in query)
        ):
            raise ValueError(
                f"invalid torrent hash or prefix '{raw_query}': "
                f"expected at least {TORRENT_MIN_HASH_PREFIX} hex characters"
            )
        matches = [
            item
            for item in items
            if str(item.get("hash") or "").lower().startswith(query)
        ]
        if not matches:
            raise ValueError(f"no torrent found matching hash prefix '{raw_query}'")
        if len(matches) > 1:
            preview = ", ".join(
                f"{str(m.get('hash', ''))[:8]} ({printable(m.get('name', ''))})"
                for m in matches[:5]
            )
            raise ValueError(
                f"ambiguous hash prefix '{raw_query}' matches multiple torrents: "
                f"{preview}"
            )
        item = matches[0]
        item_hash = str(item.get("hash") or "").lower()
        if item_hash not in seen:
            seen.add(item_hash)
            resolved.append(item)
    return resolved


def active_tracker_mode(state_dir: Path) -> str:
    """Configured tracker mode, or the default when .env is missing or invalid."""
    env_path = state_dir / ".env"
    try:
        return resolve_tracker_mode(env_path, environ={})
    except (OSError, ValueError):
        return DEFAULT_TRACKER_MODE


_open_clients: list[QbtLoopbackClient] = []


@contextmanager
def ending_sessions() -> Iterator[None]:
    """Log out of every session that connect_verified_qbt opens inside this block."""
    try:
        yield
    finally:
        while _open_clients:
            _open_clients.pop().close()


def connect_verified_qbt(
    code_dir: Path,
    state_dir: Path,
    *,
    run_live_check: bool,
    qbt_port: int,
) -> QbtLoopbackClient:
    """Logged-in loopback qBittorrent client, after the running-stack checks."""
    require_verified_qbt_running(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    password = read_qbt_password_secret(state_dir)
    client = QbtLoopbackClient(port=qbt_port)
    _open_clients.append(client)
    client.login(password)
    return client
