"""High-level CLI operations: status, init, password, launchd, and migrate.

Kept separate from stack_helpers.py so low-level shell helper invocations stay
fast while every user-facing CLI workflow stays stdlib-only, linted by ruff,
and covered by unit tests.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import getpass
import hashlib
import io
import json
import os
import platform
import re
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_LIB_DIR = str(Path(__file__).resolve().parent)
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

import completion_hooks as hooks  # noqa: E402
import country_ranking as ranking  # noqa: E402
import stack_helpers as helpers  # noqa: E402
from gluetun_stack import monitor_state  # noqa: E402
from gluetun_stack.config_schema import (  # noqa: E402
    CONFIG_FLAG_MAP,
    CONFIG_SPECS,
    DIAGNOSE_ENV_ALLOWLIST,
    DIAGNOSE_REDACTED_ENV_KEYS,
    STATUS_ENV_KEYS,
    format_config_usage,
)
from gluetun_stack.constants import (  # noqa: E402
    LAUNCHD_LABEL,
    QBT_PASSWORD_SECRET_NAME,
    SCHEMA_VERSION,
    STACK_CHECKER_ENV_PREFIX,
    VPN_CLIENTS_NETWORK,
    VPN_MODE_SWITCH_MAP,
)
from gluetun_stack.diagnose_redact import (  # noqa: E402
    DIAGNOSE_DEFAULT_LOG_LINES,
    DIAGNOSE_MAX_LOG_LINES,
    DIAGNOSE_VERDICT_MAP,
    MAX_DIAGNOSTIC_LOG_BYTES,
    redact_diagnostic_data,
    redact_diagnostic_text,
)
from gluetun_stack.diagnose_redact import (  # noqa: E402
    build_diagnostic_path_replacements as _build_diagnostic_path_replacements,
)
from gluetun_stack.diagnose_redact import (  # noqa: E402
    collect_local_secret_scrub_values as _collect_local_secret_scrub_values,
)
from gluetun_stack.diagnose_redact import (  # noqa: E402
    safe_file_mode_octal as _safe_file_mode_octal,
)
from gluetun_stack.dotenv import (  # noqa: E402
    dotenv_lookup,
    format_dotenv_assignment,
    parse_dotenv_raw,
    update_dotenv_atomically,
)
from gluetun_stack.fs_security import (  # noqa: E402
    atomic_write_private as _atomic_write_private,
)
from gluetun_stack.lifecycle_tx import verify_pinned_docker_version  # noqa: E402
from gluetun_stack.monitor_state import (  # noqa: E402
    probe_monitor_live as _probe_monitor_live,
)
from gluetun_stack.progress import emit_progress_event  # noqa: E402
from gluetun_stack.qbt_client import (  # noqa: E402
    TORRENT_COMPLETED_STATES as _TORRENT_COMPLETED_STATES,
)
from gluetun_stack.qbt_client import (  # noqa: E402
    TORRENT_ISSUE_STATES as _TORRENT_ISSUE_STATES,
)
from gluetun_stack.qbt_client import (  # noqa: E402
    TORRENT_MAX_STDIN_BYTES,
    TORRENT_MAX_STDIN_ITEMS,
    TORRENT_MIN_HASH_PREFIX,
    TORRENT_WEBUI_PORT,
    QbtClientError,
    QbtLoopbackClient,
)
from gluetun_stack.qbt_client import (  # noqa: E402
    read_qbt_password_secret as _read_qbt_password_secret,
)
from gluetun_stack.qbt_client import (  # noqa: E402
    read_torrent_file_safe as _read_torrent_file_safe,
)
from gluetun_stack.qbt_client import (  # noqa: E402
    torrent_is_private as _torrent_is_private,
)
from gluetun_stack.qbt_client import (  # noqa: E402
    validate_magnet_uri as _validate_magnet_uri,
)
from gluetun_stack.qbt_client import (  # noqa: E402
    validate_torrent_subfolder as _validate_torrent_subfolder,
)
from gluetun_stack.text_sanitize import (  # noqa: E402
    format_bytes_human as _format_bytes_human,
)

QBT_CONFIG_ROOT = Path("qbittorrent/config")
QBT_CONFIG_REL = Path("qBittorrent/config/qBittorrent.conf")
QBT_CONFIG_FULL = QBT_CONFIG_ROOT / QBT_CONFIG_REL
DEFAULT_COUNTRIES = ",".join(ranking.DEFAULT_COUNTRIES)
WIREGUARD_KEY_RE = re.compile(r"^[A-Za-z0-9+/]{43}=$")
PBKDF2_ITERATIONS = 100_000
PBKDF2_SALT_BYTES = 16
PBKDF2_HASH_BYTES = 64
MAX_WG_CONF_BYTES = 65536


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def detect_code_version(code_dir: Path) -> str:
    version_file = code_dir / "VERSION"
    try:
        raw = helpers.read_safe_code_text(
            version_file, max_bytes=128, base_dir=code_dir
        )
    except (OSError, ValueError):
        return "dev"
    cleaned = raw.strip()
    return cleaned if cleaned else "dev"


def default_runtime_path(home: Path | None = None) -> str:
    user_home = Path.home() if home is None else home
    entries = [
        "/opt/homebrew/bin",
        "/opt/podman/bin",
        "/usr/local/bin",
        "/Applications/Docker.app/Contents/Resources/bin",
        str(user_home / ".docker/bin"),
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]
    return ":".join(entries)


# --------------------------------------------------------------------------
# Structured checker report & monitor status
# --------------------------------------------------------------------------


def _read_fragment(path_str: str) -> dict[str, Any]:
    if not path_str:
        return {}
    path = Path(path_str)
    if not path.exists():
        return {}
    try:
        raw = helpers.read_safe_text(path, max_bytes=32768)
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
    proxy_port: int = helpers.DEFAULT_VPN_PROXY_PORT,
    proxy_failed: int = 0,
    proxy_unknown: int = 0,
    tracker_mode: str = helpers.DEFAULT_TRACKER_MODE,
    socks5_enabled: bool = False,
    socks5_port: int = helpers.DEFAULT_VPN_SOCKS5_PORT,
    socks5_failed: int = 0,
    socks5_unknown: int = 0,
) -> dict[str, Any]:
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
        "timestamp": _utc_now(),
        "exit_code": exit_code,
        "profile": stack_profile if stack_profile in helpers.STACK_PROFILES else "full",
        "tracker_mode": (
            tracker_mode
            if tracker_mode in helpers.TRACKER_MODES
            else helpers.DEFAULT_TRACKER_MODE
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
    _atomic_write_private(report_path, encoded, mode=0o600)
    return report


def _load_existing_status(state_dir: Path) -> dict[str, Any]:
    status_path = state_dir / ".monitor/status.json"
    if not status_path.exists():
        return {}
    try:
        raw = helpers.read_safe_text(status_path, max_bytes=65536)
        parsed = json.loads(raw)
    except (OSError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _acquire_lifecycle_flock(guard: int) -> None:
    for attempt in range(5):
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if attempt < 4:
                time.sleep(0.01)
        else:
            return
    raise ValueError("another stack lifecycle operation is running")


def _probe_lifecycle_lock(state_dir: Path) -> bool:
    guard_path = state_dir / ".monitor/lifecycle.guard"
    if not guard_path.exists():
        return False
    try:
        guard = helpers.lifecycle_guard(state_dir, create=False)
    except (OSError, ValueError):
        return False
    try:
        try:
            fcntl.flock(guard, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        else:
            fcntl.flock(guard, fcntl.LOCK_UN)
            return False
    finally:
        os.close(guard)


def _qbt_password_configured(state_dir: Path) -> bool:
    conf_path = state_dir / QBT_CONFIG_FULL
    if not conf_path.is_file():
        return False
    try:
        text = helpers.read_safe_text(conf_path, max_bytes=helpers.MAX_QBT_CONFIG_BYTES)
    except (OSError, ValueError):
        return False
    if not helpers.qbt_password_configured(text):
        return False
    new_conf_path = conf_path.with_name("qBittorrent_new.conf")
    if new_conf_path.exists() or new_conf_path.is_symlink():
        try:
            new_text = helpers.read_safe_text(
                new_conf_path, max_bytes=helpers.MAX_QBT_CONFIG_BYTES
            )
        except (OSError, ValueError):
            return False
        if new_text.strip() and not helpers.qbt_password_configured(new_text):
            return False
    return True


def _qbt_password_secret_configured(state_dir: Path) -> bool:
    path = state_dir / "secrets" / QBT_PASSWORD_SECRET_NAME
    return path.is_file() and not path.is_symlink()


def _write_qbt_password_secret(state_dir: Path, password: str) -> Path:
    secrets_dir = state_dir / "secrets"
    if secrets_dir.is_symlink():
        raise ValueError("secrets must not be a symbolic link")
    secrets_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    dir_fd = helpers._open_dir_fd(secrets_dir)
    try:
        os.fchmod(dir_fd, 0o700)
    finally:
        os.close(dir_fd)
    secret_path = secrets_dir / QBT_PASSWORD_SECRET_NAME
    _atomic_write_private(secret_path, password.encode("utf-8"), mode=0o600)
    return secret_path


def _proxy_credentials_configured(state_dir: Path) -> bool:
    secrets_dir = state_dir / "secrets"
    return all(
        (secrets_dir / name).is_file() and not (secrets_dir / name).is_symlink()
        for name in helpers.PROXY_SECRET_FILES
    )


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
    proxy_port: int = helpers.DEFAULT_VPN_PROXY_PORT,
    socks5_enabled: bool = False,
    socks5_port: int = helpers.DEFAULT_VPN_SOCKS5_PORT,
    tracker_mode: str = helpers.DEFAULT_TRACKER_MODE,
) -> dict[str, Any]:
    previous = _load_existing_status(state_dir)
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
        if report.get("profile") in helpers.STACK_PROFILES
        else (
            stack_profile if stack_profile in helpers.STACK_PROFILES else "full"
        )
    )
    effective_tracker_mode = (
        report.get("tracker_mode")
        if report.get("tracker_mode") in helpers.TRACKER_MODES
        else (
            tracker_mode
            if tracker_mode in helpers.TRACKER_MODES
            else helpers.DEFAULT_TRACKER_MODE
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
            "timestamp": _utc_now(),
            "severity": alert_severity or "error",
            "message": helpers.printable(alert_message),
        }

    now = _utc_now()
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
            "password_configured": _qbt_password_configured(state_dir),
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
            "credentials_configured": _proxy_credentials_configured(state_dir),
        },
        "last_alert": last_alert,
    }


def _probe_engine_running_containers(
    engine: str,
    name: str,
    *,
    expected_endpoint: str | None = None,
    include_all: bool = False,
    fail_on_error: bool = False,
) -> tuple[bool, list[str]]:
    status, endpoint, _ = helpers._resolve_live_endpoint(engine, name)
    if status != 0:
        if fail_on_error:
            raise ValueError(
                f"could not resolve {engine} target {name}; restore it before switching"
            )
        return False, []
    if expected_endpoint is not None and endpoint != expected_endpoint:
        if fail_on_error:
            raise ValueError(
                f"saved {engine} target {name} now resolves to a different endpoint"
            )
        return False, []
    clean_env = helpers._clean_routing_env()
    cmd = (
        ["docker", "--context", name]
        if engine == "docker"
        else ["podman", "--connection", name]
    )
    info_fmt = "{{.OSType}}" if engine == "docker" else "{{.Host.Security.Rootless}}"
    expected_info = "linux" if engine == "docker" else "true"
    try:
        rc, info_raw = helpers._run_bounded(
            [*cmd, "info", "--format", info_fmt], 5.0, 65536, env=clean_env
        )
    except (OSError, ValueError, helpers._CommandTimeout) as exc:
        if fail_on_error:
            raise ValueError(
                f"could not inspect {engine} target {name}: {exc}"
            ) from None
        return False, []
    info_txt = info_raw.decode("utf-8", errors="replace").strip()
    if rc != 0 or info_txt != expected_info:
        if fail_on_error:
            if rc != 0:
                raise ValueError(
                    f"could not inspect {engine} target {name}; "
                    "start it before switching"
                )
            raise ValueError(
                f"saved {engine} target {name} failed runtime security preflight"
            )
        return False, []
    found: set[str] = set()
    ps_flags = ["ps", "-a"] if include_all else ["ps"]
    for label in ("com.docker.compose.project", "io.podman.compose.project"):
        try:
            ps_rc, raw = helpers._run_bounded(
                [
                    *cmd,
                    *ps_flags,
                    "--filter",
                    f"label={label}=gluetun-stack",
                    "--format",
                    "{{.ID}}",
                ],
                5.0,
                65536,
                env=clean_env,
            )
        except (OSError, ValueError, helpers._CommandTimeout) as exc:
            if fail_on_error:
                raise ValueError(
                    f"could not inspect project containers on {engine} ({name}): {exc}"
                ) from None
            continue
        if ps_rc != 0:
            if fail_on_error:
                raise ValueError(
                    f"container listing failed on {engine} ({name}); refusing"
                )
            continue
        for line in raw.decode("utf-8", errors="replace").splitlines():
            cid = line.strip()
            if cid:
                found.add(cid)
    return True, sorted(found)


def _assert_monitor_and_checker_inactive(code_dir: Path, state_dir: Path) -> None:
    _ = code_dir
    monitor_state.assert_monitor_and_checker_inactive(state_dir)


def collect_stack_status(
    code_dir: Path,
    state_dir: Path,
    *,
    probe: bool = False,
    include_telemetry: bool | None = None,
) -> dict[str, Any]:
    state_exists = state_dir.is_dir()
    runtime_record = (
        helpers.runtime_load(state_dir / ".runtime.json") if state_exists else None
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
    saved_status = _load_existing_status(state_dir) if state_exists else {}
    monitor_running, monitor_pid, monitor_ready = (
        _probe_monitor_live(state_dir) if state_exists else (False, None, False)
    )
    lifecycle_active = _probe_lifecycle_lock(state_dir) if state_exists else False

    configured = {
        "env": state_exists and (state_dir / ".env").is_file(),
        "wireguard_key": state_exists
        and (state_dir / "secrets/wireguard_private_key").is_file(),
        "runtime_saved": runtime_record is not None,
        "qbt_password_set": state_exists and _qbt_password_configured(state_dir),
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
            helpers.resolve_stack_topology(
                env_path, environ={}, dotenv_raw=dotenv_raw
            )
        )
        effective_socks5_enabled, effective_socks5_port = (
            helpers.resolve_socks5_config(
                env_path,
                proxy_enabled=effective_proxy_enabled,
                proxy_port=effective_proxy_port,
                environ={},
                dotenv_raw=dotenv_raw,
            )
        )
        effective_tracker_mode = helpers.resolve_tracker_mode(
            env_path, environ={}, dotenv_raw=dotenv_raw
        )
    except (OSError, ValueError):
        effective_profile = "full"
        effective_proxy_enabled = False
        effective_proxy_port = helpers.DEFAULT_VPN_PROXY_PORT
        effective_socks5_enabled = False
        effective_socks5_port = helpers.DEFAULT_VPN_SOCKS5_PORT
        effective_tracker_mode = helpers.DEFAULT_TRACKER_MODE
    if monitor_running and saved_status.get("profile") in helpers.STACK_PROFILES:
        effective_profile = str(saved_status["profile"])
    if monitor_running and saved_status.get("tracker_mode") in helpers.TRACKER_MODES:
        effective_tracker_mode = str(saved_status["tracker_mode"])
    if monitor_running and isinstance(saved_proxy.get("enabled"), bool):
        effective_proxy_enabled = saved_proxy["enabled"]
    if monitor_running and isinstance(saved_proxy.get("port"), int):
        effective_proxy_port = saved_proxy["port"]
    if monitor_running and isinstance(saved_proxy.get("socks5_enabled"), bool):
        effective_socks5_enabled = saved_proxy["socks5_enabled"]
    if monitor_running and isinstance(saved_proxy.get("socks5_port"), int):
        effective_socks5_port = saved_proxy["socks5_port"]

    state = saved_state if isinstance(saved_state, str) else "stopped"
    if not monitor_running and state in (
        "starting",
        "running",
        "not_ready",
        "degraded",
        "stopping",
    ):
        state = "stopped"

    runtime_available: bool | None = None
    running_containers: list[str] = []
    if probe and runtime_record is not None:
        runtime_available, running_containers = _probe_engine_running_containers(
            runtime_record["engine"], runtime_record["name"]
        )
        if running_containers and not monitor_running and state != "leak":
            state = "running_unmonitored"
        elif not running_containers and not monitor_running and state != "leak":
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
            "running_container_count": len(running_containers) if probe else None,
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
            and _qbt_password_secret_configured(state_dir),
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
            and _proxy_credentials_configured(state_dir),
            "telemetry": (
                _read_proxy_telemetry(state_dir)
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


def _format_alert_summary(status: dict[str, Any]) -> str:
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


def format_status_human(status: dict[str, Any]) -> str:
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
        lines.append(f"Alert:     {_format_alert_summary(status)}")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# qBittorrent Web UI PBKDF2 password management
# --------------------------------------------------------------------------


def generate_qbt_pbkdf2_value(password: str) -> str:
    if not password:
        raise ValueError("password must not be empty")
    if any(ch in password for ch in ("\n", "\r", "\x00")):
        raise ValueError("password must not contain NUL or newline characters")
    salt = secrets.token_bytes(PBKDF2_SALT_BYTES)
    digest = hashlib.pbkdf2_hmac(
        "sha512",
        password.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
        dklen=PBKDF2_HASH_BYTES,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    digest_b64 = base64.b64encode(digest).decode("ascii")
    return f'"@ByteArray({salt_b64}:{digest_b64})"'


def update_qbt_password_text(config_text: str, pbkdf2_value: str) -> str:
    migration_version = helpers.qbt_migration_version(config_text)
    use_webui_section = (
        migration_version is not None
        and migration_version >= helpers.QBT_WEBUI_SECTION_MIGRATION_VERSION
    )
    if use_webui_section:
        target_section = "[WebUI]"
        target_prefix = "Password_PBKDF2="
        stale_section = "[Preferences]"
        stale_prefix = "WebUI\\Password_PBKDF2="
    else:
        target_section = "[Preferences]"
        target_prefix = "WebUI\\Password_PBKDF2="
        stale_section = "[WebUI]"
        stale_prefix = "Password_PBKDF2="

    lines = config_text.splitlines()
    target_line = f"{target_prefix}{pbkdf2_value}"
    output: list[str] = []
    current_section = ""
    inserted = False
    found_target_section = False
    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if current_section == target_section and not inserted:
                output.append(target_line)
                inserted = True
            current_section = stripped
            if current_section == target_section:
                found_target_section = True
            output.append(raw)
            continue
        if current_section == target_section and stripped.startswith(target_prefix):
            if not inserted:
                output.append(target_line)
                inserted = True
            continue
        if current_section == stale_section and stripped.startswith(stale_prefix):
            continue
        output.append(raw)
    if current_section == target_section and not inserted:
        output.append(target_line)
        inserted = True
    if not found_target_section:
        if output and output[-1] != "":
            output.append("")
        output.extend([target_section, target_line])
    return "\n".join(output) + "\n"


def _ensure_qbt_not_running(
    state_dir: Path, *, code_dir: Path | None = None
) -> None:
    mon_live, _, _ = _probe_monitor_live(state_dir)
    if mon_live:
        raise ValueError(
            "cannot modify this setting while the stack monitor is running; "
            "stop the stack first"
        )
    if code_dir is not None:
        _assert_monitor_and_checker_inactive(code_dir, state_dir)
    record = helpers.runtime_load(state_dir / ".runtime.json")
    if record is None:
        return
    status, live_endpoint, _ = helpers._resolve_live_endpoint(
        record["engine"], record["name"]
    )
    if status == 0 and live_endpoint != record["endpoint"]:
        raise ValueError(
            "saved runtime target endpoint changed; stop or repair the runtime first"
        )
    if status == 3:
        raise ValueError(
            f"saved {record['engine']} target {record['name']} was removed; "
            "restore it or re-select a runtime first"
        )
    if status != 0:
        return
    # If the VM/daemon itself is stopped, no containers can be running; if it IS
    # reachable (or times out), fail closed.
    clean_env = helpers._clean_routing_env()
    cmd = (
        ["docker", "--context", record["name"]]
        if record["engine"] == "docker"
        else ["podman", "--connection", record["name"]]
    )
    info_fmt = (
        "{{.OSType}}"
        if record["engine"] == "docker"
        else "{{.Host.Security.Rootless}}"
    )
    try:
        info_rc, _ = helpers._run_bounded(
            [*cmd, "info", "--format", info_fmt], 5.0, 65536, env=clean_env
        )
    except helpers._CommandTimeout as exc:
        raise ValueError(
            f"container runtime timed out while checking running containers: {exc}"
        ) from None
    except (OSError, ValueError):
        return
    if info_rc != 0:
        return
    available, containers = _probe_engine_running_containers(
        record["engine"],
        record["name"],
        expected_endpoint=record["endpoint"],
        include_all=False,
        fail_on_error=True,
    )
    if available and containers:
        raise ValueError(
            "cannot modify this setting while the stack is running; "
            "stop the stack first"
        )


def set_qbt_password(
    code_dir: Path,
    state_dir: Path,
    password: str,
    *,
    check_running: bool = True,
) -> None:
    """Safely seed (if needed) and set WebUI\\Password_PBKDF2 under lifecycle lock."""
    pbkdf2_value = generate_qbt_pbkdf2_value(password)
    state_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    guard = helpers.lifecycle_guard(state_dir, create=True)
    try:
        _acquire_lifecycle_flock(guard)
        try:
            if check_running:
                _ensure_qbt_not_running(state_dir, code_dir=code_dir)
            seed = code_dir / "qbittorrent/defaults/qBittorrent.conf"
            prev_cwd = Path.cwd()
            os.chdir(state_dir)
            try:
                env_path = state_dir / ".env"
                tracker_mode = (
                    helpers.resolve_tracker_mode(env_path, environ={})
                    if env_path.is_file()
                    else helpers.DEFAULT_TRACKER_MODE
                )
                _, problems = helpers.qbt_prepare_config(
                    QBT_CONFIG_ROOT,
                    QBT_CONFIG_REL,
                    seed,
                    tracker_mode=tracker_mode,
                )
                if problems:
                    raise ValueError("; ".join(problems))
                conf_path = state_dir / QBT_CONFIG_FULL
                current = helpers.read_safe_text(
                    conf_path, max_bytes=helpers.MAX_QBT_CONFIG_BYTES
                )
                updated = update_qbt_password_text(current, pbkdf2_value)
                post_problems = helpers.qbt_config_problems(
                    updated, tracker_mode=tracker_mode
                )
                if post_problems:
                    raise ValueError("; ".join(post_problems))
                _atomic_write_private(conf_path, updated.encode("utf-8"), mode=0o600)

                new_conf_path = conf_path.with_name("qBittorrent_new.conf")
                if new_conf_path.exists() or new_conf_path.is_symlink():
                    new_current = helpers.read_safe_text(
                        new_conf_path, max_bytes=helpers.MAX_QBT_CONFIG_BYTES
                    )
                    if new_current.strip():
                        new_updated = update_qbt_password_text(
                            new_current, pbkdf2_value
                        )
                        new_problems = helpers.qbt_config_problems(
                            new_updated, tracker_mode=tracker_mode
                        )
                        if new_problems:
                            raise ValueError("; ".join(new_problems))
                        _atomic_write_private(
                            new_conf_path, new_updated.encode("utf-8"), mode=0o600
                        )
                _write_qbt_password_secret(state_dir, password)
            finally:
                os.chdir(prev_cwd)
        finally:
            fcntl.flock(guard, fcntl.LOCK_UN)
    finally:
        os.close(guard)


# --------------------------------------------------------------------------
# WireGuard .conf key extraction & runtime detection & init
# --------------------------------------------------------------------------


def extract_wireguard_conf_info(conf_path: Path) -> tuple[str, dict[str, Any]]:
    """Extract one 44-char base64 PrivateKey and non-secret Proton metadata."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(conf_path, flags)
    except OSError as exc:
        raise ValueError(
            f"WireGuard configuration could not be opened safely: {exc.strerror}"
        ) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("WireGuard configuration must be a regular file")
        if info.st_uid != os.getuid():
            raise ValueError("WireGuard configuration must belong to the current user")
        if info.st_nlink != 1:
            raise ValueError("WireGuard configuration must not be hard-linked")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(MAX_WG_CONF_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > MAX_WG_CONF_BYTES:
        raise ValueError("WireGuard configuration exceeds size limit")
    text = raw.decode("utf-8")
    keys: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"^PrivateKey\s*=", stripped):
            _, _, value = stripped.partition("=")
            keys.append(value.strip())
    if len(keys) != 1 or not WIREGUARD_KEY_RE.fullmatch(keys[0]):
        raise ValueError(
            "WireGuard configuration must contain one valid 44-character PrivateKey"
        )
    metadata = helpers.parse_wireguard_conf_metadata(text)
    return keys[0], metadata


def detect_available_runtimes() -> list[dict[str, str]]:
    """Probe standard macOS Docker Desktop, Colima, and rootless Podman targets."""
    candidates = (
        ("docker", "desktop-linux", "Docker Desktop"),
        ("docker", "colima", "Colima (Docker)"),
        ("podman", "podman-machine-default", "Rootless Podman"),
    )
    found: list[dict[str, str]] = []
    for engine, name, label in candidates:
        if not shutil.which(engine):
            continue
        status, endpoint, _ = helpers._resolve_live_endpoint(
            engine, name, stderr=subprocess.DEVNULL
        )
        if status == 0 and endpoint:
            found.append(
                {
                    "engine": engine,
                    "name": name,
                    "label": label,
                    "endpoint": endpoint,
                }
            )
    return found


def detect_local_timezone() -> str:
    localtime = Path("/etc/localtime")
    with suppress(OSError):
        resolved = str(localtime.resolve())
        marker = "zoneinfo/"
        if marker in resolved:
            tz = resolved.split(marker, 1)[1]
            if tz and re.fullmatch(r"[A-Za-z0-9_+./-]+", tz):
                return tz
    return "Europe/Berlin"


def _write_initial_env(
    code_dir: Path,
    state_dir: Path,
    downloads_path: Path,
    tz: str,
    vpn_mode: str,
    countries: str,
    *,
    force: bool,
    tracker_mode: str = helpers.DEFAULT_TRACKER_MODE,
) -> None:
    env_path = state_dir / ".env"
    if (env_path.exists() or env_path.is_symlink()) and not force:
        raise ValueError(f"{env_path} already exists (pass --force to replace)")
    example = code_dir / ".env.example"
    if example.is_file():
        template = helpers.read_safe_code_text(
            example, max_bytes=65536, base_dir=code_dir
        )
    else:
        template = "DOWNLOADS_PATH=\nTZ=Europe/Berlin\n"
    dl_line = _format_dotenv_line("DOWNLOADS_PATH", str(downloads_path))
    tz_line = _format_dotenv_line("TZ", tz)
    out_lines: list[str] = []
    saw_downloads = False
    saw_tz = False
    for line in template.splitlines():
        if line.startswith("DOWNLOADS_PATH="):
            out_lines.append(dl_line)
            saw_downloads = True
        elif line.startswith("TZ="):
            out_lines.append(tz_line)
            saw_tz = True
        else:
            out_lines.append(line)
    if not saw_downloads:
        out_lines.append(dl_line)
    if not saw_tz:
        out_lines.append(tz_line)
    if tracker_mode != helpers.DEFAULT_TRACKER_MODE:
        out_lines.append(_format_dotenv_line("TRACKER_MODE", tracker_mode))
    _atomic_write_private(
        env_path, ("\n".join(out_lines) + "\n").encode("utf-8"), mode=0o600
    )

    mode_switches = {
        "port-forwarding": ("on", "on", "off"),
        "port-forwarding-off": ("off", "off", "off"),
        "secure-core": ("off", "off", "on"),
    }
    if vpn_mode not in mode_switches:
        raise ValueError(f"unsupported VPN mode: {vpn_mode}")
    pf, pf_only, sc_only = mode_switches[vpn_mode]
    helpers.write_managed_env(
        env_path,
        {
            "VPN_MODE": vpn_mode,
            "VPN_PORT_FORWARDING": pf,
            "PORT_FORWARD_ONLY": pf_only,
            "SECURE_CORE_ONLY": sc_only,
            "SERVER_COUNTRIES": countries,
        },
    )


def _install_wireguard_key(state_dir: Path, wg_key: str, *, force: bool) -> Path:
    secrets_dir = state_dir / "secrets"
    if secrets_dir.is_symlink():
        raise ValueError("secrets must not be a symbolic link")
    secrets_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    dir_fd = helpers._open_dir_fd(secrets_dir)
    try:
        os.fchmod(dir_fd, 0o700)
    finally:
        os.close(dir_fd)
    key_path = secrets_dir / "wireguard_private_key"
    if (key_path.exists() or key_path.is_symlink()) and not force:
        raise ValueError(f"{key_path} already exists (pass --force to replace)")
    _atomic_write_private(key_path, wg_key.encode("ascii"), mode=0o600)
    return key_path


def _parse_init_args(argv: list[str]) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "non_interactive": False,
        "runtime": "",
        "context": "",
        "connection": "",
        "downloads": "",
        "tz": "",
        "wg_conf": "",
        "mode": "port-forwarding",
        "tracker_mode": helpers.DEFAULT_TRACKER_MODE,
        "countries": DEFAULT_COUNTRIES,
        "qbt_password_stdin": False,
        "skip_qbt_password": False,
        "skip_dry_run": False,
        "force": False,
        "as_json": False,
    }
    value_flags = {
        "--runtime": "runtime",
        "--context": "context",
        "--connection": "connection",
        "--downloads": "downloads",
        "--tz": "tz",
        "--wg-conf": "wg_conf",
        "--mode": "mode",
        "--tracker-mode": "tracker_mode",
        "--countries": "countries",
    }
    bool_flags = {
        "--non-interactive": "non_interactive",
        "--qbt-password-stdin": "qbt_password_stdin",
        "--skip-qbt-password": "skip_qbt_password",
        "--skip-dry-run": "skip_dry_run",
        "--force": "force",
        "--json": "as_json",
    }
    idx = 0
    while idx < len(argv):
        item = argv[idx]
        if item in ("-h", "--help"):
            print(
                "Usage: gluetun-stack init [--non-interactive] "
                "[--runtime docker --context NAME | "
                "--runtime podman --connection NAME] "
                "[--downloads PATH] [--tz ZONE] [--wg-conf PATH] "
                "[--mode port-forwarding|port-forwarding-off|secure-core] "
                "[--tracker-mode public|private] "
                "[--countries CSV] [--qbt-password-stdin | --skip-qbt-password] "
                "[--skip-dry-run] [--force] [--json]"
            )
            raise SystemExit(0)
        if item in bool_flags:
            opts[bool_flags[item]] = True
            idx += 1
            continue
        key, sep, val = item.partition("=")
        if key in value_flags:
            if not sep:
                idx += 1
                if idx >= len(argv):
                    raise ValueError(f"{key} requires a value")
                val = argv[idx]
            opts[value_flags[key]] = val
            idx += 1
            continue
        raise ValueError(f"unknown init option: {item}")
    return opts


