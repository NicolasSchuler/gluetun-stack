"""`gluetun-stack status`: collect and print the stack state."""

from __future__ import annotations

import json
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack import completion_hooks as hooks
from gluetun_stack.cli.engine import (
    probe_engine_running_containers,
    read_proxy_telemetry,
)
from gluetun_stack.compose import (
    resolve_socks5_config,
    resolve_stack_topology,
    resolve_tracker_mode,
)
from gluetun_stack.config_schema import STATUS_ENV_KEYS
from gluetun_stack.constants import (
    DEFAULT_TRACKER_MODE,
    DEFAULT_VPN_PROXY_PORT,
    DEFAULT_VPN_SOCKS5_PORT,
    SCHEMA_VERSION,
    STACK_PROFILES,
    TRACKER_MODES,
    VPN_CLIENTS_NETWORK,
)
from gluetun_stack.dotenv import dotenv_lookup, parse_dotenv_raw
from gluetun_stack.errors import UsageError
from gluetun_stack.lifecycle import probe_lifecycle_lock
from gluetun_stack.monitor_state import probe_monitor_live
from gluetun_stack.runtime import runtime_load
from gluetun_stack.status_report import (
    detect_code_version,
    load_existing_status,
    proxy_credentials_configured,
    qbt_password_configured_at,
    qbt_password_secret_configured,
)
from gluetun_stack.wireguard import KEY_AGE_WARNING_DAYS, wireguard_key_age_days

if TYPE_CHECKING:
    from typing import Any


def _read_allowlisted_env(
    state_dir: Path, *, dotenv_raw: dict[str, str] | None = None
) -> dict[str, str | None]:
    result: dict[str, str | None] = {field: None for field, _ in STATUS_ENV_KEYS}
    raw_map = dotenv_raw
    if raw_map is None:
        env_path = state_dir / ".env"
        if not env_path.is_file():
            return result
        try:
            raw_map = parse_dotenv_raw(env_path)
        except (OSError, ValueError):
            return result
    for field, key in STATUS_ENV_KEYS:
        with suppress(ValueError):
            result[field] = dotenv_lookup(raw_map, key)
    return result


