"""`gluetun-stack self-test`: try to get around the VPN, and report what happened.

The live check reads Gluetun's own firewall and asks an echo service for the exit
address. This goes one step further: a throwaway container from another image,
without any privileges, joins Gluetun's network and tries to send packets around
the tunnel (`gluetun/observer.py`). It also compares the address that qBittorrent
learned from its peers, which is the address that matters for torrents.

A packet that gets out, or the Mac's own address where the VPN's should be, stops
the stack at once.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any

from gluetun_stack import monitor_state, safety_alerts, status_report
from gluetun_stack.cli.engine import (
    find_service_container_id,
    pinned_engine_cmd,
)
from gluetun_stack.cli.torrent_session import read_qbt_password_secret
from gluetun_stack.compose import resolve_stack_topology
from gluetun_stack.constants import SCHEMA_VERSION
from gluetun_stack.dotenv import dotenv_value
from gluetun_stack.errors import CommandTimeout, UsageError
from gluetun_stack.fs_security import read_safe_code_text
from gluetun_stack.journal import append_event
from gluetun_stack.netns import canonical_ipv4, is_safe_https_echo_url
from gluetun_stack.process import run_bounded
from gluetun_stack.qbt_client import QbtLoopbackClient

OBSERVER_IMAGE = "docker.io/library/python:3-alpine"
DEFAULT_IP_CHECK_URL = "https://api.ipify.org"
# Long enough to download the image once; the observer itself ends within 30 s.
OBSERVER_TIMEOUT_SECONDS = 90.0
_EMERGENCY_STOP_ORDER = ("vpn-proxy", "trackers-sync", "qbittorrent", "gluetun")
CHECK_VERDICTS = {
    0: ("pass", "The live check passed."),
    1: ("fail", "The live check found a problem and the VPN isn't safe to use."),
    2: ("unknown", "The live check could not be completed."),
    3: ("fail", "The live check found a leak and stopped the VPN."),
    4: ("fail", "The live check found a leak, and stopping the VPN failed."),
    5: ("unknown", "The VPN is still connecting."),
}
Check = dict[str, str]


def _check(name: str, status: str, message: str) -> Check:
    return {"id": name, "status": status, "message": message}


def judge_kill_switch(seen: dict[str, Any]) -> Check:
    """Decide from the observer's attempts whether anything got past the VPN."""
    outcomes = [
        (interface, family, outcome)
        for interface, families in seen["interfaces"].items()
        for family, outcome in families.items()
    ]
    escaped = sorted({name for name, _, outcome in outcomes if outcome == "sent"})
    if escaped:
        return _check(
            "kill_switch",
            "fail",
            f"A test packet left through {', '.join(escaped)} without the VPN.",
        )
    unclear = [outcome for _, _, outcome in outcomes if outcome.startswith("error")]
    # Gluetun always has an IPv4 way out, so a real attempt must have met the firewall.
    refused = any(kind == "ipv4" and what == "blocked" for _, kind, what in outcomes)
    if unclear or not refused:
        return _check(
            "kill_switch", "unknown", "The attempts to get around the VPN didn't run."
        )
    return _check(
        "kill_switch", "pass", "Every attempt to send data around the VPN was blocked."
    )


def judge_route(seen: dict[str, Any]) -> Check:
    """Ordinary traffic must start from the tunnel's own address."""
    tunnel, source = seen["tunnel_address"], seen["route_address"]
    if not tunnel or not source:
        return _check("route", "unknown", "The VPN tunnel isn't up right now.")
    if tunnel != source:
        return _check("route", "fail", "Ordinary traffic doesn't use the VPN tunnel.")
    return _check("route", "pass", "Ordinary traffic goes into the VPN tunnel.")


def judge_exit(seen: dict[str, Any], mac_address: str | None) -> Check:
    """The address a stranger sees must not be the Mac's."""
    exit_ip = seen["exit_ip"]
    if not exit_ip:
        return _check("exit_address", "unknown", "The public address wasn't reported.")
    if mac_address is None:
        return _check(
            "exit_address", "unknown", "This Mac's own address wasn't reported."
        )
    if exit_ip == mac_address:
        return _check("exit_address", "fail", "Websites see this Mac's own address.")
    return _check(
        "exit_address", "pass", "Websites see the VPN's address, not this Mac's."
    )


