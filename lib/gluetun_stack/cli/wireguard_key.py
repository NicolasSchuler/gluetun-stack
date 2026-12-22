"""`gluetun-stack wireguard-key`: inspect or replace the key."""

from __future__ import annotations

import fcntl
import json
import os
import stat
import sys
from contextlib import suppress
from pathlib import Path

from gluetun_stack.cli.engine import ensure_qbt_not_running
from gluetun_stack.constants import SCHEMA_VERSION, VPN_MODE_SWITCH_MAP
from gluetun_stack.dotenv import dotenv_value
from gluetun_stack.errors import UsageError
from gluetun_stack.lifecycle import acquire_lifecycle_flock, lifecycle_guard
from gluetun_stack.wireguard import (
    extract_wireguard_conf_info,
    install_wireguard_key,
    preflight_wireguard_warnings,
)


def manage_wireguard_key(
    state_dir: Path, argv: list[str], *, code_dir: Path | None = None
) -> int:
    """`gluetun-stack wireguard-key`: status, inspect, or install from a .conf.

    Install holds lifecycle.guard, needs the stack stopped, and writes mode 600;
    refusals exit 1.
    """
    if not argv or argv[0] in ("-h", "--help"):
        print(
            "Usage: gluetun-stack wireguard-key "
            "<status | inspect --wg-conf PATH [--mode MODE] | "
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
                raise UsageError("--wg-conf requires a file path")
            wg_conf = clean[idx]
            idx += 1
            continue
        if item.startswith("--wg-conf="):
            wg_conf = item.split("=", 1)[1]
            idx += 1
            continue
        if item == "--mode":
            idx += 1
            if idx >= len(clean):
                raise UsageError("--mode requires a value")
            vpn_mode_opt = clean[idx]
            idx += 1
            continue
        if item.startswith("--mode="):
            vpn_mode_opt = item.split("=", 1)[1]
            idx += 1
            continue
        raise UsageError(f"unknown wireguard-key option: {item}")
    if not wg_conf:
        raise ValueError("--wg-conf PATH is required")

    target_mode = vpn_mode_opt
    if target_mode is None:
        env_file = state_dir / ".env"
        if env_file.is_file():
            with suppress(OSError, ValueError):
                target_mode = dotenv_value(env_file, "VPN_MODE")
    if not target_mode:
        target_mode = "port-forwarding"
    if target_mode not in VPN_MODE_SWITCH_MAP:
        raise ValueError(f"unsupported VPN mode: {target_mode}")

    wg_key, metadata = extract_wireguard_conf_info(Path(wg_conf).expanduser())
    warnings = preflight_wireguard_warnings(metadata, target_mode)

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
    guard = lifecycle_guard(state_dir, create=True)
    try:
        acquire_lifecycle_flock(guard)
        try:
            ensure_qbt_not_running(state_dir, code_dir=effective_code_dir)
            installed_path = install_wireguard_key(state_dir, wg_key, force=force)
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
