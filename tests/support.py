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
from typing import Any, ClassVar, NamedTuple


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
import stack_helpers as HELPERS  # noqa: E402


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
    for compose_src in sorted(REPO.glob("compose*.yaml")):
        if compose_src.name == "compose.yaml" and "compose.yaml" in names:
            continue
        if compose_src.name == "compose.yaml":
            continue
        shutil.copy2(compose_src, project / compose_src.name)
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
    if path.is_symlink():
        path.unlink()
    path.write_text(textwrap.dedent(content).lstrip())
    path.chmod(0o755)


def read_json_lines(path: Path) -> list[Any]:
    """Decode fake logs. Engine entries are objects and wget entries are arrays."""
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
        elif indent == 6 and key == "networks" and ":" in stripped:
            net_name = stripped.partition(":")[0].strip()
            items = service.get(key)
            if not isinstance(items, list):
                items = []
                service[key] = items
            items.append(net_name)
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


# Security-relevant image defaults shared by both pinned Linux architectures.
# Keep these independent of the checker so drift is visible on an image bump.
GLUETUN_IMAGE_DEFAULTS = {
    "FIREWALL_ENABLED_DISABLING_IT_SHOOTS_YOU_IN_YOUR_FOOT": "on",
    "FIREWALL_OUTBOUND_SUBNETS": "",
    "FIREWALL_INPUT_PORTS": "",
    "FIREWALL_VPN_INPUT_PORTS": "",
    "EXTRA_SUBNETS": "",
    "VPN_SERVICE_PROVIDER": "pia",
    "VPN_TYPE": "openvpn",
    "VPN_INTERFACE": "tun0",
    "DNS_SERVER": "on",
    "DNS_KEEP_NAMESERVER": "off",
    "DNS_ADDRESS": "127.0.0.1",
    "DNS_UPSTREAM_RESOLVER_TYPE": "DoT",
    "DNS_UPSTREAM_RESOLVERS": "cloudflare",
    "DNS_UPSTREAM_PLAIN_ADDRESSES": "",
    "DNS_UPSTREAM_IPV6": "off",
    "BLOCK_MALICIOUS": "on",
    "BLOCK_ADS": "off",
    "BLOCK_SURVEILLANCE": "off",
    "HTTPPROXY": "",
    "SHADOWSOCKS": "off",
    "SOCKS5_ENABLED": "off",
    "VERSION_INFORMATION": "on",
    "UPDATER_PERIOD": "0",
    "HTTP_CONTROL_SERVER_ADDRESS": ":8000",
    "HTTP_CONTROL_SERVER_AUTH_CONFIG_FILEPATH": "/gluetun/auth/config.toml",
    "HTTP_CONTROL_SERVER_AUTH_DEFAULT_ROLE": "{}",
}


def _resolve_compose_default(raw: str) -> str:
    val = raw.strip('"')
    if val.startswith("${") and val.endswith("}") and ":-" in val:
        return val.split(":-", 1)[1][:-1]
    return val


def gluetun_environment() -> dict[str, str]:
    overrides = compose_environment(REPO / "compose.yaml", "gluetun")
    overrides.update(compose_environment(REPO / "compose.qbittorrent.yaml", "gluetun"))
    return {
        key: _resolve_compose_default(overrides.get(key, value))
        for key, value in GLUETUN_IMAGE_DEFAULTS.items()
    }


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
import io
import json
import os
import sys
import threading

_ENGINE_LOCK = threading.Lock()

TUN0_LINK_LOCAL = "fe80::2056:a4ff:fe03:1d"

TCP_HEADER = ("  sl  local_address rem_address   st tx_queue rx_queue"
              " tr tm->when retrnsmt   uid  timeout inode")
TCP6_HEADER = ("  sl  local_address                         "
               "remote_address                        st tx_queue"
               " rx_queue tr tm->when retrnsmt   uid  timeout inode")

DEFAULT_IPTABLES_RULES = (
    "-P INPUT DROP\n"
    "-P FORWARD DROP\n"
    "-P OUTPUT DROP\n"
    "-A INPUT -i lo -j ACCEPT\n"
    "-A INPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT\n"
    "-A INPUT -d 172.18.0.0/16 -i eth0 -j ACCEPT\n"
    "-A OUTPUT -o lo -j ACCEPT\n"
    "-A OUTPUT ! -o tun0 -p tcp -m tcp --dport 53 -j DROP\n"
    "-A OUTPUT ! -o tun0 -p udp -m udp --dport 53 -j DROP\n"
    "-A OUTPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT\n"
    "-A OUTPUT -s 172.18.0.2/32 -d 172.18.0.0/16 -o eth0 -j ACCEPT\n"
    "-A OUTPUT -d 185.159.157.10/32 -o eth0 -p udp -m udp --dport 51820 -j ACCEPT\n"
    "-A OUTPUT -o tun0 -j ACCEPT"
)

DEFAULT_IP6TABLES_RULES = (
    "-P INPUT DROP\n"
    "-P FORWARD DROP\n"
    "-P OUTPUT DROP\n"
    "-A INPUT -i lo -j ACCEPT\n"
    "-A INPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT\n"
    "-A INPUT -d ff02::1:ff00:0/104 -i eth0 -j ACCEPT\n"
    "-A INPUT -d fe80::/64 -i eth0 -j ACCEPT\n"
    "-A OUTPUT -o lo -j ACCEPT\n"
    "-A OUTPUT ! -o tun0 -p tcp -m tcp --dport 53 -j DROP\n"
    "-A OUTPUT ! -o tun0 -p udp -m udp --dport 53 -j DROP\n"
    "-A OUTPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT\n"
    "-A OUTPUT -d ff02::1:ff00:0/104 -o eth0 -j ACCEPT"
)


def _make_path_cls(cwd):
    class Path:
        def __init__(self, value):
            raw = str(value)
            if raw and not os.path.isabs(raw):
                raw = os.path.join(cwd, raw)
            self._path = raw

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

    return Path


def run_fake_engine(argv, env, stdout, stderr, cwd=None):
    try:
        with _ENGINE_LOCK:
            return _run_fake_engine_locked(
                argv, env, stdout, stderr, cwd or os.getcwd()
            )
    except SystemExit as exc:
        code = exc.code
        return 0 if code is None else (int(code) if isinstance(code, int) else 1)


