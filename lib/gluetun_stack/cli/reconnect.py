"""`gluetun-stack reconnect`: fail-closed exit rotation and mode switch."""

from __future__ import annotations

import json
import os
import signal
import sys
from contextlib import suppress
from typing import TYPE_CHECKING

from gluetun_stack.catalog import (
    load_servers,
    resolve_proton_catalog_path,
    servers_for_selection_from_servers,
    split_cities,
    split_countries,
    split_hostnames,
)
from gluetun_stack.cli.engine import (
    collect_container_inventory,
    probe_engine_running_containers,
    run_verified_engine_capture,
)
from gluetun_stack.cli.restart import (
    STOP_NOT_CONFIRMED,
    UPGRADE_START_TIMEOUT_SECONDS,
    UPGRADE_STOP_TIMEOUT_SECONDS,
    classify_upgrade_failure,
    confirm_stack_stopped,
    handoff_monitor_after_upgrade,
    stream_lifecycle_script,
)
from gluetun_stack.cli.settings import (
    tracker_mode_transition_warnings,
    update_dotenv_keys,
    validate_config_value,
)
from gluetun_stack.compose import (
    active_stack_services,
    resolve_stack_topology,
    resolve_tracker_mode,
    verify_pinned_docker_version,
)
from gluetun_stack.constants import SCHEMA_VERSION, VPN_MODE_SWITCH_MAP
from gluetun_stack.dotenv import (
    dotenv_value,
    update_dotenv_atomically,
    write_managed_env,
)
from gluetun_stack.errors import CatalogError, UsageError
from gluetun_stack.fs_security import atomic_write_private, read_safe_bytes
from gluetun_stack.lifecycle import acquire_lifecycle_fd9, close_lifecycle_fd9
from gluetun_stack.monitor_state import probe_monitor_live
from gluetun_stack.progress import emit_progress_event
from gluetun_stack.qbt_client import (
    TORRENT_WEBUI_PORT,
    QbtClientError,
    QbtLoopbackClient,
    read_qbt_password_secret,
)
from gluetun_stack.qbt_policy import (
    ADDITIONAL_TRACKERS_URL_CACHE_REL,
    MAX_QBT_CONFIG_BYTES,
    QBT_CONFIG_ROOT,
    qbt_sync_tracker_mode,
    restore_qbt_config_files,
    snapshot_qbt_config_files,
)
from gluetun_stack.runtime import runtime_load

if TYPE_CHECKING:
    import subprocess
    from pathlib import Path
    from typing import Any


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
    cache_path = state_dir / QBT_CONFIG_ROOT / ADDITIONAL_TRACKERS_URL_CACHE_REL
    if not cache_path.exists() and not cache_path.is_symlink():
        return None
    with suppress(OSError, ValueError):
        return read_safe_bytes(
            cache_path, max_bytes=MAX_QBT_CONFIG_BYTES
        )
    return None