def run_init(code_dir: Path, state_dir: Path, python_exe: str, argv: list[str]) -> int:
    opts = _parse_init_args(argv)
    interactive = not opts["non_interactive"] and sys.stdin.isatty()

    runtime = opts["runtime"]
    context = opts["context"]
    connection = opts["connection"]
    detected = detect_available_runtimes()

    if not runtime:
        if detected:
            if interactive:
                print("Detected container runtimes:")
                for num, item in enumerate(detected, 1):
                    label = item["label"]
                    eng, tgt = item["engine"], item["name"]
                    print(f"  {num}. {label} ({eng}: {tgt})")
                prompt = f"Select runtime [1-{len(detected)}] (default 1): "
                choice = input(prompt).strip()
                selected_idx = int(choice) - 1 if choice else 0
                if not 0 <= selected_idx < len(detected):
                    raise ValueError("invalid runtime selection")
                chosen = detected[selected_idx]
            else:
                chosen = detected[0]
            runtime = chosen["engine"]
            if runtime == "docker":
                context = chosen["name"]
            else:
                connection = chosen["name"]
        else:
            raise ValueError(
                "no container runtime detected; install/open Docker Desktop, "
                "Colima, or rootless Podman, or pass --runtime explicitly"
            )

    if runtime == "docker" and not context:
        raise ValueError("Docker requires --context NAME")
    if runtime == "podman" and not connection:
        connection = "podman-machine-default"
    if runtime not in ("docker", "podman"):
        raise ValueError("--runtime must be docker or podman")

    default_downloads = str(Path.home() / "Torrents")
    downloads_str = opts["downloads"]
    if not downloads_str:
        if interactive:
            entered = input(f"Downloads folder [{default_downloads}]: ").strip()
            downloads_str = entered or default_downloads
        else:
            downloads_str = default_downloads
    downloads_path = Path(downloads_str).expanduser()
    if not downloads_path.is_absolute():
        raise ValueError("DOWNLOADS_PATH must be an absolute path")
    downloads_path.mkdir(mode=0o755, parents=True, exist_ok=True)
    downloads_resolved = downloads_path.resolve(strict=True)

    tz = opts["tz"] or detect_local_timezone()
    if interactive and not opts["tz"]:
        entered_tz = input(f"Timezone [{tz}]: ").strip()
        if entered_tz:
            tz = entered_tz
    tz = _validate_config_value("TZ", tz, code_dir=code_dir, state_dir=state_dir)

    wg_conf_str = opts["wg_conf"]
    if not wg_conf_str and interactive:
        wg_conf_str = input("Path to downloaded Proton WireGuard .conf file: ").strip()
    if not wg_conf_str:
        raise ValueError("--wg-conf PATH is required")
    wg_key, wg_meta = extract_wireguard_conf_info(Path(wg_conf_str).expanduser())

    vpn_mode = opts["mode"]
    if vpn_mode not in helpers.VPN_MODES:
        raise ValueError(f"unsupported VPN mode: {vpn_mode}")
    wg_warnings = helpers.preflight_wireguard_warnings(wg_meta, vpn_mode)
    for item in wg_warnings:
        prefix = "WARN" if item["severity"] == "warn" else "NOTE"
        print(f"{prefix}: {item['message']}", file=sys.stderr)
    tracker_mode = opts["tracker_mode"]
    if tracker_mode not in helpers.TRACKER_MODES:
        raise ValueError(f"unsupported tracker mode: {tracker_mode}")
    countries = opts["countries"] or DEFAULT_COUNTRIES
    country_list = [c.strip(" \t") for c in countries.split(",")]
    if not country_list or any(
        not c or not helpers.is_safe_country_name(c) for c in country_list
    ):
        raise ValueError("invalid SERVER_COUNTRIES list")

    state_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    assets_dir = helpers.stage_assets(code_dir, state_dir)
    helpers.validate_host_paths(
        downloads_resolved,
        code_dir=code_dir,
        state_dir=state_dir,
        auth_file=assets_dir / "gluetun/control-server-auth.toml",
    )
    _write_initial_env(
        code_dir,
        state_dir,
        downloads_resolved,
        tz,
        vpn_mode,
        ",".join(country_list),
        force=opts["force"],
        tracker_mode=tracker_mode,
    )
    _install_wireguard_key(state_dir, wg_key, force=opts["force"])

    qbt_password_set = False
    if opts["qbt_password_stdin"]:
        pw = sys.stdin.readline().rstrip("\r\n")
        set_qbt_password(code_dir, state_dir, pw, check_running=False)
        qbt_password_set = True
    elif not opts["skip_qbt_password"] and interactive:
        pw = getpass.getpass(
            "Set qBittorrent Web UI password for user 'admin' (leave blank to skip): "
        )
        if pw:
            pw2 = getpass.getpass("Confirm qBittorrent Web UI password: ")
            if pw != pw2:
                raise ValueError("passwords do not match")
            set_qbt_password(code_dir, state_dir, pw, check_running=False)
            qbt_password_set = True

    runtime_flags = (
        ["--runtime", "docker", "--context", context]
        if runtime == "docker"
        else ["--runtime", "podman", "--connection", connection]
    )
    dry_run_passed = False
    if not opts["skip_dry_run"]:
        env = os.environ.copy()
        env["CHECK_ONLY"] = "1"
        env["GLUETUN_STACK_PYTHON"] = python_exe
        if code_dir.resolve() != state_dir.resolve():
            env["GLUETUN_STACK_HOME"] = str(state_dir)
        result = subprocess.run(  # noqa: S603
            ["/bin/sh", str(code_dir / "start-stack.sh"), *runtime_flags],
            env=env,
            cwd=state_dir,
            capture_output=opts["as_json"],
            text=True,
            check=False,
        )
        if result.returncode != 0:
            if opts["as_json"]:
                sys.stderr.write(result.stderr or result.stdout)
            return result.returncode
        dry_run_passed = True

    start_cmd = f"gluetun-stack start {' '.join(runtime_flags)}"
    payload = {
        "schema_version": SCHEMA_VERSION,
        "state_dir": str(state_dir),
        "downloads_path": str(downloads_resolved),
        "tz": tz,
        "runtime": {
            "engine": runtime,
            "name": context if runtime == "docker" else connection,
        },
        "vpn_mode": vpn_mode,
        "tracker_mode": tracker_mode,
        "countries": country_list,
        "qbt_username": "admin",
        "qbt_password_set": qbt_password_set,
        "dry_run_passed": dry_run_passed,
        "next_command": start_cmd,
    }
    if opts["as_json"]:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(f"PASS: initialized gluetun-stack in {state_dir}")
        print(f"Downloads: {downloads_resolved}")
        if qbt_password_set:
            print("qBittorrent Web UI: http://127.0.0.1:8080 (username: admin)")
        print(f"Start the stack with: {start_cmd}")
        print(
            "Reminder: delete the downloaded Proton .conf file after first start."
        )
    return 0


# --------------------------------------------------------------------------
# Managed LaunchAgent (KeepAlive = false)
# --------------------------------------------------------------------------


def is_untrusted_code_location(code_dir: Path) -> bool:
    if code_dir.is_symlink():
        return True
    home = Path.home()
    candidates = [Path(os.path.normpath(str(code_dir)))]
    if code_dir.exists():
        try:
            info = os.lstat(code_dir)
        except OSError:
            return True
        if info.st_uid not in (0, os.getuid()) or (info.st_mode & 0o022) != 0:
            return True
        with suppress(OSError):
            candidates.append(code_dir.resolve())
    for candidate in candidates:
        cand_str = str(candidate)
        if cand_str.startswith("/Volumes/") or "/AppTranslocation/" in cand_str:
            return True
        if cand_str.startswith("/Users/") and (
            "/Downloads/" in cand_str or "/.Trash/" in cand_str
        ):
            return True
        for folder in ("Downloads", ".Trash"):
            untrusted_root = home / folder
            if candidate == untrusted_root or untrusted_root in candidate.parents:
                return True
    return False


def build_launchd_plist(
    code_dir: Path,
    state_dir: Path,
    python_exe: str,
    *,
    podman_compose_provider: str = "",
) -> dict[str, Any]:
    if is_untrusted_code_location(code_dir):
        raise ValueError(
            "cannot install LaunchAgent from an untrusted, writable, or "
            "translocated location; move the app to /Applications first"
        )
    env_vars: dict[str, str] = {
        "PATH": default_runtime_path(),
        "GLUETUN_STACK_PYTHON": python_exe,
    }
    if code_dir.resolve() != state_dir.resolve():
        env_vars["GLUETUN_STACK_HOME"] = str(state_dir)
    provider = podman_compose_provider or os.environ.get("PODMAN_COMPOSE_PROVIDER", "")
    if not provider and (state_dir / ".env").is_file():
        with suppress(OSError, ValueError):
            provider = (
                helpers.dotenv_value(state_dir / ".env", "PODMAN_COMPOSE_PROVIDER")
                or ""
            )
    if provider:
        env_vars["PODMAN_COMPOSE_PROVIDER"] = provider
    return {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": [
            python_exe,
            str(code_dir / "lib/monitor-files.py"),
            str(state_dir / ".monitor"),
            "run",
        ],
        "WorkingDirectory": str(state_dir),
        "EnvironmentVariables": env_vars,
        "RunAtLoad": True,
        "KeepAlive": False,
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/dev/null",
    }


