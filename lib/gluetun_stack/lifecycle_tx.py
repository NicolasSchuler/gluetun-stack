"""Shared pinned-runtime preflight helpers for lifecycle operations."""

from __future__ import annotations

from collections.abc import Callable

from gluetun_stack.compose import verify_docker_loopback_version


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
