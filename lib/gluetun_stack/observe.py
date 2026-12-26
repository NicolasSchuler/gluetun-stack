"""One reading of everything the monitor watches, in one process.

The monitor used to ask Compose, the engine and the routing table in separate
steps every 20 seconds, and each step started Python and resolved the saved
endpoint again. This takes one reading instead: resolve the endpoint once, list
the project's containers, inspect them, look inside Gluetun's network namespace,
and ask the kernel which way internet traffic leaves the Mac. Nothing here sends
a packet to the internet.

A reading ends in a signature. Two equal signatures mean that nothing the live
check depends on has changed between them: no container restarted, no firewall
rule, DNS setting, route, port or tunnel address differs, and the Mac still uses
the same way out. That is what lets a passed check stay valid, and what lets the
monitor accept the check that `start-stack.sh` has just made.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gluetun_stack.compose import lookup_setting, summarize_batched_inspect
from gluetun_stack.constants import PROJECT_NAME, SCHEMA_VERSION
from gluetun_stack.errors import CommandTimeout
from gluetun_stack.fs_security import (
    atomic_write_in_dir,
    atomic_write_private,
    read_safe_text,
)
from gluetun_stack.monitor_state import ensure_private_monitor_dir, open_monitor_file
from gluetun_stack.process import clean_routing_env, run_bounded
from gluetun_stack.runtime import engine_command, verify_live_endpoint
from gluetun_stack.verb_args import expect_args, strip_separator

PROJECT_LABEL = "com.docker.compose.project"
SERVICE_LABEL = "com.docker.compose.service"
ONEOFF_LABEL = "com.docker.compose.oneoff"
PODMAN_PROJECT_LABEL = "io.podman.compose.project"
PODMAN_SERVICE_LABEL = "io.podman.compose.service"
PODMAN_ONEOFF_LABEL = "io.podman.compose.oneoff"
CONTAINER_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_STARTUP_POLICY_KEYS = (
    "VPN_MODE",
    "STACK_PROFILE",
    "TRACKER_MODE",
    "VPN_PROXY_ENABLED",
    "VPN_PROXY_PORT",
    "VPN_SOCKS5_ENABLED",
    "VPN_SOCKS5_PORT",
    "WIREGUARD_MTU",
    "DNS_UPSTREAM_RESOLVERS",
    "DNS_BLOCK_ADS",
    "DNS_BLOCK_SURVEILLANCE",
)

# Separated by lines that none of the commands print. Each command may fail on
# its own: a missing tun0 or port file is a state to notice, not an error.
NAMESPACE_SCRIPT = """
section() { printf '\\n@@%s\\n' "$1"; }
section tunnel
cat /sys/class/net/tun0/ifindex 2>/dev/null
ip -o link show dev tun0 2>/dev/null
ip -o addr show dev tun0 2>/dev/null
section exit
cat /tmp/gluetun/ip 2>/dev/null
section port
cat /tmp/gluetun/forwarded_port 2>/dev/null
section dns
cat /etc/resolv.conf 2>/dev/null
section ipv6-routes
ip -6 route show table all 2>/dev/null
section firewall
iptables -S 2>/dev/null
[ ! -e /proc/net/if_inet6 ] || ip6tables -S 2>/dev/null
:
"""
NAMESPACE_SECTIONS = ("tunnel", "exit", "port", "dns", "ipv6-routes", "firewall")

# Both halves of IPv4 and global IPv6: VPN apps on the Mac leave the default route
# alone and add 0.0.0.0/1 with 128.0.0.0/1, or 2000::/3, on top of it.
ROUTE_LOOKUPS = (
    ("-n", "get", "1.1.1.1"),
    ("-n", "get", "128.0.0.1"),
    ("-n", "get", "-inet6", "2001:4860:4860::8888"),
)
ROUTE_FIELDS = ("interface", "gateway", "ifaddress")
QBT_CONFIG_FILES = ("qBittorrent.conf", "qBittorrent_new.conf")

EngineRunner = Callable[..., tuple[int, bytes]]


class ObservationError(Exception):
    """The engine could not be read, which says nothing about the stack."""


@dataclass
class Observation:
    """The project's containers and the signature of everything watched."""

    ids: dict[str, str] = field(default_factory=dict)
    all_running: bool = False
    gluetun_running: bool = False
    extra_running: bool = False
    extra_running_ids: tuple[str, ...] = ()
    gluetun_health: str = "missing"
    proxy_health: str = "healthy"
    signature: str = ""


