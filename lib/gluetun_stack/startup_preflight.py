"""Startup preflight, runtime selection/wake, and VPN selection for `start-stack.sh`.

Runs all read-only and configuration-persisting startup checks in one Python
process: runtime init + VM wake + switch safety check, Compose readiness,
secret/dotenv validation, Compose mount & settings resolution, host/watch path
validation, qBittorrent seed/config validation, proxy syntax validation, and
VPN mode/country/city/hostname/MTU selection.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

from gluetun_stack.catalog import (
    countries_from_catalog,
    servers_for_selection,
    split_cities,
    split_countries,
    split_hostnames,
    validate_cities_csv,
    validate_countries_csv,
    validate_hostnames_csv,
)
from gluetun_stack.compose import (
    active_stack_services,
    load_dotenv_raw_optional,
    parse_wireguard_mtu,
    resolve_dns_config,
    resolve_socks5_config,
    resolve_stack_topology,
    resolve_tracker_mode,
    resolve_watch_enabled,
    resolve_wireguard_mtu,
    verify_docker_loopback_version,
)
from gluetun_stack.compose_checks import compose_settings, validate_compose_mounts
from gluetun_stack.compose_cli import runtime_preflight
from gluetun_stack.config_schema import exported_overrides
from gluetun_stack.constants import (
    DEFAULT_TRACKER_MODE,
    PROJECT_NAME,
    RESERVED_INTERNAL_PORTS,
    VPN_MODE_SWITCH_MAP,
)
from gluetun_stack.dotenv import dotenv_value, write_managed_env
from gluetun_stack.errors import CatalogError, CommandTimeout
from gluetun_stack.host_paths import (
    check_python_syntax_file,
    stage_assets,
    validate_host_paths,
    validate_secret_files,
)
from gluetun_stack.monitor_state import CHECKER_COMMAND_MARKERS, find_process_holder
from gluetun_stack.process import (
    install_signal_handlers,
    restore_signal_handlers,
    run_bounded,
    run_unbounded_group,
)
from gluetun_stack.qbt_policy import prepare_qbt_config_action
from gluetun_stack.runtime import (
    clean_routing_env,
    prepare_compose_invocation,
    probe_compose_ready,
    resolve_live_endpoint,
    resolve_runtime_init,
    runtime_error,
    runtime_record,
    verified_engine_command,
    verify_live_endpoint,
)
from gluetun_stack.runtime_notes import runtime_note
from gluetun_stack.teardown import resolve_request_name
from gluetun_stack.vm_wake import verb_runtime_wake_saved_colima, verb_runtime_wake_vm
from gluetun_stack.vpn_proxy import ensure_proxy_secrets

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_POS_INT_RE = re.compile(r"^[1-9][0-9]*$")
_RESERVED_PORTS = frozenset(RESERVED_INTERNAL_PORTS)
_RESERVED_PORTS_TEXT = ", ".join(str(p) for p in RESERVED_INTERNAL_PORTS)
_FLAGS_TO_VPN_MODE: dict[tuple[str, str, str], str] = {
    flags: mode for mode, flags in VPN_MODE_SWITCH_MAP.items()
}
_VPN_MODE_NAMES = "port-forwarding, secure-core, port-forwarding-off"
_PROJECT_LABEL_KEYS: tuple[str, ...] = (
    "com.docker.compose.project",
    "io.podman.compose.project",
)


class StartupFail(Exception):
    """Fail-closed startup error carrying an actionable message and exit status."""

    def __init__(self, message: str, *, code: int = 1, already_printed: bool = False):
        super().__init__(message)
        self.message = message
        self.code = code
        self.already_printed = already_printed


def fail(message: str) -> NoReturn:
    """Raise a fail-closed StartupFail."""
    raise StartupFail(message)


def pass_msg(message: str) -> None:
    """Emit a PASS line to stdout."""
    print(f"PASS: {message}")


def _file_mode_octal(path: Path) -> int | None:
    try:
        return stat.S_IMODE(path.lstat().st_mode)
    except OSError:
        return None


def dotenv_default(state_dir: Path, key: str, default: str) -> str:
    """Read a setting with shell > .env > default precedence."""
    if key in os.environ:
        val = os.environ[key]
        return val if val else default
    env_path = state_dir / ".env"
    if env_path.is_file() and os.access(env_path, os.R_OK):
        found = dotenv_value(env_path, key)
        if found is not None and found != "":
            return found
    return default


@dataclass
class StartupState:
    """All validated configuration and runtime facts collected during preflight."""

    code_dir: Path
    state_dir: Path
    assets_dir: str = ""
    env_file: Path = field(default_factory=lambda: Path(".env"))
    catalog_path: Path = field(default_factory=lambda: Path("state/servers.json"))

    engine: str = ""
    name: str = ""
    endpoint: str = ""
    selected_record: dict[str, str] = field(default_factory=dict)
    runtime_json: str = ""
    previous_json: str = ""
    compose_provider: str = ""
    compose_no_trunc: bool = False
    podman_machine: str = ""

    stack_profile: str = "full"
    proxy_enabled: bool = False
    proxy_port: int = 8888
    socks5_enabled: bool = False
    socks5_port: int = 1080
    watch_enabled: bool = False
    tracker_mode: str = DEFAULT_TRACKER_MODE
    trackers_sync_enabled: bool = True
    wireguard_mtu: str = ""
    active_services: tuple[str, ...] = ("gluetun", "qbittorrent", "trackers-sync")

    downloads_path: str = ""
    watch_path: str = ""
    torrent_port: str = "6881"
    startup_timeout_seconds: int = 180

    vpn_mode: str = ""
    vpn_port_forwarding: str = ""
    port_forward_only: str = ""
    secure_core_only: str = ""
    server_countries: str = ""
    persisted_countries: str = ""

    def run_compose(
        self,
        args: Sequence[str],
        *,
        env_file: str | None = None,
        extra_env: Mapping[str, str] | None = None,
        unset_env: Sequence[str] = (),
        capture: bool = False,
        suppress_stderr: bool = False,
        bounded_seconds: float | None = None,
        bounded_bytes: int = 262144,
    ) -> tuple[int, bytes]:
        """Run Compose pinned to the verified runtime target."""
        if verify_live_endpoint(self.engine, self.name, self.endpoint) != 0:
            return 2, b""
        topo_env: dict[str, str] | None = None
        if extra_env is not None or unset_env:
            topo_env = dict(os.environ)
            for key in unset_env:
                topo_env.pop(key, None)
            if extra_env:
                topo_env.update(extra_env)
        prepared = prepare_compose_invocation(
            provider=self.compose_provider,
            engine=self.engine,
            name=self.name,
            expected_endpoint=self.endpoint,
            podman_machine=self.podman_machine,
            code_dir=self.code_dir,
            state_dir=self.state_dir,
            assets_dir=self.assets_dir,
            env_file=str(self.env_file) if env_file is None else env_file,
            arguments=args,
            topology_environ=topo_env,
        )
        if prepared is None:
            return 2, b""
        cmd, env = prepared
        if extra_env is not None or unset_env:
            for key in unset_env:
                env.pop(key, None)
            if extra_env:
                env.update(extra_env)
        if bounded_seconds is not None:
            try:
                return run_bounded(
                    cmd,
                    bounded_seconds,
                    bounded_bytes,
                    env=env,
                    stderr=subprocess.DEVNULL if suppress_stderr else None,
                )
            except (CommandTimeout, OSError, ValueError):
                return 2, b""
        return run_unbounded_group(
            cmd,
            cwd=self.state_dir,
            env=env,
            capture_stdout=capture,
            stderr=subprocess.DEVNULL if suppress_stderr else None,
        )


def _assert_previous_runtime_empty(previous_json: str) -> bool:
    try:
        prev = json.loads(previous_json)
        prev_engine = str(prev["engine"])
        prev_name = str(prev["name"])
        prev_endpoint = str(prev["endpoint"])
    except (ValueError, KeyError, TypeError):
        runtime_error("could not parse previous runtime record")
        return False

    if runtime_preflight(prev_engine, prev_name, prev_endpoint) != 0:
        runtime_error(
            "could not validate the previous runtime; restore it before switching"
        )
        return False

    for label in _PROJECT_LABEL_KEYS:
        v_rc, cmd = verified_engine_command(
            prev_engine,
            prev_name,
            prev_endpoint,
            [
                "ps",
                "-a",
                "--filter",
                f"label={label}={PROJECT_NAME}",
                "--format",
                "{{.ID}}",
            ],
        )
        if v_rc != 0:
            runtime_error(
                "could not inspect the previous runtime; "
                "stop and verify it before switching"
            )
            return False
        try:
            rc, raw = run_bounded(cmd, 10.0, 262144, env=clean_routing_env())
        except (CommandTimeout, OSError, ValueError):
            rc, raw = 2, b""
        if rc != 0:
            runtime_error(
                "could not inspect the previous runtime; "
                "stop and verify it before switching"
            )
            return False
        if raw.decode("utf-8", errors="replace").strip():
            runtime_error(
                "previous runtime still has project containers; "
                "run stop-stack.sh before switching"
            )
            return False
    return True


def _check_runtime_switch(state: StartupState) -> bool:
    previous_target = state.previous_json
    if not previous_target and state.state_dir.resolve() == state.code_dir.resolve():
        if f"{state.engine}:{state.name}" == "podman:podman-machine-default":
            return True
        if shutil.which("podman"):
            leg_rc, leg_endpoint, _ = resolve_live_endpoint(
                "podman", "podman-machine-default"
            )
            if leg_rc == 0:
                previous_target = json.dumps(
                    runtime_record("podman", "podman-machine-default", leg_endpoint),
                    separators=(",", ":"),
                )
            elif leg_rc != 3:
                runtime_error("could not inspect legacy Podman connection metadata")
                return False
    if previous_target == state.runtime_json:
        return True

    mon_dir = state.state_dir / ".monitor"
    if mon_dir.exists() or mon_dir.is_symlink():
        proc = subprocess.run(  # noqa: S603
            [
                sys.executable,
                "-S",
                str(state.code_dir / "lib/monitor-files.py"),
                str(mon_dir),
                "inspect-lock",
                "--require-unlocked",
            ],
            check=False,
        )
        if proc.returncode != 0:
            return False
        lock_dir = mon_dir / "lock"
        if (
            find_process_holder(
                lock_dir / "pid", lock_dir / "started", "monitor-stack.sh"
            )
            is not None
            or find_process_holder(
                lock_dir / "checker-pid",
                lock_dir / "checker-started",
                CHECKER_COMMAND_MARKERS,
            )
            is not None
        ):
            runtime_error(
                "a monitor or checker is still active; "
                "stop the previous stack before switching"
            )
            return False
    if previous_target:
        return _assert_previous_runtime_empty(previous_target)
    return True


def validate_qbt_config(
    state: StartupState, *, backfill_missing: bool = False
) -> None:
    """Seed, optionally backfill, and validate qBittorrent.conf for startup."""
    qbt_seed = state.code_dir / "qbittorrent/defaults/qBittorrent.conf"
    qbt_root = state.state_dir / "qbittorrent/config"
    qbt_rel = Path("qBittorrent/config/qBittorrent.conf")
    try:
        action, problems = prepare_qbt_config_action(
            qbt_root,
            qbt_rel,
            qbt_seed,
            backfill_missing=backfill_missing,
            tracker_mode=state.tracker_mode,
        )
    except UnicodeDecodeError as exc:
        print(
            f"FAIL: qBittorrent configuration is not valid UTF-8: {exc}",
            file=sys.stderr,
        )
        fail(
            f"qBittorrent's configuration does not meet the stack's safety settings "
            f"for TRACKER_MODE={state.tracker_mode}; if you changed TRACKER_MODE in "
            f".env, run 'gluetun-stack config set --tracker-mode "
            f"{state.tracker_mode}' while stopped"
        )
        return
    except (OSError, ValueError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        fail(
            f"qBittorrent's configuration does not meet the stack's safety settings "
            f"for TRACKER_MODE={state.tracker_mode}; if you changed TRACKER_MODE in "
            f".env, run 'gluetun-stack config set --tracker-mode "
            f"{state.tracker_mode}' while stopped"
        )
        return

    if action == "installed":
        pass_msg(
            f"installed sanitized qBittorrent seed configuration "
            f"({state.tracker_mode} tracker mode)"
        )
    elif action == "migrated":
        pass_msg("applied missing hardened qBittorrent defaults to existing profile")

    if problems:
        for prob in problems:
            print(f"FAIL: {prob}", file=sys.stderr)
        fail(
            f"qBittorrent's configuration does not meet the stack's safety settings "
            f"for TRACKER_MODE={state.tracker_mode}; if you changed TRACKER_MODE in "
            f".env, run 'gluetun-stack config set --tracker-mode "
            f"{state.tracker_mode}' while stopped"
        )


def _validate_countries_list(value: str) -> None:
    if not validate_countries_csv(value):
        fail("SERVER_COUNTRIES contains an unsafe or unsupported country label")


def _select_vpn_and_countries(
    state: StartupState,
    *,
    interactive: bool,
    effective_vpn_mode: str,
    effective_countries: str,
    effective_cities: str,
    effective_hostnames: str,
    effective_mtu: str,
) -> bool:
    """Resolve VPN mode + countries/cities/hostnames/MTU; returns settings_changed."""
    settings_changed = False
    requested_mode = os.environ.get("VPN_MODE", "")
    if not requested_mode and interactive:
        if state.stack_profile == "vpn-only":
            print(
                "Select Proton VPN mode (VPN-only profile):\n"
                "  2) Secure Core\n"
                "  3) Port forwarding off"
            )
        else:
            print(
                "Select Proton VPN mode:\n"
                "  1) Port forwarding\n"
                "  2) Secure Core\n"
                "  3) Port forwarding off"
            )
        print(f"Choice [keep {effective_vpn_mode}]: ", end="", flush=True)
        try:
            line = sys.stdin.readline()
        except KeyboardInterrupt:
            raise StartupFail("VPN mode selection was cancelled", code=130) from None
        if not line:
            fail("could not read VPN mode selection")
        requested_mode = line.rstrip("\r\n")

    mode_map = {
        "": effective_vpn_mode,
        "1": "port-forwarding",
        "2": "secure-core",
        "3": "port-forwarding-off",
    }
    vpn_mode = mode_map.get(requested_mode, requested_mode)
    if vpn_mode not in VPN_MODE_SWITCH_MAP:
        fail(f"VPN_MODE must be one of: {_VPN_MODE_NAMES}")
    if state.stack_profile == "vpn-only" and vpn_mode == "port-forwarding":
        fail(
            "VPN_MODE=port-forwarding is unsupported in STACK_PROFILE=vpn-only; "
            "use port-forwarding-off or secure-core"
        )
    if vpn_mode != effective_vpn_mode:
        settings_changed = True
    state.vpn_mode = vpn_mode
    (
        state.vpn_port_forwarding,
        state.port_forward_only,
        state.secure_core_only,
    ) = VPN_MODE_SWITCH_MAP[vpn_mode]
    pass_msg(f"selected VPN mode: {vpn_mode}")

    # Recorded countries (without shell SERVER_COUNTRIES override)
    if "SERVER_COUNTRIES" not in os.environ:
        recorded_countries = effective_countries
    else:
        rc_rec, raw_rec = state.run_compose(
            ["config", "--format", "json"],
            unset_env=("SERVER_COUNTRIES",),
            capture=True,
        )
        if rc_rec != 0:
            fail("could not resolve the SERVER_COUNTRIES recorded in .env")
        try:
            env_rec = json.loads(raw_rec.decode("utf-8"))["services"]["gluetun"][
                "environment"
            ]
            recorded_countries = str(env_rec.get("SERVER_COUNTRIES") or "")
        except (ValueError, KeyError, TypeError):
            fail("could not resolve the SERVER_COUNTRIES recorded in .env")
            return False

    server_countries = effective_countries
    persisted_countries = recorded_countries

    if interactive:
        selector = state.code_dir / "lib/select-countries.py"
        if not (selector.is_file() and os.access(selector, os.R_OK)):
            fail(f"{selector} is missing or unreadable")
        rec_rc, rec_raw = state.run_compose(
            ["config", "--format", "json"],
            env_file="/dev/null",
            extra_env={
                "SERVER_COUNTRIES": "",
                "VPN_PORT_FORWARDING": "",
                "PORT_FORWARD_ONLY": "",
                "SECURE_CORE_ONLY": "",
                "STACK_PROFILE": state.stack_profile,
                "VPN_PROXY_ENABLED": "1" if state.proxy_enabled else "0",
                "DOWNLOADS_PATH": state.downloads_path,
                "TORRENT_WATCH_PATH": "",
            },
            capture=True,
        )
        recommended = ""
        if rec_rc == 0:
            with suppress(ValueError, KeyError, TypeError):
                recommended = str(
                    json.loads(rec_raw.decode("utf-8"))["services"]["gluetun"][
                        "environment"
                    ].get("SERVER_COUNTRIES")
                    or ""
                )
        with tempfile.NamedTemporaryFile(
            prefix="gluetun-country-selection.", delete=False
        ) as tf:
            sel_file = Path(tf.name)

        def _cleanup_sel(signum: int, _frame: object) -> None:
            sel_file.unlink(missing_ok=True)
            raise StartupFail(
                "country selection was cancelled", code=128 + signum
            )

        saved_sel_signals = install_signal_handlers(_cleanup_sel)
        try:
            proc = subprocess.run(  # noqa: S603
                [
                    sys.executable,
                    "-S",
                    str(selector),
                    f"--mode={vpn_mode}",
                    f"--selected={server_countries}",
                    f"--recommended={recommended}",
                    f"--catalog={state.catalog_path}",
                    f"--output={sel_file}",
                ],
                check=False,
            )
            if proc.returncode == 130:
                fail("country selection was cancelled")
            if proc.returncode != 0:
                fail("country selection failed")
            server_countries = sel_file.read_text(encoding="utf-8").strip()
            persisted_countries = server_countries
        except KeyboardInterrupt:
            raise StartupFail(
                "country selection was cancelled", code=130
            ) from None
        finally:
            restore_signal_handlers(saved_sel_signals)
            sel_file.unlink(missing_ok=True)

    if not server_countries:
        fail("no VPN countries are selected")
    if persisted_countries != recorded_countries:
        settings_changed = True
    _validate_countries_list(server_countries)
    _validate_countries_list(persisted_countries)

    if effective_cities and not validate_cities_csv(effective_cities):
        fail("SERVER_CITIES contains an unsafe or unsupported city label")
    if effective_hostnames and not validate_hostnames_csv(effective_hostnames):
        fail("SERVER_HOSTNAMES contains an unsafe or unsupported hostname")
    if effective_mtu:
        try:
            parse_wireguard_mtu(effective_mtu)
        except ValueError:
            fail("WIREGUARD_MTU must be an integer between 1280 and 1420")
        pass_msg(f"configured WireGuard MTU: {effective_mtu}")

    # Check countries against catalog
    try:
        offered = set(countries_from_catalog(state.catalog_path, vpn_mode))
    except CatalogError:
        print(
            f"NOTE: {state.catalog_path} is missing or unusable, so the countries "
            f"were not checked against {vpn_mode} mode"
        )
    else:
        selected_list = split_countries(server_countries)
        missing = [c for c in selected_list if c not in offered]
        if len(missing) == len(selected_list):
            fail(
                f"none of the selected countries offers a {vpn_mode} server; "
                "choose others with ./start-stack.sh --interactive"
            )
        if missing:
            print(
                f"WARN: no {vpn_mode} server in {', '.join(missing)}; "
                "Gluetun will use the other selected countries",
                file=sys.stderr,
            )

    if effective_cities or effective_hostnames:
        try:
            sel_report = servers_for_selection(
                state.catalog_path,
                vpn_mode,
                split_countries(server_countries),
                split_cities(effective_cities),
                split_hostnames(effective_hostnames),
            )
        except CatalogError:
            print(
                f"NOTE: {state.catalog_path} is missing or unusable, so "
                f"cities/hostnames were not checked against {vpn_mode} mode"
            )
        else:
            if sel_report["matched_count"] == 0:
                fail(
                    f"no {vpn_mode} server matches the selected "
                    "countries/cities/hostnames"
                )
            warnings_out: list[str] = []
            if sel_report["missing_cities"]:
                warnings_out.append(
                    f"cities without {vpn_mode} servers: "
                    + ", ".join(sel_report["missing_cities"])
                )
            if sel_report["missing_hostnames"]:
                warnings_out.append(
                    f"hostnames without {vpn_mode} servers: "
                    + ", ".join(sel_report["missing_hostnames"])
                )
            if warnings_out:
                print(f"WARN: {'; '.join(warnings_out)}", file=sys.stderr)

    state.server_countries = server_countries
    state.persisted_countries = persisted_countries
    pass_msg(f"selected VPN countries: {server_countries}")
    if effective_cities:
        pass_msg(f"selected VPN cities: {effective_cities}")
    if effective_hostnames:
        pass_msg(f"pinned VPN hostnames: {effective_hostnames}")
    return settings_changed


def run_startup_preflight(
    *,
    code_dir: Path,
    state_dir: Path,
    interactive: bool,
    requested_runtime: str,
    requested_context: str,
    requested_connection: str,
    check_only: bool,
) -> StartupState:
    """Run all startup preflight checks, returning a populated StartupState."""
    env_file = state_dir / ".env"
    if env_file.is_symlink():
        fail(".env must not be a symbolic link")

    try:
        if "PODMAN_COMPOSE_PROVIDER" not in os.environ:
            dotenv_provider = dotenv_default(state_dir, "PODMAN_COMPOSE_PROVIDER", "")
            if dotenv_provider:
                os.environ["PODMAN_COMPOSE_PROVIDER"] = dotenv_provider
    except (OSError, ValueError):
        fail("could not read PODMAN_COMPOSE_PROVIDER from .env")

    try:
        auto_start_vm = dotenv_default(state_dir, "AUTO_START_VM", "0")
    except (OSError, ValueError):
        fail("could not read AUTO_START_VM from .env")
        auto_start_vm = "0"
    if auto_start_vm not in ("0", "1"):
        fail("AUTO_START_VM must be 0 or 1")

    try:
        vm_timeout = dotenv_default(state_dir, "VM_START_TIMEOUT_SECONDS", "120")
    except (OSError, ValueError):
        fail("could not read VM_START_TIMEOUT_SECONDS from .env")
        vm_timeout = "120"
    if not _POS_INT_RE.fullmatch(vm_timeout):
        fail("VM_START_TIMEOUT_SECONDS must be a positive integer")

    req_rc, req_name = resolve_request_name(
        requested_runtime, requested_context, requested_connection
    )
    if req_rc != 0:
        fail("invalid runtime selection")

    try:
        init_status, selected, previous_json, _ = resolve_runtime_init(
            str(state_dir), requested_runtime, req_name
        )
        if init_status == 2 and not check_only and auto_start_vm == "1":
            wake_rc = verb_runtime_wake_saved_colima(
                [str(state_dir), requested_runtime, req_name, vm_timeout]
            )
            if wake_rc == 0:
                init_status, selected, previous_json, _ = resolve_runtime_init(
                    str(state_dir), requested_runtime, req_name
                )
    except OSError:
        print(
            "stack-helpers: runtime-init: could not access safe runtime state",
            file=sys.stderr,
        )
        fail("could not select the container runtime")
    except ValueError as exc:
        print(f"stack-helpers: runtime-init: {exc}", file=sys.stderr)
        fail("could not select the container runtime")
    if init_status != 0 or selected is None:
        fail("could not select the container runtime")

    same_dir = code_dir.resolve() == state_dir.resolve()
    state = StartupState(
        code_dir=code_dir,
        state_dir=state_dir,
        assets_dir=str(code_dir if same_dir else state_dir / "assets"),
        env_file=env_file,
        catalog_path=state_dir / "state/servers.json",
        engine=selected["engine"],
        name=selected["name"],
        endpoint=selected["endpoint"],
        selected_record=selected,
        runtime_json=json.dumps(selected, separators=(",", ":")),
        previous_json=previous_json,
    )
    os.environ["STACK_RUNTIME_TARGET"] = state.runtime_json
    os.environ["STACK_RUNTIME_PROJECT"] = str(state_dir)

    if not _check_runtime_switch(state):
        fail("runtime switch was not safe; the saved selection was kept")

    preflight_status = runtime_preflight(state.engine, state.name, state.endpoint)
    if preflight_status == 2 and not check_only and auto_start_vm == "1":
        print(
            f"Container runtime {state.engine} ({state.name}) is unavailable; "
            "attempting automatic VM wake-up..."
        )
        if (
            verb_runtime_wake_vm(
                [state.engine, state.name, state.endpoint, vm_timeout]
            )
            != 0
        ):
            fail("could not wake the container runtime VM")
        preflight_status = runtime_preflight(state.engine, state.name, state.endpoint)
    if preflight_status != 0:
        fail("container runtime preflight failed")

    if state.engine == "docker":
        v_rc, v_cmd = verified_engine_command(
            state.engine,
            state.name,
            state.endpoint,
            ["version", "--format", "{{.Server.Version}}"],
        )
        if v_rc != 0:
            fail("could not verify Docker loopback publication support")
        try:
            rc_ver, raw_ver = run_bounded(
                v_cmd, 10.0, 65536, env=clean_routing_env()
            )
        except (CommandTimeout, OSError, ValueError):
            rc_ver, raw_ver = 2, b""
        if rc_ver != 0:
            fail("could not verify Docker loopback publication support")
        ok_v, err_msg, _ = verify_docker_loopback_version(
            raw_ver.decode("utf-8", errors="replace").strip()
        )
        if not ok_v:
            print(f"stack-helpers: {err_msg}", file=sys.stderr)
            fail("could not verify Docker loopback publication support")

    ready_rc, provider, no_trunc, podman_machine = probe_compose_ready(
        state.engine,
        state.name,
        state.endpoint,
        env_file=env_file if env_file.is_file() else None,
    )
    if ready_rc != 0:
        fail("a supported Compose provider is required")
    state.compose_provider = provider
    state.compose_no_trunc = no_trunc
    state.podman_machine = podman_machine

    with suppress(OSError, ValueError):
        note = runtime_note(state.engine, state.name, state.endpoint)
        if note:
            print(f"NOTE: {note}")

    if env_file.is_symlink():
        fail(".env must not be a symbolic link")
    if not env_file.is_file():
        fail(".env is missing; copy .env.example and set DOWNLOADS_PATH")
    if _file_mode_octal(env_file) != 0o600:
        fail(".env must have mode 600")

    try:
        raw_map = load_dotenv_raw_optional(env_file)
        profile, proxy_enabled, proxy_port = resolve_stack_topology(
            env_file, dotenv_raw=raw_map
        )
        socks5_enabled, socks5_port = resolve_socks5_config(
            env_file,
            proxy_enabled=proxy_enabled,
            proxy_port=proxy_port,
            dotenv_raw=raw_map,
        )
        watch_enabled = resolve_watch_enabled(
            env_file, profile=profile, dotenv_raw=raw_map
        )
        tracker_mode = resolve_tracker_mode(env_file, dotenv_raw=raw_map)
        wireguard_mtu = resolve_wireguard_mtu(env_file, dotenv_raw=raw_map)
    except (OSError, ValueError):
        fail(
            "invalid STACK_PROFILE, VPN_PROXY_ENABLED, VPN_PROXY_PORT, "
            "VPN_SOCKS5_ENABLED, or VPN_SOCKS5_PORT configuration"
        )

    state.stack_profile = profile
    state.proxy_enabled = proxy_enabled
    state.proxy_port = proxy_port
    state.socks5_enabled = socks5_enabled
    state.socks5_port = socks5_port
    state.watch_enabled = watch_enabled
    state.tracker_mode = tracker_mode
    state.trackers_sync_enabled = profile == "full" and tracker_mode == "public"
    state.wireguard_mtu = "" if wireguard_mtu is None else str(wireguard_mtu)
    state.active_services = tuple(
        active_stack_services(
            profile=profile,
            proxy_enabled=proxy_enabled,
            trackers_sync_enabled=state.trackers_sync_enabled,
        )
    )

    try:
        resolve_dns_config(env_file)
    except (OSError, ValueError):
        fail(
            "invalid DNS_UPSTREAM_RESOLVERS, DNS_BLOCK_ADS, or "
            "DNS_BLOCK_SURVEILLANCE configuration"
        )

    secrets_dir = state_dir / "secrets"
    wg_key = secrets_dir / "wireguard_private_key"
    if secrets_dir.is_symlink():
        fail("secrets must not be a symbolic link")
    if wg_key.is_symlink():
        fail("secrets/wireguard_private_key must not be a symbolic link")
    if not wg_key.is_file() or wg_key.stat().st_size == 0:
        fail("secrets/wireguard_private_key is missing or empty")
    if _file_mode_octal(secrets_dir) != 0o700:
        fail("secrets must have mode 700")
    if _file_mode_octal(wg_key) != 0o600:
        fail("secrets/wireguard_private_key must have mode 600")

    for opt_rel in ("secrets/qbt_webui_password", "secrets/completion_webhook_url"):
        opt_path = state_dir / opt_rel
        if opt_path.exists() or opt_path.is_symlink():
            if opt_path.is_symlink():
                fail(f"{opt_rel} must not be a symbolic link")
            if _file_mode_octal(opt_path) != 0o600:
                fail(f"{opt_rel} must have mode 600")
            try:
                validate_secret_files([opt_path])
            except (OSError, ValueError) as exc:
                print(f"stack-helpers: validate-secret-file: {exc}", file=sys.stderr)
                fail(
                    "local secret files must be regular, unshared files owned by "
                    "the current user"
                )

    required_secrets = [env_file, wg_key]
    if state.proxy_enabled:
        try:
            created = ensure_proxy_secrets(state_dir)
        except (OSError, ValueError):
            fail("could not prepare private shared-proxy secret files under secrets/")
            created = False
        if created:
            pass_msg("generated private shared-proxy credentials under secrets/")
        required_secrets.extend(
            [
                secrets_dir / "proxy_client_user",
                secrets_dir / "proxy_client_password",
                secrets_dir / "proxy_upstream_user",
                secrets_dir / "proxy_upstream_password",
            ]
        )
    try:
        validate_secret_files(required_secrets)
    except (OSError, ValueError) as exc:
        print(f"stack-helpers: validate-secret-file: {exc}", file=sys.stderr)
        fail(
            "local secret files must be regular, unshared files owned by "
            "the current user"
        )
    pass_msg("local secret permissions are restricted")

    with suppress(OSError, ValueError):
        for key in exported_overrides(env_file):
            print(
                f"NOTE: {key} comes from your shell and is not saved; "
                "other terminals and the app use the value in .env"
            )

    try:
        state.assets_dir = str(stage_assets(code_dir, state_dir))
    except (OSError, ValueError):
        fail("could not stage read-only container assets")

    cfg_rc, cfg_raw = state.run_compose(["config", "--format", "json"], capture=True)
    if cfg_rc != 0:
        fail("Compose config failed; check compose.yaml and .env")
    try:
        compose_obj = json.loads(cfg_raw.decode("utf-8"))
        validate_compose_mounts(
            compose_obj,
            state_dir=state_dir,
            assets_dir=Path(state.assets_dir),
            profile=state.stack_profile,
            proxy_enabled=state.proxy_enabled,
            watch_enabled=state.watch_enabled,
            trackers_sync_enabled=state.trackers_sync_enabled,
        )
    except (ValueError, KeyError, TypeError) as exc:
        print(f"stack-helpers: validate-compose-mounts: {exc}", file=sys.stderr)
        fail("Compose mount verification failed; check compose.yaml and .env")

    try:
        cs = compose_settings(
            compose_obj,
            profile=state.stack_profile,
            watch_enabled=state.watch_enabled,
            include_extra_vpn=True,
        )
    except (ValueError, KeyError, TypeError):
        fail("could not read Gluetun settings from the resolved Compose configuration")

    eff_pf = cs[0] if len(cs) > 0 else ""
    eff_pfo = cs[1] if len(cs) > 1 else ""
    eff_sc = cs[2] if len(cs) > 2 else ""
    eff_countries = cs[3] if len(cs) > 3 else ""
    state.downloads_path = cs[4] if len(cs) > 4 else ""
    state.watch_path = cs[5] if len(cs) > 5 else ""
    eff_cities = cs[6] if len(cs) > 6 else ""
    eff_hostnames = cs[7] if len(cs) > 7 else ""
    eff_mtu = cs[8] if len(cs) > 8 else ""

    eff_vpn_mode = _FLAGS_TO_VPN_MODE.get((eff_pf, eff_pfo, eff_sc))
    if eff_vpn_mode is None:
        fail(
            f"compose.yaml and .env resolve to an unsupported VPN mode: "
            f"port-forwarding={eff_pf}, port-forward-only={eff_pfo}, "
            f"secure-core-only={eff_sc}"
        )

    auth_file = Path(state.assets_dir) / "gluetun/control-server-auth.toml"
    state_subdir = state_dir / "state"
    if state.stack_profile == "full":
        if not state.downloads_path:
            fail("the resolved downloads bind mount is empty")
        if not state.downloads_path.startswith("/"):
            fail("DOWNLOADS_PATH must be an absolute path")
        dl_path = Path(state.downloads_path)
        if not dl_path.is_dir():
            fail(f"download directory does not exist: {state.downloads_path}")
        if not os.access(dl_path, os.W_OK):
            fail(f"download directory is not writable: {state.downloads_path}")

        if state.watch_enabled:
            if not state.watch_path:
                fail("the resolved watch bind mount is empty")
            if not state.watch_path.startswith("/"):
                fail("TORRENT_WATCH_PATH must be an absolute path")
            wp = Path(state.watch_path)
            if not wp.is_dir():
                fail(f"watch directory does not exist: {state.watch_path}")
            if not os.access(wp, os.W_OK):
                fail(f"watch directory is not writable: {state.watch_path}")
            try:
                validate_host_paths(
                    dl_path,
                    watch=wp,
                    code_dir=code_dir,
                    state_dir=state_dir,
                    auth_file=auth_file,
                )
            except (OSError, ValueError) as exc:
                print(f"stack-helpers: validate-host-paths: {exc}", file=sys.stderr)
                fail(
                    "check DOWNLOADS_PATH, TORRENT_WATCH_PATH, and "
                    "gluetun/control-server-auth.toml"
                )
            os.environ["TORRENT_WATCH_PATH"] = state.watch_path
        else:
            try:
                validate_host_paths(
                    dl_path,
                    code_dir=code_dir,
                    state_dir=state_dir,
                    auth_file=auth_file,
                )
            except (OSError, ValueError) as exc:
                print(f"stack-helpers: validate-host-paths: {exc}", file=sys.stderr)
                fail("check DOWNLOADS_PATH and gluetun/control-server-auth.toml")

        os.environ["DOWNLOADS_PATH"] = state.downloads_path
        if state_subdir.is_symlink():
            fail("state must not be a symbolic link")
        if state_subdir.is_dir():
            try:
                state_subdir.chmod(0o700)
            except OSError:
                fail("could not restrict permissions on state")
        pass_msg(
            "downloads are separate from protected paths and the control policy "
            "denies access"
        )

        if state.trackers_sync_enabled:
            sync_script = Path(state.assets_dir) / "qbittorrent/sync-trackers.sh"
            if not (sync_script.is_file() and os.access(sync_script, os.R_OK)):
                fail(f"{sync_script} is missing or unreadable")
            sh_check = subprocess.run(  # noqa: S603
                ["/bin/sh", "-n", str(sync_script)], check=False
            )
            if sh_check.returncode != 0:
                fail(f"{sync_script} has invalid shell syntax")
            pass_msg("tracker synchronization script passed static validation")
        else:
            pass_msg("tracker synchronization disabled (TRACKER_MODE=private)")

        validate_qbt_config(state, backfill_missing=False)
        pass_msg("qBittorrent privacy and port-sync prerequisites are present")

        try:
            torrent_port = dotenv_default(state_dir, "QBT_UNFORWARDED_PORT", "6881")
        except (OSError, ValueError):
            torrent_port = ""
        if not _POS_INT_RE.fullmatch(torrent_port):
            fail("QBT_UNFORWARDED_PORT must be an integer from 1 to 65535")
        tp_int = int(torrent_port)
        if tp_int in _RESERVED_PORTS:
            fail(
                f"QBT_UNFORWARDED_PORT must not use reserved internal ports "
                f"({_RESERVED_PORTS_TEXT})"
            )
        if tp_int > 65535:
            fail("QBT_UNFORWARDED_PORT must be an integer from 1 to 65535")
        if state.proxy_enabled and tp_int == state.proxy_port:
            fail(
                f"QBT_UNFORWARDED_PORT must not collide with VPN_PROXY_PORT "
                f"({state.proxy_port})"
            )
        if state.proxy_enabled and state.socks5_enabled and tp_int == state.socks5_port:
            fail(
                f"QBT_UNFORWARDED_PORT must not collide with VPN_SOCKS5_PORT "
                f"({state.socks5_port})"
            )
        state.torrent_port = torrent_port
    else:
        try:
            validate_host_paths(
                None,
                code_dir=code_dir,
                state_dir=state_dir,
                auth_file=auth_file,
                require_downloads=False,
            )
        except (OSError, ValueError) as exc:
            print(f"stack-helpers: validate-host-paths: {exc}", file=sys.stderr)
            fail("check gluetun/control-server-auth.toml")
        if state_subdir.is_symlink():
            fail("state must not be a symbolic link")
        if state_subdir.is_dir():
            try:
                state_subdir.chmod(0o700)
            except OSError:
                fail("could not restrict permissions on state")
        pass_msg("control policy denies access (VPN-only profile; qBittorrent omitted)")

    if state.proxy_enabled:
        proxy_script = Path(state.assets_dir) / "gluetun/proxy-guard.py"
        if not (proxy_script.is_file() and os.access(proxy_script, os.R_OK)):
            fail(f"{proxy_script} is missing or unreadable")
        try:
            check_python_syntax_file(proxy_script, code_dir=Path(state.assets_dir))
        except (OSError, ValueError):
            fail(f"{proxy_script} has invalid Python syntax")
        if state.socks5_enabled:
            pass_msg(
                f"shared VPN proxy guard script passed static validation "
                f"(HTTP 127.0.0.1:{state.proxy_port}, "
                f"SOCKS5h 127.0.0.1:{state.socks5_port})"
            )
        else:
            pass_msg(
                f"shared VPN proxy guard script passed static validation "
                f"(127.0.0.1:{state.proxy_port})"
            )

    try:
        timeout_raw = dotenv_default(state_dir, "STARTUP_TIMEOUT_SECONDS", "180")
    except (OSError, ValueError):
        timeout_raw = ""
    if not _POS_INT_RE.fullmatch(timeout_raw):
        fail("STARTUP_TIMEOUT_SECONDS must be a positive integer")
    state.startup_timeout_seconds = int(timeout_raw)

    settings_changed = _select_vpn_and_countries(
        state,
        interactive=interactive,
        effective_vpn_mode=eff_vpn_mode,
        effective_countries=eff_countries,
        effective_cities=eff_cities,
        effective_hostnames=eff_hostnames,
        effective_mtu=eff_mtu,
    )
    if settings_changed:
        try:
            write_managed_env(
                env_file,
                {
                    "VPN_MODE": state.vpn_mode,
                    "VPN_PORT_FORWARDING": state.vpn_port_forwarding,
                    "PORT_FORWARD_ONLY": state.port_forward_only,
                    "SECURE_CORE_ONLY": state.secure_core_only,
                    "SERVER_COUNTRIES": state.persisted_countries,
                },
            )
        except (OSError, ValueError):
            fail("could not record the selection in .env")
        pass_msg("recorded the selection in .env")

    os.environ["VPN_PORT_FORWARDING"] = state.vpn_port_forwarding
    os.environ["PORT_FORWARD_ONLY"] = state.port_forward_only
    os.environ["SECURE_CORE_ONLY"] = state.secure_core_only
    os.environ["SERVER_COUNTRIES"] = state.server_countries
    if settings_changed:
        q_rc, _ = state.run_compose(["config", "--quiet"])
        if q_rc != 0:
            fail("Compose config failed after persisting selection")

    return state
