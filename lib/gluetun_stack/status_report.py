"""Checker reports and the monitor's `.monitor/status.json`."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack import journal, monitor_state
from gluetun_stack.constants import (
    DEFAULT_TRACKER_MODE,
    DEFAULT_VPN_PROXY_PORT,
    DEFAULT_VPN_SOCKS5_PORT,
    PROXY_SECRET_FILES,
    QBT_PASSWORD_SECRET_NAME,
    SCHEMA_VERSION,
    STACK_PROFILES,
    TRACKER_MODES,
    VPN_CLIENTS_NETWORK,
)
from gluetun_stack.fs_security import (
    atomic_write_private,
    read_safe_code_text,
    read_safe_text,
)
from gluetun_stack.qbt_policy import (
    MAX_QBT_CONFIG_BYTES,
    QBT_CONFIG_FULL,
    qbt_password_configured,
)
from gluetun_stack.text_sanitize import printable
from gluetun_stack.verb_args import expect_args, strip_separator

if TYPE_CHECKING:
    from typing import Any


def utc_now() -> str:
    """Current UTC time as a second-precision ISO 8601 string ending in Z."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def detect_code_version(code_dir: Path) -> str:
    """Trimmed contents of the code VERSION file, or dev when unreadable."""
    version_file = code_dir / "VERSION"
    try:
        raw = read_safe_code_text(
            version_file, max_bytes=128, base_dir=code_dir
        )
    except (OSError, ValueError):
        return "dev"
    cleaned = raw.strip()
    return cleaned if cleaned else "dev"


def _read_fragment(path_str: str) -> dict[str, Any]:
    if not path_str:
        return {}
    path = Path(path_str)
    if not path.exists():
        return {}
    try:
        raw = read_safe_text(path, max_bytes=32768)
        parsed = json.loads(raw)
    except (OSError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def write_checker_report(
    report_path: Path,
    exit_code: int,
    vpn_mode: str,
    qbt_fragment: str,
    ipv4_fragment: str,
    http_failed: int,
    http_unknown: int,
    *,
    stack_profile: str = "full",
    proxy_enabled: bool = False,
    proxy_port: int = DEFAULT_VPN_PROXY_PORT,
    proxy_failed: int = 0,
    proxy_unknown: int = 0,
    tracker_mode: str = DEFAULT_TRACKER_MODE,
    socks5_enabled: bool = False,
    socks5_port: int = DEFAULT_VPN_SOCKS5_PORT,
    socks5_failed: int = 0,
    socks5_unknown: int = 0,
    results_path: str = "",
) -> dict[str, Any]:
    """Summarise one checker run and write it as mode-600 JSON at report_path.

    Web UI, proxy, and SOCKS5h count as reachable only when none of their probes
    failed or were unknown; returns the report.
    """
    qbt = _read_fragment(qbt_fragment)
    ipv4 = _read_fragment(ipv4_fragment)
    proxy_egress_ok = str(ipv4.get("proxy_reachable", "")) == "1"
    socks5_egress_ok = str(ipv4.get("socks5_reachable", "")) == "1"
    proxy_reachable = (
        proxy_enabled
        and proxy_egress_ok
        and proxy_failed == 0
        and proxy_unknown == 0
    )
    socks5_reachable = (
        proxy_enabled
        and socks5_enabled
        and socks5_egress_ok
        and socks5_failed == 0
        and socks5_unknown == 0
    )
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "timestamp": utc_now(),
        "exit_code": exit_code,
        "reason": journal.verdict_reason(exit_code, _read_check_results(results_path)),
        "profile": stack_profile if stack_profile in STACK_PROFILES else "full",
        "tracker_mode": (
            tracker_mode
            if tracker_mode in TRACKER_MODES
            else DEFAULT_TRACKER_MODE
        ),
        "vpn_mode": vpn_mode or None,
        "exit_ip": ipv4.get("exit_ip"),
        "proton_country": ipv4.get("proton_country") or None,
        "proton_server_name": ipv4.get("proton_server_name") or None,
        "geoip_country": ipv4.get("geoip_country") or None,
        "geoip_city": ipv4.get("geoip_city") or None,
        "forwarded_port": qbt.get("forwarded_port"),
        "listen_port": qbt.get("listen_port"),
        "webui_reachable": (
            stack_profile == "full" and http_failed == 0 and http_unknown == 0
        ),
        "proxy_enabled": proxy_enabled,
        "proxy_port": proxy_port,
        "proxy_reachable": proxy_reachable,
        "socks5_enabled": bool(proxy_enabled and socks5_enabled),
        "socks5_port": socks5_port,
        "socks5_reachable": socks5_reachable,
    }
    encoded = (json.dumps(report, indent=2, sort_keys=True) + "\n").encode("utf-8")
    atomic_write_private(report_path, encoded, mode=0o600)
    return report


