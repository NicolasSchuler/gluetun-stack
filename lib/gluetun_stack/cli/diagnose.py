"""`gluetun-stack diagnose`: redacted diagnostics."""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack import completion_hooks as hooks
from gluetun_stack.cli.engine import (
    collect_container_inventory,
    compose_config_json,
    inspect_image_state,
    read_compose_version_summary,
    read_engine_version_summary,
    summarize_compose_config,
)
from gluetun_stack.cli.runtime import discover_local_runtimes
from gluetun_stack.cli.settings import geoip_status
from gluetun_stack.cli.status import collect_stack_status, format_alert_summary
from gluetun_stack.compose import (
    active_stack_services,
    resolve_stack_topology,
    resolve_tracker_mode,
    resolve_trackers_sync_enabled,
)
from gluetun_stack.config_schema import (
    DIAGNOSE_ENV_ALLOWLIST,
    DIAGNOSE_REDACTED_ENV_KEYS,
)
from gluetun_stack.constants import (
    DEFAULT_TRACKER_MODE,
    LAUNCHD_LABEL,
    PROXY_SECRET_FILES,
    QBT_PASSWORD_SECRET_NAME,
    SCHEMA_VERSION,
    STACK_CHECKER_ENV_PREFIX,
)
from gluetun_stack.diagnose_redact import (
    DIAGNOSE_DEFAULT_LOG_LINES,
    DIAGNOSE_MAX_LOG_LINES,
    DIAGNOSE_VERDICT_MAP,
    MAX_DIAGNOSTIC_LOG_BYTES,
    build_diagnostic_path_replacements,
    collect_local_secret_scrub_values,
    redact_diagnostic_data,
    redact_diagnostic_text,
    safe_file_mode_octal,
)
from gluetun_stack.dotenv import dotenv_lookup, dotenv_value, parse_dotenv_raw
from gluetun_stack.errors import CommandTimeout, UsageError
from gluetun_stack.fs_security import (
    atomic_write_private,
    read_safe_bytes,
    read_safe_text,
)
from gluetun_stack.process import run_bounded
from gluetun_stack.qbt_policy import (
    MAX_QBT_CONFIG_BYTES,
    QBT_CONFIG_FULL,
    QBT_CONFIG_ROOT,
    qbt_config_problems,
    qbt_migration_version,
    qbt_url_trackers_cache_problem,
)
from gluetun_stack.runtime import runtime_load
from gluetun_stack.status_report import (
    detect_code_version,
    qbt_password_configured_at,
    utc_now,
)

if TYPE_CHECKING:
    from typing import Any


def _read_recent_monitor_log_lines(state_dir: Path, max_lines: int) -> list[str]:
    if max_lines <= 0:
        return []
    log_path = state_dir / ".monitor/monitor.log"
    if not log_path.exists() or log_path.is_symlink():
        return []
    try:
        raw = read_safe_bytes(log_path, max_bytes=MAX_DIAGNOSTIC_LOG_BYTES, tail=True)
    except (OSError, ValueError):
        return []
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if len(raw) == MAX_DIAGNOSTIC_LOG_BYTES:
        # The cut can fall inside a line, and half an address is not redacted.
        lines = lines[1:]
    return lines[-max_lines:]


