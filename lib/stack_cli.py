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
import ipaddress
import json
import os
import platform
import plistlib
import re
import secrets
import shlex
import shutil
import signal
import stat
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Collection, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import country_ranking as ranking
import stack_helpers as helpers

SCHEMA_VERSION = 1
LAUNCHD_LABEL = "local.gluetun-stack.monitor"
QBT_CONFIG_ROOT = Path("qbittorrent/config")
QBT_CONFIG_REL = Path("qBittorrent/config/qBittorrent.conf")
QBT_CONFIG_FULL = QBT_CONFIG_ROOT / QBT_CONFIG_REL
QBT_PASSWORD_SECRET_NAME = "qbt_webui_password"  # noqa: S105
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


def _atomic_write_private(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    directory, name = helpers.open_parent_directory(path)
    temp_name = f".{name}.tmp-{secrets.token_hex(12)}"
    try:
        try:
            existing = os.open(
                name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
            )
        except FileNotFoundError:
            pass
        else:
            try:
                helpers.check_private_owner(os.fstat(existing), regular=True)
            finally:
                os.close(existing)
        fd = os.open(
            temp_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            mode,
            dir_fd=directory,
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                os.fchmod(handle.fileno(), mode)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(temp_name, dir_fd=directory)
    finally:
        os.close(directory)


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
) -> dict[str, Any]:
    qbt = _read_fragment(qbt_fragment)
    ipv4 = _read_fragment(ipv4_fragment)
    proxy_egress_ok = str(ipv4.get("proxy_reachable", "")) == "1"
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
        "proxy_reachable": (
            proxy_enabled
            and proxy_egress_ok
            and proxy_failed == 0
            and proxy_unknown == 0
        ),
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


def _query_posix_write_lock(fd: int) -> tuple[bool, int | None]:
    if sys.platform == "darwin":
        query = struct.pack("qqihh", 0, 0, 0, fcntl.F_WRLCK, os.SEEK_SET)
        res = fcntl.fcntl(fd, fcntl.F_GETLK, query)
        _, _, holder_pid, ltype, _ = struct.unpack("qqihh", res)
        if ltype != fcntl.F_UNLCK:
            return True, (holder_pid if holder_pid > 0 else None)
        return False, None
    try:
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True, None
    else:
        fcntl.lockf(fd, fcntl.LOCK_UN)
        return False, None


def _probe_monitor_live(state_dir: Path) -> tuple[bool, int | None, bool]:
    monitor_dir = state_dir / ".monitor"
    guard_path = monitor_dir / "monitor.guard"
    ready = (monitor_dir / "lock/ready").is_file()
    pid: int | None = None
    pid_file = monitor_dir / "lock/pid"
    if pid_file.is_file():
        with suppress(OSError, ValueError):
            pid_text = helpers.read_safe_text(pid_file, max_bytes=32).strip()
            if pid_text.isdigit() and int(pid_text) > 0:
                pid = int(pid_text)
    if not guard_path.exists():
        return False, None, False
    try:
        dir_fd = helpers._open_dir_fd(monitor_dir)
    except (OSError, ValueError):
        return False, None, False
    try:
        try:
            fd = os.open(
                "monitor.guard",
                os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=dir_fd,
            )
        except OSError:
            return False, None, False
        try:
            helpers.check_private_owner(os.fstat(fd), regular=True)
            locked, kernel_pid = _query_posix_write_lock(fd)
        except (OSError, ValueError):
            return False, None, False
        else:
            if locked:
                return True, (pid if pid is not None else kernel_pid), ready
            return False, None, False
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)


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


def _read_allowlisted_env(state_dir: Path) -> dict[str, str | None]:
    env_path = state_dir / ".env"
    keys = (
        ("downloads_path", "DOWNLOADS_PATH"),
        ("torrent_watch_path", "TORRENT_WATCH_PATH"),
        ("tz", "TZ"),
        ("vpn_mode", "VPN_MODE"),
        ("server_countries", "SERVER_COUNTRIES"),
        ("qbt_unforwarded_port", "QBT_UNFORWARDED_PORT"),
        ("stack_profile", "STACK_PROFILE"),
        ("tracker_mode", "TRACKER_MODE"),
        ("vpn_proxy_enabled", "VPN_PROXY_ENABLED"),
        ("vpn_proxy_port", "VPN_PROXY_PORT"),
        ("auto_start_vm", "AUTO_START_VM"),
    )
    result: dict[str, str | None] = {field: None for field, _ in keys}
    if not env_path.is_file():
        return result
    for field, key in keys:
        with suppress(OSError, ValueError):
            result[field] = helpers.dotenv_value(env_path, key)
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
    tracker_mode: str = helpers.DEFAULT_TRACKER_MODE,
) -> dict[str, Any]:
    previous = _load_existing_status(state_dir)
    prev_vpn = previous.get("vpn") if isinstance(previous.get("vpn"), dict) else {}
    prev_webui = (
        previous.get("webui") if isinstance(previous.get("webui"), dict) else {}
    )
    prev_proxy = (
        previous.get("proxy") if isinstance(previous.get("proxy"), dict) else {}
    )
    prev_alert = (
        previous.get("last_alert")
        if isinstance(previous.get("last_alert"), dict)
        else None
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

    if state in ("starting", "stopped", "leak"):
        country = None
        city = None
        exit_ip = None
        forwarded_port = None
        effective_mode = vpn_mode or prev_vpn.get("mode")
        webui_reachable = False
        proxy_reachable = False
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
            "clients_network": "gluetun-vpn-clients",
            "reachable": proxy_reachable,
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
    mon_live, _, _ = _probe_monitor_live(state_dir)
    if mon_live:
        raise ValueError(
            "a monitor is still active; stop the stack before switching"
        )
    monitor_dir = state_dir / ".monitor"
    lock_dir = monitor_dir / "lock"
    monitor_files = code_dir / "lib/monitor-files.py"
    if monitor_dir.exists() and monitor_files.is_file():
        rc, _ = helpers._run_bounded(
            [
                sys.executable,
                str(monitor_files),
                str(monitor_dir),
                "inspect-lock",
                "--require-unlocked",
            ],
            5.0,
            65536,
        )
        if rc != 0:
            raise ValueError(
                "monitor lock metadata indicates an active monitor or checker; "
                "stop the stack before switching"
            )
    monitor_lock_sh = code_dir / "lib/monitor-lock.sh"
    if lock_dir.exists() and monitor_lock_sh.is_file():
        probe_sh = (
            f"cd -- {shlex.quote(str(state_dir))} && "
            f". {shlex.quote(str(monitor_lock_sh))} && "
            "! monitor_lock_holder >/dev/null && "
            "! monitor_checker_holder >/dev/null"
        )
        holder_rc, _ = helpers._run_bounded(
            ["/bin/sh", "-eu", "-c", probe_sh], 5.0, 65536
        )
        if holder_rc != 0:
            raise ValueError(
                "a monitor or checker is still active; "
                "stop the stack before switching"
            )


def collect_stack_status(
    code_dir: Path, state_dir: Path, *, probe: bool = False
) -> dict[str, Any]:
    state_exists = state_dir.is_dir()
    runtime_record = (
        helpers.runtime_load(state_dir / ".runtime.json") if state_exists else None
    )
    env_cfg = _read_allowlisted_env(state_dir) if state_exists else {}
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
    saved_monitor = (
        saved_status.get("monitor")
        if isinstance(saved_status.get("monitor"), dict)
        else {}
    )
    saved_vpn = (
        saved_status.get("vpn") if isinstance(saved_status.get("vpn"), dict) else {}
    )
    saved_webui = (
        saved_status.get("webui") if isinstance(saved_status.get("webui"), dict) else {}
    )
    saved_proxy = (
        saved_status.get("proxy") if isinstance(saved_status.get("proxy"), dict) else {}
    )
    last_alert = (
        saved_status.get("last_alert")
        if isinstance(saved_status.get("last_alert"), dict)
        else None
    )

    try:
        env_path = (state_dir / ".env") if state_exists else None
        effective_profile, effective_proxy_enabled, effective_proxy_port = (
            helpers.resolve_stack_topology(env_path, environ={})
        )
        effective_tracker_mode = helpers.resolve_tracker_mode(env_path, environ={})
    except (OSError, ValueError):
        effective_profile = "full"
        effective_proxy_enabled = False
        effective_proxy_port = helpers.DEFAULT_VPN_PROXY_PORT
        effective_tracker_mode = helpers.DEFAULT_TRACKER_MODE
    if monitor_running and saved_status.get("profile") in helpers.STACK_PROFILES:
        effective_profile = str(saved_status["profile"])
    if monitor_running and saved_status.get("tracker_mode") in helpers.TRACKER_MODES:
        effective_tracker_mode = str(saved_status["tracker_mode"])
    if monitor_running and isinstance(saved_proxy.get("enabled"), bool):
        effective_proxy_enabled = saved_proxy["enabled"]
    if monitor_running and isinstance(saved_proxy.get("port"), int):
        effective_proxy_port = saved_proxy["port"]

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
            "clients_network": "gluetun-vpn-clients",
            "reachable": (
                bool(saved_proxy.get("reachable"))
                if monitor_running and effective_proxy_enabled
                else False
            ),
            "credentials_configured": state_exists
            and _proxy_credentials_configured(state_dir),
        },
        "last_alert": last_alert,
    }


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
    if status["last_alert"]:
        alert = status["last_alert"]
        lines.append(
            f"Alert:     [{alert.get('severity', 'warn')}] {alert.get('message', '')}"
        )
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


