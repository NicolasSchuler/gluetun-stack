"""Waking a stopped Colima, Docker Desktop or Podman VM."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

from gluetun_stack.errors import CommandTimeout
from gluetun_stack.process import clean_routing_env, run_bounded
from gluetun_stack.runtime import (
    RUNTIME_NAME,
    endpoint_changed,
    podman_machine_name,
    resolve_live_endpoint,
    runtime_error,
    runtime_load,
    verify_live_endpoint,
    verify_podman_machine_rootless,
)
from gluetun_stack.verb_args import expect_args, fail

if TYPE_CHECKING:
    from typing import Any


def _colima_profile_for_context(name: str) -> str | None:
    if name == "colima":
        return "default"
    if name.startswith("colima-"):
        profile = name[len("colima-") :]
        if profile and RUNTIME_NAME.fullmatch(profile) is not None:
            return profile
    return None


def _parse_colima_profiles(raw_text: str) -> list[dict[str, Any]]:
    stripped = raw_text.strip()
    if not stripped:
        return []
    try:
        if stripped.startswith("["):
            parsed = json.loads(stripped)
        else:
            parsed = [
                json.loads(line) for line in stripped.splitlines() if line.strip()
            ]
    except ValueError:
        raise ValueError("invalid Colima profile metadata") from None
    if not isinstance(parsed, list) or any(
        not isinstance(row, dict) for row in parsed
    ):
        raise ValueError("invalid Colima profile metadata")
    return parsed


def _cmd_runtime_wake_vm(
    engine: str,
    name: str,
    expected_endpoint: str,
    timeout_seconds: float,
) -> int:
    import math
    import shutil
    import subprocess
    import time

    if engine not in ("docker", "podman"):
        return runtime_error("runtime must be podman or docker")
    if RUNTIME_NAME.fullmatch(name) is None:
        return runtime_error("invalid runtime target name")
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        return runtime_error("VM_START_TIMEOUT_SECONDS must be a positive integer")

    colima_profile = _colima_profile_for_context(name) if engine == "docker" else None
    if colima_profile is not None:
        # `colima stop` removes its Docker context metadata file while stopped;
        # allow waking an existing profile as long as no drifted context exists.
        ep_status, ep_current, _ = resolve_live_endpoint(
            engine, name, stderr=subprocess.DEVNULL
        )
        if ep_status == 0 and ep_current != expected_endpoint:
            return endpoint_changed()
    else:
        verify_status = verify_live_endpoint(engine, name, expected_endpoint)
        if verify_status != 0:
            return verify_status

    deadline = time.monotonic() + timeout_seconds
    clean_env = clean_routing_env()
    podman_machine = ""

    def _remaining() -> float:
        return max(0.0, deadline - time.monotonic())

    if engine == "docker":
        if colima_profile is not None:
            if not shutil.which("colima"):
                return runtime_error("colima CLI is not installed or not on PATH")
            remaining = _remaining()
            if remaining <= 0:
                return runtime_error(
                    f"timed out after {int(timeout_seconds)}s waiting for "
                    f"docker runtime {name} to become ready"
                )
            try:
                status, raw = run_bounded(
                    ["colima", "list", "--json"],
                    min(10.0, remaining),
                    262144,
                    env=clean_env,
                )
            except CommandTimeout as exc:
                return fail(str(exc), 2)
            except (OSError, ValueError) as exc:
                return runtime_error(f"could not list Colima profiles: {exc}")
            if status != 0:
                return runtime_error("could not list Colima profiles")
            try:
                profiles = _parse_colima_profiles(
                    raw.decode("utf-8", errors="replace")
                )
            except ValueError as exc:
                return runtime_error(str(exc))
            matches = [row for row in profiles if row.get("name") == colima_profile]
            if len(matches) != 1:
                return runtime_error(
                    f"Colima profile '{colima_profile}' does not exist; "
                    "create it manually before using AUTO_START_VM"
                )
            runtime_val = matches[0].get("runtime")
            if (
                isinstance(runtime_val, str)
                and runtime_val
                and runtime_val != "docker"
            ):
                return runtime_error(
                    f"Colima profile '{colima_profile}' does not use the docker runtime"
                )
            start_cmd = (
                ["colima", "start", "--activate=false"]
                if colima_profile == "default"
                else [
                    "colima",
                    "start",
                    "--profile",
                    colima_profile,
                    "--activate=false",
                ]
            )
            remaining = _remaining()
            if remaining <= 0:
                return runtime_error(
                    f"timed out after {int(timeout_seconds)}s waiting for "
                    f"docker runtime {name} to become ready"
                )
            try:
                start_rc, _ = run_bounded(
                    start_cmd, remaining, 262144, env=clean_env
                )
            except CommandTimeout as exc:
                return fail(str(exc), 2)
            except (OSError, ValueError) as exc:
                return runtime_error(
                    f"could not start Colima profile '{colima_profile}': {exc}"
                )
            if start_rc != 0:
                return runtime_error(
                    f"could not start Colima profile '{colima_profile}'"
                )
        elif name == "desktop-linux":
            remaining = _remaining()
            if remaining <= 0:
                return runtime_error(
                    f"timed out after {int(timeout_seconds)}s waiting for "
                    f"docker runtime {name} to become ready"
                )
            try:
                open_rc, _ = run_bounded(
                    ["open", "-g", "-a", "/Applications/Docker.app"],
                    min(15.0, remaining),
                    65536,
                    env=clean_env,
                )
            except (CommandTimeout, OSError, ValueError):
                return runtime_error(
                    "could not launch Docker Desktop (/Applications/Docker.app)"
                )
            if open_rc != 0:
                return runtime_error(
                    "could not launch Docker Desktop (/Applications/Docker.app)"
                )
        else:
            return runtime_error(
                f"automatic VM wake-up is not supported for docker target {name}; "
                "start it manually"
            )
    else:
        if not expected_endpoint.startswith("ssh://"):
            return runtime_error(
                "cannot automatically start Podman endpoint without a "
                "local machine SSH target"
            )
        remaining = _remaining()
        if remaining <= 0:
            return runtime_error(
                f"timed out after {int(timeout_seconds)}s waiting for "
                f"podman runtime {name} to become ready"
            )
        try:
            list_rc, list_raw = run_bounded(
                ["podman", "machine", "list", "--format", "json"],
                min(10.0, remaining),
                262144,
                env=clean_env,
            )
        except CommandTimeout as exc:
            return fail(str(exc), 2)
        except (OSError, ValueError):
            return runtime_error("could not list Podman machines")
        if list_rc != 0:
            return runtime_error("could not list Podman machines")
        try:
            machines = json.loads(list_raw.decode("utf-8"))
            podman_machine = podman_machine_name(expected_endpoint, machines)
        except (UnicodeDecodeError, ValueError, TypeError) as exc:
            detail = (
                "invalid Podman machine metadata"
                if isinstance(exc, (UnicodeDecodeError, json.JSONDecodeError))
                else str(exc)
            )
            return runtime_error(detail)
        if verify_podman_machine_rootless(podman_machine) != 0:
            return 2
        remaining = _remaining()
        if remaining <= 0:
            return runtime_error(
                f"timed out after {int(timeout_seconds)}s waiting for "
                f"podman runtime {name} to become ready"
            )
        try:
            start_rc, _ = run_bounded(
                ["podman", "machine", "start", podman_machine],
                remaining,
                262144,
                env=clean_env,
            )
        except CommandTimeout as exc:
            return fail(str(exc), 2)
        except (OSError, ValueError) as exc:
            return runtime_error(
                f"could not start Podman machine '{podman_machine}': {exc}"
            )
        if start_rc != 0:
            return runtime_error(
                f"could not start Podman machine '{podman_machine}'"
            )

    while True:
        verify_status = verify_live_endpoint(engine, name, expected_endpoint)
        if verify_status != 0:
            return verify_status
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return runtime_error(
                f"timed out after {int(timeout_seconds)}s waiting for "
                f"{engine} runtime {name} to become ready"
            )
        probe_timeout = min(10.0, max(1.0, remaining))
        try:
            if engine == "docker":
                rc, raw = run_bounded(
                    ["docker", "--context", name, "info", "--format", "{{.OSType}}"],
                    probe_timeout,
                    65536,
                    env=clean_env,
                    stderr=subprocess.DEVNULL,
                )
            else:
                rc, raw = run_bounded(
                    [
                        "podman",
                        "--connection",
                        name,
                        "info",
                        "--format",
                        "{{.Host.Security.Rootless}}",
                    ],
                    probe_timeout,
                    65536,
                    env=clean_env,
                    stderr=subprocess.DEVNULL,
                )
        except (CommandTimeout, OSError, ValueError):
            rc, raw = 1, b""
        if rc == 0:
            val = raw.decode("utf-8", errors="replace").strip()
            if engine == "docker":
                if val == "linux":
                    print(f"PASS: woke docker runtime VM ({name})")
                    return 0
                if val:
                    print(
                        "FAIL: Docker must run Linux containers", file=sys.stderr
                    )
                    return 1
            else:
                if val == "false":
                    print(
                        "FAIL: selected Podman connection is rootful", file=sys.stderr
                    )
                    return 1
                if val == "true":
                    if verify_podman_machine_rootless(podman_machine) != 0:
                        return 2
                    print(f"PASS: woke podman runtime VM ({name})")
                    return 0
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return runtime_error(
                f"timed out after {int(timeout_seconds)}s waiting for "
                f"{engine} runtime {name} to become ready"
            )
        time.sleep(min(1.0, remaining))


def _cmd_runtime_wake_saved_colima(
    project_dir: str,
    requested_engine: str,
    requested_name: str,
    timeout_seconds: float,
) -> int:
    import subprocess
    from pathlib import Path as _Path

    saved = runtime_load(_Path(project_dir) / ".runtime.json")
    if (
        saved is None
        or saved["engine"] != "docker"
        or _colima_profile_for_context(saved["name"]) is None
    ):
        return 1
    if requested_engine and (
        requested_engine != "docker" or requested_name != saved["name"]
    ):
        return 1
    ep_status, ep_current, _ = resolve_live_endpoint(
        "docker", saved["name"], stderr=subprocess.DEVNULL
    )
    if ep_status == 0 and ep_current != saved["endpoint"]:
        return endpoint_changed()
    print(
        f"Container runtime docker ({saved['name']}) context is absent; "
        "attempting automatic Colima VM wake-up..."
    )
    return _cmd_runtime_wake_vm(
        "docker", saved["name"], saved["endpoint"], timeout_seconds
    )


def verb_runtime_wake_vm(raw: list[str]) -> int:
    """`runtime-wake-vm ENGINE NAME ENDPOINT TIMEOUT`: start a stopped VM."""
    engine, name, endpoint, timeout_arg = expect_args("runtime-wake-vm", raw, 4)
    timeout_val = float(timeout_arg)
    return _cmd_runtime_wake_vm(engine, name, endpoint, timeout_val)


def verb_runtime_wake_saved_colima(raw: list[str]) -> int:
    """`runtime-wake-saved-colima PROJECT ENGINE NAME TIMEOUT`: wake saved Colima."""
    project_dir, req_engine, req_name, timeout_arg = expect_args(
        "runtime-wake-saved-colima", raw, 4
    )
    timeout_val = float(timeout_arg)
    return _cmd_runtime_wake_saved_colima(
        project_dir, req_engine, req_name, timeout_val
    )