def manage_launchd(
    code_dir: Path,
    state_dir: Path,
    python_exe: str,
    argv: list[str],
) -> int:
    action = ""
    plist_dir = Path.home() / "Library/LaunchAgents"
    load_agent = True
    as_json = False
    idx = 0
    while idx < len(argv):
        item = argv[idx]
        if item in ("-h", "--help"):
            print(
                "Usage: gluetun-stack launchd <install|uninstall|status> "
                "[--plist-dir DIR] [--no-load] [--json]"
            )
            return 0
        if item == "--no-load":
            load_agent = False
            idx += 1
            continue
        if item == "--json":
            as_json = True
            idx += 1
            continue
        if item == "--plist-dir":
            idx += 1
            if idx >= len(argv):
                raise ValueError("--plist-dir requires a directory")
            plist_dir = Path(argv[idx])
            idx += 1
            continue
        if item.startswith("-"):
            raise ValueError(f"unknown launchd option: {item}")
        if not action:
            action = item
            idx += 1
            continue
        raise ValueError(f"unexpected launchd argument: {item}")

    if action not in ("install", "uninstall", "status"):
        raise ValueError("launchd requires install, uninstall, or status")

    plist_path = plist_dir / f"{LAUNCHD_LABEL}.plist"
    domain = f"gui/{os.getuid()}"
    launchctl = shutil.which("launchctl")

    if action == "status":
        installed = plist_path.is_file()
        loaded = False
        if load_agent and installed and launchctl:
            res = subprocess.run(  # noqa: S603
                [launchctl, "print", f"{domain}/{LAUNCHD_LABEL}"],
                capture_output=True,
                text=True,
                check=False,
            )
            loaded = res.returncode == 0
        payload = {
            "schema_version": SCHEMA_VERSION,
            "label": LAUNCHD_LABEL,
            "plist_path": str(plist_path),
            "installed": installed,
            "loaded": loaded,
        }
        if as_json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            state_txt = "installed" if installed else "not installed"
            load_txt = ", loaded" if loaded else ""
            print(f"LaunchAgent {LAUNCHD_LABEL}: {state_txt}{load_txt} ({plist_path})")
        return 0

    if action == "uninstall":
        if load_agent and launchctl:
            subprocess.run(  # noqa: S603
                [launchctl, "bootout", f"{domain}/{LAUNCHD_LABEL}"],
                capture_output=True,
                text=True,
                check=False,
            )
        if plist_path.exists() or plist_path.is_symlink():
            plist_path.unlink()
        print(f"PASS: uninstalled LaunchAgent {LAUNCHD_LABEL}")
        return 0

    import plistlib

    plist_obj = build_launchd_plist(code_dir, state_dir, python_exe)
    plist_bytes = plistlib.dumps(plist_obj, fmt=plistlib.FMT_XML, sort_keys=True)
    plist_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    _atomic_write_private(plist_path, plist_bytes, mode=0o644)
    if load_agent and launchctl:
        subprocess.run(  # noqa: S603
            [launchctl, "bootout", f"{domain}/{LAUNCHD_LABEL}"],
            capture_output=True,
            text=True,
            check=False,
        )
        boot = subprocess.run(  # noqa: S603
            [launchctl, "bootstrap", domain, str(plist_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if boot.returncode != 0:
            detail = (boot.stderr or boot.stdout).strip()
            raise ValueError(
                f"launchctl bootstrap failed ({detail}); check System Settings -> "
                "General -> Login Items if background items are disabled"
            )
    print(f"PASS: installed LaunchAgent at {plist_path}")
    return 0


# --------------------------------------------------------------------------
# Migration from legacy single-directory git checkout
# --------------------------------------------------------------------------


def _copy_tree_safe(src: Path, dst: Path) -> None:
    if src.is_symlink():
        raise ValueError(f"refusing to migrate symbolic link: {src}")
    dst.mkdir(mode=0o700, parents=True, exist_ok=True)
    for entry in os.scandir(src):
        entry_path = Path(entry.path)
        info = os.lstat(entry_path)
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(f"refusing to migrate symbolic link: {entry_path}")
        target = dst / entry.name
        if stat.S_ISDIR(info.st_mode):
            _copy_tree_safe(entry_path, target)
            target.chmod(stat.S_IMODE(info.st_mode) & 0o755)
        elif stat.S_ISREG(info.st_mode):
            data = helpers.read_safe_bytes(entry_path, max_bytes=256 * 1024 * 1024)
            _atomic_write_private(target, data, mode=stat.S_IMODE(info.st_mode) & 0o600)


def migrate_checkout(
    old_dir: Path,
    code_dir: Path,
    state_dir: Path,
    *,
    force: bool = False,
) -> int:
    old_root = old_dir.resolve(strict=True)
    state_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    target_root = state_dir.resolve(strict=True)
    if old_root == target_root:
        raise ValueError("source and target state directories are identical")
    guard = helpers.lifecycle_guard(target_root, create=True)
    try:
        _acquire_lifecycle_flock(guard)
        try:
            return _migrate_checkout_locked(
                old_root, code_dir, target_root, force=force
            )
        finally:
            fcntl.flock(guard, fcntl.LOCK_UN)
    finally:
        os.close(guard)


def _migrate_checkout_locked(
    old_root: Path,
    code_dir: Path,
    target_root: Path,
    *,
    force: bool = False,
) -> int:
    if _probe_lifecycle_lock(old_root):
        raise ValueError(
            "a lifecycle operation is active in the source checkout; "
            "wait for it to finish"
        )
    _ensure_qbt_not_running(old_root, code_dir=code_dir)
    if not force and (
        (target_root / ".env").exists()
        or (target_root / "secrets/wireguard_private_key").exists()
    ):
        raise ValueError(
            f"target {target_root} already contains configuration "
            "(pass --force to overwrite)"
        )

    copied: list[str] = []
    for filename in (".env", ".runtime.json"):
        src_file = old_root / filename
        if src_file.is_symlink():
            raise ValueError(f"refusing to migrate symbolic link: {src_file}")
        if src_file.is_file():
            data = helpers.read_safe_bytes(src_file, max_bytes=1024 * 1024)
            _atomic_write_private(target_root / filename, data, mode=0o600)
            copied.append(filename)

    for secret_name in helpers.ALL_SECRET_FILES:
        old_secret = old_root / "secrets" / secret_name
        if old_secret.is_symlink():
            raise ValueError(f"refusing to migrate symbolic link: {old_secret}")
        if old_secret.is_file():
            secret_bytes = helpers.read_safe_bytes(old_secret, max_bytes=4096)
            secrets_dir = target_root / "secrets"
            secrets_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            secrets_dir.chmod(0o700)
            _atomic_write_private(secrets_dir / secret_name, secret_bytes, mode=0o600)
            copied.append(f"secrets/{secret_name}")

    for dirname in ("qbittorrent/config", "state", "geoip"):
        src_dir = old_root / dirname
        if src_dir.is_symlink():
            raise ValueError(f"refusing to migrate symbolic link: {src_dir}")
        if src_dir.is_dir():
            _copy_tree_safe(src_dir, target_root / dirname)
            copied.append(f"{dirname}/")

    if not copied:
        raise ValueError(f"no gluetun-stack state files found in {old_root}")
    helpers.stage_assets(code_dir, target_root)
    print(f"PASS: migrated {', '.join(copied)} to {target_root}")
    print(
        "Next: run `CHECK_ONLY=1 gluetun-stack start` to verify, and do not start "
        f"containers from {old_root} again."
    )
    return 0


# --------------------------------------------------------------------------
# Structured settings (`config`), country catalog (`countries`),
# WireGuard key replacement (`wireguard-key`), and runtime manager (`runtime`)
# --------------------------------------------------------------------------


def _validate_config_value(
    key: str, raw: str, *, code_dir: Path, state_dir: Path
) -> str:
    import zoneinfo

    spec = CONFIG_SPECS[key]
    kind = spec["kind"]
    if any(ch in raw for ch in ("\n", "\r", "\x00")):
        raise ValueError(f"{key} must not contain NUL or newline characters")
    if kind == "downloads_path":
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            raise ValueError("DOWNLOADS_PATH must be an absolute path")
        if not candidate.is_dir():
            raise ValueError(f"DOWNLOADS_PATH does not exist: {candidate}")
        resolved = candidate.resolve(strict=True)
        assets_dir = helpers.stage_assets(code_dir, state_dir)
        helpers.validate_host_paths(
            resolved,
            code_dir=code_dir,
            state_dir=state_dir,
            auth_file=assets_dir / "gluetun/control-server-auth.toml",
        )
        return str(resolved)
    if kind == "watch_path":
        val = raw.strip()
        if not val:
            return ""
        candidate = Path(val).expanduser()
        if not candidate.is_absolute():
            raise ValueError("TORRENT_WATCH_PATH must be an absolute path")
        if not candidate.is_dir():
            raise ValueError(f"TORRENT_WATCH_PATH does not exist: {candidate}")
        if not os.access(candidate, os.W_OK):
            raise ValueError(f"TORRENT_WATCH_PATH is not writable: {candidate}")
        resolved = candidate.resolve(strict=True)
        assets_dir = helpers.stage_assets(code_dir, state_dir)
        helpers.validate_host_paths(
            None,
            watch=resolved,
            code_dir=code_dir,
            state_dir=state_dir,
            auth_file=assets_dir / "gluetun/control-server-auth.toml",
            require_downloads=False,
        )
        return str(resolved)
    if kind == "tz":
        tz = raw.strip()
        if not tz or not re.fullmatch(r"[A-Za-z0-9_+./-]+", tz):
            raise ValueError(f"invalid timezone: {raw}")
        available = zoneinfo.available_timezones()
        if available and tz not in available:
            raise ValueError(f"unknown IANA timezone: {tz}")
        return tz
    if kind == "vpn_mode":
        if raw not in VPN_MODE_SWITCH_MAP:
            raise ValueError(f"unsupported VPN_MODE: {raw}")
        return raw
    if kind == "countries":
        parts = [c.strip(" \t") for c in raw.split(",")]
        if not parts or any(
            not c or not helpers.is_safe_country_name(c) for c in parts
        ):
            raise ValueError(
                "SERVER_COUNTRIES must be a comma-separated list of country names"
            )
        return ",".join(dict.fromkeys(parts))
    if kind == "cities":
        val = raw.strip()
        if not val or val.lower() in ("none", "all", "default"):
            return ""
        parts = [c.strip(" \t") for c in val.split(",")]
        if any(not c or not helpers.is_safe_city_name(c) for c in parts):
            raise ValueError(
                "SERVER_CITIES must be a comma-separated list of city names"
            )
        return ",".join(dict.fromkeys(parts))
    if kind == "hostnames":
        val = raw.strip()
        if not val or val.lower() in ("none", "all", "default"):
            return ""
        parts = [h.strip(" \t").lower() for h in val.split(",")]
        if any(not h or not helpers.is_safe_hostname(h) for h in parts):
            raise ValueError(
                "SERVER_HOSTNAMES must be a comma-separated list of valid hostnames"
            )
        return ",".join(dict.fromkeys(parts))
    if kind == "wireguard_mtu":
        val = raw.strip()
        if not val or val.lower() in ("none", "default", "auto"):
            return ""
        return str(helpers.parse_wireguard_mtu(val))
    if kind == "finder_tag":
        val = raw.strip()
        if not val or val.lower() == "none":
            return ""
        return hooks.parse_finder_tag(val)
    if kind == "webhook_format":
        return hooks.parse_webhook_format(raw)
    if kind == "completion_timeout":
        return str(hooks.parse_completion_timeout(raw))
    if kind == "https_url":
        val = raw.strip()
        if not val:
            return ""
        if not val.startswith("https://") or len(val) <= len("https://"):
            raise ValueError(f"{key} must start with https://")
        if any(ch.isspace() or ch in ("$", "'", '"', "\\") for ch in val):
            raise ValueError(f"{key} contains unsupported characters")
        if not helpers.is_safe_https_echo_url(val):
            raise ValueError(
                f"{key} must be an https:// URL pointing to a public host"
            )
        return val
    if kind == "port":
        if not re.fullmatch(r"[1-9][0-9]{0,4}", raw) or int(raw) > 65535:
            raise ValueError(f"{key} must be an integer from 1 to 65535")
        if int(raw) in helpers.RESERVED_INTERNAL_PORTS:
            raise ValueError(
                f"{key} must not use reserved internal ports (8000, 8080, 8889)"
            )
        return raw
    if kind == "proxy_port":
        return str(helpers.parse_proxy_port(raw.strip()))
    if kind == "stack_profile":
        val = raw.strip()
        if val not in helpers.STACK_PROFILES:
            raise ValueError("STACK_PROFILE must be 'full' or 'vpn-only'")
        return val
    if kind == "tracker_mode":
        val = raw.strip()
        if val not in helpers.TRACKER_MODES:
            raise ValueError("TRACKER_MODE must be 'public' or 'private'")
        return val
    if kind == "bool_flag":
        val = raw.strip().lower()
        if val in ("1", "on", "true", "yes"):
            return "1"
        if val in ("0", "off", "false", "no"):
            return "0"
        raise ValueError(f"{key} must be 0/off or 1/on")
    if kind == "pos_int":
        if not re.fullmatch(r"[1-9][0-9]*", raw):
            raise ValueError(f"{key} must be a positive integer")
        return raw
    if kind == "non_neg_int":
        if not re.fullmatch(r"0|[1-9][0-9]*", raw):
            raise ValueError(f"{key} must be a non-negative integer")
        return raw
    if kind == "exec_path":
        val = raw.strip()
        if not val:
            return ""
        p = Path(val).expanduser()
        if not p.is_absolute() or not p.is_file() or not os.access(p, os.X_OK):
            raise ValueError(f"{key} must be an absolute path to an executable")
        return str(p)
    if kind == "literal":
        val = raw.strip()
        if "'" in val:
            raise ValueError(f"{key} must not contain single quotes")
        return val
    if kind == "socks5_port":
        return str(helpers.parse_socks5_port(raw.strip()))
    if kind == "dns_resolvers":
        return helpers.parse_dns_resolvers(raw)
    if kind == "dns_block_toggle":
        low = raw.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return "on"
        if low in ("0", "false", "no", "off"):
            return "off"
        raise ValueError(f"{key} must be on or off")
    raise ValueError(f"unsupported config kind: {kind}")


def _format_dotenv_line(key: str, value: str) -> str:
    return format_dotenv_assignment(key, value)


def _update_dotenv_keys(
    env_path: Path, updates: dict[str, str], removals: set[str]
) -> None:
    update_dotenv_atomically(env_path, updates=updates, removals=removals)


def _geoip_status(state_dir: Path, max_age_days: int) -> dict[str, Any]:
    db_path = state_dir / "geoip/dbip-city-lite.mmdb"
    if not db_path.is_file():
        return {"exists": False, "age_days": None, "fresh": False}
    try:
        age_seconds = max(0.0, datetime.now(UTC).timestamp() - db_path.stat().st_mtime)
        age_days = int(age_seconds // 86400)
        fresh = helpers.geoip_is_fresh(db_path, max_age_days)
    except (OSError, ValueError):
        return {"exists": True, "age_days": None, "fresh": False}
    return {"exists": True, "age_days": age_days, "fresh": fresh}


def get_config_snapshot(state_dir: Path) -> dict[str, Any]:
    env_path = state_dir / ".env"
    dotenv_raw: dict[str, str] = {}
    if env_path.is_file():
        with suppress(OSError, ValueError):
            dotenv_raw = parse_dotenv_raw(env_path)
    settings: dict[str, dict[str, Any]] = {}
    for key, spec in CONFIG_SPECS.items():
        raw_val: str | None = None
        if dotenv_raw:
            with suppress(ValueError):
                raw_val = dotenv_lookup(dotenv_raw, key)
        if raw_val is not None and raw_val != "":
            effective = raw_val
            source = "env"
        else:
            effective = spec["default"]
            source = "default"
        settings[key] = {
            "value": effective,
            "default": spec["default"],
            "source": source,
            "requires_stop": spec["requires_stop"],
            "requires_restart": spec["requires_restart"],
        }
    max_age_str = settings["GEOIP_DB_MAX_AGE_DAYS"]["value"]
    max_age = int(max_age_str) if max_age_str.isdigit() else 35
    return {
        "schema_version": SCHEMA_VERSION,
        "state_dir": str(state_dir),
        "local_tz": detect_local_timezone(),
        "geoip": _geoip_status(state_dir, max_age),
        "settings": settings,
    }


def _check_countries_against_catalog(
    state_dir: Path, mode: str, countries_csv: str
) -> list[str]:
    catalog_path = helpers.resolve_proton_catalog_path(
        state_dir / "state/servers.json"
    )
    if not catalog_path.is_file():
        return []
    try:
        offered = set(helpers.countries_from_catalog(catalog_path, mode))
    except helpers.CatalogError:
        return []
    selected = helpers.split_countries(countries_csv)
    missing = [c for c in selected if c not in offered]
    if len(missing) == len(selected):
        raise ValueError(
            f"none of the selected countries offers a {mode} server: "
            f"{', '.join(selected)}"
        )
    if missing:
        return [
            f"{len(missing)} selected countries are not offered in {mode} mode: "
            f"{', '.join(missing)}"
        ]
    return []


def manage_config(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(format_config_usage())
        return 0
    subcmd, rest = argv[0], argv[1:]
    as_json = "--json" in rest
    rest = [item for item in rest if item != "--json"]

    if subcmd == "get":
        if rest:
            raise ValueError(f"unexpected arguments for config get: {' '.join(rest)}")
        snap = get_config_snapshot(state_dir)
        if as_json:
            print(json.dumps(snap, indent=2, sort_keys=True))
        else:
            for key, info in snap["settings"].items():
                print(f"{key}={info['value']} ({info['source']})")
        return 0

    if subcmd not in ("set", "reset"):
        raise ValueError(f"unknown config subcommand: {subcmd}")

    state_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    guard = helpers.lifecycle_guard(state_dir, create=True)
    try:
        _acquire_lifecycle_flock(guard)
        try:
            return _apply_config_mutation(
                code_dir, state_dir, subcmd, rest, as_json=as_json
            )
        finally:
            fcntl.flock(guard, fcntl.LOCK_UN)
    finally:
        os.close(guard)


def _tracker_mode_transition_warnings(
    previous_mode: str,
    target_mode: str,
    *,
    loaded_torrents_count: int | None = None,
) -> list[str]:
    warnings: list[str] = []
    if target_mode == "private":
        warnings.append(
            "Switched qBittorrent to private-tracker mode: disabled trackers-sync, "
            "DHT, PeX, LSD, auto-trackers, and Anonymous Mode; cleared saved "
            "additional trackers; allowed encrypted or plaintext peers (0 or 1)."
        )
    else:
        warnings.append(
            "Switched qBittorrent to public-tracker mode: re-enabled trackers-sync, "
            "DHT, PeX, Anonymous Mode, and required peer encryption (1)."
        )
    if loaded_torrents_count is not None and loaded_torrents_count > 0:
        if target_mode == "public" and previous_mode == "private":
            warnings.append(
                f"{loaded_torrents_count} torrent(s) are currently loaded. "
                "Global DHT, PeX, and public tracker sync will turn back on while "
                "existing private torrents may remain loaded."
            )
        else:
            warnings.append(
                f"{loaded_torrents_count} torrent(s) are currently loaded. "
                "Existing torrents keep their saved trackers in .fastresume; "
                "newly added torrents will not receive public trackers."
            )
    elif target_mode == "public" and previous_mode == "private":
        warnings.append(
            "Existing torrents keep their saved trackers; global DHT, PeX, "
            "and public tracker sync will turn back on on next start."
        )
    else:
        warnings.append(
            "Existing torrents keep their saved trackers in .fastresume; "
            "only newly added torrents are guaranteed free of injected trackers."
        )
    return warnings


def _apply_config_mutation(
    code_dir: Path,
    state_dir: Path,
    subcmd: str,
    rest: list[str],
    *,
    as_json: bool,
) -> int:
    env_path = state_dir / ".env"
    current = get_config_snapshot(state_dir)["settings"]
    updates: dict[str, str] = {}
    removals: set[str] = set()
    warnings: list[str] = []

    webhook_url_action: str | None = None
    webhook_url_value: str | None = None
    if subcmd == "reset":
        if not rest:
            raise ValueError("config reset requires at least one KEY")
        for key in rest:
            if key not in CONFIG_SPECS:
                raise ValueError(f"setting is not configurable: {key}")
            if key == "DOWNLOADS_PATH":
                raise ValueError("DOWNLOADS_PATH cannot be reset to empty")
            if CONFIG_SPECS[key]["requires_stop"]:
                try:
                    _ensure_qbt_not_running(state_dir, code_dir=code_dir)
                except ValueError:
                    if key == "TRACKER_MODE":
                        raise ValueError(
                            "stack is running; use 'gluetun-stack reconnect "
                            "--tracker-mode public' to reset safely "
                            "or stop the stack first"
                        ) from None
                    raise
            if key == "VPN_MODE":
                updates["VPN_MODE"] = "port-forwarding"
            elif key == "SERVER_COUNTRIES":
                mode_now = updates.get("VPN_MODE") or current["VPN_MODE"]["value"]
                catalog_path = helpers.resolve_proton_catalog_path(
                    state_dir / "state/servers.json"
                )
                defaults_fallback = (
                    ranking.SECURE_CORE_DEFAULT_COUNTRIES
                    if mode_now == "secure-core"
                    else ranking.DEFAULT_COUNTRIES
                )
                if catalog_path.is_file():
                    try:
                        offered = set(
                            helpers.countries_from_catalog(catalog_path, mode_now)
                        )
                        compat = [
                            c for c in ranking.DEFAULT_COUNTRIES if c in offered
                        ]
                        updates["SERVER_COUNTRIES"] = ",".join(
                            compat or list(defaults_fallback)
                        )
                    except (OSError, ValueError, helpers.CatalogError):
                        updates["SERVER_COUNTRIES"] = ",".join(defaults_fallback)
                else:
                    updates["SERVER_COUNTRIES"] = ",".join(defaults_fallback)
            else:
                removals.add(key)
    else:
        idx = 0
        while idx < len(rest):
            item = rest[idx]
            if item == "--complete-webhook-url-stdin":
                raw_url = sys.stdin.readline().rstrip("\r\n")
                webhook_url_value = hooks.validate_webhook_url(raw_url)
                webhook_url_action = "set"
                idx += 1
                continue
            if item == "--clear-complete-webhook-url":
                webhook_url_action = "clear"
                webhook_url_value = None
                idx += 1
                continue
            flag, sep, val = item.partition("=")
            if flag not in CONFIG_FLAG_MAP:
                raise ValueError(f"unknown config option: {flag}")
            if not sep:
                idx += 1
                if idx >= len(rest):
                    raise ValueError(f"{flag} requires a value")
                val = rest[idx]
            key = CONFIG_FLAG_MAP[flag]
            if CONFIG_SPECS[key]["requires_stop"]:
                try:
                    _ensure_qbt_not_running(state_dir, code_dir=code_dir)
                except ValueError:
                    if key == "TRACKER_MODE":
                        raise ValueError(
                            f"stack is running; use 'gluetun-stack reconnect "
                            f"--tracker-mode {val}' to switch safely "
                            "or stop the stack first"
                        ) from None
                    raise
            if key == "TORRENT_COMPLETE_COMMAND" and val.strip().lower() == "none":
                validated = ""
            else:
                validated = _validate_config_value(
                    key, val, code_dir=code_dir, state_dir=state_dir
                )
            if validated == "" and key not in (
                "VPN_MODE",
                "SERVER_COUNTRIES",
                "DOWNLOADS_PATH",
            ):
                removals.add(key)
                updates.pop(key, None)
            else:
                updates[key] = validated
                removals.discard(key)
            idx += 1
        if not updates and not removals and webhook_url_action is None:
            raise ValueError("config set requires at least one option")

    effective_profile = (
        "full"
        if "STACK_PROFILE" in removals
        else (updates.get("STACK_PROFILE") or current["STACK_PROFILE"]["value"])
    )
    explicit_proxy = (
        "0" if "VPN_PROXY_ENABLED" in removals else updates.get("VPN_PROXY_ENABLED")
    )
    effective_proxy = (
        explicit_proxy
        if explicit_proxy is not None
        else current["VPN_PROXY_ENABLED"]["value"]
    )
    effective_proxy_port = (
        str(helpers.DEFAULT_VPN_PROXY_PORT)
        if "VPN_PROXY_PORT" in removals
        else (updates.get("VPN_PROXY_PORT") or current["VPN_PROXY_PORT"]["value"])
    )
    explicit_socks5 = (
        "0" if "VPN_SOCKS5_ENABLED" in removals else updates.get("VPN_SOCKS5_ENABLED")
    )
    effective_socks5 = (
        explicit_socks5
        if explicit_socks5 is not None
        else current["VPN_SOCKS5_ENABLED"]["value"]
    )
    effective_socks5_port = (
        str(helpers.DEFAULT_VPN_SOCKS5_PORT)
        if "VPN_SOCKS5_PORT" in removals
        else (updates.get("VPN_SOCKS5_PORT") or current["VPN_SOCKS5_PORT"]["value"])
    )
    effective_qbt_port = (
        CONFIG_SPECS["QBT_UNFORWARDED_PORT"]["default"]
        if "QBT_UNFORWARDED_PORT" in removals
        else (
            updates.get("QBT_UNFORWARDED_PORT")
            or current["QBT_UNFORWARDED_PORT"]["value"]
        )
    )
    effective_mode = updates.get("VPN_MODE") or current["VPN_MODE"]["value"]

    if effective_profile == "vpn-only":
        if explicit_proxy == "0":
            raise ValueError("STACK_PROFILE=vpn-only requires VPN_PROXY_ENABLED=1")
        if effective_proxy != "1":
            updates["VPN_PROXY_ENABLED"] = "1"
            removals.discard("VPN_PROXY_ENABLED")
            effective_proxy = "1"
        if "VPN_MODE" in updates and updates["VPN_MODE"] == "port-forwarding":
            raise ValueError(
                "VPN_MODE=port-forwarding is unsupported in STACK_PROFILE=vpn-only; "
                "use port-forwarding-off or secure-core"
            )
        if effective_mode == "port-forwarding":
            updates["VPN_MODE"] = "port-forwarding-off"
            effective_mode = "port-forwarding-off"
            warnings.append(
                "switched VPN_MODE to port-forwarding-off "
                "(port forwarding is unused in vpn-only profile)"
            )
    if effective_socks5 == "1" and effective_proxy != "1":
        if explicit_proxy == "0":
            raise ValueError("VPN_SOCKS5_ENABLED=1 requires VPN_PROXY_ENABLED=1")
        updates["VPN_PROXY_ENABLED"] = "1"
        removals.discard("VPN_PROXY_ENABLED")
        effective_proxy = "1"
        warnings.append(
            "enabled VPN_PROXY_ENABLED=1 (required by VPN_SOCKS5_ENABLED=1)"
        )
    if (
        effective_proxy == "1"
        and effective_socks5 == "1"
        and effective_socks5_port == effective_proxy_port
    ):
        raise ValueError(
            f"VPN_SOCKS5_PORT ({effective_socks5_port}) must not collide with "
            f"VPN_PROXY_PORT ({effective_proxy_port})"
        )
    if (
        effective_proxy == "1"
        and effective_profile == "full"
        and effective_proxy_port == effective_qbt_port
    ):
        raise ValueError(
            f"VPN_PROXY_PORT ({effective_proxy_port}) must not collide with "
            "QBT_UNFORWARDED_PORT"
        )
    if (
        effective_proxy == "1"
        and effective_socks5 == "1"
        and effective_profile == "full"
        and effective_socks5_port == effective_qbt_port
    ):
        raise ValueError(
            f"VPN_SOCKS5_PORT ({effective_socks5_port}) must not collide with "
            "QBT_UNFORWARDED_PORT"
        )

    effective_downloads = (
        updates.get("DOWNLOADS_PATH") or current["DOWNLOADS_PATH"]["value"]
    )
    effective_watch = (
        ""
        if "TORRENT_WATCH_PATH" in removals
        else (
            updates.get("TORRENT_WATCH_PATH")
            if "TORRENT_WATCH_PATH" in updates
            else current["TORRENT_WATCH_PATH"]["value"]
        )
    )
    if effective_downloads and effective_watch:
        dl_candidate = Path(effective_downloads).expanduser()
        watch_candidate = Path(effective_watch).expanduser()
        if dl_candidate.is_dir() and watch_candidate.is_dir():
            assets_dir = helpers.stage_assets(code_dir, state_dir)
            helpers.validate_host_paths(
                dl_candidate,
                watch=watch_candidate,
                code_dir=code_dir,
                state_dir=state_dir,
                auth_file=assets_dir / "gluetun/control-server-auth.toml",
            )

    managed_changed = "VPN_MODE" in updates or "SERVER_COUNTRIES" in updates
    effective_countries = (
        updates.get("SERVER_COUNTRIES") or current["SERVER_COUNTRIES"]["value"]
    )
    if managed_changed:
        warnings.extend(
            _check_countries_against_catalog(
                state_dir, effective_mode, effective_countries
            )
        )

    if effective_proxy == "1":
        helpers.ensure_proxy_secrets(state_dir)

    tracker_mode_touched = "TRACKER_MODE" in updates or "TRACKER_MODE" in removals
    previous_tracker_mode = current["TRACKER_MODE"]["value"] or "public"
    effective_tracker_mode = (
        "public"
        if "TRACKER_MODE" in removals
        else (updates.get("TRACKER_MODE") or previous_tracker_mode)
    )

    non_managed_updates = {
        k: v for k, v in updates.items() if k not in ("VPN_MODE", "SERVER_COUNTRIES")
    }
    managed_block: dict[str, str] | None = None
    if managed_changed:
        pf, pf_only, sc_only = VPN_MODE_SWITCH_MAP[effective_mode]
        managed_block = {
            "VPN_MODE": effective_mode,
            "VPN_PORT_FORWARDING": pf,
            "PORT_FORWARD_ONLY": pf_only,
            "SECURE_CORE_ONLY": sc_only,
            "SERVER_COUNTRIES": effective_countries,
        }

    if tracker_mode_touched:
        helpers.qbt_sync_tracker_mode(
            state_dir / QBT_CONFIG_ROOT, effective_tracker_mode
        )
        if effective_tracker_mode != previous_tracker_mode:
            warnings.extend(
                _tracker_mode_transition_warnings(
                    previous_tracker_mode, effective_tracker_mode
                )
            )

    if non_managed_updates or removals or managed_block:
        update_dotenv_atomically(
            env_path,
            updates=non_managed_updates,
            removals=removals,
            managed=managed_block,
        )

    if webhook_url_action == "set" and webhook_url_value is not None:
        hooks.write_webhook_url_secret(state_dir, webhook_url_value)
    elif webhook_url_action == "clear":
        hooks.clear_webhook_url_secret(state_dir)

    touched = sorted(set(updates) | removals)
    if webhook_url_action is not None:
        touched.append("COMPLETION_WEBHOOK_URL")
    requires_restart = any(
        CONFIG_SPECS[k]["requires_restart"] for k in touched if k in CONFIG_SPECS
    )
    result = {
        "schema_version": SCHEMA_VERSION,
        "updated": touched,
        "requires_restart": requires_restart,
        "warnings": warnings,
    }
    if as_json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(f"PASS: updated {', '.join(touched)}")
        for w in warnings:
            print(f"WARN: {w}", file=sys.stderr)
        if requires_restart:
            print("Note: restart the stack to apply these changes.")
    return 0


def build_countries_response(
    state_dir: Path, mode: str | None = None
) -> dict[str, Any]:
    snap = get_config_snapshot(state_dir)["settings"]
    effective_mode = mode or snap["VPN_MODE"]["value"] or "port-forwarding"
    if effective_mode not in VPN_MODE_SWITCH_MAP:
        raise ValueError(f"unsupported VPN mode: {effective_mode}")
    selected = helpers.split_countries(snap["SERVER_COUNTRIES"]["value"])
    selected_set = set(selected)

    catalog_path = helpers.resolve_proton_catalog_path(
        state_dir / "state/servers.json"
    )
    catalog_available = False
    catalog_timestamp: int | None = None
    counts: dict[str, int] = {}
    cities_by_country: dict[str, list[dict[str, Any]]] = {}

    if catalog_path.is_file():
        try:
            catalog_timestamp, servers = helpers.load_proton_catalog(catalog_path)
            offered = helpers.countries_from_servers(
                servers, effective_mode, catalog_label=str(catalog_path)
            )
            cities_by_country = helpers.cities_by_country_from_servers(
                servers, effective_mode
            )
            for srv in servers:
                if isinstance(srv, dict) and helpers.is_compatible(srv, effective_mode):
                    cname = srv.get("country")
                    if isinstance(cname, str) and cname:
                        counts[cname] = counts.get(cname, 0) + 1
            catalog_available = True
        except (OSError, ValueError, helpers.CatalogError):
            offered = []
    else:
        offered = []

    if catalog_available:
        offered_set = set(offered)
        selectable = [
            c for c in offered if c not in ranking.SMART_ROUTING_ONLY_COUNTRIES
        ]
        selectable_set = set(selectable)
        defaults = [c for c in ranking.DEFAULT_COUNTRIES if c in selectable_set]
        smart_routing_selected = [
            c
            for c in selected
            if c in offered_set and c in ranking.SMART_ROUTING_ONLY_COUNTRIES
        ]
        incompatible_selected = [c for c in selected if c not in selectable_set]
        names_list = selectable
    else:
        base_defaults = (
            ranking.SECURE_CORE_DEFAULT_COUNTRIES
            if effective_mode == "secure-core"
            else ranking.DEFAULT_COUNTRIES
        )
        defaults = list(base_defaults)
        offered_set = set(defaults)
        smart_routing_selected = []
        incompatible_selected = [c for c in selected if c not in offered_set]
        names_list = defaults

    entries: list[dict[str, Any]] = []
    for name in names_list:
        info = ranking.RANKING_BY_COUNTRY.get(name)
        routing, smart_routing_via = ranking.routing_info(name)
        entries.append(
            {
                "name": name,
                "compatible": True,
                "selected": name in selected_set,
                "recommended": name in ranking.DEFAULT_COUNTRY_SET,
                "server_count": counts.get(name) if catalog_available else None,
                "privacy_rank": info.rank if info else None,
                "privacy_score": info.score if info else None,
                "privacy_tier": info.tier if info else None,
                "intelligence_sharing": info.intelligence_sharing if info else None,
                "routing": routing,
                "smart_routing_via": smart_routing_via,
                "cities": cities_by_country.get(name, []) if catalog_available else [],
            }
        )
    entries.sort(
        key=lambda e: (
            0 if e["selected"] else 1,
            0 if e["recommended"] else 1,
            e["privacy_rank"] if e["privacy_rank"] is not None else 9999,
            e["name"],
        )
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": effective_mode,
        "catalog_available": catalog_available,
        "catalog_timestamp": catalog_timestamp,
        "selected": selected,
        "incompatible_selected": incompatible_selected,
        "smart_routing_selected": smart_routing_selected,
        "defaults": defaults,
        "countries": entries,
    }


def manage_countries(state_dir: Path, argv: list[str]) -> int:
    mode: str | None = None
    as_json = False
    idx = 0
    while idx < len(argv):
        item = argv[idx]
        if item in ("-h", "--help"):
            print(
                "Usage: gluetun-stack countries "
                "[--mode port-forwarding|secure-core|port-forwarding-off] [--json]"
            )
            return 0
        if item == "--json":
            as_json = True
            idx += 1
            continue
        if item == "--mode":
            idx += 1
            if idx >= len(argv):
                raise ValueError("--mode requires a value")
            mode = argv[idx]
            idx += 1
            continue
        if item.startswith("--mode="):
            mode = item.split("=", 1)[1]
            idx += 1
            continue
        raise ValueError(f"unknown countries option: {item}")

    payload = build_countries_response(state_dir, mode=mode)
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        src = "live catalog" if payload["catalog_available"] else "built-in defaults"
        count = len(payload["countries"])
        print(f"Mode: {payload['mode']} ({count} countries from {src})")
        print(f"Selected: {', '.join(payload['selected'])}")
        if payload["incompatible_selected"]:
            print(
                f"Incompatible with {payload['mode']}: "
                f"{', '.join(payload['incompatible_selected'])}"
            )
    return 0


def manage_wireguard_key(
    state_dir: Path, argv: list[str], *, code_dir: Path | None = None
) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(
            "Usage: gluetun-stack wireguard-key "
            "<status | inspect --wg-conf PATH [--vpn-mode MODE] | "
            "--wg-conf PATH [--force]> [--json]"
        )
        return 0
    as_json = "--json" in argv
    clean = [item for item in argv if item != "--json"]
    key_path = state_dir / "secrets/wireguard_private_key"
    if clean == ["status"]:
        installed = key_path.is_file() and not key_path.is_symlink()
        mode_ok = False
        if installed:
            with suppress(OSError):
                key_stat = key_path.lstat()
                dir_stat = key_path.parent.lstat()
                mode_ok = (
                    stat.S_ISREG(key_stat.st_mode)
                    and key_stat.st_uid == os.getuid()
                    and key_stat.st_nlink == 1
                    and stat.S_IMODE(key_stat.st_mode) == 0o600
                    and dir_stat.st_uid == os.getuid()
                    and stat.S_IMODE(dir_stat.st_mode) == 0o700
                )
        payload = {
            "schema_version": SCHEMA_VERSION,
            "installed": installed,
            "path": str(key_path),
            "permissions_ok": mode_ok,
        }
        if as_json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(
                f"WireGuard key: {'installed' if installed else 'missing'} ({key_path})"
            )
        return 0

    inspect_only = False
    if clean and clean[0] == "inspect":
        inspect_only = True
        clean = clean[1:]

    wg_conf = ""
    force = False
    vpn_mode_opt: str | None = None
    idx = 0
    while idx < len(clean):
        item = clean[idx]
        if item == "--force" and not inspect_only:
            force = True
            idx += 1
            continue
        if item == "--wg-conf":
            idx += 1
            if idx >= len(clean):
                raise ValueError("--wg-conf requires a file path")
            wg_conf = clean[idx]
            idx += 1
            continue
        if item.startswith("--wg-conf="):
            wg_conf = item.split("=", 1)[1]
            idx += 1
            continue
        if item == "--vpn-mode":
            idx += 1
            if idx >= len(clean):
                raise ValueError("--vpn-mode requires a value")
            vpn_mode_opt = clean[idx]
            idx += 1
            continue
        if item.startswith("--vpn-mode="):
            vpn_mode_opt = item.split("=", 1)[1]
            idx += 1
            continue
        raise ValueError(f"unknown wireguard-key option: {item}")
    if not wg_conf:
        raise ValueError("--wg-conf PATH is required")

    target_mode = vpn_mode_opt
    if target_mode is None:
        env_file = state_dir / ".env"
        if env_file.is_file():
            with suppress(OSError, ValueError):
                target_mode = helpers.dotenv_value(env_file, "VPN_MODE")
    if not target_mode:
        target_mode = "port-forwarding"
    if target_mode not in helpers.VPN_MODES:
        raise ValueError(f"unsupported VPN mode: {target_mode}")

    wg_key, metadata = extract_wireguard_conf_info(Path(wg_conf).expanduser())
    warnings = helpers.preflight_wireguard_warnings(metadata, target_mode)

    if inspect_only:
        report = {
            "schema_version": SCHEMA_VERSION,
            "valid_private_key": True,
            "vpn_mode": target_mode,
            "metadata": metadata,
            "warnings": warnings,
        }
        if as_json:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            print(
                f"PASS: WireGuard .conf contains a valid private key "
                f"(mode: {target_mode})"
            )
            nat_str = (
                "on"
                if metadata["nat_pmp"] is True
                else ("off" if metadata["nat_pmp"] is False else "unknown")
            )
            print(f"Proton NAT-PMP (Port Forwarding): {nat_str}")
            for w in warnings:
                prefix = "WARN" if w["severity"] == "warn" else "NOTE"
                print(f"{prefix}: {w['message']}")
        return 0

    effective_code_dir = (
        code_dir if code_dir is not None else Path(__file__).resolve().parents[1]
    )
    state_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    guard = helpers.lifecycle_guard(state_dir, create=True)
    try:
        _acquire_lifecycle_flock(guard)
        try:
            _ensure_qbt_not_running(state_dir, code_dir=effective_code_dir)
            installed_path = _install_wireguard_key(state_dir, wg_key, force=force)
        finally:
            fcntl.flock(guard, fcntl.LOCK_UN)
    finally:
        os.close(guard)

    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "installed": True,
                    "path": str(installed_path),
                    "vpn_mode": target_mode,
                    "metadata": metadata,
                    "warnings": warnings,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(f"PASS: installed WireGuard private key at {installed_path}")
        for w in warnings:
            prefix = "WARN" if w["severity"] == "warn" else "NOTE"
            print(f"{prefix}: {w['message']}", file=sys.stderr)
        print(
            "Reminder: delete the downloaded Proton .conf after verifying startup."
        )
    return 0


def _discover_local_runtimes(state_dir: Path) -> dict[str, Any]:
    saved = (
        helpers.runtime_load(state_dir / ".runtime.json")
        if state_dir.is_dir()
        else None
    )
    clean_env = helpers._clean_routing_env()
    seen: set[tuple[str, str]] = set()
    candidates: list[tuple[str, str, str, bool, str]] = []

    def _queue_candidate(
        engine: str,
        name: str,
        label: str,
        *,
        installed: bool,
        endpoint: str = "",
    ) -> None:
        if (engine, name) in seen:
            return
        seen.add((engine, name))
        candidates.append((engine, name, label, installed, endpoint))

    def _probe_candidate(
        spec: tuple[str, str, str, bool, str],
    ) -> dict[str, Any]:
        engine, name, label, installed, endpoint = spec
        resolved_ep = endpoint
        if installed and not resolved_ep:
            st, ep, _ = helpers._resolve_live_endpoint(
                engine, name, stderr=subprocess.DEVNULL
            )
            if st == 0:
                resolved_ep = ep
        running = False
        if installed and resolved_ep:
            cmd = (
                ["docker", "--context", name, "info", "--format", "{{.OSType}}"]
                if engine == "docker"
                else [
                    "podman",
                    "--connection",
                    name,
                    "info",
                    "--format",
                    "{{.Host.Security.Rootless}}",
                ]
            )
            try:
                rc, info_raw = helpers._run_bounded(
                    cmd,
                    4.0,
                    65536,
                    env=clean_env,
                    stderr=subprocess.DEVNULL,
                )
                expected_info = "linux" if engine == "docker" else "true"
                running = (
                    rc == 0
                    and info_raw.decode("utf-8", errors="replace").strip()
                    == expected_info
                )
            except (OSError, ValueError, helpers._CommandTimeout):
                running = False
        return {
            "engine": engine,
            "name": name,
            "label": label,
            "endpoint": resolved_ep or None,
            "installed": installed,
            "running": running,
            "saved": (
                saved is not None
                and saved["engine"] == engine
                and saved["name"] == name
            ),
        }

    docker_bin = shutil.which("docker")
    docker_app = Path("/Applications/Docker.app").exists()
    if docker_bin:
        try:
            rc, raw = helpers._run_bounded(
                ["docker", "context", "ls", "--format", "json"],
                5.0,
                262144,
                env=clean_env,
            )
        except (OSError, ValueError, helpers._CommandTimeout):
            rc, raw = 1, b""
        if rc == 0:
            decoded = raw.decode("utf-8", errors="replace").strip()
            contexts: list[dict[str, Any]] = []
            if decoded.startswith("["):
                with suppress(ValueError):
                    parsed = json.loads(decoded)
                    if isinstance(parsed, list):
                        contexts = [c for c in parsed if isinstance(c, dict)]
            else:
                for line in decoded.splitlines():
                    if not line.strip():
                        continue
                    with suppress(ValueError):
                        obj = json.loads(line)
                        if isinstance(obj, dict):
                            contexts.append(obj)
            for ctx in contexts:
                cname = ctx.get("Name")
                ep = ctx.get("DockerEndpoint") or ""
                if not isinstance(cname, str) or not cname:
                    continue
                if isinstance(ep, str) and ep:
                    try:
                        ep = helpers.runtime_record("docker", cname, ep)["endpoint"]
                    except ValueError:
                        continue
                if cname == "desktop-linux":
                    label = "Docker Desktop"
                elif cname == "colima":
                    label = "Colima (Docker)"
                else:
                    label = f"Docker ({cname})"
                _queue_candidate("docker", cname, label, installed=True, endpoint=ep)
        if docker_app and ("docker", "desktop-linux") not in seen:
            _queue_candidate(
                "docker", "desktop-linux", "Docker Desktop", installed=True
            )
        if shutil.which("colima") and ("docker", "colima") not in seen:
            _queue_candidate("docker", "colima", "Colima (Docker)", installed=True)
    elif docker_app:
        _queue_candidate("docker", "desktop-linux", "Docker Desktop", installed=True)

    if shutil.which("podman"):
        try:
            rc, raw = helpers._run_bounded(
                ["podman", "system", "connection", "list", "--format", "json"],
                5.0,
                262144,
                env=clean_env,
            )
        except (OSError, ValueError, helpers._CommandTimeout):
            rc, raw = 1, b""
        if rc == 0:
            with suppress(ValueError):
                conns = json.loads(raw.decode("utf-8", errors="replace"))
                if isinstance(conns, list):
                    for conn in conns:
                        if not isinstance(conn, dict):
                            continue
                        cname = conn.get("Name")
                        uri = conn.get("URI") or ""
                        if not isinstance(cname, str) or not cname:
                            continue
                        if isinstance(uri, str) and uri:
                            try:
                                ep = helpers.runtime_record("podman", cname, uri)[
                                    "endpoint"
                                ]
                            except ValueError:
                                continue
                        else:
                            ep = ""
                        label = (
                            "Rootless Podman"
                            if cname == "podman-machine-default"
                            else f"Podman ({cname})"
                        )
                        _queue_candidate(
                            "podman", cname, label, installed=True, endpoint=ep
                        )
        if ("podman", "podman-machine-default") not in seen:
            _queue_candidate(
                "podman", "podman-machine-default", "Rootless Podman", installed=True
            )

    if len(candidates) <= 1:
        entries = [_probe_candidate(spec) for spec in candidates]
    else:
        max_workers = min(8, len(candidates))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            entries = list(pool.map(_probe_candidate, candidates))

    return {
        "schema_version": SCHEMA_VERSION,
        "saved": saved,
        "runtimes": entries,
    }


def manage_runtime(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(
            "Usage: gluetun-stack runtime <list|select> [OPTIONS...]\n"
            "  list [--json]\n"
            "  select (--runtime docker --context NAME | "
            "--runtime podman [--connection NAME]) [--json]"
        )
        return 0
    subcmd, rest = argv[0], argv[1:]
    as_json = "--json" in rest
    rest = [item for item in rest if item != "--json"]

    if subcmd == "list":
        if rest:
            raise ValueError(f"unexpected arguments for runtime list: {' '.join(rest)}")
        payload = _discover_local_runtimes(state_dir)
        if as_json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            for rt in payload["runtimes"]:
                mark = "*" if rt["saved"] else " "
                st = "running" if rt["running"] else "stopped"
                print(f"{mark} {rt['label']} ({rt['engine']}: {rt['name']}) [{st}]")
        return 0

    if subcmd != "select":
        raise ValueError(f"unknown runtime subcommand: {subcmd}")

    engine = ""
    context = ""
    connection = ""
    idx = 0
    while idx < len(rest):
        item = rest[idx]
        if item in ("--runtime", "--context", "--connection"):
            idx += 1
            if idx >= len(rest):
                raise ValueError(f"{item} requires a value")
            val = rest[idx]
            if item == "--runtime":
                engine = val
            elif item == "--context":
                context = val
            else:
                connection = val
            idx += 1
            continue
        raise ValueError(f"unknown runtime select option: {item}")

    if engine == "docker":
        if not context or connection:
            raise ValueError("Docker requires --context NAME and forbids --connection")
        name = context
    elif engine == "podman":
        if context:
            raise ValueError("Podman forbids --context")
        name = connection or "podman-machine-default"
    else:
        raise ValueError("--runtime must be docker or podman")

    state_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    guard = helpers.lifecycle_guard(state_dir, create=True)
    try:
        _acquire_lifecycle_flock(guard)
        try:
            _assert_monitor_and_checker_inactive(code_dir, state_dir)
            previous = helpers.runtime_load(state_dir / ".runtime.json")
            status, endpoint, _ = helpers._resolve_live_endpoint(
                engine, name, stderr=subprocess.DEVNULL
            )
            if status != 0:
                raise ValueError(f"could not resolve {engine} target {name}")
            selected = helpers.runtime_record(engine, name, endpoint)
            if (
                previous is None
                and (engine, name) != ("podman", "podman-machine-default")
                and shutil.which("podman")
            ):
                leg_st, leg_ep, _ = helpers._resolve_live_endpoint(
                    "podman", "podman-machine-default", stderr=subprocess.DEVNULL
                )
                if leg_st == 0 and leg_ep:
                    clean_leg = helpers._clean_routing_env()
                    with suppress(OSError, ValueError, helpers._CommandTimeout):
                        leg_rc, leg_raw = helpers._run_bounded(
                            [
                                "podman",
                                "--connection",
                                "podman-machine-default",
                                "info",
                                "--format",
                                "{{.Host.Security.Rootless}}",
                            ],
                            5.0,
                            65536,
                            env=clean_leg,
                            stderr=subprocess.DEVNULL,
                        )
                        if (
                            leg_rc == 0
                            and leg_raw.decode("utf-8", errors="replace").strip()
                            == "true"
                        ):
                            previous = helpers.runtime_record(
                                "podman", "podman-machine-default", leg_ep
                            )
            if previous is not None and previous != selected:
                prev_avail, prev_containers = _probe_engine_running_containers(
                    previous["engine"],
                    previous["name"],
                    expected_endpoint=previous["endpoint"],
                    include_all=True,
                    fail_on_error=True,
                )
                if not prev_avail:
                    raise ValueError(
                        "could not validate the previous runtime; "
                        "restore it before switching"
                    )
                if prev_containers:
                    raise ValueError(
                        "previous runtime still has project containers; "
                        "stop the stack before switching"
                    )
            clean_env = helpers._clean_routing_env()
            if engine == "podman":
                rc, raw = helpers._run_bounded(
                    [
                        "podman",
                        "--connection",
                        name,
                        "info",
                        "--format",
                        "{{.Host.Security.Rootless}}",
                    ],
                    10.0,
                    65536,
                    env=clean_env,
                )
                if rc != 0 or raw.decode("utf-8", errors="replace").strip() != "true":
                    raise ValueError("selected Podman connection must be rootless")
            else:
                rc, raw = helpers._run_bounded(
                    ["docker", "--context", name, "info", "--format", "{{.OSType}}"],
                    10.0,
                    65536,
                    env=clean_env,
                )
                if rc != 0 or raw.decode("utf-8", errors="replace").strip() != "linux":
                    raise ValueError(
                        "selected Docker context must run Linux containers"
                    )
                vrc, vraw = helpers._run_bounded(
                    [
                        "docker",
                        "--context",
                        name,
                        "version",
                        "--format",
                        "{{.Server.Version}}",
                    ],
                    10.0,
                    65536,
                    env=clean_env,
                )
                ver_txt = vraw.decode("utf-8", errors="replace").strip()
                ver_ok, ver_err, _ = helpers.verify_docker_loopback_version(ver_txt)
                if vrc != 0 or not ver_ok:
                    raise ValueError(
                        ver_err
                        or "Docker Engine 28.0.0 or newer is required for "
                        "loopback-only publication"
                    )
            prev_home = os.environ.get("GLUETUN_STACK_HOME")
            os.environ["GLUETUN_STACK_HOME"] = str(state_dir)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    compose_rc = helpers._cmd_compose_ready(engine, name, endpoint)
            finally:
                if prev_home is None:
                    os.environ.pop("GLUETUN_STACK_HOME", None)
                else:
                    os.environ["GLUETUN_STACK_HOME"] = prev_home
            if compose_rc != 0:
                raise ValueError("a supported Compose provider (2.20+) is required")
            helpers.runtime_save(state_dir / ".runtime.json", selected)
        finally:
            fcntl.flock(guard, fcntl.LOCK_UN)
    finally:
        os.close(guard)

    if as_json:
        print(
            json.dumps(
                {"schema_version": SCHEMA_VERSION, **selected},
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(f"PASS: selected runtime {engine} ({name})")
    return 0


# --------------------------------------------------------------------------
# Shared VPN proxy helpers (`proxy`, `run`)
# --------------------------------------------------------------------------


def _build_proxy_url(state_dir: Path, port: int, *, scheme: str = "http") -> str:
    from urllib.parse import quote

    if scheme not in ("http", "socks5h"):
        raise ValueError("scheme must be 'http' or 'socks5h'")
    user, password = helpers.read_proxy_client_credentials(state_dir)
    return (
        f"{scheme}://{quote(user, safe='')}:{quote(password, safe='')}"
        f"@127.0.0.1:{port}"
    )


def _proxy_env_dict(
    proxy_url: str, *, socks5_url: str | None = None
) -> dict[str, str]:
    all_proxy = socks5_url if socks5_url is not None else proxy_url
    return {
        "HTTP_PROXY": proxy_url,
        "HTTPS_PROXY": proxy_url,
        "ALL_PROXY": all_proxy,
        "http_proxy": proxy_url,
        "https_proxy": proxy_url,
        "all_proxy": all_proxy,
        "NO_PROXY": "",
        "no_proxy": "",
    }


def _pinned_engine_cmd(state_dir: Path) -> tuple[list[str], dict[str, str]] | None:
    runtime_path = state_dir / ".runtime.json"
    if not runtime_path.is_file():
        return None
    try:
        record = helpers.runtime_load(runtime_path)
    except (OSError, ValueError):
        return None
    if record is None:
        return None
    engine = record["engine"]
    name = record["name"]
    expected = record.get("endpoint")
    status, endpoint, _ = helpers._resolve_live_endpoint(engine, name)
    if status != 0 or (expected and endpoint != expected):
        return None
    cmd = (
        ["docker", "--context", name]
        if engine == "docker"
        else ["podman", "--connection", name]
    )
    return cmd, helpers._clean_routing_env()


def _find_service_container_id(
    cmd: list[str],
    clean_env: dict[str, str],
    service: str,
    *,
    include_all: bool = False,
) -> str:
    ps_flags = ["ps", "-a"] if include_all else ["ps"]
    for prefix in ("com.docker.compose", "io.podman.compose"):
        try:
            rc, raw = helpers._run_bounded(
                [
                    *cmd,
                    *ps_flags,
                    "--filter",
                    f"label={prefix}.project=gluetun-stack",
                    "--filter",
                    f"label={prefix}.service={service}",
                    "--format",
                    "{{.ID}}",
                ],
                3.0,
                16384,
                env=clean_env,
            )
        except (OSError, ValueError, helpers._CommandTimeout):
            continue
        if rc == 0:
            for line in raw.decode("utf-8", errors="replace").splitlines():
                cid = line.strip()
                if cid:
                    return cid
    return ""


def _read_proxy_telemetry(state_dir: Path) -> dict[str, Any] | None:
    """Read aggregate zero-URL counters from vpn-proxy's stats file."""
    pinned = _pinned_engine_cmd(state_dir)
    if pinned is None:
        return None
    cmd, clean_env = pinned
    proxy_id = _find_service_container_id(cmd, clean_env, "vpn-proxy")
    if not proxy_id:
        return None
    try:
        rc, raw = helpers._run_bounded(
            [*cmd, "exec", proxy_id, "cat", "/tmp/proxy-stats.json"],  # noqa: S108
            2.0,
            16384,
            env=clean_env,
        )
    except (OSError, ValueError, helpers._CommandTimeout):
        return None
    if rc != 0:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None

    def _nonneg_int(key: str) -> int:
        val = parsed.get(key, 0)
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            return val
        return 0

    started_at = parsed.get("started_at")
    return {
        "schema_version": 1,
        "started_at": started_at if isinstance(started_at, str) else None,
        "uptime_seconds": _nonneg_int("uptime_seconds"),
        "active_connections": _nonneg_int("active_connections"),
        "active_http_connections": _nonneg_int("active_http_connections"),
        "active_socks5_connections": _nonneg_int("active_socks5_connections"),
        "total_connections": _nonneg_int("total_connections"),
        "total_http_connections": _nonneg_int("total_http_connections"),
        "total_socks5_connections": _nonneg_int("total_socks5_connections"),
        "bytes_sent": _nonneg_int("bytes_sent"),
        "bytes_received": _nonneg_int("bytes_received"),
        "ssrf_blocked": _nonneg_int("ssrf_blocked"),
        "auth_failures": _nonneg_int("auth_failures"),
        "upstream_errors": _nonneg_int("upstream_errors"),
        "socks5_enabled": bool(parsed.get("socks5_enabled", False)),
    }


def _audit_external_proxy_clients(state_dir: Path) -> dict[str, Any]:
    pinned = _pinned_engine_cmd(state_dir)
    if pinned is None:
        raise ValueError(
            "could not verify saved container runtime; run `gluetun-stack start` "
            "or start your container VM first"
        )
    cmd, clean_env = pinned
    clients_network = VPN_CLIENTS_NETWORK
    try:
        net_rc, net_raw = helpers._run_bounded(
            [*cmd, "network", "inspect", clients_network],
            5.0,
            262144,
            env=clean_env,
        )
    except (OSError, ValueError, helpers._CommandTimeout) as exc:
        raise ValueError(f"could not inspect {clients_network}: {exc}") from None

    if net_rc != 0:
        return {
            "schema_version": SCHEMA_VERSION,
            "network_present": False,
            "clients_network": clients_network,
            "network_internal": None,
            "gluetun_attached": False,
            "network_issues": [],
            "client_count": 0,
            "clients": [],
            "issues_found": False,
        }

    net_text = net_raw.decode("utf-8", errors="replace")
    network_internal = helpers.validate_network_internal(net_text)
    container_ids: set[str] = set()
    try:
        net_parsed = json.loads(net_text)
        net_obj = (
            net_parsed[0]
            if isinstance(net_parsed, list) and net_parsed
            else net_parsed
        )
        if isinstance(net_obj, dict) and isinstance(net_obj.get("Containers"), dict):
            container_ids.update(str(k) for k in net_obj["Containers"])
    except json.JSONDecodeError:
        pass

    try:
        ps_rc, ps_raw = helpers._run_bounded(
            [
                *cmd,
                "ps",
                "-a",
                "--no-trunc",
                "--filter",
                f"network={clients_network}",
                "--format",
                "{{.ID}}",
            ],
            5.0,
            65536,
            env=clean_env,
        )
        if ps_rc == 0:
            for line in ps_raw.decode("utf-8", errors="replace").splitlines():
                cid = line.strip()
                if cid:
                    container_ids.add(cid)
    except (OSError, ValueError, helpers._CommandTimeout):
        pass

    gluetun_id = _find_service_container_id(cmd, clean_env, "gluetun", include_all=True)

    containers: list[dict[str, object]] = []
    if container_ids:
        try:
            ins_rc, ins_raw = helpers._run_bounded(
                [*cmd, "inspect", *sorted(container_ids)],
                10.0,
                1048576,
                env=clean_env,
            )
        except (OSError, ValueError, helpers._CommandTimeout) as exc:
            raise ValueError(f"could not inspect attached containers: {exc}") from None
        if ins_rc == 0:
            parsed_ins = json.loads(ins_raw.decode("utf-8", errors="replace"))
            if isinstance(parsed_ins, list):
                containers = [item for item in parsed_ins if isinstance(item, dict)]

    extra_networks: set[str] = set()
    for item in containers:
        raw_net_settings = item.get("NetworkSettings")
        net_settings: dict[str, Any] = (
            raw_net_settings if isinstance(raw_net_settings, dict) else {}
        )
        raw_nets_map = net_settings.get("Networks")
        nets_map: dict[str, Any] = (
            raw_nets_map if isinstance(raw_nets_map, dict) else {}
        )
        for net_name in nets_map:
            if net_name != clients_network:
                extra_networks.add(str(net_name))

    extra_network_internal: dict[str, bool] = {}
    for net_name in sorted(extra_networks):
        try:
            rc, raw = helpers._run_bounded(
                [*cmd, "network", "inspect", net_name],
                5.0,
                131072,
                env=clean_env,
            )
            if rc == 0:
                extra_network_internal[net_name] = helpers.validate_network_internal(
                    raw.decode("utf-8", errors="replace")
                )
        except (OSError, ValueError, helpers._CommandTimeout):
            pass

    report = helpers.audit_proxy_clients(
        network_internal,
        containers,
        extra_network_internal=extra_network_internal,
        gluetun_id=gluetun_id,
        clients_network=clients_network,
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "network_present": True,
        **report,
    }


def _format_container_example(
    port: int, *, socks5_enabled: bool = False, socks5_port: int = 1080
) -> str:
    socks5_compose = (
        "      ALL_PROXY: socks5h://<PROXY_USER>:<PROXY_PASS>@vpn-proxy:1080\n"
        if socks5_enabled
        else ""
    )
    body = (
        "# Attach another container exclusively to `gluetun-vpn-clients` "
        "(internal: true).\n"
        "# That network has no default internet route, so the container fails closed\n"
        "# if the VPN stack stops and can reach only `vpn-proxy:8888`"
        + (" and `vpn-proxy:1080`.\n" if socks5_enabled else ".\n")
        + "# Use PROXY_USER and PROXY_PASS stored in "
        "secrets/proxy_client_{user,password}.\n\n"
        "# Docker Compose example:\n"
        "services:\n"
        "  my-client:\n"
        "    image: alpine:latest\n"
        "    networks:\n"
        "      - gluetun-vpn-clients\n"
        "    environment:\n"
        "      HTTP_PROXY: http://<PROXY_USER>:<PROXY_PASS>@vpn-proxy:8888\n"
        "      HTTPS_PROXY: http://<PROXY_USER>:<PROXY_PASS>@vpn-proxy:8888\n"
        + socks5_compose
        + "      NO_PROXY: \"\"\n\n"
        "networks:\n"
        "  gluetun-vpn-clients:\n"
        "    external: true\n\n"
        "# One-off CLI container example (Docker or Podman):\n"
        "#   docker run --rm --network gluetun-vpn-clients \\\n"
        "#     -e HTTP_PROXY='http://<PROXY_USER>:<PROXY_PASS>@vpn-proxy:8888' \\\n"
        "#     -e HTTPS_PROXY='http://<PROXY_USER>:<PROXY_PASS>@vpn-proxy:8888' \\\n"
        "#     curlimages/curl -4 -sS https://api.ipify.org\n"
    )
    socks5_host = (
        f"\n# Host SOCKS5h endpoint: socks5h://127.0.0.1:{socks5_port} "
        "(use `gluetun-stack run --socks5 -- <cmd>` on macOS)"
        if socks5_enabled
        else ""
    )
    return (
        body
        + f"# Host proxy endpoint: http://127.0.0.1:{port} "
        + "(use `gluetun-stack run -- <cmd>` on macOS)"
        + socks5_host
    )


def manage_proxy(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(
            "Usage: gluetun-stack proxy <subcommand> [OPTIONS]\n\n"
            "Subcommands:\n"
            "  status [--json]             Show shared proxy status & telemetry\n"
            "  url [--socks5]              Print authenticated host proxy URL\n"
            "  env [--socks5]              Print POSIX shell export statements\n"
            "  clients [--json]            Audit containers on gluetun-vpn-clients\n"
            "  rotate-credentials [--json] Regenerate mode-600 proxy secrets\n"
            "  container-example           Print internal-network container snippet"
        )
        return 0
    subcmd, rest = argv[0], argv[1:]
    as_json = "--json" in rest
    use_socks5 = "--socks5" in rest
    rest = [item for item in rest if item not in ("--json", "--socks5")]
    if rest:
        raise ValueError(f"unexpected proxy arguments: {' '.join(rest)}")
    if use_socks5 and subcmd not in ("url", "env"):
        raise ValueError("--socks5 is only supported with `proxy url` and `proxy env`")

    env_path = state_dir / ".env" if (state_dir / ".env").is_file() else None
    profile, proxy_enabled, proxy_port = helpers.resolve_stack_topology(
        env_path, environ={}
    )
    socks5_enabled, socks5_port = helpers.resolve_socks5_config(
        env_path,
        proxy_enabled=proxy_enabled,
        proxy_port=proxy_port,
        environ={},
    )

    if subcmd == "status":
        status = collect_stack_status(
            code_dir, state_dir, probe=False, include_telemetry=True
        )
        payload = {
            "schema_version": SCHEMA_VERSION,
            "profile": profile,
            **status["proxy"],
        }
        if as_json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(f"Enabled:     {'yes' if payload['enabled'] else 'no'}")
            print(f"Profile:     {profile}")
            print(f"Host URL:    {payload['url_redacted']} (authenticated)")
            if payload.get("socks5_enabled"):
                print(
                    f"SOCKS5h URL: {payload['socks5_url_redacted']} (authenticated)"
                )
            else:
                print("SOCKS5h:     disabled")
            container_target = (
                "http://vpn-proxy:8888, socks5h://vpn-proxy:1080"
                if payload.get("socks5_enabled")
                else "http://vpn-proxy:8888"
            )
            print(
                f"Container:   {container_target} "
                f"(network: {payload['clients_network']})"
            )
            creds_label = (
                "present" if payload["credentials_configured"] else "not generated"
            )
            print(f"Credentials: {creds_label}")
            print(f"Reachable:   {'yes' if payload['reachable'] else 'no'}")
            telemetry = payload.get("telemetry")
            if isinstance(telemetry, dict):
                print(
                    f"Telemetry:   {telemetry['active_connections']} active "
                    f"(HTTP {telemetry['active_http_connections']}, "
                    f"SOCKS5h {telemetry['active_socks5_connections']}) · "
                    f"{telemetry['total_connections']} total · "
                    f"↑ {_format_bytes_human(telemetry['bytes_sent'])} "
                    f"↓ {_format_bytes_human(telemetry['bytes_received'])} · "
                    f"SSRF blocked: {telemetry['ssrf_blocked']} · "
                    f"auth failures: {telemetry['auth_failures']}"
                )
        return 0

    if subcmd == "clients":
        audit = _audit_external_proxy_clients(state_dir)
        if as_json:
            print(json.dumps(audit, indent=2, sort_keys=True))
        else:
            if not audit["network_present"]:
                print(
                    f"Network {audit['clients_network']} is not present "
                    "(start the stack with VPN_PROXY_ENABLED=1 first)."
                )
                return 0
            internal_label = (
                "internal: true" if audit["network_internal"] else "NOT INTERNAL"
            )
            print(
                f"Network: {audit['clients_network']} ({internal_label}) · "
                f"{audit['client_count']} external container(s)"
            )
            for issue in audit["network_issues"]:
                print(f"CRITICAL: {issue}")
            for client in audit["clients"]:
                badge = {
                    "ok": "OK (isolated)",
                    "leak_risk": "LEAK RISK",
                    "critical": "CRITICAL",
                }.get(client["severity"], str(client["severity"]).upper())
                nets = ", ".join(client["networks"]) or "(none)"
                print(
                    f"  - {client['name']} ({client['id']}, {client['status']}): "
                    f"{badge} · networks: {nets}"
                )
                for issue in client["issues"]:
                    print(f"      ! {issue}")
            if not audit["clients"] and not audit["network_issues"]:
                print("  No external containers attached.")
        return 1 if audit["issues_found"] else 0

    if subcmd == "container-example":
        print(
            _format_container_example(
                proxy_port,
                socks5_enabled=socks5_enabled,
                socks5_port=socks5_port,
            )
        )
        return 0

    if subcmd == "rotate-credentials":
        state_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
        guard = helpers.lifecycle_guard(state_dir, create=True)
        try:
            _acquire_lifecycle_flock(guard)
            try:
                _ensure_qbt_not_running(state_dir, code_dir=code_dir)
                helpers.ensure_proxy_secrets(state_dir, rotate=True)
            finally:
                fcntl.flock(guard, fcntl.LOCK_UN)
        finally:
            os.close(guard)
        if as_json:
            print(
                json.dumps(
                    {"schema_version": SCHEMA_VERSION, "rotated": True},
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            print("PASS: rotated shared VPN proxy credentials under secrets/")
        return 0

    if subcmd in ("url", "env"):
        if not proxy_enabled:
            raise ValueError(
                "shared VPN proxy is disabled; enable it with "
                "`gluetun-stack config set --proxy on`"
            )
        if use_socks5 and not socks5_enabled:
            raise ValueError(
                "SOCKS5h listener is disabled; enable it with "
                "`gluetun-stack config set --socks5 on`"
            )
        if subcmd == "url":
            if use_socks5:
                print(_build_proxy_url(state_dir, socks5_port, scheme="socks5h"))
            else:
                print(_build_proxy_url(state_dir, proxy_port))
            return 0
        http_url = _build_proxy_url(state_dir, proxy_port)
        socks5_url = (
            _build_proxy_url(state_dir, socks5_port, scheme="socks5h")
            if use_socks5
            else None
        )
        for key, val in _proxy_env_dict(http_url, socks5_url=socks5_url).items():
            print(f"export {key}={shlex.quote(val)}")
        return 0

    raise ValueError(f"unknown proxy subcommand: {subcmd}")


def run_via_proxy(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(
            "Usage: gluetun-stack run [--socks5] [--check] [--] COMMAND [ARGS...]\n\n"
            "Run a command with HTTP_PROXY/HTTPS_PROXY/ALL_PROXY pointed at the\n"
            "verified local shared VPN proxy (or ALL_PROXY=socks5h:// with --socks5).\n"
            "Refuses to launch unless the VPN stack and proxy are verified and running."
        )
        return 0

    run_live_check = False
    use_socks5 = False
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--":
            idx += 1
            break
        if arg == "--check":
            run_live_check = True
            idx += 1
            continue
        if arg == "--socks5":
            use_socks5 = True
            idx += 1
            continue
        if arg.startswith("-"):
            raise ValueError(
                f"unknown run option: {arg} (pass `--` before command flags)"
            )
        break
    command = argv[idx:]
    if not command:
        raise ValueError("run requires a COMMAND after options")

    env_path = state_dir / ".env" if (state_dir / ".env").is_file() else None
    _, proxy_enabled, proxy_port = helpers.resolve_stack_topology(
        env_path, environ={}
    )
    socks5_enabled, socks5_port = helpers.resolve_socks5_config(
        env_path,
        proxy_enabled=proxy_enabled,
        proxy_port=proxy_port,
        environ={},
    )
    if not proxy_enabled:
        raise ValueError(
            "shared VPN proxy is disabled; enable it with "
            "`gluetun-stack config set --proxy on` and restart the stack"
        )
    if use_socks5 and not socks5_enabled:
        raise ValueError(
            "SOCKS5h listener is disabled; enable it with "
            "`gluetun-stack config set --socks5 on` and restart the stack"
        )

    status = collect_stack_status(
        code_dir, state_dir, probe=False, include_telemetry=False
    )
    if (
        status["state"] != "running"
        or not status["monitor"]["running"]
        or not status["monitor"]["ready"]
    ):
        raise ValueError(
            f"refusing to run command: stack is not verified and running "
            f"(state: {status['state']})"
        )
    if not status["proxy"]["enabled"]:
        raise ValueError(
            "refusing to run command: the running stack does not have the "
            "shared VPN proxy enabled"
        )
    running_proxy_port = status["proxy"].get("port")
    if isinstance(running_proxy_port, int) and running_proxy_port != proxy_port:
        raise ValueError(
            f"refusing to run command: configured VPN_PROXY_PORT ({proxy_port}) "
            f"differs from running proxy port ({running_proxy_port}); restart "
            "the stack first"
        )
    if not helpers.port_in_use(proxy_port):
        raise ValueError(
            f"refusing to run command: shared VPN proxy is not listening on "
            f"127.0.0.1:{proxy_port}"
        )
    if use_socks5:
        if not status["proxy"].get("socks5_enabled"):
            raise ValueError(
                "refusing to run command: the running stack does not have the "
                "SOCKS5h listener enabled; restart the stack first"
            )
        running_socks5_port = status["proxy"].get("socks5_port")
        if (
            isinstance(running_socks5_port, int)
            and running_socks5_port != socks5_port
        ):
            raise ValueError(
                f"refusing to run command: configured VPN_SOCKS5_PORT ({socks5_port}) "
                f"differs from running SOCKS5h port ({running_socks5_port}); restart "
                "the stack first"
            )
        if not helpers.port_in_use(socks5_port):
            raise ValueError(
                f"refusing to run command: SOCKS5h listener is not listening on "
                f"127.0.0.1:{socks5_port}"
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
                f"refusing to run command: live verification failed "
                f"(exit {check_res.returncode})"
            )

    proxy_url = _build_proxy_url(state_dir, proxy_port)
    socks5_url = (
        _build_proxy_url(state_dir, socks5_port, scheme="socks5h")
        if use_socks5
        else None
    )
    child_env = os.environ.copy()
    child_env.update(_proxy_env_dict(proxy_url, socks5_url=socks5_url))
    os.execvpe(command[0], command, child_env)  # noqa: S606
    return 0


# --------------------------------------------------------------------------
# Redacted diagnostics (`gluetun-stack diagnose`)
# --------------------------------------------------------------------------


def _extract_image_digest(
    repo_digests: Any, image_ref: str | None = None
) -> str | None:
    if not isinstance(repo_digests, list):
        return None
    repo_prefix = None
    if image_ref:
        without_digest = image_ref.split("@", 1)[0]
        slash_idx = without_digest.rfind("/")
        colon_idx = without_digest.rfind(":")
        repo_prefix = (
            without_digest[:colon_idx] if colon_idx > slash_idx else without_digest
        )
    fallback: str | None = None
    for entry in repo_digests:
        if not isinstance(entry, str) or "@sha256:" not in entry:
            continue
        digest = "sha256:" + entry.split("@sha256:", 1)[1].strip()
        if repo_prefix and entry.startswith(repo_prefix + "@"):
            return digest
        if fallback is None:
            fallback = digest
    return fallback


def _run_verified_engine_capture(
    engine: str,
    name: str,
    endpoint: str,
    arguments: list[str],
    *,
    timeout: float = 10.0,
    byte_limit: int = 65536,
) -> tuple[int, bytes]:
    """Verify the pinned endpoint before running a bounded engine command."""
    if helpers._verify_live_endpoint(engine, name, endpoint) != 0:
        return 2, b""
    cmd = (
        ["docker", "--context", name, *arguments]
        if engine == "docker"
        else ["podman", "--connection", name, *arguments]
    )
    return helpers._run_bounded(
        cmd, timeout, byte_limit, env=helpers._clean_routing_env()
    )


def _resolve_compose_ready(
    engine: str, name: str, endpoint: str, env_file: Path
) -> tuple[str, bool, str]:
    """Resolve (provider, supports_no_trunc, podman_machine) in-process."""
    resolved = helpers.resolve_compose_ready_tuple(engine, name, endpoint, env_file)
    if resolved is None:
        raise ValueError("a supported Compose provider is required")
    return resolved


def _run_verified_compose_capture(
    code_dir: Path,
    state_dir: Path,
    runtime_record: dict[str, str],
    arguments: list[str],
    *,
    timeout: float = 15.0,
    byte_limit: int = 512 * 1024,
) -> tuple[int, bytes]:
    """Run a pinned Compose command via the single Compose invocation builder."""
    env_file = state_dir / ".env"
    if not env_file.is_file() or env_file.is_symlink():
        return 1, b""
    engine = runtime_record["engine"]
    name = runtime_record["name"]
    endpoint = runtime_record["endpoint"]
    if helpers._verify_live_endpoint(engine, name, endpoint) != 0:
        return 2, b""
    try:
        provider, _, podman_machine = _resolve_compose_ready(
            engine, name, endpoint, env_file
        )
    except (OSError, ValueError, helpers._CommandTimeout):
        return 2, b""
    if (
        provider == "podman"
        and helpers._verify_podman_machine_rootless(podman_machine) != 0
    ):
        return 2, b""
    effective_assets = (
        "." if code_dir.resolve() == state_dir.resolve() else str(state_dir / "assets")
    )
    base_env = helpers._clean_routing_env()
    if provider == "podman":
        helpers._apply_dotenv_podman_provider(base_env, env_file)
    try:
        cmd, env = helpers.build_compose_invocation(
            provider=provider,
            engine=engine,
            name=name,
            expected_endpoint=endpoint,
            code_dir=code_dir,
            state_dir=state_dir,
            assets_dir=effective_assets,
            env_file=str(env_file),
            arguments=arguments,
            base_env=base_env,
            compose_scrub_vars=helpers.COMPOSE_SCRUB_VARS,
            environ={},
        )
    except ValueError:
        return 2, b""
    return helpers._run_bounded(cmd, timeout, byte_limit, env=env)


def _inspect_image_state(
    engine: str,
    name: str,
    endpoint: str,
    image_ref: str,
    *,
    timeout: float = 10.0,
) -> dict[str, Any]:
    try:
        rc, raw = _run_verified_engine_capture(
            engine,
            name,
            endpoint,
            [
                "image",
                "inspect",
                "--format",
                "{{.Id}}\t{{json .RepoDigests}}",
                image_ref,
            ],
            timeout=timeout,
            byte_limit=65536,
        )
    except (OSError, ValueError, helpers._CommandTimeout):
        return {"present": False, "id": None, "digest": None}
    if rc != 0:
        return {"present": False, "id": None, "digest": None}
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return {"present": False, "id": None, "digest": None}
    parts = text.split("\t", 1)
    image_id = parts[0].strip() or None
    repo_digests: Any = []
    if len(parts) == 2 and parts[1].strip():
        with suppress(ValueError):
            repo_digests = json.loads(parts[1].strip())
    return {
        "present": image_id is not None,
        "id": image_id,
        "digest": _extract_image_digest(repo_digests, image_ref),
    }


def _inspect_image_id_digest(
    engine: str,
    name: str,
    endpoint: str,
    image_id: str,
    image_ref: str,
    *,
    timeout: float = 10.0,
) -> str | None:
    try:
        rc, raw = _run_verified_engine_capture(
            engine,
            name,
            endpoint,
            [
                "image",
                "inspect",
                "--format",
                "{{json .RepoDigests}}",
                image_id,
            ],
            timeout=timeout,
            byte_limit=65536,
        )
    except (OSError, ValueError, helpers._CommandTimeout):
        return None
    if rc != 0:
        return None
    with suppress(ValueError):
        return _extract_image_digest(
            json.loads(raw.decode("utf-8", errors="replace").strip()), image_ref
        )
    return None


def _read_engine_version_summary(
    engine: str, name: str, endpoint: str
) -> dict[str, str | None]:
    try:
        rc, raw = _run_verified_engine_capture(
            engine,
            name,
            endpoint,
            ["version", "--format", "json"],
            timeout=5.0,
            byte_limit=65536,
        )
    except (OSError, ValueError, helpers._CommandTimeout):
        return {"client": None, "server": None}
    if rc != 0:
        return {"client": None, "server": None}
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return {"client": None, "server": None}
    if not isinstance(parsed, dict):
        return {"client": None, "server": None}
    client_ver = None
    server_ver = None
    client = parsed.get("Client")
    server = parsed.get("Server")
    if isinstance(client, dict) and isinstance(client.get("Version"), str):
        client_ver = client["Version"]
    if isinstance(server, dict) and isinstance(server.get("Version"), str):
        server_ver = server["Version"]
    return {"client": client_ver, "server": server_ver}


def _read_compose_version_summary(
    engine: str, name: str, endpoint: str, state_dir: Path
) -> dict[str, str | None]:
    try:
        provider, _, _ = _resolve_compose_ready(
            engine, name, endpoint, state_dir / ".env"
        )
    except (OSError, ValueError, helpers._CommandTimeout):
        return {"provider": None, "version": None}
    clean_env = helpers._clean_routing_env()
    if provider == "podman":
        cmd = ["podman", "--connection", name, "compose", "version", "--short"]
    elif provider == "plugin":
        cmd = ["docker", "--context", name, "compose", "version", "--short"]
    elif provider == "standalone":
        cmd = ["docker-compose", "version", "--short"]
    else:
        return {"provider": provider, "version": None}
    try:
        rc, raw = helpers._run_bounded(cmd, 5.0, 16384, env=clean_env)
    except (OSError, ValueError, helpers._CommandTimeout):
        return {"provider": provider, "version": None}
    if rc != 0:
        return {"provider": provider, "version": None}
    return {
        "provider": provider,
        "version": raw.decode("utf-8", errors="replace").strip() or None,
    }


def _compose_config_json(
    code_dir: Path,
    state_dir: Path,
    runtime_record: dict[str, str],
    *,
    timeout: float = 15.0,
) -> dict[str, Any] | None:
    try:
        rc, raw = _run_verified_compose_capture(
            code_dir,
            state_dir,
            runtime_record,
            ["config", "--format", "json"],
            timeout=timeout,
            byte_limit=512 * 1024,
        )
    except (OSError, ValueError, helpers._CommandTimeout):
        return None
    if rc != 0:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _summarize_compose_config(
    compose_cfg: dict[str, Any],
    *,
    profile: str,
    proxy_enabled: bool,
    active_services: Sequence[str],
) -> dict[str, Any]:
    services_out: dict[str, Any] = {}
    services = compose_cfg.get("services")
    if isinstance(services, dict):
        for svc_name in active_services:
            svc = services.get(svc_name)
            if not isinstance(svc, dict):
                continue
            ports_out: list[str] = []
            for p in svc.get("ports") or []:
                if isinstance(p, dict):
                    host_ip = str(p.get("host_ip") or "")
                    pub = str(p.get("published") or "")
                    tgt = str(p.get("target") or "")
                    proto = str(p.get("protocol") or "tcp")
                    ports_out.append(f"{host_ip}:{pub}->{tgt}/{proto}")
            mount_targets: list[str] = []
            for vol in svc.get("volumes") or []:
                if isinstance(vol, dict) and vol.get("target"):
                    mount_targets.append(str(vol["target"]))
            nets = svc.get("networks")
            net_names = (
                sorted(nets.keys())
                if isinstance(nets, dict)
                else ([str(n) for n in nets] if isinstance(nets, list) else [])
            )
            services_out[svc_name] = {
                "image": svc.get("image"),
                "restart": svc.get("restart"),
                "read_only": bool(svc.get("read_only", False)),
                "network_mode": svc.get("network_mode"),
                "networks": net_names,
                "cap_drop": svc.get("cap_drop") or [],
                "cap_add": svc.get("cap_add") or [],
                "security_opt": svc.get("security_opt") or [],
                "published_ports": ports_out,
                "mount_targets": sorted(mount_targets),
            }
    networks_out: dict[str, Any] = {}
    networks = compose_cfg.get("networks")
    if isinstance(networks, dict):
        for net_name, net_cfg in networks.items():
            if isinstance(net_cfg, dict):
                networks_out[net_name] = {
                    "internal": bool(net_cfg.get("internal", False))
                }
    return {
        "profile": profile,
        "proxy_enabled": proxy_enabled,
        "active_services": list(active_services),
        "services": services_out,
        "networks": networks_out,
    }


def _collect_container_inventory(
    code_dir: Path,
    state_dir: Path,
    runtime_record: dict[str, str],
    active_services: Sequence[str],
) -> list[dict[str, Any]]:
    env_file = state_dir / ".env"
    if not env_file.is_file() or env_file.is_symlink():
        return []
    engine = runtime_record["engine"]
    name = runtime_record["name"]
    endpoint = runtime_record["endpoint"]
    try:
        _, no_trunc, _ = _resolve_compose_ready(engine, name, endpoint, env_file)
        ps_args = ["ps", "-a"]
        if no_trunc:
            ps_args.append("--no-trunc")
        ps_args.extend(["--format", "json", *active_services])
        rc, raw = _run_verified_compose_capture(
            code_dir,
            state_dir,
            runtime_record,
            ps_args,
            timeout=15.0,
            byte_limit=262144,
        )
        if rc != 0:
            return []
    except (OSError, ValueError, helpers._CommandTimeout):
        return []
    try:
        rows = helpers._parse_compose_rows(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return []
    out: list[dict[str, Any]] = []
    cid_order: list[str] = []
    entries_by_cid: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        if helpers._oneoff_label(row) is True:
            continue
        cid = str(row.get("ID") or row.get("Id") or "").strip()
        svc = str(row.get("Service") or row.get("service") or "").strip()
        if not cid or not svc:
            continue
        entry: dict[str, Any] = {
            "service": svc,
            "status": str(row.get("State") or row.get("Status") or "unknown"),
            "health": None,
            "running": False,
            "exit_code": None,
            "restart_count": None,
            "image_id": None,
            "image_ref": str(row.get("Image") or ""),
        }
        out.append(entry)
        cid_order.append(cid)
        entries_by_cid[cid] = entry
        if len(cid) >= 12:
            entries_by_cid[cid[:12]] = entry

    if cid_order:
        try:
            rc, insp_raw = _run_verified_engine_capture(
                engine,
                name,
                endpoint,
                [
                    "inspect",
                    "--format",
                    "{{.Id}}\t{{.State.Status}}\t{{.State.Running}}\t"
                    "{{.State.ExitCode}}\t{{.RestartCount}}\t{{.Image}}\t"
                    "{{if .State.Health}}{{.State.Health.Status}}{{end}}",
                    *cid_order,
                ],
                timeout=8.0,
                byte_limit=65536,
            )
            if rc == 0:
                lines = [
                    line
                    for line in insp_raw.decode("utf-8", errors="replace").splitlines()
                    if line.strip()
                ]
                for idx_line, line in enumerate(lines):
                    parts = line.split("\t")
                    if len(parts) >= 6:
                        row_cid = parts[0].strip()
                        target_entry = (
                            entries_by_cid.get(row_cid)
                            or entries_by_cid.get(row_cid[:12])
                            or (out[idx_line] if idx_line < len(out) else None)
                        )
                        if target_entry is None:
                            continue
                        target_entry["status"] = parts[1] or target_entry["status"]
                        target_entry["running"] = parts[2].lower() == "true"
                        if parts[3].isdigit():
                            target_entry["exit_code"] = int(parts[3])
                        if parts[4].isdigit():
                            target_entry["restart_count"] = int(parts[4])
                        target_entry["image_id"] = parts[5] or None
                        if len(parts) >= 7 and parts[6]:
                            target_entry["health"] = parts[6]
        except (OSError, ValueError, helpers._CommandTimeout):
            pass
    return out


def _read_recent_monitor_log_lines(state_dir: Path, max_lines: int) -> list[str]:
    if max_lines <= 0:
        return []
    log_path = state_dir / ".monitor/monitor.log"
    if not log_path.exists() or log_path.is_symlink():
        return []
    try:
        raw = helpers.read_safe_text(log_path, max_bytes=MAX_DIAGNOSTIC_LOG_BYTES)
    except (OSError, ValueError):
        return []
    lines = raw.splitlines()
    return lines[-max_lines:]


def _collect_env_diagnostics(state_dir: Path) -> dict[str, Any]:
    env_path = state_dir / ".env"
    if not env_path.is_file() or env_path.is_symlink():
        return {"present": False, "keys": {}, "extra_env_keys_count": 0}
    try:
        raw_text = helpers.read_safe_text(env_path, max_bytes=262144)
    except (OSError, ValueError):
        return {"present": False, "keys": {}, "extra_env_keys_count": 0}
    raw_map: dict[str, str] = {}
    with suppress(ValueError):
        raw_map = parse_dotenv_raw(env_path)
    allowlisted: dict[str, Any] = {}
    extra_keys = 0
    seen_keys: set[str] = set()
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _ = stripped.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export ") :].strip()
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)

        def _val(k: str) -> str | None:
            if k in raw_map:
                return dotenv_lookup(raw_map, k)
            return helpers.dotenv_value(env_path, k)

        if key in DIAGNOSE_ENV_ALLOWLIST:
            with suppress(OSError, ValueError):
                allowlisted[key] = _val(key)
        elif key in ("IP_CHECK_URL", "HOST_IP_CHECK_URL"):
            with suppress(OSError, ValueError):
                val = _val(key)
                if val:
                    allowlisted[key] = (
                        val
                        if val == "https://api.ipify.org"
                        else "<CUSTOM_HTTPS_URL>"
                    )
        elif key == "DOWNLOADS_PATH":
            with suppress(OSError, ValueError):
                dl = _val(key)
                allowlisted["DOWNLOADS_PATH"] = {
                    "configured": bool(dl),
                    "exists": bool(dl and Path(dl).is_dir()),
                    "path": "<DOWNLOADS_PATH>" if dl else None,
                }
        elif key == "TORRENT_WATCH_PATH":
            with suppress(OSError, ValueError):
                wp = _val(key)
                allowlisted["TORRENT_WATCH_PATH"] = {
                    "configured": bool(wp),
                    "exists": bool(wp and Path(wp).is_dir()),
                    "path": "<TORRENT_WATCH_PATH>" if wp else None,
                }
        elif key in DIAGNOSE_REDACTED_ENV_KEYS:
            with suppress(OSError, ValueError):
                cmd_val = _val(key)
                allowlisted[key] = "<REDACTED_SET>" if cmd_val else None
        elif key == "PODMAN_COMPOSE_PROVIDER":
            with suppress(OSError, ValueError):
                prov_val = _val(key)
                allowlisted["PODMAN_COMPOSE_PROVIDER"] = prov_val or None
        else:
            extra_keys += 1
    return {
        "present": True,
        "keys": allowlisted,
        "extra_env_keys_count": extra_keys,
    }


def _collect_qbt_config_diagnostics(state_dir: Path) -> dict[str, Any]:
    conf_path = state_dir / QBT_CONFIG_FULL
    mode = _safe_file_mode_octal(conf_path)
    if mode is None:
        return {
            "present": False,
            "mode": None,
            "password_configured": False,
            "migration_version": None,
            "problem_count": 0,
            "problems": [],
        }
    try:
        text = helpers.read_safe_text(
            conf_path, max_bytes=helpers.MAX_QBT_CONFIG_BYTES
        )
    except (OSError, ValueError):
        return {
            "present": True,
            "mode": mode,
            "password_configured": False,
            "migration_version": None,
            "problem_count": 1,
            "problems": ["could not read qBittorrent.conf safely"],
        }
    env_path = (state_dir / ".env") if (state_dir / ".env").is_file() else None
    try:
        tracker_mode = helpers.resolve_tracker_mode(env_path, environ={})
    except (OSError, ValueError):
        tracker_mode = helpers.DEFAULT_TRACKER_MODE
    problems = helpers.qbt_config_problems(text, tracker_mode=tracker_mode)
    if tracker_mode == "private":
        cache_problem = helpers.qbt_url_trackers_cache_problem(
            state_dir / QBT_CONFIG_ROOT
        )
        if cache_problem is not None:
            problems.append(cache_problem)
    return {
        "present": True,
        "mode": mode,
        "password_configured": _qbt_password_configured(state_dir),
        "migration_version": helpers.qbt_migration_version(text),
        "problem_count": len(problems),
        "problems": problems,
    }


def _run_diagnostic_check(
    code_dir: Path, state_dir: Path, *, stack_running: bool
) -> dict[str, Any]:
    if not stack_running:
        return {"ran": False, "reason": "stack is not running"}
    env = os.environ.copy()
    env["SHOW_IPS"] = "0"
    for checker_key in [k for k in env if k.startswith(STACK_CHECKER_ENV_PREFIX)]:
        env.pop(checker_key, None)
    if code_dir.resolve() != state_dir.resolve():
        env["GLUETUN_STACK_HOME"] = str(state_dir)
    try:
        res = subprocess.run(  # noqa: S603
            [str(code_dir / "check-connection.sh")],
            cwd=state_dir,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ran": True,
            "exit_code": 2,
            "verdict": "timeout",
            "lines": ["UNKNOWN: diagnostic check timed out after 60s"],
        }
    except OSError as exc:
        return {
            "ran": True,
            "exit_code": 2,
            "verdict": "unknown",
            "lines": [f"UNKNOWN: could not run check-connection.sh: {exc}"],
        }
    combined = (res.stdout or "") + (
        ("\n" + res.stderr) if res.stderr else ""
    )
    return {
        "ran": True,
        "exit_code": res.returncode,
        "verdict": DIAGNOSE_VERDICT_MAP.get(res.returncode, "unknown"),
        "lines": [line for line in combined.splitlines() if line.strip()][-120:],
    }


def _detect_platform_label() -> str:
    machine = platform.machine()
    if platform.system() == "Darwin":
        with suppress(OSError, ValueError, helpers._CommandTimeout):
            rc, raw = helpers._run_bounded(
                ["sw_vers", "-productVersion"], 2.0, 1024
            )
            ver = raw.decode("utf-8", errors="replace").strip()
            if rc == 0 and ver:
                return f"macOS {ver} ({machine})"
        mac_ver = platform.mac_ver()[0]
        if mac_ver:
            return f"macOS {mac_ver} ({machine})"
    return f"{platform.system()} {platform.release()} ({machine})"


def collect_diagnostics(
    code_dir: Path,
    state_dir: Path,
    *,
    include_check: bool = False,
    include_ips: bool = False,
    log_lines: int = DIAGNOSE_DEFAULT_LOG_LINES,
) -> dict[str, Any]:
    """Collect a read-only, redacted troubleshooting snapshot."""
    clamped_log_lines = max(0, min(DIAGNOSE_MAX_LOG_LINES, int(log_lines)))
    redact_ips = not include_ips
    path_replacements = _build_diagnostic_path_replacements(code_dir, state_dir)
    secret_literals = _collect_local_secret_scrub_values(state_dir)

    runtime_path = state_dir / ".runtime.json"
    runtime_record = (
        helpers.runtime_load(runtime_path) if runtime_path.exists() else None
    )
    status = collect_stack_status(code_dir, state_dir, probe=True)

    env_path = (state_dir / ".env") if (state_dir / ".env").is_file() else None
    try:
        profile, proxy_enabled, _ = helpers.resolve_stack_topology(
            env_path, environ={}
        )
        trackers_sync_enabled = helpers.resolve_trackers_sync_enabled(
            env_path, profile=profile, environ={}
        )
    except (OSError, ValueError):
        profile, proxy_enabled, trackers_sync_enabled = "full", False, True
    active_services = helpers.active_stack_services(
        profile=profile,
        proxy_enabled=proxy_enabled,
        trackers_sync_enabled=trackers_sync_enabled,
    )

    runtime_summary: dict[str, Any] = {
        "present": runtime_path.exists(),
        "valid": runtime_record is not None,
        "engine": runtime_record["engine"] if runtime_record else None,
        "name": runtime_record["name"] if runtime_record else None,
        "endpoint": runtime_record["endpoint"] if runtime_record else None,
        "engine_version": {"client": None, "server": None},
        "compose": {"provider": None, "version": None},
        "detected_runtimes": [],
    }
    if runtime_record is not None and status["runtime"]["available"]:
        runtime_summary["engine_version"] = _read_engine_version_summary(
            runtime_record["engine"],
            runtime_record["name"],
            runtime_record["endpoint"],
        )
        runtime_summary["compose"] = _read_compose_version_summary(
            runtime_record["engine"],
            runtime_record["name"],
            runtime_record["endpoint"],
            state_dir,
        )
    with suppress(OSError, ValueError):
        detected = _discover_local_runtimes(state_dir)
        runtime_summary["detected_runtimes"] = [
            {
                "engine": rt.get("engine"),
                "name": rt.get("name"),
                "installed": rt.get("installed"),
                "running": rt.get("running"),
                "saved": rt.get("saved"),
            }
            for rt in detected.get("runtimes", [])
            if isinstance(rt, dict)
        ]

    compose_summary: dict[str, Any] | None = None
    containers: list[dict[str, Any]] = []
    images: list[dict[str, Any]] = []
    if runtime_record is not None:
        compose_cfg = _compose_config_json(code_dir, state_dir, runtime_record)
        if compose_cfg is not None:
            compose_summary = _summarize_compose_config(
                compose_cfg,
                profile=profile,
                proxy_enabled=proxy_enabled,
                active_services=active_services,
            )
        if status["runtime"]["available"]:
            containers = _collect_container_inventory(
                code_dir, state_dir, runtime_record, active_services
            )
            seen_refs: set[str] = set()
            if compose_summary:
                for svc_info in compose_summary["services"].values():
                    img_ref = svc_info.get("image")
                    if (
                        isinstance(img_ref, str)
                        and img_ref
                        and img_ref not in seen_refs
                    ):
                        seen_refs.add(img_ref)
                        st = _inspect_image_state(
                            runtime_record["engine"],
                            runtime_record["name"],
                            runtime_record["endpoint"],
                            img_ref,
                        )
                        images.append({"image": img_ref, **st})

    secrets_dir = state_dir / "secrets"
    wg_mode = _safe_file_mode_octal(secrets_dir / "wireguard_private_key")
    qbt_pw_mode = _safe_file_mode_octal(secrets_dir / QBT_PASSWORD_SECRET_NAME)
    webhook_url_mode = _safe_file_mode_octal(
        secrets_dir / hooks.WEBHOOK_SECRET_FILENAME
    )
    proxy_modes = [
        _safe_file_mode_octal(secrets_dir / name)
        for name in helpers.PROXY_SECRET_FILES
    ]
    proxy_all_present = all(m is not None for m in proxy_modes)
    proxy_modes_private = proxy_all_present and all(
        int(m, 8) & 0o077 == 0 for m in proxy_modes if m is not None
    )

    launchd_plist = Path.home() / "Library/LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
    launchd_info = {
        "installed": launchd_plist.is_file() and not launchd_plist.is_symlink(),
        "loaded": False,
        "path_matches": False,
    }
    if launchd_info["installed"]:
        import plistlib

        with suppress(OSError, ValueError):
            plist_data = plistlib.loads(launchd_plist.read_bytes())
            wd = plist_data.get("WorkingDirectory")
            if isinstance(wd, str):
                launchd_info["path_matches"] = (
                    Path(wd).resolve() == state_dir.resolve()
                )
        with suppress(OSError, ValueError, helpers._CommandTimeout):
            rc, _ = helpers._run_bounded(
                ["launchctl", "print", f"gui/{os.getuid()}/{LAUNCHD_LABEL}"],
                3.0,
                16384,
            )
            launchd_info["loaded"] = rc == 0

    stack_running = bool(
        status["runtime"]["running_container_count"]
        or any(c.get("running") for c in containers)
    )
    check_info = (
        _run_diagnostic_check(code_dir, state_dir, stack_running=stack_running)
        if include_check
        else {"ran": False, "reason": "not requested"}
    )

    geoip_max_age = 35
    if env_path is not None:
        with suppress(OSError, ValueError):
            raw_age = helpers.dotenv_value(env_path, "GEOIP_DB_MAX_AGE_DAYS")
            if raw_age and raw_age.isdigit() and int(raw_age) > 0:
                geoip_max_age = int(raw_age)

    snapshot: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "metadata": {
            "schema_version": SCHEMA_VERSION,
            "generated_at": _utc_now(),
            "ips_redacted": redact_ips,
            "code_version": detect_code_version(code_dir),
            "python_version": platform.python_version(),
            "platform": _detect_platform_label(),
            "install_layout": (
                "packaged"
                if code_dir.resolve() != state_dir.resolve()
                else "checkout"
            ),
        },
        "runtime": runtime_summary,
        "config": {
            "env": _collect_env_diagnostics(state_dir),
            "secrets": {
                "wireguard_private_key": {
                    "present": wg_mode is not None,
                    "mode": wg_mode,
                },
                "qbt_webui_password": {
                    "present": qbt_pw_mode is not None,
                    "mode": qbt_pw_mode,
                },
                "completion_webhook_url": {
                    "present": webhook_url_mode is not None,
                    "mode": webhook_url_mode,
                },
                "proxy_secrets": {
                    "all_present": proxy_all_present,
                    "modes_private": proxy_modes_private,
                },
            },
            "qbt_config": _collect_qbt_config_diagnostics(state_dir),
            "geoip": _geoip_status(state_dir, geoip_max_age),
            "launchd": launchd_info,
        },
        "compose_summary": compose_summary,
        "status": status,
        "containers": containers,
        "images": images,
        "monitor_log": _read_recent_monitor_log_lines(state_dir, clamped_log_lines),
        "check": check_info,
    }
    return redact_diagnostic_data(
        snapshot,
        redact_ips=redact_ips,
        path_replacements=path_replacements,
        secret_literals=secret_literals,
    )


def format_diagnostics_text(snapshot: dict[str, Any]) -> str:
    """Format a collected diagnostics snapshot as readable, issue-ready text."""
    meta = snapshot["metadata"]
    rt = snapshot["runtime"]
    cfg = snapshot["config"]
    status = snapshot["status"]
    lines: list[str] = [
        "# Gluetun Stack Diagnostics Report",
        "",
    ]
    if not meta.get("ips_redacted", True):
        lines.extend(
            [
                "WARNING: --include-ips was enabled. Public IP addresses are NOT "
                "redacted in this report.",
                "Secrets, passwords, cookies, tokens, and private paths remain "
                "redacted.",
                "",
            ]
        )
    lines.extend(
        [
            "## Metadata",
            f"- Generated: {meta['generated_at']}",
            f"- Version: {meta['code_version']}",
            f"- Layout: {meta['install_layout']}",
            f"- Platform: {meta['platform']}",
            f"- Python: {meta['python_version']}",
            f"- IPs redacted: {meta['ips_redacted']}",
            "",
            "## Runtime",
            f"- Saved record: present={rt['present']} valid={rt['valid']}",
            f"- Engine: {rt['engine'] or 'none'} ({rt['name'] or 'none'})",
            f"- Endpoint: {rt['endpoint'] or 'none'}",
            f"- Engine version: client={rt['engine_version'].get('client')} "
            f"server={rt['engine_version'].get('server')}",
            f"- Compose: provider={rt['compose'].get('provider')} "
            f"version={rt['compose'].get('version')}",
            "",
            "## Stack Status",
            f"- State: {status['state']}",
            f"- Profile: {status['profile']}",
            f"- Monitor: running={status['monitor']['running']} "
            f"ready={status['monitor']['ready']} "
            f"last_exit={status['monitor']['last_exit_code']}",
            f"- Proxy: enabled={status['proxy']['enabled']} "
            f"port={status['proxy']['port']} "
            f"credentials_configured={status['proxy']['credentials_configured']}",
            f"- Lifecycle lock active: {status['lifecycle_lock']['active']}",
            *(
                [f"- Last alert: {_format_alert_summary(status)}"]
                if isinstance(status.get("last_alert"), dict)
                else []
            ),
            "",
            "## Configuration & Secret Health",
            f"- .env present: {cfg['env']['present']} "
            f"(extra keys omitted: {cfg['env']['extra_env_keys_count']})",
        ]
    )
    for k, v in sorted(cfg["env"]["keys"].items()):
        lines.append(f"  - {k}: {json.dumps(v) if isinstance(v, dict) else v}")
    wg = cfg["secrets"]["wireguard_private_key"]
    qbt_pw = cfg["secrets"]["qbt_webui_password"]
    px = cfg["secrets"]["proxy_secrets"]
    qbt = cfg["qbt_config"]
    geoip = cfg["geoip"]
    launchd = cfg["launchd"]
    lines.extend(
        [
            f"- WireGuard key: present={wg['present']} mode={wg['mode']}",
            f"- qBittorrent password secret: present={qbt_pw['present']} "
            f"mode={qbt_pw['mode']}",
            f"- Proxy secrets: all_present={px['all_present']} "
            f"modes_private={px['modes_private']}",
            f"- qBittorrent config: present={qbt['present']} mode={qbt['mode']} "
            f"password_configured={qbt['password_configured']} "
            f"migration_version={qbt['migration_version']} "
            f"problems={qbt['problem_count']}",
            f"- GeoIP DB: exists={geoip['exists']} fresh={geoip['fresh']} "
            f"age_days={geoip['age_days']}",
            f"- LaunchAgent: installed={launchd['installed']} "
            f"loaded={launchd['loaded']} path_matches={launchd['path_matches']}",
            "",
        ]
    )
    comp = snapshot.get("compose_summary")
    lines.append("## Compose Summary")
    if comp:
        lines.append(
            f"- Profile: {comp['profile']} | proxy_enabled={comp['proxy_enabled']} "
            f"| services={', '.join(comp['active_services'])}"
        )
        for svc_name, svc in comp["services"].items():
            lines.append(
                f"  - {svc_name}: image={svc['image']} restart={svc['restart']} "
                f"read_only={svc['read_only']} network_mode={svc['network_mode']} "
                f"cap_add={svc['cap_add']} ports={svc['published_ports']}"
            )
    else:
        lines.append("- unavailable")
    lines.extend(["", "## Containers"])
    if snapshot["containers"]:
        for c in snapshot["containers"]:
            lines.append(
                f"- {c['service']}: status={c['status']} health={c['health']} "
                f"exit={c['exit_code']} restarts={c['restart_count']} "
                f"image_id={c['image_id']}"
            )
    else:
        lines.append("- none")
    lines.extend(["", "## Images"])
    if snapshot["images"]:
        for img in snapshot["images"]:
            lines.append(
                f"- {img['image']}: present={img['present']} "
                f"id={img['id']} digest={img['digest']}"
            )
    else:
        lines.append("- unavailable")
    chk = snapshot["check"]
    lines.extend(["", "## Connection Check"])
    if chk.get("ran"):
        lines.append(
            f"- Verdict: {chk.get('verdict')} (exit {chk.get('exit_code')})"
        )
        for line in chk.get("lines") or []:
            lines.append(f"  {line}")
    else:
        lines.append(f"- Not run ({chk.get('reason', 'unknown')})")
    lines.extend(["", "## Recent Monitor Log"])
    if snapshot["monitor_log"]:
        for line in snapshot["monitor_log"]:
            lines.append(f"  {line}")
    else:
        lines.append("- empty or missing")
    return "\n".join(lines) + "\n"


def _write_diagnostic_output_file(path_str: str, content: str) -> Path:
    dest = Path(path_str).expanduser()
    if dest.is_symlink():
        raise ValueError(f"refusing to write diagnostics to a symbolic link: {dest}")
    if dest.is_dir():
        raise ValueError(f"diagnostic output path is a directory: {dest}")
    _atomic_write_private(dest, content.encode("utf-8"), mode=0o600)
    return dest


def manage_diagnose(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    include_check = False
    include_ips = False
    as_json = False
    output_path: str | None = None
    log_lines = DIAGNOSE_DEFAULT_LOG_LINES

    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg in ("-h", "--help"):
            print(
                "Usage: gluetun-stack diagnose [--check] [--include-ips] "
                "[--json] [--output PATH] [--log-lines N]\n\n"
                "Collect a read-only, redacted troubleshooting report.\n"
                "Secrets, passwords, cookies, tokens, and private paths are "
                "always redacted.\n"
                "Public IP addresses are redacted unless --include-ips is passed."
            )
            return 0
        if arg == "--check":
            include_check = True
            idx += 1
        elif arg == "--include-ips":
            include_ips = True
            idx += 1
        elif arg == "--json":
            as_json = True
            idx += 1
        elif arg == "--output":
            if idx + 1 >= len(argv) or not argv[idx + 1]:
                raise ValueError("--output requires a file path")
            output_path = argv[idx + 1]
            idx += 2
        elif arg == "--log-lines":
            if idx + 1 >= len(argv):
                raise ValueError("--log-lines requires an integer")
            try:
                parsed = int(argv[idx + 1])
            except ValueError as exc:
                raise ValueError("--log-lines must be an integer") from exc
            if parsed < 0 or parsed > DIAGNOSE_MAX_LOG_LINES:
                raise ValueError(
                    f"--log-lines must be between 0 and {DIAGNOSE_MAX_LOG_LINES}"
                )
            log_lines = parsed
            idx += 2
        else:
            raise ValueError(f"unknown diagnose option: {arg}")

    snapshot = collect_diagnostics(
        code_dir,
        state_dir,
        include_check=include_check,
        include_ips=include_ips,
        log_lines=log_lines,
    )
    if as_json:
        rendered = json.dumps(snapshot, indent=2, sort_keys=True) + "\n"
        # Every string inside `snapshot` already passed through
        # `redact_diagnostic_data`; scrub only exact secret literals here so
        # regexes like Set-Cookie cannot consume JSON delimiters or quotes.
        for secret in sorted(
            _collect_local_secret_scrub_values(state_dir), key=len, reverse=True
        ):
            if secret and len(secret) >= 6 and secret in rendered:
                rendered = rendered.replace(secret, "<REDACTED_SECRET>")
    else:
        rendered = redact_diagnostic_text(
            format_diagnostics_text(snapshot),
            redact_ips=not include_ips,
            path_replacements=_build_diagnostic_path_replacements(
                code_dir, state_dir
            ),
            secret_literals=_collect_local_secret_scrub_values(state_dir),
        )
        if not rendered.endswith("\n"):
            rendered += "\n"
    if output_path is not None:
        written = _write_diagnostic_output_file(output_path, rendered)
        if as_json:
            print(
                json.dumps(
                    {
                        "schema_version": SCHEMA_VERSION,
                        "output_path": str(written),
                        "ips_redacted": not include_ips,
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            print(f"PASS: wrote redacted diagnostics to {written}")
        return 0
    sys.stdout.write(rendered)
    return 0


# --------------------------------------------------------------------------
# Guided container image updates (`gluetun-stack upgrade-images`)
# --------------------------------------------------------------------------

UPGRADE_PULL_TIMEOUT_SECONDS = 600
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
        _build_diagnostic_path_replacements(code_dir, state_dir)
        if code_dir is not None and state_dir is not None
        else ()
    )
    secret_literals = (
        _collect_local_secret_scrub_values(state_dir)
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


def _snapshot_qbt_config_files(state_dir: Path) -> dict[str, bytes | None]:
    config_dir = state_dir / QBT_CONFIG_ROOT / "qBittorrent/config"
    snapshot: dict[str, bytes | None] = {}
    for name in ("qBittorrent.conf", "qBittorrent_new.conf"):
        path = config_dir / name
        if not path.exists() and not path.is_symlink():
            snapshot[name] = None
            continue
        snapshot[name] = helpers.read_safe_bytes(
            path, max_bytes=helpers.MAX_QBT_CONFIG_BYTES
        )
    return snapshot


def _restore_qbt_config_files(
    state_dir: Path, snapshot: dict[str, bytes | None]
) -> bool:
    config_dir = state_dir / QBT_CONFIG_ROOT / "qBittorrent/config"
    if not config_dir.is_dir() or config_dir.is_symlink():
        return False
    try:
        dir_fd = helpers._open_dir_fd(config_dir)
    except (OSError, ValueError):
        return False
    try:
        for name, data in snapshot.items():
            if data is None:
                with suppress(FileNotFoundError):
                    os.unlink(name, dir_fd=dir_fd)
            else:
                helpers._atomic_replace_qbt_config(dir_fd, name, data)
    except (OSError, ValueError):
        return False
    else:
        return True
    finally:
        os.close(dir_fd)


def _acquire_lifecycle_fd9(state_dir: Path) -> int:
    guard = helpers.lifecycle_guard(state_dir, create=True)
    try:
        _acquire_lifecycle_flock(guard)
    except BaseException:
        os.close(guard)
        raise
    if guard != helpers.LIFECYCLE_DESCRIPTOR:
        os.dup2(guard, helpers.LIFECYCLE_DESCRIPTOR)
        os.close(guard)
    os.set_inheritable(helpers.LIFECYCLE_DESCRIPTOR, True)
    return helpers.LIFECYCLE_DESCRIPTOR


def _close_lifecycle_fd9() -> None:
    with suppress(OSError):
        os.close(helpers.LIFECYCLE_DESCRIPTOR)


def _stream_lifecycle_script(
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
    env = os.environ.copy()
    env.setdefault("NO_COLOR", "1")
    env.setdefault("COMPOSE_PROGRESS", "plain")
    env["STACK_LIFECYCLE_PID"] = str(os.getpid())
    if code_dir.resolve() != state_dir.resolve():
        env["GLUETUN_STACK_HOME"] = str(state_dir)
    if extra_env:
        env.update(extra_env)
    pass_fds: tuple[int, ...] = (helpers.LIFECYCLE_DESCRIPTOR,) if pass_fd9 else ()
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


def _tag_image_rollback(
    engine: str,
    name: str,
    endpoint: str,
    source_id: str,
    target_ref: str,
) -> bool:
    try:
        rc, _ = _run_verified_engine_capture(
            engine,
            name,
            endpoint,
            ["tag", source_id, target_ref],
            timeout=15.0,
            byte_limit=65536,
        )
    except (OSError, ValueError, helpers._CommandTimeout):
        return False
    return rc == 0


def _handoff_monitor_after_upgrade(
    code_dir: Path,
    state_dir: Path,
    *,
    runtime_json: str,
    vpn_mode: str,
    profile: str,
    proxy_enabled: bool,
    proxy_port: int,
    tracker_mode: str = helpers.DEFAULT_TRACKER_MODE,
    emit_to: Any,
    timeout_seconds: int = UPGRADE_MONITOR_HANDOFF_SECONDS,
) -> tuple[bool, bool, str | None]:
    """Launch monitor, release FD 9 as soon as monitor holds its guard, wait ready.

    Returns (monitor_ready, fd9_released, failure_message).
    """
    monitor_files = code_dir / "lib/monitor-files.py"
    monitor_dir = state_dir / ".monitor"
    try:
        prep_rc, _ = helpers._run_bounded(
            [sys.executable, str(monitor_files), str(monitor_dir), "prepare"],
            10.0,
            65536,
        )
    except (OSError, ValueError, helpers._CommandTimeout):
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
        s5_enabled, s5_port = helpers.resolve_socks5_config(
            env_file_path, proxy_enabled=proxy_enabled, proxy_port=proxy_port
        )
        mtu_val = helpers.resolve_wireguard_mtu(env_file_path)
    else:
        s5_enabled, s5_port, mtu_val = False, helpers.DEFAULT_VPN_SOCKS5_PORT, None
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
        live, pid, ready = _probe_monitor_live(state_dir)
        if live and pid == launched.pid:
            if not fd9_released:
                _close_lifecycle_fd9()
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

    live, pid, ready = _probe_monitor_live(state_dir)
    if live and pid == launched.pid and not fd9_released:
        _close_lifecycle_fd9()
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


def _no_rollback() -> dict[str, Any]:
    return {
        "attempted": False,
        "tags_restored": False,
        "config_restored": None,
        "verified_running": False,
    }


def _upgrade_fail_result(
    stage: str,
    category: str,
    summary: str,
    hint: str,
    *,
    pull_only: bool,
    was_running: bool = False,
    profile: str | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "failed",
        "was_running": was_running,
        "pull_only": pull_only,
        "profile": profile,
        "images": [],
        "rollback": _no_rollback(),
        "failure": {
            "stage": stage,
            "category": category,
            "summary": summary,
            "hint": hint,
            "matched_lines": [],
        },
    }


def upgrade_images(
    code_dir: Path,
    state_dir: Path,
    *,
    pull_only: bool = False,
    emit_to: Any = None,
) -> tuple[int, dict[str, Any]]:
    """Pull latest images, restart running stack under verification, or roll back."""
    monitor_disabled_by_caller = os.environ.get("MONITOR_DISABLE", "0") == "1"
    active_proc: list[subprocess.Popen[str] | None] = [None]
    interrupted_sig: list[int | None] = [None]

    def _on_signal(signum: int, _frame: Any) -> None:
        interrupted_sig[0] = signum
        proc = active_proc[0]
        if proc is not None and proc.poll() is None:
            with suppress(OSError):
                proc.terminate()

    prev_sigint = signal.getsignal(signal.SIGINT)
    prev_sigterm = signal.getsignal(signal.SIGTERM)

    fd9_held = False
    try:
        _acquire_lifecycle_fd9(state_dir)
        fd9_held = True
    except (OSError, ValueError) as exc:
        return 1, _upgrade_fail_result(
            "lock",
            "lock_contention",
            str(exc),
            "Wait for the active stack operation to finish and retry.",
            pull_only=pull_only,
        )

    try:
        signal.signal(signal.SIGINT, _on_signal)
        signal.signal(signal.SIGTERM, _on_signal)

        env_file = state_dir / ".env"
        if not env_file.is_file() or env_file.is_symlink():
            return 1, _upgrade_fail_result(
                "preflight",
                "config_missing",
                ".env is missing or unsafe",
                "Run `gluetun-stack init` or copy .env.example first.",
                pull_only=pull_only,
            )

        runtime_record = helpers.runtime_load(state_dir / ".runtime.json")
        if runtime_record is None:
            return 1, _upgrade_fail_result(
                "preflight",
                "runtime_missing",
                "no saved runtime in .runtime.json",
                "Run `./start-stack.sh` with your runtime flags first.",
                pull_only=pull_only,
            )

        engine = runtime_record["engine"]
        name = runtime_record["name"]
        endpoint = runtime_record["endpoint"]
        runtime_json = json.dumps(runtime_record, separators=(",", ":"))

        # Validate runtime security policy before pulling or stopping anything.
        if emit_to is not None:
            emit_to.write("Validating pinned container runtime...\n")
            emit_to.flush()
        status_probe = _probe_engine_running_containers(
            engine, name, expected_endpoint=endpoint
        )
        if not status_probe[0]:
            return 1, _upgrade_fail_result(
                "preflight",
                "runtime_unavailable",
                f"pinned {engine} target ({name}) is unavailable or failed preflight",
                "Start the container VM and confirm it passes policy checks.",
                pull_only=pull_only,
            )
        docker_ver_err = verify_pinned_docker_version(
            _run_verified_engine_capture, engine, name, endpoint
        )
        if docker_ver_err is not None:
            return 1, _upgrade_fail_result(
                "preflight",
                "docker_version",
                docker_ver_err,
                "Upgrade Docker Engine to 28.0 or newer.",
                pull_only=pull_only,
            )

        profile, proxy_enabled, proxy_port = helpers.resolve_stack_topology(
            env_file, environ={}
        )
        tracker_mode = helpers.resolve_tracker_mode(env_file, environ={})
        trackers_sync_enabled = profile == "full" and tracker_mode == "public"
        active_services = helpers.active_stack_services(
            profile=profile,
            proxy_enabled=proxy_enabled,
            trackers_sync_enabled=trackers_sync_enabled,
        )
        vpn_mode = helpers.dotenv_value(env_file, "VPN_MODE") or "port-forwarding"
        upgrade_notes: list[str] = []
        if profile == "full" and tracker_mode == "private":
            upgrade_notes.append(
                "Private tracker reminder: private trackers may take days or "
                "weeks to whitelist a newly released qBittorrent version; check "
                "your tracker allowlists or roll back if needed."
            )
            if emit_to is not None:
                emit_to.write(f"Note: {upgrade_notes[0]}\n")
                emit_to.flush()

        compose_cfg = _compose_config_json(code_dir, state_dir, runtime_record)
        if compose_cfg is None:
            return 1, _upgrade_fail_result(
                "preflight",
                "compose_config",
                "could not render Compose configuration",
                "Run `./stack-compose.sh config` to inspect the error.",
                pull_only=pull_only,
                profile=profile,
            )

        services_cfg = compose_cfg.get("services") or {}
        image_services: dict[str, list[str]] = {}
        image_order: list[str] = []
        for svc_name in active_services:
            svc_cfg = (
                services_cfg.get(svc_name) if isinstance(services_cfg, dict) else None
            )
            if not isinstance(svc_cfg, dict):
                continue
            img_ref = svc_cfg.get("image")
            if isinstance(img_ref, str) and img_ref:
                if img_ref not in image_services:
                    image_services[img_ref] = []
                    image_order.append(img_ref)
                image_services[img_ref].append(svc_name)

        # Capture current container image IDs & local tag state before pulling.
        containers = _collect_container_inventory(
            code_dir, state_dir, runtime_record, active_services
        )
        running_by_service = {
            c["service"]: c for c in containers if c.get("running")
        }
        was_running = bool(running_by_service)

        before_map: dict[str, dict[str, Any]] = {}
        for img_ref in image_order:
            tag_state = _inspect_image_state(engine, name, endpoint, img_ref)
            running_ids = [
                running_by_service[s]["image_id"]
                for s in image_services[img_ref]
                if s in running_by_service and running_by_service[s].get("image_id")
            ]
            rollback_id = running_ids[0] if running_ids else tag_state["id"]
            before_digest = (
                _inspect_image_id_digest(engine, name, endpoint, rollback_id, img_ref)
                if rollback_id and rollback_id != tag_state["id"]
                else tag_state["digest"]
            )
            before_map[img_ref] = {
                "before_id": rollback_id,
                "before_digest": before_digest,
                "tag_id_before_pull": tag_state["id"],
                "running_ids": running_ids,
            }

        emit_progress_event("upgrade", "pull", "Pulling latest container images")
        if emit_to is not None:
            emit_to.write("Pulling latest container images...\n")
            emit_to.flush()
        pull_rc, pull_out = _stream_lifecycle_script(
            code_dir / "stack-compose.sh",
            ["pull"],
            code_dir=code_dir,
            state_dir=state_dir,
            timeout=UPGRADE_PULL_TIMEOUT_SECONDS,
            emit_to=emit_to,
            active_proc_holder=active_proc,
        )
        if interrupted_sig[0] is not None:
            return 128 + interrupted_sig[0], _upgrade_fail_result(
                "pull",
                "interrupted",
                "image update interrupted during pull",
                "Running containers were left untouched.",
                pull_only=pull_only,
                was_running=was_running,
                profile=profile,
            )
        if pull_rc != 0:
            return 1, {
                "schema_version": SCHEMA_VERSION,
                "status": "failed",
                "was_running": was_running,
                "pull_only": pull_only,
                "profile": profile,
                "images": [],
                "rollback": _no_rollback(),
                "failure": classify_upgrade_failure(
                    pull_out, stage="pull", code_dir=code_dir, state_dir=state_dir
                ),
            }

        entries: list[dict[str, Any]] = []
        any_changed = False
        for img_ref in image_order:
            after_state = _inspect_image_state(engine, name, endpoint, img_ref)
            before_info = before_map[img_ref]
            after_id = after_state["id"]
            running_drift = any(
                rid != after_id for rid in before_info["running_ids"]
            )
            changed = (
                after_id != before_info["before_id"]
                or running_drift
            )
            if changed:
                any_changed = True
            entries.append(
                {
                    "image": img_ref,
                    "services": image_services[img_ref],
                    "before_id": before_info["before_id"],
                    "before_digest": before_info["before_digest"],
                    "after_id": after_id,
                    "after_digest": after_state["digest"],
                    "changed": changed,
                }
            )

        if pull_only or not was_running:
            return 0, {
                "schema_version": SCHEMA_VERSION,
                "status": "pulled" if any_changed else "up_to_date",
                "was_running": was_running,
                "pull_only": pull_only,
                "profile": profile,
                "tracker_mode": tracker_mode,
                "notes": upgrade_notes,
                "images": entries,
                "rollback": {
                    "attempted": False,
                    "tags_restored": False,
                    "config_restored": None,
                    "verified_running": False,
                },
                "failure": None,
            }

        if not any_changed:
            if emit_to is not None:
                emit_to.write(
                    "PASS: all running container images are already up to date\n"
                )
                emit_to.flush()
            return 0, {
                "schema_version": SCHEMA_VERSION,
                "status": "up_to_date",
                "was_running": True,
                "pull_only": False,
                "profile": profile,
                "tracker_mode": tracker_mode,
                "notes": upgrade_notes,
                "images": entries,
                "rollback": {
                    "attempted": False,
                    "tags_restored": False,
                    "config_restored": None,
                    "verified_running": False,
                },
                "failure": None,
            }

        # Ordered stop of the currently running stack.
        emit_progress_event("upgrade", "stop", "Stopping running stack")
        if emit_to is not None:
            emit_to.write("Stopping running stack before applying updated images...\n")
            emit_to.flush()
        stop_rc, stop_out = _stream_lifecycle_script(
            code_dir / "stop-stack.sh",
            [],
            code_dir=code_dir,
            state_dir=state_dir,
            timeout=UPGRADE_STOP_TIMEOUT_SECONDS,
            emit_to=emit_to,
            active_proc_holder=active_proc,
        )
        if stop_rc not in (0, 2):
            return 1, {
                "schema_version": SCHEMA_VERSION,
                "status": "failed",
                "was_running": True,
                "pull_only": False,
                "profile": profile,
                "images": entries,
                "rollback": {
                    "attempted": False,
                    "tags_restored": False,
                    "config_restored": None,
                    "verified_running": False,
                },
                "failure": classify_upgrade_failure(
                    stop_out, stage="stop", code_dir=code_dir, state_dir=state_dir
                ),
            }

        # Snapshot qBittorrent config after ordered flush before new images start.
        qbt_snapshot: dict[str, bytes | None] | None = None
        if profile == "full":
            with suppress(OSError, ValueError):
                qbt_snapshot = _snapshot_qbt_config_files(state_dir)

        if interrupted_sig[0] is not None:
            tags_restored = True
            for entry in entries:
                if (
                    entry["changed"]
                    and entry["before_id"]
                    and not _tag_image_rollback(
                        engine, name, endpoint, entry["before_id"], entry["image"]
                    )
                ):
                    tags_restored = False
            return 128 + interrupted_sig[0], {
                "schema_version": SCHEMA_VERSION,
                "status": "failed",
                "was_running": True,
                "pull_only": False,
                "profile": profile,
                "images": entries,
                "rollback": {
                    "attempted": True,
                    "tags_restored": tags_restored,
                    "config_restored": None,
                    "verified_running": False,
                },
                "failure": {
                    "stage": "stop",
                    "category": "interrupted",
                    "summary": "image update interrupted before starting new images",
                    "hint": "Previous image tags were restored; stack remains stopped.",
                    "matched_lines": [],
                },
            }

        # Verified start on updated images (MONITOR_DISABLE=1 while FD 9 is held).
        emit_progress_event("upgrade", "start", "Starting updated stack and verifying")
        if emit_to is not None:
            emit_to.write("Starting updated stack and running live verification...\n")
            emit_to.flush()
        start_rc, start_out = _stream_lifecycle_script(
            code_dir / "start-stack.sh",
            [],
            code_dir=code_dir,
            state_dir=state_dir,
            extra_env={"MONITOR_DISABLE": "1"},
            timeout=UPGRADE_START_TIMEOUT_SECONDS,
            emit_to=emit_to,
            active_proc_holder=active_proc,
        )

        failure_info: dict[str, Any] | None = None
        if start_rc == 0 and interrupted_sig[0] is None:
            if monitor_disabled_by_caller:
                return 0, {
                    "schema_version": SCHEMA_VERSION,
                    "status": "upgraded",
                    "was_running": True,
                    "pull_only": False,
                    "profile": profile,
                    "images": entries,
                    "rollback": {
                        "attempted": False,
                        "tags_restored": False,
                        "config_restored": None,
                        "verified_running": False,
                    },
                    "failure": None,
                }
            mon_ok, released, mon_err = _handoff_monitor_after_upgrade(
                code_dir,
                state_dir,
                runtime_json=runtime_json,
                vpn_mode=vpn_mode,
                profile=profile,
                proxy_enabled=proxy_enabled,
                proxy_port=proxy_port,
                tracker_mode=tracker_mode,
                emit_to=emit_to,
            )
            if released:
                fd9_held = False
            if mon_ok:
                return 0, {
                    "schema_version": SCHEMA_VERSION,
                    "status": "upgraded",
                    "was_running": True,
                    "pull_only": False,
                    "profile": profile,
                    "tracker_mode": tracker_mode,
                    "notes": upgrade_notes,
                    "images": entries,
                    "rollback": {
                        "attempted": False,
                        "tags_restored": False,
                        "config_restored": None,
                        "verified_running": False,
                    },
                    "failure": None,
                }
            # Monitor failed its initial check on the upgraded stack: check if
            # containers are still intact; if not, re-acquire lock and roll back.
            post_containers = _collect_container_inventory(
                code_dir, state_dir, runtime_record, active_services
            )
            all_running = bool(post_containers) and all(
                c.get("running") for c in post_containers
            )
            if all_running:
                return 0, {
                    "schema_version": SCHEMA_VERSION,
                    "status": "upgraded",
                    "was_running": True,
                    "pull_only": False,
                    "profile": profile,
                    "images": entries,
                    "rollback": {
                        "attempted": False,
                        "tags_restored": False,
                        "config_restored": None,
                        "verified_running": False,
                    },
                    "failure": {
                        "stage": "monitor",
                        "category": "monitor_not_ready",
                        "summary": mon_err or "monitor did not reach ready state",
                        "hint": "Check `.monitor/monitor.log` for details.",
                        "matched_lines": [],
                    },
                }
            failure_info = classify_upgrade_failure(
                mon_err or "monitor exited and tore down upgraded stack",
                stage="monitor",
                code_dir=code_dir,
                state_dir=state_dir,
            )
            if not fd9_held:
                with suppress(OSError, ValueError):
                    _acquire_lifecycle_fd9(state_dir)
                    fd9_held = True
        else:
            failure_info = classify_upgrade_failure(
                start_out,
                stage="verify",
                code_dir=code_dir,
                state_dir=state_dir,
            )

        # Roll back changed image tags and qBittorrent config snapshot.
        if emit_to is not None:
            emit_to.write(
                "\nWARN: upgraded stack failed verification; rolling back images...\n"
            )
            emit_to.flush()
        tags_restored = True
        for entry in entries:
            if (
                entry["changed"]
                and entry["before_id"]
                and not _tag_image_rollback(
                    engine, name, endpoint, entry["before_id"], entry["image"]
                )
            ):
                tags_restored = False

        config_restored: bool | None = None
        if qbt_snapshot is not None:
            config_restored = _restore_qbt_config_files(state_dir, qbt_snapshot)

        if interrupted_sig[0] is not None:
            return 128 + interrupted_sig[0], {
                "schema_version": SCHEMA_VERSION,
                "status": "failed",
                "was_running": True,
                "pull_only": False,
                "profile": profile,
                "images": entries,
                "rollback": {
                    "attempted": True,
                    "tags_restored": tags_restored,
                    "config_restored": config_restored,
                    "verified_running": False,
                },
                "failure": failure_info,
            }

        if not tags_restored:
            return 1, {
                "schema_version": SCHEMA_VERSION,
                "status": "failed",
                "was_running": True,
                "pull_only": False,
                "profile": profile,
                "images": entries,
                "rollback": {
                    "attempted": True,
                    "tags_restored": False,
                    "config_restored": config_restored,
                    "verified_running": False,
                },
                "failure": failure_info,
            }

        rb_rc, _ = _stream_lifecycle_script(
            code_dir / "start-stack.sh",
            [],
            code_dir=code_dir,
            state_dir=state_dir,
            extra_env={"MONITOR_DISABLE": "1"},
            timeout=UPGRADE_START_TIMEOUT_SECONDS,
            emit_to=emit_to,
            active_proc_holder=active_proc,
        )
        if rb_rc == 0:
            if not monitor_disabled_by_caller:
                _, released, _ = _handoff_monitor_after_upgrade(
                    code_dir,
                    state_dir,
                    runtime_json=runtime_json,
                    vpn_mode=vpn_mode,
                    profile=profile,
                    proxy_enabled=proxy_enabled,
                    proxy_port=proxy_port,
                    tracker_mode=tracker_mode,
                    emit_to=emit_to,
                )
                if released:
                    fd9_held = False
            return 1, {
                "schema_version": SCHEMA_VERSION,
                "status": "rolled_back",
                "was_running": True,
                "pull_only": False,
                "profile": profile,
                "images": entries,
                "rollback": {
                    "attempted": True,
                    "tags_restored": True,
                    "config_restored": config_restored,
                    "verified_running": True,
                },
                "failure": failure_info,
            }
        return 1, {
            "schema_version": SCHEMA_VERSION,
            "status": "failed",
            "was_running": True,
            "pull_only": False,
            "profile": profile,
            "images": entries,
            "rollback": {
                "attempted": True,
                "tags_restored": True,
                "config_restored": config_restored,
                "verified_running": False,
            },
            "failure": failure_info,
        }
    finally:
        signal.signal(signal.SIGINT, prev_sigint)
        signal.signal(signal.SIGTERM, prev_sigterm)
        if fd9_held:
            _close_lifecycle_fd9()


def _format_upgrade_result_human(result: dict[str, Any]) -> str:
    lines = [f"Image update status: {result['status']}"]
    for img in result.get("images") or []:
        before = img.get("before_digest") or img.get("before_id") or "absent"
        after = img.get("after_digest") or img.get("after_id") or "absent"
        marker = "changed" if img.get("changed") else "unchanged"
        lines.append(f"  - {img['image']} ({marker}): {before} -> {after}")
    failure = result.get("failure")
    if isinstance(failure, dict):
        lines.append(
            f"FAIL: [{failure.get('category', 'unknown')}] {failure.get('summary', '')}"
        )
        if failure.get("hint"):
            lines.append(f"Hint: {failure['hint']}")
        for line in failure.get("matched_lines") or []:
            lines.append(f"  {line}")
    rb = result.get("rollback")
    if isinstance(rb, dict) and rb.get("attempted"):
        lines.append(
            "Rollback: "
            f"tags_restored={rb.get('tags_restored')} "
            f"config_restored={rb.get('config_restored')} "
            f"verified_running={rb.get('verified_running')}"
        )
    for note in result.get("notes") or []:
        lines.append(f"Note: {note}")
    return "\n".join(lines) + "\n"


def manage_upgrade_images(
    code_dir: Path, state_dir: Path, argv: list[str]
) -> int:
    pull_only = False
    as_json = False
    for arg in argv:
        if arg in ("-h", "--help"):
            print(
                "Usage: gluetun-stack upgrade-images [--pull-only] [--json]\n\n"
                "Pull latest container images through the pinned runtime under\n"
                "lifecycle.guard. When the stack is running, stops in order,\n"
                "restarts with full verification, and automatically rolls back\n"
                "image tags and qBittorrent.conf if post-upgrade checks fail."
            )
            return 0
        if arg == "--pull-only":
            pull_only = True
        elif arg == "--json":
            as_json = True
        else:
            raise ValueError(f"unknown upgrade-images option: {arg}")

    emit_to = sys.stderr if as_json else sys.stdout
    rc, result = upgrade_images(
        code_dir, state_dir, pull_only=pull_only, emit_to=emit_to
    )
    if as_json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        sys.stdout.write(_format_upgrade_result_human(result))
    return rc


# --------------------------------------------------------------------------
# Fail-closed VPN reconnect / exit-IP rotation (`gluetun-stack reconnect`)
# --------------------------------------------------------------------------

_RECONNECT_MANAGED_KEYS = (
    "VPN_MODE",
    "VPN_PORT_FORWARDING",
    "PORT_FORWARD_ONLY",
    "SECURE_CORE_ONLY",
    "SERVER_COUNTRIES",
)


def _read_current_exit_ip(state_dir: Path) -> str | None:
    """Return the last recorded exit IP from status.json or state/ip."""
    status_path = state_dir / ".monitor/status.json"
    if status_path.is_file() and not status_path.is_symlink():
        with suppress(OSError, ValueError, json.JSONDecodeError):
            data = json.loads(status_path.read_text(encoding="utf-8"))
            vpn = data.get("vpn") if isinstance(data, dict) else None
            raw_ip = vpn.get("exit_ip") if isinstance(vpn, dict) else None
            if isinstance(raw_ip, str) and raw_ip.strip():
                return raw_ip.strip()
    ip_path = state_dir / "state/ip"
    if ip_path.is_file() and not ip_path.is_symlink():
        with suppress(OSError, ValueError):
            raw_ip = ip_path.read_text(encoding="utf-8").strip()
            if raw_ip:
                return raw_ip
    return None


def _reconnect_result(
    *,
    status: str,
    previous_exit_ip: str | None = None,
    exit_ip: str | None = None,
    ip_changed: bool | None = None,
    mode: str | None = None,
    countries: list[str] | None = None,
    previous_mode: str | None = None,
    previous_countries: list[str] | None = None,
    tracker_mode: str | None = None,
    previous_tracker_mode: str | None = None,
    loaded_torrents_count: int | None = None,
    warnings: list[str] | None = None,
    config_changed: bool = False,
    reverted_config: bool = False,
    cancelled: bool = False,
    error: str | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "previous_exit_ip": previous_exit_ip,
        "exit_ip": exit_ip,
        "ip_changed": ip_changed,
        "mode": mode,
        "countries": countries if countries is not None else [],
        "previous_mode": previous_mode,
        "previous_countries": (
            previous_countries if previous_countries is not None else []
        ),
        "tracker_mode": tracker_mode,
        "previous_tracker_mode": previous_tracker_mode,
        "loaded_torrents_count": loaded_torrents_count,
        "warnings": warnings if warnings is not None else [],
        "config_changed": config_changed,
        "reverted_config": reverted_config,
        "cancelled": cancelled,
        "error": error,
    }


def _snapshot_url_trackers_cache(state_dir: Path) -> bytes | None:
    cache_path = state_dir / QBT_CONFIG_ROOT / helpers.ADDITIONAL_TRACKERS_URL_CACHE_REL
    if not cache_path.exists() and not cache_path.is_symlink():
        return None
    with suppress(OSError, ValueError):
        return helpers.read_safe_bytes(
            cache_path, max_bytes=helpers.MAX_QBT_CONFIG_BYTES
        )
    return None


def _restore_url_trackers_cache(state_dir: Path, payload: bytes | None) -> None:
    cache_path = state_dir / QBT_CONFIG_ROOT / helpers.ADDITIONAL_TRACKERS_URL_CACHE_REL
    if payload is None:
        with suppress(FileNotFoundError, OSError):
            cache_path.unlink()
        return
    with suppress(OSError, ValueError):
        cache_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _atomic_write_private(cache_path, payload, mode=0o600)


def reconnect_stack(
    code_dir: Path,
    state_dir: Path,
    *,
    vpn_mode: str | None = None,
    countries: str | None = None,
    cities: str | None = None,
    hostnames: str | None = None,
    wireguard_mtu: str | None = None,
    exclude_current: bool = False,
    tracker_mode: str | None = None,
    emit_to: Any = None,
) -> tuple[int, dict[str, Any]]:
    """Perform an ordered stop and verified start under lifecycle.guard.

    Optionally switches VPN_MODE and/or SERVER_COUNTRIES atomically. On a
    failed or cancelled start after modifying .env, reverts .env to the prior
    known-good managed keys and leaves the stack safely stopped.
    """
    monitor_disabled_by_caller = os.environ.get("MONITOR_DISABLE", "0") == "1"
    phase: list[str] = ["stop"]
    active_proc: list[subprocess.Popen[str] | None] = [None]
    interrupted_sig: list[int | None] = [None]

    def _on_signal(signum: int, _frame: Any) -> None:
        interrupted_sig[0] = signum
        proc = active_proc[0]
        if phase[0] == "start" and proc is not None and proc.poll() is None:
            with suppress(OSError, ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            if proc.poll() is None:
                with suppress(OSError):
                    proc.terminate()

    prev_sigint = signal.getsignal(signal.SIGINT)
    prev_sigterm = signal.getsignal(signal.SIGTERM)

    fd9_held = False
    try:
        _acquire_lifecycle_fd9(state_dir)
        fd9_held = True
    except (OSError, ValueError) as exc:
        return 1, _reconnect_result(status="failed", error=str(exc))

    try:
        signal.signal(signal.SIGINT, _on_signal)
        signal.signal(signal.SIGTERM, _on_signal)

        env_file = state_dir / ".env"
        if not env_file.is_file() or env_file.is_symlink():
            return 1, _reconnect_result(
                status="failed",
                error=".env is missing or unsafe",
            )

        runtime_record = helpers.runtime_load(state_dir / ".runtime.json")
        if runtime_record is None:
            return 1, _reconnect_result(
                status="failed",
                error="no saved runtime in .runtime.json",
            )

        engine = runtime_record["engine"]
        name = runtime_record["name"]
        endpoint = runtime_record["endpoint"]
        runtime_json = json.dumps(runtime_record, separators=(",", ":"))

        status_probe = _probe_engine_running_containers(
            engine, name, expected_endpoint=endpoint
        )
        if not status_probe[0]:
            return 1, _reconnect_result(
                status="failed",
                error=(
                    f"pinned {engine} target ({name}) is unavailable "
                    "or failed preflight"
                ),
            )
        docker_ver_err = verify_pinned_docker_version(
            _run_verified_engine_capture, engine, name, endpoint
        )
        if docker_ver_err is not None:
            return 1, _reconnect_result(status="failed", error=docker_ver_err)

        profile, proxy_enabled, proxy_port = helpers.resolve_stack_topology(
            env_file, environ={}
        )
        previous_tracker_mode = helpers.resolve_tracker_mode(env_file, environ={})
        prev_trackers_sync_enabled = (
            profile == "full" and previous_tracker_mode == "public"
        )
        active_services = helpers.active_stack_services(
            profile=profile,
            proxy_enabled=proxy_enabled,
            trackers_sync_enabled=prev_trackers_sync_enabled,
        )

        # Ensure the stack is actually active before stopping/reconnecting.
        containers = _collect_container_inventory(
            code_dir, state_dir, runtime_record, active_services
        )
        any_running = any(c.get("running") for c in containers)
        monitor_live = _probe_monitor_live(state_dir)[0]
        if not any_running and not monitor_live:
            return 1, _reconnect_result(
                status="not_running",
                error="stack is not running; run 'gluetun-stack start' instead",
            )

        previous_managed_env: dict[str, str] = {}
        for key in _RECONNECT_MANAGED_KEYS:
            val = helpers.dotenv_value(env_file, key)
            if val is not None:
                previous_managed_env[key] = val

        previous_mode = previous_managed_env.get("VPN_MODE") or "port-forwarding"
        previous_countries = previous_managed_env.get("SERVER_COUNTRIES") or ""
        prev_country_list = helpers.split_countries(previous_countries)

        try:
            validated_mode = (
                _validate_config_value(
                    "VPN_MODE", vpn_mode, code_dir=code_dir, state_dir=state_dir
                )
                if vpn_mode is not None
                else None
            )
            validated_countries = (
                _validate_config_value(
                    "SERVER_COUNTRIES",
                    countries,
                    code_dir=code_dir,
                    state_dir=state_dir,
                )
                if countries is not None
                else None
            )
            validated_tracker_mode = (
                _validate_config_value(
                    "TRACKER_MODE",
                    tracker_mode,
                    code_dir=code_dir,
                    state_dir=state_dir,
                )
                if tracker_mode is not None
                else None
            )
            validated_cities = (
                _validate_config_value(
                    "SERVER_CITIES",
                    cities,
                    code_dir=code_dir,
                    state_dir=state_dir,
                )
                if cities is not None
                else None
            )
            validated_hostnames = (
                _validate_config_value(
                    "SERVER_HOSTNAMES",
                    hostnames,
                    code_dir=code_dir,
                    state_dir=state_dir,
                )
                if hostnames is not None
                else None
            )
            validated_mtu = (
                _validate_config_value(
                    "WIREGUARD_MTU",
                    wireguard_mtu,
                    code_dir=code_dir,
                    state_dir=state_dir,
                )
                if wireguard_mtu is not None
                else None
            )
        except ValueError as exc:
            return 1, _reconnect_result(
                status="failed",
                previous_mode=previous_mode,
                previous_countries=prev_country_list,
                mode=previous_mode,
                countries=prev_country_list,
                previous_tracker_mode=previous_tracker_mode,
                tracker_mode=previous_tracker_mode,
                error=str(exc),
            )

        if profile == "vpn-only" and validated_mode == "port-forwarding":
            return 1, _reconnect_result(
                status="failed",
                previous_mode=previous_mode,
                previous_countries=prev_country_list,
                mode=previous_mode,
                countries=prev_country_list,
                previous_tracker_mode=previous_tracker_mode,
                tracker_mode=previous_tracker_mode,
                error=(
                    "VPN_MODE=port-forwarding is unsupported in "
                    "STACK_PROFILE=vpn-only; use port-forwarding-off or secure-core"
                ),
            )

        target_mode = validated_mode or previous_mode
        target_countries = (
            validated_countries
            if validated_countries is not None
            else previous_countries
        )
        target_tracker_mode = validated_tracker_mode or previous_tracker_mode
        target_country_list = helpers.split_countries(target_countries)
        prev_cities_raw = helpers.dotenv_value(env_file, "SERVER_CITIES")
        prev_hostnames_raw = helpers.dotenv_value(env_file, "SERVER_HOSTNAMES")
        prev_mtu_raw = helpers.dotenv_value(env_file, "WIREGUARD_MTU")
        extra_env_updates: dict[str, str] = {}
        extra_env_removals: set[str] = set()
        if validated_cities is not None:
            if validated_cities == "":
                extra_env_removals.add("SERVER_CITIES")
            else:
                extra_env_updates["SERVER_CITIES"] = validated_cities
        if validated_hostnames is not None:
            if validated_hostnames == "":
                extra_env_removals.add("SERVER_HOSTNAMES")
            else:
                extra_env_updates["SERVER_HOSTNAMES"] = validated_hostnames
        if validated_mtu is not None:
            if validated_mtu == "":
                extra_env_removals.add("WIREGUARD_MTU")
            else:
                extra_env_updates["WIREGUARD_MTU"] = validated_mtu
        extra_vpn_changed = bool(extra_env_updates or extra_env_removals)
        vpn_config_changed = (target_mode != previous_mode) or (
            target_countries != previous_countries
        )
        tracker_mode_changed = target_tracker_mode != previous_tracker_mode
        config_changed = vpn_config_changed or tracker_mode_changed or extra_vpn_changed
        target_trackers_sync_enabled = (
            profile == "full" and target_tracker_mode == "public"
        )
        target_services = helpers.active_stack_services(
            profile=profile,
            proxy_enabled=proxy_enabled,
            trackers_sync_enabled=target_trackers_sync_enabled,
        )
        previous_exit_ip = _read_current_exit_ip(state_dir)
        prev_tracker_raw = helpers.dotenv_value(env_file, "TRACKER_MODE")
        loaded_torrents_count: int | None = None
        transition_warnings: list[str] = []
        qbt_snapshot: dict[str, bytes | None] | None = None
        url_cache_snapshot: bytes | None = None

        if tracker_mode_changed and profile == "full":
            with suppress(OSError, ValueError, QbtClientError):
                pw = _read_qbt_password_secret(state_dir)
                with QbtLoopbackClient(port=TORRENT_WEBUI_PORT) as qbt_client:
                    qbt_client.login(pw)
                    loaded_items = qbt_client.fetch_torrents()
                    loaded_torrents_count = len(loaded_items)
            transition_warnings.extend(
                _tracker_mode_transition_warnings(
                    previous_tracker_mode,
                    target_tracker_mode,
                    loaded_torrents_count=loaded_torrents_count,
                )
            )
            if emit_to is not None:
                for warning_msg in transition_warnings:
                    emit_to.write(f"WARN: {warning_msg}\n")
                emit_to.flush()

        def _revert_env() -> bool:
            if not config_changed:
                return False
            ok = True
            if vpn_config_changed:
                try:
                    pf_prev, pf_only_prev, sc_only_prev = VPN_MODE_SWITCH_MAP.get(
                        previous_mode, VPN_MODE_SWITCH_MAP["port-forwarding"]
                    )
                    restore_map = {
                        "VPN_MODE": previous_managed_env.get("VPN_MODE", previous_mode),
                        "VPN_PORT_FORWARDING": previous_managed_env.get(
                            "VPN_PORT_FORWARDING", pf_prev
                        ),
                        "PORT_FORWARD_ONLY": previous_managed_env.get(
                            "PORT_FORWARD_ONLY", pf_only_prev
                        ),
                        "SECURE_CORE_ONLY": previous_managed_env.get(
                            "SECURE_CORE_ONLY", sc_only_prev
                        ),
                        "SERVER_COUNTRIES": previous_managed_env.get(
                            "SERVER_COUNTRIES", previous_countries
                        ),
                    }
                    helpers.write_managed_env(env_file, restore_map)
                except (OSError, ValueError):
                    ok = False
            if extra_vpn_changed:
                try:
                    restore_extra: dict[str, str] = {}
                    remove_extra: set[str] = set()
                    for k, prev_v in (
                        ("SERVER_CITIES", prev_cities_raw),
                        ("SERVER_HOSTNAMES", prev_hostnames_raw),
                        ("WIREGUARD_MTU", prev_mtu_raw),
                    ):
                        if k in extra_env_updates or k in extra_env_removals:
                            if prev_v is None:
                                remove_extra.add(k)
                            else:
                                restore_extra[k] = prev_v
                    if restore_extra or remove_extra:
                        _update_dotenv_keys(env_file, restore_extra, remove_extra)
                except (OSError, ValueError):
                    ok = False
            if tracker_mode_changed:
                try:
                    if prev_tracker_raw is None:
                        _update_dotenv_keys(env_file, {}, {"TRACKER_MODE"})
                    else:
                        _update_dotenv_keys(
                            env_file, {"TRACKER_MODE": prev_tracker_raw}, set()
                        )
                except (OSError, ValueError):
                    ok = False
                if qbt_snapshot is not None and not _restore_qbt_config_files(
                    state_dir, qbt_snapshot
                ):
                    ok = False
                _restore_url_trackers_cache(state_dir, url_cache_snapshot)
            return ok

        # Phase 1: Ordered stop (never interrupt teardown mid-flight).
        phase[0] = "stop"
        emit_progress_event("reconnect", "stop", "Stopping running stack")
        if emit_to is not None:
            emit_to.write("Stopping running stack before reconnecting...\n")
            emit_to.flush()
        stop_rc, stop_out = _stream_lifecycle_script(
            code_dir / "stop-stack.sh",
            [],
            code_dir=code_dir,
            state_dir=state_dir,
            timeout=UPGRADE_STOP_TIMEOUT_SECONDS,
            emit_to=emit_to,
            isolated_process_group=True,
            active_proc_holder=active_proc,
        )
        if stop_rc not in (0, 2):
            failure = classify_upgrade_failure(
                stop_out, stage="stop", code_dir=code_dir, state_dir=state_dir
            )
            return 1, _reconnect_result(
                status="failed",
                previous_exit_ip=previous_exit_ip,
                mode=previous_mode,
                countries=prev_country_list,
                previous_mode=previous_mode,
                previous_countries=prev_country_list,
                config_changed=False,
                reverted_config=False,
                error=failure["summary"],
            )
        if interrupted_sig[0] is not None:
            return 128 + interrupted_sig[0], _reconnect_result(
                status="cancelled",
                previous_exit_ip=previous_exit_ip,
                mode=previous_mode,
                countries=prev_country_list,
                previous_mode=previous_mode,
                previous_countries=prev_country_list,
                config_changed=False,
                reverted_config=False,
                cancelled=True,
                error="reconnect cancelled during stop; stack is safely stopped",
            )

        # Phase 2: Apply updated mode / countries / tracker mode before start.
        if tracker_mode_changed and profile == "full":
            with suppress(OSError, ValueError):
                qbt_snapshot = _snapshot_qbt_config_files(state_dir)
            url_cache_snapshot = _snapshot_url_trackers_cache(state_dir)
        combined_updates: dict[str, str] = {}
        combined_removals: set[str] = set()
        combined_managed: dict[str, str] | None = None
        if vpn_config_changed:
            pf, pf_only, sc_only = VPN_MODE_SWITCH_MAP[target_mode]
            combined_managed = {
                "VPN_MODE": target_mode,
                "VPN_PORT_FORWARDING": pf,
                "PORT_FORWARD_ONLY": pf_only,
                "SECURE_CORE_ONLY": sc_only,
                "SERVER_COUNTRIES": target_countries,
            }
        if extra_vpn_changed:
            combined_updates.update(extra_env_updates)
            combined_removals.update(extra_env_removals)
        if tracker_mode_changed:
            combined_updates["TRACKER_MODE"] = target_tracker_mode
        if combined_updates or combined_removals or combined_managed:
            update_dotenv_atomically(
                env_file,
                updates=combined_updates,
                removals=combined_removals,
                managed=combined_managed,
            )
        if tracker_mode_changed and profile == "full":
            try:
                helpers.qbt_sync_tracker_mode(
                    state_dir / QBT_CONFIG_ROOT, target_tracker_mode
                )
            except Exception as exc:
                reverted = _revert_env()
                return 1, _reconnect_result(
                    status="failed",
                    previous_exit_ip=previous_exit_ip,
                    mode=previous_mode if reverted else target_mode,
                    countries=(
                        prev_country_list if reverted else target_country_list
                    ),
                    previous_mode=previous_mode,
                    previous_countries=prev_country_list,
                    tracker_mode=(
                        previous_tracker_mode if reverted else target_tracker_mode
                    ),
                    previous_tracker_mode=previous_tracker_mode,
                    loaded_torrents_count=loaded_torrents_count,
                    warnings=transition_warnings,
                    config_changed=config_changed,
                    reverted_config=reverted,
                    error=str(exc),
                )

        # Phase 3: Verified start (MONITOR_DISABLE=1 while FD 9 is held).
        phase[0] = "start"
        emit_progress_event("reconnect", "start", "Starting VPN and verifying")
        start_extra_env: dict[str, str] = {"MONITOR_DISABLE": "1"}
        if exclude_current and previous_exit_ip:
            catalog_path = helpers.resolve_proton_catalog_path(
                state_dir / "state/servers.json"
            )
            if catalog_path.is_file():
                with suppress(OSError, ValueError, helpers.CatalogError):
                    servers = helpers.load_servers(catalog_path)
                    current_host = ""
                    for srv in servers:
                        if (
                            isinstance(srv, dict)
                            and isinstance(srv.get("ips"), list)
                            and previous_exit_ip in srv["ips"]
                            and isinstance(srv.get("hostname"), str)
                        ):
                            current_host = srv["hostname"].strip().lower()
                            break
                    if current_host:
                        eff_cities = (
                            helpers.split_cities(validated_cities)
                            if validated_cities is not None
                            else helpers.split_cities(prev_cities_raw or "")
                        )
                        eff_hosts = (
                            helpers.split_hostnames(validated_hostnames)
                            if validated_hostnames is not None
                            else helpers.split_hostnames(prev_hostnames_raw or "")
                        )
                        sel = helpers.servers_for_selection_from_servers(
                            servers,
                            target_mode,
                            target_country_list,
                            eff_cities,
                            eff_hosts,
                        )
                        alternatives = [
                            h for h in sel["matched_hostnames"] if h != current_host
                        ]
                        if alternatives:
                            start_extra_env["SERVER_HOSTNAMES"] = ",".join(alternatives)
                        else:
                            transition_warnings.append(
                                f"no alternative {target_mode} server available to "
                                f"exclude {current_host}; keeping full pool"
                            )
        if emit_to is not None:
            emit_to.write("Starting VPN and running live verification...\n")
            emit_to.flush()
        start_rc, start_out = _stream_lifecycle_script(
            code_dir / "start-stack.sh",
            [],
            code_dir=code_dir,
            state_dir=state_dir,
            extra_env=start_extra_env,
            timeout=UPGRADE_START_TIMEOUT_SECONDS,
            emit_to=emit_to,
            isolated_process_group=True,
            active_proc_holder=active_proc,
        )
        if interrupted_sig[0] is not None:
            reverted = _revert_env()
            return 128 + interrupted_sig[0], _reconnect_result(
                status="cancelled",
                previous_exit_ip=previous_exit_ip,
                mode=previous_mode if reverted else target_mode,
                countries=prev_country_list if reverted else target_country_list,
                previous_mode=previous_mode,
                previous_countries=prev_country_list,
                tracker_mode=(
                    previous_tracker_mode if reverted else target_tracker_mode
                ),
                previous_tracker_mode=previous_tracker_mode,
                loaded_torrents_count=loaded_torrents_count,
                warnings=transition_warnings,
                config_changed=config_changed,
                reverted_config=reverted,
                cancelled=True,
                error=(
                    "reconnect cancelled; stack is stopped"
                    + (
                        " and previous VPN settings were restored"
                        if reverted
                        else ""
                    )
                ),
            )
        if start_rc != 0:
            reverted = _revert_env()
            failure = classify_upgrade_failure(
                start_out, stage="verify", code_dir=code_dir, state_dir=state_dir
            )
            return 1, _reconnect_result(
                status="failed",
                previous_exit_ip=previous_exit_ip,
                mode=previous_mode if reverted else target_mode,
                countries=prev_country_list if reverted else target_country_list,
                previous_mode=previous_mode,
                previous_countries=prev_country_list,
                tracker_mode=(
                    previous_tracker_mode if reverted else target_tracker_mode
                ),
                previous_tracker_mode=previous_tracker_mode,
                loaded_torrents_count=loaded_torrents_count,
                warnings=transition_warnings,
                config_changed=config_changed,
                reverted_config=reverted,
                cancelled=False,
                error=failure["summary"],
            )

        # Phase 4: Monitor handoff unless caller disabled it.
        if not monitor_disabled_by_caller:
            mon_ok, released, mon_err = _handoff_monitor_after_upgrade(
                code_dir,
                state_dir,
                runtime_json=runtime_json,
                vpn_mode=target_mode,
                profile=profile,
                proxy_enabled=proxy_enabled,
                proxy_port=proxy_port,
                tracker_mode=target_tracker_mode,
                emit_to=emit_to,
            )
            if released:
                fd9_held = False
            if not mon_ok:
                post_containers = _collect_container_inventory(
                    code_dir, state_dir, runtime_record, target_services
                )
                all_running = bool(post_containers) and all(
                    c.get("running") for c in post_containers
                )
                if not all_running:
                    reverted = _revert_env()
                    return 1, _reconnect_result(
                        status="failed",
                        previous_exit_ip=previous_exit_ip,
                        mode=previous_mode if reverted else target_mode,
                        countries=(
                            prev_country_list if reverted else target_country_list
                        ),
                        previous_mode=previous_mode,
                        previous_countries=prev_country_list,
                        tracker_mode=(
                            previous_tracker_mode if reverted else target_tracker_mode
                        ),
                        previous_tracker_mode=previous_tracker_mode,
                        loaded_torrents_count=loaded_torrents_count,
                        warnings=transition_warnings,
                        config_changed=config_changed,
                        reverted_config=reverted,
                        cancelled=False,
                        error=mon_err
                        or "monitor exited and tore down reconnected stack",
                    )

        new_exit_ip = _read_current_exit_ip(state_dir)
        ip_changed: bool | None = (
            (new_exit_ip != previous_exit_ip)
            if (previous_exit_ip and new_exit_ip)
            else None
        )
        return 0, _reconnect_result(
            status="reconnected",
            previous_exit_ip=previous_exit_ip,
            exit_ip=new_exit_ip,
            ip_changed=ip_changed,
            mode=target_mode,
            countries=target_country_list,
            previous_mode=previous_mode,
            previous_countries=prev_country_list,
            tracker_mode=target_tracker_mode,
            previous_tracker_mode=previous_tracker_mode,
            loaded_torrents_count=loaded_torrents_count,
            warnings=transition_warnings,
            config_changed=config_changed,
            reverted_config=False,
            cancelled=False,
            error=None,
        )
    finally:
        signal.signal(signal.SIGINT, prev_sigint)
        signal.signal(signal.SIGTERM, prev_sigterm)
        if fd9_held:
            _close_lifecycle_fd9()


def _format_reconnect_result_human(result: dict[str, Any]) -> str:
    status = result.get("status")
    lines: list[str] = []
    if status == "reconnected":
        prev_ip = result.get("previous_exit_ip") or "unknown"
        new_ip = result.get("exit_ip") or "unknown"
        lines.append(f"PASS: reconnected ({prev_ip} -> {new_ip})")
        if result.get("ip_changed") is False:
            lines.append("Note: Proton selected the same exit IP.")
        mode = result.get("mode")
        countries = result.get("countries") or []
        if mode:
            country_str = ", ".join(countries) if countries else "default"
            lines.append(f"Mode: {mode} | Countries: {country_str}")
        if result.get("tracker_mode"):
            lines.append(f"Tracker Mode: {result['tracker_mode']}")
        for w in result.get("warnings") or []:
            lines.append(f"WARN: {w}")
    elif status == "cancelled":
        lines.append(f"CANCELLED: {result.get('error') or 'reconnect cancelled'}")
        if result.get("reverted_config"):
            lines.append("Reverted .env to previous VPN/tracker settings.")
    else:
        lines.append(f"FAIL: {result.get('error') or 'reconnect failed'}")
        if result.get("reverted_config"):
            lines.append("Reverted .env to previous VPN/tracker settings.")
    return "\n".join(lines) + "\n"


def manage_reconnect(
    code_dir: Path, state_dir: Path, argv: list[str]
) -> int:
    vpn_mode: str | None = None
    countries: str | None = None
    cities: str | None = None
    hostnames: str | None = None
    wireguard_mtu: str | None = None
    exclude_current = False
    tracker_mode: str | None = None
    as_json = False
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg in ("-h", "--help"):
            print(
                "Usage: gluetun-stack reconnect [--mode MODE] [--countries CSV] "
                "[--cities CSV | --clear-cities] "
                "[--hostnames CSV | --clear-hostnames] "
                "[--wireguard-mtu 1280..1420|default] [--exclude-current] "
                "[--tracker-mode public|private] [--json]\n\n"
                "Perform an ordered stop and verified start under lifecycle.guard\n"
                "to rotate the VPN exit IP or switch mode/countries atomically.\n"
                "On a failed or cancelled switch, .env (and qBittorrent.conf when\n"
                "switching tracker mode) are reverted and the stack stays stopped."
            )
            return 0
        if arg == "--json":
            as_json = True
        elif arg == "--exclude-current":
            exclude_current = True
        elif arg == "--clear-cities":
            cities = ""
        elif arg == "--clear-hostnames":
            hostnames = ""
        elif arg == "--mode":
            if idx + 1 >= len(argv):
                raise ValueError("--mode requires a value")
            vpn_mode = argv[idx + 1]
            idx += 1
        elif arg.startswith("--mode="):
            vpn_mode = arg.split("=", 1)[1]
        elif arg == "--countries":
            if idx + 1 >= len(argv):
                raise ValueError("--countries requires a value")
            countries = argv[idx + 1]
            idx += 1
        elif arg.startswith("--countries="):
            countries = arg.split("=", 1)[1]
        elif arg == "--cities":
            if idx + 1 >= len(argv):
                raise ValueError("--cities requires a value")
            cities = argv[idx + 1]
            idx += 1
        elif arg.startswith("--cities="):
            cities = arg.split("=", 1)[1]
        elif arg == "--hostnames":
            if idx + 1 >= len(argv):
                raise ValueError("--hostnames requires a value")
            hostnames = argv[idx + 1]
            idx += 1
        elif arg.startswith("--hostnames="):
            hostnames = arg.split("=", 1)[1]
        elif arg == "--wireguard-mtu":
            if idx + 1 >= len(argv):
                raise ValueError("--wireguard-mtu requires a value")
            wireguard_mtu = argv[idx + 1]
            idx += 1
        elif arg.startswith("--wireguard-mtu="):
            wireguard_mtu = arg.split("=", 1)[1]
        elif arg == "--tracker-mode":
            if idx + 1 >= len(argv):
                raise ValueError("--tracker-mode requires a value")
            tracker_mode = argv[idx + 1]
            idx += 1
        elif arg.startswith("--tracker-mode="):
            tracker_mode = arg.split("=", 1)[1]
        else:
            raise ValueError(f"unknown reconnect option: {arg}")
        idx += 1

    emit_to = sys.stderr if as_json else sys.stdout
    rc, result = reconnect_stack(
        code_dir,
        state_dir,
        vpn_mode=vpn_mode,
        countries=countries,
        cities=cities,
        hostnames=hostnames,
        wireguard_mtu=wireguard_mtu,
        exclude_current=exclude_current,
        tracker_mode=tracker_mode,
        emit_to=emit_to,
    )
    if as_json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        sys.stdout.write(_format_reconnect_result_human(result))
    return rc


# --------------------------------------------------------------------------
# Fail-closed CLI torrent controls (`gluetun-stack torrent`)
# --------------------------------------------------------------------------

_SCHEDULER_DAYS_BY_NAME: dict[str, int] = {
    "everyday": 0,
    "weekdays": 1,
    "weekends": 2,
    "mon": 3,
    "tue": 4,
    "wed": 5,
    "thu": 6,
    "fri": 7,
    "sat": 8,
    "sun": 9,
}
_SCHEDULER_DAYS_LABELS: dict[int, str] = {
    v: k for k, v in _SCHEDULER_DAYS_BY_NAME.items()
}

_SHARE_ACTION_TO_API: dict[str, str] = {
    "default": "Default",
    "stop": "Stop",
    "remove": "Remove",
    "super-seeding": "EnableSuperSeeding",
    "remove-with-content": "RemoveWithContent",
}
# Verified against upstream qBittorrent src/webui/api/appcontroller.cpp:
# 0=Stop, 1=Remove, 2=EnableSuperSeeding, 3=RemoveWithContent.
_SHARE_ACTION_TO_MAX_RATIO_ACT: dict[str, int] = {
    "stop": 0,
    "remove": 1,
    "super-seeding": 2,
    "remove-with-content": 3,
}
_MAX_RATIO_ACT_TO_NAME: dict[int, str] = {
    v: k for k, v in _SHARE_ACTION_TO_MAX_RATIO_ACT.items()
}
_SHARE_MODE_TO_API: dict[str, str] = {
    "default": "Default",
    "match-any": "MatchAny",
    "match-all": "MatchAll",
}
_TORRENT_ACTIVE_STATES = frozenset(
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
_TORRENT_STATE_LABELS: dict[str, str] = {
    "downloading": "Downloading",
    "forcedDL": "Downloading",
    "metaDL": "Metadata",
    "forcedMetaDL": "Metadata",
    "stalledDL": "Stalled",
    "uploading": "Seeding",
    "forcedUP": "Seeding",
    "stalledUP": "Seeding",
    "queuedDL": "Queued",
    "queuedUP": "Queued",
    "checkingDL": "Checking",
    "checkingUP": "Checking",
    "checkingResumeData": "Checking",
    "allocating": "Allocating",
    "moving": "Moving",
    "pausedDL": "Paused",
    "pausedUP": "Paused",
    "stoppedDL": "Paused",
    "stoppedUP": "Paused",
    "missingFiles": "Missing",
    "error": "Error",
}


def _require_verified_qbt_running(
    code_dir: Path,
    state_dir: Path,
    *,
    run_live_check: bool = False,
    qbt_port: int = TORRENT_WEBUI_PORT,
) -> None:
    env_path = state_dir / ".env" if (state_dir / ".env").is_file() else None
    profile, _, _ = helpers.resolve_stack_topology(env_path, environ={})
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
            f"(state: {status['state']})"
        )
    if not helpers.port_in_use(qbt_port):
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


def _torrent_matches_filter(item: dict[str, Any], filter_name: str) -> bool:
    if filter_name == "all":
        return True
    state = str(item.get("state") or "unknown")
    progress = float(item.get("progress") or 0.0)
    is_completed = progress >= 1.0 or state in _TORRENT_COMPLETED_STATES
    if filter_name == "completed":
        return is_completed
    if filter_name == "active":
        return state in _TORRENT_ACTIVE_STATES or not is_completed
    if filter_name == "issues":
        if state in _TORRENT_ISSUE_STATES or bool(item.get("error")):
            return True
        return (
            state == "stalledDL"
            and int(item.get("num_seeds") or 0) == 0
            and int(item.get("num_complete") or 0) == 0
        )
    return True


def _resolve_torrent_hashes(
    items: list[dict[str, Any]], queries: Sequence[str]
) -> list[dict[str, Any]]:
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
                f"{str(m.get('hash', ''))[:8]} ({helpers.printable(m.get('name', ''))})"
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


def _format_bytes_short(raw: Any) -> str:
    size = max(int(raw or 0), 0)
    if size < 1024:
        return f"{size} B"
    value = float(size) / 1024.0
    for unit in ("KB", "MB", "GB", "TB"):
        if value < 1000.0 or unit == "TB":
            if value >= 100:
                return f"{value:.0f} {unit}"
            if value >= 10:
                return f"{value:.1f} {unit}"
            return f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{size} B"


def _format_eta_short(raw: Any) -> str:
    secs = int(raw or 0)
    if secs <= 0 or secs >= 8_640_000:
        return "-"
    days, rem = divmod(secs, 86_400)
    hours, rem = divmod(rem, 3_600)
    mins, seconds = divmod(rem, 60)
    if days > 0:
        return f"{days}d{hours}h"
    if hours > 0:
        return f"{hours}h{mins}m"
    if mins > 0:
        return f"{mins}m{seconds}s"
    return f"{seconds}s"


def _format_torrent_list_human(
    transfer: dict[str, Any],
    items: list[dict[str, Any]],
    *,
    filter_name: str = "all",
) -> str:
    dl_agg = _format_bytes_short(transfer.get("dl_info_speed", 0))
    up_agg = _format_bytes_short(transfer.get("up_info_speed", 0))
    if not items:
        prefix = (
            f"No {filter_name} torrents." if filter_name != "all" else "No torrents."
        )
        return f"{prefix} (↓ {dl_agg}/s  ↑ {up_agg}/s)\n"
    lines = [
        f"{'HASH':<10} {'STATE':<12} {'PROG':>6} {'SIZE':>9} "
        f"{'DOWN':>11} {'UP':>11} {'ETA':>7}  NAME"
    ]
    for item in items:
        short_hash = str(item.get("hash") or "")[:8]
        raw_state = str(item.get("state") or "unknown")
        state_lbl = _TORRENT_STATE_LABELS.get(raw_state, raw_state)[:12]
        pct = min(max(float(item.get("progress") or 0.0), 0.0), 1.0) * 100.0
        total_size = int(item.get("total_size") or item.get("size") or 0)
        dl_speed = _format_bytes_short(item.get("dlspeed", 0)) + "/s"
        up_speed = _format_bytes_short(item.get("upspeed", 0)) + "/s"
        eta = _format_eta_short(item.get("eta", 0))
        name = helpers.printable(item.get("name") or short_hash)
        lines.append(
            f"{short_hash:<10} {state_lbl:<12} {pct:5.1f}% "
            f"{_format_bytes_short(total_size):>9} {dl_speed:>11} {up_speed:>11} "
            f"{eta:>7}  {name}"
        )
    lines.append(f"\nTotal: {len(items)}  ↓ {dl_agg}/s  ↑ {up_agg}/s")
    return "\n".join(lines) + "\n"


def _torrent_usage(subcmd: str = "") -> str:
    if subcmd == "add":
        return (
            "Usage: gluetun-stack torrent add [--paused] [--subfolder RELPATH] "
            "[--check] [--json] TARGET [TARGET...]\n\n"
            "Add magnet URIs, local .torrent files, or '-' to read "
            "newline-delimited targets from stdin."
        )
    if subcmd == "list":
        return (
            "Usage: gluetun-stack torrent list "
            "[--filter active|all|completed|issues] [--check] [--json]\n\n"
            "List transfers from the verified local qBittorrent instance."
        )
    if subcmd in ("pause", "resume", "reannounce", "recheck"):
        return (
            f"Usage: gluetun-stack torrent {subcmd} [--all] [--check] [--json] "
            "[HASH_OR_PREFIX...]\n\n"
            f"{subcmd.capitalize()} matching torrents by full hash, unique prefix "
            f"(>= {TORRENT_MIN_HASH_PREFIX} hex chars), or --all."
        )
    if subcmd == "throttle":
        return (
            "Usage: gluetun-stack torrent throttle [on|off|toggle|status] "
            "[--check] [--json]\n\n"
            "Inspect or toggle global Alternative Speed Limits (Turtle Mode)."
        )
    if subcmd == "limit":
        return (
            "Usage: gluetun-stack torrent limit [--down KIB] [--up KIB] [--alt] "
            "[--hash PREFIX...] [--check] [--json]\n\n"
            "Inspect or set global normal/alternative speed caps (KiB/s; 0 = "
            "unlimited) or per-torrent limits with --hash."
        )
    if subcmd == "schedule":
        return (
            "Usage: gluetun-stack torrent schedule [on|off|status] "
            "[--from HH:MM] [--to HH:MM] "
            "[--days everyday|weekdays|weekends|mon|tue|wed|thu|fri|sat|sun] "
            "[--check] [--json]\n\n"
            "Inspect or configure qBittorrent's Alternative Speed Limits schedule."
        )
    if subcmd == "share-limits":
        return (
            "Usage: gluetun-stack torrent share-limits "
            "[--ratio R|global|unlimited] [--time MIN|global|unlimited] "
            "[--inactive-time MIN|global|unlimited] "
            "[--action default|stop|remove|super-seeding|remove-with-content] "
            "[--mode default|match-any|match-all] [--confirm-delete] "
            "[--check] [--json] HASH [HASH...]\n\n"
            "Inspect or set per-torrent share-ratio and seeding-time limits."
        )
    if subcmd == "seeding-defaults":
        return (
            "Usage: gluetun-stack torrent seeding-defaults "
            "[--ratio R|off] [--time MIN|off] [--inactive-time MIN|off] "
            "[--action stop|remove|super-seeding|remove-with-content] "
            "[--mode match-any|match-all] [--confirm-delete] "
            "[--check] [--json]\n\n"
            "Inspect or update global seeding limits via qBittorrent's Web API."
        )
    if subcmd == "export":
        return (
            "Usage: gluetun-stack torrent export HASH --output PATH [--force] "
            "[--check] [--json]\n\n"
            "Export a torrent's .torrent metadata file safely to PATH."
        )
    if subcmd == "remove":
        return (
            "Usage: gluetun-stack torrent remove [--delete-files] [--check] "
            "[--json] HASH_OR_PREFIX [HASH_OR_PREFIX...]\n\n"
            "Remove matching torrents (keeps downloaded files unless "
            "--delete-files is passed; --all is refused)."
        )
    if subcmd == "watch-events":
        return (
            "Usage: gluetun-stack torrent watch-events [--interval N] [--once] "
            "[--dry-run] [--check] [--json]\n\n"
            "Watch the verified local qBittorrent instance on the host and run\n"
            "configured host-side completion hooks (Finder tags, webhooks, or\n"
            "TORRENT_COMPLETE_COMMAND) when downloads finish."
        )
    if subcmd == "dispatch-completion":
        return (
            "Usage: gluetun-stack torrent dispatch-completion --hash HASH --name NAME "
            "[--category CAT] [--size BYTES] [--content-path PATH] [--save-path PATH] "
            "[--force] [--dry-run] [--json]\n\n"
            "Run configured host-side completion hooks for a single completed torrent."
        )
    if subcmd == "test-hooks":
        return (
            "Usage: gluetun-stack torrent test-hooks [--json]\n\n"
            "Test configured host-side completion hooks with a synthetic payload."
        )
    return (
        "Usage: gluetun-stack torrent <subcommand> [OPTIONS]\n\n"
        "Subcommands:\n"
        "  add                  Add magnet URIs or .torrent files (or stdin '-')\n"
        "  list                 List transfers (--filter active|all|completed|issues)\n"
        "  pause                Pause torrents by hash prefix or --all\n"
        "  resume               Resume torrents by hash prefix or --all\n"
        "  remove               Remove torrents by hash prefix (keeps files)\n"
        "  throttle             Inspect or toggle Turtle Mode (on|off|toggle|status)\n"
        "  limit                Inspect or set normal/alt/per-torrent speed caps\n"
        "  schedule             Inspect or configure speed schedule (HH:MM, days)\n"
        "  share-limits         Inspect or set per-torrent share ratio & seed time\n"
        "  seeding-defaults     Inspect or set global seeding defaults\n"
        "  reannounce           Force tracker reannounce (--all or hash prefixes)\n"
        "  recheck              Force local piece recheck (--all or hash prefixes)\n"
        "  export               Export .torrent metadata file safely to --output\n"
        "  watch-events         Watch downloads and run host completion hooks\n"
        "  dispatch-completion  Run host completion hooks for one torrent\n"
        "  test-hooks           Test configured host completion hooks"
    )


def _manage_torrent_hooks(
    code_dir: Path,
    state_dir: Path,
    subcmd: str,
    rest: list[str],
    *,
    qbt_port: int,
) -> int:
    as_json = False
    dry_run = False
    force = False
    once = False
    run_live_check = False
    interval = 5
    ev_hash = ""
    ev_name = ""
    ev_category = ""
    ev_size = 0
    ev_content_path = ""
    ev_save_path = ""

    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg == "--json":
            as_json = True
        elif arg == "--dry-run":
            dry_run = True
        elif arg == "--force" and subcmd == "dispatch-completion":
            force = True
        elif arg == "--once" and subcmd == "watch-events":
            once = True
        elif arg == "--check" and subcmd == "watch-events":
            run_live_check = True
        elif subcmd == "watch-events" and (
            arg == "--interval" or arg.startswith("--interval=")
        ):
            raw_i = arg.split("=", 1)[1] if "=" in arg else rest[idx + 1]
            if "=" not in arg:
                idx += 1
            if not raw_i.isdigit() or int(raw_i) < 1 or int(raw_i) > 300:
                raise ValueError("--interval must be an integer from 1 to 300")
            interval = int(raw_i)
        elif subcmd == "dispatch-completion" and (
            arg
            in (
                "--hash",
                "--name",
                "--category",
                "--size",
                "--content-path",
                "--save-path",
            )
            or arg.startswith(
                (
                    "--hash=",
                    "--name=",
                    "--category=",
                    "--size=",
                    "--content-path=",
                    "--save-path=",
                )
            )
        ):
            flag, sep, val = arg.partition("=")
            if not sep:
                idx += 1
                if idx >= len(rest):
                    raise ValueError(f"{flag} requires a value")
                val = rest[idx]
            if flag == "--hash":
                ev_hash = val
            elif flag == "--name":
                ev_name = val
            elif flag == "--category":
                ev_category = val
            elif flag == "--size":
                if not val.isdigit():
                    raise ValueError("--size must be a non-negative integer")
                ev_size = int(val)
            elif flag == "--content-path":
                ev_content_path = val
            elif flag == "--save-path":
                ev_save_path = val
        else:
            raise ValueError(f"unknown torrent {subcmd} option: {arg}")
        idx += 1

    if subcmd == "test-hooks":
        event = {
            "event": "torrent.test",
            "hash": "0" * 40,
            "name": "Gluetun Stack Hook Test",
            "category": "test",
            "size_bytes": 1048576,
            "content_path": "",
            "save_path": "",
        }
        report = hooks.dispatch_completion(
            state_dir, event, force=True, dry_run=dry_run
        )
        if as_json:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            if not report["dispatched"]:
                print(f"NOTE: {report.get('reason', 'no hooks configured')}")
            else:
                for ch_name, ch_res in report["channels"].items():
                    print(f"{ch_name}: {ch_res.get('status')}")
        return 0 if report.get("ok", True) else 1

    if subcmd == "dispatch-completion":
        if not ev_hash or not ev_name:
            raise ValueError("dispatch-completion requires --hash and --name")
        status = collect_stack_status(code_dir, state_dir, probe=False)
        if status.get("state") == "leak":
            raise ValueError("refusing completion hooks while stack is in leak state")
        event = {
            "event": "torrent.completed",
            "hash": ev_hash,
            "name": ev_name,
            "category": ev_category,
            "size_bytes": ev_size,
            "content_path": ev_content_path,
            "save_path": ev_save_path,
        }
        report = hooks.dispatch_completion(
            state_dir, event, force=force, dry_run=dry_run
        )
        if as_json:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            if report.get("deduplicated"):
                print(f"SKIP: {ev_hash[:8]} already dispatched")
            elif not report.get("dispatched"):
                print(f"NOTE: {report.get('reason', 'no hooks configured')}")
            else:
                print(f"DISPATCHED: {ev_name} ({ev_hash[:8]})")
        return 0 if report.get("ok", True) else 1

    # watch-events
    _require_verified_qbt_running(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    password = _read_qbt_password_secret(state_dir)
    seen_incomplete: set[str] = set()
    dispatched_events: list[dict[str, Any]] = []
    first_poll = True
    with QbtLoopbackClient(port=qbt_port) as client:
        client.login(password)
        while True:
            mon_live, _, _ = _probe_monitor_live(state_dir)
            saved_state = str(_load_existing_status(state_dir).get("state") or "")
            if saved_state in ("stopped", "leak") or (
                not mon_live and saved_state != "running"
            ):
                break
            items = client.fetch_torrents()
            current_hashes: set[str] = set()
            for item in items:
                t_hash = str(item.get("hash") or "").strip().lower()
                if not t_hash:
                    continue
                current_hashes.add(t_hash)
                state_str = str(item.get("state") or "")
                progress = float(item.get("progress") or 0.0)
                is_done = progress >= 1.0 or state_str in _TORRENT_COMPLETED_STATES
                if not is_done:
                    seen_incomplete.add(t_hash)
                elif (t_hash in seen_incomplete) or (
                    once and first_poll and is_done
                ):
                    seen_incomplete.discard(t_hash)
                    ev = {
                        "event": "torrent.completed",
                        "hash": t_hash,
                        "name": str(item.get("name") or ""),
                        "category": str(item.get("category") or ""),
                        "size_bytes": int(item.get("size") or 0),
                        "content_path": str(item.get("content_path") or ""),
                        "save_path": str(item.get("save_path") or ""),
                    }
                    res = hooks.dispatch_completion(state_dir, ev, dry_run=dry_run)
                    dispatched_events.append(res)
                    if not as_json and res.get("dispatched"):
                        print(f"HOOK: {ev['name']} ({t_hash[:8]})")
            seen_incomplete.intersection_update(current_hashes)
            first_poll = False
            if once:
                break
            time.sleep(interval)

    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "dispatched": dispatched_events,
                    "count": len(dispatched_events),
                },
                indent=2,
                sort_keys=True,
            )
        )
    return 0


def _parse_nonneg_kib(raw: str, flag: str) -> int:
    trimmed = raw.strip()
    if not trimmed.isdigit():
        raise ValueError(f"{flag} must be a non-negative integer KiB/s (0 = unlimited)")
    value = int(trimmed)
    if value > 10_000_000:
        raise ValueError(f"{flag} exceeds safety upper bound (10,000,000 KiB/s)")
    return value * 1024


def _parse_hhmm(raw: str, flag: str) -> tuple[int, int]:
    parts = raw.strip().split(":")
    if len(parts) != 2 or not (parts[0].isdigit() and parts[1].isdigit()):
        raise ValueError(f"{flag} must use HH:MM format (00:00-23:59)")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"{flag} must be a valid 24-hour time (00:00-23:59)")
    return hour, minute


def _parse_per_torrent_ratio(raw: str) -> float:
    low = raw.strip().lower()
    if low == "global":
        return -2.0
    if low == "unlimited":
        return -1.0
    try:
        val = float(low)
    except ValueError as exc:
        raise ValueError(
            "--ratio must be a non-negative number, 'global', or 'unlimited'"
        ) from exc
    if val < 0 or val > 10_000:
        raise ValueError("--ratio must be between 0 and 10000")
    return val


def _parse_per_torrent_minutes(raw: str, flag: str) -> int:
    low = raw.strip().lower()
    if low == "global":
        return -2
    if low == "unlimited":
        return -1
    if not low.isdigit():
        raise ValueError(
            f"{flag} must be a non-negative integer (minutes), 'global', or 'unlimited'"
        )
    val = int(low)
    if val > 525_600:
        raise ValueError(f"{flag} exceeds 1-year (525600 minutes) upper bound")
    return val


def _format_speed_cap(bytes_per_sec: int) -> str:
    if bytes_per_sec <= 0:
        return "Unlimited"
    return f"{bytes_per_sec // 1024} KiB/s"


def _format_limit_sentinel(value: float | int, *, unit: str = "") -> str:
    if value == -2:
        return "global"
    if value == -1:
        return "unlimited"
    if isinstance(value, float):
        return f"{value:.2f}{unit}"
    return f"{value}{unit}"


def _active_tracker_mode(state_dir: Path) -> str:
    env_path = state_dir / ".env"
    try:
        return helpers.resolve_tracker_mode(env_path, environ={})
    except (OSError, ValueError):
        return helpers.DEFAULT_TRACKER_MODE


def _connect_verified_qbt(
    code_dir: Path,
    state_dir: Path,
    *,
    run_live_check: bool,
    qbt_port: int,
) -> QbtLoopbackClient:
    _require_verified_qbt_running(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    password = _read_qbt_password_secret(state_dir)
    client = QbtLoopbackClient(port=qbt_port)
    client.login(password)
    return client


def _manage_torrent_throttle(
    code_dir: Path, state_dir: Path, rest: list[str], *, qbt_port: int
) -> int:
    as_json = False
    run_live_check = False
    positionals: list[str] = []
    for arg in rest:
        if arg == "--json":
            as_json = True
        elif arg == "--check":
            run_live_check = True
        elif arg.startswith("-"):
            raise ValueError(f"unknown torrent throttle option: {arg}")
        else:
            positionals.append(arg)
    if len(positionals) > 1:
        raise ValueError(f"unexpected torrent throttle argument: {positionals[1]}")
    action = positionals[0].lower() if positionals else "status"
    if action not in ("on", "off", "toggle", "status"):
        raise ValueError("torrent throttle expects one of: on, off, toggle, status")

    client = _connect_verified_qbt(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    before = client.speed_limits_mode()
    should_toggle = (
        (action == "on" and not before)
        or (action == "off" and before)
        or action == "toggle"
    )
    changed = False
    if should_toggle:
        client.toggle_speed_limits_mode()
        changed = True
    after = client.speed_limits_mode() if changed else before
    prefs = client.fetch_preferences()
    alt_dl = max(int(prefs.get("alt_dl_limit") or 0), 0)
    alt_up = max(int(prefs.get("alt_up_limit") or 0), 0)

    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "action": action,
                    "turtle_mode": after,
                    "changed": changed,
                    "alt_dl_limit_bytes": alt_dl,
                    "alt_up_limit_bytes": alt_up,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        state_lbl = "ON" if after else "OFF"
        print(
            f"Turtle Mode: {state_lbl} "
            f"(alt caps: ↓ {_format_speed_cap(alt_dl)}, "
            f"↑ {_format_speed_cap(alt_up)})"
        )
    return 0


def _manage_torrent_limit(
    code_dir: Path, state_dir: Path, rest: list[str], *, qbt_port: int
) -> int:
    as_json = False
    run_live_check = False
    is_alt = False
    down_bytes: int | None = None
    up_bytes: int | None = None
    hash_queries: list[str] = []

    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg == "--json":
            as_json = True
        elif arg == "--check":
            run_live_check = True
        elif arg == "--alt":
            is_alt = True
        elif arg in ("--down", "--up", "--hash") or arg.startswith(
            ("--down=", "--up=", "--hash=")
        ):
            flag, sep, val = arg.partition("=")
            if not sep:
                idx += 1
                if idx >= len(rest):
                    raise ValueError(f"{flag} requires a value")
                val = rest[idx]
            if flag == "--down":
                down_bytes = _parse_nonneg_kib(val, "--down")
            elif flag == "--up":
                up_bytes = _parse_nonneg_kib(val, "--up")
            else:
                hash_queries.append(val)
        else:
            raise ValueError(f"unknown torrent limit option: {arg}")
        idx += 1

    if is_alt and hash_queries:
        raise ValueError("--alt cannot be combined with --hash")

    client = _connect_verified_qbt(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )

    if hash_queries:
        items = client.fetch_torrents()
        resolved = _resolve_torrent_hashes(items, hash_queries)
        hashes = [str(item.get("hash") or "").lower() for item in resolved]
        if down_bytes is not None or up_bytes is not None:
            client.set_torrent_limits(hashes, dl_bytes=down_bytes, ul_bytes=up_bytes)
            items = client.fetch_torrents()
            resolved = _resolve_torrent_hashes(items, hashes)
        out_items = [
            {
                "hash": str(item.get("hash") or "").lower(),
                "name": str(item.get("name") or ""),
                "dl_limit_bytes": max(int(item.get("dl_limit") or 0), 0),
                "up_limit_bytes": max(int(item.get("up_limit") or 0), 0),
            }
            for item in resolved
        ]
        if as_json:
            print(
                json.dumps(
                    {
                        "schema_version": SCHEMA_VERSION,
                        "scope": "torrent",
                        "updated": down_bytes is not None or up_bytes is not None,
                        "torrents": out_items,
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            for entry in out_items:
                dl_txt = _format_speed_cap(entry["dl_limit_bytes"])
                ul_txt = _format_speed_cap(entry["up_limit_bytes"])
                print(
                    f"{entry['hash'][:8]}  ↓ {dl_txt}  ↑ {ul_txt}  "
                    f"{helpers.printable(entry['name'])}"
                )
        return 0

    patch: dict[str, Any] = {}
    if down_bytes is not None:
        patch["alt_dl_limit" if is_alt else "dl_limit"] = down_bytes
    if up_bytes is not None:
        patch["alt_up_limit" if is_alt else "up_limit"] = up_bytes
    if patch:
        client.set_preferences(patch)

    prefs = client.fetch_preferences()
    turtle = client.speed_limits_mode()
    dl_lim = max(int(prefs.get("dl_limit") or 0), 0)
    up_lim = max(int(prefs.get("up_limit") or 0), 0)
    alt_dl = max(int(prefs.get("alt_dl_limit") or 0), 0)
    alt_up = max(int(prefs.get("alt_up_limit") or 0), 0)
    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "scope": "alt" if is_alt else "global",
                    "updated": bool(patch),
                    "turtle_mode": turtle,
                    "dl_limit_bytes": dl_lim,
                    "up_limit_bytes": up_lim,
                    "alt_dl_limit_bytes": alt_dl,
                    "alt_up_limit_bytes": alt_up,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(
            f"Normal limits: ↓ {_format_speed_cap(dl_lim)}  "
            f"↑ {_format_speed_cap(up_lim)}"
        )
        print(
            f"Turtle limits: ↓ {_format_speed_cap(alt_dl)}  "
            f"↑ {_format_speed_cap(alt_up)} "
            f"(Turtle Mode: {'ON' if turtle else 'OFF'})"
        )
    return 0


def _manage_torrent_schedule(
    code_dir: Path, state_dir: Path, rest: list[str], *, qbt_port: int
) -> int:
    as_json = False
    run_live_check = False
    enable_toggle: bool | None = None
    from_hm: tuple[int, int] | None = None
    to_hm: tuple[int, int] | None = None
    days_code: int | None = None

    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg == "--json":
            as_json = True
        elif arg == "--check":
            run_live_check = True
        elif arg in ("on", "off", "status"):
            if arg == "on":
                enable_toggle = True
            elif arg == "off":
                enable_toggle = False
        elif arg in ("--from", "--to", "--days") or arg.startswith(
            ("--from=", "--to=", "--days=")
        ):
            flag, sep, val = arg.partition("=")
            if not sep:
                idx += 1
                if idx >= len(rest):
                    raise ValueError(f"{flag} requires a value")
                val = rest[idx]
            if flag == "--from":
                from_hm = _parse_hhmm(val, "--from")
            elif flag == "--to":
                to_hm = _parse_hhmm(val, "--to")
            else:
                key = val.strip().lower()
                if key not in _SCHEDULER_DAYS_BY_NAME:
                    valid = ", ".join(_SCHEDULER_DAYS_BY_NAME)
                    raise ValueError(f"--days must be one of: {valid}")
                days_code = _SCHEDULER_DAYS_BY_NAME[key]
        else:
            raise ValueError(f"unknown torrent schedule option: {arg}")
        idx += 1

    patch: dict[str, Any] = {}
    if enable_toggle is not None:
        patch["scheduler_enabled"] = enable_toggle
    if from_hm is not None:
        # Upstream qBittorrent ignores schedule_from_hour unless paired with min.
        patch["schedule_from_hour"] = from_hm[0]
        patch["schedule_from_min"] = from_hm[1]
    if to_hm is not None:
        patch["schedule_to_hour"] = to_hm[0]
        patch["schedule_to_min"] = to_hm[1]
    if days_code is not None:
        patch["scheduler_days"] = days_code

    client = _connect_verified_qbt(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    if patch:
        client.set_preferences(patch)

    prefs = client.fetch_preferences()
    tz_label = helpers.dotenv_value(state_dir / ".env", "TZ") or "UTC"
    enabled = bool(prefs.get("scheduler_enabled", False))
    fh = int(prefs.get("schedule_from_hour") or 0)
    fm = int(prefs.get("schedule_from_min") or 0)
    th = int(prefs.get("schedule_to_hour") or 0)
    tm = int(prefs.get("schedule_to_min") or 0)
    dcode = int(prefs.get("scheduler_days") or 0)
    dname = _SCHEDULER_DAYS_LABELS.get(dcode, str(dcode))

    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "updated": bool(patch),
                    "enabled": enabled,
                    "from": f"{fh:02d}:{fm:02d}",
                    "to": f"{th:02d}:{tm:02d}",
                    "days": dname,
                    "scheduler_days": dcode,
                    "tz": tz_label,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(
            f"Speed Schedule: {'ON' if enabled else 'OFF'} "
            f"({fh:02d}:{fm:02d}-{th:02d}:{tm:02d}, {dname}, TZ={tz_label})"
        )
    return 0


def _manage_torrent_share_limits(
    code_dir: Path, state_dir: Path, rest: list[str], *, qbt_port: int
) -> int:
    as_json = False
    run_live_check = False
    confirm_delete = False
    ratio_opt: float | None = None
    time_opt: int | None = None
    inactive_opt: int | None = None
    action_opt: str | None = None
    mode_opt: str | None = None
    positionals: list[str] = []

    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg == "--":
            positionals.extend(rest[idx + 1 :])
            break
        if arg == "--json":
            as_json = True
        elif arg == "--check":
            run_live_check = True
        elif arg == "--confirm-delete":
            confirm_delete = True
        elif arg in (
            "--ratio",
            "--time",
            "--inactive-time",
            "--action",
            "--mode",
        ) or arg.startswith(
            ("--ratio=", "--time=", "--inactive-time=", "--action=", "--mode=")
        ):
            flag, sep, val = arg.partition("=")
            if not sep:
                idx += 1
                if idx >= len(rest):
                    raise ValueError(f"{flag} requires a value")
                val = rest[idx]
            if flag == "--ratio":
                ratio_opt = _parse_per_torrent_ratio(val)
            elif flag == "--time":
                time_opt = _parse_per_torrent_minutes(val, "--time")
            elif flag == "--inactive-time":
                inactive_opt = _parse_per_torrent_minutes(val, "--inactive-time")
            elif flag == "--action":
                key = val.strip().lower()
                if key not in _SHARE_ACTION_TO_API:
                    valid = ", ".join(_SHARE_ACTION_TO_API)
                    raise ValueError(f"--action must be one of: {valid}")
                action_opt = _SHARE_ACTION_TO_API[key]
            else:
                key = val.strip().lower()
                if key not in _SHARE_MODE_TO_API:
                    valid = ", ".join(_SHARE_MODE_TO_API)
                    raise ValueError(f"--mode must be one of: {valid}")
                mode_opt = _SHARE_MODE_TO_API[key]
        elif arg.startswith("-"):
            raise ValueError(f"unknown torrent share-limits option: {arg}")
        else:
            positionals.append(arg)
        idx += 1

    if not positionals:
        raise ValueError("torrent share-limits requires at least one hash prefix")
    if action_opt == "RemoveWithContent" and not confirm_delete:
        raise ValueError(
            "refusing --action remove-with-content without --confirm-delete "
            "(deletes downloaded files automatically once limits are reached)"
        )

    is_write = any(
        x is not None
        for x in (ratio_opt, time_opt, inactive_opt, action_opt, mode_opt)
    )
    client = _connect_verified_qbt(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    items = client.fetch_torrents()
    resolved = _resolve_torrent_hashes(items, positionals)

    warnings: list[str] = []
    tracker_mode = _active_tracker_mode(state_dir)
    if is_write:
        if tracker_mode == "private" and (
            (ratio_opt is not None and ratio_opt >= 0)
            or (time_opt is not None and time_opt >= 0)
            or (inactive_opt is not None and inactive_opt >= 0)
        ):
            warnings.append(
                "Private-tracker mode is active: verify these share limits "
                "satisfy your tracker's minimum ratio and seed-time rules to "
                "avoid Hit-and-Run warnings."
            )
        for item in resolved:
            t_hash = str(item.get("hash") or "").lower()
            cur_ratio = float(item.get("ratio_limit", -2))
            cur_time = int(item.get("seeding_time_limit", -2))
            cur_inactive = int(item.get("inactive_seeding_time_limit", -2))
            cur_action = str(item.get("share_limit_action") or "Default")
            cur_mode = str(item.get("share_limits_mode") or "Default")
            client.set_share_limits(
                [t_hash],
                ratio_limit=cur_ratio if ratio_opt is None else ratio_opt,
                seeding_time_limit=cur_time if time_opt is None else time_opt,
                inactive_seeding_time_limit=(
                    cur_inactive if inactive_opt is None else inactive_opt
                ),
                share_limit_action=cur_action if action_opt is None else action_opt,
                share_limits_mode=cur_mode if mode_opt is None else mode_opt,
            )

    out_rows: list[dict[str, Any]] = []
    for item in resolved:
        eff_ratio = (
            float(item.get("ratio_limit", -2)) if ratio_opt is None else ratio_opt
        )
        eff_time = (
            int(item.get("seeding_time_limit", -2)) if time_opt is None else time_opt
        )
        eff_inactive = (
            int(item.get("inactive_seeding_time_limit", -2))
            if inactive_opt is None
            else inactive_opt
        )
        eff_action = (
            str(item.get("share_limit_action") or "Default")
            if action_opt is None
            else action_opt
        )
        eff_mode = (
            str(item.get("share_limits_mode") or "Default")
            if mode_opt is None
            else mode_opt
        )
        out_rows.append(
            {
                "hash": str(item.get("hash") or "").lower(),
                "name": str(item.get("name") or ""),
                "ratio_limit": eff_ratio,
                "seeding_time_limit": eff_time,
                "inactive_seeding_time_limit": eff_inactive,
                "share_limit_action": eff_action,
                "share_limits_mode": eff_mode,
            }
        )

    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "updated": is_write,
                    "count": len(out_rows),
                    "torrents": out_rows,
                    "warnings": warnings,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        for warn_msg in warnings:
            print(f"WARN: {warn_msg}", file=sys.stderr)
        for row in out_rows:
            r_txt = _format_limit_sentinel(row["ratio_limit"])
            t_txt = _format_limit_sentinel(row["seeding_time_limit"], unit="m")
            in_txt = _format_limit_sentinel(
                row["inactive_seeding_time_limit"], unit="m"
            )
            print(
                f"{row['hash'][:8]}  ratio={r_txt}  time={t_txt}  inactive={in_txt}"
                f"  action={row['share_limit_action']}  mode={row['share_limits_mode']}"
                f"  {helpers.printable(row['name'])}"
            )
    return 0


def _manage_torrent_seeding_defaults(
    code_dir: Path, state_dir: Path, rest: list[str], *, qbt_port: int
) -> int:
    as_json = False
    run_live_check = False
    confirm_delete = False
    patch: dict[str, Any] = {}
    action_key: str | None = None

    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg == "--json":
            as_json = True
        elif arg == "--check":
            run_live_check = True
        elif arg == "--confirm-delete":
            confirm_delete = True
        elif arg in (
            "--ratio",
            "--time",
            "--inactive-time",
            "--action",
            "--mode",
        ) or arg.startswith(
            ("--ratio=", "--time=", "--inactive-time=", "--action=", "--mode=")
        ):
            flag, sep, val = arg.partition("=")
            if not sep:
                idx += 1
                if idx >= len(rest):
                    raise ValueError(f"{flag} requires a value")
                val = rest[idx]
            low = val.strip().lower()
            if flag == "--ratio":
                if low == "off":
                    patch["max_ratio_enabled"] = False
                else:
                    try:
                        ratio_val = float(low)
                    except ValueError as exc:
                        raise ValueError(
                            "--ratio must be a non-negative number or 'off'"
                        ) from exc
                    if ratio_val < 0 or ratio_val > 10_000:
                        raise ValueError("--ratio must be between 0 and 10000")
                    patch["max_ratio_enabled"] = True
                    patch["max_ratio"] = ratio_val
            elif flag == "--time":
                if low == "off":
                    patch["max_seeding_time_enabled"] = False
                elif low.isdigit() and int(low) <= 525_600:
                    patch["max_seeding_time_enabled"] = True
                    patch["max_seeding_time"] = int(low)
                else:
                    raise ValueError(
                        "--time must be a non-negative integer (minutes) or 'off'"
                    )
            elif flag == "--inactive-time":
                if low == "off":
                    patch["max_inactive_seeding_time_enabled"] = False
                elif low.isdigit() and int(low) <= 525_600:
                    patch["max_inactive_seeding_time_enabled"] = True
                    patch["max_inactive_seeding_time"] = int(low)
                else:
                    raise ValueError(
                        "--inactive-time must be a non-negative integer "
                        "(minutes) or 'off'"
                    )
            elif flag == "--action":
                if low not in _SHARE_ACTION_TO_MAX_RATIO_ACT:
                    valid = ", ".join(_SHARE_ACTION_TO_MAX_RATIO_ACT)
                    raise ValueError(f"--action must be one of: {valid}")
                action_key = low
                patch["max_ratio_act"] = _SHARE_ACTION_TO_MAX_RATIO_ACT[low]
            else:
                if low not in ("match-any", "match-all"):
                    raise ValueError("--mode must be one of: match-any, match-all")
                patch["share_limits_mode"] = _SHARE_MODE_TO_API[low]
        else:
            raise ValueError(f"unknown torrent seeding-defaults option: {arg}")
        idx += 1

    if action_key == "remove-with-content" and not confirm_delete:
        raise ValueError(
            "refusing --action remove-with-content without --confirm-delete "
            "(deletes downloaded files automatically once limits are reached)"
        )

    client = _connect_verified_qbt(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    if patch:
        client.set_preferences(patch)

    prefs = client.fetch_preferences()
    warnings: list[str] = []
    if patch and _active_tracker_mode(state_dir) == "private" and (
        patch.get("max_ratio_enabled")
        or patch.get("max_seeding_time_enabled")
        or patch.get("max_inactive_seeding_time_enabled")
    ):
        warnings.append(
            "Private-tracker mode is active: ensure global seeding limits "
            "comply with your private trackers' Hit-and-Run rules."
        )

    act_code = int(prefs.get("max_ratio_act") or 0)
    act_name = _MAX_RATIO_ACT_TO_NAME.get(act_code, str(act_code))
    summary = {
        "schema_version": SCHEMA_VERSION,
        "updated": bool(patch),
        "max_ratio_enabled": bool(prefs.get("max_ratio_enabled", False)),
        "max_ratio": float(prefs.get("max_ratio", -1)),
        "max_seeding_time_enabled": bool(prefs.get("max_seeding_time_enabled", False)),
        "max_seeding_time": int(prefs.get("max_seeding_time", -1)),
        "max_inactive_seeding_time_enabled": bool(
            prefs.get("max_inactive_seeding_time_enabled", False)
        ),
        "max_inactive_seeding_time": int(prefs.get("max_inactive_seeding_time", -1)),
        "max_ratio_act": act_code,
        "action": act_name,
        "share_limits_mode": str(prefs.get("share_limits_mode") or "MatchAny"),
        "warnings": warnings,
    }

    if as_json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        for warn_msg in warnings:
            print(f"WARN: {warn_msg}", file=sys.stderr)
        ratio_txt = (
            f"{summary['max_ratio']:.2f}" if summary["max_ratio_enabled"] else "off"
        )
        time_txt = (
            f"{summary['max_seeding_time']}m"
            if summary["max_seeding_time_enabled"]
            else "off"
        )
        inactive_txt = (
            f"{summary['max_inactive_seeding_time']}m"
            if summary["max_inactive_seeding_time_enabled"]
            else "off"
        )
        print(
            f"Global Seeding Defaults: ratio={ratio_txt}  time={time_txt}  "
            f"inactive={inactive_txt}  action={act_name}  "
            f"mode={summary['share_limits_mode']}"
        )
    return 0


def _manage_torrent_export(
    code_dir: Path, state_dir: Path, rest: list[str], *, qbt_port: int
) -> int:
    as_json = False
    run_live_check = False
    force = False
    output_raw = ""
    positionals: list[str] = []

    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg == "--":
            positionals.extend(rest[idx + 1 :])
            break
        if arg == "--json":
            as_json = True
        elif arg == "--check":
            run_live_check = True
        elif arg == "--force":
            force = True
        elif arg in ("--output", "-o") or arg.startswith("--output="):
            if arg.startswith("--output="):
                output_raw = arg.split("=", 1)[1]
            else:
                idx += 1
                if idx >= len(rest):
                    raise ValueError(f"{arg} requires a file path")
                output_raw = rest[idx]
        elif arg.startswith("-"):
            raise ValueError(f"unknown torrent export option: {arg}")
        else:
            positionals.append(arg)
        idx += 1

    if len(positionals) != 1:
        raise ValueError("torrent export requires exactly one torrent hash prefix")
    if not output_raw:
        raise ValueError("torrent export requires --output PATH")

    out_path = Path(output_raw).expanduser()
    if not out_path.name or out_path.name in (".", ".."):
        raise ValueError("invalid --output file path")
    with suppress(FileNotFoundError):
        existing_stat = os.lstat(out_path)
        if stat.S_ISLNK(existing_stat.st_mode):
            raise ValueError(f"refusing to write through symbolic link: {out_path}")
        if stat.S_ISDIR(existing_stat.st_mode):
            raise ValueError(f"--output path is a directory: {out_path}")
        if not force:
            raise ValueError(
                f"output file already exists (pass --force to overwrite): {out_path}"
            )
    if not out_path.parent.is_dir():
        raise ValueError(f"output parent directory does not exist: {out_path.parent}")

    client = _connect_verified_qbt(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    items = client.fetch_torrents()
    resolved = _resolve_torrent_hashes(items, positionals)
    target = resolved[0]
    target_hash = str(target.get("hash") or "").lower()
    payload = client.export_torrent(target_hash)
    _atomic_write_private(out_path, payload, mode=0o600)

    is_private = _torrent_is_private(payload)
    warnings: list[str] = []
    if is_private is True:
        warnings.append(
            "Exported .torrent is marked private and may contain your personal "
            "tracker passkey; do not share it publicly."
        )

    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "hash": target_hash,
                    "output": str(out_path),
                    "bytes": len(payload),
                    "is_private": is_private,
                    "warnings": warnings,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        for warn_msg in warnings:
            print(f"WARN: {warn_msg}", file=sys.stderr)
        print(
            f"PASS: exported {target_hash[:8]} ({len(payload)} bytes) to {out_path}"
        )
    return 0


def manage_torrent(
    code_dir: Path,
    state_dir: Path,
    argv: list[str],
    *,
    qbt_port: int = TORRENT_WEBUI_PORT,
    stdin: Any = None,
) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(_torrent_usage())
        return 0
    subcmd, rest = argv[0], argv[1:]
    valid_subcmds = (
        "add",
        "list",
        "pause",
        "resume",
        "remove",
        "throttle",
        "limit",
        "schedule",
        "share-limits",
        "seeding-defaults",
        "reannounce",
        "recheck",
        "export",
        "watch-events",
        "dispatch-completion",
        "test-hooks",
    )
    if subcmd not in valid_subcmds:
        raise ValueError(f"unknown torrent subcommand: {subcmd}")
    if any(arg in ("-h", "--help") for arg in rest):
        print(_torrent_usage(subcmd))
        return 0
    if subcmd in ("watch-events", "dispatch-completion", "test-hooks"):
        return _manage_torrent_hooks(
            code_dir, state_dir, subcmd, rest, qbt_port=qbt_port
        )
    if subcmd == "throttle":
        return _manage_torrent_throttle(code_dir, state_dir, rest, qbt_port=qbt_port)
    if subcmd == "limit":
        return _manage_torrent_limit(code_dir, state_dir, rest, qbt_port=qbt_port)
    if subcmd == "schedule":
        return _manage_torrent_schedule(code_dir, state_dir, rest, qbt_port=qbt_port)
    if subcmd == "share-limits":
        return _manage_torrent_share_limits(
            code_dir, state_dir, rest, qbt_port=qbt_port
        )
    if subcmd == "seeding-defaults":
        return _manage_torrent_seeding_defaults(
            code_dir, state_dir, rest, qbt_port=qbt_port
        )
    if subcmd == "export":
        return _manage_torrent_export(code_dir, state_dir, rest, qbt_port=qbt_port)

    as_json = False
    run_live_check = False
    paused = False
    subfolder = ""
    filter_name = "all"
    all_flag = False
    delete_files = False
    positionals: list[str] = []

    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg == "--":
            positionals.extend(rest[idx + 1 :])
            break
        if arg == "--json":
            as_json = True
        elif arg == "--check":
            run_live_check = True
        elif subcmd == "add" and arg == "--paused":
            paused = True
        elif subcmd == "add" and (
            arg == "--subfolder" or arg.startswith("--subfolder=")
        ):
            if arg == "--subfolder":
                idx += 1
                if idx >= len(rest):
                    raise ValueError("--subfolder requires a value")
                subfolder = rest[idx]
            else:
                subfolder = arg.split("=", 1)[1]
        elif subcmd == "list" and (arg == "--filter" or arg.startswith("--filter=")):
            if arg == "--filter":
                idx += 1
                if idx >= len(rest):
                    raise ValueError("--filter requires a value")
                filter_name = rest[idx]
            else:
                filter_name = arg.split("=", 1)[1]
        elif subcmd in ("pause", "resume", "reannounce", "recheck") and arg == "--all":
            all_flag = True
        elif subcmd == "remove" and arg == "--all":
            raise ValueError(
                "refusing --all on torrent remove; pass explicit hash prefixes"
            )
        elif subcmd == "remove" and arg == "--delete-files":
            delete_files = True
        elif arg.startswith("-") and arg != "-":
            raise ValueError(f"unknown torrent {subcmd} option: {arg}")
        else:
            positionals.append(arg)
        idx += 1

    prepared: list[tuple[str, Any]] = []
    save_path = "/downloads"

    # Validate arguments before connecting so malformed inputs never hit the API.
    if subcmd == "list":
        if positionals:
            raise ValueError(f"unexpected torrent list arguments: {positionals[0]}")
        if filter_name not in ("active", "all", "completed", "issues"):
            raise ValueError("--filter must be one of: active, all, completed, issues")
    elif subcmd == "add":
        if not positionals:
            raise ValueError(
                "torrent add requires at least one magnet URI, .torrent path, or '-'"
            )
        clean_subfolder = _validate_torrent_subfolder(subfolder)
        save_path = (
            f"/downloads/{clean_subfolder}" if clean_subfolder else "/downloads"
        )
        raw_targets: list[str] = []
        used_stdin = False
        stream = sys.stdin if stdin is None else stdin
        for target in positionals:
            if target == "-":
                if used_stdin:
                    raise ValueError("'-' may only be specified once")
                used_stdin = True
                raw_text = stream.read(TORRENT_MAX_STDIN_BYTES + 1)
                if len(raw_text.encode("utf-8")) > TORRENT_MAX_STDIN_BYTES:
                    raise ValueError("stdin input exceeds 64 KiB safety limit")
                lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
                if len(lines) > TORRENT_MAX_STDIN_ITEMS:
                    raise ValueError(
                        f"stdin input exceeds {TORRENT_MAX_STDIN_ITEMS} items limit"
                    )
                raw_targets.extend(lines)
            else:
                raw_targets.append(target)
        if not raw_targets:
            raise ValueError("no torrent targets supplied")
        prepared: list[tuple[str, Any]] = []
        for target in raw_targets:
            if target.lower().startswith("magnet:?"):
                uri, info_hash = _validate_magnet_uri(target)
                prepared.append(("magnet", (uri, info_hash)))
            else:
                file_path = Path(target).expanduser()
                filename, payload = _read_torrent_file_safe(file_path)
                prepared.append(("file", (filename, payload)))
    elif subcmd in ("pause", "resume", "reannounce", "recheck"):
        if all_flag and positionals:
            raise ValueError(f"cannot combine --all with hash arguments on {subcmd}")
        if not all_flag and not positionals:
            raise ValueError(
                f"torrent {subcmd} requires --all or at least one hash prefix"
            )
    elif subcmd == "remove" and not positionals:
        raise ValueError("torrent remove requires at least one hash prefix")

    _require_verified_qbt_running(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    password = _read_qbt_password_secret(state_dir)
    client = QbtLoopbackClient(port=qbt_port)
    client.login(password)

    if subcmd == "list":
        transfer, items = client.fetch_snapshot()
        filtered = [
            item for item in items if _torrent_matches_filter(item, filter_name)
        ]
        if as_json:
            print(
                json.dumps(
                    {
                        "schema_version": SCHEMA_VERSION,
                        "filter": filter_name,
                        "transfer": transfer,
                        "count": len(filtered),
                        "torrents": filtered,
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            sys.stdout.write(
                _format_torrent_list_human(transfer, filtered, filter_name=filter_name)
            )
        return 0

    if subcmd == "add":
        env_path = state_dir / ".env"
        try:
            active_tracker_mode = helpers.resolve_tracker_mode(env_path, environ={})
        except (OSError, ValueError):
            active_tracker_mode = helpers.DEFAULT_TRACKER_MODE
        added: list[dict[str, Any]] = []
        add_warnings: list[str] = []
        for kind, data in prepared:
            if kind == "magnet":
                uri, info_hash = data
                if active_tracker_mode == "private":
                    add_warnings.append(
                        f"Magnet link [{info_hash[:8]}] added in private-tracker "
                        "mode: DHT and PeX are disabled, so metadata retrieval may "
                        "stall unless the magnet includes a working tracker."
                    )
                client.add_magnet(uri, save_path=save_path, paused=paused)
                added.append({"kind": "magnet", "info_hash": info_hash})
            else:
                filename, payload = data
                is_private = _torrent_is_private(payload)
                if active_tracker_mode == "public" and is_private is True:
                    add_warnings.append(
                        f"Private torrent '{helpers.printable(filename)}' added "
                        "in public-tracker mode: global DHT, PeX, and public "
                        "tracker sync are active. Many private trackers require "
                        "Private Trackers mode."
                    )
                elif active_tracker_mode == "private" and is_private is False:
                    add_warnings.append(
                        f"Public torrent '{helpers.printable(filename)}' added "
                        "in private-tracker mode: DHT, PeX, and automatic public "
                        "tracker injection are disabled."
                    )
                client.add_torrent_file(
                    filename, payload, save_path=save_path, paused=paused
                )
                entry: dict[str, Any] = {"kind": "file", "filename": filename}
                if is_private is not None:
                    entry["is_private"] = is_private
                added.append(entry)
        if as_json:
            print(
                json.dumps(
                    {
                        "schema_version": SCHEMA_VERSION,
                        "added": added,
                        "paused": paused,
                        "save_path": save_path,
                        "tracker_mode": active_tracker_mode,
                        "warnings": add_warnings,
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            for warn_msg in add_warnings:
                print(f"WARN: {warn_msg}", file=sys.stderr)
            state_note = " (paused)" if paused else ""
            labels = [
                item["info_hash"][:8]
                if item["kind"] == "magnet"
                else helpers.printable(item["filename"])
                for item in added
            ]
            if len(labels) == 1:
                print(
                    f"PASS: added 1 torrent to {save_path}{state_note} [{labels[0]}]"
                )
            else:
                print(f"PASS: added {len(added)} torrent(s) to {save_path}{state_note}")
                for label in labels:
                    print(f"  - {label}")
        return 0

    items = client.fetch_torrents()
    if all_flag:
        targets_resolved = items
    else:
        targets_resolved = _resolve_torrent_hashes(items, positionals)
    hashes = [str(item.get("hash") or "").lower() for item in targets_resolved]

    if subcmd == "pause":
        client.pause(hashes)
    elif subcmd == "resume":
        client.resume(hashes)
    elif subcmd == "reannounce":
        client.reannounce(hashes)
    elif subcmd == "recheck":
        client.recheck(hashes)
    elif subcmd == "remove":
        client.remove(hashes, delete_files=delete_files)

    if as_json:
        payload_out: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "action": subcmd,
            "count": len(hashes),
            "hashes": hashes,
        }
        if subcmd == "remove":
            payload_out["delete_files"] = delete_files
        print(json.dumps(payload_out, indent=2, sort_keys=True))
    else:
        suffix = " (files deleted)" if subcmd == "remove" and delete_files else ""
        print(f"PASS: {subcmd} applied to {len(hashes)} torrent(s){suffix}")
    return 0


# --------------------------------------------------------------------------
# Direct CLI command wrappers (used by lib/cli_main.py)
# --------------------------------------------------------------------------


def cmd_status(
    code_dir: Path, state_dir: Path, *, as_json: bool = False, probe: bool = False
) -> int:
    status_obj = collect_stack_status(code_dir, state_dir, probe=probe)
    if as_json:
        print(json.dumps(status_obj, indent=2, sort_keys=True))
    else:
        print(format_status_human(status_obj))
    return 0


def cmd_qbt_password(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    from_stdin = False
    skip_running_check = False
    for item in argv:
        if item == "--password-stdin":
            from_stdin = True
        elif item == "--no-running-check":
            skip_running_check = True
        elif item in ("-h", "--help"):
            print("Usage: gluetun-stack qbt-password [--password-stdin]")
            return 0
        elif item.startswith("-"):
            raise ValueError(f"unknown qbt-password option: {item}")
        else:
            raise ValueError(f"unexpected qbt-password argument: {item}")
    if from_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        if not sys.stdin.isatty():
            raise ValueError("pass --password-stdin when stdin is not a terminal")
        password = getpass.getpass("New qBittorrent Web UI password (user admin): ")
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            raise ValueError("passwords do not match")
    set_qbt_password(
        code_dir,
        state_dir,
        password,
        check_running=not skip_running_check,
    )
    print("PASS: updated qBittorrent Web UI password (username: admin)")
    return 0


def cmd_migrate(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    force = False
    old_arg = ""
    for item in argv:
        if item in ("-h", "--help"):
            print("Usage: gluetun-stack migrate OLD_CHECKOUT_DIR [--force]")
            return 0
        if item == "--force":
            force = True
        elif item.startswith("-"):
            raise ValueError(f"unknown migrate option: {item}")
        elif not old_arg:
            old_arg = item
        else:
            raise ValueError(f"unexpected migrate argument: {item}")
    if not old_arg:
        raise ValueError("migrate requires OLD_CHECKOUT_DIR")
    return migrate_checkout(Path(old_arg), code_dir, state_dir, force=force)
