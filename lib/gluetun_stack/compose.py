"""Single source of truth for stack topology, Compose layering & batched probes."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from gluetun_stack.constants import (
    DEFAULT_TRACKER_MODE,
    DEFAULT_VPN_PROXY_PORT,
    DEFAULT_VPN_SOCKS5_PORT,
    PROJECT_NAME,
    RESERVED_INTERNAL_PORTS,
    RESERVED_INTERNAL_PORTS_TEXT,
    STACK_PROFILES,
    TRACKER_MODES,
)
from gluetun_stack.dotenv import dotenv_lookup, parse_dotenv_raw
from gluetun_stack.verb_args import expect_args, fail

MIN_WIREGUARD_MTU = 1280
MAX_WIREGUARD_MTU = 1420
DEFAULT_DNS_UPSTREAM_RESOLVERS = "cloudflare,quad9"

ALLOWED_DOT_RESOLVERS: frozenset[str] = frozenset(
    {
        "cloudflare",
        "cloudflare security",
        "cloudflare family",
        "quad9",
        "quad9 secured",
        "libredns",
        "cira private",
        "cira protected",
        "cira family",
        "cleanbrowsing security",
        "cleanbrowsing family",
        "cleanbrowsing adult",
        "opendns",
        "google",
        "quadrant",
    }
)
DOT_RESOLVER_PRESETS: dict[str, str] = {
    "default": "cloudflare,quad9",
    "quad9": "quad9",
    "privacy": "quad9,libredns",
    "cloudflare": "cloudflare",
    "cloudflare-security": "cloudflare security,quad9",
    "family": "cloudflare family,cleanbrowsing family",
}

_DOCKER_VERSION_RE = re.compile(r"(\d+)\.\d+\.\d+(?:[-+][A-Za-z0-9_.-]+)?")


def load_dotenv_raw_optional(env_path: Path | None) -> dict[str, str]:
    """Parse env_path once if it exists; return empty dict when absent."""
    if env_path is None or env_path.name == "null" or not env_path.is_file():
        return {}
    return parse_dotenv_raw(env_path)


def lookup_setting(
    env_path: Path | None,
    key: str,
    *,
    environ: Mapping[str, str] | None = None,
    dotenv_raw: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve one setting with shell-env precedence over .env."""
    source_env = os.environ if environ is None else environ
    if key in source_env:
        val = source_env[key]
        return val if val != "" else None
    if dotenv_raw is not None:
        val = dotenv_lookup(dict(dotenv_raw), key)
        if val is not None and val != "":
            return val
        return None
    if env_path is not None and env_path.name != "null" and env_path.is_file():
        val = dotenv_lookup(parse_dotenv_raw(env_path), key)
        if val is not None and val != "":
            return val
    return None


def parse_wireguard_mtu(raw: str) -> int:
    """Validate an opt-in WIREGUARD_MTU integer in [1280, 1420]."""
    cleaned = raw.strip()
    if (
        not cleaned
        or not cleaned.isascii()
        or not cleaned.isdigit()
        or cleaned.startswith("0")
    ):
        raise ValueError(
            f"WIREGUARD_MTU must be an integer from {MIN_WIREGUARD_MTU} "
            f"to {MAX_WIREGUARD_MTU}"
        )
    value = int(cleaned)
    if value < MIN_WIREGUARD_MTU or value > MAX_WIREGUARD_MTU:
        raise ValueError(
            f"WIREGUARD_MTU must be between {MIN_WIREGUARD_MTU} "
            f"and {MAX_WIREGUARD_MTU}"
        )
    return value


def resolve_wireguard_mtu(
    env_path: Path | None,
    *,
    environ: Mapping[str, str] | None = None,
    dotenv_raw: Mapping[str, str] | None = None,
) -> int | None:
    """Resolve optional WIREGUARD_MTU from process env or .env (None when unset)."""
    raw = lookup_setting(
        env_path, "WIREGUARD_MTU", environ=environ, dotenv_raw=dotenv_raw
    )
    if raw is None or not raw.strip():
        return None
    return parse_wireguard_mtu(raw)