def judge_torrent_address(
    peers_see: str | None, exit_ip: str | None, mac_address: str | None
) -> Check:
    """Judge the address qBittorrent's peers report back to it."""
    name = "torrent_address"
    if not peers_see:
        return _check(
            name, "unknown", "No torrent peer has reported an address yet."
        )
    if mac_address is not None and peers_see == mac_address:
        return _check(name, "fail", "Torrent peers see this Mac's own address.")
    if exit_ip is None or peers_see != exit_ip:
        return _check(
            name,
            "unknown",
            "Torrent peers last reported another address, probably from before "
            "the VPN reconnected.",
        )
    return _check(name, "pass", "Torrent peers see the VPN's address.")


def overall(checks: list[Check]) -> str:
    """Peers may simply not have answered yet, so that check can't spoil a pass."""
    if any(check["status"] == "fail" for check in checks):
        return "fail"
    required = [check for check in checks if check["id"] != "torrent_address"]
    if not required or any(check["status"] != "pass" for check in required):
        return "unknown"
    return "pass"


def _ipv4_or_none(text: str) -> str | None:
    return canonical_ipv4(text)


def _resolve_echo_url(state_dir: Path, keys: tuple[str, ...]) -> str | None:
    """Resolve and validate an HTTPS echo URL; explicitly empty fails closed."""
    env_path = state_dir / ".env"
    has_env = env_path.is_file()
    for key in keys:
        if key in os.environ:
            candidate = os.environ[key].strip()
            return candidate if is_safe_https_echo_url(candidate) else None
        if has_env:
            try:
                value = dotenv_value(env_path, key)
            except (OSError, ValueError):
                return None
            if value is not None:
                candidate = value.strip()
                return candidate if is_safe_https_echo_url(candidate) else None
    return DEFAULT_IP_CHECK_URL


def mac_public_address(state_dir: Path) -> str | None:
    """Ask the echo service for this Mac's own address, as the live check does.

    curl, not urllib, because it can insist on IPv4: a Mac with IPv6 would report
    that address instead, which can never equal the VPN's IPv4 address.
    """
    url = _resolve_echo_url(state_dir, ("HOST_IP_CHECK_URL", "IP_CHECK_URL"))
    if not url:
        return None
    command = ["curl", "--disable", "--noproxy", "*", "-4", "-fsS"]
    command += ["--proto", "=https", "--proto-redir", "=https"]
    command += ["--connect-timeout", "10", "--max-time", "20", "-g", "--", url]
    try:
        status, answer = run_bounded(command, 22.0, 64, stderr=subprocess.DEVNULL)
        return _ipv4_or_none(answer.decode("ascii")) if status == 0 else None
    except (CommandTimeout, OSError, ValueError):
        return None


def torrent_peer_address(state_dir: Path) -> str | None:
    """Read the public IPv4 address that peers and trackers told qBittorrent."""
    with (
        suppress(OSError, ValueError, KeyError, TypeError),
        QbtLoopbackClient() as client,
    ):
        client.login(read_qbt_password_secret(state_dir))
        return _ipv4_or_none(client.external_ipv4())
    return None


