"""Stop/start steps shared by `upgrade-images` and `reconnect`."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from contextlib import suppress
from typing import TYPE_CHECKING

from gluetun_stack.compose import resolve_socks5_config, resolve_wireguard_mtu
from gluetun_stack.constants import DEFAULT_TRACKER_MODE, DEFAULT_VPN_SOCKS5_PORT
from gluetun_stack.diagnose_redact import (
    build_diagnostic_path_replacements,
    collect_local_secret_scrub_values,
    redact_diagnostic_text,
)
from gluetun_stack.errors import CommandTimeout
from gluetun_stack.lifecycle import LIFECYCLE_DESCRIPTOR, close_lifecycle_fd9
from gluetun_stack.monitor_state import probe_monitor_live
from gluetun_stack.process import run_bounded

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any


UPGRADE_START_TIMEOUT_SECONDS = 300


UPGRADE_STOP_TIMEOUT_SECONDS = 1900


UPGRADE_MONITOR_HANDOFF_SECONDS = 45


_UPGRADE_FAILURE_RULES: tuple[tuple[str, tuple[str, ...], str, str], ...] = (
    (
        "leak_detected",
        ("LEAK:", "public-IP leak", "outside the tunnel"),
        "A public-IP or IPv6 leak was detected during post-upgrade verification.",
        "Keep previous images active and review firewall/routing compatibility.",
    ),
    (
        "qbt_config_migration",
        (
            "qBittorrent_new.conf",
            "migration",
            "Meta\\MigrationVersion",
            "configuration is not valid UTF-8",
            "invalid qBittorrent",
        ),
        "Updated qBittorrent image expects an incompatible configuration format.",
        "Previous qBittorrent.conf was restored; check upstream release notes.",
    ),
    (
        "qbt_preferences",
        (
            "WebUI\\LocalHostAuth",
            "WebUI\\AuthSubnetWhitelist",
            "qBittorrent",
            "non-forwarded VPN binding",
            "setPreferences",
        ),
        "qBittorrent failed preference or Web UI verification on the new image.",
        "Check qBittorrent default setting changes in upstream release notes.",
    ),
    (
        "qbt_entrypoint_privilege",
        ("setresgid", "setresuid", "doas:", "qbtUser", "Permission denied"),
        "The updated qBittorrent image failed its entrypoint privilege hand-off.",
        "Verify cap_add (CHOWN, SETUID, SETGID, KILL) against the entrypoint.",
    ),
    (
        "gluetun_control_server",
        (
            "control-server",
            "control server",
            "/v1/vpn/status",
            "401",
            "HTTP_CONTROL_SERVER",
        ),
        "Gluetun's closed control-server policy check failed on the new image.",
        "Review gluetun/control-server-auth.toml against the Gluetun release.",
    ),
    (
        "gluetun_firewall_dns",
        (
            "iptables",
            "ip6tables",
            "resolv.conf",
            "post-rules.txt",
            "DNS_REBINDING",
            "port 53",
        ),
        "Gluetun's firewall or DNS-over-TLS checks failed on the new image.",
        "Review Gluetun firewall rules, post-rules.txt, and DoT settings.",
    ),
    (
        "gluetun_port_forwarding",
        ("forwarded_port", "NAT-PMP", "port forwarding", "VPN_PORT_FORWARDING"),
        "Gluetun port-forwarding verification failed on the new image.",
        "Verify /tmp/gluetun/forwarded_port and hook behavior in the new image.",
    ),
    (
        "proxy_guard",
        ("vpn-proxy", "proxy-guard", "HTTPPROXY_STEALTH", "proxy_upstream"),
        "The shared VPN proxy guard failed verification after the image update.",
        "Verify python:3-alpine compatibility with gluetun/proxy-guard.py.",
    ),
    (
        "network_or_timeout",
        (
            "did not report healthy within",
            "did not become ready within",
            "could not be completed within",
            "timed out",
        ),
        "The updated stack timed out before passing health and live checks.",
        "Retry later or inspect release notes for slower startup behavior.",
    ),
)


def classify_upgrade_failure(
    output: str,
    *,
    stage: str = "verify",
    code_dir: Path | None = None,
    state_dir: Path | None = None,
) -> dict[str, Any]:
    """Classify a post-upgrade verification failure with redacted evidence lines."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    path_replacements = (
        build_diagnostic_path_replacements(code_dir, state_dir)
        if code_dir is not None and state_dir is not None
        else ()
    )
    secret_literals = (
        collect_local_secret_scrub_values(state_dir)
        if state_dir is not None
        else ()
    )

    category = "unknown"
    summary = "Post-upgrade verification failed."
    hint = "Inspect the redacted output lines below and upstream release notes."
    matched: list[str] = []

    for rule_cat, needles, rule_summary, rule_hint in _UPGRADE_FAILURE_RULES:
        hits = [
            line
            for line in lines
            if any(needle.lower() in line.lower() for needle in needles)
        ]
        if hits:
            category = rule_cat
            summary = rule_summary
            hint = rule_hint
            matched = hits[-8:]
            break

    if not matched:
        matched = [
            line
            for line in lines
            if line.startswith(
                ("LEAK:", "FAIL:", "Runtime:", "NOT READY:", "UNKNOWN:")
            )
        ][-8:] or lines[-8:]

    redacted_lines = [
        redact_diagnostic_text(
            line,
            redact_ips=True,
            path_replacements=path_replacements,
            secret_literals=secret_literals,
        )
        for line in matched
    ]
    return {
        "stage": stage,
        "category": category,
        "summary": summary,
        "hint": hint,
        "matched_lines": redacted_lines,
    }