def _run_fake_engine_locked(argv, env, stdout, stderr, cwd):
    import ipaddress

    Path = _make_path_cls(cwd)

    def out_print(*values, file=None):
        print(*values, file=stdout if file is None else file)

    def listen_address_for(tun0_address):
        listen_address = env.get("FAKE_BT_LISTEN_ADDRESS", tun0_address)
        appears_after = env.get("FAKE_BT_LISTEN_AFTER")
        if appears_after:
            counter = Path(env["FAKE_BT_COUNTER"])
            seen = len(counter.read_text().splitlines()) if counter.exists() else 0
            with counter.open("a") as handle:
                handle.write("x\n")
            if seen < int(appears_after):
                return env.get("FAKE_BT_LISTEN_FIRST", "")
        return listen_address

    def socket_rows(family, tun0_address, listen_address, *, udp=False):
        state_hex = "07" if udp else "0A"
        sockets = (
            []
            if udp
            else [
                ("0.0.0.0", 8080),
                (env.get("FAKE_CONTROL_LISTEN_ADDRESS", "127.0.0.1"), 8000),
            ]
        )
        if not env.get("FAKE_NO_DNS_PORT_53"):
            key = "FAKE_DNS_UDP_ADDRESS" if udp else "FAKE_DNS_TCP_ADDRESS"
            sockets.append((env.get(key, "127.0.0.1"), 53))
        eff_addr = (
            env.get("FAKE_BT_UDP_LISTEN_ADDRESS", listen_address)
            if udp
            else ("" if env.get("FAKE_BT_NO_TCP") else listen_address)
        )
        if eff_addr:
            port = int(env.get("FAKE_BT_LISTEN_PORT", "6881"))
            sockets.append((eff_addr, port))
            if tun0_address and eff_addr == tun0_address:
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
                "%4d: %s:%04X %s:0000 %s 00000000:00000000 00:00000000"
                " 00000000     0        0 %d 1 0000000000000000 100 0 0 10 0"
                % (index, local, port, "0" * len(local), state_hex, 600000 + index)
            )
        return rows

    def inspect_state(container):
        state = {
            "running": True,
            "health": "healthy",
            "restart_count": 0,
            "started_at": "2026-01-01T00:00:00Z",
        }
        source = env.get("FAKE_INSPECT_STATE_FILE")
        after = env.get("FAKE_INSPECT_STATE_AFTER_FILE")
        threshold = env.get("FAKE_INSPECT_MUTATE_AFTER")
        if after and threshold:
            counter = Path(env["FAKE_INSPECT_COUNTER"])
            seen = len(counter.read_text().splitlines()) if counter.exists() else 0
            if seen + 1 >= int(threshold):
                source = after
            with counter.open("a") as handle:
                handle.write("x\n")
        if source:
            state.update(json.loads(Path(source).read_text()).get(container, {}))
        state.update(tick_state.get(container, {}))
        return state

    invoked_path = argv[1]
    raw_args = argv[2:]
    engine = os.path.basename(invoked_path)
    args = list(raw_args)
    target = None
    while args and args[0] in (
        "--context", "--connection", "--host", "-H", "--url", "--identity"
    ):
        if args[0] != "--identity":
            target = args[1]
        args = args[2:]
    if engine == "docker-compose":
        target = env.get("DOCKER_CONTEXT")
        args.insert(0, "compose")
    elif engine == "podman" and target is None:
        target = env.get("CONTAINER_CONNECTION") or env.get(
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
        "routing_env": {name: env.get(name) for name in routing_names},
    }
    metadata = (
        args[:3] == ["system", "connection", "list"]
        or args[:2] in (["context", "inspect"], ["context", "ls"])
        or args[:2] == ["compose", "version"]
        or args[:2]
        in (["machine", "list"], ["machine", "inspect"], ["machine", "start"])
    )
    if metadata:
        metadata_log = env.get("RUNTIME_METADATA_LOG")
        if metadata_log:
            with Path(metadata_log).open("a") as handle:
                handle.write(json.dumps(record) + "\n")
        failing_marker = env.get("FAKE_METADATA_FAILS_AFTER_ECHO")
        vm_marker = env.get("FAKE_METADATA_FAILS_AFTER_VM")
        if vm_marker and Path(vm_marker).exists():
            return 1
        if failing_marker and Path(failing_marker).exists():
            replacement = env.get("FAKE_ENDPOINT_AFTER_ECHO")
            if not replacement:
                return 1
            env = dict(
                env,
                FAKE_DOCKER_CONTEXTS=json.dumps({"colima": replacement}),
                FAKE_CONNECTIONS=json.dumps([{
                    "Name": "podman-machine-default", "URI": replacement,
                }]),
            )
        if env.get("FAKE_METADATA_OVERSIZED"):
            out_print("x" * 300000)
            return 0
        if args[:3] == ["system", "connection", "list"]:
            connections = json.loads(env.get("FAKE_CONNECTIONS", "null"))
            if connections is None:
                connections = [{
                    "Name": "podman-machine-default", "Default": True,
                    "URI": "ssh://user@127.0.0.1:5555/run/user/501/podman/podman.sock",
                    "Identity": "/tmp/fake-podman-identity",
                }]
            out_print(json.dumps(connections))
        elif args[:2] == ["context", "ls"]:
            if env.get("FAKE_CONTEXT_EXIT"):
                return int(env["FAKE_CONTEXT_EXIT"])
            contexts = json.loads(env.get("FAKE_DOCKER_CONTEXTS", "null"))
            if contexts is None:
                contexts = {
                    cname: "unix:///tmp/" + cname + ".sock"
                    for cname in ("colima", "desktop-linux")
                }
            for cname, ep in contexts.items():
                out_print(json.dumps({"Name": cname, "DockerEndpoint": ep}))
        elif args[:2] == ["context", "inspect"]:
            if env.get("FAKE_CONTEXT_EXIT"):
                return int(env["FAKE_CONTEXT_EXIT"])
            marker = env.get("FAKE_VM_STARTED_MARKER")
            if (
                env.get("FAKE_CONTEXT_ABSENT_UNTIL_MARKER")
                and marker
                and not Path(marker).exists()
            ):
                return 1
            name = args[3] if len(args) > 3 and args[2] == "--" else args[2]
            contexts = json.loads(env.get("FAKE_DOCKER_CONTEXTS", "null"))
            if contexts is None:
                contexts = {
                    cname: "unix:///tmp/" + cname + ".sock"
                    for cname in ("colima", "desktop-linux")
                }
            if name not in contexts:
                return 1
            out_print(json.dumps([{
                "Name": name,
                "Endpoints": {"docker": {"Host": contexts[name],
                                         "SkipTLSVerify": False}},
            }]))
        elif args[:2] == ["machine", "list"]:
            if env.get("FAKE_MACHINE_LIST_EXIT"):
                return int(env["FAKE_MACHINE_LIST_EXIT"])
            out_print(env.get("FAKE_MACHINES", json.dumps([
                {"Name": "podman-machine-default", "Port": 5555},
            ])))
        elif args[:2] == ["machine", "inspect"]:
            if env.get("FAKE_MACHINE_INSPECT_EXIT"):
                return int(env["FAKE_MACHINE_INSPECT_EXIT"])
            marker = env.get("FAKE_VM_STARTED_MARKER")
            if (
                env.get("FAKE_MACHINE_ROOTFUL_AFTER_WAKE")
                and marker
                and Path(marker).exists()
            ):
                out_print(env["FAKE_MACHINE_ROOTFUL_AFTER_WAKE"])
            else:
                out_print(env.get("FAKE_MACHINE_ROOTFUL", "false"))
        elif args[:2] == ["machine", "start"]:
            if env.get("FAKE_MACHINE_START_EXIT"):
                return int(env["FAKE_MACHINE_START_EXIT"])
            marker = env.get("FAKE_VM_STARTED_MARKER")
            if marker and not env.get("FAKE_VM_NEVER_READY"):
                Path(marker).write_text("started\n")
            return 0
        elif args[:2] == ["compose", "version"]:
            if engine == "docker" and env.get("FAKE_COMPOSE_PLUGIN_MISSING"):
                return 1
            version_key = ("FAKE_STANDALONE_VERSION" if engine == "docker-compose"
                           else "FAKE_COMPOSE_VERSION")
            version = env.get(version_key, "2.30.0")
            output = "Docker Compose version v" + version
            if engine == "podman":
                output = env.get("FAKE_PODMAN_COMPOSE_VERSION_OUTPUT", output)
            out_print(version if "--short" in args else output)
        return 0

    tick_state = {}
    sequence_path = env.get("FAKE_MONITOR_SEQUENCE")
    if sequence_path:
        sequence = json.loads(Path(sequence_path).read_text())
        counter = Path(env["FAKE_MONITOR_TICK_FILE"])
        tick = int(counter.read_text()) if counter.exists() else 0
        if args[0] == "compose" and "ps" in args and args[-1] in (
            "trackers-sync",
            "vpn-proxy",
        ):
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
    podman_log_path = Path(env["PODMAN_LOG"])
    with podman_log_path.open("a") as handle:
        record["compose_env"] = {name: env.get(name) for name in controls}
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
    unavailable = env.get("FAKE_RUNTIME_UNREACHABLE", "")
    if unavailable in (engine, engine + ":" + str(target)):
        return 125
    if command == "info":
        marker = env.get("FAKE_VM_STARTED_MARKER")
        marker_ready = bool(marker and Path(marker).exists())
        if marker and not marker_ready:
            return 125
        if env.get("FAKE_INFO_PID_FILE"):
            Path(env["FAKE_INFO_PID_FILE"]).write_text(str(os.getpid()))
        if env.get("FAKE_INFO_SLEEP"):
            import time as _time

            _time.sleep(float(env["FAKE_INFO_SLEEP"]))
        if env.get("FAKE_INFO_EXIT"):
            return int(env["FAKE_INFO_EXIT"])
        if engine == "docker":
            val = (
                env.get("FAKE_INFO_AFTER_WAKE_OS", env.get("FAKE_INFO_OS", "linux"))
                if marker_ready
                else env.get("FAKE_INFO_OS", "linux")
            )
            out_print(val)
        else:
            val = (
                env.get(
                    "FAKE_INFO_AFTER_WAKE_ROOTLESS",
                    env.get("FAKE_INFO_ROOTLESS", "true"),
                )
                if marker_ready
                else env.get("FAKE_INFO_ROOTLESS", "true")
            )
            out_print(val)
    elif command == "version" and "--format" in args and "json" in args:
        if env.get("FAKE_SERVER_VERSION_EXIT"):
            return 1
        ver = env.get("FAKE_SERVER_VERSION", "28.0.0")
        out_print(
            json.dumps(
                {
                    "Client": {"Version": ver},
                    "Server": {"Version": ver},
                }
            )
        )
    elif command == "version" and engine == "docker":
        if env.get("FAKE_SERVER_VERSION_EXIT"):
            return 1
        out_print(env.get("FAKE_SERVER_VERSION", "28.0.0"))
    elif command == "image" and len(args) >= 2 and args[1] == "inspect":
        fmt = args[args.index("--format") + 1] if "--format" in args else ""
        target_ref = args[-1]
        img_state_file = env.get("FAKE_IMAGE_STATE_FILE")
        img_db = {}
        if img_state_file and Path(img_state_file).exists():
            img_db = json.loads(Path(img_state_file).read_text())
        info = img_db.get(target_ref)
        if info is None:
            for val in img_db.values():
                if isinstance(val, dict) and val.get("id") == target_ref:
                    info = val
                    break
        if info is None:
            if env.get("FAKE_IMAGE_INSPECT_ALLOW_MISSING") == "1":
                out_print(f"Error: No such image: {target_ref}", file=stderr)
                return 1
            repo = target_ref.split(":", 1)[0]
            info = {
                "id": "sha256:fake-" + target_ref.replace("/", "-").replace(":", "-"),
                "digests": [repo + "@sha256:" + "0" * 64],
            }
        if fmt == "{{json .RepoDigests}}":
            out_print(json.dumps(info.get("digests", [])))
        else:
            out_print(info.get("id", "") + "\t" + json.dumps(info.get("digests", [])))
    elif command == "tag" and len(args) >= 3:
        src_id, dst_ref = args[1], args[2]
        img_state_file = env.get("FAKE_IMAGE_STATE_FILE")
        if env.get("FAKE_TAG_EXIT"):
            return int(env["FAKE_TAG_EXIT"])
        if img_state_file:
            p = Path(img_state_file)
            img_db = json.loads(p.read_text()) if p.exists() else {}
            found = None
            for val in img_db.get("_history", {}).values():
                if isinstance(val, dict) and val.get("id") == src_id:
                    found = val
                    break
            if found is not None:
                img_db[dst_ref] = found
            else:
                img_db[dst_ref] = {"id": src_id, "digests": []}
            p.write_text(json.dumps(img_db))
    elif command == "stop":
        if "--time" in args or "--timeout" in args:
            out_print("Error: unknown flag for a supported CLI", file=stderr)
            return 125
        if env.get("FAKE_STOP_FAIL_ID") in args:
            out_print("Error: fake stop failure", file=stderr)
            return 125
        if env.get("FAKE_STOP_STALL"):
            import time
            time.sleep(60)
        monitor_pid = env.get("FAKE_MONITOR_PID")
        if monitor_pid:
            import subprocess

            state = subprocess.run(
                ["ps", "-p", monitor_pid, "-o", "state="],
                capture_output=True,
                text=True,
            ).stdout.strip()
            alive = bool(state) and not state.startswith("Z")
            with podman_log_path.open("a") as handle:
                handle.write(
                    json.dumps({"stop_saw_monitor_alive": alive}) + "\n"
                )
    elif command == "compose":
        if engine == "podman" and env.get("FAKE_PODMAN_COMPOSE_CHILD"):
            import subprocess

            _ENGINE_LOCK.release()
            try:
                subprocess.run(
                    [invoked_path, "info", "--format",
                     "{{.Host.Security.Rootless}}"],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    env=env,
                    cwd=cwd,
                )
            finally:
                _ENGINE_LOCK.acquire()
        if "config" in args and "--format" in args:
            config = json.loads(env.get("FAKE_COMPOSE_CONFIG", "{}"))
            if "services" in config:
                environment = config["services"]["gluetun"]["environment"]
                for key in ("VPN_PORT_FORWARDING", "PORT_FORWARD_ONLY",
                            "SECURE_CORE_ONLY", "SERVER_COUNTRIES"):
                    if env.get(key):
                        environment[key] = env[key]
                if "--project-directory" in args:
                    state_root_str = args[args.index("--project-directory") + 1]
                else:
                    state_root_str = os.path.dirname(args[args.index("--file") + 1])
                raw_assets = env.get("STACK_ASSETS_DIR") or state_root_str
                assets_root_str = (
                    raw_assets
                    if os.path.isabs(raw_assets)
                    else os.path.normpath(os.path.join(state_root_str, raw_assets))
                )
                raw_state = env.get("STACK_STATE_DIR") or state_root_str
                state_src_str = (
                    raw_state
                    if os.path.isabs(raw_state)
                    else os.path.normpath(os.path.join(state_root_str, raw_state))
                )
                is_vpn_only = not any(
                    a.endswith("compose.qbittorrent.yaml") for a in args
                )
                is_proxy = any(
                    a.endswith("compose.proxy.yaml") for a in args
                )
                is_watch = any(
                    a.endswith("compose.watch.yaml") for a in args
                )
                is_trackers = any(
                    a.endswith("compose.trackers.yaml") for a in args
                )
                config["services"]["gluetun"].setdefault("volumes", [
                    {"type": "bind", "target": "/gluetun",
                     "source": os.path.join(state_src_str, "state")},
                    {"type": "bind", "target": "/gluetun-control",
                     "source": os.path.join(assets_root_str, "gluetun"),
                     "read_only": True},
                    {"type": "bind", "target": "/iptables/post-rules.txt",
                     "source": os.path.join(assets_root_str, "gluetun/post-rules.txt"),
                     "read_only": True},
                ])
                if not is_vpn_only:
                    config["services"].setdefault("qbittorrent", {})
                    config["services"]["qbittorrent"].setdefault("volumes", [
                        {"type": "bind", "target": "/config",
                         "source": os.path.join(state_src_str, "qbittorrent/config")},
                        {"type": "bind", "target": "/downloads",
                         "source": env.get("FAKE_DOWNLOADS_PATH",
                                           os.path.join(state_root_str, "downloads"))},
                    ])
                    if is_watch:
                        config["services"]["qbittorrent"]["volumes"].append(
                            {"type": "bind", "target": "/watch",
                             "source": (
                                 env.get("FAKE_WATCH_PATH")
                                 or env.get("TORRENT_WATCH_PATH")
                                 or os.path.join(state_root_str, "watch")
                             )}
                        )
                    if is_trackers:
                        config["services"].setdefault("trackers-sync", {})
                        config["services"]["trackers-sync"].setdefault("volumes", [
                            {"type": "bind",
                             "target": "/usr/local/bin/sync-qbittorrent-trackers.sh",
                             "source": os.path.join(
                                 assets_root_str, "qbittorrent/sync-trackers.sh"
                             ),
                             "read_only": True},
                        ])
                    else:
                        config["services"].pop("trackers-sync", None)
                else:
                    config["services"].pop("qbittorrent", None)
                    config["services"].pop("trackers-sync", None)
                secrets_map = config.setdefault("secrets", {
                    "wireguard_private_key": {
                        "file": os.path.join(
                            state_src_str, "secrets/wireguard_private_key"
                        ),
                    }
                })
                if is_proxy:
                    config["services"].setdefault("vpn-proxy", {})
                    config["services"]["vpn-proxy"].setdefault("volumes", [
                        {"type": "bind",
                         "target": "/usr/local/bin/proxy-guard.py",
                         "source": os.path.join(
                             assets_root_str, "gluetun/proxy-guard.py"
                         ),
                         "read_only": True},
                    ])
                    for sec_name in (
                        "proxy_client_user",
                        "proxy_client_password",
                        "proxy_upstream_user",
                        "proxy_upstream_password",
                    ):
                        secrets_map.setdefault(
                            sec_name,
                            {"file": os.path.join(state_src_str, "secrets", sec_name)},
                        )
                    nets_map = config.setdefault("networks", {})
                    nets_map.setdefault("proxy-upstream", {"internal": True})
                    nets_map.setdefault(
                        "vpn-clients",
                        {"name": "gluetun-vpn-clients", "internal": True},
                    )
            out_print(json.dumps(config))
        elif "pull" in args:
            if env.get("FAKE_PULL_EXIT"):
                out_print("Error: fake pull failure", file=stderr)
                return int(env["FAKE_PULL_EXIT"])
            img_state_file = env.get("FAKE_IMAGE_STATE_FILE")
            pull_updates_raw = env.get("FAKE_PULL_UPDATES")
            if img_state_file and pull_updates_raw:
                p = Path(img_state_file)
                img_db = json.loads(p.read_text()) if p.exists() else {}
                history = img_db.setdefault("_history", {})
                updates = json.loads(pull_updates_raw)
                for ref, new_info in updates.items():
                    old_info = img_db.get(ref)
                    if isinstance(old_info, dict) and old_info.get("id"):
                        history[old_info["id"]] = old_info
                    img_db[ref] = new_info
                    if isinstance(new_info, dict) and new_info.get("id"):
                        history[new_info["id"]] = new_info
                p.write_text(json.dumps(img_db))
        elif "down" in args:
            raw_partial = env.get("FAKE_COMPOSE_DOWN_REMOVE_IDS", "")
            partial = [cid for cid in raw_partial.split() if cid]
            if partial:
                removed_containers.update(partial)
                removed_containers_path.write_text(
                    "\n".join(sorted(removed_containers)) + "\n"
                )
            marker = env.get("FAKE_COMPOSE_DOWN_MARKER")
            if marker:
                Path(marker).write_text("down")
            if env.get("FAKE_COMPOSE_DOWN_EXIT"):
                return int(env["FAKE_COMPOSE_DOWN_EXIT"])
        elif "stop" in args:
            if env.get("FAKE_COMPOSE_STOP_EXIT"):
                return int(env["FAKE_COMPOSE_STOP_EXIT"])
            rewrite_target = env.get("FAKE_STOP_REWRITE_QBT_CONF")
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
            if env.get("FAKE_COMPOSE_PS_EXIT"):
                return int(env["FAKE_COMPOSE_PS_EXIT"])
            ps_count_file = env.get("FAKE_COMPOSE_PS_COUNT_FILE")
            ps_calls = 0
            if ps_count_file:
                count_path = Path(ps_count_file)
                ps_calls = int(count_path.read_text()) if count_path.exists() else 0
                ps_calls += 1
                count_path.write_text(str(ps_calls))
            oversized_after = int(env.get("FAKE_COMPOSE_PS_OVERSIZED_AFTER", "0"))
            if env.get("FAKE_COMPOSE_PS_OVERSIZED") and (
                oversized_after == 0 or ps_calls > oversized_after
            ):
                out_print("x" * 300000)
                return 0
            if (
                env.get("FAKE_COMPOSE_PS_REJECT_SERVICE")
                and env["FAKE_COMPOSE_PS_REJECT_SERVICE"] in args
            ):
                return 1
            if env.get("FAKE_COMPOSE_PS_ROWS") and "--format" in args:
                raw_rows = env["FAKE_COMPOSE_PS_ROWS"]
                if engine == "docker":
                    for item in json.loads(raw_rows):
                        out_print(json.dumps(item))
                else:
                    out_print(raw_rows)
                return 0
            if env.get("FAKE_COMPOSE_PS_REJECT_NO_TRUNC") and "--no-trunc" in args:
                return 1
            marker = env.get("FAKE_COMPOSE_DOWN_MARKER")
            missing = env.get("FAKE_PS_MISSING") or (
                marker and Path(marker).exists()
            )
            services = {
                "gluetun": "gluetun-id",
                "qbittorrent": "qbt-id",
                "trackers-sync": "sync-id",
                "vpn-proxy": "proxy-id",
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
                        out_print(json.dumps(row))
                else:
                    out_print(json.dumps(rows))
            elif args[-1] in services:
                out_print(visible.get(args[-1], ""))
            elif not missing:
                out_print(env.get("FAKE_COMPOSE_PROJECT_CONTAINERS", ""))
    elif command == "inspect":
        if env.get("FAKE_INSPECT_EXIT"):
            return int(env["FAKE_INSPECT_EXIT"])
        if tick_state.get("inspect_exit"):
            return int(tick_state["inspect_exit"])
        if args[-1] in removed_containers:
            out_print(f"Error: no such container: {args[-1]}", file=stderr)
            return 1
        if "--format" not in args:
            targets = args[args.index("--") + 1:] if "--" in args else args[1:]
            if not targets:
                out_print("[]")
                return 0
            items = []
            for cid in targets:
                state = inspect_state(cid)
                ports_obj = {}
                if cid == "gluetun-id":
                    pub = env.get("FAKE_PUBLISHED_PORT", "8080/tcp -> 127.0.0.1:8080")
                    for line in pub.splitlines():
                        if "->" in line:
                            cport, host_part = [p.strip() for p in line.split("->", 1)]
                            h_ip, _, h_port = host_part.rpartition(":")
                            ports_obj.setdefault(cport, []).append(
                                {"HostIp": h_ip, "HostPort": h_port}
                            )
                elif cid == "proxy-id":
                    pub = env.get(
                        "FAKE_PROXY_PUBLISHED_PORT",
                        "8888/tcp -> 127.0.0.1:8888",
                    )
                    for line in pub.splitlines():
                        if "->" in line:
                            cport, host_part = [p.strip() for p in line.split("->", 1)]
                            h_ip, _, h_port = host_part.rpartition(":")
                            ports_obj.setdefault(cport, []).append(
                                {"HostIp": h_ip, "HostPort": h_port}
                            )
                items.append(
                    {
                        "Id": cid,
                        "RestartCount": state["restart_count"],
                        "State": {
                            "Running": state["running"],
                            "Status": "running" if state["running"] else "exited",
                            "StartedAt": state["started_at"],
                            "Health": {"Status": state["health"]},
                        },
                        "NetworkSettings": {"Ports": ports_obj},
                    }
                )
            out_print(json.dumps(items))
            return 0
        template = args[args.index("--format") + 1]
        if "com.docker.compose.oneoff" in template:
            labels = json.loads(env.get("FAKE_CONTAINER_LABELS", "{}"))
            targets = (
                args[args.index("--") + 1:]
                if "--" in args
                else args[args.index("--format") + 2:]
            )
            for cid in targets:
                out_print(f"{cid}={labels.get(cid, '')}")
        elif template == "{{.Image}}":
            out_print(env.get("FAKE_GLUETUN_IMAGE", "sha256:fake-gluetun"))
        elif ".State.Status" in template and ".RestartCount" in template:
            targets = (
                args[args.index("--") + 1:]
                if "--" in args
                else args[args.index("--format") + 2:]
            )
            include_id = "{{.Id}}" in template
            img_override = env.get("FAKE_CONTAINER_IMAGE_ID")
            cid_img_map = json.loads(env.get("FAKE_CONTAINER_IMAGES", "{}"))
            for cid in targets:
                state = inspect_state(cid)
                img_id = cid_img_map.get(
                    cid,
                    img_override
                    or env.get("FAKE_GLUETUN_IMAGE", "sha256:fake-gluetun"),
                )
                status_str = "running" if state["running"] else "exited"
                exit_str = "0" if state["running"] else "1"
                prefix = f"{cid}\t" if include_id else ""
                out_print(
                    f"{prefix}{status_str}\t{str(state['running']).lower()}\t{exit_str}"
                    f"\t0\t{img_id}\t{state['health']}"
                )
        elif "range .HostConfig.Dns" in template:
            if env.get("FAKE_DNS_INSPECT_EXIT"):
                return int(env["FAKE_DNS_INSPECT_EXIT"])
            dns_val = env.get(
                "FAKE_CONTAINER_DNS", env.get("FAKE_DOCKER_DNS", "1.1.1.1")
            )
            if "#SEARCH#" in template:
                search_val = env.get("FAKE_DNS_SEARCH", ".")
                parts = []
                if dns_val:
                    parts.append(dns_val)
                parts.append("#SEARCH#")
                if search_val:
                    parts.append(search_val)
                out_print("\n".join(parts))
            else:
                out_print(dns_val)
        elif "range .Config.Env" in template:
            gluetun_env = {
                **GLUETUN_ENV,
                "VPN_PORT_FORWARDING": "off",
                "PORT_FORWARD_ONLY": "off",
                "SECURE_CORE_ONLY": "off",
            }
            gluetun_env.update(json.loads(env.get("FAKE_GLUETUN_ENV", "{}")))
            for key, value in gluetun_env.items():
                out_print(f"{key}={value}")
        elif "RestartCount" in template:
            if ".State.RestartCount" in template:
                out_print(
                    "Error: template: inspect:1:19: executing \"inspect\" at"
                    " <.State.RestartCount>: can't evaluate field RestartCount"
                    " in type *define.InspectContainerState",
                    file=stderr,
                )
                return 125
            state = inspect_state(args[-1])
            fields = [
                str(state["restart_count"]),
                state["started_at"],
                str(state["running"]).lower(),
            ]
            if ".State.Health.Status" in template:
                fields.append(state["health"])
            out_print("|".join(fields))
        elif ".State.Health.Status" in template:
            out_print(inspect_state(args[-1])["health"])
        elif ".State.Status" in template and ".Config.StopTimeout" in template:
            st = env.get("FAKE_CONTAINER_STATUS", "running")
            ec = env.get("FAKE_CONTAINER_EXIT_CODE", "0")
            tm = env.get("FAKE_STOP_TIMEOUT", "10")
            out_print(f"{st}|{ec}|{tm}")
        elif ".Config.StopTimeout" in template:
            out_print(env.get("FAKE_STOP_TIMEOUT", "10"))
        elif ".State.Status" in template:
            out_print(env.get("FAKE_CONTAINER_STATUS", "running"))
        elif ".State.ExitCode" in template:
            out_print(env.get("FAKE_CONTAINER_EXIT_CODE", "0"))
        elif ".NetworkSettings.Networks" in template:
            target_id = args[-1]
            if target_id == "proxy-id":
                nets = env.get(
                    "FAKE_PROXY_NETS",
                    "gluetun-stack_default\ngluetun-stack_proxy-upstream\ngluetun-vpn-clients",
                )
            else:
                nets = env.get(
                    "FAKE_GLUETUN_NETS",
                    "gluetun-stack_default\ngluetun-stack_proxy-upstream",
                )
            if nets:
                out_print(nets)
        elif ".State.Running" in template:
            out_print(str(inspect_state(args[-1])["running"]).lower())
    elif command == "rm":
        if env.get("FAKE_RM_FAIL_ID") in args:
            return 125
        ids = [arg for arg in args[1:] if not arg.startswith("-")]
        if env.get("FAKE_RM_FAIL_ON_MISSING") and any(
            cid in removed_containers for cid in ids
        ):
            return 1
        removed_containers.update(ids)
        removed_containers_path.write_text(
            "\n".join(sorted(removed_containers)) + "\n"
        )
    elif command == "network" and len(args) > 1 and args[1] == "inspect":
        net_name = args[-1]
        non_internal = set(env.get("FAKE_NON_INTERNAL_NETWORKS", "").split())
        payload = [{"Name": net_name, "Internal": net_name not in non_internal}]
        out_print(json.dumps(payload))
    elif command == "network" and len(args) > 1 and args[1] == "rm":
        names = [arg for arg in args[2:] if not arg.startswith("-")]
        removed_networks.update(names)
        removed_networks_path.write_text(
            "\n".join(sorted(removed_networks)) + "\n"
        )
    elif command in ("ps", "network"):
        failure = env.get("FAKE_LABEL_FAILURE", "")
        if failure and any(failure in argument for argument in args):
            return 125
        if not any(argument.endswith("compose.project=gluetun-stack")
                   for argument in args):
            return 0
        labelled = env.get("FAKE_LABELLED_SERVICES", "").split()
        marker = env.get("FAKE_COMPOSE_DOWN_MARKER")
        if marker and Path(marker).exists():
            labelled = []
        if command == "ps" and not any(
            "compose.service=" in argument for argument in args
        ):
            running_orphans = [
                cid
                for cid in env.get("FAKE_RUNNING_ORPHANS", "").splitlines()
                if cid and cid not in removed_containers
            ]
            containers = [
                cid
                for cid in env.get("FAKE_PROJECT_CONTAINERS", "").splitlines()
                if cid and cid not in removed_containers
            ]
            stopped = env.get("FAKE_PROJECT_CONTAINERS_STOPPED")
            if stopped and "-a" not in args:
                containers = []
            if any("status=running" in arg for arg in args):
                containers = running_orphans or containers
            if not (marker and Path(marker).exists()) and containers:
                out_print("\n".join(containers))
        if command == "network" and len(args) > 1 and args[1] == "ls":
            networks = [
                net
                for net in env.get("FAKE_PROJECT_NETWORKS", "").split()
                if net and net not in removed_networks
            ]
            if not (marker and Path(marker).exists()) and networks:
                out_print("\n".join(networks))
        for argument in args:
            if argument.startswith((
                "label=com.docker.compose.service=",
                "label=io.podman.compose.service=",
            )):
                service = argument.rsplit("=", 1)[1]
                cid = {
                    "gluetun": "gluetun-id",
                    "qbittorrent": "qbt-id",
                    "trackers-sync": "sync-id",
                    "vpn-proxy": "proxy-id",
                }.get(service)
                if service in labelled and cid not in removed_containers:
                    out_print(cid)
    elif command == "port":
        if args[-1] == "proxy-id":
            out_print(env.get("FAKE_PROXY_PORTS", "8888/tcp -> 127.0.0.1:8888"))
        else:
            out_print(env["FAKE_PORTS"])
    elif command == "logs":
        out_print(env.get("FAKE_CONTAINER_LOGS", ""))
    elif command == "run":
        if "--cidfile" in args:
            cid_path = Path(args[args.index("--cidfile") + 1])
            cid_path.write_text("vm-probe-cid\n")
        if env.get("FAKE_METADATA_FAILS_AFTER_VM"):
            Path(env["FAKE_METADATA_FAILS_AFTER_VM"]).write_text("VM ran")
        if env.get("FAKE_ENGINE_IPV4_EXIT"):
            return int(env["FAKE_ENGINE_IPV4_EXIT"])
        out_print(env.get("FAKE_ENGINE_IP", env.get("FAKE_HOST_IP", "198.51.100.10")))
    elif command == "exec":
        joined = " ".join(args)
        tun0_address = env.get("FAKE_TUN0_ADDRESS", "10.2.0.2")
        if args[-2:] == ["readlink", "/proc/self/ns/net"]:
            container = args[1]
            if env.get("FAKE_NAMESPACE_FAILURE") == container:
                return 1
            namespaces = json.loads(env.get("FAKE_NAMESPACES", "{}"))
            default_ns = (
                "net:[4026539999]" if container == "proxy-id" else "net:[4026531234]"
            )
            out_print(namespaces.get(container, default_ns))
        elif "/sys/class/net/tun0/ifindex" in joined:
            if env.get("FAKE_TUNNEL_SIGNATURE_EXIT"):
                return int(env["FAKE_TUNNEL_SIGNATURE_EXIT"])
            out_print(
                tick_state.get(
                    "tunnel_signature",
                    env.get("FAKE_TUNNEL_SIGNATURE", "3|203.0.113.20|6881|"),
                )
            )
        elif "ip -6 route show" in joined:
            routes = env.get(
                "FAKE_IPV6_ROUTES",
                "fe80::/64 dev eth0 proto kernel metric 256 pref medium",
            )
            if joined.endswith("default"):
                routes = "\n".join(
                    line for line in routes.splitlines()
                    if line.startswith("default")
                )
            if routes:
                out_print(routes)
        elif "ip -o addr show" in joined and "/proc/net/tcp" in joined:
            recovery = env.get("FAKE_RECOVER_AFTER_SNAPSHOT")
            if recovery:
                if Path(recovery).exists():
                    env = dict(env, FAKE_NO_DNS_PORT_53="",
                               FAKE_BT_LISTEN_ADDRESS=tun0_address)
                Path(recovery).write_text("seen")
            if env.get("FAKE_SOCKETS_EXIT"):
                return int(env["FAKE_SOCKETS_EXIT"])
            out_print(r"1: lo    inet 127.0.0.1/8 scope host lo\       "
                      r"valid_lft forever preferred_lft forever")
            out_print(r"2: eth0    inet 10.88.0.30/16 brd 10.88.255.255 scope "
                      r"global eth0\       valid_lft forever preferred_lft forever")
            if tun0_address:
                out_print(r"3: tun0    inet %s/32 scope global tun0\       "
                          r"valid_lft forever preferred_lft forever" % tun0_address)
                out_print(r"3: tun0    inet6 %s/64 scope link proto kernel_ll \  "
                          r"     valid_lft forever preferred_lft forever"
                          % TUN0_LINK_LOCAL)
            out_print("\n#SOCKETS")
            listen_address = listen_address_for(tun0_address)
            out_print(TCP_HEADER)
            for row in socket_rows(4, tun0_address, listen_address):
                out_print(row)
            if not env.get("FAKE_NO_TCP6"):
                out_print(TCP6_HEADER)
                for row in socket_rows(6, tun0_address, listen_address):
                    out_print(row)
            if "/proc/net/udp" in joined:
                out_print("\n#UDP")
                out_print(TCP_HEADER)
                for row in socket_rows(4, tun0_address, listen_address, udp=True):
                    out_print(row)
                if not env.get("FAKE_NO_TCP6") and not env.get("FAKE_NO_UDP6"):
                    out_print(TCP6_HEADER)
                    for row in socket_rows(6, tun0_address, listen_address, udp=True):
                        out_print(row)
            if "/etc/resolv.conf" in joined:
                out_print("\n#RESOLV")
                out_print(
                    env.get("FAKE_RESOLV_CONF", "nameserver 127.0.0.1").rstrip("\n")
                )
            if "iptables -S" in joined:
                out_print("\n#IPTABLES")
                out_print(
                    env.get("FAKE_IPTABLES_RULES", DEFAULT_IPTABLES_RULES).rstrip("\n")
                )
                if not env.get("FAKE_NO_IPV6_FIREWALL"):
                    out_print("\n#IP6TABLES")
                    out_print(
                        env.get(
                            "FAKE_IP6TABLES_RULES", DEFAULT_IP6TABLES_RULES
                        ).rstrip("\n")
                    )
        elif "ip -o addr show" in joined:
            out_print(r"1: lo    inet 127.0.0.1/8 scope host lo\       "
                      r"valid_lft forever preferred_lft forever")
            out_print(r"2: eth0    inet 10.88.0.30/16 brd 10.88.255.255 scope "
                      r"global eth0\       valid_lft forever preferred_lft forever")
            if tun0_address:
                out_print(r"3: tun0    inet %s/32 scope global tun0\       "
                          r"valid_lft forever preferred_lft forever" % tun0_address)
                out_print(r"3: tun0    inet6 %s/64 scope link proto kernel_ll \  "
                          r"     valid_lft forever preferred_lft forever"
                          % TUN0_LINK_LOCAL)
        elif "/proc/net/tcp" in joined:
            if env.get("FAKE_SOCKETS_EXIT"):
                return int(env["FAKE_SOCKETS_EXIT"])
            listen_address = listen_address_for(tun0_address)
            out_print(TCP_HEADER)
            for row in socket_rows(4, tun0_address, listen_address):
                out_print(row)
            if not env.get("FAKE_NO_TCP6"):
                out_print(TCP6_HEADER)
                for row in socket_rows(6, tun0_address, listen_address):
                    out_print(row)
        elif "busybox nc -z -w 2 127.0.0.1 53" in joined:
            return int(env.get("FAKE_DNS_PROBE_EXIT", "0"))
        elif "http://127.0.0.1:8000/v1/vpn/status" in joined:
            if env.get("FAKE_CONTROL_EXIT"):
                return int(env["FAKE_CONTROL_EXIT"])
            out_print("  HTTP/1.1 " + env.get("FAKE_CONTROL_STATUS", "401")
                      + " Response\r\n  X-Test: secret-header")
        elif "http://127.0.0.1:8000/v1/publicip/ip" in joined:
            ctrl_exit = env.get(
                "FAKE_CONTROL_PUBLICIP_EXIT", env.get("FAKE_CONTROL_EXIT")
            )
            if ctrl_exit:
                return int(ctrl_exit)
            ctrl_status = env.get(
                "FAKE_CONTROL_PUBLICIP_STATUS",
                env.get("FAKE_CONTROL_STATUS", "401"),
            )
            out_print(
                "  HTTP/1.1 " + ctrl_status + " Response\r\n  X-Test: secret-header"
            )
        elif "/api/v2/app/setPreferences" in joined:
            if env.get("FAKE_SET_PREFERENCES_EXIT"):
                return int(env["FAKE_SET_PREFERENCES_EXIT"])
            pref_log = env.get("FAKE_SET_PREFERENCES_LOG")
            if pref_log:
                with Path(pref_log).open("a") as handle:
                    handle.write(json.dumps(args) + "\n")
        elif "/api/v2/app/preferences" in joined:
            if env.get("FAKE_PREFERENCES_EXIT"):
                return int(env["FAKE_PREFERENCES_EXIT"])
            preferences = {
                "current_network_interface": "tun0",
                "current_interface_address": "",
                "listen_port": 6881,
                "random_port": False,
                "upnp": False,
                "web_ui_upnp": False,
                "encryption": 1,
                "anonymous_mode": True,
                "announce_ip": "",
                "proxy_type": "None",
                "lsd": False,
                "web_ui_csrf_protection_enabled": True,
                "web_ui_clickjacking_protection_enabled": True,
                "web_ui_host_header_validation_enabled": True,
                "web_ui_reverse_proxy_enabled": False,
                "bypass_auth_subnet_whitelist_enabled": False,
                "bypass_local_auth": True,
                "autorun_enabled": False,
                "autorun_on_torrent_added_enabled": False,
                "add_trackers_enabled": True,
                "add_trackers": "udp://tracker-one.example\nudp://tracker-two.example",
            }
            overrides = json.loads(env.get("FAKE_PREFERENCES", "{}"))
            preferences.update(overrides)
            preferences = {k: v for k, v in preferences.items() if v is not None}
            out_print(json.dumps(preferences))
        elif "/tmp/gluetun/forwarded_port" in joined:
            if env.get("FAKE_FORWARDED_PORT_EXIT"):
                return int(env["FAKE_FORWARDED_PORT_EXIT"])
            if not env.get("FAKE_FORWARDED_PORT_MISSING"):
                out_print(env.get("FAKE_FORWARDED_PORT", "6881"))
        elif args[-1:] == [env.get("IPV6_CHECK_URL", "https://api6.ipify.org")]:
            if env.get("FAKE_VPN_IPV6_WGET_EXIT"):
                return int(env["FAKE_VPN_IPV6_WGET_EXIT"])
            if env.get("FAKE_VPN_IPV6"):
                out_print(env["FAKE_VPN_IPV6"])
        elif args[-1:] and args[-1].startswith("http"):
            failing_marker = env.get("FAKE_METADATA_FAILS_AFTER_ECHO")
            if failing_marker:
                Path(failing_marker).write_text("echo answered\n")
            out_print(env.get("FAKE_VPN_IP", "203.0.113.20"))
            return int(env.get("FAKE_VPN_IPV4_EXIT", "0"))
        else:
            out_print(f"Error: unexpected fake exec: {joined}", file=stderr)
            return 125
    return 0


if __name__ == "__main__":
    raise SystemExit(
        run_fake_engine(sys.argv, dict(os.environ), sys.stdout, sys.stderr)
    )
"""


def _start_fake_engine_server(cache: Path, impl_module) -> tuple[Path, Path]:
    import io
    import socketserver
    import threading
    from contextlib import suppress

    helper_lock = threading.Lock()
    short_raw = tempfile.mkdtemp(prefix="gt-", dir="/tmp")
    short_dir = Path(short_raw)
    short_dir.chmod(0o700)
    atexit.register(shutil.rmtree, str(short_dir), True)
    sock_path = short_dir / "e.sock"

    def _fast_verify_endpoint(
        engine: str,
        name: str,
        expected: str,
        clean_env: dict[str, str],
        err_buf: io.StringIO,
        cwd: str,
    ) -> int:
        if engine not in ("podman", "docker"):
            print("Runtime: runtime must be podman or docker", file=err_buf)
            return 2
        if HELPERS.RUNTIME_NAME.fullmatch(name) is None:
            print("Runtime: invalid runtime target name", file=err_buf)
            return 2
        meta_cmd = (
            ["podman", "system", "connection", "list", "--format", "json"]
            if engine == "podman"
            else ["docker", "context", "inspect", "--", name]
        )
        m_out, m_err = io.StringIO(), io.StringIO()
        m_status = impl_module.run_fake_engine(
            ["fake-engine.py", *meta_cmd], clean_env, m_out, m_err, cwd
        )
        m_raw = m_out.getvalue().encode("utf-8", errors="surrogateescape")
        if len(m_raw) > 262144:
            print(
                "stack-helpers: bounded-output: command output exceeds 262144 bytes",
                file=err_buf,
            )
            print(f"Runtime: could not resolve {engine} target {name}", file=err_buf)
            return 2
        if m_status != 0:
            print(f"Runtime: could not resolve {engine} target {name}", file=err_buf)
            return 2
        try:
            records = json.loads(m_raw.decode("utf-8"))
            current = HELPERS.runtime_endpoint(engine, name, records)
        except (UnicodeDecodeError, ValueError, TypeError) as exc:
            detail = (
                "invalid runtime metadata"
                if isinstance(exc, (UnicodeDecodeError, json.JSONDecodeError))
                else str(exc)
            )
            print(f"stack-helpers: runtime-endpoint: {detail}", file=err_buf)
            print(f"Runtime: could not resolve {engine} target {name}", file=err_buf)
            return 2
        if current is None:
            print(f"Runtime: could not resolve {engine} target {name}", file=err_buf)
            return 2
        if current != expected:
            print(
                "Runtime: the selected context/connection now points to another "
                "endpoint; restore the saved target",
                file=err_buf,
            )
            return 3
        return 0

    def _fast_verified_call(
        helper_args: list[str],
        env_dict: dict[str, str],
        out_buf: io.StringIO,
        err_buf: io.StringIO,
        cwd: str,
    ) -> int:
        command = helper_args[0]
        raw = helper_args[1:]
        clean = HELPERS._strip_separator(raw)
        clean_env = dict(env_dict)
        for var_name in HELPERS.ROUTING_ENV_VARS:
            clean_env.pop(var_name, None)
        if command == "verified-engine":
            byte_limit = int(clean[1])
            engine, name, endpoint = clean[2], clean[3], clean[4]
            cmd_args = HELPERS._strip_separator(clean[5:])
            v_status = _fast_verify_endpoint(
                engine, name, endpoint, clean_env, err_buf, cwd
            )
            if v_status != 0:
                return v_status
            if engine == "podman":
                cmd = ["podman", "--connection", name, *cmd_args]
            elif engine == "docker":
                cmd = ["docker", "--context", name, *cmd_args]
            else:
                print("Runtime: no container runtime is selected", file=err_buf)
                return 2
            call_env = clean_env
        else:
            vc_args = list(clean)
            vc_state = None
            vc_assets = None
            while vc_args and vc_args[0] in ("--state-dir", "--assets-dir"):
                opt = vc_args.pop(0)
                val = vc_args.pop(0)
                if opt == "--state-dir":
                    vc_state = val
                else:
                    vc_assets = val
            vc_args = HELPERS._strip_separator(vc_args)
            byte_limit = int(vc_args[1])
            provider, engine, name, endpoint, machine, pdir, efile = vc_args[2:9]
            cmd_args = HELPERS._strip_separator(vc_args[9:])
            effective_state = pdir if vc_state is None else vc_state
            effective_assets = (
                "."
                if vc_assets is None and effective_state == pdir
                else (f"{effective_state}/assets" if vc_assets is None else vc_assets)
            )
            if (
                _fast_verify_endpoint(engine, name, endpoint, clean_env, err_buf, cwd)
                != 0
            ):
                return 2
            env_path = Path(efile) if efile and efile != "/dev/null" else None
            topo_profile, topo_proxy, topo_proxy_port = HELPERS.resolve_stack_topology(
                env_path, environ=env_dict
            )
            topo_socks5, _ = HELPERS.resolve_socks5_config(
                env_path,
                proxy_enabled=topo_proxy,
                proxy_port=topo_proxy_port,
                environ=env_dict,
            )
            topo_watch = HELPERS.resolve_watch_enabled(
                env_path, profile=topo_profile, environ=env_dict
            )
            topo_trackers = HELPERS.resolve_trackers_sync_enabled(
                env_path, profile=topo_profile, environ=env_dict
            )
            topo_mtu = (
                HELPERS.resolve_wireguard_mtu(env_path, environ=env_dict) is not None
            )
            file_args: list[str] = []
            for compose_file in HELPERS.compose_file_paths(
                Path(pdir),
                engine,
                profile=topo_profile,
                proxy_enabled=topo_proxy,
                watch_enabled=topo_watch,
                trackers_sync_enabled=topo_trackers,
                mtu_enabled=topo_mtu,
                socks5_enabled=topo_socks5,
            ):
                file_args.extend(["--file", compose_file])
            base_args = [
                "--project-name",
                "gluetun-stack",
                "--project-directory",
                effective_state,
                *file_args,
                "--env-file",
                efile,
                *cmd_args,
            ]
            if provider == "podman":
                if machine:
                    mi_out, mi_err = io.StringIO(), io.StringIO()
                    mi_status = impl_module.run_fake_engine(
                        [
                            "fake-engine.py",
                            "podman",
                            "machine",
                            "inspect",
                            "--format",
                            "{{.Rootful}}",
                            "--",
                            machine,
                        ],
                        clean_env,
                        mi_out,
                        mi_err,
                        cwd,
                    )
                    mi_raw = mi_out.getvalue().encode("utf-8", errors="surrogateescape")
                    if len(mi_raw) > 262144:
                        print(
                            "stack-helpers: bounded-output: command output exceeds "
                            "262144 bytes",
                            file=err_buf,
                        )
                        return 2
                    if mi_status != 0:
                        return 2
                    if mi_out.getvalue().strip() != "false":
                        print(
                            "Runtime: Podman Compose requires the selected machine to "
                            "forward its rootless socket; verify the machine Rootful "
                            "setting before using Compose",
                            file=err_buf,
                        )
                        return 2
                cmd = ["podman", "--connection", name, "compose", *base_args]
            elif provider == "plugin":
                cmd = ["docker", "--context", name, "compose", *base_args]
            elif provider == "standalone":
                cmd = ["docker-compose", *base_args]
            else:
                print("Runtime: unsupported Compose provider", file=err_buf)
                return 2
            call_env = dict(clean_env)
            for scrub in HELPERS.COMPOSE_SCRUB_VARS:
                call_env.pop(scrub, None)
            call_env["COMPOSE_PROJECT_NAME"] = "gluetun-stack"
            call_env["COMPOSE_IGNORE_ORPHANS"] = "false"
            call_env["COMPOSE_REMOVE_ORPHANS"] = "false"
            call_env["STACK_ASSETS_DIR"] = effective_assets
            call_env["STACK_STATE_DIR"] = effective_state
            if engine == "docker":
                call_env["DOCKER_CONTEXT"] = name
                call_env["DOCKER_HOST"] = endpoint
                call_env["DOCKER_TLS_VERIFY"] = ""
                call_env["DOCKER_CERT_PATH"] = ""
            else:
                call_env["CONTAINER_CONNECTION"] = name
                call_env["DOCKER_CONTEXT"] = ""
                call_env["DOCKER_TLS_VERIFY"] = ""
                call_env["DOCKER_CERT_PATH"] = ""

        c_out, c_err = io.StringIO(), io.StringIO()
        c_status = impl_module.run_fake_engine(
            ["fake-engine.py", *cmd], call_env, c_out, c_err, cwd
        )
        if c_err.getvalue():
            err_buf.write(c_err.getvalue())
        c_bytes = c_out.getvalue().encode("utf-8", errors="surrogateescape")
        if len(c_bytes) > byte_limit:
            print(
                f"stack-helpers: {command}: command output exceeds {byte_limit} bytes",
                file=err_buf,
            )
            return 1
        if c_status == 0 and b"\x00" in c_bytes:
            print(
                f"stack-helpers: {command}: command output contains a NUL byte",
                file=err_buf,
            )
            return 1
        if c_status == 0:
            out_buf.write(c_out.getvalue())
        return c_status

    def _recv_exact(sock, size: int) -> bytes:
        buf = bytearray()
        while len(buf) < size:
            chunk = sock.recv(size - len(buf))
            if not chunk:
                raise EOFError("truncated socket frame")
            buf.extend(chunk)
        return bytes(buf)

    def _recv_u32(sock) -> int:
        return struct.unpack("<I", _recv_exact(sock, 4))[0]

    def _recv_str(sock) -> str:
        length = _recv_u32(sock)
        return (
            _recv_exact(sock, length).decode("utf-8", errors="surrogateescape")
            if length
            else ""
        )

    class Handler(socketserver.BaseRequestHandler):
        def _send_framed(
            self, status: int, out_buf: io.StringIO, err_buf: io.StringIO
        ) -> None:
            out_b = out_buf.getvalue().encode("utf-8", errors="surrogateescape")
            err_b = err_buf.getvalue().encode("utf-8", errors="surrogateescape")
            header = struct.pack("<III", status & 0xFF, len(out_b), len(err_b))
            with suppress(BrokenPipeError, ConnectionResetError, OSError):
                self.request.sendall(header + out_b + err_b)

        def handle(self) -> None:
            try:
                mode = _recv_exact(self.request, 1)
                cwd = _recv_str(self.request)
                argc = _recv_u32(self.request)
                args_list = [_recv_str(self.request) for _ in range(argc)]
                envc = _recv_u32(self.request)
                env_dict: dict[str, str] = {}
                for _ in range(envc):
                    entry = _recv_str(self.request)
                    key, sep, val = entry.partition("=")
                    if sep:
                        env_dict[key] = val
                stdin_len = _recv_u32(self.request)
                stdin_text = (
                    _recv_exact(self.request, stdin_len).decode(
                        "utf-8", errors="surrogateescape"
                    )
                    if stdin_len
                    else ""
                )
            except (EOFError, OSError):
                return

            out_buf, err_buf = io.StringIO(), io.StringIO()
            if mode == b"V":
                try:
                    status = _fast_verified_call(
                        args_list, env_dict, out_buf, err_buf, cwd
                    )
                except (ValueError, IndexError) as exc:
                    print(f"stack-helpers: {args_list[0]}: {exc}", file=err_buf)
                    status = 1
                self._send_framed(status, out_buf, err_buf)
                return

            if mode == b"H":
                if args_list[:1] == ["env-value"]:
                    clean_ev = HELPERS._strip_separator(args_list[1:])
                    if len(clean_ev) == 2 and not Path(clean_ev[0]).is_absolute():
                        args_list = [
                            "env-value",
                            "--",
                            str(Path(cwd) / clean_ev[0]),
                            clean_ev[1],
                        ]
                in_buf = io.StringIO(stdin_text)
                with helper_lock:
                    old_in, old_out, old_err = sys.stdin, sys.stdout, sys.stderr
                    sys.stdin, sys.stdout, sys.stderr = in_buf, out_buf, err_buf
                    try:
                        try:
                            status = HELPERS.main(args_list)
                        except SystemExit as exc:
                            code = exc.code
                            status = (
                                0
                                if code is None
                                else (int(code) if isinstance(code, int) else 1)
                            )
                    finally:
                        sys.stdin, sys.stdout, sys.stderr = old_in, old_out, old_err
                self._send_framed(status, out_buf, err_buf)
                return

            status = impl_module.run_fake_engine(
                ["fake-engine.py", *args_list], env_dict, out_buf, err_buf, cwd
            )
            self._send_framed(status, out_buf, err_buf)

    class Server(socketserver.ThreadingUnixStreamServer):
        daemon_threads = True
        request_queue_size = 128

    server = Server(str(sock_path), Handler)
    atexit.register(server.server_close)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return sock_path, short_dir


_SOCK_CLIENT_C = r"""
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

extern char **environ;

static int write_all(int fd, const void *buf, size_t len) {
    const char *p = (const char *)buf;
    while (len > 0) {
        ssize_t n = write(fd, p, len);
        if (n < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        p += n;
        len -= (size_t)n;
    }
    return 0;
}

static int write_u32(int fd, uint32_t val) {
    return write_all(fd, &val, 4);
}

static int write_str(int fd, const char *s) {
    uint32_t n = (uint32_t)strlen(s);
    return write_u32(fd, n) < 0 || (n > 0 && write_all(fd, s, n) < 0) ? -1 : 0;
}

int main(int argc, char **argv) {
    if (argc < 4) return 125;
    const char *sock_path = argv[1];
    char mode = argv[2][0];
    int read_stdin = argv[3][0] == '1';
    int send_env = mode != 'H';

    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return 125;
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    strncpy(addr.sun_path, sock_path, sizeof(addr.sun_path) - 1);
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        close(fd);
        return 125;
    }

    char cwd[4096];
    if (!getcwd(cwd, sizeof(cwd))) cwd[0] = '\0';
    if (write_all(fd, &mode, 1) < 0 || write_str(fd, cwd) < 0) return 125;

    uint32_t payload_argc = (uint32_t)(argc - 4);
    if (write_u32(fd, payload_argc) < 0) return 125;
    for (int i = 4; i < argc; i++) {
        if (write_str(fd, argv[i]) < 0) return 125;
    }

    uint32_t envc = 0;
    if (send_env) {
        for (char **e = environ; *e; e++) envc++;
    }
    if (write_u32(fd, envc) < 0) return 125;
    if (send_env) {
        for (char **e = environ; *e; e++) {
            if (write_str(fd, *e) < 0) return 125;
        }
    }

    if (read_stdin) {
        size_t cap = 16384, len = 0;
        char *inbuf = (char *)malloc(cap);
        if (!inbuf) return 125;
        for (;;) {
            if (len == cap) {
                cap *= 2;
                char *nb = (char *)realloc(inbuf, cap);
                if (!nb) { free(inbuf); return 125; }
                inbuf = nb;
            }
            ssize_t n = read(0, inbuf + len, cap - len);
            if (n < 0) {
                if (errno == EINTR) continue;
                free(inbuf);
                return 125;
            }
            if (n == 0) break;
            len += (size_t)n;
        }
        if (write_u32(fd, (uint32_t)len) < 0 ||
            (len > 0 && write_all(fd, inbuf, len) < 0)) {
            free(inbuf);
            return 125;
        }
        free(inbuf);
    } else {
        if (write_u32(fd, 0) < 0) return 125;
    }
    shutdown(fd, SHUT_WR);

    uint32_t hdr[3];
    size_t got = 0;
    while (got < sizeof(hdr)) {
        ssize_t n = read(fd, (char *)hdr + got, sizeof(hdr) - got);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            close(fd);
            return 125;
        }
        got += (size_t)n;
    }
    int status = (int)hdr[0];
    uint32_t out_len = hdr[1], err_len = hdr[2];
    char buf[16384];
    while (out_len > 0) {
        size_t chunk = out_len < sizeof(buf) ? out_len : sizeof(buf);
        ssize_t n = read(fd, buf, chunk);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            break;
        }
        write_all(1, buf, (size_t)n);
        out_len -= (uint32_t)n;
    }
    while (err_len > 0) {
        size_t chunk = err_len < sizeof(buf) ? err_len : sizeof(buf);
        ssize_t n = read(fd, buf, chunk);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            break;
        }
        write_all(2, buf, (size_t)n);
        err_len -= (uint32_t)n;
    }
    close(fd);
    return status;
}
"""


def _build_sock_client(cache: Path) -> Path | None:
    cc = shutil.which("cc")
    if not cc:
        return None
    c_file = cache / "sockclient.c"
    bin_file = cache / "sockclient"
    c_file.write_text(_SOCK_CLIENT_C.lstrip())
    res = subprocess.run(
        [cc, "-O2", str(c_file), "-o", str(bin_file)],
        capture_output=True,
        check=False,
    )
    return bin_file if res.returncode == 0 and bin_file.exists() else None


def _ensure_cached_fake_engine() -> Path:
    cache = _fake_cache_dir()
    wrapper = cache / "fake-engine.sh"
    if wrapper.exists():
        return wrapper
    impl = cache / "fake_engine_impl.py"
    impl.write_text(f"GLUETUN_ENV = {gluetun_environment()!r}\n" + _FAKE_ENGINE_PY)
    py_compile.compile(str(impl), doraise=True)
    spec = importlib.util.spec_from_file_location("fake_engine_impl", impl)
    assert spec and spec.loader
    impl_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(impl_module)
    sock_path, _short_dir = _start_fake_engine_server(cache, impl_module)
    sock_client = _build_sock_client(cache)
    py_wrapper = cache / "fake-python3.sh"
    piped_cmds = (
        "gluetun-settings|qbt-preferences|namespace-snapshot|listen-binding|"
        "ipv6-global-routes|compose-settings|monitor-inspect-batch|"
        "compose-countries|runtime-fields|control-status|sanitize-lines"
    )
    arg_only_cmds = (
        "canonical-ipv4|canonical-ipv6|validate-https-url|validate-countries|"
        "runtime-record|docker-loopback-version|env-value|compose-files"
    )
    skip_fast = (
        "${TEST_PRODUCTION_HELPERS:-}"
        "${FAKE_INFO_PID_FILE:-}${FAKE_INFO_SLEEP:-}"
        "${FAKE_PODMAN_COMPOSE_CHILD:-}"
    )
    fast_py_block = ""
    if sock_client is not None:
        fast_py_block = f"""
            if [ -S {str(sock_path)!r} ] && [ -z "{skip_fast}" ]; then
              case "${{2:-}}" in
                verified-engine|verified-compose)
                  shift
                  exec {str(sock_client)!r} {str(sock_path)!r} V 0 "$@"
                  ;;
                compose-inventory)
                  case " $* " in
                    *" --labels-file"*) ;;
                    *)
                      shift
                      exec {str(sock_client)!r} {str(sock_path)!r} H 1 "$@"
                      ;;
                  esac
                  ;;
                {piped_cmds})
                  shift
                  exec {str(sock_client)!r} {str(sock_path)!r} H 1 "$@"
                  ;;
                {arg_only_cmds})
                  shift
                  exec {str(sock_client)!r} {str(sock_path)!r} H 0 "$@"
                  ;;
              esac
            fi
        """
    write_executable(
        py_wrapper,
        f"""
        #!/bin/sh
        case "${{1:-}}" in
          */lib/stack_helpers.py|*/lib/stack_entry.py)
            {fast_py_block}
            exec {sys.executable} -S "$@"
            ;;
          */lib/cli_main.py|*/lib/monitor-files.py|*/lib/geoip-lookup.py|*/lib/select-countries.py)
            exec {sys.executable} -S "$@"
            ;;
        esac
        exec {sys.executable} "$@"
        """,
    )
    launcher = cache / "fake-engine.py"
    launcher.write_text(
        f"import os, sys\nsys.path.insert(0, {str(cache)!r})\n"
        "import fake_engine_impl\n"
        "raise SystemExit(fake_engine_impl.run_fake_engine("
        "sys.argv, dict(os.environ), sys.stdout, sys.stderr))\n"
    )
    meta_vars = (
        "${RUNTIME_METADATA_LOG:-}${FAKE_METADATA_FAILS_AFTER_ECHO:-}"
        "${FAKE_METADATA_FAILS_AFTER_VM:-}${FAKE_ENDPOINT_AFTER_ECHO:-}"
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
    fast_engine_line = ""
    if sock_client is not None:
        fast_engine_line = (
            f"if [ -S {str(sock_path)!r} ] && "
            f'[ -z "${{FAKE_INFO_PID_FILE:-}}${{FAKE_INFO_SLEEP:-}}'
            f'${{FAKE_STOP_STALL:-}}" ]; then '
            f'exec {str(sock_client)!r} {str(sock_path)!r} E 0 "$0" "$@"; fi'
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
            docker:context:ls:*)
              printf '{{"Name":"colima","DockerEndpoint":"unix:///tmp/colima.sock"}}\\n'
              printf '{{"Name":"desktop-linux","DockerEndpoint":"unix:///tmp/desktop-linux.sock"}}\\n'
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
        {fast_engine_line}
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
has_w=0
w_fmt=''
has_proxy=0
has_config=0
prev=''
for _a in "$@"; do
  if [ "$prev" = "-w" ]; then
    w_fmt=$_a
  fi
  case "$_a" in
    -w) has_w=1 ;;
    --proxy) has_proxy=1 ;;
    --config) has_config=1 ;;
  esac
  prev=$_a
done
if [ "$has_proxy" -eq 1 ] && [ "$has_w" -eq 1 ]; then
  printf '%s' "${FAKE_PROXY_UNAUTH_STATUS:-407}"
  exit "${FAKE_PROXY_UNAUTH_EXIT:-0}"
fi
if [ "$has_config" -eq 1 ] && [ "$has_w" -eq 1 ]; then
  if [ "$w_fmt" = '%{http_connect}' ]; then
    printf '%s' "${FAKE_PROXY_CONNECT_STATUS:-403}"
    exit "${FAKE_PROXY_CONNECT_EXIT:-56}"
  fi
  printf '%s' "${FAKE_PROXY_SSRF_STATUS:-403}"
  exit "${FAKE_PROXY_SSRF_EXIT:-0}"
fi
if [ "$has_config" -eq 1 ]; then
  cfg_stdin=$(cat 2>/dev/null || true)
  case "$cfg_stdin" in
    *socks5h://*)
      printf '%s\n' "${FAKE_SOCKS5_EXIT_IP:-${FAKE_VPN_IP:-203.0.113.20}}"
      exit "${FAKE_SOCKS5_EGRESS_EXIT:-0}"
      ;;
  esac
  printf '%s\n' "${FAKE_PROXY_EXIT_IP:-${FAKE_VPN_IP:-203.0.113.20}}"
  exit "${FAKE_PROXY_EGRESS_EXIT:-0}"
fi
if [ "$has_w" -eq 1 ]; then
  printf '%s' "${FAKE_WEBUI_STATUS:-403}"
  exit "${FAKE_WEBUI_EXIT:-0}"
fi
printf '%s\n' "${FAKE_HOST_IP:-198.51.100.10}"
exit "${FAKE_HOST_IPV4_EXIT:-0}"
"""