def parse_dns_resolvers(raw: str) -> str:
    """Validate and canonicalize DNS_UPSTREAM_RESOLVERS (preset or allowlisted CSV)."""
    cleaned = raw.strip().lower()
    if not cleaned:
        raise ValueError("DNS_UPSTREAM_RESOLVERS must not be empty")
    if cleaned in DOT_RESOLVER_PRESETS:
        return DOT_RESOLVER_PRESETS[cleaned]
    parts = [" ".join(item.strip().split()) for item in cleaned.split(",")]
    if not parts or any(not item for item in parts):
        raise ValueError(
            "DNS_UPSTREAM_RESOLVERS must be a comma-separated list "
            "of allowlisted DoT providers"
        )
    deduped: list[str] = []
    for item in parts:
        if item not in ALLOWED_DOT_RESOLVERS:
            allowed_list = ", ".join(sorted(ALLOWED_DOT_RESOLVERS))
            raise ValueError(
                "DNS_UPSTREAM_RESOLVERS contains unsupported or disallowed "
                f"DoT provider '{item}' (allowed: {allowed_list})"
            )
        if item not in deduped:
            deduped.append(item)
    return ",".join(deduped)


def parse_dns_block_toggle(raw: str, name: str) -> str:
    """Validate an opt-in Gluetun DNS blocklist toggle ('on' or 'off')."""
    cleaned = raw.strip().lower()
    if cleaned in ("on", "off"):
        return cleaned
    raise ValueError(f"{name} must be 'on' or 'off'")


def resolve_dns_config(
    env_path: Path | None,
    *,
    environ: Mapping[str, str] | None = None,
    dotenv_raw: Mapping[str, str] | None = None,
) -> tuple[str, str, str]:
    """Resolve (dns_resolvers, block_ads, block_surveillance) strictly."""
    raw_map = (
        dotenv_raw
        if dotenv_raw is not None
        else load_dotenv_raw_optional(env_path)
    )
    raw_resolvers = lookup_setting(
        env_path, "DNS_UPSTREAM_RESOLVERS", environ=environ, dotenv_raw=raw_map
    )
    resolvers = (
        DEFAULT_DNS_UPSTREAM_RESOLVERS
        if raw_resolvers is None
        else parse_dns_resolvers(raw_resolvers)
    )
    raw_ads = lookup_setting(
        env_path, "DNS_BLOCK_ADS", environ=environ, dotenv_raw=raw_map
    )
    block_ads = (
        "off" if raw_ads is None else parse_dns_block_toggle(raw_ads, "DNS_BLOCK_ADS")
    )
    raw_surv = lookup_setting(
        env_path, "DNS_BLOCK_SURVEILLANCE", environ=environ, dotenv_raw=raw_map
    )
    block_surveillance = (
        "off"
        if raw_surv is None
        else parse_dns_block_toggle(raw_surv, "DNS_BLOCK_SURVEILLANCE")
    )
    return resolvers, block_ads, block_surveillance


def parse_proxy_port(raw: str) -> int:
    """Validate an unprivileged non-reserved TCP port for VPN_PROXY_PORT."""
    if not raw or not raw.isascii() or not raw.isdigit() or raw.startswith("0"):
        raise ValueError("VPN_PROXY_PORT must be an integer from 1024 to 65535")
    port = int(raw)
    if not 1024 <= port <= 65535:
        raise ValueError("VPN_PROXY_PORT must be an integer from 1024 to 65535")
    if port in RESERVED_INTERNAL_PORTS:
        raise ValueError(
            "VPN_PROXY_PORT must not use reserved internal ports "
            f"({RESERVED_INTERNAL_PORTS_TEXT})"
        )
    return port


def parse_socks5_port(raw: str) -> int:
    """Validate an unprivileged non-reserved TCP port for VPN_SOCKS5_PORT."""
    if not raw or not raw.isascii() or not raw.isdigit() or raw.startswith("0"):
        raise ValueError("VPN_SOCKS5_PORT must be an integer from 1024 to 65535")
    port = int(raw)
    if not 1024 <= port <= 65535:
        raise ValueError("VPN_SOCKS5_PORT must be an integer from 1024 to 65535")
    if port in RESERVED_INTERNAL_PORTS:
        raise ValueError(
            "VPN_SOCKS5_PORT must not use reserved internal ports "
            f"({RESERVED_INTERNAL_PORTS_TEXT})"
        )
    return port


