"""`gluetun-stack config`: show or change allowlisted settings."""

from __future__ import annotations

import fcntl
import json
import os
import sys
from pathlib import Path

from gluetun_stack import completion_hooks as hooks
from gluetun_stack import country_ranking as ranking
from gluetun_stack.catalog import (
    countries_from_catalog,
    resolve_proton_catalog_path,
    split_countries,
)
from gluetun_stack.cli.engine import ensure_qbt_not_running
from gluetun_stack.cli.settings import (
    get_config_snapshot,
    tracker_mode_transition_warnings,
    validate_config_value,
)
from gluetun_stack.config_schema import (
    CONFIG_FLAG_MAP,
    CONFIG_SPECS,
    format_config_usage,
)
from gluetun_stack.constants import (
    DEFAULT_VPN_PROXY_PORT,
    DEFAULT_VPN_SOCKS5_PORT,
    SCHEMA_VERSION,
    VPN_MODE_SWITCH_MAP,
)
from gluetun_stack.dotenv import update_dotenv_atomically
from gluetun_stack.errors import CatalogError, UsageError
from gluetun_stack.host_paths import stage_assets, validate_host_paths
from gluetun_stack.lifecycle import acquire_lifecycle_flock, lifecycle_guard
from gluetun_stack.qbt_policy import QBT_CONFIG_ROOT, qbt_sync_tracker_mode
from gluetun_stack.vpn_proxy import ensure_proxy_secrets


def _check_countries_against_catalog(
    state_dir: Path, mode: str, countries_csv: str
) -> list[str]:
    catalog_path = resolve_proton_catalog_path(
        state_dir / "state/servers.json"
    )
    if not catalog_path.is_file():
        return []
    try:
        offered = set(countries_from_catalog(catalog_path, mode))
    except CatalogError:
        return []
    selected = split_countries(countries_csv)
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
    """`gluetun-stack config get|set|reset`; set and reset hold lifecycle.guard.

    Refuses stop-only settings while the stack runs; refusals exit 1.
    """
    if not argv or argv[0] in ("-h", "--help"):
        print(format_config_usage())
        return 0
    subcmd, rest = argv[0], argv[1:]
    as_json = "--json" in rest
    rest = [item for item in rest if item != "--json"]

    if subcmd == "get":
        if rest:
            raise UsageError(f"unexpected arguments for config get: {' '.join(rest)}")
        snap = get_config_snapshot(state_dir)
        if as_json:
            print(json.dumps(snap, indent=2, sort_keys=True))
        else:
            for key, info in snap["settings"].items():
                print(f"{key}={info['value']} ({info['source']})")
        return 0

    if subcmd not in ("set", "reset"):
        raise UsageError(f"unknown config subcommand: {subcmd}")

    state_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    guard = lifecycle_guard(state_dir, create=True)
    try:
        acquire_lifecycle_flock(guard)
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

    webhook_url_action: str | None = None
    webhook_url_value: str | None = None
    if subcmd == "reset":
        if not rest:
            raise UsageError("config reset requires at least one KEY")
        for key in rest:
            if key not in CONFIG_SPECS:
                raise ValueError(f"setting is not configurable: {key}")
            if key == "DOWNLOADS_PATH":
                raise ValueError("DOWNLOADS_PATH cannot be reset to empty")
            if CONFIG_SPECS[key]["requires_stop"]:
                try:
                    ensure_qbt_not_running(state_dir, code_dir=code_dir)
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
                catalog_path = resolve_proton_catalog_path(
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
                            countries_from_catalog(catalog_path, mode_now)
                        )
                        compat = [
                            c for c in ranking.DEFAULT_COUNTRIES if c in offered
                        ]
                        updates["SERVER_COUNTRIES"] = ",".join(
                            compat or list(defaults_fallback)
                        )
                    except (OSError, ValueError, CatalogError):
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
            if item == "--complete-command-stdin":
                item = "--complete-command=" + sys.stdin.readline().rstrip("\r\n")
            if item == "--monitor-alert-command-stdin":
                item = "--monitor-alert-command=" + sys.stdin.readline().rstrip("\r\n")
            flag, sep, val = item.partition("=")
            if flag not in CONFIG_FLAG_MAP:
                raise UsageError(f"unknown config option: {flag}")
            if not sep:
                idx += 1
                if idx >= len(rest):
                    raise UsageError(f"{flag} requires a value")
                val = rest[idx]
            key = CONFIG_FLAG_MAP[flag]
            if CONFIG_SPECS[key]["requires_stop"]:
                try:
                    ensure_qbt_not_running(state_dir, code_dir=code_dir)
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
                validated = validate_config_value(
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
            raise UsageError("config set requires at least one option")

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
        str(DEFAULT_VPN_PROXY_PORT)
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
        str(DEFAULT_VPN_SOCKS5_PORT)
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
            assets_dir = stage_assets(code_dir, state_dir)
            validate_host_paths(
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
        ensure_proxy_secrets(state_dir)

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
        qbt_sync_tracker_mode(
            state_dir / QBT_CONFIG_ROOT, effective_tracker_mode
        )
        if effective_tracker_mode != previous_tracker_mode:
            warnings.extend(
                tracker_mode_transition_warnings(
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