def extract_wireguard_private_key(conf_path: Path) -> str:
    """Extract and validate one 44-char base64 PrivateKey without echoing it."""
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
    return keys[0]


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
    wg_key = extract_wireguard_private_key(Path(wg_conf_str).expanduser())

    vpn_mode = opts["mode"]
    if vpn_mode not in helpers.VPN_MODES:
        raise ValueError(f"unsupported VPN mode: {vpn_mode}")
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

    for secret_name in (
        "wireguard_private_key",
        QBT_PASSWORD_SECRET_NAME,
        *helpers.PROXY_SECRET_FILES,
    ):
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

CONFIG_SPECS: dict[str, dict[str, Any]] = {
    "DOWNLOADS_PATH": {
        "kind": "downloads_path",
        "default": "",
        "requires_stop": True,
        "requires_restart": False,
    },
    "TORRENT_WATCH_PATH": {
        "kind": "watch_path",
        "default": "",
        "requires_stop": True,
        "requires_restart": False,
    },
    "TZ": {
        "kind": "tz",
        "default": "Europe/Berlin",
        "requires_stop": False,
        "requires_restart": True,
    },
    "VPN_MODE": {
        "kind": "vpn_mode",
        "default": "port-forwarding",
        "requires_stop": False,
        "requires_restart": True,
    },
    "SERVER_COUNTRIES": {
        "kind": "countries",
        "default": DEFAULT_COUNTRIES,
        "requires_stop": False,
        "requires_restart": True,
    },
    "IP_CHECK_URL": {
        "kind": "https_url",
        "default": "https://api.ipify.org",
        "requires_stop": False,
        "requires_restart": False,
    },
    "HOST_IP_CHECK_URL": {
        "kind": "https_url",
        "default": "",
        "requires_stop": False,
        "requires_restart": False,
    },
    "QBT_UNFORWARDED_PORT": {
        "kind": "port",
        "default": "6881",
        "requires_stop": False,
        "requires_restart": True,
    },
    "STARTUP_TIMEOUT_SECONDS": {
        "kind": "pos_int",
        "default": "180",
        "requires_stop": False,
        "requires_restart": False,
    },
    "LISTEN_RECHECK_SECONDS": {
        "kind": "non_neg_int",
        "default": "2",
        "requires_stop": False,
        "requires_restart": False,
    },
    "GEOIP_DB_MAX_AGE_DAYS": {
        "kind": "non_neg_int",
        "default": "35",
        "requires_stop": False,
        "requires_restart": False,
    },
    "MONITOR_TICK_SECONDS": {
        "kind": "pos_int",
        "default": "20",
        "requires_stop": False,
        "requires_restart": True,
    },
    "MONITOR_MIN_CHECK_INTERVAL_SECONDS": {
        "kind": "non_neg_int",
        "default": "60",
        "requires_stop": False,
        "requires_restart": True,
    },
    "MONITOR_BACKSTOP_SECONDS": {
        "kind": "non_neg_int",
        "default": "86400",
        "requires_stop": False,
        "requires_restart": True,
    },
    "MONITOR_BACKSTOP_JITTER_SECONDS": {
        "kind": "non_neg_int",
        "default": "1800",
        "requires_stop": False,
        "requires_restart": True,
    },
    "MONITOR_UNHEALTHY_GRACE_SECONDS": {
        "kind": "pos_int",
        "default": "180",
        "requires_stop": False,
        "requires_restart": True,
    },
    "MONITOR_MAX_CONSECUTIVE_UNKNOWN": {
        "kind": "pos_int",
        "default": "4",
        "requires_stop": False,
        "requires_restart": True,
    },
    "MONITOR_ALERT_COMMAND": {
        "kind": "literal",
        "default": "",
        "requires_stop": False,
        "requires_restart": True,
    },
    "PODMAN_COMPOSE_PROVIDER": {
        "kind": "exec_path",
        "default": "",
        "requires_stop": True,
        "requires_restart": False,
    },
    "STACK_PROFILE": {
        "kind": "stack_profile",
        "default": "full",
        "requires_stop": True,
        "requires_restart": False,
    },
    "TRACKER_MODE": {
        "kind": "tracker_mode",
        "default": helpers.DEFAULT_TRACKER_MODE,
        "requires_stop": True,
        "requires_restart": False,
    },
    "VPN_PROXY_ENABLED": {
        "kind": "bool_flag",
        "default": "0",
        "requires_stop": True,
        "requires_restart": False,
    },
    "VPN_PROXY_PORT": {
        "kind": "proxy_port",
        "default": str(helpers.DEFAULT_VPN_PROXY_PORT),
        "requires_stop": True,
        "requires_restart": False,
    },
    "AUTO_START_VM": {
        "kind": "bool_flag",
        "default": "0",
        "requires_stop": False,
        "requires_restart": False,
    },
    "VM_START_TIMEOUT_SECONDS": {
        "kind": "pos_int",
        "default": str(helpers.DEFAULT_VM_START_TIMEOUT_SECONDS),
        "requires_stop": False,
        "requires_restart": False,
    },
}

CONFIG_FLAG_MAP: dict[str, str] = {
    "--downloads": "DOWNLOADS_PATH",
    "--watch-path": "TORRENT_WATCH_PATH",
    "--tz": "TZ",
    "--vpn-mode": "VPN_MODE",
    "--countries": "SERVER_COUNTRIES",
    "--ip-check-url": "IP_CHECK_URL",
    "--host-ip-check-url": "HOST_IP_CHECK_URL",
    "--qbt-unforwarded-port": "QBT_UNFORWARDED_PORT",
    "--startup-timeout": "STARTUP_TIMEOUT_SECONDS",
    "--listen-recheck": "LISTEN_RECHECK_SECONDS",
    "--geoip-max-age": "GEOIP_DB_MAX_AGE_DAYS",
    "--monitor-tick": "MONITOR_TICK_SECONDS",
    "--monitor-min-check-interval": "MONITOR_MIN_CHECK_INTERVAL_SECONDS",
    "--monitor-backstop": "MONITOR_BACKSTOP_SECONDS",
    "--monitor-backstop-jitter": "MONITOR_BACKSTOP_JITTER_SECONDS",
    "--monitor-unhealthy-grace": "MONITOR_UNHEALTHY_GRACE_SECONDS",
    "--monitor-max-consecutive-unknown": "MONITOR_MAX_CONSECUTIVE_UNKNOWN",
    "--monitor-alert-command": "MONITOR_ALERT_COMMAND",
    "--podman-compose-provider": "PODMAN_COMPOSE_PROVIDER",
    "--profile": "STACK_PROFILE",
    "--tracker-mode": "TRACKER_MODE",
    "--proxy": "VPN_PROXY_ENABLED",
    "--proxy-port": "VPN_PROXY_PORT",
    "--auto-start-vm": "AUTO_START_VM",
    "--vm-start-timeout": "VM_START_TIMEOUT_SECONDS",
}

VPN_MODE_SWITCH_MAP: dict[str, tuple[str, str, str]] = {
    "port-forwarding": ("on", "on", "off"),
    "port-forwarding-off": ("off", "off", "off"),
    "secure-core": ("off", "off", "on"),
}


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
    raise ValueError(f"unsupported config kind: {kind}")


def _format_dotenv_line(key: str, value: str) -> str:
    if any(ch.isspace() or ch in ("#", "$", '"', "\\") for ch in value):
        if "'" in value:
            raise ValueError(f"{key} cannot be safely stored in .env")
        return f"{key}='{value}'"
    return f"{key}={value}"