def stream_lifecycle_script(
    script_path: Path,
    args: list[str],
    *,
    code_dir: Path,
    state_dir: Path,
    extra_env: dict[str, str] | None = None,
    timeout: float,
    emit_to: Any,
    pass_fd9: bool = True,
    isolated_process_group: bool = False,
    active_proc_holder: list[subprocess.Popen[str] | None] | None = None,
) -> tuple[int, str]:
    """Run a lifecycle script, echoing output to emit_to; return (rc, output).

    Passes lifecycle.guard as FD 9 by default; on timeout the script is
    terminated, then killed, and rc is 124.
    """
    env = os.environ.copy()
    env.setdefault("NO_COLOR", "1")
    env.setdefault("COMPOSE_PROGRESS", "plain")
    env["STACK_LIFECYCLE_PID"] = str(os.getpid())
    if code_dir.resolve() != state_dir.resolve():
        env["GLUETUN_STACK_HOME"] = str(state_dir)
    if extra_env:
        env.update(extra_env)
    pass_fds: tuple[int, ...] = (LIFECYCLE_DESCRIPTOR,) if pass_fd9 else ()
    proc = subprocess.Popen(  # noqa: S603
        ["/bin/sh", str(script_path), *args],
        cwd=state_dir,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        pass_fds=pass_fds,
        start_new_session=isolated_process_group,
    )
    if active_proc_holder is not None:
        active_proc_holder[0] = proc
    chunks: list[str] = []

    def _reader() -> None:
        if proc.stdout is None:
            return
        for line in proc.stdout:
            chunks.append(line)
            if emit_to is not None:
                emit_to.write(line)
                emit_to.flush()

    reader_thread = threading.Thread(target=_reader, daemon=True)
    reader_thread.start()
    try:
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        with suppress(OSError):
            proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            with suppress(OSError):
                proc.kill()
            proc.wait(timeout=5)
        rc = 124
        chunks.append(f"FAIL: {script_path.name} timed out after {int(timeout)}s\n")
    finally:
        reader_thread.join(timeout=5)
        if proc.stdout is not None:
            with suppress(OSError):
                proc.stdout.close()
        if active_proc_holder is not None:
            active_proc_holder[0] = None
    return rc, "".join(chunks)


def confirm_stack_stopped(
    code_dir: Path,
    state_dir: Path,
    *,
    stream_fn: Any = None,
) -> bool:
    """Stop again after a start that failed or was cut short; True once verified.

    start-stack.sh rolls itself back, but a script that was killed can't. Only
    stop-stack.sh's own verdict may back the claim that the stack is stopped.
    """
    runner = stream_lifecycle_script if stream_fn is None else stream_fn
    status, _ = runner(
        code_dir / "stop-stack.sh",
        ["--timeout", "0"],
        code_dir=code_dir,
        state_dir=state_dir,
        timeout=UPGRADE_STOP_TIMEOUT_SECONDS,
        emit_to=None,
        isolated_process_group=True,
    )
    return status in (0, 2)