def resolve_stack_topology(
    env_path: Path | None,
    *,
    environ: Mapping[str, str] | None = None,
    dotenv_raw: Mapping[str, str] | None = None,
) -> tuple[str, bool, int]:
    """Resolve (stack_profile, vpn_proxy_enabled, vpn_proxy_port) strictly."""
    raw_map = (
        dotenv_raw
        if dotenv_raw is not None
        else load_dotenv_raw_optional(env_path)
    )
    raw_profile = (
        lookup_setting(
            env_path, "STACK_PROFILE", environ=environ, dotenv_raw=raw_map
        )
        or "full"
    )
    if raw_profile not in STACK_PROFILES:
        raise ValueError("STACK_PROFILE must be 'full' or 'vpn-only'")

    raw_proxy = lookup_setting(
        env_path, "VPN_PROXY_ENABLED", environ=environ, dotenv_raw=raw_map
    )
    if raw_proxy is None:
        proxy_enabled = raw_profile == "vpn-only"
    elif raw_proxy in ("0", "1"):
        proxy_enabled = raw_proxy == "1"
    else:
        raise ValueError("VPN_PROXY_ENABLED must be 0 or 1")

    if raw_profile == "vpn-only" and not proxy_enabled:
        raise ValueError("STACK_PROFILE=vpn-only requires VPN_PROXY_ENABLED=1")

    raw_port = lookup_setting(
        env_path, "VPN_PROXY_PORT", environ=environ, dotenv_raw=raw_map
    )
    proxy_port = (
        DEFAULT_VPN_PROXY_PORT if raw_port is None else parse_proxy_port(raw_port)
    )
    return raw_profile, proxy_enabled, proxy_port


def resolve_socks5_config(
    env_path: Path | None,
    *,
    proxy_enabled: bool,
    proxy_port: int,
    environ: Mapping[str, str] | None = None,
    dotenv_raw: Mapping[str, str] | None = None,
) -> tuple[bool, int]:
    """Resolve (vpn_socks5_enabled, vpn_socks5_port) strictly."""
    raw_map = (
        dotenv_raw
        if dotenv_raw is not None
        else load_dotenv_raw_optional(env_path)
    )
    raw_socks5 = lookup_setting(
        env_path, "VPN_SOCKS5_ENABLED", environ=environ, dotenv_raw=raw_map
    )
    if raw_socks5 is None:
        socks5_enabled = False
    elif raw_socks5 in ("0", "1"):
        socks5_enabled = raw_socks5 == "1"
    else:
        raise ValueError("VPN_SOCKS5_ENABLED must be 0 or 1")

    if socks5_enabled and not proxy_enabled:
        raise ValueError("VPN_SOCKS5_ENABLED=1 requires VPN_PROXY_ENABLED=1")

    raw_port = lookup_setting(
        env_path, "VPN_SOCKS5_PORT", environ=environ, dotenv_raw=raw_map
    )
    socks5_port = (
        DEFAULT_VPN_SOCKS5_PORT if raw_port is None else parse_socks5_port(raw_port)
    )
    if socks5_enabled and socks5_port == proxy_port:
        raise ValueError(
            f"VPN_SOCKS5_PORT ({socks5_port}) must not collide with "
            f"VPN_PROXY_PORT ({proxy_port})"
        )
    return socks5_enabled, socks5_port


def resolve_watch_enabled(
    env_path: Path | None,
    *,
    profile: str = "full",
    environ: Mapping[str, str] | None = None,
    dotenv_raw: Mapping[str, str] | None = None,
) -> bool:
    """Return True when the opt-in /watch overlay should be active."""
    if profile != "full":
        return False
    raw = lookup_setting(
        env_path, "TORRENT_WATCH_PATH", environ=environ, dotenv_raw=dotenv_raw
    )
    return bool(raw and raw.strip())


def resolve_tracker_mode(
    env_path: Path | None,
    *,
    environ: Mapping[str, str] | None = None,
    dotenv_raw: Mapping[str, str] | None = None,
) -> str:
    """Resolve TRACKER_MODE ('public' or 'private'), defaulting to 'public'."""
    raw = lookup_setting(
        env_path, "TRACKER_MODE", environ=environ, dotenv_raw=dotenv_raw
    )
    mode = DEFAULT_TRACKER_MODE if raw is None else raw.strip()
    if mode not in TRACKER_MODES:
        raise ValueError("TRACKER_MODE must be 'public' or 'private'")
    return mode