def _read_check_results(results_path: str) -> list[tuple[str, str]]:
    """Read the checker's `KIND<TAB>message` lines; missing means none."""
    if not results_path:
        return []
    try:
        raw = read_safe_text(Path(results_path), max_bytes=65536)
    except (OSError, ValueError):
        return []
    return journal.parse_checks(raw)


def record_check(
    code_dir: Path,
    state_dir: Path,
    report_path: Path,
    *,
    results_path: str,
    trigger: str,
    monitored: bool,
) -> None:
    """Add a finished check to the history; keep an unmonitored leak visible.

    The monitor records its own leaks in status.json. A leak found by any other
    check would leave no trace there, so `status` and the app would only say that
    the stack is stopped.
    """
    report = _read_fragment(str(report_path))
    exit_code = report.get("exit_code")
    reason = str(report.get("reason") or "")
    journal.append_event(
        state_dir,
        "check",
        {
            "exit": exit_code,
            "trigger": trigger or "manual check",
            "reason": reason,
            "country": report.get("proton_country") or report.get("geoip_country"),
            "server": report.get("proton_server_name"),
            "version": detect_code_version(code_dir),
        },
        checks=_read_check_results(results_path),
    )
    if monitored or exit_code not in (3, 4):
        return
    stopped = (
        "and stopped the stack"
        if exit_code == 3
        else "but could not stop every container; run ./stop-stack.sh --timeout 0 now"
    )
    message = f"LEAK: a connection check detected a leak {stopped}"
    status = build_monitor_status(
        code_dir,
        state_dir,
        state="leak",
        pid=None,
        ready=False,
        last_exit_code=exit_code,
        runtime_engine="",
        runtime_name="",
        vpn_mode=str(report.get("vpn_mode") or ""),
        checker_report_path=str(report_path),
        alert_severity="leak",
        alert_message=f"{message}: {reason}" if reason else message,
    )
    payload = (json.dumps(status, indent=2, sort_keys=True) + "\n").encode("utf-8")
    directory = monitor_state.ensure_private_monitor_dir(state_dir)
    try:
        monitor_state.write_status_json_bytes(directory, payload)
    finally:
        os.close(directory)


def confirm_leak_stopped(state_dir: Path) -> None:
    """After a verified stop, turn a leak's "stop not confirmed" (4) into 3.

    The leak itself stays visible. Only the claim that something may still be
    running is over, so `status` and the app stop asking for an emergency stop.
    """
    status = load_existing_status(state_dir)
    monitor = status.get("monitor")
    if (
        status.get("state") != "leak"
        or not isinstance(monitor, dict)
        or monitor.get("last_exit_code") != 4
    ):
        return
    monitor["last_exit_code"] = 3
    payload = (json.dumps(status, indent=2, sort_keys=True) + "\n").encode("utf-8")
    directory = monitor_state.ensure_private_monitor_dir(state_dir)
    try:
        monitor_state.write_status_json_bytes(directory, payload)
    finally:
        os.close(directory)