def _update_dotenv_keys(
    env_path: Path, updates: dict[str, str], removals: set[str]
) -> None:
    if env_path.is_file():
        existing_text = helpers.read_safe_text(env_path, max_bytes=1024 * 1024)
        lines = existing_text.splitlines()
    else:
        lines = []
    handled: set[str] = set()
    output: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        match = helpers.DOTENV_ASSIGNMENT.fullmatch(stripped)
        if match:
            key = match.group(1)
            if key in removals:
                continue
            if key in updates:
                if key not in handled:
                    output.append(_format_dotenv_line(key, updates[key]))
                    handled.add(key)
                continue
        output.append(raw)
    for key, val in updates.items():
        if key not in handled:
            output.append(_format_dotenv_line(key, val))
    content = ("\n".join(output) + "\n").encode("utf-8")
    _atomic_write_private(env_path, content, mode=0o600)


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
    env_exists = env_path.is_file()
    settings: dict[str, dict[str, Any]] = {}
    for key, spec in CONFIG_SPECS.items():
        raw_val: str | None = None
        if env_exists:
            with suppress(OSError, ValueError):
                raw_val = helpers.dotenv_value(env_path, key)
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
        print(
            "Usage: gluetun-stack config <get|set|reset> [OPTIONS...]\n"
            "  get [--json]\n"
            "  set [--downloads PATH] [--watch-path PATH] [--tz ZONE] "
            "[--vpn-mode MODE] "
            "[--countries CSV] [--ip-check-url URL] [--host-ip-check-url URL] "
            "[--qbt-unforwarded-port N] [--startup-timeout N] "
            "[--listen-recheck N] [--geoip-max-age N] [--monitor-tick N] "
            "[--monitor-min-check-interval N] [--monitor-backstop N] "
            "[--monitor-backstop-jitter N] [--monitor-unhealthy-grace N] "
            "[--monitor-max-consecutive-unknown N] "
            "[--monitor-alert-command CMD] [--podman-compose-provider PATH] "
            "[--profile full|vpn-only] [--tracker-mode public|private] "
            "[--proxy on|off] [--proxy-port N] "
            "[--auto-start-vm on|off] [--vm-start-timeout N] "
            "[--json]\n"
            "  reset KEY [KEY...] [--json]"
        )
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
        if not updates and not removals:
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
    if (
        effective_proxy == "1"
        and effective_profile == "full"
        and effective_proxy_port == effective_qbt_port
    ):
        raise ValueError(
            f"VPN_PROXY_PORT ({effective_proxy_port}) must not collide with "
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
    prev_tracker_raw = (
        helpers.dotenv_value(env_path, "TRACKER_MODE") if env_path.is_file() else None
    )

    non_managed_updates = {
        k: v for k, v in updates.items() if k not in ("VPN_MODE", "SERVER_COUNTRIES")
    }
    if non_managed_updates or removals:
        _update_dotenv_keys(env_path, non_managed_updates, removals)

    if tracker_mode_touched:
        try:
            helpers.qbt_sync_tracker_mode(
                state_dir / QBT_CONFIG_ROOT, effective_tracker_mode
            )
        except Exception:
            if prev_tracker_raw is None:
                _update_dotenv_keys(env_path, {}, {"TRACKER_MODE"})
            else:
                _update_dotenv_keys(
                    env_path, {"TRACKER_MODE": prev_tracker_raw}, set()
                )
            raise
        if effective_tracker_mode != previous_tracker_mode:
            warnings.extend(
                _tracker_mode_transition_warnings(
                    previous_tracker_mode, effective_tracker_mode
                )
            )

    if managed_changed:
        pf, pf_only, sc_only = VPN_MODE_SWITCH_MAP[effective_mode]
        helpers.write_managed_env(
            env_path,
            {
                "VPN_MODE": effective_mode,
                "VPN_PORT_FORWARDING": pf,
                "PORT_FORWARD_ONLY": pf_only,
                "SECURE_CORE_ONLY": sc_only,
                "SERVER_COUNTRIES": effective_countries,
            },
        )

    touched = sorted(set(updates) | removals)
    requires_restart = any(CONFIG_SPECS[k]["requires_restart"] for k in touched)
    result = {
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

    if catalog_path.is_file():
        try:
            catalog_timestamp = helpers.catalog_timestamp(catalog_path)
            servers = helpers.load_servers(catalog_path)
            offered = helpers.countries_from_catalog(catalog_path, effective_mode)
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
            "<status | --wg-conf PATH [--force]> [--json]"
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

    wg_conf = ""
    force = False
    idx = 0
    while idx < len(clean):
        item = clean[idx]
        if item == "--force":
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
        raise ValueError(f"unknown wireguard-key option: {item}")
    if not wg_conf:
        raise ValueError("--wg-conf PATH is required")

    effective_code_dir = (
        code_dir if code_dir is not None else Path(__file__).resolve().parents[1]
    )
    wg_key = extract_wireguard_private_key(Path(wg_conf).expanduser())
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
                {"installed": True, "path": str(installed_path)},
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(f"PASS: installed WireGuard private key at {installed_path}")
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
    entries: list[dict[str, Any]] = []

    def _add_candidate(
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
        entries.append(
            {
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
        )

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
                _add_candidate("docker", cname, label, installed=True, endpoint=ep)
        if docker_app and ("docker", "desktop-linux") not in seen:
            _add_candidate("docker", "desktop-linux", "Docker Desktop", installed=True)
        if shutil.which("colima") and ("docker", "colima") not in seen:
            _add_candidate("docker", "colima", "Colima (Docker)", installed=True)
    elif docker_app:
        _add_candidate("docker", "desktop-linux", "Docker Desktop", installed=True)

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
                        _add_candidate(
                            "podman", cname, label, installed=True, endpoint=ep
                        )
        if ("podman", "podman-machine-default") not in seen:
            _add_candidate(
                "podman", "podman-machine-default", "Rootless Podman", installed=True
            )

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
                ver_match = re.fullmatch(
                    r"(\d+)\.\d+\.\d+(?:[-+][A-Za-z0-9_.-]+)?", ver_txt
                )
                if vrc != 0 or not ver_match or int(ver_match[1]) < 28:
                    raise ValueError(
                        "Docker Engine 28.0.0 or newer is required for "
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
        print(json.dumps(selected, indent=2, sort_keys=True))
    else:
        print(f"PASS: selected runtime {engine} ({name})")
    return 0


# --------------------------------------------------------------------------
# Shared VPN proxy helpers (`proxy`, `run`)
# --------------------------------------------------------------------------


def _build_proxy_url(state_dir: Path, port: int) -> str:
    from urllib.parse import quote

    user, password = helpers.read_proxy_client_credentials(state_dir)
    return (
        f"http://{quote(user, safe='')}:{quote(password, safe='')}"
        f"@127.0.0.1:{port}"
    )


def _proxy_env_dict(proxy_url: str) -> dict[str, str]:
    return {
        "HTTP_PROXY": proxy_url,
        "HTTPS_PROXY": proxy_url,
        "ALL_PROXY": proxy_url,
        "http_proxy": proxy_url,
        "https_proxy": proxy_url,
        "all_proxy": proxy_url,
        "NO_PROXY": "",
        "no_proxy": "",
    }


def _format_container_example(port: int) -> str:
    body = (
        "# Attach another container exclusively to `gluetun-vpn-clients` "
        "(internal: true).\n"
        "# That network has no default internet route, so the container fails closed\n"
        "# if the VPN stack stops and can reach only `vpn-proxy:8888`.\n"
        "# Use PROXY_USER and PROXY_PASS stored in "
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
        "      NO_PROXY: \"\"\n\n"
        "networks:\n"
        "  gluetun-vpn-clients:\n"
        "    external: true\n\n"
        "# One-off CLI container example (Docker or Podman):\n"
        "#   docker run --rm --network gluetun-vpn-clients \\\n"
        "#     -e HTTP_PROXY='http://<PROXY_USER>:<PROXY_PASS>@vpn-proxy:8888' \\\n"
        "#     -e HTTPS_PROXY='http://<PROXY_USER>:<PROXY_PASS>@vpn-proxy:8888' \\\n"
        "#     curlimages/curl -4 -sS https://api.ipify.org\n"
    )
    return (
        body
        + f"# Host proxy endpoint: http://127.0.0.1:{port} "
        + "(use `gluetun-stack run -- <cmd>` on macOS)"
    )


def manage_proxy(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(
            "Usage: gluetun-stack proxy <subcommand> [OPTIONS]\n\n"
            "Subcommands:\n"
            "  status [--json]           Show shared proxy status (redacted)\n"
            "  url                       Print authenticated host proxy URL\n"
            "  env                       Print POSIX shell export statements\n"
            "  rotate-credentials [--json] Regenerate mode-600 proxy secrets\n"
            "  container-example         Print internal-network container snippet"
        )
        return 0
    subcmd, rest = argv[0], argv[1:]
    as_json = "--json" in rest
    rest = [item for item in rest if item != "--json"]
    if rest:
        raise ValueError(f"unexpected proxy arguments: {' '.join(rest)}")

    env_path = state_dir / ".env" if (state_dir / ".env").is_file() else None
    profile, proxy_enabled, proxy_port = helpers.resolve_stack_topology(
        env_path, environ={}
    )

    if subcmd == "status":
        status = collect_stack_status(code_dir, state_dir, probe=False)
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
            print(
                "Container:   http://vpn-proxy:8888 "
                f"(network: {payload['clients_network']})"
            )
            creds_label = (
                "present" if payload["credentials_configured"] else "not generated"
            )
            print(f"Credentials: {creds_label}")
            print(f"Reachable:   {'yes' if payload['reachable'] else 'no'}")
        return 0

    if subcmd == "container-example":
        print(_format_container_example(proxy_port))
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
            print(json.dumps({"rotated": True}, indent=2, sort_keys=True))
        else:
            print("PASS: rotated shared VPN proxy credentials under secrets/")
        return 0

    if subcmd in ("url", "env"):
        if not proxy_enabled:
            raise ValueError(
                "shared VPN proxy is disabled; enable it with "
                "`gluetun-stack config set --proxy on`"
            )
        proxy_url = _build_proxy_url(state_dir, proxy_port)
        if subcmd == "url":
            print(proxy_url)
            return 0
        for key, val in _proxy_env_dict(proxy_url).items():
            print(f"export {key}={shlex.quote(val)}")
        return 0

    raise ValueError(f"unknown proxy subcommand: {subcmd}")


def run_via_proxy(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(
            "Usage: gluetun-stack run [--check] [--] COMMAND [ARGS...]\n\n"
            "Run a command with HTTP_PROXY/HTTPS_PROXY/ALL_PROXY pointed at the\n"
            "verified local shared VPN proxy. Refuses to launch unless the VPN\n"
            "stack and proxy are verified and running."
        )
        return 0

    run_live_check = False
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
    if not proxy_enabled:
        raise ValueError(
            "shared VPN proxy is disabled; enable it with "
            "`gluetun-stack config set --proxy on` and restart the stack"
        )

    status = collect_stack_status(code_dir, state_dir, probe=True)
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
    child_env = os.environ.copy()
    child_env.update(_proxy_env_dict(proxy_url))
    os.execvpe(command[0], command, child_env)  # noqa: S606
    return 0


# --------------------------------------------------------------------------
# Redacted diagnostics (`gluetun-stack diagnose`)
# --------------------------------------------------------------------------

MAX_DIAGNOSTIC_SECRET_BYTES = 4096
MAX_DIAGNOSTIC_LOG_BYTES = 512 * 1024
DIAGNOSE_DEFAULT_LOG_LINES = 80
DIAGNOSE_MAX_LOG_LINES = 500
DIAGNOSE_VERDICT_MAP: dict[int, str] = {
    0: "pass",
    1: "fail",
    2: "unknown",
    3: "leak_stopped",
    4: "leak_unconfirmed",
    5: "not_ready",
}
DIAGNOSE_ENV_ALLOWLIST: tuple[str, ...] = (
    "STACK_PROFILE",
    "TRACKER_MODE",
    "VPN_MODE",
    "VPN_PORT_FORWARDING",
    "PORT_FORWARD_ONLY",
    "SECURE_CORE_ONLY",
    "SERVER_COUNTRIES",
    "TZ",
    "VPN_PROXY_ENABLED",
    "VPN_PROXY_PORT",
    "AUTO_START_VM",
    "VM_START_TIMEOUT_SECONDS",
    "STARTUP_TIMEOUT_SECONDS",
    "LISTEN_RECHECK_SECONDS",
    "QBT_UNFORWARDED_PORT",
    "GEOIP_DB_MAX_AGE_DAYS",
    "MONITOR_TICK_SECONDS",
    "MONITOR_MIN_CHECK_INTERVAL_SECONDS",
    "MONITOR_BACKSTOP_SECONDS",
    "MONITOR_BACKSTOP_JITTER_SECONDS",
    "MONITOR_UNHEALTHY_GRACE_SECONDS",
    "MONITOR_MAX_CONSECUTIVE_UNKNOWN",
)

_ANSI_ESCAPE_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
)
_USER_PATH_RE = re.compile(r"/(?:private/)?Users/[^/\s\"'`:;,)\]]+")
_HOME_PATH_RE = re.compile(r"/home/[^/\s\"'`:;,)\]]+")
_SSH_USER_RE = re.compile(r"(ssh://)[^@\s/]+@")
_URL_USERINFO_RE = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^:@/\s]+):([^@/\s]+)@"
)
_URL_QUERY_RE = re.compile(r"(https?://[^\s?#\"']+)\?[^\s#\"']+")
_AUTH_HEADER_RE = re.compile(
    r"(?i)(Proxy-Authorization|Authorization)\s*:\s*(?:Basic|Bearer|Digest)\s+\S+"
)
_COOKIE_HEADER_RE = re.compile(r"(?i)(Set-Cookie|Cookie)\s*:\s*[^\r\n]+")
_SID_COOKIE_RE = re.compile(r"(?i)\bSID=[A-Za-z0-9._~+/=-]+")
_BYTEARRAY_RE = re.compile(r"@ByteArray\([^)\r\n]*\)")
_SENSITIVE_KV_RE = re.compile(
    r"(?i)\b("
    r"PrivateKey|PresharedKey|WIREGUARD_PRIVATE_KEY|WIREGUARD_PRESHARED_KEY|"
    r"HTTPPROXY_USER|HTTPPROXY_PASSWORD|Password_PBKDF2|web_ui_password|"
    r"password|passwd|secret|token|api_key"
    r")(\s*[=:]\s*)([^\s,;'\"}\]]+)"
)
_WG_KEY_LITERAL_RE = re.compile(
    r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{43}=(?![A-Za-z0-9+/=])"
)
_IPV4_CANDIDATE_RE = re.compile(
    r"(?<![0-9.vV])(\d{1,3}(?:\.\d{1,3}){3})(?![0-9.])"
)
_IPV6_CANDIDATE_RE = re.compile(
    r"(?<![0-9A-Fa-f:])([0-9A-Fa-f:]{2,39}(?:%[A-Za-z0-9_.-]+)?)(?![0-9A-Fa-f:])"
)


def _strip_control_preserve_newlines(text: str) -> str:
    cleaned = _ANSI_ESCAPE_RE.sub("", text)
    return "\n".join(helpers.printable(line) for line in cleaned.splitlines())


def _safe_file_mode_octal(path: Path) -> str | None:
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return None
    return oct(stat.S_IMODE(info.st_mode))


def _collect_local_secret_scrub_values(state_dir: Path) -> set[str]:
    """Read local secret values purely in memory to scrub accidental echoes."""
    values: set[str] = set()
    secrets_dir = state_dir / "secrets"
    secret_files = (
        "wireguard_private_key",
        QBT_PASSWORD_SECRET_NAME,
        *helpers.PROXY_SECRET_FILES,
    )
    for name in secret_files:
        path = secrets_dir / name
        with suppress(OSError, ValueError):
            text = helpers.read_safe_text(
                path, max_bytes=MAX_DIAGNOSTIC_SECRET_BYTES
            ).strip()
            if len(text) >= 6:
                values.add(text)
    for conf_name in ("qBittorrent.conf", "qBittorrent_new.conf"):
        conf_path = state_dir / QBT_CONFIG_ROOT / "qBittorrent/config" / conf_name
        with suppress(OSError, ValueError):
            raw = helpers.read_safe_text(
                conf_path, max_bytes=helpers.MAX_QBT_CONFIG_BYTES
            )
            for line in raw.splitlines():
                stripped = line.strip()
                if "Password_PBKDF2" in stripped and "=" in stripped:
                    _, val = stripped.split("=", 1)
                    val = val.strip()
                    if len(val) >= 6:
                        values.add(val)
                    if val.startswith("@ByteArray(") and val.endswith(")"):
                        inner = val[len("@ByteArray(") : -1]
                        if len(inner) >= 6:
                            values.add(inner)
                        if ":" in inner:
                            for part in inner.split(":"):
                                if len(part) >= 6:
                                    values.add(part)
    return values


def _build_diagnostic_path_replacements(
    code_dir: Path, state_dir: Path
) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    env_path = state_dir / ".env"
    if env_path.is_file() and not env_path.is_symlink():
        with suppress(OSError, ValueError):
            dl = helpers.dotenv_value(env_path, "DOWNLOADS_PATH")
            if dl:
                pairs.append((dl, "<DOWNLOADS_PATH>"))
                with suppress(OSError):
                    pairs.append((str(Path(dl).resolve()), "<DOWNLOADS_PATH>"))
        with suppress(OSError, ValueError):
            wp = helpers.dotenv_value(env_path, "TORRENT_WATCH_PATH")
            if wp:
                pairs.append((wp, "<TORRENT_WATCH_PATH>"))
                with suppress(OSError):
                    pairs.append((str(Path(wp).resolve()), "<TORRENT_WATCH_PATH>"))
    for path, token in (
        (state_dir, "<STATE_DIR>"),
        (code_dir, "<CODE_DIR>"),
    ):
        pairs.append((str(path), token))
        with suppress(OSError):
            pairs.append((str(path.resolve()), token))
    with suppress(OSError, RuntimeError):
        home = str(Path.home())
        if home and home != "/":
            pairs.append((home, "<HOME>"))
    seen: set[str] = set()
    unique: list[tuple[str, str]] = []
    for raw, token in sorted(pairs, key=lambda item: len(item[0]), reverse=True):
        if raw and raw != "/" and raw not in seen:
            seen.add(raw)
            unique.append((raw, token))
    return unique


def _scrub_ipv4_match(match: re.Match[str]) -> str:
    candidate = match.group(1)
    try:
        addr = ipaddress.IPv4Address(candidate)
    except ValueError:
        return candidate
    if addr.is_loopback or addr.is_unspecified:
        return candidate
    return "<REDACTED_IP>"


def _scrub_ipv6_match(match: re.Match[str]) -> str:
    candidate = match.group(1)
    if ":" not in candidate:
        return candidate
    base = candidate.split("%", 1)[0]
    try:
        addr = ipaddress.IPv6Address(base)
    except ValueError:
        return candidate
    if addr.is_loopback or addr.is_unspecified:
        return candidate
    return "<REDACTED_IP>"


def redact_diagnostic_text(
    text: str,
    *,
    redact_ips: bool = True,
    path_replacements: Sequence[tuple[str, str]] = (),
    secret_literals: Collection[str] = (),
) -> str:
    """Apply layered redaction to diagnostic text."""
    result = _strip_control_preserve_newlines(text)
    for secret in sorted(secret_literals, key=len, reverse=True):
        if secret and len(secret) >= 6 and secret in result:
            result = result.replace(secret, "<REDACTED_SECRET>")
    for raw_path, placeholder in path_replacements:
        if raw_path and raw_path in result:
            result = result.replace(raw_path, placeholder)
    result = _USER_PATH_RE.sub("<HOME>", result)
    result = _HOME_PATH_RE.sub("<HOME>", result)
    result = _SSH_USER_RE.sub(r"\1<REDACTED_USER>@", result)
    result = _URL_USERINFO_RE.sub(r"\1<REDACTED_CREDENTIALS>@", result)
    result = _URL_QUERY_RE.sub(r"\1?<REDACTED_QUERY>", result)
    result = _AUTH_HEADER_RE.sub(r"\1: <REDACTED>", result)
    result = _COOKIE_HEADER_RE.sub(r"\1: <REDACTED>", result)
    result = _SID_COOKIE_RE.sub("SID=<REDACTED>", result)
    result = _BYTEARRAY_RE.sub("@ByteArray(<REDACTED>)", result)
    result = _SENSITIVE_KV_RE.sub(r"\1\2<REDACTED>", result)
    result = _WG_KEY_LITERAL_RE.sub("<REDACTED_KEY>", result)
    if redact_ips:
        result = _IPV4_CANDIDATE_RE.sub(_scrub_ipv4_match, result)
        result = _IPV6_CANDIDATE_RE.sub(_scrub_ipv6_match, result)
    return result


def redact_diagnostic_data(
    obj: Any,
    *,
    redact_ips: bool = True,
    path_replacements: Sequence[tuple[str, str]] = (),
    secret_literals: Collection[str] = (),
) -> Any:
    """Recursively redact every string value in a JSON-compatible structure."""
    if isinstance(obj, str):
        return redact_diagnostic_text(
            obj,
            redact_ips=redact_ips,
            path_replacements=path_replacements,
            secret_literals=secret_literals,
        )
    if isinstance(obj, dict):
        return {
            k: redact_diagnostic_data(
                v,
                redact_ips=redact_ips,
                path_replacements=path_replacements,
                secret_literals=secret_literals,
            )
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [
            redact_diagnostic_data(
                item,
                redact_ips=redact_ips,
                path_replacements=path_replacements,
                secret_literals=secret_literals,
            )
            for item in obj
        ]
    return obj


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
    """Resolve (provider, supports_no_trunc, podman_machine) via stack_helpers."""
    env = helpers._clean_routing_env()
    env["GLUETUN_STACK_HOME"] = str(env_file.parent)
    helpers._apply_dotenv_podman_provider(env, env_file)
    rc, raw = helpers._run_bounded(
        [
            sys.executable,
            str(Path(helpers.__file__).resolve()),
            "compose-ready",
            "--",
            engine,
            name,
            endpoint,
        ],
        10.0,
        65536,
        env=env,
    )
    if rc != 0:
        raise ValueError("a supported Compose provider is required")
    lines = raw.decode("utf-8", errors="replace").splitlines()
    provider = lines[0].strip() if len(lines) > 0 else ""
    no_trunc = (lines[1].strip() == "1") if len(lines) > 1 else False
    podman_machine = lines[2].strip() if len(lines) > 2 else ""
    if not provider:
        raise ValueError("could not determine Compose provider")
    return provider, no_trunc, podman_machine


def _run_verified_compose_capture(
    code_dir: Path,
    state_dir: Path,
    runtime_record: dict[str, str],
    arguments: list[str],
    *,
    timeout: float = 15.0,
    byte_limit: int = 512 * 1024,
) -> tuple[int, bytes]:
    """Run a pinned Compose command with endpoint verification and clean env."""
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
    profile, proxy_enabled, _ = helpers.resolve_stack_topology(env_file, environ={})
    watch_enabled = helpers.resolve_watch_enabled(
        env_file, profile=profile, environ={}
    )
    trackers_sync_enabled = helpers.resolve_trackers_sync_enabled(
        env_file, profile=profile, environ={}
    )
    file_args: list[str] = []
    for compose_file in helpers.compose_file_paths(
        code_dir,
        engine,
        profile=profile,
        proxy_enabled=proxy_enabled,
        watch_enabled=watch_enabled,
        trackers_sync_enabled=trackers_sync_enabled,
    ):
        file_args.extend(["--file", compose_file])
    base_args = [
        "--project-name",
        "gluetun-stack",
        "--project-directory",
        str(state_dir),
        *file_args,
        "--env-file",
        str(env_file),
        *arguments,
    ]
    if provider == "podman":
        cmd = ["podman", "--connection", name, "compose", *base_args]
    elif provider == "plugin":
        cmd = ["docker", "--context", name, "compose", *base_args]
    elif provider == "standalone":
        cmd = ["docker-compose", *base_args]
    else:
        return 2, b""

    effective_assets = (
        "." if code_dir.resolve() == state_dir.resolve() else str(state_dir / "assets")
    )
    env = helpers._clean_routing_env()
    if provider == "podman":
        helpers._apply_dotenv_podman_provider(env, env_file)
    for var in helpers.COMPOSE_SCRUB_VARS:
        env.pop(var, None)
    env["COMPOSE_PROJECT_NAME"] = "gluetun-stack"
    env["COMPOSE_IGNORE_ORPHANS"] = "false"
    env["COMPOSE_REMOVE_ORPHANS"] = "false"
    env["STACK_ASSETS_DIR"] = effective_assets
    env["STACK_STATE_DIR"] = str(state_dir)
    if engine == "docker":
        env["DOCKER_CONTEXT"] = name
        env["DOCKER_HOST"] = endpoint
        env["DOCKER_TLS_VERIFY"] = ""
        env["DOCKER_CERT_PATH"] = ""
    else:
        env["CONTAINER_CONNECTION"] = name
        env["DOCKER_CONTEXT"] = ""
        env["DOCKER_TLS_VERIFY"] = ""
        env["DOCKER_CERT_PATH"] = ""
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
    for row in rows:
        if not isinstance(row, dict):
            continue
        if helpers._oneoff_label(row) == "true":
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
        try:
            rc, insp_raw = _run_verified_engine_capture(
                engine,
                name,
                endpoint,
                [
                    "inspect",
                    "--format",
                    "{{.State.Status}}\t{{.State.Running}}\t{{.State.ExitCode}}"
                    "\t{{.RestartCount}}\t{{.Image}}"
                    "\t{{if .State.Health}}{{.State.Health.Status}}{{end}}",
                    cid,
                ],
                timeout=5.0,
                byte_limit=16384,
            )
            if rc == 0:
                parts = insp_raw.decode("utf-8", errors="replace").strip().split("\t")
                if len(parts) >= 5:
                    entry["status"] = parts[0] or entry["status"]
                    entry["running"] = parts[1].lower() == "true"
                    if parts[2].isdigit():
                        entry["exit_code"] = int(parts[2])
                    if parts[3].isdigit():
                        entry["restart_count"] = int(parts[3])
                    entry["image_id"] = parts[4] or None
                    if len(parts) >= 6 and parts[5]:
                        entry["health"] = parts[5]
        except (OSError, ValueError, helpers._CommandTimeout):
            pass
        out.append(entry)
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
        raw = helpers.read_safe_text(env_path, max_bytes=262144)
    except (OSError, ValueError):
        return {"present": False, "keys": {}, "extra_env_keys_count": 0}
    allowlisted: dict[str, Any] = {}
    extra_keys = 0
    seen_keys: set[str] = set()
    for line in raw.splitlines():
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
        if key in DIAGNOSE_ENV_ALLOWLIST:
            with suppress(OSError, ValueError):
                allowlisted[key] = helpers.dotenv_value(env_path, key)
        elif key in (
            "IP_CHECK_URL",
            "HOST_IP_CHECK_URL",
        ):
            with suppress(OSError, ValueError):
                val = helpers.dotenv_value(env_path, key)
                if val:
                    allowlisted[key] = (
                        val
                        if val == "https://api.ipify.org"
                        else "<CUSTOM_HTTPS_URL>"
                    )
        elif key == "DOWNLOADS_PATH":
            with suppress(OSError, ValueError):
                dl = helpers.dotenv_value(env_path, key)
                allowlisted["DOWNLOADS_PATH"] = {
                    "configured": bool(dl),
                    "exists": bool(dl and Path(dl).is_dir()),
                    "path": "<DOWNLOADS_PATH>" if dl else None,
                }
        elif key == "TORRENT_WATCH_PATH":
            with suppress(OSError, ValueError):
                wp = helpers.dotenv_value(env_path, key)
                allowlisted["TORRENT_WATCH_PATH"] = {
                    "configured": bool(wp),
                    "exists": bool(wp and Path(wp).is_dir()),
                    "path": "<TORRENT_WATCH_PATH>" if wp else None,
                }
        elif key == "MONITOR_ALERT_COMMAND":
            with suppress(OSError, ValueError):
                cmd_val = helpers.dotenv_value(env_path, key)
                allowlisted["MONITOR_ALERT_COMMAND"] = (
                    "<REDACTED_SET>" if cmd_val else None
                )
        elif key == "PODMAN_COMPOSE_PROVIDER":
            with suppress(OSError, ValueError):
                prov_val = helpers.dotenv_value(env_path, key)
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
    env.pop("STACK_CHECKER_REPORT", None)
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
        if engine == "docker":
            docker_ver_err: str | None = None
            try:
                v_rc, v_raw = _run_verified_engine_capture(
                    engine,
                    name,
                    endpoint,
                    ["version", "--format", "{{.Server.Version}}"],
                    timeout=10.0,
                    byte_limit=16384,
                )
            except (OSError, ValueError, helpers._CommandTimeout) as exc:
                docker_ver_err = str(exc)
            else:
                ver_txt = v_raw.decode("utf-8", errors="replace").strip()
                ver_match = re.fullmatch(
                    r"(\d+)\.\d+\.\d+(?:[-+][A-Za-z0-9_.-]+)?", ver_txt
                )
                if v_rc != 0 or not ver_match:
                    docker_ver_err = "could not determine the Docker server version"
                elif int(ver_match.group(1)) < 28:
                    docker_ver_err = (
                        "Docker Engine 28.0.0 or newer is required "
                        "for loopback-only publication"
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
        if engine == "docker":
            docker_ver_err: str | None = None
            try:
                v_rc, v_raw = _run_verified_engine_capture(
                    engine,
                    name,
                    endpoint,
                    ["version", "--format", "{{.Server.Version}}"],
                    timeout=10.0,
                    byte_limit=16384,
                )
            except (OSError, ValueError, helpers._CommandTimeout) as exc:
                docker_ver_err = str(exc)
            else:
                ver_txt = v_raw.decode("utf-8", errors="replace").strip()
                ver_match = re.fullmatch(
                    r"(\d+)\.\d+\.\d+(?:[-+][A-Za-z0-9_.-]+)?", ver_txt
                )
                if v_rc != 0 or not ver_match:
                    docker_ver_err = "could not determine the Docker server version"
                elif int(ver_match.group(1)) < 28:
                    docker_ver_err = (
                        "Docker Engine 28.0.0 or newer is required "
                        "for loopback-only publication"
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
        vpn_config_changed = (target_mode != previous_mode) or (
            target_countries != previous_countries
        )
        tracker_mode_changed = target_tracker_mode != previous_tracker_mode
        config_changed = vpn_config_changed or tracker_mode_changed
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
                qbt_client = QbtLoopbackClient(port=TORRENT_WEBUI_PORT)
                qbt_client.login(pw)
                _, loaded_items = qbt_client.fetch_snapshot()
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
        if vpn_config_changed:
            pf, pf_only, sc_only = VPN_MODE_SWITCH_MAP[target_mode]
            helpers.write_managed_env(
                env_file,
                {
                    "VPN_MODE": target_mode,
                    "VPN_PORT_FORWARDING": pf,
                    "PORT_FORWARD_ONLY": pf_only,
                    "SECURE_CORE_ONLY": sc_only,
                    "SERVER_COUNTRIES": target_countries,
                },
            )
        if tracker_mode_changed:
            _update_dotenv_keys(
                env_file, {"TRACKER_MODE": target_tracker_mode}, set()
            )
            if profile == "full":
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
        if emit_to is not None:
            emit_to.write("Starting VPN and running live verification...\n")
            emit_to.flush()
        start_rc, start_out = _stream_lifecycle_script(
            code_dir / "start-stack.sh",
            [],
            code_dir=code_dir,
            state_dir=state_dir,
            extra_env={"MONITOR_DISABLE": "1"},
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
    tracker_mode: str | None = None
    as_json = False
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg in ("-h", "--help"):
            print(
                "Usage: gluetun-stack reconnect [--mode MODE] [--countries CSV] "
                "[--tracker-mode public|private] [--json]\n\n"
                "Perform an ordered stop and verified start under lifecycle.guard\n"
                "to rotate the VPN exit IP or switch mode/countries atomically.\n"
                "On a failed or cancelled switch, .env (and qBittorrent.conf when\n"
                "switching tracker mode) are reverted and the stack stays stopped."
            )
            return 0
        if arg == "--json":
            as_json = True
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

TORRENT_WEBUI_PORT = 8080
TORRENT_MAX_MAGNET_BYTES = 16 * 1024
TORRENT_MAX_FILE_BYTES = 20 * 1024 * 1024
TORRENT_MAX_SUBFOLDER_BYTES = 240
TORRENT_MAX_STDIN_BYTES = 64 * 1024
TORRENT_MAX_STDIN_ITEMS = 50
TORRENT_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
TORRENT_REQUEST_TIMEOUT_SECONDS = 10.0
TORRENT_MIN_HASH_PREFIX = 4

_TORRENT_PAUSED_STATES = frozenset({"pausedDL", "pausedUP", "stoppedDL", "stoppedUP"})
_TORRENT_COMPLETED_STATES = frozenset(
    {"uploading", "stalledUP", "forcedUP", "queuedUP", "pausedUP", "stoppedUP"}
)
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


class QbtClientError(ValueError):
    """Fail-closed error interacting with the loopback qBittorrent Web API."""


def _validate_magnet_uri(raw: str) -> tuple[str, str]:
    """Validate a magnet URI and return (normalized_uri, info_hash)."""
    from urllib.parse import unquote

    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ValueError("magnet URI must not contain control characters or newlines")
    trimmed = raw.strip(" \t")
    if not trimmed:
        raise ValueError("magnet URI must not be empty")
    if len(trimmed.encode("utf-8")) > TORRENT_MAX_MAGNET_BYTES:
        raise ValueError("magnet URI exceeds the 16 KiB safety limit")
    if not trimmed.lower().startswith("magnet:?"):
        raise ValueError("not a valid magnet URI (must start with magnet:?)")

    query_part = trimmed[len("magnet:?") :]
    info_hash: str | None = None
    for pair in query_part.split("&"):
        if "=" not in pair:
            continue
        key, raw_val = pair.split("=", 1)
        if key.lower() != "xt":
            continue
        decoded = unquote(raw_val).lower()
        if decoded.startswith("urn:btih:"):
            candidate = decoded[len("urn:btih:") :]
            if len(candidate) == 40 and all(
                ch in "0123456789abcdef" for ch in candidate
            ):
                info_hash = candidate
                break
            if len(candidate) == 32:
                with suppress(ValueError):
                    raw_bytes = base64.b32decode(candidate.upper(), casefold=True)
                    if len(raw_bytes) == 20:
                        info_hash = raw_bytes.hex()
                        break
        elif decoded.startswith("urn:btmh:1220"):
            candidate = decoded[len("urn:btmh:1220") :]
            if len(candidate) == 64 and all(
                ch in "0123456789abcdef" for ch in candidate
            ):
                info_hash = candidate
                break

    if info_hash is None:
        raise ValueError("magnet URI is missing a valid BitTorrent infohash")
    return trimmed, info_hash


def _validate_torrent_subfolder(raw: str) -> str:
    """Validate a relative subfolder under /downloads matching TorrentInputParser."""
    trimmed = raw.strip()
    if not trimmed:
        return ""
    if len(trimmed.encode("utf-8")) > TORRENT_MAX_SUBFOLDER_BYTES:
        raise ValueError("subfolder must be 240 bytes or shorter")
    if trimmed.startswith("/") or "\\" in trimmed:
        raise ValueError("subfolder must be a relative path under /downloads")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in trimmed):
        raise ValueError("subfolder must not contain control characters")
    segments = trimmed.split("/")
    for seg in segments:
        if not seg or seg in (".", ".."):
            raise ValueError(
                "subfolder must not contain '.', '..', or empty path segments"
            )
    return "/".join(segments)


def _torrent_is_private(payload: bytes) -> bool | None:
    """Return True if bencoded info.private == 1, False if not, None if unparsed."""
    max_depth = 32
    max_nodes = 100_000
    nodes = 0
    length = len(payload)

    def _decode(pos: int, depth: int) -> tuple[Any, int]:
        nonlocal nodes
        if depth > max_depth or pos >= length:
            raise ValueError("bencode limit")
        nodes += 1
        if nodes > max_nodes:
            raise ValueError("bencode limit")
        ch = payload[pos : pos + 1]
        if ch == b"i":
            end = payload.find(b"e", pos + 1)
            if end == -1:
                raise ValueError("bad int")
            return int(payload[pos + 1 : end]), end + 1
        if ch == b"l":
            pos += 1
            items: list[Any] = []
            while pos < length and payload[pos : pos + 1] != b"e":
                val, pos = _decode(pos, depth + 1)
                items.append(val)
            if pos >= length:
                raise ValueError("unterminated list")
            return items, pos + 1
        if ch == b"d":
            pos += 1
            mapping: dict[bytes, Any] = {}
            while pos < length and payload[pos : pos + 1] != b"e":
                key, pos = _decode(pos, depth + 1)
                if not isinstance(key, bytes):
                    raise TypeError("non-bytes dict key")
                val, pos = _decode(pos, depth + 1)
                mapping[key] = val
            if pos >= length:
                raise ValueError("unterminated dict")
            return mapping, pos + 1
        if ch.isdigit():
            colon = payload.find(b":", pos)
            if colon == -1:
                raise ValueError("bad bytes")
            size = int(payload[pos:colon])
            start = colon + 1
            end = start + size
            if size < 0 or end > length:
                raise ValueError("truncated bytes")
            return payload[start:end], end
        raise ValueError("unexpected token")

    try:
        top, _ = _decode(0, 0)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(top, dict):
        return None
    info = top.get(b"info")
    if not isinstance(info, dict):
        return None
    raw_priv = info.get(b"private")
    return type(raw_priv) is int and raw_priv == 1


def _read_torrent_file_safe(path: Path) -> tuple[str, bytes]:
    """Read a regular non-symlink .torrent file within safety bounds."""
    import errno

    if not path.name or path.name in (".", ".."):
        raise ValueError("expected a regular .torrent file path")
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(
                f"symbolic links are not accepted for .torrent files: {path}"
            ) from None
        raise ValueError(f"could not read .torrent file {path}: {exc}") from None

    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f".torrent path must be a regular file: {path}")
        if info.st_size > TORRENT_MAX_FILE_BYTES:
            raise ValueError(f".torrent file exceeds 20 MiB safety limit: {path}")
        data = handle.read(TORRENT_MAX_FILE_BYTES + 1)
        if len(data) > TORRENT_MAX_FILE_BYTES:
            raise ValueError(f".torrent file exceeds 20 MiB safety limit: {path}")

    if not data.startswith(b"d") or b"4:info" not in data:
        raise ValueError(f"invalid .torrent file (missing bencoded info dict): {path}")
    return path.name, data


def _read_qbt_password_secret(state_dir: Path) -> str:
    """Read mode-0600 secrets/qbt_webui_password safely."""
    import errno

    secrets_dir = state_dir / "secrets"
    try:
        dir_info = os.lstat(secrets_dir)
    except FileNotFoundError:
        raise ValueError(
            "qBittorrent Web UI password secret is not saved at "
            "secrets/qbt_webui_password; run 'gluetun-stack qbt-password' "
            "or sign in via Gluetun Stack.app first"
        ) from None
    if stat.S_ISLNK(dir_info.st_mode):
        raise ValueError("secrets directory must not be a symbolic link")

    secret_path = secrets_dir / QBT_PASSWORD_SECRET_NAME
    try:
        fd = os.open(str(secret_path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise ValueError(
            "qBittorrent Web UI password secret is not saved at "
            "secrets/qbt_webui_password; run 'gluetun-stack qbt-password' "
            "or sign in via Gluetun Stack.app first"
        ) from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(
                "secrets/qbt_webui_password must not be a symbolic link"
            ) from None
        raise ValueError(f"could not read secrets/qbt_webui_password: {exc}") from None

    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        helpers.check_private_owner(info, regular=True)
        if stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("secrets/qbt_webui_password must have mode 0600")
        raw = handle.read(4097)
        if len(raw) > 4096:
            raise ValueError("secrets/qbt_webui_password is unexpectedly large")

    try:
        password = raw.decode("utf-8").rstrip("\r\n")
    except UnicodeDecodeError as exc:
        raise ValueError("secrets/qbt_webui_password is not valid UTF-8") from exc
    if not password or any(ch in password for ch in ("\0", "\n", "\r")):
        raise ValueError(
            "secrets/qbt_webui_password is empty or contains invalid characters"
        )
    return password


class QbtLoopbackClient:
    """Direct stdlib HTTP client pinned to 127.0.0.1 without proxies or redirects."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = TORRENT_WEBUI_PORT,
        timeout: float = TORRENT_REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        if host != "127.0.0.1":
            raise QbtClientError(
                "refusing to connect to a non-loopback qBittorrent Web UI address"
            )
        if not (1 <= port <= 65535):
            raise QbtClientError(f"invalid qBittorrent Web UI port: {port}")
        self.host = host
        self.port = port
        self.timeout = timeout
        self.origin = f"http://{host}:{port}"
        self.referer = f"{self.origin}/"
        self._sid_cookie: str | None = None
        self._uses_v5: bool | None = None

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        content_type: str | None = None,
    ) -> tuple[int, dict[str, list[str]], bytes]:
        import http.client

        headers: dict[str, str] = {
            "Host": f"{self.host}:{self.port}",
            "Origin": self.origin,
            "Referer": self.referer,
            "Connection": "close",
        }
        if content_type:
            headers["Content-Type"] = content_type
        if self._sid_cookie:
            headers["Cookie"] = f"SID={self._sid_cookie}"

        conn = http.client.HTTPConnection(
            self.host, self.port, timeout=self.timeout
        )
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read(TORRENT_MAX_RESPONSE_BYTES + 1)
            header_map: dict[str, list[str]] = {}
            for key, value in resp.getheaders():
                header_map.setdefault(key.lower(), []).append(value)
        except (OSError, http.client.HTTPException) as exc:
            raise QbtClientError(
                f"could not reach qBittorrent on 127.0.0.1:{self.port}: {exc}"
            ) from None
        else:
            if len(raw) > TORRENT_MAX_RESPONSE_BYTES:
                raise QbtClientError("qBittorrent response exceeded safety limit")
            return resp.status, header_map, raw
        finally:
            conn.close()

    def _ensure_authorized(self, status: int) -> None:
        if status == 403:
            self._sid_cookie = None
            raise QbtClientError(
                "qBittorrent rejected authentication (HTTP 403); verify "
                "secrets/qbt_webui_password with 'gluetun-stack qbt-password'"
            )

    def _post_form(self, path: str, fields: list[tuple[str, str]]) -> bytes:
        from urllib.parse import urlencode

        encoded = urlencode(fields).encode("utf-8")
        status, _, raw = self._request(
            "POST",
            path,
            body=encoded,
            content_type="application/x-www-form-urlencoded; charset=utf-8",
        )
        self._ensure_authorized(status)
        if not (200 <= status < 300):
            text = raw.decode("utf-8", errors="replace").strip()
            raise QbtClientError(
                f"qBittorrent error ({status}): {helpers.printable(text)}"
            )
        return raw

    def login(self, password: str, *, username: str = "admin") -> None:
        """Authenticate once; never retry a failed login to avoid IP bans."""
        from urllib.parse import urlencode

        self._sid_cookie = None
        self._uses_v5 = None
        encoded = urlencode([("username", username), ("password", password)]).encode(
            "utf-8"
        )
        status, headers, raw = self._request(
            "POST",
            "/api/v2/auth/login",
            body=encoded,
            content_type="application/x-www-form-urlencoded; charset=utf-8",
        )
        text = raw.decode("utf-8", errors="replace").strip()
        if status == 403:
            if "banned" in text.lower():
                raise QbtClientError(
                    "qBittorrent temporarily blocked login attempts (IP banned)"
                )
            raise QbtClientError(
                "invalid qBittorrent password for user admin "
                "(update with 'gluetun-stack qbt-password')"
            )
        if status != 200:
            raise QbtClientError(
                f"qBittorrent login failed ({status}): {helpers.printable(text)}"
            )
        if text != "Ok.":
            raise QbtClientError(
                "invalid qBittorrent password for user admin "
                "(update with 'gluetun-stack qbt-password')"
            )
        for cookie_hdr in headers.get("set-cookie", []):
            first_part = cookie_hdr.split(";", 1)[0].strip()
            if first_part.startswith("SID="):
                self._sid_cookie = first_part[len("SID=") :]
                break

    @staticmethod
    def is_webapi_v5(version_str: str) -> bool:
        parts = version_str.strip().split(".")
        if len(parts) < 2 or not (
            parts[0].isascii()
            and parts[0].isdigit()
            and parts[1].isascii()
            and parts[1].isdigit()
        ):
            return False
        major, minor = int(parts[0]), int(parts[1])
        if major != 2:
            return major > 2
        return minor >= 11

    def uses_v5(self) -> bool:
        if self._uses_v5 is not None:
            return self._uses_v5
        status, _, raw = self._request("GET", "/api/v2/app/webapiVersion")
        self._ensure_authorized(status)
        if status != 200:
            text = raw.decode("utf-8", errors="replace").strip()
            raise QbtClientError(
                f"qBittorrent webapiVersion error ({status}): {helpers.printable(text)}"
            )
        self._uses_v5 = self.is_webapi_v5(raw.decode("utf-8", errors="replace"))
        return self._uses_v5

    def fetch_snapshot(self) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        info_status, _, info_raw = self._request("GET", "/api/v2/transfer/info")
        self._ensure_authorized(info_status)
        if info_status != 200:
            raise QbtClientError(
                f"qBittorrent transfer/info error ({info_status})"
            )
        tor_status, _, tor_raw = self._request(
            "GET", "/api/v2/torrents/info?sort=added_on&reverse=true"
        )
        self._ensure_authorized(tor_status)
        if tor_status != 200:
            raise QbtClientError(f"qBittorrent torrents/info error ({tor_status})")
        try:
            transfer = json.loads(info_raw.decode("utf-8"))
            torrents = json.loads(tor_raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise QbtClientError(f"unexpected JSON from qBittorrent: {exc}") from exc
        if not isinstance(transfer, dict) or not isinstance(torrents, list):
            raise QbtClientError("unexpected response shape from qBittorrent")
        return transfer, torrents

    def _build_multipart(
        self,
        fields: list[tuple[str, str]],
        file_part: tuple[str, str, bytes] | None = None,
    ) -> tuple[str, bytes]:
        boundary = f"GluetunStackCLI-{secrets.token_hex(12)}"
        chunks: list[bytes] = []
        for name, value in fields:
            chunks.append(f"--{boundary}\r\n".encode("ascii"))
            chunks.append(
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
            )
            chunks.append(f"{value}\r\n".encode())
        if file_part is not None:
            field_name, filename, payload = file_part
            safe_name = (
                filename.replace('"', "_").replace("\r", "").replace("\n", "")
            )
            chunks.append(f"--{boundary}\r\n".encode("ascii"))
            chunks.append(
                (
                    f'Content-Disposition: form-data; name="{field_name}"; '
                    f'filename="{safe_name}"\r\n'
                    "Content-Type: application/x-bittorrent\r\n\r\n"
                ).encode()
            )
            chunks.append(payload)
            chunks.append(b"\r\n")
        chunks.append(f"--{boundary}--\r\n".encode("ascii"))
        return f"multipart/form-data; boundary={boundary}", b"".join(chunks)

    def add_magnet(
        self, uri: str, *, save_path: str = "/downloads", paused: bool = False
    ) -> None:
        is_v5 = self.uses_v5()
        fields = [
            ("savepath", save_path),
            ("stopped" if is_v5 else "paused", "true" if paused else "false"),
        ]
        if is_v5:
            fields.append(("paused", "true" if paused else "false"))
        fields.append(("urls", uri))
        ctype, body = self._build_multipart(fields)
        status, _, raw = self._request(
            "POST", "/api/v2/torrents/add", body=body, content_type=ctype
        )
        self._ensure_authorized(status)
        text = raw.decode("utf-8", errors="replace").strip()
        if status != 200 or "fails" in text.lower():
            raise QbtClientError(
                f"qBittorrent rejected magnet ({status}): {helpers.printable(text)}"
            )

    def add_torrent_file(
        self,
        filename: str,
        payload: bytes,
        *,
        save_path: str = "/downloads",
        paused: bool = False,
    ) -> None:
        is_v5 = self.uses_v5()
        fields = [
            ("savepath", save_path),
            ("stopped" if is_v5 else "paused", "true" if paused else "false"),
        ]
        if is_v5:
            fields.append(("paused", "true" if paused else "false"))
        ctype, body = self._build_multipart(
            fields, file_part=("torrents", filename, payload)
        )
        status, _, raw = self._request(
            "POST", "/api/v2/torrents/add", body=body, content_type=ctype
        )
        self._ensure_authorized(status)
        text = raw.decode("utf-8", errors="replace").strip()
        if status != 200 or "fails" in text.lower():
            raise QbtClientError(
                f"qBittorrent rejected .torrent ({status}): {helpers.printable(text)}"
            )

    def pause(self, hashes: Sequence[str]) -> None:
        if not hashes:
            return
        path = "/api/v2/torrents/stop" if self.uses_v5() else "/api/v2/torrents/pause"
        self._post_form(path, [("hashes", "|".join(h.lower() for h in hashes))])

    def resume(self, hashes: Sequence[str]) -> None:
        if not hashes:
            return
        path = "/api/v2/torrents/start" if self.uses_v5() else "/api/v2/torrents/resume"
        self._post_form(path, [("hashes", "|".join(h.lower() for h in hashes))])

    def remove(self, hashes: Sequence[str], *, delete_files: bool = False) -> None:
        if not hashes:
            return
        self._post_form(
            "/api/v2/torrents/delete",
            [
                ("hashes", "|".join(h.lower() for h in hashes)),
                ("deleteFiles", "true" if delete_files else "false"),
            ],
        )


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
    status = collect_stack_status(code_dir, state_dir, probe=True)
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
            "[--filter active|all|completed] [--check] [--json]\n\n"
            "List transfers from the verified local qBittorrent instance."
        )
    if subcmd in ("pause", "resume"):
        return (
            f"Usage: gluetun-stack torrent {subcmd} [--all] [--check] [--json] "
            "[HASH_OR_PREFIX...]\n\n"
            f"{subcmd.capitalize()} matching torrents by full hash, unique prefix "
            f"(>= {TORRENT_MIN_HASH_PREFIX} hex chars), or --all."
        )
    if subcmd == "remove":
        return (
            "Usage: gluetun-stack torrent remove [--delete-files] [--check] "
            "[--json] HASH_OR_PREFIX [HASH_OR_PREFIX...]\n\n"
            "Remove matching torrents (keeps downloaded files unless "
            "--delete-files is passed; --all is refused)."
        )
    return (
        "Usage: gluetun-stack torrent <subcommand> [OPTIONS]\n\n"
        "Subcommands:\n"
        "  add     Add magnet URIs or .torrent files (args or stdin '-')\n"
        "  list    List transfers (--filter active|all|completed, --json)\n"
        "  pause   Pause torrents by hash prefix or --all\n"
        "  resume  Resume torrents by hash prefix or --all\n"
        "  remove  Remove torrents by hash prefix (keeps files by default)"
    )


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
    if subcmd not in ("add", "list", "pause", "resume", "remove"):
        raise ValueError(f"unknown torrent subcommand: {subcmd}")
    if any(arg in ("-h", "--help") for arg in rest):
        print(_torrent_usage(subcmd))
        return 0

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
        elif subcmd in ("pause", "resume") and arg == "--all":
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

    # Validate arguments before connecting so malformed inputs never hit the API.
    if subcmd == "list":
        if positionals:
            raise ValueError(f"unexpected torrent list arguments: {positionals[0]}")
        if filter_name not in ("active", "all", "completed"):
            raise ValueError("--filter must be one of: active, all, completed")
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
    elif subcmd in ("pause", "resume"):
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

    _, items = client.fetch_snapshot()
    if all_flag:
        targets_resolved = items
    else:
        targets_resolved = _resolve_torrent_hashes(items, positionals)
    hashes = [str(item.get("hash") or "").lower() for item in targets_resolved]

    if subcmd == "pause":
        client.pause(hashes)
    elif subcmd == "resume":
        client.resume(hashes)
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