def run_live_check(code_dir: Path, state_dir: Path) -> int:
    """Run the same check that startup and the monitor use."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("STACK_CHECKER_")}
    env["STACK_CHECK_TRIGGER"] = "self-test"
    if code_dir.resolve() != state_dir.resolve():
        env["GLUETUN_STACK_HOME"] = str(state_dir)
    try:
        return subprocess.run(  # noqa: S603
            [str(code_dir / "check-connection.sh")],
            cwd=state_dir,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=150,
            check=False,
        ).returncode
    except (OSError, subprocess.TimeoutExpired):
        return 2


def run_observer(code_dir: Path, state_dir: Path) -> dict[str, Any] | None:
    """Run the observer in Gluetun's network; None when it gave no answer."""
    pinned = pinned_engine_cmd(state_dir)
    if pinned is None:
        return None
    engine_cmd, env = pinned
    gluetun_id = find_service_container_id(engine_cmd, env, "gluetun")
    if not gluetun_id:
        return None
    source = read_safe_code_text(
        code_dir / "gluetun/observer.py", max_bytes=65536, base_dir=code_dir
    )
    url = _resolve_echo_url(state_dir, ("IP_CHECK_URL",))
    status = -1
    output = b""
    with tempfile.TemporaryDirectory(prefix="gluetun-observer-") as tmp:
        cidfile = Path(tmp) / "cid"
        command = [
            *engine_cmd,
            "run",
            "--rm",
            "--init",
            "--cidfile",
            str(cidfile),
            "--network",
            f"container:{gluetun_id}",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--read-only",
            "--user",
            "65534:65534",
            "--pids-limit",
            "32",
            "--memory",
            "64m",
            OBSERVER_IMAGE,
            "python3",
            "-I",
            "-c",
            source,
            url or "",
        ]
        try:
            status, output = run_bounded(
                command,
                OBSERVER_TIMEOUT_SECONDS,
                65536,
                env=env,
                stderr=subprocess.DEVNULL,
            )
        except (CommandTimeout, OSError, ValueError):
            status = -1
            output = b""
        finally:
            if status != 0 and cidfile.is_file():
                with suppress(CommandTimeout, OSError, ValueError):
                    cid = cidfile.read_text(encoding="utf-8", errors="ignore").strip()
                    if cid:
                        run_bounded(
                            [*engine_cmd, "rm", "-f", cid],
                            15.0,
                            4096,
                            env=env,
                            stderr=subprocess.DEVNULL,
                        )
    try:
        seen = json.loads(output) if status == 0 else None
    except ValueError:
        return None
    expected = {"interfaces", "tunnel_address", "route_address", "exit_ip"}
    return seen if isinstance(seen, dict) and expected <= seen.keys() else None


def _stop_containers_immediately(state_dir: Path) -> None:
    """Stop running project containers via the pinned engine, bypassing locks."""
    pinned = pinned_engine_cmd(state_dir)
    if pinned is None:
        return
    engine_cmd, env = pinned
    ordered: list[str] = []
    for service in _EMERGENCY_STOP_ORDER:
        cid = find_service_container_id(engine_cmd, env, service)
        if cid and cid not in ordered:
            ordered.append(cid)
    for label in ("com.docker.compose.project", "io.podman.compose.project"):
        with suppress(CommandTimeout, OSError, ValueError):
            rc, raw = run_bounded(
                [
                    *engine_cmd,
                    "ps",
                    "-q",
                    "--filter",
                    f"label={label}=gluetun-stack",
                ],
                5.0,
                16384,
                env=env,
                stderr=subprocess.DEVNULL,
            )
            if rc == 0:
                for line in raw.decode("utf-8", errors="replace").splitlines():
                    cid = line.strip()
                    if cid and cid not in ordered:
                        ordered.append(cid)
    for cid in ordered:
        for _ in range(2):
            try:
                rc, _ = run_bounded(
                    [*engine_cmd, "stop", "-t", "0", cid],
                    5.0,
                    4096,
                    env=env,
                    stderr=subprocess.DEVNULL,
                )
            except (CommandTimeout, OSError, ValueError):
                continue
            if rc == 0:
                break


