"""Advice about the selected container runtime, printed once per start.

These are notes and never decide anything: the live check alone says whether a
stack is safe. A question that cannot be answered produces no note.
"""

from __future__ import annotations

import json
import re

from gluetun_stack.errors import CommandTimeout
from gluetun_stack.process import clean_routing_env, run_bounded
from gluetun_stack.runtime import podman_machine_name, verified_engine_command
from gluetun_stack.verb_args import expect_args

# Docker Desktop 4.97.0 fixed CVE-2026-99999: a container with a TUN device could
# corrupt the VM's network stack. Gluetun needs a TUN device to run WireGuard.
SAFE_DOCKER_DESKTOP = (4, 97)


def _answer(command: list[str]) -> str:
    """What a local engine command prints, or "" when it fails."""
    try:
        status, raw = run_bounded(command, 5.0, 262144, env=clean_routing_env())
    except (CommandTimeout, OSError, ValueError):
        return ""
    return raw.decode("utf-8", errors="replace").strip() if status == 0 else ""


def _podman_machine_type(endpoint: str) -> str:
    """The virtualization that runs the machine behind this endpoint, or ""."""
    try:
        machines = json.loads(
            _answer(["podman", "machine", "list", "--format", "json"])
        )
        name = podman_machine_name(endpoint, machines)
    except (TypeError, ValueError):
        return ""
    return next(
        str(item.get("VMType") or "") for item in machines if item["Name"] == name
    )


def runtime_note(engine: str, name: str, endpoint: str) -> str | None:
    """One sentence of advice about this runtime, or None."""
    if engine == "docker":
        if name == "orbstack" or "/.orbstack/" in endpoint:
            return "OrbStack has not been tested with this stack"
        if name != "desktop-linux" and "/.docker/" not in endpoint:
            return None
        verify_rc, cmd = verified_engine_command(
            engine,
            name,
            endpoint,
            ["version", "--format", "{{.Server.Platform.Name}}"],
        )
        if verify_rc != 0:
            return None
        platform = _answer(cmd)
        found = re.match(r"Docker Desktop (\d{1,3})\.(\d{1,3})\.\d{1,3}\b", platform)
        if found and (int(found[1]), int(found[2])) < SAFE_DOCKER_DESKTOP:
            return (
                f"update Docker Desktop {found[1]}.{found[2]} to 4.97 or newer; older "
                "versions let a container damage the VM's network (CVE-2026-99999)"
            )
        return None
    if engine == "podman" and _podman_machine_type(endpoint) == "libkrun":
        return "Podman's libkrun machines have not been tested with this stack"
    return None


def verb_runtime_note(raw: list[str]) -> int:
    """`runtime-note ENGINE NAME ENDPOINT`: print the advice, if there is any."""
    note = runtime_note(*expect_args("runtime-note", raw, 3))
    if note is not None:
        print(note)
    return 0