def collect_stack_status(
    code_dir: Path,
    state_dir: Path,
    *,
    probe: bool = False,
    include_telemetry: bool | None = None,
) -> dict[str, Any]:
    """Status payload built from saved monitor state; probe also asks the engine.

    Without a live monitor, transient states read as stopped and VPN details are
    withheld; include_telemetry defaults to probe.
    """
    state_exists = state_dir.is_dir()
    runtime_record = (
        runtime_load(state_dir / ".runtime.json") if state_exists else None
    )
    env_path = (state_dir / ".env") if state_exists else None
    dotenv_raw: dict[str, str] | None = None
    if env_path is not None and env_path.is_file():
        with suppress(OSError, ValueError):
            dotenv_raw = parse_dotenv_raw(env_path)
    env_cfg = (
        _read_allowlisted_env(state_dir, dotenv_raw=dotenv_raw)
        if state_exists
        else {}
    )
    saved_status = load_existing_status(state_dir) if state_exists else {}
    monitor_running, monitor_pid, monitor_ready = (
        probe_monitor_live(state_dir) if state_exists else (False, None, False)
    )
    lifecycle_active = probe_lifecycle_lock(state_dir) if state_exists else False

    configured = {
        "env": state_exists and (state_dir / ".env").is_file(),
        "wireguard_key": state_exists
        and (state_dir / "secrets/wireguard_private_key").is_file(),
        "runtime_saved": runtime_record is not None,
        "qbt_password_set": state_exists and qbt_password_configured_at(state_dir),
    }

    saved_state = saved_status.get("state") if isinstance(saved_status, dict) else None
    raw_saved_monitor = saved_status.get("monitor")
    saved_monitor: dict[str, Any] = (
        raw_saved_monitor if isinstance(raw_saved_monitor, dict) else {}
    )
    raw_saved_vpn = saved_status.get("vpn")
    saved_vpn: dict[str, Any] = raw_saved_vpn if isinstance(raw_saved_vpn, dict) else {}
    raw_saved_webui = saved_status.get("webui")
    saved_webui: dict[str, Any] = (
        raw_saved_webui if isinstance(raw_saved_webui, dict) else {}
    )
    raw_saved_proxy = saved_status.get("proxy")
    saved_proxy: dict[str, Any] = (
        raw_saved_proxy if isinstance(raw_saved_proxy, dict) else {}
    )
    raw_last_alert = saved_status.get("last_alert")
    last_alert: dict[str, Any] | None = (
        raw_last_alert if isinstance(raw_last_alert, dict) else None
    )

    try:
        effective_profile, effective_proxy_enabled, effective_proxy_port = (
            resolve_stack_topology(
                env_path, environ={}, dotenv_raw=dotenv_raw
            )
        )
        effective_socks5_enabled, effective_socks5_port = (
            resolve_socks5_config(
                env_path,
                proxy_enabled=effective_proxy_enabled,
                proxy_port=effective_proxy_port,
                environ={},
                dotenv_raw=dotenv_raw,
            )
        )
        effective_tracker_mode = resolve_tracker_mode(
            env_path, environ={}, dotenv_raw=dotenv_raw
        )
    except (OSError, ValueError):
        effective_profile = "full"
        effective_proxy_enabled = False
        effective_proxy_port = DEFAULT_VPN_PROXY_PORT
        effective_socks5_enabled = False
        effective_socks5_port = DEFAULT_VPN_SOCKS5_PORT
        effective_tracker_mode = DEFAULT_TRACKER_MODE
    if monitor_running and saved_status.get("profile") in STACK_PROFILES:
        effective_profile = str(saved_status["profile"])
    if monitor_running and saved_status.get("tracker_mode") in TRACKER_MODES:
        effective_tracker_mode = str(saved_status["tracker_mode"])
    if monitor_running and isinstance(saved_proxy.get("enabled"), bool):
        effective_proxy_enabled = saved_proxy["enabled"]
    if monitor_running and isinstance(saved_proxy.get("port"), int):
        effective_proxy_port = saved_proxy["port"]
    if monitor_running and isinstance(saved_proxy.get("socks5_enabled"), bool):
        effective_socks5_enabled = saved_proxy["socks5_enabled"]
    if monitor_running and isinstance(saved_proxy.get("socks5_port"), int):
        effective_socks5_port = saved_proxy["socks5_port"]

    had_active_saved_state = saved_state in (
        "starting",
        "running",
        "not_ready",
        "degraded",
        "stopping",
    )
    state = saved_state if isinstance(saved_state, str) else "stopped"
    if not monitor_running and had_active_saved_state:
        state = "stopped"

    runtime_available: bool | None = None
    running_containers: list[str] = []
    if probe and runtime_record is not None:
        runtime_available, running_containers = probe_engine_running_containers(
            runtime_record["engine"],
            runtime_record["name"],
            expected_endpoint=runtime_record["endpoint"],
        )
        if running_containers and not monitor_running and state != "leak":
            state = "running_unmonitored"
        elif (
            not runtime_available
            and not monitor_running
            and state != "leak"
            and had_active_saved_state
        ):
            state = "unknown"
        elif (
            runtime_available
            and not running_containers
            and not monitor_running
            and state != "leak"
        ):
            state = "stopped"

    want_telemetry = probe if include_telemetry is None else include_telemetry
    current_version = detect_code_version(code_dir)
    monitor_code_version = saved_status.get("code_version")
    return {
        "schema_version": SCHEMA_VERSION,
        "code_dir": str(code_dir),
        "state_dir": str(state_dir),
        "code_version": current_version,
        "monitor_code_version": (
            monitor_code_version if isinstance(monitor_code_version, str) else None
        ),
        "profile": effective_profile,
        "tracker_mode": effective_tracker_mode,
        "state": state,
        "configured": configured,
        "wireguard_key_age_days": (
            wireguard_key_age_days(state_dir) if state_exists else None
        ),
        "lifecycle_lock": {"active": lifecycle_active},
        "monitor": {
            "running": monitor_running,
            "pid": monitor_pid,
            "ready": monitor_ready and monitor_running,
            "last_check_at": saved_monitor.get("last_check_at"),
            "last_exit_code": saved_monitor.get("last_exit_code"),
        },
        "runtime": {
            "engine": runtime_record["engine"] if runtime_record else None,
            "name": runtime_record["name"] if runtime_record else None,
            "available": runtime_available,
            "running_container_count": (
                len(running_containers) if (probe and runtime_available) else None
            ),
        },
        "config": env_cfg,
        "completion_hooks": (
            hooks.public_hook_summary(state_dir, dotenv_raw=dotenv_raw)
            if state_exists
            else {
                "any_enabled": False,
                "finder_tag": "",
                "webhook_enabled": False,
                "webhook_format": hooks.DEFAULT_WEBHOOK_FORMAT,
                "webhook_via_proxy": False,
                "webhook_url_configured": False,
                "command_configured": False,
                "timeout_seconds": hooks.DEFAULT_COMPLETION_TIMEOUT,
            }
        ),
        "vpn": {
            "mode": saved_vpn.get("mode") or env_cfg.get("vpn_mode"),
            "exit_ip": saved_vpn.get("exit_ip") if monitor_running else None,
            "country": saved_vpn.get("country") if monitor_running else None,
            "city": saved_vpn.get("city") if monitor_running else None,
            "forwarded_port": (
                saved_vpn.get("forwarded_port") if monitor_running else None
            ),
        },
        "webui": {
            "url": "http://127.0.0.1:8080",
            "username": "admin",
            "reachable": (
                bool(saved_webui.get("reachable"))
                if monitor_running and effective_profile == "full"
                else False
            ),
            "password_configured": configured["qbt_password_set"],
            "credentials_saved": state_exists
            and qbt_password_secret_configured(state_dir),
        },
        "proxy": {
            "enabled": effective_proxy_enabled,
            "port": effective_proxy_port,
            "url_redacted": f"http://127.0.0.1:{effective_proxy_port}",
            "socks5_enabled": bool(
                effective_proxy_enabled and effective_socks5_enabled
            ),
            "socks5_port": effective_socks5_port,
            "socks5_url_redacted": f"socks5h://127.0.0.1:{effective_socks5_port}",
            "clients_network": VPN_CLIENTS_NETWORK,
            "reachable": (
                bool(saved_proxy.get("reachable"))
                if monitor_running and effective_proxy_enabled
                else False
            ),
            "socks5_reachable": (
                bool(saved_proxy.get("socks5_reachable", saved_proxy.get("reachable")))
                if monitor_running
                and effective_proxy_enabled
                and effective_socks5_enabled
                else False
            ),
            "credentials_configured": state_exists
            and proxy_credentials_configured(state_dir),
            "telemetry": (
                read_proxy_telemetry(state_dir)
                if want_telemetry
                and monitor_running
                and effective_proxy_enabled
                and state_exists
                else None
            ),
        },
        "last_alert": last_alert,
    }


