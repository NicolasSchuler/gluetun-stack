"""`gluetun-stack init`: guided first-run setup."""

from __future__ import annotations

import fcntl
import getpass
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack import country_ranking as ranking
from gluetun_stack.catalog import is_safe_country_name
from gluetun_stack.cli.engine import ensure_qbt_not_running
from gluetun_stack.cli.qbt_password import set_qbt_password
from gluetun_stack.cli.settings import (
    detect_local_timezone,
    format_dotenv_line,
    validate_config_value,
)
from gluetun_stack.cli.status import program_name
from gluetun_stack.constants import (
    DEFAULT_TRACKER_MODE,
    SCHEMA_VERSION,
    TRACKER_MODES,
    VPN_MODE_SWITCH_MAP,
)
from gluetun_stack.dotenv import write_managed_env
from gluetun_stack.errors import UsageError
from gluetun_stack.fs_security import atomic_write_private, read_safe_code_text
from gluetun_stack.host_paths import stage_assets, validate_host_paths
from gluetun_stack.lifecycle import acquire_lifecycle_flock, lifecycle_guard
from gluetun_stack.runtime import resolve_live_endpoint
from gluetun_stack.wireguard import (
    extract_wireguard_conf_info,
    install_wireguard_key,
    preflight_wireguard_warnings,
)

if TYPE_CHECKING:
    from typing import Any


DEFAULT_COUNTRIES = ",".join(ranking.DEFAULT_COUNTRIES)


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
        status, endpoint, _ = resolve_live_endpoint(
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


def _write_initial_env(
    code_dir: Path,
    state_dir: Path,
    downloads_path: Path,
    tz: str,
    vpn_mode: str,
    countries: str,
    *,
    force: bool,
    tracker_mode: str = DEFAULT_TRACKER_MODE,
) -> None:
    env_path = state_dir / ".env"
    if (env_path.exists() or env_path.is_symlink()) and not force:
        raise ValueError(f"{env_path} already exists (pass --force to replace)")
    example = code_dir / ".env.example"
    if example.is_file():
        template = read_safe_code_text(
            example, max_bytes=65536, base_dir=code_dir
        )
    else:
        template = "DOWNLOADS_PATH=\nTZ=Europe/Berlin\n"
    dl_line = format_dotenv_line("DOWNLOADS_PATH", str(downloads_path))
    tz_line = format_dotenv_line("TZ", tz)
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
    if tracker_mode != DEFAULT_TRACKER_MODE:
        out_lines.append(format_dotenv_line("TRACKER_MODE", tracker_mode))
    atomic_write_private(
        env_path, ("\n".join(out_lines) + "\n").encode("utf-8"), mode=0o600
    )

    if vpn_mode not in VPN_MODE_SWITCH_MAP:
        raise ValueError(f"unsupported VPN mode: {vpn_mode}")
    pf, pf_only, sc_only = VPN_MODE_SWITCH_MAP[vpn_mode]
    write_managed_env(
        env_path,
        {
            "VPN_MODE": vpn_mode,
            "VPN_PORT_FORWARDING": pf,
            "PORT_FORWARD_ONLY": pf_only,
            "SECURE_CORE_ONLY": sc_only,
            "SERVER_COUNTRIES": countries,
        },
    )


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
        "tracker_mode": DEFAULT_TRACKER_MODE,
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
                    raise UsageError(f"{key} requires a value")
                val = argv[idx]
            opts[value_flags[key]] = val
            idx += 1
            continue
        raise UsageError(f"unknown init option: {item}")
    return opts


def run_init(code_dir: Path, state_dir: Path, python_exe: str, argv: list[str]) -> int:
    """`gluetun-stack init`: write .env and secrets, then run a CHECK_ONLY start.

    Returns 0, or the dry run's failing exit status; bad input exits 1.
    """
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
        raise UsageError("Docker requires --context NAME")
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
    tz = validate_config_value("TZ", tz, code_dir=code_dir, state_dir=state_dir)

    wg_conf_str = opts["wg_conf"]
    if not wg_conf_str and interactive:
        wg_conf_str = input("Path to downloaded Proton WireGuard .conf file: ").strip()
    if not wg_conf_str:
        raise ValueError("--wg-conf PATH is required")
    wg_key, wg_meta = extract_wireguard_conf_info(Path(wg_conf_str).expanduser())

    vpn_mode = opts["mode"]
    if vpn_mode not in VPN_MODE_SWITCH_MAP:
        raise ValueError(f"unsupported VPN mode: {vpn_mode}")
    wg_warnings = preflight_wireguard_warnings(wg_meta, vpn_mode)
    for item in wg_warnings:
        prefix = "WARN" if item["severity"] == "warn" else "NOTE"
        print(f"{prefix}: {item['message']}", file=sys.stderr)
    tracker_mode = opts["tracker_mode"]
    if tracker_mode not in TRACKER_MODES:
        raise ValueError(f"unsupported tracker mode: {tracker_mode}")
    countries = opts["countries"] or DEFAULT_COUNTRIES
    country_list = [c.strip(" \t") for c in countries.split(",")]
    if not country_list or any(
        not c or not is_safe_country_name(c) for c in country_list
    ):
        raise ValueError("invalid SERVER_COUNTRIES list")

    # Collect any password input before holding lifecycle.guard.
    pending_password: str | None = None
    if opts["qbt_password_stdin"]:
        pending_password = sys.stdin.readline().rstrip("\r\n")
    elif not opts["skip_qbt_password"] and interactive:
        pw = getpass.getpass(
            "Set qBittorrent Web UI password for user 'admin' (leave blank to skip): "
        )
        if pw:
            pw2 = getpass.getpass("Confirm qBittorrent Web UI password: ")
            if pw != pw2:
                raise ValueError("passwords do not match")
            pending_password = pw

    state_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    guard = lifecycle_guard(state_dir, create=True)
    qbt_password_set = False
    try:
        acquire_lifecycle_flock(guard)
        try:
            ensure_qbt_not_running(state_dir, code_dir=code_dir)
            assets_dir = stage_assets(code_dir, state_dir)
            validate_host_paths(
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
            install_wireguard_key(state_dir, wg_key, force=opts["force"])
            if pending_password is not None:
                set_qbt_password(
                    code_dir,
                    state_dir,
                    pending_password,
                    check_running=False,
                    already_locked=True,
                )
                qbt_password_set = True
        finally:
            fcntl.flock(guard, fcntl.LOCK_UN)
    finally:
        os.close(guard)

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

    start_cmd = f"{program_name(code_dir, state_dir)} start {' '.join(runtime_flags)}"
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