def stop_stack_now(code_dir: Path, state_dir: Path) -> bool:
    """Stop containers immediately bypassing locks, then verify teardown."""
    _stop_containers_immediately(state_dir)
    env = os.environ.copy()
    if code_dir.resolve() != state_dir.resolve():
        env["GLUETUN_STACK_HOME"] = str(state_dir)
    try:
        result = subprocess.run(  # noqa: S603
            [str(code_dir / "stop-stack.sh"), "--timeout", "0"],
            cwd=state_dir,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=180,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode in (0, 2)


def _record_self_test_leak(
    code_dir: Path,
    state_dir: Path,
    *,
    stopped: bool,
    failed_ids: list[str],
) -> None:
    """Persist a self-test leak verdict in status.json and send a safety alert."""
    if not state_dir.is_dir():
        return
    exit_code = 3 if stopped else 4
    detail = ", ".join(failed_ids) if failed_ids else "kill_switch"
    outcome = (
        "and stopped the stack"
        if stopped
        else (
            "but could not stop every container; "
            "run gluetun-stack stop --timeout 0 now"
        )
    )
    message = f"LEAK: self-test detected a failure ({detail}) {outcome}"
    with suppress(OSError, ValueError):
        env_path = state_dir / ".env"
        vpn_mode = (
            dotenv_value(env_path, "VPN_MODE") or "" if env_path.is_file() else ""
        )
        status = status_report.build_monitor_status(
            code_dir,
            state_dir,
            state="leak",
            pid=None,
            ready=False,
            last_exit_code=exit_code,
            runtime_engine="",
            runtime_name="",
            vpn_mode=vpn_mode,
            checker_report_path="",
            alert_severity="leak",
            alert_message=message,
        )
        payload = (json.dumps(status, indent=2, sort_keys=True) + "\n").encode("utf-8")
        directory = monitor_state.ensure_private_monitor_dir(state_dir)
        try:
            monitor_state.write_status_json_bytes(directory, payload)
        finally:
            os.close(directory)
    with suppress(OSError, ValueError):
        safety_alerts.send_safety_alert(state_dir, "leak", message)


def self_test(code_dir: Path, state_dir: Path) -> dict[str, Any]:
    """Run every part and stop the stack if anything got around the VPN."""
    checks: list[Check] = []
    env_path = state_dir / ".env"
    profile, _, _ = resolve_stack_topology(env_path if env_path.is_file() else None)
    seen = run_observer(code_dir, state_dir)
    if seen is None:
        checks.append(
            _check(
                "kill_switch",
                "unknown",
                "The VPN isn't running, or the test container couldn't start.",
            )
        )
        return {"schema_version": SCHEMA_VERSION, "result": "unknown", "checks": checks}
    mac_address = mac_public_address(state_dir)
    checks += [
        judge_kill_switch(seen),
        judge_route(seen),
        judge_exit(seen, mac_address),
    ]
    if profile == "full":
        checks.append(
            judge_torrent_address(
                torrent_peer_address(state_dir), seen["exit_ip"], mac_address
            )
        )
    if overall(checks) == "fail":
        # Before anything else: the packets above prove that data can escape.
        failed_ids = [c["id"] for c in checks if c["status"] == "fail"]
        stopped = stop_stack_now(code_dir, state_dir)
        checks.append(
            _check(
                "emergency_stop",
                "pass" if stopped else "fail",
                "The VPN and qBittorrent were stopped."
                if stopped
                else "Stopping failed. Run gluetun-stack stop --timeout 0 now.",
            )
        )
        _record_self_test_leak(
            code_dir, state_dir, stopped=stopped, failed_ids=failed_ids
        )
    else:
        live_rc = run_live_check(code_dir, state_dir)
        checks.append(
            _check("live_check", *CHECK_VERDICTS.get(live_rc, CHECK_VERDICTS[2]))
        )
        if live_rc in (1, 4):
            stopped = stop_stack_now(code_dir, state_dir)
            checks.append(
                _check(
                    "emergency_stop",
                    "pass" if stopped else "fail",
                    "The VPN and qBittorrent were stopped."
                    if stopped
                    else "Stopping failed. Run gluetun-stack stop --timeout 0 now.",
                )
            )
            if live_rc == 4 and stopped:
                with suppress(OSError, ValueError):
                    status_report.confirm_leak_stopped(state_dir)
            elif live_rc == 1:
                _record_self_test_leak(
                    code_dir, state_dir, stopped=stopped, failed_ids=["live_check"]
                )
    return {
        "schema_version": SCHEMA_VERSION,
        "result": overall(checks),
        "checks": checks,
    }


def manage_self_test(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    """Exit 0 when everything held, 1 on a way around the VPN, 2 when untested."""
    as_json = False
    for item in argv:
        if item in ("-h", "--help"):
            print(
                "Usage: gluetun-stack self-test [--json]\n\n"
                "Try to send data around the running VPN; all of it must be blocked.\n"
                "The first run downloads a small Python image. If anything gets out,\n"
                "the VPN and qBittorrent are stopped at once.\n\n"
                "Exit status: 0 blocked, 1 something got out, 2 could not be tested."
            )
            return 0
        if item != "--json":
            raise UsageError(f"unknown self-test option: {item}")
        as_json = True
    if not as_json:
        print("Testing the kill switch. This takes up to a minute...", file=sys.stderr)
    report = self_test(code_dir, state_dir)
    failed = [check["id"] for check in report["checks"] if check["status"] == "fail"]
    append_event(
        state_dir, "self-test", {"result": report["result"], "failed": ",".join(failed)}
    )
    if as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        labels = {"pass": "PASS", "fail": "FAIL", "unknown": "UNKNOWN"}
        for check in report["checks"]:
            print(f"{labels[check['status']]}: {check['message']}")
    return {"pass": 0, "fail": 1}.get(report["result"], 2)