def _parse_utc_iso_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _alert_is_historical(status: dict[str, Any]) -> bool:
    """Return True when last_alert predates a later verified passing check."""
    alert = status.get("last_alert")
    monitor = status.get("monitor")
    if (
        not isinstance(alert, dict)
        or not isinstance(monitor, dict)
        or status.get("state") != "running"
        or not monitor.get("running")
        or not monitor.get("ready")
    ):
        return False
    last_exit = monitor.get("last_exit_code")
    if isinstance(last_exit, bool) or last_exit != 0:
        return False
    alert_ts = _parse_utc_iso_timestamp(alert.get("timestamp"))
    check_ts = _parse_utc_iso_timestamp(monitor.get("last_check_at"))
    if alert_ts is None or check_ts is None:
        return False
    return check_ts > alert_ts


def format_alert_summary(status: dict[str, Any]) -> str:
    """One-line last alert, tagged historical once a later check has passed.

    Requires status to carry a last_alert dict.
    """
    alert = status["last_alert"]
    severity = alert.get("severity", "warn")
    timestamp = alert.get("timestamp")
    message = alert.get("message", "")
    tags = [str(severity)]
    if _alert_is_historical(status):
        tags.append("historical — superseded by passing check")
    if isinstance(timestamp, str) and timestamp:
        tags.append(timestamp)
    return f"[{', '.join(tags)}] {message}"


def program_name(code_dir: Path | str, state_dir: Path | str) -> str:
    """How to call the CLI: a checkout keeps its state beside the code, off PATH."""
    in_checkout = Path(code_dir).resolve() == Path(state_dir).resolve()
    return "./gluetun-stack" if in_checkout else "gluetun-stack"