def _restore_url_trackers_cache(state_dir: Path, payload: bytes | None) -> None:
    cache_path = state_dir / QBT_CONFIG_ROOT / ADDITIONAL_TRACKERS_URL_CACHE_REL
    if payload is None:
        with suppress(FileNotFoundError, OSError):
            cache_path.unlink()
        return
    with suppress(OSError, ValueError):
        cache_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write_private(cache_path, payload, mode=0o600)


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
        acquire_lifecycle_fd9(state_dir)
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

        runtime_record = runtime_load(state_dir / ".runtime.json")
        if runtime_record is None:
            return 1, _reconnect_result(
                status="failed",
                error="no saved runtime in .runtime.json",
            )

        engine = runtime_record["engine"]
        name = runtime_record["name"]
        endpoint = runtime_record["endpoint"]
        runtime_json = json.dumps(runtime_record, separators=(",", ":"))

        status_probe = probe_engine_running_containers(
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
            run_verified_engine_capture, engine, name, endpoint
        )
        if docker_ver_err is not None:
            return 1, _reconnect_result(status="failed", error=docker_ver_err)

        profile, proxy_enabled, proxy_port = resolve_stack_topology(
            env_file, environ={}
        )
        previous_tracker_mode = resolve_tracker_mode(env_file, environ={})
        prev_trackers_sync_enabled = (
            profile == "full" and previous_tracker_mode == "public"
        )
        active_services = active_stack_services(
            profile=profile,
            proxy_enabled=proxy_enabled,
            trackers_sync_enabled=prev_trackers_sync_enabled,
        )

        # Ensure the stack is actually active before stopping/reconnecting.
        containers = collect_container_inventory(
            code_dir, state_dir, runtime_record, active_services
        )
        any_running = any(c.get("running") for c in containers)
        monitor_live = probe_monitor_live(state_dir)[0]
        if not any_running and not monitor_live:
            return 1, _reconnect_result(
                status="not_running",
                error="stack is not running; run 'gluetun-stack start' instead",
            )

        previous_managed_env: dict[str, str] = {}
        for key in _RECONNECT_MANAGED_KEYS:
            val = dotenv_value(env_file, key)
            if val is not None:
                previous_managed_env[key] = val

        previous_mode = previous_managed_env.get("VPN_MODE") or "port-forwarding"
        previous_countries = previous_managed_env.get("SERVER_COUNTRIES") or ""
        prev_country_list = split_countries(previous_countries)

        try:
            validated_mode = (
                validate_config_value(
                    "VPN_MODE", vpn_mode, code_dir=code_dir, state_dir=state_dir
                )
                if vpn_mode is not None
                else None
            )
            validated_countries = (
                validate_config_value(
                    "SERVER_COUNTRIES",
                    countries,
                    code_dir=code_dir,
                    state_dir=state_dir,
                )
                if countries is not None
                else None
            )
            validated_tracker_mode = (
                validate_config_value(
                    "TRACKER_MODE",
                    tracker_mode,
                    code_dir=code_dir,
                    state_dir=state_dir,
                )
                if tracker_mode is not None
                else None
            )
            validated_cities = (
                validate_config_value(
                    "SERVER_CITIES",
                    cities,
                    code_dir=code_dir,
                    state_dir=state_dir,
                )
                if cities is not None
                else None
            )
            validated_hostnames = (
                validate_config_value(
                    "SERVER_HOSTNAMES",
                    hostnames,
                    code_dir=code_dir,
                    state_dir=state_dir,
                )
                if hostnames is not None
                else None
            )
            validated_mtu = (
                validate_config_value(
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
        target_country_list = split_countries(target_countries)
        prev_cities_raw = dotenv_value(env_file, "SERVER_CITIES")
        prev_hostnames_raw = dotenv_value(env_file, "SERVER_HOSTNAMES")
        prev_mtu_raw = dotenv_value(env_file, "WIREGUARD_MTU")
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
        target_services = active_stack_services(
            profile=profile,
            proxy_enabled=proxy_enabled,
            trackers_sync_enabled=target_trackers_sync_enabled,
        )
        previous_exit_ip = _read_current_exit_ip(state_dir)
        prev_tracker_raw = dotenv_value(env_file, "TRACKER_MODE")
        loaded_torrents_count: int | None = None
        transition_warnings: list[str] = []
        qbt_snapshot: dict[str, bytes | None] | None = None
        url_cache_snapshot: bytes | None = None

        if tracker_mode_changed and profile == "full":
            with suppress(OSError, ValueError, QbtClientError):
                pw = read_qbt_password_secret(state_dir)
                with QbtLoopbackClient(port=TORRENT_WEBUI_PORT) as qbt_client:
                    qbt_client.login(pw)
                    loaded_items = qbt_client.fetch_torrents()
                    loaded_torrents_count = len(loaded_items)
            transition_warnings.extend(
                tracker_mode_transition_warnings(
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
                    write_managed_env(env_file, restore_map)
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
                        update_dotenv_keys(env_file, restore_extra, remove_extra)
                except (OSError, ValueError):
                    ok = False
            if tracker_mode_changed:
                try:
                    if prev_tracker_raw is None:
                        update_dotenv_keys(env_file, {}, {"TRACKER_MODE"})
                    else:
                        update_dotenv_keys(
                            env_file, {"TRACKER_MODE": prev_tracker_raw}, set()
                        )
                except (OSError, ValueError):
                    ok = False
                if qbt_snapshot is not None and not restore_qbt_config_files(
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
        stop_rc, stop_out = stream_lifecycle_script(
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
                qbt_snapshot = snapshot_qbt_config_files(state_dir)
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
                qbt_sync_tracker_mode(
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
            catalog_path = resolve_proton_catalog_path(
                state_dir / "state/servers.json"
            )
            if catalog_path.is_file():
                with suppress(OSError, ValueError, CatalogError):
                    servers = load_servers(catalog_path)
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
                            split_cities(validated_cities)
                            if validated_cities is not None
                            else split_cities(prev_cities_raw or "")
                        )
                        eff_hosts = (
                            split_hostnames(validated_hostnames)
                            if validated_hostnames is not None
                            else split_hostnames(prev_hostnames_raw or "")
                        )
                        sel = servers_for_selection_from_servers(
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
        start_rc, start_out = stream_lifecycle_script(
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
        stopped = True
        if start_rc != 0 or interrupted_sig[0] is not None:
            stopped = confirm_stack_stopped(code_dir, state_dir)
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
                    "reconnect cancelled; "
                    + ("stack is stopped" if stopped else STOP_NOT_CONFIRMED)
                    + ("; previous VPN settings were restored" if reverted else "")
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
                error=(
                    failure["summary"]
                    if stopped
                    else f"{failure['summary']}; {STOP_NOT_CONFIRMED}"
                ),
            )

        # Phase 4: Monitor handoff unless caller disabled it.
        if not monitor_disabled_by_caller:
            mon_ok, released, mon_err = handoff_monitor_after_upgrade(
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
                post_containers = collect_container_inventory(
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
                transition_warnings.append(
                    "the new connection passed its check, but the "
                    f"{mon_err or 'monitor did not start'}, so nothing is watching "
                    "it for now; see gluetun-stack status"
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
            close_lifecycle_fd9()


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
    """`gluetun-stack reconnect`: ordered stop and verified start, maybe switching.

    0 on success; 1 on refusal or failure (a failed switch reverts .env and
    leaves the stack stopped); 128+N after signal N.
    """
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
                raise UsageError("--mode requires a value")
            vpn_mode = argv[idx + 1]
            idx += 1
        elif arg.startswith("--mode="):
            vpn_mode = arg.split("=", 1)[1]
        elif arg == "--countries":
            if idx + 1 >= len(argv):
                raise UsageError("--countries requires a value")
            countries = argv[idx + 1]
            idx += 1
        elif arg.startswith("--countries="):
            countries = arg.split("=", 1)[1]
        elif arg == "--cities":
            if idx + 1 >= len(argv):
                raise UsageError("--cities requires a value")
            cities = argv[idx + 1]
            idx += 1
        elif arg.startswith("--cities="):
            cities = arg.split("=", 1)[1]
        elif arg == "--hostnames":
            if idx + 1 >= len(argv):
                raise UsageError("--hostnames requires a value")
            hostnames = argv[idx + 1]
            idx += 1
        elif arg.startswith("--hostnames="):
            hostnames = arg.split("=", 1)[1]
        elif arg == "--wireguard-mtu":
            if idx + 1 >= len(argv):
                raise UsageError("--wireguard-mtu requires a value")
            wireguard_mtu = argv[idx + 1]
            idx += 1
        elif arg.startswith("--wireguard-mtu="):
            wireguard_mtu = arg.split("=", 1)[1]
        elif arg == "--tracker-mode":
            if idx + 1 >= len(argv):
                raise UsageError("--tracker-mode requires a value")
            tracker_mode = argv[idx + 1]
            idx += 1
        elif arg.startswith("--tracker-mode="):
            tracker_mode = arg.split("=", 1)[1]
        else:
            raise UsageError(f"unknown reconnect option: {arg}")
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
