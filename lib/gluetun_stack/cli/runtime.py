"""`gluetun-stack runtime`: list and select container runtimes."""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack.cli.engine import (
    assert_monitor_and_checker_inactive,
    probe_engine_running_containers,
)
from gluetun_stack.compose import verify_docker_loopback_version
from gluetun_stack.constants import SCHEMA_VERSION
from gluetun_stack.errors import CommandTimeout, UsageError
from gluetun_stack.lifecycle import acquire_lifecycle_flock, lifecycle_guard
from gluetun_stack.process import clean_routing_env, run_bounded
from gluetun_stack.runtime import (
    cmd_compose_ready,
    resolve_live_endpoint,
    runtime_load,
    runtime_record,
    runtime_save,
)

if TYPE_CHECKING:
    from typing import Any


def discover_local_runtimes(state_dir: Path) -> dict[str, Any]:
    """Local Docker contexts and Podman connections with their live status.

    running means the engine answered as Linux (Docker) or rootless (Podman);
    probing never changes the saved runtime.
    """
    saved = (
        runtime_load(state_dir / ".runtime.json")
        if state_dir.is_dir()
        else None
    )
    clean_env = clean_routing_env()
    seen: set[tuple[str, str]] = set()
    candidates: list[tuple[str, str, str, bool, str]] = []

    def _queue_candidate(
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
        candidates.append((engine, name, label, installed, endpoint))

    def _probe_candidate(
        spec: tuple[str, str, str, bool, str],
    ) -> dict[str, Any]:
        engine, name, label, installed, endpoint = spec
        resolved_ep = endpoint
        if installed and not resolved_ep:
            st, ep, _ = resolve_live_endpoint(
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
                rc, info_raw = run_bounded(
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
            except (OSError, ValueError, CommandTimeout):
                running = False
        return {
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

    docker_bin = shutil.which("docker")
    docker_app = Path("/Applications/Docker.app").exists()
    if docker_bin:
        try:
            rc, raw = run_bounded(
                ["docker", "context", "ls", "--format", "json"],
                5.0,
                262144,
                env=clean_env,
            )
        except (OSError, ValueError, CommandTimeout):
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
                        ep = runtime_record("docker", cname, ep)["endpoint"]
                    except ValueError:
                        continue
                if cname == "desktop-linux":
                    label = "Docker Desktop"
                elif cname == "colima":
                    label = "Colima (Docker)"
                elif cname == "orbstack":
                    label = "OrbStack (not tested)"
                else:
                    label = f"Docker ({cname})"
                _queue_candidate("docker", cname, label, installed=True, endpoint=ep)
        if docker_app and ("docker", "desktop-linux") not in seen:
            _queue_candidate(
                "docker", "desktop-linux", "Docker Desktop", installed=True
            )
        if shutil.which("colima") and ("docker", "colima") not in seen:
            _queue_candidate("docker", "colima", "Colima (Docker)", installed=True)
    elif docker_app:
        _queue_candidate("docker", "desktop-linux", "Docker Desktop", installed=True)

    if shutil.which("podman"):
        try:
            rc, raw = run_bounded(
                ["podman", "system", "connection", "list", "--format", "json"],
                5.0,
                262144,
                env=clean_env,
            )
        except (OSError, ValueError, CommandTimeout):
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
                                ep = runtime_record("podman", cname, uri)[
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
                        _queue_candidate(
                            "podman", cname, label, installed=True, endpoint=ep
                        )
        if ("podman", "podman-machine-default") not in seen:
            _queue_candidate(
                "podman", "podman-machine-default", "Rootless Podman", installed=True
            )

    if len(candidates) <= 1:
        entries = [_probe_candidate(spec) for spec in candidates]
    else:
        max_workers = min(8, len(candidates))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            entries = list(pool.map(_probe_candidate, candidates))

    return {
        "schema_version": SCHEMA_VERSION,
        "saved": saved,
        "runtimes": entries,
    }


def manage_runtime(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    """`gluetun-stack runtime list|select`: show or pin the container runtime.

    select holds lifecycle.guard, needs rootless Podman or Docker 28+ and Compose
    2.20.2+, and refuses while the previous runtime has project containers.
    """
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
            raise UsageError(f"unexpected arguments for runtime list: {' '.join(rest)}")
        payload = discover_local_runtimes(state_dir)
        if as_json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            for rt in payload["runtimes"]:
                mark = "*" if rt["saved"] else " "
                st = "running" if rt["running"] else "stopped"
                print(f"{mark} {rt['label']} ({rt['engine']}: {rt['name']}) [{st}]")
        return 0

    if subcmd != "select":
        raise UsageError(f"unknown runtime subcommand: {subcmd}")

    engine = ""
    context = ""
    connection = ""
    idx = 0
    while idx < len(rest):
        item = rest[idx]
        if item in ("--runtime", "--context", "--connection"):
            idx += 1
            if idx >= len(rest):
                raise UsageError(f"{item} requires a value")
            val = rest[idx]
            if item == "--runtime":
                engine = val
            elif item == "--context":
                context = val
            else:
                connection = val
            idx += 1
            continue
        raise UsageError(f"unknown runtime select option: {item}")

    if engine == "docker":
        if not context or connection:
            raise UsageError("Docker requires --context NAME and forbids --connection")
        name = context
    elif engine == "podman":
        if context:
            raise ValueError("Podman forbids --context")
        name = connection or "podman-machine-default"
    else:
        raise ValueError("--runtime must be docker or podman")

    state_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    guard = lifecycle_guard(state_dir, create=True)
    try:
        acquire_lifecycle_flock(guard)
        try:
            assert_monitor_and_checker_inactive(code_dir, state_dir)
            previous = runtime_load(state_dir / ".runtime.json")
            status, endpoint, _ = resolve_live_endpoint(
                engine, name, stderr=subprocess.DEVNULL
            )
            if status != 0:
                raise ValueError(f"could not resolve {engine} target {name}")
            selected = runtime_record(engine, name, endpoint)
            if (
                previous is None
                and (engine, name) != ("podman", "podman-machine-default")
                and shutil.which("podman")
            ):
                leg_st, leg_ep, _ = resolve_live_endpoint(
                    "podman", "podman-machine-default", stderr=subprocess.DEVNULL
                )
                if leg_st == 0 and leg_ep:
                    clean_leg = clean_routing_env()
                    with suppress(OSError, ValueError, CommandTimeout):
                        leg_rc, leg_raw = run_bounded(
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
                            previous = runtime_record(
                                "podman", "podman-machine-default", leg_ep
                            )
            if previous is not None and previous != selected:
                prev_avail, prev_containers = probe_engine_running_containers(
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
            clean_env = clean_routing_env()
            if engine == "podman":
                rc, raw = run_bounded(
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
                rc, raw = run_bounded(
                    ["docker", "--context", name, "info", "--format", "{{.OSType}}"],
                    10.0,
                    65536,
                    env=clean_env,
                )
                if rc != 0 or raw.decode("utf-8", errors="replace").strip() != "linux":
                    raise ValueError(
                        "selected Docker context must run Linux containers"
                    )
                vrc, vraw = run_bounded(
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
                ver_ok, ver_err, _ = verify_docker_loopback_version(ver_txt)
                if vrc != 0 or not ver_ok:
                    raise ValueError(
                        ver_err
                        or "Docker Engine 28.0.0 or newer is required for "
                        "loopback-only publication"
                    )
            prev_home = os.environ.get("GLUETUN_STACK_HOME")
            os.environ["GLUETUN_STACK_HOME"] = str(state_dir)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    compose_rc = cmd_compose_ready(engine, name, endpoint)
            finally:
                if prev_home is None:
                    os.environ.pop("GLUETUN_STACK_HOME", None)
                else:
                    os.environ["GLUETUN_STACK_HOME"] = prev_home
            if compose_rc != 0:
                raise ValueError("a supported Compose provider (2.20.2+) is required")
            runtime_save(state_dir / ".runtime.json", selected)
        finally:
            fcntl.flock(guard, fcntl.LOCK_UN)
    finally:
        os.close(guard)

    if as_json:
        print(
            json.dumps(
                {"schema_version": SCHEMA_VERSION, **selected},
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(f"PASS: selected runtime {engine} ({name})")
    return 0