def _collect_env_diagnostics(state_dir: Path) -> dict[str, Any]:
    env_path = state_dir / ".env"
    if not env_path.is_file() or env_path.is_symlink():
        return {"present": False, "keys": {}, "extra_env_keys_count": 0}
    try:
        raw_text = read_safe_text(env_path, max_bytes=262144)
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
            return dotenv_value(env_path, k)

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
    mode = safe_file_mode_octal(conf_path, base_dir=state_dir)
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
        text = read_safe_text(
            conf_path, max_bytes=MAX_QBT_CONFIG_BYTES, base_dir=state_dir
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
        tracker_mode = resolve_tracker_mode(env_path, environ={})
    except (OSError, ValueError):
        tracker_mode = DEFAULT_TRACKER_MODE
    problems = qbt_config_problems(text, tracker_mode=tracker_mode)
    if tracker_mode == "private":
        cache_problem = qbt_url_trackers_cache_problem(
            state_dir / QBT_CONFIG_ROOT
        )
        if cache_problem is not None:
            problems.append(cache_problem)
    return {
        "present": True,
        "mode": mode,
        "password_configured": qbt_password_configured_at(state_dir),
        "migration_version": qbt_migration_version(text),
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
        with suppress(OSError, ValueError, CommandTimeout):
            rc, raw = run_bounded(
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
    path_replacements = build_diagnostic_path_replacements(code_dir, state_dir)
    secret_literals = collect_local_secret_scrub_values(state_dir)

    runtime_path = state_dir / ".runtime.json"
    runtime_record = (
        runtime_load(runtime_path) if runtime_path.exists() else None
    )
    status = collect_stack_status(code_dir, state_dir, probe=True)

    env_path = (state_dir / ".env") if (state_dir / ".env").is_file() else None
    try:
        profile, proxy_enabled, _ = resolve_stack_topology(
            env_path, environ={}
        )
        trackers_sync_enabled = resolve_trackers_sync_enabled(
            env_path, profile=profile, environ={}
        )
    except (OSError, ValueError):
        profile, proxy_enabled, trackers_sync_enabled = "full", False, True
    active_services = active_stack_services(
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
        runtime_summary["engine_version"] = read_engine_version_summary(
            runtime_record["engine"],
            runtime_record["name"],
            runtime_record["endpoint"],
        )
        runtime_summary["compose"] = read_compose_version_summary(
            runtime_record["engine"],
            runtime_record["name"],
            runtime_record["endpoint"],
            state_dir,
        )
    with suppress(OSError, ValueError):
        detected = discover_local_runtimes(state_dir)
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
        compose_cfg = compose_config_json(code_dir, state_dir, runtime_record)
        if compose_cfg is not None:
            compose_summary = summarize_compose_config(
                compose_cfg,
                profile=profile,
                proxy_enabled=proxy_enabled,
                active_services=active_services,
            )
        if status["runtime"]["available"]:
            containers = collect_container_inventory(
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
                        st = inspect_image_state(
                            runtime_record["engine"],
                            runtime_record["name"],
                            runtime_record["endpoint"],
                            img_ref,
                        )
                        images.append({"image": img_ref, **st})

    secrets_dir = state_dir / "secrets"
    wg_mode = safe_file_mode_octal(secrets_dir / "wireguard_private_key")
    qbt_pw_mode = safe_file_mode_octal(secrets_dir / QBT_PASSWORD_SECRET_NAME)
    webhook_url_mode = safe_file_mode_octal(
        secrets_dir / hooks.WEBHOOK_SECRET_FILENAME
    )
    proxy_modes = [
        safe_file_mode_octal(secrets_dir / name)
        for name in PROXY_SECRET_FILES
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
        with suppress(OSError, ValueError, CommandTimeout):
            rc, _ = run_bounded(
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
            raw_age = dotenv_value(env_path, "GEOIP_DB_MAX_AGE_DAYS")
            if raw_age and raw_age.isdigit() and int(raw_age) > 0:
                geoip_max_age = int(raw_age)

    snapshot: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "metadata": {
            "schema_version": SCHEMA_VERSION,
            "generated_at": utc_now(),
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
            "geoip": geoip_status(state_dir, geoip_max_age),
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
                [f"- Last alert: {format_alert_summary(status)}"]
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
    atomic_write_private(dest, content.encode("utf-8"), mode=0o600)
    return dest


def manage_diagnose(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    """`gluetun-stack diagnose`: print or save a redacted troubleshooting report.

    --check also runs check-connection.sh on a running stack; --output writes a
    mode-600 file and refuses symlinks. Invalid options exit 1.
    """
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
                raise UsageError("--output requires a file path")
            output_path = argv[idx + 1]
            idx += 2
        elif arg == "--log-lines":
            if idx + 1 >= len(argv):
                raise UsageError("--log-lines requires an integer")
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
            raise UsageError(f"unknown diagnose option: {arg}")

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
            collect_local_secret_scrub_values(state_dir), key=len, reverse=True
        ):
            if secret and len(secret) >= 6 and secret in rendered:
                rendered = rendered.replace(secret, "<REDACTED_SECRET>")
    else:
        rendered = redact_diagnostic_text(
            format_diagnostics_text(snapshot),
            redact_ips=not include_ips,
            path_replacements=build_diagnostic_path_replacements(
                code_dir, state_dir
            ),
            secret_literals=collect_local_secret_scrub_values(state_dir),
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