def _next_step(status: dict[str, Any]) -> str | None:
    """The one command that moves this state forward, if there is one."""
    program = program_name(status["code_dir"], status["state_dir"])
    configured = status["configured"]
    if not (configured["env"] and configured["wireguard_key"]):
        return f"Not set up yet. Run: {program} init"
    if status["state"] == "leak":
        if (
            status["monitor"]["last_exit_code"] == 4
            or status["runtime"]["running_container_count"]
        ):
            return (
                "Containers may still be running. Stop them now: "
                f"{program} stop --timeout 0"
            )
        return (
            f"See what was observed: {program} history. Find the cause before "
            "you start again"
        )
    if status["state"] == "running_unmonitored":
        return f"Running without its monitor. Run: {program} start"
    if status["state"] == "stopped":
        return f"Run: {program} start"
    return None


def format_status_human(status: dict[str, Any]) -> str:
    """Multi-line plain-text rendering of a collect_stack_status payload."""
    lines = [
        f"State:     {status['state']}",
        f"State dir: {status['state_dir']}",
    ]
    if status.get("profile") == "vpn-only":
        lines.append("Profile:   vpn-only (qBittorrent disabled)")
    elif status.get("tracker_mode") == "private":
        lines.append(
            "Trackers:  private (trackers-sync, DHT, PeX, and Anonymous Mode off)"
        )
    runtime = status["runtime"]
    if runtime["engine"]:
        avail = (
            ""
            if runtime["available"] is None
            else (" (available)" if runtime["available"] else " (unavailable)")
        )
        lines.append(f"Runtime:   {runtime['engine']} ({runtime['name']}){avail}")
    else:
        lines.append("Runtime:   not saved")
    monitor = status["monitor"]
    if monitor["running"]:
        ready_label = "ready" if monitor["ready"] else "starting"
        lines.append(f"Monitor:   running (pid {monitor['pid']}, {ready_label})")
    else:
        lines.append("Monitor:   stopped")
    vpn = status["vpn"]
    if vpn["country"] or vpn["forwarded_port"]:
        loc = ", ".join(p for p in (vpn["city"], vpn["country"]) if p) or "unknown"
        port_part = (
            f", port {vpn['forwarded_port']}" if vpn["forwarded_port"] else ""
        )
        lines.append(f"VPN:       {loc}{port_part}")
    proxy = status.get("proxy")
    if isinstance(proxy, dict) and proxy.get("enabled"):
        reach = "reachable" if proxy.get("reachable") else "configured"
        lines.append(
            f"Proxy:     {proxy['url_redacted']} "
            f"({reach}, network: {proxy['clients_network']})"
        )
    if status["lifecycle_lock"]["active"]:
        lines.append("Lock:      another stack lifecycle operation is running")
    if isinstance(status.get("last_alert"), dict):
        lines.append(f"Alert:     {format_alert_summary(status)}")
    key_age = status.get("wireguard_key_age_days")
    if isinstance(key_age, int) and key_age >= KEY_AGE_WARNING_DAYS:
        lines.append(
            f"Key:       {key_age} days old. Proton configurations expire after a "
            "year: extend yours at account.protonvpn.com, or replace the key"
        )
    if (step := _next_step(status)) is not None:
        lines.append(f"Next:      {step}")
    return "\n".join(lines)


def cmd_status(
    code_dir: Path, state_dir: Path, *, as_json: bool = False, probe: bool = False
) -> int:
    """Print stack status as JSON or text; always returns 0."""
    status_obj = collect_stack_status(code_dir, state_dir, probe=probe)
    if as_json:
        print(json.dumps(status_obj, indent=2, sort_keys=True))
    else:
        print(format_status_human(status_obj))
    return 0


def run_status(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    """`gluetun-stack status [--json] [--probe]`."""
    as_json = False
    probe = False
    for flag in argv:
        if flag == "--json":
            as_json = True
        elif flag == "--probe":
            probe = True
        elif flag in ("-h", "--help"):
            print("Usage: gluetun-stack status [--json] [--probe]")
            return 0
        elif flag.startswith("-"):
            raise UsageError(f"unknown status option: {flag}")
        else:
            raise UsageError(f"unexpected status argument: {flag}")
    return cmd_status(code_dir, state_dir, as_json=as_json, probe=probe)