def resolve_trackers_sync_enabled(
    env_path: Path | None,
    *,
    profile: str = "full",
    environ: Mapping[str, str] | None = None,
    dotenv_raw: Mapping[str, str] | None = None,
) -> bool:
    """Return True when the trackers-sync overlay should be active."""
    tracker_mode = resolve_tracker_mode(
        env_path, environ=environ, dotenv_raw=dotenv_raw
    )
    return profile == "full" and tracker_mode == "public"


def compose_file_paths(
    code_dir: Path,
    engine: str,
    *,
    profile: str,
    proxy_enabled: bool,
    watch_enabled: bool = False,
    trackers_sync_enabled: bool = True,
    mtu_enabled: bool = False,
    socks5_enabled: bool = False,
) -> list[str]:
    """Return the exact ordered Compose --file paths from service-atomic layers."""
    files = [
        f"{code_dir}/compose.yaml",
        f"{code_dir}/compose.{engine}.yaml",
    ]
    if profile == "full":
        files.extend(
            [
                f"{code_dir}/compose.qbittorrent.yaml",
                f"{code_dir}/compose.qbittorrent.{engine}.yaml",
            ]
        )
        if trackers_sync_enabled:
            files.extend(
                [
                    f"{code_dir}/compose.trackers.yaml",
                    f"{code_dir}/compose.trackers.{engine}.yaml",
                ]
            )
    if proxy_enabled:
        files.extend(
            [
                f"{code_dir}/compose.proxy.yaml",
                f"{code_dir}/compose.proxy.{engine}.yaml",
            ]
        )
        if socks5_enabled:
            files.append(f"{code_dir}/compose.socks5.yaml")
    if profile == "full" and watch_enabled:
        files.append(f"{code_dir}/compose.watch.yaml")
    if mtu_enabled:
        files.append(f"{code_dir}/compose.mtu.yaml")
    return files


def active_stack_services(
    *,
    profile: str,
    proxy_enabled: bool,
    trackers_sync_enabled: bool = True,
) -> tuple[str, ...]:
    """Return the ordered Compose service names active for the resolved topology."""
    if profile == "vpn-only":
        return ("gluetun", "vpn-proxy") if proxy_enabled else ("gluetun",)
    services: list[str] = ["gluetun", "qbittorrent"]
    if trackers_sync_enabled:
        services.append("trackers-sync")
    if proxy_enabled:
        services.append("vpn-proxy")
    return tuple(services)


def resolve_compose_files_for_env(
    code_dir: Path,
    engine: str,
    env_path: Path | None,
    *,
    environ: Mapping[str, str] | None = None,
) -> list[str]:
    """Parse .env once and return the ordered Compose --file list."""
    raw_map = load_dotenv_raw_optional(env_path)
    profile, proxy_enabled, proxy_port = resolve_stack_topology(
        env_path, environ=environ, dotenv_raw=raw_map
    )
    socks5_enabled, _ = resolve_socks5_config(
        env_path,
        proxy_enabled=proxy_enabled,
        proxy_port=proxy_port,
        environ=environ,
        dotenv_raw=raw_map,
    )
    watch_enabled = resolve_watch_enabled(
        env_path, profile=profile, environ=environ, dotenv_raw=raw_map
    )
    trackers_sync_enabled = resolve_trackers_sync_enabled(
        env_path, profile=profile, environ=environ, dotenv_raw=raw_map
    )
    mtu_enabled = (
        resolve_wireguard_mtu(env_path, environ=environ, dotenv_raw=raw_map)
        is not None
    )
    return compose_file_paths(
        code_dir,
        engine,
        profile=profile,
        proxy_enabled=proxy_enabled,
        watch_enabled=watch_enabled,
        trackers_sync_enabled=trackers_sync_enabled,
        mtu_enabled=mtu_enabled,
        socks5_enabled=socks5_enabled,
    )


def verify_docker_loopback_version(version_str: str) -> tuple[bool, str, int]:
    """Validate Docker Engine server version >= 28 for loopback-only publication.

    Returns (ok, error_message, exit_code).
    """
    match = _DOCKER_VERSION_RE.fullmatch(version_str.strip())
    if not match:
        return False, "could not determine the Docker server version", 2
    if int(match.group(1)) < 28:
        return (
            False,
            "Docker Engine 28.0.0 or newer is required for loopback-only publication",
            1,
        )
    return True, "", 0