def signature_of(parts: Mapping[str, str]) -> str:
    """Name and hash each part, so a change can be named without storing addresses."""
    return ",".join(
        f"{name}:{hashlib.sha256(text.encode('utf-8', 'replace')).hexdigest()[:16]}"
        for name, text in parts.items()
    )


def changed_parts(before: str, after: str) -> list[str]:
    """Name the parts in which two signatures differ."""

    def split(signature: str) -> dict[str, str]:
        return dict(
            item.split(":", 1) for item in signature.split(",") if ":" in item
        )

    old, new = split(before), split(after)
    return [name for name in {**old, **new} if old.get(name) != new.get(name)]


def read_host_routes(route_path: str | None) -> str:
    """Return the interface and gateway for traffic from this Mac to the internet."""
    if not route_path:
        return "no-route-command"
    answers = []
    for arguments in ROUTE_LOOKUPS:
        try:
            result = subprocess.run(  # noqa: S603
                [route_path, *arguments],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            lines = result.stdout.splitlines() if result.returncode == 0 else []
        except (OSError, subprocess.TimeoutExpired):
            lines = []
        fields = [line.strip() for line in lines]
        answers.append(
            ";".join(f for f in fields if f.partition(":")[0] in ROUTE_FIELDS)
            or "no-route"
        )
    return "|".join(answers)


def read_qbt_config_state(state_dir: Path) -> str:
    """Identify qBittorrent's saved settings by file metadata, without reading them."""
    config = state_dir / "qbittorrent/config/qBittorrent/config"
    found = []
    for name in QBT_CONFIG_FILES:
        try:
            info = (config / name).lstat()
        except OSError:
            continue
        found.append(
            f"{name}:{info.st_mode}:{info.st_ino}:{info.st_mtime_ns}:{info.st_size}"
        )
    return ";".join(found)


def _split_namespace(text: str) -> dict[str, str]:
    sections: dict[str, str] = dict.fromkeys(NAMESPACE_SECTIONS, "")
    current = ""
    for line in text.splitlines():
        if line.startswith("@@") and line[2:] in sections:
            current = line[2:]
        elif current:
            sections[current] += line + "\n"
    return sections


def _containers_by_service(
    run_engine: EngineRunner, services: tuple[str, ...]
) -> tuple[dict[str, dict[str, Any]], list[tuple[str, str, bool]]]:
    def _list_by_label(project_label: str) -> list[str]:
        status, listed = run_engine(
            [
                "ps",
                "-a",
                "--no-trunc",
                "--filter",
                f"label={project_label}={PROJECT_NAME}",
                "--format",
                "{{.ID}}",
            ],
            10,
            65536,
        )
        listed_ids = listed.decode("utf-8", "replace").split()
        if status != 0 or any(
            CONTAINER_ID_RE.fullmatch(cid) is None for cid in listed_ids
        ):
            raise ObservationError("the container list could not be read")
        return listed_ids

    ids = _list_by_label(PROJECT_LABEL)
    if not ids:
        ids = _list_by_label(PODMAN_PROJECT_LABEL)
    if not ids:
        return {}, []
    status, inspected = run_engine(["inspect", *ids], 10, 1048576)
    if status != 0:
        raise ObservationError("the containers could not be inspected")
    details = summarize_batched_inspect(inspected.decode("utf-8", "replace"))
    found: dict[str, dict[str, Any]] = {}
    extras: list[tuple[str, str, bool]] = []
    for cid in ids:
        item = details.get(cid)
        if item is None:
            raise ObservationError("a container disappeared during the reading")
        labels = item["labels"]
        service = labels.get(SERVICE_LABEL) or labels.get(PODMAN_SERVICE_LABEL, "")
        oneoff = labels.get(ONEOFF_LABEL) or labels.get(PODMAN_ONEOFF_LABEL, "")
        if oneoff.lower() == "true":
            if item["running"]:
                raise ObservationError("a one-off container is running")
            continue
        # Left over from settings no longer in use; keep observing and hash into
        # extra-containers so topology drift triggers a live check.
        if service not in services:
            extras.append((service, cid, bool(item["running"])))
            continue
        if service in found:
            raise ObservationError("a service has more than one container")
        found[service] = {**item, "id": cid}
    extras.sort()
    return found, extras


def observe_stack(
    run_engine: EngineRunner,
    state_dir: Path,
    services: tuple[str, ...],
    *,
    route_path: str | None,
) -> Observation:
    """Read the project once. `services` are the ones that should be running."""
    containers, extras = _containers_by_service(run_engine, services)
    extra_running_ids = tuple(cid for _, cid, running in extras if running and cid)
    extra_running = bool(extra_running_ids)
    result = Observation(
        ids={name: row["id"] for name, row in containers.items()},
        extra_running=extra_running,
        extra_running_ids=extra_running_ids,
    )
    if not containers and not extra_running:
        return result
    result.all_running = all(
        name in containers and containers[name]["running"] for name in services
    )
    result.gluetun_running = bool(containers.get("gluetun", {}).get("running"))
    if "gluetun" in containers:
        result.gluetun_health = containers["gluetun"]["health"]
    if "vpn-proxy" in services:
        proxy = containers.get("vpn-proxy")
        result.proxy_health = "missing" if proxy is None else proxy["health"]

    parts: dict[str, str] = {}
    for name in services:
        row = containers.get(name)
        # Only Gluetun and the proxy define a health check.
        parts[name] = (
            "missing"
            if row is None
            else f"{row['id']}|{row['restart_count']}|{row['started_at']}"
            f"|{row['running']}|{row['health']}|{row['ports']}"
            f"|{row.get('networks', [])}"
        )
    parts["extra-containers"] = ";".join(
        f"{svc}:{cid}:{running}" for svc, cid, running in extras
    )
    # Never equal to another reading: two failures don't show that nothing changed.
    unreadable = f"unreadable {time.time_ns()}"
    namespace = unreadable
    if containers.get("gluetun", {}).get("running"):
        status, output = run_engine(
            ["exec", containers["gluetun"]["id"], "sh", "-c", NAMESPACE_SCRIPT],
            10,
            262144,
        )
        if status == 0:
            namespace = output.decode("utf-8", "replace")
    sections = (
        dict.fromkeys(NAMESPACE_SECTIONS, unreadable)
        if namespace == unreadable
        else _split_namespace(namespace)
    )
    parts |= sections
    if "qbittorrent" in services:
        parts["qbittorrent-settings"] = read_qbt_config_state(state_dir)
    parts["mac-network"] = read_host_routes(route_path)
    result.signature = signature_of(parts)
    return result


def _pinned_engine(engine: str, name: str, endpoint: str) -> EngineRunner:
    """Resolve the saved endpoint once and return a runner for this reading."""
    if verify_live_endpoint(engine, name, endpoint) != 0:
        raise ObservationError("the saved runtime could not be confirmed")
    env = clean_routing_env()

    def run(arguments: list[str], seconds: float, byte_limit: int) -> tuple[int, bytes]:
        return run_bounded(
            engine_command(engine, name, arguments),
            seconds,
            byte_limit,
            env=env,
            stderr=subprocess.DEVNULL,
        )

    return run


def observe_stack_signature(
    engine: str,
    name: str,
    endpoint: str,
    state_dir: Path,
    services: tuple[str, ...],
) -> str:
    """Return the current monitor stack signature, or empty string if unreadable."""
    try:
        seen = observe_stack(
            _pinned_engine(engine, name, endpoint),
            state_dir,
            services,
            route_path=shutil.which("route") or shutil.which("route", path="/sbin"),
        )
    except (ObservationError, CommandTimeout, OSError, ValueError, TypeError):
        return ""
    return seen.signature

def verb_monitor_observe(raw: list[str]) -> int:
    """`monitor-observe ENGINE NAME ENDPOINT STATE_DIR SERVICE...`: one reading.

    Prints KEY=VALUE lines. Exits 2 when the engine could not be read.
    """
    clean = strip_separator(raw)
    if len(clean) < 5:
        raise ValueError("monitor-observe requires a runtime, a folder and services")
    engine, name, endpoint, state_dir, *services = clean
    try:
        seen = observe_stack(
            _pinned_engine(engine, name, endpoint),
            Path(state_dir),
            tuple(services),
            route_path=shutil.which("route") or shutil.which("route", path="/sbin"),
        )
    except (ObservationError, CommandTimeout, OSError, ValueError, TypeError) as exc:
        print(f"monitor-observe: {exc}", file=sys.stderr)
        return 2
    for key, value in (
        ("gluetun_id", seen.ids.get("gluetun", "")),
        ("qbt_id", seen.ids.get("qbittorrent", "")),
        ("sync_id", seen.ids.get("trackers-sync", "")),
        ("proxy_id", seen.ids.get("vpn-proxy", "")),
        ("all_running", "true" if seen.all_running else "false"),
        ("gluetun_running", "true" if seen.gluetun_running else "false"),
        ("extra_running", "true" if seen.extra_running else "false"),
        ("extra_ids", " ".join(seen.extra_running_ids)),
        ("gluetun_health", seen.gluetun_health),
        ("proxy_health", seen.proxy_health),
        ("signature", seen.signature),
    ):
        print(f"{key}={value}")
    return 0


def verb_signature_changes(raw: list[str]) -> int:
    """`signature-changes BEFORE AFTER`: name what differs, comma-separated."""
    before, after = strip_separator(raw)
    print(", ".join(changed_parts(before, after)).replace("-", " "))
    return 0


# --- the check that a start has just made ---------------------------------------

STARTUP_CHECK_FILE = "startup-check.json"
STARTUP_CHECK_MAX_AGE_SECONDS = 120
MAX_STARTUP_CHECK_BYTES = 65536


def _policy_fingerprint(state_dir: Path) -> str:
    """Hash effective verification-policy settings so edits invalidate startup-check."""
    env_path = state_dir / ".env"
    source = env_path if env_path.is_file() else None
    values: list[str] = []
    for key in _STARTUP_POLICY_KEYS:
        val = ""
        with suppress(OSError, ValueError):
            val = lookup_setting(source, key)
        values.append(f"{key}={val}")
    return hashlib.sha256("\n".join(values).encode("utf-8")).hexdigest()[:32]


def save_startup_check(state_dir: Path, signature: str, report_path: str) -> None:
    """Leave a passed startup check for the monitor that is about to start."""
    try:
        raw = read_safe_text(Path(report_path), max_bytes=MAX_STARTUP_CHECK_BYTES)
        report = json.loads(raw)
    except (OSError, ValueError):
        return
    if not isinstance(report, dict) or report.get("exit_code") != 0:
        return
    payload = {
        "schema_version": SCHEMA_VERSION,
        "checked_at": int(time.time()),
        "signature": signature,
        "policy": _policy_fingerprint(state_dir),
        "report": report,
    }
    directory = ensure_private_monitor_dir(state_dir)
    try:
        atomic_write_in_dir(
            directory,
            STARTUP_CHECK_FILE,
            json.dumps(payload, sort_keys=True).encode("utf-8"),
        )
    finally:
        os.close(directory)


def take_startup_check(
    state_dir: Path, signature: str, *, now: float | None = None
) -> dict[str, Any] | None:
    """Remove the saved startup check and return it if it still holds.

    It holds when it is recent, its policy matches, its report passed, and
    nothing watched has changed since.
    """
    directory = ensure_private_monitor_dir(state_dir)
    try:
        try:
            descriptor = open_monitor_file(directory, STARTUP_CHECK_FILE)
        except FileNotFoundError:
            return None
        with os.fdopen(descriptor, "rb") as handle:
            raw = handle.read(MAX_STARTUP_CHECK_BYTES + 1)
        os.unlink(STARTUP_CHECK_FILE, dir_fd=directory)
    finally:
        os.close(directory)
    if len(raw) > MAX_STARTUP_CHECK_BYTES:
        return None
    try:
        saved = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(saved, dict):
        return None
    checked_at = saved.get("checked_at")
    if not isinstance(checked_at, int) or isinstance(checked_at, bool):
        return None
    report = saved.get("report")
    if not isinstance(report, dict) or report.get("exit_code") != 0:
        return None
    age = (time.time() if now is None else now) - checked_at
    if not 0 <= age <= STARTUP_CHECK_MAX_AGE_SECONDS:
        return None
    if saved.get("policy") != _policy_fingerprint(state_dir):
        return None
    return saved if signature and saved.get("signature") == signature else None


def verb_startup_check_save(raw: list[str]) -> int:
    """`startup-check-save STATE_DIR SIGNATURE REPORT`: keep a check that passed."""
    state_dir, signature, report_path = expect_args("startup-check-save", raw, 3)
    if not signature:
        raise ValueError("a signature is required")
    save_startup_check(Path(state_dir), signature, report_path)
    return 0


def verb_startup_check_take(raw: list[str]) -> int:
    """`startup-check-take STATE_DIR SIGNATURE REPORT`: accept it, or exit 1.

    Prints when the check was made and writes its report to REPORT.
    """
    state_dir, signature, report_path = expect_args("startup-check-take", raw, 3)
    saved = take_startup_check(Path(state_dir), signature)
    if saved is None:
        return 1
    if report_path:
        atomic_write_private(
            Path(report_path),
            json.dumps(saved["report"]).encode("utf-8"),
            mode=0o600,
        )
    print(saved["checked_at"])
    return 0
