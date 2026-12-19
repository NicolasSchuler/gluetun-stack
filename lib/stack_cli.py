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
import plistlib
import re
import secrets
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import time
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
) -> dict[str, Any]:
    qbt = _read_fragment(qbt_fragment)
    ipv4 = _read_fragment(ipv4_fragment)
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "timestamp": _utc_now(),
        "exit_code": exit_code,
        "vpn_mode": vpn_mode or None,
        "exit_ip": ipv4.get("exit_ip"),
        "proton_country": ipv4.get("proton_country") or None,
        "proton_server_name": ipv4.get("proton_server_name") or None,
        "geoip_country": ipv4.get("geoip_country") or None,
        "geoip_city": ipv4.get("geoip_city") or None,
        "forwarded_port": qbt.get("forwarded_port"),
        "listen_port": qbt.get("listen_port"),
        "webui_reachable": (http_failed == 0 and http_unknown == 0),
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


def _read_allowlisted_env(state_dir: Path) -> dict[str, str | None]:
    env_path = state_dir / ".env"
    keys = (
        ("downloads_path", "DOWNLOADS_PATH"),
        ("tz", "TZ"),
        ("vpn_mode", "VPN_MODE"),
        ("server_countries", "SERVER_COUNTRIES"),
        ("qbt_unforwarded_port", "QBT_UNFORWARDED_PORT"),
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
) -> dict[str, Any]:
    previous = _load_existing_status(state_dir)
    prev_vpn = previous.get("vpn") if isinstance(previous.get("vpn"), dict) else {}
    prev_webui = (
        previous.get("webui") if isinstance(previous.get("webui"), dict) else {}
    )
    prev_alert = (
        previous.get("last_alert")
        if isinstance(previous.get("last_alert"), dict)
        else None
    )
    report = _read_fragment(checker_report_path)

    if state in ("starting", "stopped", "leak"):
        country = None
        city = None
        exit_ip = None
        forwarded_port = None
        effective_mode = vpn_mode or prev_vpn.get("mode")
        webui_reachable = False
    elif report:
        country = report.get("proton_country") or report.get("geoip_country")
        city = report.get("geoip_city")
        exit_ip = report.get("exit_ip")
        forwarded_port = report.get("forwarded_port")
        effective_mode = report.get("vpn_mode") or vpn_mode or prev_vpn.get("mode")
        webui_reachable = (
            bool(report.get("webui_reachable")) if state == "running" else False
        )
    else:
        country = prev_vpn.get("country")
        city = prev_vpn.get("city")
        exit_ip = prev_vpn.get("exit_ip")
        forwarded_port = prev_vpn.get("forwarded_port")
        effective_mode = vpn_mode or prev_vpn.get("mode")
        webui_reachable = (
            bool(prev_webui.get("reachable")) if state == "running" else False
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
    last_alert = (
        saved_status.get("last_alert")
        if isinstance(saved_status.get("last_alert"), dict)
        else None
    )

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
            "reachable": saved_webui.get("reachable") if monitor_running else False,
            "password_configured": configured["qbt_password_set"],
        },
        "last_alert": last_alert,
    }


def format_status_human(status: dict[str, Any]) -> str:
    lines = [
        f"State:     {status['state']}",
        f"State dir: {status['state_dir']}",
    ]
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
                _, problems = helpers.qbt_prepare_config(
                    QBT_CONFIG_ROOT, QBT_CONFIG_REL, seed
                )
                if problems:
                    raise ValueError("; ".join(problems))
                conf_path = state_dir / QBT_CONFIG_FULL
                current = helpers.read_safe_text(
                    conf_path, max_bytes=helpers.MAX_QBT_CONFIG_BYTES
                )
                updated = update_qbt_password_text(current, pbkdf2_value)
                post_problems = helpers.qbt_config_problems(updated)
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
                        new_problems = helpers.qbt_config_problems(new_updated)
                        if new_problems:
                            raise ValueError("; ".join(new_problems))
                        _atomic_write_private(
                            new_conf_path, new_updated.encode("utf-8"), mode=0o600
                        )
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

    old_key = old_root / "secrets/wireguard_private_key"
    if old_key.is_symlink():
        raise ValueError(f"refusing to migrate symbolic link: {old_key}")
    if old_key.is_file():
        key_bytes = helpers.read_safe_bytes(old_key, max_bytes=4096)
        secrets_dir = target_root / "secrets"
        secrets_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        secrets_dir.chmod(0o700)
        _atomic_write_private(
            secrets_dir / "wireguard_private_key", key_bytes, mode=0o600
        )
        copied.append("secrets/wireguard_private_key")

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
}

CONFIG_FLAG_MAP: dict[str, str] = {
    "--downloads": "DOWNLOADS_PATH",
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
        if int(raw) in (8000, 8080):
            raise ValueError(
                f"{key} must not use reserved control or Web UI ports (8000, 8080)"
            )
        return raw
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
            "  set [--downloads PATH] [--tz ZONE] [--vpn-mode MODE] "
            "[--countries CSV] [--ip-check-url URL] [--host-ip-check-url URL] "
            "[--qbt-unforwarded-port N] [--startup-timeout N] "
            "[--listen-recheck N] [--geoip-max-age N] [--monitor-tick N] "
            "[--monitor-min-check-interval N] [--monitor-backstop N] "
            "[--monitor-backstop-jitter N] [--monitor-unhealthy-grace N] "
            "[--monitor-max-consecutive-unknown N] "
            "[--monitor-alert-command CMD] [--podman-compose-provider PATH] "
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
                _ensure_qbt_not_running(state_dir, code_dir=code_dir)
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
                _ensure_qbt_not_running(state_dir, code_dir=code_dir)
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

    managed_changed = "VPN_MODE" in updates or "SERVER_COUNTRIES" in updates
    effective_mode = updates.get("VPN_MODE") or current["VPN_MODE"]["value"]
    effective_countries = (
        updates.get("SERVER_COUNTRIES") or current["SERVER_COUNTRIES"]["value"]
    )
    if managed_changed:
        warnings.extend(
            _check_countries_against_catalog(
                state_dir, effective_mode, effective_countries
            )
        )

    non_managed_updates = {
        k: v for k, v in updates.items() if k not in ("VPN_MODE", "SERVER_COUNTRIES")
    }
    if non_managed_updates or removals:
        _update_dotenv_keys(env_path, non_managed_updates, removals)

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