_FAKE_RUNTIME_CURL_SH = r"""
#!/bin/sh
has_w=0
w_fmt=''
has_proxy=0
has_config=0
prev=''
last=''
for _a in "$@"; do
  if [ "$prev" = "-w" ]; then
    w_fmt=$_a
  fi
  case "$_a" in
    -w) has_w=1 ;;
    --proxy) has_proxy=1 ;;
    --config) has_config=1 ;;
  esac
  prev=$_a
  last=$_a
done
if [ "$has_proxy" -eq 1 ] && [ "$has_w" -eq 1 ]; then
  printf '407'
  exit 0
fi
if [ "$has_config" -eq 1 ] && [ "$has_w" -eq 1 ]; then
  if [ "$w_fmt" = '%{http_connect}' ]; then
    printf '403'
    exit 56
  fi
  printf '403'
  exit 0
fi
if [ "$has_config" -eq 1 ]; then
  printf '%s\n' "${FAKE_VPN_IP:-203.0.113.20}"
  exit 0
fi
if [ "$has_w" -eq 1 ]; then
  printf '403'
  exit 0
fi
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
    py_wrapper = _fake_cache_dir() / "fake-python3.sh"
    py_target = fake_bin / "python3"
    if not py_target.exists():
        py_target.symlink_to(py_wrapper)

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

    (project / "gluetun").mkdir()
    shutil.copy2(REPO / "gluetun/control-server-auth.toml", project / "gluetun")
    shutil.copy2(REPO / "gluetun/post-rules.txt", project / "gluetun")
    shutil.copy2(REPO / "gluetun/proxy-guard.py", project / "gluetun")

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
            if "128.0.0.1" not in sys.argv[1:]:
                with counter.open("a") as handle:
                    handle.write("x\n")
            else:
                seen = max(0, seen - 1)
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

    def run_sync(
        self, tracker_list: str, **extra_env: str
    ) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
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
                if os.environ.get("FAKE_LOST_POST_RESPONSE"):
                    sys.exit(4)
            elif url.endswith("/api/v2/app/preferences"):
                if os.environ.get("FAKE_LOST_READBACK"):
                    sys.exit(4)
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
