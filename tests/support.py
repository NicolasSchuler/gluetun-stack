"""Shared fixtures for the offline suite: fakes, project builders, mixins."""

from __future__ import annotations

import atexit
import importlib.util
import json
import os
import py_compile
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import ClassVar, NamedTuple


class CheckerRun(NamedTuple):
    """One `check-connection.sh` run and what the fakes recorded during it."""

    result: subprocess.CompletedProcess[str]
    curl_calls: list[list[str]]
    podman_calls: list[list[str]]


REPO = Path(__file__).resolve().parents[1]
LIB = REPO / "lib"
# The lib/ scripts import stack_helpers from their own directory, which Python
# puts on sys.path when they run as scripts; loading them here needs the same.
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

# Re-exported for the test modules, which assert against its rule tables.
import stack_helpers as HELPERS  # noqa: E402, F401


def load_script(module_name: str, filename: str):
    """Imports a hyphen-named lib/ script as a module."""
    spec = importlib.util.spec_from_file_location(module_name, LIB / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GEOIP = load_script("geoip_lookup", "geoip-lookup.py")

# Root entry points a disposable project copy may need, besides lib/.
ENTRY_POINTS = (
    "start-stack.sh",
    "check-connection.sh",
    "stop-stack.sh",
    "monitor-stack.sh",
    "update-geoip.sh",
    "stack-compose.sh",
)


def copy_project_files(project: Path, *names: str) -> None:
    """Copies lib/ and the named root scripts into a disposable project."""
    shutil.copytree(LIB, project / "lib", ignore=shutil.ignore_patterns("__pycache__"))
    for name in names:
        shutil.copy2(REPO / name, project / name)
    for name in ("compose.podman.yaml", "compose.docker.yaml"):
        shutil.copy2(REPO / name, project / name)
    if os.environ.get("TEST_CONTAINER_ENGINE") == "docker":
        record = project / ".runtime.json"
        record.write_text(
            json.dumps(
                {
                    "engine": "docker",
                    "name": "colima",
                    "endpoint": "unix:///tmp/colima.sock",
                }
            )
            + "\n"
        )
        record.chmod(0o600)


def write_executable(path: Path, content: str) -> None:
    path.write_text(textwrap.dedent(content).lstrip())
    path.chmod(0o755)


def read_json_lines(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def compose_service_block(path: Path, name: str) -> list[str]:
    """Every line of one Compose service, from its name to the next service."""
    block: list[str] = []
    inside = False
    for line in path.read_text().splitlines():
        if re.fullmatch(rf"  {re.escape(name)}:\s*", line):
            inside = True
        elif inside and line.strip() and not line.startswith("    "):
            break
        elif inside:
            block.append(line)
    if not inside:
        raise AssertionError(f"compose.yaml declares no {name} service")
    return block


def compose_service(path: Path, name: str) -> dict[str, object]:
    """The top-level keys of one Compose service, read without a YAML library.

    Only the shapes compose.yaml actually uses are understood: scalars, and
    lists written one `- item` per line. A key introducing a nested block reads
    as None, which is still enough to tell an absent key from a set one.

    This reader and `compose_environment` are locked to compose.yaml's exact
    indentation — services at two spaces, service keys at four, list items at
    six — so reformatting or renaming there means re-checking these helpers.
    """
    block = compose_service_block(path, name)
    service: dict[str, object] = {}
    key = ""
    for line in block:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 4 and not stripped.startswith("- "):
            key, _, value = (part.strip() for part in stripped.partition(":"))
            service[key] = value or None
        elif indent == 6 and stripped.startswith("- ") and key:
            items = service.get(key)
            if not isinstance(items, list):
                items = []
                service[key] = items
            items.append(stripped[2:].strip())
    return service


def compose_environment(path: Path, name: str) -> dict[str, str]:
    """The `environment:` mapping of one service, with folded values joined.

    The two port-forwarding hook commands are written as `>-` blocks, so a
    reader that took only the first line would see none of what they run.

    Indentation-locked like `compose_service`: keys at six spaces, folded-value
    continuation at eight or more. Reformatting compose.yaml means re-checking.
    """
    environment: dict[str, str] = {}
    key = ""
    inside = False
    for line in compose_service_block(path, name):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 4:
            inside = stripped == "environment:"
        elif inside and indent == 6:
            key, _, value = (part.strip() for part in stripped.partition(":"))
            # `>-` and friends introduce the value on the lines below.
            environment[key] = "" if value in (">-", ">", "|", "|-") else value
        elif inside and indent >= 8 and key:
            environment[key] = f"{environment[key]} {stripped}".strip()
    return environment


_FAKE_CACHE_DIR: Path | None = None


def _fake_cache_dir() -> Path:
    global _FAKE_CACHE_DIR
    if _FAKE_CACHE_DIR is None:
        tmp = tempfile.mkdtemp(prefix="gluetun-test-fakes-")
        _FAKE_CACHE_DIR = Path(tmp)
        atexit.register(shutil.rmtree, tmp, True)
    return _FAKE_CACHE_DIR


def _ensure_cached_file(name: str, content: str) -> Path:
    path = _fake_cache_dir() / name
    if not path.exists():
        write_executable(path, content)
    return path


def _symlink_cached(
    fake_bin: Path, target_name: str, cache_name: str, content: str
) -> None:
    cached = _ensure_cached_file(cache_name, content)
    target = fake_bin / target_name
    target.unlink(missing_ok=True)
    target.symlink_to(cached)


_FAKE_ENGINE_PY = r"""
import json
import os
import sys


class Path:
    def __init__(self, value):
        self._path = str(value)

    @property
    def name(self):
        return os.path.basename(self._path)

    @property
    def parent(self):
        return Path(os.path.dirname(self._path))

    def __truediv__(self, other):
        return Path(os.path.join(self._path, str(other)))

    def __str__(self):
        return self._path

    def exists(self):
        return os.path.exists(self._path)

    def read_text(self):
        with open(self._path) as handle:
            return handle.read()

    def write_text(self, content):
        with open(self._path, "w") as handle:
            handle.write(content)

    def open(self, mode="r"):
        return open(self._path, mode)

# libtorrent binds the interface's link-local IPv6 alongside its IPv4,
# so the healthy fixture carries both — a checker that collected only
# `inet` addresses would report this one as bound off the tunnel.
TUN0_LINK_LOCAL = "fe80::2056:a4ff:fe03:1d"

TCP_HEADER = ("  sl  local_address rem_address   st tx_queue rx_queue"
              " tr tm->when retrnsmt   uid  timeout inode")
TCP6_HEADER = ("  sl  local_address                         "
               "remote_address                        st tx_queue"
               " rx_queue tr tm->when retrnsmt   uid  timeout inode")

# Resolved once per observation, so FAKE_BT_LISTEN_AFTER counts
# observations rather than tables: a listener that only appears on a
# later read is libtorrent re-binding a moment after tun0 came back.
def listen_address_for(tun0_address):
    listen_address = os.environ.get("FAKE_BT_LISTEN_ADDRESS", tun0_address)
    appears_after = os.environ.get("FAKE_BT_LISTEN_AFTER")
    if appears_after:
        counter = Path(os.environ["FAKE_BT_COUNTER"])
        seen = len(counter.read_text().splitlines()) if counter.exists() else 0
        with counter.open("a") as handle:
            handle.write("x\n")
        if seen < int(appears_after):
            return os.environ.get("FAKE_BT_LISTEN_FIRST", "")
    return listen_address

# /proc/net/tcp rows, built the way the kernel writes them: each 32-bit
# word of the address in host byte order, so every four-byte group is
# reversed. The checker decodes these, so generating them here keeps the
# fixtures readable without weakening what is being exercised.
def listen_rows(family, tun0_address, listen_address):
    import ipaddress

    sockets = [("0.0.0.0", 8080), ("127.0.0.1", 8000)]
    if listen_address:
        port = int(os.environ.get("FAKE_BT_LISTEN_PORT", "6881"))
        sockets.append((listen_address, port))
        if tun0_address and listen_address == tun0_address:
            sockets.append((TUN0_LINK_LOCAL, port))
    rows = []
    for index, (address, port) in enumerate(sockets):
        packed = ipaddress.ip_address(address).packed
        if (len(packed) == 4) != (family == 4):
            continue
        local = "".join(
            packed[at:at + 4][::-1].hex().upper()
            for at in range(0, len(packed), 4)
        )
        rows.append(
            "%4d: %s:%04X %s:0000 0A 00000000:00000000 00:00000000"
            " 00000000     0        0 %d 1 0000000000000000 100 0 0 10 0"
            % (index, local, port, "0" * len(local), 600000 + index)
        )
    return rows

def inspect_state(container):
    # Stable defaults, overridable per container from
    # FAKE_INSPECT_STATE_FILE. With FAKE_INSPECT_STATE_AFTER_FILE and
    # FAKE_INSPECT_MUTATE_AFTER set, each state-resolving inspect
    # increments a counter and the "after" file takes over once the
    # count reaches the threshold — a deterministic mid-run change such
    # as a container restarting between two monitor ticks.
    state = {
        "running": True,
        "health": "healthy",
        "restart_count": 0,
        "started_at": "2026-01-01T00:00:00Z",
    }
    source = os.environ.get("FAKE_INSPECT_STATE_FILE")
    after = os.environ.get("FAKE_INSPECT_STATE_AFTER_FILE")
    threshold = os.environ.get("FAKE_INSPECT_MUTATE_AFTER")
    if after and threshold:
        counter = Path(os.environ["FAKE_INSPECT_COUNTER"])
        seen = len(counter.read_text().splitlines()) if counter.exists() else 0
        if seen + 1 >= int(threshold):
            source = after
        with counter.open("a") as handle:
            handle.write("x\n")
    if source:
        state.update(json.loads(Path(source).read_text()).get(container, {}))
    state.update(tick_state.get(container, {}))
    return state

invoked_path = sys.argv[1]
raw_args = sys.argv[2:]
engine = Path(invoked_path).name
args = list(raw_args)
target = None
while args and args[0] in ("--context", "--connection", "--host", "-H"):
    target = args[1]
    args = args[2:]
if engine == "docker-compose":
    target = os.environ.get("DOCKER_CONTEXT")
    args.insert(0, "compose")
elif engine == "podman" and target is None:
    target = os.environ.get("CONTAINER_CONNECTION") or os.environ.get(
        "FAKE_GLOBAL_CONNECTION", "podman-machine-default"
    )
routing_names = (
    "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH", "DOCKER_CONFIG", "CONTAINER_HOST",
    "CONTAINER_CONNECTION", "CONTAINER_SSHKEY", "PODMAN_CONNECTIONS_CONF",
    "PODMAN_COMPOSE_PROVIDER",
)
record = {
    "argv": args, "raw_argv": raw_args, "engine": engine,
    "target": target,
    "routing_env": {name: os.environ.get(name) for name in routing_names},
}
# Runtime discovery and provider negotiation are setup, not stack
# operations. Keep their records separate for existing assertions.
metadata = (
    args[:3] == ["system", "connection", "list"]
    or args[:2] == ["context", "inspect"]
    or args[:2] == ["compose", "version"]
    or args[:2] in (["machine", "list"], ["machine", "inspect"])
)
if metadata:
    metadata_log = os.environ.get("RUNTIME_METADATA_LOG")
    if metadata_log:
        with open(metadata_log, "a") as handle:
            handle.write(json.dumps(record) + "\n")
    # Lets a test break endpoint re-verification at the moment of a
    # verdict: the marker appears once the namespace's IPv4 echo, the
    # last probe before the leak comparison, has been answered.
    failing_marker = os.environ.get("FAKE_METADATA_FAILS_AFTER_ECHO")
    if failing_marker and Path(failing_marker).exists():
        raise SystemExit(1)
    if os.environ.get("FAKE_METADATA_OVERSIZED"):
        print("x" * 300000)
        raise SystemExit(0)
    if args[:3] == ["system", "connection", "list"]:
        connections = json.loads(os.environ.get("FAKE_CONNECTIONS", "null"))
        if connections is None:
            connections = [{
                "Name": "podman-machine-default", "Default": True,
                "URI": "ssh://user@127.0.0.1:5555/run/user/501/podman/podman.sock",
                "Identity": "/tmp/fake-podman-identity",
            }]
        print(json.dumps(connections))
    elif args[:2] == ["context", "inspect"]:
        if os.environ.get("FAKE_CONTEXT_EXIT"):
            raise SystemExit(int(os.environ["FAKE_CONTEXT_EXIT"]))
        name = args[3] if len(args) > 3 and args[2] == "--" else args[2]
        contexts = json.loads(os.environ.get("FAKE_DOCKER_CONTEXTS", "null"))
        if contexts is None:
            contexts = {
                name: "unix:///tmp/" + name + ".sock"
                for name in ("colima", "desktop-linux")
            }
        if name not in contexts:
            raise SystemExit(1)
        print(json.dumps([{
            "Name": name,
            "Endpoints": {"docker": {"Host": contexts[name],
                                        "SkipTLSVerify": False}},
        }]))
    elif args[:2] == ["machine", "list"]:
        if os.environ.get("FAKE_MACHINE_LIST_EXIT"):
            raise SystemExit(int(os.environ["FAKE_MACHINE_LIST_EXIT"]))
        print(os.environ.get("FAKE_MACHINES", json.dumps([
            {"Name": "podman-machine-default", "Port": 5555},
        ])))
    elif args[:2] == ["machine", "inspect"]:
        if os.environ.get("FAKE_MACHINE_INSPECT_EXIT"):
            raise SystemExit(int(os.environ["FAKE_MACHINE_INSPECT_EXIT"]))
        print(os.environ.get("FAKE_MACHINE_ROOTFUL", "false"))
    elif args[:2] == ["compose", "version"]:
        if engine == "docker" and os.environ.get(
            "FAKE_COMPOSE_PLUGIN_MISSING"
        ):
            raise SystemExit(1)
        version_key = ("FAKE_STANDALONE_VERSION" if engine == "docker-compose"
                       else "FAKE_COMPOSE_VERSION")
        version = os.environ.get(version_key, "2.30.0")
        output = "Docker Compose version v" + version
        if engine == "podman":
            output = os.environ.get(
                "FAKE_PODMAN_COMPOSE_VERSION_OUTPUT", output
            )
        print(version if "--short" in args else output)
    raise SystemExit(0)
# A deterministic health/removal sequence, advanced once per monitor
# tick rather than by incidental inspect calls inside that tick.
tick_state = {}
sequence_path = os.environ.get("FAKE_MONITOR_SEQUENCE")
if sequence_path:
    sequence = json.loads(Path(sequence_path).read_text())
    counter = Path(os.environ["FAKE_MONITOR_TICK_FILE"])
    tick = int(counter.read_text()) if counter.exists() else 0
    if args[0] == "compose" and "ps" in args and args[-1] == "trackers-sync":
        tick += 1
        counter.write_text(str(tick))
    tick_state = sequence[min(max(0, tick - 1), len(sequence) - 1)]
controls = (
    "COMPOSE_FILE",
    "COMPOSE_PROJECT_NAME",
    "COMPOSE_PROFILES",
    "COMPOSE_ENV_FILES",
    "COMPOSE_DISABLE_ENV_FILE",
    "COMPOSE_PATH_SEPARATOR",
    "COMPOSE_IGNORE_ORPHANS",
    "COMPOSE_REMOVE_ORPHANS",
    "COMPOSE_STATUS_STDOUT",
)
podman_log_path = Path(os.environ["PODMAN_LOG"])
with podman_log_path.open("a") as handle:
    record["compose_env"] = {
        name: os.environ.get(name) for name in controls
    }
    handle.write(json.dumps(record) + "\n")

removed_containers_path = podman_log_path.parent / ".removed-containers"
removed_containers = set(
    removed_containers_path.read_text().splitlines()
    if removed_containers_path.exists()
    else []
)
removed_networks_path = podman_log_path.parent / ".removed-networks"
removed_networks = set(
    removed_networks_path.read_text().splitlines()
    if removed_networks_path.exists()
    else []
)

command = args[0]
unavailable = os.environ.get("FAKE_RUNTIME_UNREACHABLE", "")
if unavailable in (engine, engine + ":" + str(target)):
    raise SystemExit(125)
if command == "info":
    if os.environ.get("FAKE_INFO_PID_FILE"):
        Path(os.environ["FAKE_INFO_PID_FILE"]).write_text(str(os.getpid()))
    if os.environ.get("FAKE_INFO_SLEEP"):
        import time as _time

        _time.sleep(float(os.environ["FAKE_INFO_SLEEP"]))
    if os.environ.get("FAKE_INFO_EXIT"):
        raise SystemExit(int(os.environ["FAKE_INFO_EXIT"]))
    print(os.environ.get("FAKE_INFO_OS", "linux") if engine == "docker"
          else os.environ.get("FAKE_INFO_ROOTLESS", "true"))
elif command == "version" and engine == "docker":
    if os.environ.get("FAKE_SERVER_VERSION_EXIT"):
        raise SystemExit(1)
    print(os.environ.get("FAKE_SERVER_VERSION", "28.0.0"))
elif command == "stop":
    # Only the short form is valid on every CLI the stack supports:
    # Docker before 28.0 rejects --timeout, later releases hide --time,
    # and Podman has no --timeout at all.
    if "--time" in args or "--timeout" in args:
        print("Error: unknown flag for a supported CLI", file=sys.stderr)
        raise SystemExit(125)
    if os.environ.get("FAKE_STOP_FAIL_ID") in args:
        print("Error: fake stop failure", file=sys.stderr)
        raise SystemExit(125)
    # When a stand-in monitor pid is supplied, record whether it was
    # still alive at the moment of the stop call — that ordering is
    # what stop-stack.sh's monitor handling has to guarantee. The
    # process state is what decides: this platform has no /proc, and a
    # killed child of the test process lingers as a reapable zombie
    # that still answers `kill -0`.
    monitor_pid = os.environ.get("FAKE_MONITOR_PID")
    if monitor_pid:
        import subprocess

        state = subprocess.run(
            ["ps", "-p", monitor_pid, "-o", "state="],
            capture_output=True,
            text=True,
        ).stdout.strip()
        alive = bool(state) and not state.startswith("Z")
        with open(os.environ["PODMAN_LOG"], "a") as handle:
            handle.write(
                json.dumps({"stop_saw_monitor_alive": alive}) + "\n"
            )
elif command == "compose":
    if engine == "podman" and os.environ.get("FAKE_PODMAN_COMPOSE_CHILD"):
        import subprocess

        # podman-compose invokes bare `podman` subprocesses; the outer
        # CLI's --connection is not inherited as an argument. Record a
        # real fake child resolving environment against a conflicting
        # global default to exercise this provider boundary.
        subprocess.run(
            [invoked_path, "info", "--format",
             "{{.Host.Security.Rootless}}"],
            check=True, stdout=subprocess.DEVNULL,
        )
    if "config" in args and "--format" in args:
        config = json.loads(os.environ.get("FAKE_COMPOSE_CONFIG", "{}"))
        if "services" in config:
            # Compose gives a non-empty shell variable precedence over
            # .env, which is what makes SERVER_COUNTRIES=… a one-run
            # override; `${VAR:-default}` treats an empty one as unset.
            environment = config["services"]["gluetun"]["environment"]
            for key in ("VPN_PORT_FORWARDING", "PORT_FORWARD_ONLY",
                        "SECURE_CORE_ONLY", "SERVER_COUNTRIES"):
                if os.environ.get(key):
                    environment[key] = os.environ[key]
            project = Path(args[args.index("--file") + 1]).parent
            config["services"]["qbittorrent"] = {"volumes": [{
                "type": "bind", "target": "/downloads",
                "source": os.environ.get("FAKE_DOWNLOADS_PATH",
                                         str(project / "downloads")),
            }]}
        print(json.dumps(config))
    elif "down" in args:
        # Teardown removes the project's containers, so every later
        # listing must come back empty for the teardown verification.
        raw_partial = os.environ.get("FAKE_COMPOSE_DOWN_REMOVE_IDS", "")
        partial = [cid for cid in raw_partial.split() if cid]
        if partial:
            removed_containers.update(partial)
            removed_containers_path.write_text(
                "\n".join(sorted(removed_containers)) + "\n"
            )
        marker = os.environ.get("FAKE_COMPOSE_DOWN_MARKER")
        if marker:
            Path(marker).write_text("down")
        if os.environ.get("FAKE_COMPOSE_DOWN_EXIT"):
            raise SystemExit(int(os.environ["FAKE_COMPOSE_DOWN_EXIT"]))
    elif "stop" in args:
        if os.environ.get("FAKE_COMPOSE_STOP_EXIT"):
            raise SystemExit(int(os.environ["FAKE_COMPOSE_STOP_EXIT"]))
        rewrite_target = os.environ.get("FAKE_STOP_REWRITE_QBT_CONF")
        if rewrite_target:
            target_path = Path(rewrite_target)
            text = target_path.read_text()
            target_path.write_text(
                text.replace(
                    "WebUI\\CSRFProtection=true",
                    "WebUI\\CSRFProtection=false",
                )
            )
    elif "ps" in args and any(arg in args for arg in ("-q", "-aq", "-a")):
        # A listing that could not be made is not an empty listing.
        if os.environ.get("FAKE_COMPOSE_PS_EXIT"):
            raise SystemExit(int(os.environ["FAKE_COMPOSE_PS_EXIT"]))
        ps_count_file = os.environ.get("FAKE_COMPOSE_PS_COUNT_FILE")
        ps_calls = 0
        if ps_count_file:
            count_path = Path(ps_count_file)
            ps_calls = int(count_path.read_text()) if count_path.exists() else 0
            ps_calls += 1
            count_path.write_text(str(ps_calls))
        oversized_after = int(
            os.environ.get("FAKE_COMPOSE_PS_OVERSIZED_AFTER", "0")
        )
        if os.environ.get("FAKE_COMPOSE_PS_OVERSIZED") and (
            oversized_after == 0 or ps_calls > oversized_after
        ):
            print("x" * 300000)
            raise SystemExit(0)
        if (
            os.environ.get("FAKE_COMPOSE_PS_REJECT_SERVICE")
            and os.environ["FAKE_COMPOSE_PS_REJECT_SERVICE"] in args
        ):
            raise SystemExit(1)
        if os.environ.get("FAKE_COMPOSE_PS_ROWS") and "--format" in args:
            raw_rows = os.environ["FAKE_COMPOSE_PS_ROWS"]
            if engine == "docker":
                for item in json.loads(raw_rows):
                    print(json.dumps(item))
            else:
                print(raw_rows)
            raise SystemExit(0)
        if (
            os.environ.get("FAKE_COMPOSE_PS_REJECT_NO_TRUNC")
            and "--no-trunc" in args
        ):
            raise SystemExit(1)
        marker = os.environ.get("FAKE_COMPOSE_DOWN_MARKER")
        missing = os.environ.get("FAKE_PS_MISSING") or (
            marker and Path(marker).exists()
        )
        services = {
            "gluetun": "gluetun-id",
            "qbittorrent": "qbt-id",
            "trackers-sync": "sync-id",
        }
        status_filter = (
            args[args.index("--status") + 1]
            if "--status" in args and args.index("--status") + 1 < len(args)
            else ""
        )
        visible = {
            service: identifier for service, identifier in services.items()
            if not missing and service not in tick_state.get("missing", [])
            and identifier not in removed_containers
            and (
                status_filter != "running"
                and ("-a" in args or "-aq" in args or engine != "docker")
                or inspect_state(identifier)["running"]
            )
        }
        if "--format" in args:
            rows = [{"Service": service, "ID": identifier}
                    for service, identifier in visible.items()
                    if service in args]
            if engine == "docker":
                for row in rows:
                    print(json.dumps(row))
            else:
                print(json.dumps(rows))
        elif args[-1] in services:
            print(visible.get(args[-1], ""))
        elif not missing:
            print(os.environ.get("FAKE_COMPOSE_PROJECT_CONTAINERS", ""))
elif command == "inspect":
    # An engine that cannot be inspected says nothing about the
    # containers; it is not the same answer as "not running".
    if os.environ.get("FAKE_INSPECT_EXIT"):
        raise SystemExit(int(os.environ["FAKE_INSPECT_EXIT"]))
    if args[-1] in removed_containers:
        print(f"Error: no such container: {args[-1]}", file=sys.stderr)
        raise SystemExit(1)
    if "--format" not in args:
        print("{}")
        raise SystemExit(0)
    template = args[args.index("--format") + 1]
    if "com.docker.compose.oneoff" in template:
        labels = json.loads(os.environ.get("FAKE_CONTAINER_LABELS", "{}"))
        targets = (
            args[args.index("--") + 1:]
            if "--" in args
            else args[args.index("--format") + 2:]
        )
        for cid in targets:
            print(f"{cid}={labels.get(cid, '')}")
    elif template == "{{.Image}}":
        print(os.environ.get("FAKE_GLUETUN_IMAGE", "sha256:fake-gluetun"))
    elif "range .HostConfig.Dns" in template:
        if os.environ.get("FAKE_DNS_INSPECT_EXIT"):
            raise SystemExit(int(os.environ["FAKE_DNS_INSPECT_EXIT"]))
        print(os.environ.get("FAKE_DOCKER_DNS", "1.1.1.1"))
    elif "range .Config.Env" in template:
        # Port-forwarding-off by default; FAKE_GLUETUN_ENV (a JSON
        # object) overrides or adds variables, e.g. another mode.
        gluetun_env = {
            "VPN_PORT_FORWARDING": "off",
            "PORT_FORWARD_ONLY": "off",
            "SECURE_CORE_ONLY": "off",
        }
        gluetun_env.update(json.loads(os.environ.get("FAKE_GLUETUN_ENV", "{}")))
        for key, value in gluetun_env.items():
            print(f"{key}={value}")
    elif "RestartCount" in template:
        # The monitor's signature template; must precede the
        # .State.Running branch because it contains that substring.
        # Podman keeps the restart counter at the top level of the
        # inspect document, and a real engine rejects a template that
        # looks for it under .State. Mirror that rejection so the suite
        # cannot pass on a signature the live monitor cannot compute.
        if ".State.RestartCount" in template:
            print(
                "Error: template: inspect:1:19: executing \"inspect\" at"
                " <.State.RestartCount>: can't evaluate field RestartCount"
                " in type *define.InspectContainerState",
                file=sys.stderr,
            )
            raise SystemExit(125)
        state = inspect_state(args[-1])
        fields = [
            str(state["restart_count"]),
            state["started_at"],
            str(state["running"]).lower(),
        ]
        if ".State.Health.Status" in template:
            fields.append(state["health"])
        print("|".join(fields))
    elif ".State.Health.Status" in template:
        print(inspect_state(args[-1])["health"])
    elif ".Config.StopTimeout" in template:
        print(os.environ.get("FAKE_STOP_TIMEOUT", "10"))
    elif ".State.Status" in template:
        print(os.environ.get("FAKE_CONTAINER_STATUS", "running"))
    elif ".State.ExitCode" in template:
        print(os.environ.get("FAKE_CONTAINER_EXIT_CODE", "0"))
    elif ".State.Running" in template:
        print(str(inspect_state(args[-1])["running"]).lower())
elif command == "rm":
    if os.environ.get("FAKE_RM_FAIL_ID") in args:
        raise SystemExit(125)
    ids = [arg for arg in args[1:] if not arg.startswith("-")]
    if os.environ.get("FAKE_RM_FAIL_ON_MISSING") and any(
        cid in removed_containers for cid in ids
    ):
        raise SystemExit(1)
    removed_containers.update(ids)
    removed_containers_path.write_text(
        "\n".join(sorted(removed_containers)) + "\n"
    )
elif command == "network" and len(args) > 1 and args[1] == "rm":
    names = [arg for arg in args[2:] if not arg.startswith("-")]
    removed_networks.update(names)
    removed_networks_path.write_text(
        "\n".join(sorted(removed_networks)) + "\n"
    )
elif command in ("ps", "network"):
    failure = os.environ.get("FAKE_LABEL_FAILURE", "")
    if failure and any(failure in argument for argument in args):
        raise SystemExit(125)
    if not any(argument.endswith("compose.project=gluetun-stack")
               for argument in args):
        raise SystemExit(0)
    # Discovery by service label, used when Compose cannot render the
    # project: FAKE_LABELLED_SERVICES lists the services that exist.
    labelled = os.environ.get("FAKE_LABELLED_SERVICES", "").split()
    marker = os.environ.get("FAKE_COMPOSE_DOWN_MARKER")
    if marker and Path(marker).exists():
        labelled = []
    if command == "ps" and not any(
        "compose.service=" in argument for argument in args
    ):
        running_orphans = [
            cid
            for cid in os.environ.get("FAKE_RUNNING_ORPHANS", "").splitlines()
            if cid and cid not in removed_containers
        ]
        containers = [
            cid
            for cid in os.environ.get(
                "FAKE_PROJECT_CONTAINERS", ""
            ).splitlines()
            if cid and cid not in removed_containers
        ]
        stopped = os.environ.get("FAKE_PROJECT_CONTAINERS_STOPPED")
        if stopped and "-a" not in args:
            containers = []
        if any("status=running" in arg for arg in args):
            containers = running_orphans or containers
        if not (marker and Path(marker).exists()) and containers:
            print("\n".join(containers))
    if command == "network" and len(args) > 1 and args[1] == "ls":
        networks = [
            net
            for net in os.environ.get("FAKE_PROJECT_NETWORKS", "").split()
            if net and net not in removed_networks
        ]
        if not (marker and Path(marker).exists()) and networks:
            print("\n".join(networks))
    for argument in args:
        if argument.startswith((
            "label=com.docker.compose.service=",
            "label=io.podman.compose.service=",
        )):
            service = argument.rsplit("=", 1)[1]
            cid = {"gluetun": "gluetun-id", "qbittorrent": "qbt-id",
                   "trackers-sync": "sync-id"}.get(service)
            if service in labelled and cid not in removed_containers:
                print(cid)
elif command == "port":
    print(os.environ["FAKE_PORTS"])
elif command == "logs":
    print(os.environ.get("FAKE_CONTAINER_LOGS", ""))
elif command == "run":
    if "--cidfile" in args:
        cid_path = Path(args[args.index("--cidfile") + 1])
        cid_path.write_text("vm-probe-cid\n")
    # The checker's throwaway container outside the tunnel. Unless a
    # test says otherwise, the VM leaves through the Mac's own routing
    # and so shares the Mac's public address.
    if os.environ.get("FAKE_ENGINE_IPV4_EXIT"):
        raise SystemExit(int(os.environ["FAKE_ENGINE_IPV4_EXIT"]))
    print(os.environ.get(
        "FAKE_ENGINE_IP", os.environ.get("FAKE_HOST_IP", "198.51.100.10")
    ))
elif command == "exec":
    joined = " ".join(args)
    tun0_address = os.environ.get("FAKE_TUN0_ADDRESS", "10.2.0.2")
    if args[-2:] == ["readlink", "/proc/self/ns/net"]:
        container = args[1]
        if os.environ.get("FAKE_NAMESPACE_FAILURE") == container:
            raise SystemExit(1)
        namespaces = json.loads(os.environ.get("FAKE_NAMESPACES", "{}"))
        print(namespaces.get(container, "net:[4026531234]"))
    elif "ip -6 route show" in joined:
        # A plain Podman container really does carry a link-local route,
        # so an empty table would be the unrealistic default.
        routes = os.environ.get(
            "FAKE_IPV6_ROUTES",
            "fe80::/64 dev eth0 proto kernel metric 256 pref medium",
        )
        if joined.endswith("default"):
            # `show default` really does hide every more specific route,
            # which is the narrowness the checker must not depend on.
            routes = "\n".join(
                line for line in routes.splitlines()
                if line.startswith("default")
            )
        if routes:
            print(routes)
    elif "ip -o addr show" in joined and "/proc/net/tcp" in joined:
        if os.environ.get("FAKE_SOCKETS_EXIT"):
            raise SystemExit(int(os.environ["FAKE_SOCKETS_EXIT"]))
        print(r"1: lo    inet 127.0.0.1/8 scope host lo\       "
              r"valid_lft forever preferred_lft forever")
        print(r"2: eth0    inet 10.88.0.30/16 brd 10.88.255.255 scope "
              r"global eth0\       valid_lft forever preferred_lft forever")
        if tun0_address:
            print(r"3: tun0    inet %s/32 scope global tun0\       "
                  r"valid_lft forever preferred_lft forever" % tun0_address)
            print(r"3: tun0    inet6 %s/64 scope link proto kernel_ll \  "
                  r"     valid_lft forever preferred_lft forever"
                  % TUN0_LINK_LOCAL)
        print("\n#SOCKETS")
        listen_address = listen_address_for(tun0_address)
        print(TCP_HEADER)
        for row in listen_rows(4, tun0_address, listen_address):
            print(row)
        if not os.environ.get("FAKE_NO_TCP6"):
            print(TCP6_HEADER)
            for row in listen_rows(6, tun0_address, listen_address):
                print(row)
    elif "ip -o addr show" in joined:
        print(r"1: lo    inet 127.0.0.1/8 scope host lo\       "
              r"valid_lft forever preferred_lft forever")
        print(r"2: eth0    inet 10.88.0.30/16 brd 10.88.255.255 scope "
              r"global eth0\       valid_lft forever preferred_lft forever")
        if tun0_address:
            print(r"3: tun0    inet %s/32 scope global tun0\       "
                  r"valid_lft forever preferred_lft forever" % tun0_address)
            print(r"3: tun0    inet6 %s/64 scope link proto kernel_ll \  "
                  r"     valid_lft forever preferred_lft forever"
                  % TUN0_LINK_LOCAL)
    elif "/proc/net/tcp" in joined:
        # One exec reads both tables, with the existence test for tcp6
        # running inside the namespace — so a read that did not happen
        # is a failure here rather than an empty table.
        if os.environ.get("FAKE_SOCKETS_EXIT"):
            raise SystemExit(int(os.environ["FAKE_SOCKETS_EXIT"]))
        listen_address = listen_address_for(tun0_address)
        print(TCP_HEADER)
        for row in listen_rows(4, tun0_address, listen_address):
            print(row)
        # Absent on a kernel with IPv6 compiled out, which the shell in
        # the namespace answers for without failing the read.
        if not os.environ.get("FAKE_NO_TCP6"):
            print(TCP6_HEADER)
            for row in listen_rows(6, tun0_address, listen_address):
                print(row)
    elif "/api/v2/app/setPreferences" in joined:
        if os.environ.get("FAKE_SET_PREFERENCES_EXIT"):
            raise SystemExit(int(os.environ["FAKE_SET_PREFERENCES_EXIT"]))
        pref_log = os.environ.get("FAKE_SET_PREFERENCES_LOG")
        if pref_log:
            with open(pref_log, "a") as handle:
                handle.write(json.dumps(args) + "\n")
    elif "/api/v2/app/preferences" in joined:
        if os.environ.get("FAKE_PREFERENCES_EXIT"):
            raise SystemExit(int(os.environ["FAKE_PREFERENCES_EXIT"]))
        # A healthy qBittorrent: every safety setting the checker
        # holds the running stack to, plus the binding and trackers.
        # FAKE_PREFERENCES (a JSON object) overrides individual keys;
        # a null value removes the key.
        preferences = {
            "current_network_interface": "tun0",
            "listen_port": 6881,
            "random_port": False,
            "upnp": False,
            "web_ui_upnp": False,
            "encryption": 1,
            "anonymous_mode": True,
            "lsd": False,
            "web_ui_csrf_protection_enabled": True,
            "web_ui_clickjacking_protection_enabled": True,
            "web_ui_host_header_validation_enabled": True,
            "bypass_auth_subnet_whitelist_enabled": False,
            "bypass_local_auth": True,
            "autorun_enabled": False,
            "autorun_on_torrent_added_enabled": False,
            "add_trackers_enabled": True,
            "add_trackers": "udp://tracker-one.example\nudp://tracker-two.example",
        }
        overrides = json.loads(os.environ.get("FAKE_PREFERENCES", "{}"))
        preferences.update(overrides)
        preferences = {k: v for k, v in preferences.items() if v is not None}
        print(json.dumps(preferences))
    elif "/tmp/gluetun/forwarded_port" in joined:
        if os.environ.get("FAKE_FORWARDED_PORT_EXIT"):
            raise SystemExit(int(os.environ["FAKE_FORWARDED_PORT_EXIT"]))
        if not os.environ.get("FAKE_FORWARDED_PORT_MISSING"):
            print(os.environ.get("FAKE_FORWARDED_PORT", "6881"))
    elif args[-1:] == [os.environ.get(
        "IPV6_CHECK_URL", "https://api6.ipify.org"
    )]:
        if os.environ.get("FAKE_VPN_IPV6_WGET_EXIT"):
            raise SystemExit(int(os.environ["FAKE_VPN_IPV6_WGET_EXIT"]))
        if os.environ.get("FAKE_VPN_IPV6"):
            print(os.environ["FAKE_VPN_IPV6"])
    elif args[-1:] and args[-1].startswith("http"):
        # The echo service is whatever IP_CHECK_URL resolved to, which
        # the checker now reads from .env as well as the environment, so
        # the fake answers any HTTP fetch that is not the IPv6 probe.
        failing_marker = os.environ.get("FAKE_METADATA_FAILS_AFTER_ECHO")
        if failing_marker:
            Path(failing_marker).write_text("echo answered\n")
        print(os.environ.get("FAKE_VPN_IP", "203.0.113.20"))
        raise SystemExit(int(os.environ.get("FAKE_VPN_IPV4_EXIT", "0")))
    else:
        print(f"Error: unexpected fake exec: {joined}", file=sys.stderr)
        raise SystemExit(125)
"""


def _ensure_cached_fake_engine() -> Path:
    cache = _fake_cache_dir()
    wrapper = cache / "fake-engine.sh"
    if wrapper.exists():
        return wrapper
    impl = cache / "fake_engine_impl.py"
    impl.write_text(_FAKE_ENGINE_PY.lstrip())
    py_compile.compile(str(impl), doraise=True)
    launcher = cache / "fake-engine.py"
    launcher.write_text(
        f"import sys\nsys.path.insert(0, {str(cache)!r})\nimport fake_engine_impl\n"
    )
    meta_vars = (
        "${RUNTIME_METADATA_LOG:-}${FAKE_METADATA_FAILS_AFTER_ECHO:-}"
        "${FAKE_METADATA_OVERSIZED:-}${FAKE_CONNECTIONS:-}"
        "${FAKE_CONTEXT_EXIT:-}${FAKE_DOCKER_CONTEXTS:-}"
        "${FAKE_MACHINE_LIST_EXIT:-}${FAKE_MACHINES:-}"
        "${FAKE_MACHINE_INSPECT_EXIT:-}${FAKE_MACHINE_ROOTFUL:-}"
        "${FAKE_COMPOSE_PLUGIN_MISSING:-}${FAKE_COMPOSE_VERSION:-}"
        "${FAKE_STANDALONE_VERSION:-}${FAKE_PODMAN_COMPOSE_VERSION_OUTPUT:-}"
    )
    default_conn = (
        '[{"Name":"podman-machine-default","Default":true,'
        '"URI":"ssh://user@127.0.0.1:5555/run/user/501/podman/podman.sock",'
        '"Identity":"/tmp/fake-podman-identity"}]'
    )
    docker_ctx_fmt = (
        '[{"Name":"%s","Endpoints":{"docker":'
        '{"Host":"unix:///tmp/%s.sock","SkipTLSVerify":false}}}]'
    )
    write_executable(
        wrapper,
        f"""
        #!/bin/sh
        if [ -z "{meta_vars}" ]; then
          engine=${{0##*/}}
          case "$engine:${{1:-}}:${{2:-}}:${{3:-}}" in
            podman:system:connection:list)
              printf '%s\\n' '{default_conn}'
              exit 0
              ;;
            podman:machine:list:*)
              printf '[{{"Name":"podman-machine-default","Port":5555}}]\\n'
              exit 0
              ;;
            podman:machine:inspect:*)
              printf 'false\\n'
              exit 0
              ;;
            docker:context:inspect:*)
              ctx=${{3:-}}
              [ "$ctx" != "--" ] || ctx=${{4:-}}
              case "$ctx" in
                colima|desktop-linux)
                  printf '{docker_ctx_fmt}\\n' "$ctx" "$ctx"
                  exit 0
                  ;;
              esac
              ;;
            docker:compose:version:*|docker-compose:version:*)
              for _a in "$@"; do
                if [ "$_a" = "--short" ]; then
                  printf '2.30.0\\n'
                  exit 0
                fi
              done
              printf 'Docker Compose version v2.30.0\\n'
              exit 0
              ;;
            podman:--connection:*:compose)
              if [ "${{4:-}}" = "version" ]; then
                for _a in "$@"; do
                  if [ "$_a" = "--short" ]; then
                    printf '2.30.0\\n'
                    exit 0
                  fi
                done
                printf 'Docker Compose version v2.30.0\\n'
                exit 0
              fi
              ;;
          esac
        fi
        exec {sys.executable} -S {str(launcher)!r} "$0" "$@"
        """,
    )
    return wrapper


_FAKE_CHECKER_CURL_SH = r"""
#!/bin/sh
if [ -n "${CURL_LOG_DIR:-}" ]; then
  if [ "$#" -gt 0 ]; then
    printf '%s\037' "$@" >"$CURL_LOG_DIR/$$.rec"
  else
    : >"$CURL_LOG_DIR/$$.rec"
  fi
fi
for _a in "$@"; do
  if [ "$_a" = "-w" ]; then
    printf '%s' "${FAKE_WEBUI_STATUS:-403}"
    exit "${FAKE_WEBUI_EXIT:-0}"
  fi
done
printf '%s\n' "${FAKE_HOST_IP:-198.51.100.10}"
exit "${FAKE_HOST_IPV4_EXIT:-0}"
"""

_FAKE_RUNTIME_CURL_SH = r"""
#!/bin/sh
last=''
for _a in "$@"; do
  if [ "$_a" = "-w" ]; then
    printf '403'
    exit 0
  fi
  last=$_a
done
case "$last" in
  http://127.0.0.1:*) exit 7 ;;
esac
printf '198.51.100.10\n'
"""

_FAKE_SLEEP_SH = r"""
#!/bin/sh
case "${1:-}" in
  ''|*[!0-9]*) exec /bin/sleep "$@" ;;
esac
if [ "$1" -gt 30 ]; then
  exec /bin/sleep "$@"
fi
if [ -n "${FAKE_CLOCK_FILE:-}" ] && [ -r "$FAKE_CLOCK_FILE" ]; then
  now=$(cat "$FAKE_CLOCK_FILE" 2>/dev/null || printf '1700000000')
  tmp="${FAKE_CLOCK_FILE}.$$"
  printf '%s\n' "$((now + $1))" >"$tmp"
  mv -f "$tmp" "$FAKE_CLOCK_FILE"
fi
exit 0
"""

_FAKE_DATE_SH = r"""
#!/bin/sh
if [ "${1:-}" = "+%s" ] && [ -n "${FAKE_CLOCK_FILE:-}" ] &&
  [ -r "$FAKE_CLOCK_FILE" ]; then
  cat "$FAKE_CLOCK_FILE"
  exit 0
fi
if [ "${1:-}" = "-u" ] && [ "${2:-}" = "+%Y-%m-%dT%H:%M:%SZ" ]; then
  printf '2026-01-01T00:00:00Z\n'
  exit 0
fi
exec /bin/date "$@"
"""

_FAKE_SPAWN_DATE_SH = r"""
#!/bin/sh
if [ -f "$FAKE_DATE_STATE" ]; then
  printf '101\n'
else
  printf 'called' >"$FAKE_DATE_STATE"
  printf '100\n'
fi
"""


def install_fake_runtime_curl(fake_bin: Path) -> None:
    _symlink_cached(fake_bin, "curl", "fake-runtime-curl.sh", _FAKE_RUNTIME_CURL_SH)


def install_fake_podman(fake_bin: Path) -> None:
    wrapper = _ensure_cached_fake_engine()
    # Every fixture intercepts both engines and the standalone provider so a
    # routing bug cannot fall through to an installed live Docker binary.
    for name in ("podman", "docker", "docker-compose"):
        target = fake_bin / name
        target.unlink(missing_ok=True)
        target.symlink_to(wrapper)


def build_start_stack_project(root: Path) -> Path:
    """A self-contained copy of the startup scripts and the files they require."""
    project = root / "project"
    project.mkdir()
    copy_project_files(project, "start-stack.sh", "stack-compose.sh")

    downloads = project / "downloads"
    downloads.mkdir()
    env_file = project / ".env"
    env_file.write_text(f"DOWNLOADS_PATH={downloads}\n")
    env_file.chmod(0o600)

    secrets = project / "secrets"
    secrets.mkdir(mode=0o700)
    secrets.chmod(0o700)
    key = secrets / "wireguard_private_key"
    key.write_text("test-key\n")
    key.chmod(0o600)

    defaults = project / "qbittorrent/defaults"
    defaults.mkdir(parents=True)
    shutil.copy2(
        REPO / "qbittorrent/defaults/qBittorrent.conf",
        defaults / "qBittorrent.conf",
    )
    shutil.copy2(
        REPO / "qbittorrent/sync-trackers.sh",
        project / "qbittorrent/sync-trackers.sh",
    )
    (project / "compose.yaml").write_text("name: gluetun-stack\nservices: {}\n")
    return project


# What the faked `compose config` reports as currently in effect, so a run that
# asks for anything else counts as a changed selection.
EFFECTIVE_COMPOSE_CONFIG = {
    "services": {
        "gluetun": {
            "environment": {
                "VPN_PORT_FORWARDING": "on",
                "PORT_FORWARD_ONLY": "on",
                "SECURE_CORE_ONLY": "off",
                "SERVER_COUNTRIES": "Switzerland",
            }
        }
    }
}


class ScriptTestCase(unittest.TestCase):
    def temporary_directory(self) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        return Path(temporary.name)

    def lines(self, path: Path) -> list[str]:
        return path.read_text().splitlines() if path.exists() else []


def monitor_environment(root: Path) -> dict[str, str]:
    return {
        **os.environ,
        "PATH": f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "PODMAN_LOG": str(root / "podman.jsonl"),
        "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
        "CHECK_LOG": str(root / "check.log"),
        "STOP_LOG": str(root / "stop.log"),
        "MONITOR_TICK_SECONDS": "1",
        "MONITOR_MIN_CHECK_INTERVAL_SECONDS": "0",
        "MONITOR_MAX_TICKS": "1",
        "MONITOR_BACKSTOP_SECONDS": "0",
        "MONITOR_ALERT_COMMAND": ":",
    }


MMDB_METADATA_MARKER = b"\xab\xcd\xefMaxMind.com"


def mmdb_control(type_id: int, size: int) -> bytes:
    if size < 29:
        size_field, extra = size, b""
    elif size < 285:
        size_field, extra = 29, bytes([size - 29])
    else:
        size_field, extra = 30, (size - 285).to_bytes(2, "big")
    if type_id < 8:
        return bytes([(type_id << 5) | size_field]) + extra
    # Extended types put zero in the control byte's type field and carry the
    # real type, biased by 7, in the byte that follows.
    return bytes([size_field, type_id - 7]) + extra


def mmdb_encode(value: object) -> bytes:
    if isinstance(value, str):
        raw = value.encode()
        return mmdb_control(2, len(raw)) + raw
    if isinstance(value, bool):
        return mmdb_control(14, int(value))
    if isinstance(value, int):
        width = (value.bit_length() + 7) // 8
        return mmdb_control(6, width) + value.to_bytes(width, "big")
    if isinstance(value, float):
        return mmdb_control(3, 8) + struct.pack(">d", value)
    if isinstance(value, dict):
        body = b"".join(mmdb_encode(k) + mmdb_encode(v) for k, v in value.items())
        return mmdb_control(7, len(value)) + body
    if isinstance(value, list):
        return mmdb_control(11, len(value)) + b"".join(mmdb_encode(v) for v in value)
    raise TypeError(f"unsupported MMDB value: {value!r}")


def build_mmdb(
    record: dict[str, object], database_type: str = "DB-IP-City-Lite"
) -> bytes:
    """A one-node IPv4 database in which every address resolves to `record`."""
    node_count = 1
    # A record value above node_count is a data-section offset expressed as
    # node_count + 16 + offset; both branches point at offset 0.
    branch = (node_count + 16).to_bytes(3, "big")
    metadata = {
        "binary_format_major_version": 2,
        "binary_format_minor_version": 0,
        "build_epoch": 1700000000,
        "database_type": database_type,
        "description": {"en": "synthetic test database"},
        "ip_version": 4,
        "languages": ["en"],
        "node_count": node_count,
        "record_size": 24,
    }
    return (
        branch * 2
        + b"\x00" * 16
        + mmdb_encode(record)
        + MMDB_METADATA_MARKER
        + mmdb_encode(metadata)
    )


class CheckerFixture(ScriptTestCase):
    """Runs check-connection.sh against fake podman and curl."""

    def run_connection_checker(
        self, ports: str, *, project: Path | None = None, **extra_env: str
    ) -> CheckerRun:
        # project, when given, is a self-contained copy of the checker and the
        # files it sources, so a test can control the .env sitting next to it
        # instead of the operator's git-ignored one.
        if project is None:
            project = self.temporary_directory() / "project"
            project.mkdir()
            copy_project_files(project, "check-connection.sh", "stack-compose.sh")
            (project / ".env").write_text("TZ=Europe/Berlin\n")
        checker = project / "check-connection.sh"
        root = self.temporary_directory()
        fake_bin = root / "bin"
        fake_bin.mkdir()
        install_fake_podman(fake_bin)
        podman_log = root / "podman.jsonl"
        curl_log_dir = root / "curl-calls"
        curl_log_dir.mkdir()
        _symlink_cached(fake_bin, "curl", "fake-checker-curl.sh", _FAKE_CHECKER_CURL_SH)
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(podman_log),
                "CURL_LOG_DIR": str(curl_log_dir),
                "FAKE_PORTS": ports,
                "GEOIP_DB_PATH": str(root / "missing.mmdb"),
                # Absent unless a test supplies one, so these runs never depend
                # on the git-ignored catalog Gluetun writes.
                "PROTON_CATALOG_PATH": str(root / "missing-catalog.json"),
            }
        )
        env.update(extra_env)
        result = subprocess.run(
            ["/bin/sh", str(checker)],
            cwd=checker.parent,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        curl_calls: list[list[str]] = []
        for entry in sorted(curl_log_dir.iterdir()):
            raw_call = entry.read_text()
            curl_calls.append(raw_call.split("\x1f")[:-1] if raw_call else [])
        return CheckerRun(
            result=result,
            curl_calls=curl_calls,
            podman_calls=[entry["argv"] for entry in read_json_lines(podman_log)],
        )

    def assert_emergency_shutdown(self, run: CheckerRun) -> None:
        """Every service stopped immediately, and the project was removed."""
        output = run.result.stdout + run.result.stderr
        self.assertEqual(run.result.returncode, 3, output)
        # Reverse dependency order, and `-t 0` so qBittorrent's 30-minute
        # graceful window cannot hold the leak open.
        self.assertIn(
            ["stop", "-t", "0", "qbt-id", "sync-id", "gluetun-id"],
            [call for call in run.podman_calls if call and call[0] == "stop"],
        )
        self.assertTrue(
            any("down" in call for call in run.podman_calls),
            "the leak shutdown must also remove the Compose project",
        )


class MonitorFixture(ScriptTestCase):
    """Monitor, startup-spawn, and teardown projects with stubbed collaborators."""

    def build_monitor_project(self, root: Path) -> Path:
        project = root / "project"
        fake_bin = root / "bin"
        project.mkdir()
        fake_bin.mkdir()
        copy_project_files(project, "monitor-stack.sh", "stack-compose.sh")
        env_file = project / ".env"
        env_file.write_text("TZ=Europe/Berlin\n")
        env_file.chmod(0o600)
        # The checker and the teardown are stubs because the monitor's own
        # behaviour under test is *which* of them it invokes, and with what.
        write_executable(
            project / "check-connection.sh",
            "#!/bin/sh\n"
            'printf "check\\n" >>"$CHECK_LOG"\n'
            '[ -z "${CHECK_PID_FILE:-}" ] || printf "%s\\n" "$$" >"$CHECK_PID_FILE"\n'
            '[ -z "${FAKE_CHECK_SLEEP:-}" ] || sleep "$FAKE_CHECK_SLEEP"\n'
            'exit "${FAKE_CHECK_EXIT:-0}"\n',
        )
        write_executable(
            project / "stop-stack.sh",
            "#!/bin/sh\n"
            'printf "stop-stack %s\\n" "$*" >>"$STOP_LOG"\n'
            'exit "${FAKE_STOP_EXIT:-0}"\n',
        )
        return project

    def run_monitor(
        self,
        project: Path,
        fake_bin: Path,
        root: Path,
        *,
        virtual_clock: bool = True,
        **extra_env: str,
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        if virtual_clock:
            clock_file = root / ".fake-clock"
            if not clock_file.exists():
                clock_file.write_text("1700000000\n")
            if not (fake_bin / "sleep").exists():
                _symlink_cached(fake_bin, "sleep", "fake-sleep.sh", _FAKE_SLEEP_SH)
            if not (fake_bin / "date").exists():
                _symlink_cached(fake_bin, "date", "fake-date.sh", _FAKE_DATE_SH)
            env["FAKE_CLOCK_FILE"] = str(clock_file)
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
                "CHECK_LOG": str(root / "check.log"),
                "STOP_LOG": str(root / "stop.log"),
                "MONITOR_TICK_SECONDS": "1",
                "MONITOR_MIN_CHECK_INTERVAL_SECONDS": "0",
                "MONITOR_MAX_TICKS": "3",
            }
        )
        env.update(extra_env)
        return subprocess.run(
            ["/bin/sh", str(project / "monitor-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=90,
        )

    def spawn_stand_in(self, script: Path) -> subprocess.Popen[bytes]:
        """A live process for the lock to point at, reaped however the test ends."""
        process = subprocess.Popen([str(script)])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def claim_monitor_lock(self, project: Path, pid: int) -> Path:
        """Record `pid` in the lock exactly the way monitor-stack.sh does.

        Through the shared helper rather than by hand: the recorded process
        start time is half of the identity check, and a test that wrote its own
        would stop exercising the comparison it exists to pin.
        """
        lock_dir = project / ".monitor/lock"
        lock_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["/bin/sh", "-c", f". ./lib/monitor-lock.sh && monitor_lock_record {pid}"],
            cwd=project,
            check=True,
        )
        return lock_dir

    def install_changing_route(self, fake_bin: Path) -> None:
        # The first call describes one default route, every later call another,
        # so a host-network change lands deterministically between two ticks.
        write_executable(
            fake_bin / "route",
            r"""
            #!/usr/bin/env python3
            import os
            import sys
            from pathlib import Path

            if "-inet6" in sys.argv[1:]:
                output = os.environ.get("FAKE_IPV6_ROUTE_OUTPUT", "")
                if output:
                    print(output)
                raise SystemExit(0)

            counter = Path(os.environ["ROUTE_COUNTER"])
            seen = len(counter.read_text().splitlines()) if counter.exists() else 0
            with counter.open("a") as handle:
                handle.write("x\n")
            if seen < int(os.environ.get("ROUTE_CHANGES_AFTER", "1")):
                print("   interface: en0")
                print("       gateway: 192.168.0.1")
            else:
                print("   interface: en1")
                print("       gateway: 10.0.0.1")
            """,
        )

    def monitor_sequence(self, root: Path, sequence: list[dict]) -> dict[str, str]:
        path = root / "sequence.json"
        path.write_text(json.dumps(sequence))
        return {
            "FAKE_MONITOR_SEQUENCE": str(path),
            "FAKE_MONITOR_TICK_FILE": str(root / "ticks"),
        }

    def route_sequence(self, root: Path):
        sequence = self.monitor_sequence(root, [{}, {}, {}, {}])
        write_executable(
            root / "bin/route",
            """
            #!/usr/bin/env python3
            import os
            from pathlib import Path
            tick = int(Path(os.environ["FAKE_MONITOR_TICK_FILE"]).read_text())
            print("interface: en1" if tick == 2 else "interface: en0")
        """,
        )
        return sequence

    # A stand-in that takes the lock the way the real monitor does and then
    # stays alive: start-stack.sh confirms the watcher it reports rather than
    # assuming the spawn worked, so a monitor fixture has to hold the lock.
    LIVE_MONITOR: ClassVar[str] = (
        "#!/bin/sh\n"
        'printf "monitor\\n" >>"$ORDER_LOG"\n'
        ". ./lib/monitor-lock.sh\n"
        'mkdir -p "$monitor_lock_dir"\n'
        'monitor_lock_record "$$"\n'
        ': >"$monitor_ready_file"\n'
        "trap 'rm -rf \"$monitor_lock_dir\"' EXIT\n"
        "sleep 3\n"
    )

    def build_spawn_project(
        self, root: Path, monitor_script: str
    ) -> tuple[Path, dict[str, str], Path]:
        """A start-stack project whose every step but the monitor is a stub."""
        fake_bin = root / "bin"
        fake_bin.mkdir()
        project = build_start_stack_project(root)
        order_log = root / "order.log"
        write_executable(project / "update-geoip.sh", "#!/bin/sh\nexit 0\n")
        write_executable(
            project / "check-connection.sh",
            '#!/bin/sh\nprintf "check\\n" >>"$ORDER_LOG"\nexit 0\n',
        )
        write_executable(project / "monitor-stack.sh", monitor_script)
        write_executable(
            project / "stop-stack.sh",
            '#!/bin/sh\nprintf "rollback\\n" >>"$ORDER_LOG"\nexit 0\n',
        )
        install_fake_podman(fake_bin)
        _symlink_cached(fake_bin, "date", "fake-spawn-date.sh", _FAKE_SPAWN_DATE_SH)
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_COMPOSE_CONFIG": json.dumps(EFFECTIVE_COMPOSE_CONFIG),
                "FAKE_DATE_STATE": str(root / "date-state"),
                "ORDER_LOG": str(order_log),
                "STARTUP_TIMEOUT_SECONDS": "1",
            }
        )
        return project, env, order_log

    def prepare_stop(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        shutil.copy2(REPO / "stop-stack.sh", project / "stop-stack.sh")
        (project / "compose.yaml").write_text("name: gluetun-stack\nservices: {}\n")
        _symlink_cached(
            root / "bin", "curl", "fake-curl-exit7.sh", "#!/bin/sh\nexit 7\n"
        )
        env = monitor_environment(root)
        env["FAKE_COMPOSE_DOWN_MARKER"] = str(root / "down")
        return root, project, env


class PreflightFixture(ScriptTestCase):
    """CHECK_ONLY=1 start-stack.sh runs against a disposable project."""

    def run_preflight(self, project: Path, fake_bin: Path, **extra_env: str):
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(project.parent / "podman.jsonl"),
                "FAKE_COMPOSE_CONFIG": json.dumps(EFFECTIVE_COMPOSE_CONFIG),
                # Stop before any container is created; the rewrite happens
                # during the preflight, ahead of the transaction.
                "CHECK_ONLY": "1",
            }
        )
        env.update(extra_env)
        return subprocess.run(
            ["/bin/sh", str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def prepared_project(self) -> tuple[Path, Path]:
        root = self.temporary_directory()
        fake_bin = root / "bin"
        fake_bin.mkdir()
        install_fake_podman(fake_bin)
        return build_start_stack_project(root), fake_bin


class TrackerSyncFixture(ScriptTestCase):
    """Runs sync-trackers.sh once against fake wget and timeout."""

    def run_sync(self, tracker_list: str, **extra_env: str):
        root = self.temporary_directory()
        fake_bin = root / "bin"
        fake_bin.mkdir()
        (root / "trackers.txt").write_bytes(tracker_list.encode())
        write_executable(
            fake_bin / "timeout",
            r"""
            #!/usr/bin/env python3
            import os
            import sys

            # Drop `-k <seconds>` and the duration, then run what is left.
            args = sys.argv[1:]
            while args and args[0].startswith("-"):
                args.pop(0)
                if args:
                    args.pop(0)
            if args:
                args.pop(0)
            os.execvp(args[0], args)
            """,
        )
        write_executable(
            fake_bin / "wget",
            r"""
            #!/usr/bin/env python3
            import json
            import os
            import sys
            import urllib.parse
            from pathlib import Path

            args = sys.argv[1:]
            with open(os.environ["WGET_LOG"], "a") as handle:
                handle.write(json.dumps(args) + "\n")

            url = args[-1]
            output = args[args.index("-O") + 1] if "-O" in args else None
            post_file = next(
                (a[len("--post-file="):] for a in args
                 if a.startswith("--post-file=")),
                None,
            )
            state = Path(os.environ["PREFERENCES_STATE"])

            if post_file is not None:
                # Echo the applied preferences back, the way qBittorrent would.
                posted = Path(post_file).read_text()
                state.write_text(urllib.parse.parse_qs(posted)["json"][0])
            elif url.endswith("/api/v2/app/preferences"):
                body = os.environ.get(
                    "FAKE_PREFERENCES_READBACK",
                    state.read_text() if state.exists() else "{}",
                )
                if output and output != "-":
                    Path(output).write_text(body)
                else:
                    sys.stdout.write(body)
            elif url.endswith("/api/v2/app/version"):
                if output and output != "-":
                    Path(output).write_text("5.2.3")
                else:
                    sys.stdout.write("5.2.3")
            else:
                sys.stdout.buffer.write(
                    Path(os.environ["TRACKER_FIXTURE"]).read_bytes()
                )
            """,
        )
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "WGET_LOG": str(root / "wget.jsonl"),
                "TRACKER_FIXTURE": str(root / "trackers.txt"),
                "PREFERENCES_STATE": str(root / "preferences.json"),
                "TRACKERS_URL": "https://trackers.example/list.txt",
                "TRACKERS_SYNC_RUN_ONCE": "1",
            }
        )
        env.update(extra_env)
        result = subprocess.run(
            ["/bin/sh", str(REPO / "qbittorrent/sync-trackers.sh")],
            cwd=root,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        return result, read_json_lines(root / "wget.jsonl")

    def posted_preferences(self, calls: list[list[str]]) -> list[str]:
        return [
            argument
            for call in calls
            for argument in call
            if argument.startswith("--post-file=")
        ]


class GeoIpFixture(ScriptTestCase):
    """Synthetic MMDB files and lookups through lib/geoip-lookup.py."""

    CITY_RECORD: ClassVar[dict[str, object]] = {
        "city": {"names": {"en": "Testville"}},
        "subdivisions": [{"names": {"en": "Test Province"}}],
        "country": {"names": {"en": "Testland"}},
        "location": {"latitude": 1.5, "longitude": 2.5},
    }

    def write_database(self, content: bytes) -> Path:
        database = self.temporary_directory() / "test.mmdb"
        database.write_bytes(content)
        return database

    def run_lookup(self, database: Path, *arguments: str):
        return subprocess.run(
            [sys.executable, str(LIB / "geoip-lookup.py"), str(database), *arguments],
            cwd=REPO,
            text=True,
            capture_output=True,
            check=False,
        )