def load_existing_status(state_dir: Path) -> dict[str, Any]:
    """Saved .monitor/status.json; an empty dict when missing, unsafe, or malformed."""
    status_path = state_dir / ".monitor/status.json"
    if not status_path.exists():
        return {}
    try:
        raw = read_safe_text(status_path, max_bytes=65536)
        parsed = json.loads(raw)
    except (OSError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def qbt_password_configured_at(state_dir: Path) -> bool:
    """True when qBittorrent.conf and any non-empty _new.conf both set a password."""
    conf_path = state_dir / QBT_CONFIG_FULL
    if not conf_path.is_file():
        return False
    try:
        text = read_safe_text(
            conf_path, max_bytes=MAX_QBT_CONFIG_BYTES, base_dir=state_dir
        )
    except (OSError, ValueError):
        return False
    if not qbt_password_configured(text):
        return False
    new_conf_path = conf_path.with_name("qBittorrent_new.conf")
    if new_conf_path.exists() or new_conf_path.is_symlink():
        try:
            new_text = read_safe_text(
                new_conf_path, max_bytes=MAX_QBT_CONFIG_BYTES, base_dir=state_dir
            )
        except (OSError, ValueError):
            return False
        if new_text.strip() and not qbt_password_configured(new_text):
            return False
    return True


def qbt_password_secret_configured(state_dir: Path) -> bool:
    """True when the saved Web UI password secret is a non-symlink file."""
    path = state_dir / "secrets" / QBT_PASSWORD_SECRET_NAME
    return path.is_file() and not path.is_symlink()


def proxy_credentials_configured(state_dir: Path) -> bool:
    """True when every shared proxy secret file exists and is not a symlink."""
    secrets_dir = state_dir / "secrets"
    return all(
        (secrets_dir / name).is_file() and not (secrets_dir / name).is_symlink()
        for name in PROXY_SECRET_FILES
    )


def build_monitor_status(
    code_dir: Path,
    state_dir: Path,
    *,
    state: str,
    pid: int | None,
    ready: bool,
    last_exit_code: int | None,
    runtime_engine: str,
    runtime_name: str,
    vpn_mode: str,
    checker_report_path: str = "",
    alert_severity: str = "",
    alert_message: str = "",
    stack_profile: str = "full",
    proxy_enabled: bool = False,
    proxy_port: int = DEFAULT_VPN_PROXY_PORT,
    socks5_enabled: bool = False,
    socks5_port: int = DEFAULT_VPN_SOCKS5_PORT,
    tracker_mode: str = DEFAULT_TRACKER_MODE,
) -> dict[str, Any]:
    """Compose the next status.json payload; nothing is written here.

    VPN details are dropped while starting, stopped, or leaking, reachability
    needs a running stack, and a new alert_message bumps the alert id.
    """
    previous = load_existing_status(state_dir)
    raw_prev_vpn = previous.get("vpn")
    prev_vpn: dict[str, Any] = raw_prev_vpn if isinstance(raw_prev_vpn, dict) else {}
    raw_prev_webui = previous.get("webui")
    prev_webui: dict[str, Any] = (
        raw_prev_webui if isinstance(raw_prev_webui, dict) else {}
    )
    raw_prev_proxy = previous.get("proxy")
    prev_proxy: dict[str, Any] = (
        raw_prev_proxy if isinstance(raw_prev_proxy, dict) else {}
    )
    raw_prev_alert = previous.get("last_alert")
    prev_alert: dict[str, Any] | None = (
        raw_prev_alert if isinstance(raw_prev_alert, dict) else None
    )
    report = _read_fragment(checker_report_path)
    effective_profile = (
        report.get("profile")
        if report.get("profile") in STACK_PROFILES
        else (
            stack_profile if stack_profile in STACK_PROFILES else "full"
        )
    )
    effective_tracker_mode = (
        report.get("tracker_mode")
        if report.get("tracker_mode") in TRACKER_MODES
        else (
            tracker_mode
            if tracker_mode in TRACKER_MODES
            else DEFAULT_TRACKER_MODE
        )
    )
    effective_proxy_enabled = bool(
        report.get("proxy_enabled")
        if "proxy_enabled" in report
        else proxy_enabled
    )
    raw_report_port = report.get("proxy_port")
    effective_proxy_port = (
        raw_report_port
        if isinstance(raw_report_port, int) and not isinstance(raw_report_port, bool)
        else proxy_port
    )

    effective_socks5_enabled = bool(
        effective_proxy_enabled
        and (
            report.get("socks5_enabled")
            if "socks5_enabled" in report
            else socks5_enabled
        )
    )
    raw_report_socks5_port = report.get("socks5_port")
    effective_socks5_port = (
        raw_report_socks5_port
        if isinstance(raw_report_socks5_port, int)
        and not isinstance(raw_report_socks5_port, bool)
        else socks5_port
    )

    if state in ("starting", "stopped", "leak"):
        country = None
        city = None
        exit_ip = None
        forwarded_port = None
        effective_mode = vpn_mode or prev_vpn.get("mode")
        webui_reachable = False
        proxy_reachable = False
        socks5_reachable = False
    elif report:
        country = report.get("proton_country") or report.get("geoip_country")
        city = report.get("geoip_city")
        exit_ip = report.get("exit_ip")
        forwarded_port = report.get("forwarded_port")
        effective_mode = report.get("vpn_mode") or vpn_mode or prev_vpn.get("mode")
        webui_reachable = (
            effective_profile == "full"
            and bool(report.get("webui_reachable"))
            and state == "running"
        )
        proxy_reachable = (
            effective_proxy_enabled
            and bool(report.get("proxy_reachable"))
            and state == "running"
        )
        socks5_report_val = report.get(
            "socks5_reachable", report.get("proxy_reachable")
        )
        socks5_reachable = (
            effective_socks5_enabled
            and bool(socks5_report_val)
            and state == "running"
        )
    else:
        country = prev_vpn.get("country")
        city = prev_vpn.get("city")
        exit_ip = prev_vpn.get("exit_ip")
        forwarded_port = prev_vpn.get("forwarded_port")
        effective_mode = vpn_mode or prev_vpn.get("mode")
        webui_reachable = (
            effective_profile == "full"
            and bool(prev_webui.get("reachable"))
            and state == "running"
        )
        proxy_reachable = (
            effective_proxy_enabled
            and bool(prev_proxy.get("reachable"))
            and state == "running"
        )
        socks5_reachable = (
            effective_socks5_enabled
            and bool(
                prev_proxy.get("socks5_reachable", prev_proxy.get("reachable"))
            )
            and state == "running"
        )

    last_alert = prev_alert
    if alert_message:
        prev_id = (
            int(prev_alert["id"])
            if isinstance(prev_alert, dict) and isinstance(prev_alert.get("id"), int)
            else 0
        )
        last_alert = {
            "id": prev_id + 1,
            "timestamp": utc_now(),
            "severity": alert_severity or "error",
            "message": printable(alert_message),
        }

    now = utc_now()
    last_check_at = (
        report.get("timestamp")
        or (now if last_exit_code is not None else None)
        or (
            previous.get("monitor", {}).get("last_check_at")
            if isinstance(previous.get("monitor"), dict)
            else None
        )
    )
    monitor_running = state not in ("stopped",) and pid is not None
    return {
        "schema_version": SCHEMA_VERSION,
        "code_version": detect_code_version(code_dir),
        "updated_at": now,
        "profile": effective_profile,
        "tracker_mode": effective_tracker_mode,
        "state": state,
        "monitor": {
            "running": monitor_running,
            "pid": pid if monitor_running else None,
            "ready": ready and monitor_running,
            "last_check_at": last_check_at,
            "last_exit_code": last_exit_code,
        },
        "runtime": {
            "engine": runtime_engine or None,
            "name": runtime_name or None,
        },
        "vpn": {
            "mode": effective_mode,
            "exit_ip": exit_ip,
            "country": country,
            "city": city,
            "forwarded_port": forwarded_port,
        },
        "webui": {
            "url": "http://127.0.0.1:8080",
            "username": "admin",
            "reachable": webui_reachable,
            "password_configured": qbt_password_configured_at(state_dir),
        },
        "proxy": {
            "enabled": effective_proxy_enabled,
            "port": effective_proxy_port,
            "url_redacted": f"http://127.0.0.1:{effective_proxy_port}",
            "socks5_enabled": effective_socks5_enabled,
            "socks5_port": effective_socks5_port,
            "socks5_url_redacted": f"socks5h://127.0.0.1:{effective_socks5_port}",
            "clients_network": VPN_CLIENTS_NETWORK,
            "reachable": proxy_reachable,
            "socks5_reachable": socks5_reachable,
            "credentials_configured": proxy_credentials_configured(state_dir),
        },
        "last_alert": last_alert,
    }


def verb_checker_state_write(raw: list[str]) -> int:
    """`checker-state-write FILE KEY=VALUE...`: save checker state."""
    clean = strip_separator(raw)
    if len(clean) < 1:
        raise ValueError("checker-state-write requires a state file path")
    target = Path(clean[0])
    state_obj: dict[str, str] = {}
    for item in clean[1:]:
        key, sep, val = item.partition("=")
        if not sep:
            raise ValueError(f"invalid state entry: {item}")
        state_obj[key] = val
    encoded_state = (
        json.dumps(state_obj, separators=(",", ":"), sort_keys=True) + "\n"
    ).encode("utf-8")
    atomic_write_private(target, encoded_state, mode=0o600)
    return 0


def verb_checker_state_read(raw: list[str]) -> int:
    """`checker-state-read FILE KEY...`: print each value on a line."""
    clean = strip_separator(raw)
    if len(clean) < 2:
        raise ValueError("checker-state-read requires path and keys")
    raw_text = read_safe_text(Path(clean[0]), max_bytes=65536)
    state_obj = json.loads(raw_text)
    if not isinstance(state_obj, dict):
        raise TypeError("invalid checker state JSON")
    for key in clean[1:]:
        val = str(state_obj.get(key, ""))
        if "\n" in val or "\r" in val:
            raise ValueError(f"checker state field {key} contains newline")
        print(val)
    return 0


def verb_write_checker_fragment(raw: list[str]) -> int:
    """`write-checker-fragment FILE KEY=VALUE...`: save one checker phase's facts."""
    clean = strip_separator(raw)
    if len(clean) < 1:
        raise ValueError("write-checker-fragment requires a path")
    target = Path(clean[0])
    payload: dict[str, Any] = {}
    for item in clean[1:]:
        key, sep, val = item.partition("=")
        if not sep:
            raise ValueError(f"invalid fragment entry: {item}")
        if key in ("forwarded_port", "listen_port"):
            payload[key] = int(val) if val.isdigit() else None
        elif key == "geoip_json":
            if val:
                try:
                    geoip_obj = json.loads(val)
                except ValueError:
                    geoip_obj = {}
                if isinstance(geoip_obj, dict):
                    payload["geoip_country"] = str(geoip_obj.get("country", ""))
                    payload["geoip_city"] = str(geoip_obj.get("city", ""))
        else:
            payload[key] = val
    atomic_write_private(
        target, (json.dumps(payload) + "\n").encode("utf-8"), mode=0o600
    )
    return 0


_CHECKER_REPORT_OPTIONS = frozenset(
    {
        "report",
        "exit-code",
        "vpn-mode",
        "qbt-report",
        "ipv4-report",
        "http-failed",
        "http-unknown",
        "stack-profile",
        "proxy-enabled",
        "proxy-port",
        "proxy-failed",
        "proxy-unknown",
        "tracker-mode",
        "socks5-enabled",
        "socks5-port",
        "socks5-failed",
        "socks5-unknown",
        "results",
        "history",
        "trigger",
        "monitored",
        "code-dir",
    }
)


def verb_write_checker_report(raw: list[str]) -> int:
    """`write-checker-report --report FILE --exit-code N [--KEY VALUE...]`.

    Writes the checker report and, with --history, adds it to the history.
    """
    clean = list(raw)
    opts: dict[str, str] = {}
    while clean:
        key = clean.pop(0)
        # An unknown or misspelt option would otherwise drop a probe count
        # from the report without any sign: the checker ignores this verb's
        # failures so that reporting can never change its verdict.
        if not key.startswith("--") or key[2:] not in _CHECKER_REPORT_OPTIONS:
            raise ValueError(f"unknown option {printable(key)}")
        if not clean:
            raise ValueError(f"{key} requires a value")
        opts[key[2:]] = clean.pop(0)
    for required in ("report", "exit-code"):
        if required not in opts:
            raise ValueError(f"--{required} is required")

    def count(key: str) -> int:
        return int(opts.get(key, "0"))

    def port(key: str, default: int) -> int:
        value = opts.get(key, "")
        return int(value) if value.isdigit() else default

    report_path = Path(opts["report"])
    write_checker_report(
        report_path,
        int(opts["exit-code"]),
        opts.get("vpn-mode", ""),
        opts.get("qbt-report", ""),
        opts.get("ipv4-report", ""),
        count("http-failed"),
        count("http-unknown"),
        stack_profile=opts.get("stack-profile", "full"),
        proxy_enabled=opts.get("proxy-enabled") == "1",
        proxy_port=port("proxy-port", DEFAULT_VPN_PROXY_PORT),
        proxy_failed=count("proxy-failed"),
        proxy_unknown=count("proxy-unknown"),
        tracker_mode=opts.get("tracker-mode") or DEFAULT_TRACKER_MODE,
        socks5_enabled=opts.get("socks5-enabled") == "1",
        socks5_port=port("socks5-port", DEFAULT_VPN_SOCKS5_PORT),
        socks5_failed=count("socks5-failed"),
        socks5_unknown=count("socks5-unknown"),
        results_path=opts.get("results", ""),
    )
    if opts.get("history"):
        record_check(
            Path(opts.get("code-dir", "")),
            Path(opts["history"]),
            report_path,
            results_path=opts.get("results", ""),
            trigger=opts.get("trigger", ""),
            monitored=opts.get("monitored") == "1",
        )
    return 0


def verb_checker_report_reason(raw: list[str]) -> int:
    """`checker-report-reason REPORT`: print the report's reason."""
    (report_arg,) = expect_args("checker-report-reason", raw, 1)
    report_obj = json.loads(read_safe_text(Path(report_arg), max_bytes=65536))
    print(printable(report_obj.get("reason") or ""))
    return 0


def verb_confirm_leak_stopped(raw: list[str]) -> int:
    """`confirm-leak-stopped STATE_DIR`: record a verified stop."""
    (state_arg,) = expect_args("confirm-leak-stopped", raw, 1)
    confirm_leak_stopped(Path(state_arg))
    return 0


def verb_write_monitor_status(raw: list[str]) -> int:
    """`write-monitor-status [--KEY VALUE...] CODE_DIR STATE_DIR`: write status.json."""
    from gluetun_stack import monitor_state

    clean = list(raw)
    opts: dict[str, str] = {}
    while clean and clean[0].startswith("--") and clean[0] != "--":
        key = clean.pop(0)
        if not clean:
            raise ValueError(f"{key} requires a value")
        opts[key[2:]] = clean.pop(0)
    code_arg, state_arg = expect_args("write-monitor-status", clean, 2)
    pid_val = opts.get("pid", "")
    exit_val = opts.get("exit-code", "")
    proxy_port_val = opts.get("proxy-port", "")
    socks5_port_val = opts.get("socks5-port", "")
    state_path = Path(state_arg)
    status_obj = build_monitor_status(
        Path(code_arg),
        state_path,
        state=opts.get("state", "unknown"),
        pid=int(pid_val) if pid_val.isdigit() else None,
        ready=opts.get("ready", "0") == "1",
        last_exit_code=int(exit_val) if exit_val.lstrip("-").isdigit() else None,
        runtime_engine=opts.get("engine", ""),
        runtime_name=opts.get("runtime-name", ""),
        vpn_mode=opts.get("vpn-mode", ""),
        checker_report_path=opts.get("checker-report", ""),
        alert_severity=opts.get("alert-severity", ""),
        alert_message=opts.get("alert-message", ""),
        stack_profile=opts.get("stack-profile", "full"),
        proxy_enabled=opts.get("proxy-enabled", "0") == "1",
        proxy_port=(
            int(proxy_port_val)
            if proxy_port_val.isdigit()
            else DEFAULT_VPN_PROXY_PORT
        ),
        socks5_enabled=opts.get("socks5-enabled", "0") == "1",
        socks5_port=(
            int(socks5_port_val)
            if socks5_port_val.isdigit()
            else DEFAULT_VPN_SOCKS5_PORT
        ),
        tracker_mode=opts.get("tracker-mode", DEFAULT_TRACKER_MODE),
    )
    encoded = (json.dumps(status_obj, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    mon_fd = monitor_state.ensure_private_monitor_dir(state_path)
    try:
        monitor_state.write_status_json_bytes(mon_fd, encoded)
    finally:
        os.close(mon_fd)
    return 0