STOP_NOT_CONFIRMED = (
    "the stack could not be confirmed stopped; "
    "run gluetun-stack stop --timeout 0 now"
)


def handoff_monitor_after_upgrade(
    code_dir: Path,
    state_dir: Path,
    *,
    runtime_json: str,
    vpn_mode: str,
    profile: str,
    proxy_enabled: bool,
    proxy_port: int,
    tracker_mode: str = DEFAULT_TRACKER_MODE,
    emit_to: Any,
    timeout_seconds: int = UPGRADE_MONITOR_HANDOFF_SECONDS,
) -> tuple[bool, bool, str | None]:
    """Launch monitor, release FD 9 as soon as monitor holds its guard, wait ready.

    Returns (monitor_ready, fd9_released, failure_message).
    """
    monitor_files = code_dir / "lib/monitor-files.py"
    monitor_dir = state_dir / ".monitor"
    try:
        prep_rc, _ = run_bounded(
            [sys.executable, str(monitor_files), str(monitor_dir), "prepare"],
            10.0,
            65536,
        )
    except (OSError, ValueError, CommandTimeout):
        return False, False, "could not prepare monitor private state"
    if prep_rc != 0:
        return False, False, "monitor private state is unsafe or unavailable"

    mon_env = os.environ.copy()
    mon_env["VPN_MODE"] = vpn_mode
    mon_env["STACK_PROFILE"] = profile
    mon_env["TRACKER_MODE"] = tracker_mode
    mon_env["VPN_PROXY_ENABLED"] = "1" if proxy_enabled else "0"
    mon_env["VPN_PROXY_PORT"] = str(proxy_port)
    env_file_path = state_dir / ".env"
    if env_file_path.is_file():
        s5_enabled, s5_port = resolve_socks5_config(
            env_file_path, proxy_enabled=proxy_enabled, proxy_port=proxy_port
        )
        mtu_val = resolve_wireguard_mtu(env_file_path)
    else:
        s5_enabled, s5_port, mtu_val = False, DEFAULT_VPN_SOCKS5_PORT, None
    mon_env["VPN_SOCKS5_ENABLED"] = "1" if s5_enabled else "0"
    mon_env["VPN_SOCKS5_PORT"] = str(s5_port)
    if mtu_val is not None:
        mon_env["WIREGUARD_MTU"] = str(mtu_val)
    else:
        mon_env.pop("WIREGUARD_MTU", None)
    mon_env["STACK_RUNTIME_TARGET"] = runtime_json
    mon_env["STACK_RUNTIME_PROJECT"] = str(state_dir)
    if code_dir.resolve() != state_dir.resolve():
        mon_env["GLUETUN_STACK_HOME"] = str(state_dir)

    try:
        launched = subprocess.Popen(  # noqa: S603
            [
                sys.executable,
                str(monitor_files),
                str(monitor_dir),
                "run",
                "--detach",
            ],
            cwd=state_dir,
            env=mon_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
        )
    except OSError as exc:
        return False, False, f"could not launch monitor: {exc}"

    fd9_released = False
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        live, pid, ready = probe_monitor_live(state_dir)
        if live and pid == launched.pid:
            if not fd9_released:
                close_lifecycle_fd9()
                fd9_released = True
            if ready:
                if emit_to is not None:
                    emit_to.write(
                        f"PASS: stack monitor is watching (pid {pid})\n"
                    )
                    emit_to.flush()
                return True, fd9_released, None
        if launched.poll() is not None:
            break
        time.sleep(0.5)

    live, pid, ready = probe_monitor_live(state_dir)
    if live and pid == launched.pid and not fd9_released:
        close_lifecycle_fd9()
        fd9_released = True
    if live and ready:
        return True, fd9_released, None
    if live:
        return (
            False,
            fd9_released,
            "monitor is running but did not complete initial verification",
        )
    return False, fd9_released, "monitor exited before completing initial verification"
