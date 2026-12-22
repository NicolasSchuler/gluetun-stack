"""Verified engine and Compose captures used by CLI commands."""

from __future__ import annotations

import json
from contextlib import suppress
from typing import TYPE_CHECKING

from gluetun_stack import monitor_state
from gluetun_stack.compose_checks import oneoff_label, parse_compose_rows
from gluetun_stack.errors import CommandTimeout
from gluetun_stack.monitor_state import probe_monitor_live
from gluetun_stack.process import clean_routing_env, run_bounded
from gluetun_stack.runtime import (
    EngineAccess,
    prepare_compose_invocation,
    resolve_compose_ready_tuple,
    resolve_live_endpoint,
    runtime_load,
    verified_engine_command,
    verify_live_endpoint,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path
    from typing import Any


def probe_engine_running_containers(
    engine: str,
    name: str,
    *,
    expected_endpoint: str | None = None,
    include_all: bool = False,
    fail_on_error: bool = False,
) -> tuple[bool, list[str]]:
    """Return (target usable, sorted gluetun-stack container IDs) for a runtime.

    The target must pass the Linux/rootless preflight and match expected_endpoint;
    fail_on_error raises ValueError instead of returning (False, []).
    """
    status, endpoint, _ = resolve_live_endpoint(engine, name)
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
    clean_env = clean_routing_env()
    cmd = (
        ["docker", "--context", name]
        if engine == "docker"
        else ["podman", "--connection", name]
    )
    info_fmt = "{{.OSType}}" if engine == "docker" else "{{.Host.Security.Rootless}}"
    expected_info = "linux" if engine == "docker" else "true"
    try:
        rc, info_raw = run_bounded(
            [*cmd, "info", "--format", info_fmt], 5.0, 65536, env=clean_env
        )
    except (OSError, ValueError, CommandTimeout) as exc:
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
            ps_rc, raw = run_bounded(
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
        except (OSError, ValueError, CommandTimeout) as exc:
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


def assert_monitor_and_checker_inactive(code_dir: Path, state_dir: Path) -> None:
    """Raise ValueError if a monitor or checker is live or its lock state is unclear."""
    _ = code_dir
    monitor_state.assert_monitor_and_checker_inactive(state_dir)


def ensure_qbt_not_running(
    state_dir: Path, *, code_dir: Path | None = None
) -> None:
    """Raise ValueError unless the stack is stopped; guards stop-only changes.

    A changed or removed target is refused; an unreachable runtime counts as
    stopped, a reachable or slow one must show no running project containers.
    """
    mon_live, _, _ = probe_monitor_live(state_dir)
    if mon_live:
        raise ValueError(
            "cannot modify this setting while the stack monitor is running; "
            "stop the stack first"
        )
    if code_dir is not None:
        assert_monitor_and_checker_inactive(code_dir, state_dir)
    record = runtime_load(state_dir / ".runtime.json")
    if record is None:
        return
    status, live_endpoint, _ = resolve_live_endpoint(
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
    clean_env = clean_routing_env()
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
        info_rc, _ = run_bounded(
            [*cmd, "info", "--format", info_fmt], 5.0, 65536, env=clean_env
        )
    except CommandTimeout as exc:
        raise ValueError(
            f"container runtime timed out while checking running containers: {exc}"
        ) from None
    except (OSError, ValueError):
        return
    if info_rc != 0:
        return
    available, containers = probe_engine_running_containers(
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


def pinned_engine_cmd(state_dir: Path) -> tuple[list[str], dict[str, str]] | None:
    """Engine argv prefix and routing-free env for the saved target.

    None when no valid record exists or the target no longer resolves to it.
    """
    runtime_path = state_dir / ".runtime.json"
    if not runtime_path.is_file():
        return None
    try:
        record = runtime_load(runtime_path)
    except (OSError, ValueError):
        return None
    if record is None:
        return None
    engine = record["engine"]
    name = record["name"]
    expected = record.get("endpoint")
    status, endpoint, _ = resolve_live_endpoint(engine, name)
    if status != 0 or (expected and endpoint != expected):
        return None
    cmd = (
        ["docker", "--context", name]
        if engine == "docker"
        else ["podman", "--connection", name]
    )
    return cmd, clean_routing_env()


def find_service_container_id(
    cmd: list[str],
    clean_env: dict[str, str],
    service: str,
    *,
    include_all: bool = False,
) -> str:
    """First container ID of a project service by Compose labels; empty if none.

    Lookup errors are treated as no container.
    """
    ps_flags = ["ps", "-a"] if include_all else ["ps"]
    for prefix in ("com.docker.compose", "io.podman.compose"):
        try:
            rc, raw = run_bounded(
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
        except (OSError, ValueError, CommandTimeout):
            continue
        if rc == 0:
            for line in raw.decode("utf-8", errors="replace").splitlines():
                cid = line.strip()
                if cid:
                    return cid
    return ""


def read_proxy_telemetry(state_dir: Path) -> dict[str, Any] | None:
    """Read aggregate zero-URL counters from vpn-proxy's stats file."""
    pinned = pinned_engine_cmd(state_dir)
    if pinned is None:
        return None
    cmd, clean_env = pinned
    proxy_id = find_service_container_id(cmd, clean_env, "vpn-proxy")
    if not proxy_id:
        return None
    try:
        rc, raw = run_bounded(
            [*cmd, "exec", proxy_id, "cat", "/tmp/proxy-stats.json"],  # noqa: S108
            2.0,
            16384,
            env=clean_env,
        )
    except (OSError, ValueError, CommandTimeout):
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


def extract_image_digest(
    repo_digests: Any, image_ref: str | None = None
) -> str | None:
    """Return the registry digest of an image, preferring its own repository."""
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


def run_verified_engine_capture(
    engine: str,
    name: str,
    endpoint: str,
    arguments: list[str],
    *,
    timeout: float = 10.0,
    byte_limit: int = 65536,
    access: EngineAccess | None = None,
) -> tuple[int, bytes]:
    """Verify the pinned endpoint before running a bounded engine command.

    Any verification failure, including a repointed target, returns 2.
    """
    access = EngineAccess() if access is None else access
    status, command = verified_engine_command(
        engine, name, endpoint, arguments, access=access
    )
    if status != 0:
        return 2, b""
    return access.run(command, timeout, byte_limit, env=access.clean_env())


def _resolve_compose_ready(
    engine: str, name: str, endpoint: str, env_file: Path
) -> tuple[str, bool, str]:
    """Resolve (provider, supports_no_trunc, podman_machine) in-process."""
    resolved = resolve_compose_ready_tuple(engine, name, endpoint, env_file)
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
    access: EngineAccess | None = None,
) -> tuple[int, bytes]:
    """Run a pinned Compose command through the shared verified Compose path.

    Stack settings that pick the overlays are read from .env alone; the shell's
    Compose calls also honour exported overrides.
    """
    access = EngineAccess() if access is None else access
    env_file = state_dir / ".env"
    if not env_file.is_file() or env_file.is_symlink():
        return 1, b""
    engine = runtime_record["engine"]
    name = runtime_record["name"]
    endpoint = runtime_record["endpoint"]
    if verify_live_endpoint(engine, name, endpoint, access=access) != 0:
        return 2, b""
    try:
        provider, _, podman_machine = _resolve_compose_ready(
            engine, name, endpoint, env_file
        )
    except (OSError, ValueError, CommandTimeout):
        return 2, b""
    effective_assets = (
        "." if code_dir.resolve() == state_dir.resolve() else str(state_dir / "assets")
    )
    try:
        prepared = prepare_compose_invocation(
            provider=provider,
            engine=engine,
            name=name,
            expected_endpoint=endpoint,
            podman_machine=podman_machine,
            code_dir=code_dir,
            state_dir=state_dir,
            assets_dir=effective_assets,
            env_file=str(env_file),
            arguments=arguments,
            topology_environ={},
            access=access,
        )
    except ValueError:
        return 2, b""
    if prepared is None:
        return 2, b""
    command, env = prepared
    return access.run(command, timeout, byte_limit, env=env)


def inspect_image_state(
    engine: str,
    name: str,
    endpoint: str,
    image_ref: str,
    *,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Image presence, ID, and repo digest via the verified endpoint.

    Any failure, including an unverified endpoint, reports the image as absent.
    """
    try:
        rc, raw = run_verified_engine_capture(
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
    except (OSError, ValueError, CommandTimeout):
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
        "digest": extract_image_digest(repo_digests, image_ref),
    }


def inspect_image_id_digest(
    engine: str,
    name: str,
    endpoint: str,
    image_id: str,
    image_ref: str,
    *,
    timeout: float = 10.0,
) -> str | None:
    """Repo digest of image_id for image_ref's repository; None if unverifiable."""
    try:
        rc, raw = run_verified_engine_capture(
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
    except (OSError, ValueError, CommandTimeout):
        return None
    if rc != 0:
        return None
    with suppress(ValueError):
        return extract_image_digest(
            json.loads(raw.decode("utf-8", errors="replace").strip()), image_ref
        )
    return None


def read_engine_version_summary(
    engine: str, name: str, endpoint: str
) -> dict[str, str | None]:
    """Client and server engine versions; None fields if unverified or unparsable."""
    try:
        rc, raw = run_verified_engine_capture(
            engine,
            name,
            endpoint,
            ["version", "--format", "json"],
            timeout=5.0,
            byte_limit=65536,
        )
    except (OSError, ValueError, CommandTimeout):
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


def read_compose_version_summary(
    engine: str, name: str, endpoint: str, state_dir: Path
) -> dict[str, str | None]:
    """Compose provider and version for the pinned target; None when unknown."""
    try:
        provider, _, _ = _resolve_compose_ready(
            engine, name, endpoint, state_dir / ".env"
        )
    except (OSError, ValueError, CommandTimeout):
        return {"provider": None, "version": None}
    clean_env = clean_routing_env()
    if provider == "podman":
        cmd = ["podman", "--connection", name, "compose", "version", "--short"]
    elif provider == "plugin":
        cmd = ["docker", "--context", name, "compose", "version", "--short"]
    elif provider == "standalone":
        cmd = ["docker-compose", "version", "--short"]
    else:
        return {"provider": provider, "version": None}
    try:
        rc, raw = run_bounded(cmd, 5.0, 16384, env=clean_env)
    except (OSError, ValueError, CommandTimeout):
        return {"provider": provider, "version": None}
    if rc != 0:
        return {"provider": provider, "version": None}
    return {
        "provider": provider,
        "version": raw.decode("utf-8", errors="replace").strip() or None,
    }


def compose_config_json(
    code_dir: Path,
    state_dir: Path,
    runtime_record: dict[str, str],
    *,
    timeout: float = 15.0,
) -> dict[str, Any] | None:
    """Rendered Compose config from the pinned runtime; None on any failure."""
    try:
        rc, raw = _run_verified_compose_capture(
            code_dir,
            state_dir,
            runtime_record,
            ["config", "--format", "json"],
            timeout=timeout,
            byte_limit=512 * 1024,
        )
    except (OSError, ValueError, CommandTimeout):
        return None
    if rc != 0:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def summarize_compose_config(
    compose_cfg: dict[str, Any],
    *,
    profile: str,
    proxy_enabled: bool,
    active_services: Sequence[str],
) -> dict[str, Any]:
    """Reduce a Compose config to the security-relevant fields of active services.

    Keeps image, restart, read-only, capabilities, published ports, mount targets,
    and network membership, plus each network's internal flag.
    """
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


def collect_container_inventory(
    code_dir: Path,
    state_dir: Path,
    runtime_record: dict[str, str],
    active_services: Sequence[str],
) -> list[dict[str, Any]]:
    """State, health, exit code, and image of each project service container.

    Skips one-off containers; returns [] when Compose cannot be queried, and
    inspect details stay unset if the follow-up inspect fails.
    """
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
    except (OSError, ValueError, CommandTimeout):
        return []
    try:
        rows = parse_compose_rows(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return []
    out: list[dict[str, Any]] = []
    cid_order: list[str] = []
    entries_by_cid: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        if oneoff_label(row) is True:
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
        # Read full JSON instead of a Go `--format` template: Docker executes
        # templates over a map with `missingkey=error` (so `.State.Health`
        # aborts on containers without a healthcheck like qbittorrent and
        # trackers-sync), whereas Podman executes over a Go struct that rejects
        # map `index` lookups.
        try:
            rc, insp_raw = run_verified_engine_capture(
                engine,
                name,
                endpoint,
                ["inspect", *cid_order],
                timeout=8.0,
                byte_limit=1048576,
            )
            if rc == 0:
                parsed = json.loads(insp_raw.decode("utf-8", errors="replace"))
                items: list[dict[str, Any]] = (
                    [parsed]
                    if isinstance(parsed, dict)
                    else (
                        [item for item in parsed if isinstance(item, dict)]
                        if isinstance(parsed, list)
                        else []
                    )
                )
                for idx_item, item in enumerate(items):
                    row_cid = str(item.get("Id") or "").strip()
                    target_entry = (
                        entries_by_cid.get(row_cid)
                        or (entries_by_cid.get(row_cid[:12]) if row_cid else None)
                        or (out[idx_item] if idx_item < len(out) else None)
                    )
                    if target_entry is None:
                        continue
                    raw_state = item.get("State")
                    state: dict[str, Any] = (
                        raw_state if isinstance(raw_state, dict) else {}
                    )
                    status_val = state.get("Status")
                    if isinstance(status_val, str) and status_val:
                        target_entry["status"] = status_val
                    target_entry["running"] = bool(state.get("Running", False))
                    exit_code = state.get("ExitCode")
                    if isinstance(exit_code, int) and not isinstance(exit_code, bool):
                        target_entry["exit_code"] = exit_code
                    restart_count = item.get("RestartCount")
                    if isinstance(restart_count, int) and not isinstance(
                        restart_count, bool
                    ):
                        target_entry["restart_count"] = restart_count
                    image_id = item.get("Image")
                    if isinstance(image_id, str) and image_id:
                        target_entry["image_id"] = image_id
                    raw_health = state.get("Health")
                    if isinstance(raw_health, dict):
                        health_status = raw_health.get("Status")
                        if isinstance(health_status, str) and health_status.strip():
                            target_entry["health"] = health_status.strip()
        except (OSError, ValueError, CommandTimeout):
            pass
    return out


def tag_image_rollback(
    engine: str,
    name: str,
    endpoint: str,
    source_id: str,
    target_ref: str,
) -> bool:
    """Tag source_id as target_ref on the verified endpoint; True only on success."""
    try:
        rc, _ = run_verified_engine_capture(
            engine,
            name,
            endpoint,
            ["tag", source_id, target_ref],
            timeout=15.0,
            byte_limit=65536,
        )
    except (OSError, ValueError, CommandTimeout):
        return False
    return rc == 0