def verify_pinned_docker_version(
    run_verified_engine: Callable[..., tuple[int, bytes]],
    engine: str,
    name: str,
    endpoint: str,
    *,
    timeout: float = 10.0,
) -> str | None:
    """Return an error string if a Docker Engine target is <28 or unreadable."""
    if engine != "docker":
        return None
    try:
        v_rc, v_raw = run_verified_engine(
            engine,
            name,
            endpoint,
            ["version", "--format", "{{.Server.Version}}"],
            timeout=timeout,
            byte_limit=16384,
        )
    except Exception as exc:
        return str(exc)
    if v_rc != 0:
        return "could not determine the Docker server version"
    ver_txt = v_raw.decode("utf-8", errors="replace").strip()
    ok, err_msg, _ = verify_docker_loopback_version(ver_txt)
    return None if ok else err_msg


def build_compose_invocation(
    *,
    provider: str,
    engine: str,
    name: str,
    expected_endpoint: str,
    code_dir: Path,
    state_dir: Path,
    assets_dir: str,
    env_file: str,
    arguments: Sequence[str],
    base_env: dict[str, str],
    compose_scrub_vars: Sequence[str],
    environ: Mapping[str, str] | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Build exact Compose argv and clean env from one authoritative implementation."""
    env_path = Path(env_file) if env_file and env_file != "/dev/null" else None
    file_args: list[str] = []
    for compose_file in resolve_compose_files_for_env(
        code_dir, engine, env_path, environ=environ
    ):
        file_args.extend(["--file", compose_file])

    base_args = [
        "--project-name",
        PROJECT_NAME,
        "--project-directory",
        str(state_dir),
        *file_args,
        "--env-file",
        env_file,
        *arguments,
    ]
    if provider == "podman":
        command = ["podman", "--connection", name, "compose", *base_args]
    elif provider == "plugin":
        command = ["docker", "--context", name, "compose", *base_args]
    elif provider == "standalone":
        command = ["docker-compose", *base_args]
    else:
        raise ValueError("unsupported Compose provider")

    env = dict(base_env)
    for var in compose_scrub_vars:
        env.pop(var, None)
    env["COMPOSE_PROJECT_NAME"] = PROJECT_NAME
    env["COMPOSE_IGNORE_ORPHANS"] = "false"
    env["COMPOSE_REMOVE_ORPHANS"] = "false"
    env["STACK_ASSETS_DIR"] = assets_dir
    env["STACK_STATE_DIR"] = str(state_dir)
    if engine == "docker":
        env["DOCKER_CONTEXT"] = name
        env["DOCKER_HOST"] = expected_endpoint
        env["DOCKER_TLS_VERIFY"] = ""
        env["DOCKER_CERT_PATH"] = ""
    else:
        env["CONTAINER_CONNECTION"] = name
        env["DOCKER_CONTEXT"] = ""
        env["DOCKER_TLS_VERIFY"] = ""
        env["DOCKER_CERT_PATH"] = ""
    return command, env


def summarize_batched_inspect(raw_json: str) -> dict[str, dict[str, Any]]:
    """Parse one batched `docker/podman inspect <ids...>` JSON array into a map.

    Keyed by both full ID and 12-char prefix so callers with either form can
    read Running, Health, RestartCount, StartedAt, Ports, and Labels in O(1).
    """
    parsed = json.loads(raw_json)
    if isinstance(parsed, dict):
        items = [parsed]
    elif isinstance(parsed, list):
        items = [item for item in parsed if isinstance(item, dict)]
    else:
        raise TypeError("invalid container inspect JSON")

    by_id: dict[str, dict[str, Any]] = {}
    for item in items:
        cid = str(item.get("Id") or "")
        raw_state = item.get("State")
        state: dict[str, Any] = raw_state if isinstance(raw_state, dict) else {}
        raw_health = state.get("Health")
        health: dict[str, Any] = raw_health if isinstance(raw_health, dict) else {}
        raw_net = item.get("NetworkSettings")
        net_settings: dict[str, Any] = raw_net if isinstance(raw_net, dict) else {}
        raw_ports = net_settings.get("Ports")
        ports_map: dict[str, Any] = raw_ports if isinstance(raw_ports, dict) else {}
        port_lines: list[str] = []
        for container_port in sorted(ports_map):
            bindings = ports_map[container_port]
            if not isinstance(bindings, list):
                continue
            for entry in bindings:
                if not isinstance(entry, dict):
                    continue
                host_ip = str(entry.get("HostIp") or "")
                host_port = str(entry.get("HostPort") or "")
                if host_port:
                    port_lines.append(
                        f"{container_port} -> {host_ip}:{host_port}"
                        if host_ip
                        else f"{container_port} -> {host_port}"
                    )
        raw_networks = net_settings.get("Networks")
        networks_map: dict[str, Any] = (
            raw_networks if isinstance(raw_networks, dict) else {}
        )
        network_lines: list[str] = []
        for net_name in sorted(networks_map):
            net_info = networks_map[net_name]
            net_id = (
                str(net_info.get("NetworkID") or "")
                if isinstance(net_info, dict)
                else ""
            )
            network_lines.append(f"{net_name}={net_id}" if net_id else net_name)
        raw_config = item.get("Config")
        labels = raw_config.get("Labels") if isinstance(raw_config, dict) else None
        entry_summary = {
            "id": cid,
            "running": bool(state.get("Running", False)),
            "status": str(state.get("Status") or ""),
            "health": str(health.get("Status") or "none"),
            "restart_count": int(item.get("RestartCount") or 0),
            "started_at": str(state.get("StartedAt") or ""),
            "ports": port_lines,
            "networks": network_lines,
            "labels": labels if isinstance(labels, dict) else {},
        }
        if cid:
            by_id[cid] = entry_summary
            if len(cid) >= 12:
                by_id[cid[:12]] = entry_summary
    return by_id


def verb_compose_files(raw: list[str]) -> int:
    """`compose-files CODE_DIR ENGINE ENV_FILE`: print the Compose files."""
    code_arg, engine_arg, env_arg = expect_args("compose-files", raw, 3)
    env_path = Path(env_arg) if env_arg and env_arg != "/dev/null" else None
    for path_str in resolve_compose_files_for_env(
        Path(code_arg), engine_arg, env_path
    ):
        print(path_str)
    return 0


def verb_docker_loopback_version(raw: list[str]) -> int:
    """`docker-loopback-version VERSION`: fail below Docker Engine 28."""
    (version_arg,) = expect_args("docker-loopback-version", raw, 1)
    ok, err_msg, err_rc = verify_docker_loopback_version(version_arg)
    if not ok:
        return fail(err_msg, err_rc)
    return 0


def verb_stack_topology(raw: list[str]) -> int:
    """`stack-topology ENV_FILE`: print the topology lines for ENV_FILE."""
    (env_arg,) = expect_args("stack-topology", raw, 1)
    env_path = Path(env_arg) if env_arg and env_arg != "/dev/null" else None
    raw_map = load_dotenv_raw_optional(env_path)
    profile, proxy_enabled, proxy_port = resolve_stack_topology(
        env_path, dotenv_raw=raw_map
    )
    socks5_enabled, socks5_port = resolve_socks5_config(
        env_path,
        proxy_enabled=proxy_enabled,
        proxy_port=proxy_port,
        dotenv_raw=raw_map,
    )
    watch_enabled = resolve_watch_enabled(
        env_path, profile=profile, dotenv_raw=raw_map
    )
    tracker_mode = resolve_tracker_mode(env_path, dotenv_raw=raw_map)
    trackers_sync_enabled = profile == "full" and tracker_mode == "public"
    wireguard_mtu = resolve_wireguard_mtu(env_path, dotenv_raw=raw_map)
    print(profile)
    print("1" if proxy_enabled else "0")
    print(proxy_port)
    services = active_stack_services(
        profile=profile,
        proxy_enabled=proxy_enabled,
        trackers_sync_enabled=trackers_sync_enabled,
    )
    print(" ".join(services))
    print("1" if watch_enabled else "0")
    print(tracker_mode)
    print("1" if trackers_sync_enabled else "0")
    print("1" if wireguard_mtu is not None else "0")
    print("" if wireguard_mtu is None else wireguard_mtu)
    print("1" if socks5_enabled else "0")
    print(socks5_port)
    return 0


def verb_stack_dns_config(raw: list[str]) -> int:
    """`stack-dns-config ENV_FILE`: print resolvers and block toggles."""
    (env_arg,) = expect_args("stack-dns-config", raw, 1)
    env_path = Path(env_arg) if env_arg and env_arg != "/dev/null" else None
    dns_resolvers, block_ads, block_surveillance = resolve_dns_config(env_path)
    print(dns_resolvers)
    print(block_ads)
    print(block_surveillance)
    return 0
