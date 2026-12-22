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

import ipaddress
import json
import os
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

from gluetun_stack.cli.engine import (
    find_service_container_id,
    pinned_engine_cmd,
)
from gluetun_stack.cli.torrent_session import read_qbt_password_secret
from gluetun_stack.compose import lookup_setting, resolve_stack_topology
from gluetun_stack.constants import SCHEMA_VERSION
from gluetun_stack.errors import CommandTimeout, UsageError
from gluetun_stack.fs_security import read_safe_code_text
from gluetun_stack.journal import append_event
from gluetun_stack.process import run_bounded
from gluetun_stack.qbt_client import QbtLoopbackClient

OBSERVER_IMAGE = "docker.io/library/python:3-alpine"
DEFAULT_IP_CHECK_URL = "https://api.ipify.org"
# Long enough to download the image once; the observer itself ends within 30 s.
OBSERVER_TIMEOUT_SECONDS = 90.0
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
    try:
        return str(ipaddress.IPv4Address(text.strip()))
    except ValueError:
        return None


def mac_public_address(state_dir: Path) -> str | None:
    """Ask the echo service for this Mac's own address, as the live check does.

    curl, not urllib, because it can insist on IPv4: a Mac with IPv6 would report
    that address instead, which can never equal the VPN's IPv4 address.
    """
    env_path = state_dir / ".env"
    source = env_path if env_path.is_file() else None
    url = (
        lookup_setting(source, "HOST_IP_CHECK_URL")
        or lookup_setting(source, "IP_CHECK_URL")
        or DEFAULT_IP_CHECK_URL
    )
    if not url.startswith("https://"):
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
    env_path = state_dir / ".env"
    url = lookup_setting(env_path, "IP_CHECK_URL")
    command = [
        *engine_cmd,
        "run",
        "--rm",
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
        url or DEFAULT_IP_CHECK_URL,
    ]
    try:
        status, output = run_bounded(
            command, OBSERVER_TIMEOUT_SECONDS, 65536, env=env, stderr=subprocess.DEVNULL
        )
        seen = json.loads(output) if status == 0 else None
    except (CommandTimeout, OSError, ValueError):
        return None
    expected = {"interfaces", "tunnel_address", "route_address", "exit_ip"}
    return seen if isinstance(seen, dict) and expected <= seen.keys() else None


def stop_stack_now(code_dir: Path, state_dir: Path) -> bool:
    """Stop everything without waiting. Exit 2 means stopped but not cleanly."""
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
    else:
        checks.append(
            _check("live_check", *CHECK_VERDICTS.get(
                run_live_check(code_dir, state_dir), CHECK_VERDICTS[2]
            ))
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
