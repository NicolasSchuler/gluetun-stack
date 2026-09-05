from __future__ import annotations

import gzip
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from typing import ClassVar, NamedTuple
from unittest.mock import patch


class CheckerRun(NamedTuple):
    """One `check-connection.sh` run and what the fakes recorded during it."""

    result: subprocess.CompletedProcess[str]
    curl_calls: list[list[str]]
    podman_calls: list[list[str]]

REPO = Path(__file__).resolve().parents[1]
SELECT_SPEC = importlib.util.spec_from_file_location(
    "select_countries", REPO / "select-countries.py"
)
assert SELECT_SPEC and SELECT_SPEC.loader
SELECT_COUNTRIES = importlib.util.module_from_spec(SELECT_SPEC)
SELECT_SPEC.loader.exec_module(SELECT_COUNTRIES)
GEOIP_SPEC = importlib.util.spec_from_file_location(
    "geoip_lookup", REPO / "geoip-lookup.py"
)
assert GEOIP_SPEC and GEOIP_SPEC.loader
GEOIP = importlib.util.module_from_spec(GEOIP_SPEC)
GEOIP_SPEC.loader.exec_module(GEOIP)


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


def install_fake_podman(fake_bin: Path) -> None:
    write_executable(
        fake_bin / "podman",
        r'''
        #!/usr/bin/env python3
        import ipaddress
        import json
        from pathlib import Path
        import os
        import subprocess
        import sys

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
                    return ""
            return listen_address

        # /proc/net/tcp rows, built the way the kernel writes them: each 32-bit
        # word of the address in host byte order, so every four-byte group is
        # reversed. The checker decodes these, so generating them here keeps the
        # fixtures readable without weakening what is being exercised.
        def listen_rows(family, tun0_address, listen_address):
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

        args = sys.argv[1:]
        # A deterministic health/removal sequence, advanced once per monitor
        # tick rather than by incidental inspect calls inside that tick.
        tick_state = {}
        sequence_path = os.environ.get("FAKE_MONITOR_SEQUENCE")
        if sequence_path:
            sequence = json.loads(Path(sequence_path).read_text())
            counter = Path(os.environ["FAKE_MONITOR_TICK_FILE"])
            tick = int(counter.read_text()) if counter.exists() else 0
            if args[0] == "compose" and "ps" in args and args[-1] == "gluetun":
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
        )
        with open(os.environ["PODMAN_LOG"], "a") as handle:
            handle.write(json.dumps({
                "argv": args,
                "compose_env": {name: os.environ.get(name) for name in controls},
            }) + "\n")

        command = args[0]
        if command == "info":
            if os.environ.get("FAKE_INFO_EXIT"):
                raise SystemExit(int(os.environ["FAKE_INFO_EXIT"]))
            print("true")
        elif command == "stop":
            # When a stand-in monitor pid is supplied, record whether it was
            # still alive at the moment of the stop call — that ordering is
            # what stop-stack.sh's monitor handling has to guarantee. The
            # process state is what decides: this platform has no /proc, and a
            # killed child of the test process lingers as a reapable zombie
            # that still answers `kill -0`.
            monitor_pid = os.environ.get("FAKE_MONITOR_PID")
            if monitor_pid:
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
            if "config" in args and "--format" in args:
                config = json.loads(os.environ.get("FAKE_COMPOSE_CONFIG", "{}"))
                if "services" in config:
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
                marker = os.environ.get("FAKE_COMPOSE_DOWN_MARKER")
                if marker:
                    Path(marker).write_text("down")
            elif "ps" in args and ("-q" in args or "-aq" in args):
                # A listing that could not be made is not an empty listing.
                if os.environ.get("FAKE_COMPOSE_PS_EXIT"):
                    raise SystemExit(int(os.environ["FAKE_COMPOSE_PS_EXIT"]))
                marker = os.environ.get("FAKE_COMPOSE_DOWN_MARKER")
                missing = (args[-1] in tick_state.get("missing", [])) or (
                    os.environ.get("FAKE_PS_MISSING")
                ) or (
                    marker and Path(marker).exists()
                )
                if not missing:
                    service = args[-1]
                    print({
                        "gluetun": "gluetun-id",
                        "qbittorrent": "qbt-id",
                        "trackers-sync": "sync-id",
                    }.get(service, ""))
        elif command == "inspect":
            # An engine that cannot be inspected says nothing about the
            # containers; it is not the same answer as "not running".
            if os.environ.get("FAKE_INSPECT_EXIT"):
                raise SystemExit(int(os.environ["FAKE_INSPECT_EXIT"]))
            template = args[args.index("--format") + 1]
            if "range .Config.Env" in template:
                print("VPN_PORT_FORWARDING=off")
                print("PORT_FORWARD_ONLY=off")
                print("SECURE_CORE_ONLY=off")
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
            elif ".State.Status" in template:
                print(os.environ.get("FAKE_CONTAINER_STATUS", "running"))
            elif ".State.ExitCode" in template:
                print(os.environ.get("FAKE_CONTAINER_EXIT_CODE", "0"))
            elif ".State.Running" in template:
                print(str(inspect_state(args[-1])["running"]).lower())
        elif command in ("ps", "network"):
            failure = os.environ.get("FAKE_LABEL_FAILURE", "")
            if failure and any(failure in argument for argument in args):
                raise SystemExit(125)
        elif command == "port":
            print(os.environ["FAKE_PORTS"])
        elif command == "exec":
            joined = " ".join(args)
            tun0_address = os.environ.get("FAKE_TUN0_ADDRESS", "10.2.0.2")
            if "ip -6 route show" in joined:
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
            elif "/api/v2/app/preferences" in joined:
                if os.environ.get("FAKE_PREFERENCES_EXIT"):
                    raise SystemExit(int(os.environ["FAKE_PREFERENCES_EXIT"]))
                print(json.dumps({
                    "current_network_interface": "tun0",
                    "listen_port": 6881,
                    "random_port": False,
                    "upnp": False,
                    "encryption": 1,
                    "add_trackers_enabled": True,
                    "add_trackers": "udp://tracker-one.example\nudp://tracker-two.example",
                }))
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
                print(os.environ.get("FAKE_VPN_IP", "203.0.113.20"))
                raise SystemExit(int(os.environ.get("FAKE_VPN_IPV4_EXIT", "0")))
        ''',
    )


def build_start_stack_project(root: Path) -> Path:
    """A self-contained copy of the startup scripts and the files they require."""
    project = root / "project"
    project.mkdir()
    for name in (
        "start-stack.sh",
        "vpn-mode.sh",
        "stack-compose.sh",
        "env-file.sh",
        "env-file.py",
        "monitor-lock.sh",
        "monitor-files.py",
    ):
        shutil.copy2(REPO / name, project / name)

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


class SecurityRegressionTests(ScriptTestCase):
    def test_gluetun_has_an_explicit_capability_allowlist(self) -> None:
        gluetun = compose_service(REPO / "compose.yaml", "gluetun")
        self.assertEqual(gluetun["cap_drop"], ["ALL"])
        self.assertEqual(
            set(gluetun["cap_add"]),
            {"NET_ADMIN", "NET_BIND_SERVICE", "CHOWN", "DAC_OVERRIDE"},
        )

    def test_partial_ipv4_responses_are_not_successful_transfers(self) -> None:
        for failing_leg in ("FAKE_HOST_IPV4_EXIT", "FAKE_VPN_IPV4_EXIT"):
            with self.subTest(leg=failing_leg):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080", **{failing_leg: "28"}
                )
                self.assertEqual(run.result.returncode, 2, run.result.stderr)
                self.assertIn("could not complete the IPv4 request", run.result.stderr)
                self.assertNotIn("DNS and HTTPS work", run.result.stdout)
                self.assertNotIn("stop", [call[0] for call in run.podman_calls])

    def test_catalog_country_names_cannot_inject_dotenv_syntax(self) -> None:
        catalog = self.temporary_directory() / "catalog.json"
        valid_server = {"vpn": "wireguard", "country": "Switzerland"}
        catalog.write_text(json.dumps({"servers": [valid_server]}))
        self.assertEqual(
            SELECT_COUNTRIES.countries_from_catalog(catalog, "port-forwarding-off"),
            ["Switzerland"],
        )

        unsafe_names = (
            "Switzerland\nCOMPOSE_FILE=elsewhere.yaml",
            "Switzerland,Chile",
            "Switzerland=Chile",
            "${COMPOSE_FILE}",
            "#comment",
            " Switzerland",
            "Suisse🇨🇭",
        )
        for country in unsafe_names:
            with self.subTest(country=country):
                malicious_server = {"vpn": "wireguard", "country": country}
                catalog.write_text(json.dumps({"servers": [malicious_server]}))
                with self.assertRaises(SELECT_COUNTRIES.CatalogError):
                    SELECT_COUNTRIES.countries_from_catalog(
                        catalog, "port-forwarding-off"
                    )

    def test_compose_wrapper_pins_project_inputs_and_drops_controls(self) -> None:
        root = self.temporary_directory()
        fake_bin = root / "bin"
        fake_bin.mkdir()
        install_fake_podman(fake_bin)
        project = root / "project"
        project.mkdir()
        shutil.copy2(REPO / "stack-compose.sh", project / "stack-compose.sh")
        (project / ".env").write_text("TZ=Europe/Berlin\n")
        log = root / "podman.jsonl"
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(log),
                "COMPOSE_FILE": str(root / "redirected.yaml"),
                "COMPOSE_PROJECT_NAME": "redirected",
                "COMPOSE_PROFILES": "surprise",
                "COMPOSE_ENV_FILES": str(root / "redirected.env"),
                "COMPOSE_DISABLE_ENV_FILE": "1",
                "COMPOSE_PATH_SEPARATOR": ";",
            }
        )

        result = subprocess.run(
            [str(project / "stack-compose.sh"), "config", "--quiet"],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        call = read_json_lines(log)[0]
        self.assertEqual(
            call["argv"],
            [
                "compose",
                "--project-name",
                "gluetun-stack",
                "--file",
                str(project / "compose.yaml"),
                "--env-file",
                str(project / ".env"),
                "config",
                "--quiet",
            ],
        )
        self.assertTrue(all(value is None for value in call["compose_env"].values()))

    def run_connection_checker(
        self, ports: str, *, project: Path | None = None, **extra_env: str
    ) -> CheckerRun:
        # project, when given, is a self-contained copy of the checker and the
        # files it sources, so a test can control the .env sitting next to it
        # instead of the operator's git-ignored one.
        if project is None:
            project = self.temporary_directory() / "project"
            project.mkdir()
            for name in ("check-connection.sh", "vpn-mode.sh", "stack-compose.sh",
                         "env-file.sh", "env-file.py"):
                shutil.copy2(REPO / name, project / name)
            (project / ".env").write_text("TZ=Europe/Berlin\n")
        checker = project / "check-connection.sh"
        root = self.temporary_directory()
        fake_bin = root / "bin"
        fake_bin.mkdir()
        install_fake_podman(fake_bin)
        podman_log = root / "podman.jsonl"
        curl_log = root / "curl.jsonl"
        write_executable(
            fake_bin / "curl",
            r'''
            #!/usr/bin/env python3
            import json
            import os
            import sys

            args = sys.argv[1:]
            with open(os.environ["CURL_LOG"], "a") as handle:
                handle.write(json.dumps(args) + "\n")
            if "-w" in args:
                print("403", end="")
            else:
                print(os.environ.get("FAKE_HOST_IP", "198.51.100.10"))
                raise SystemExit(int(os.environ.get("FAKE_HOST_IPV4_EXIT", "0")))
            ''',
        )
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(podman_log),
                "CURL_LOG": str(curl_log),
                "FAKE_PORTS": ports,
                "GEOIP_DB_PATH": str(root / "missing.mmdb"),
                # Absent unless a test supplies one, so these runs never depend
                # on the git-ignored catalog Gluetun writes.
                "PROTON_CATALOG_PATH": str(root / "missing-catalog.json"),
            }
        )
        env.update(extra_env)
        result = subprocess.run(
            [str(checker)],
            cwd=checker.parent,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        return CheckerRun(
            result=result,
            curl_calls=read_json_lines(curl_log),
            podman_calls=[entry["argv"] for entry in read_json_lines(podman_log)],
        )

    def test_qbittorrent_keeps_the_capabilities_its_entrypoint_drops_with(
        self,
    ) -> None:
        # The qbittorrent-nox image drops its own privileges: the entrypoint
        # starts as root, chowns /config to qbtUser, re-execs through doas, and
        # leaves tini forwarding signals across that uid boundary. A bare
        # `cap_drop: ALL` crash-looped the container on `doas: setresgid:
        # Operation not permitted`, which surfaced only as a live connection
        # check that never passed. Tightening this set is a deliberate act, so
        # it is pinned exactly rather than as a lower bound.
        qbittorrent = compose_service(REPO / "compose.yaml", "qbittorrent")
        self.assertEqual(qbittorrent["cap_drop"], ["ALL"])
        self.assertEqual(
            sorted(qbittorrent["cap_add"]), ["CHOWN", "KILL", "SETGID", "SETUID"]
        )
        # Nothing above hands qBittorrent itself a capability: it runs as
        # qbtUser, binds a port above 1024, and owns the files it writes.
        self.assertEqual(qbittorrent.get("user"), None)

    def test_the_port_forwarding_hooks_retry_only_where_one_can_succeed(
        self,
    ) -> None:
        environment = compose_environment(REPO / "compose.yaml", "gluetun")
        # The down command runs during teardown, and stop-stack.sh stops
        # qBittorrent before Gluetun, so its target is already gone every time.
        # `--retry-connrefused` spent over half a minute on a connection that
        # could not come back, outlasting Gluetun's fixed 5s shutdown budget:
        # every stop ended in `Shutdown timed out` and exit status 1, which
        # stop-stack.sh reports as a service that did not exit on its own terms.
        # `--tries=2` is safe because wget never retries a refused connection
        # on its own: the second try only covers a mid-session hang, and with
        # `--timeout=2` two attempts stay inside the 5s budget.
        down = environment["VPN_PORT_FORWARDING_DOWN_COMMAND"]
        self.assertIn("--tries=2", down)
        self.assertIn("--timeout=2", down)
        self.assertNotIn("--retry-connrefused", down)
        # The up command runs while the stack is live, where Gluetun really can
        # hold a port before qBittorrent's Web API is listening. Retrying there
        # is what keeps the two agreeing on the port.
        self.assertIn(
            "--retry-connrefused", environment["VPN_PORT_FORWARDING_UP_COMMAND"]
        )

    def test_connection_checker_bypasses_host_curl_configuration(self) -> None:
        run = self.run_connection_checker("8080/tcp -> 127.0.0.1:8080")
        self.assertEqual(run.result.returncode, 0, run.result.stderr)
        self.assertEqual(len(run.curl_calls), 2)
        for args in run.curl_calls:
            self.assertEqual(args[0], "--disable")
            self.assertEqual(args[args.index("--noproxy") + 1], "*")
        # The public-IP lookup is also pinned to IPv4, so a dual-stack Mac
        # cannot answer with an address the container could never match.
        public_ip_call = next(args for args in run.curl_calls if "-w" not in args)
        self.assertIn("-4", public_ip_call)

    def test_connection_checker_rejects_any_extra_published_port(self) -> None:
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080\n9000/tcp -> 127.0.0.1:9000"
        )
        self.assertEqual(run.result.returncode, 1)
        self.assertIn("unexpected published-port set", run.result.stderr)
        self.assertEqual(run.curl_calls, [])

    def assert_emergency_shutdown(self, run: CheckerRun) -> None:
        """Every service stopped immediately, and the project was removed."""
        output = run.result.stdout + run.result.stderr
        self.assertEqual(run.result.returncode, 3, output)
        # Reverse dependency order, and `--time 0` so qBittorrent's 30-minute
        # graceful window cannot hold the leak open.
        self.assertIn(
            ["stop", "--time", "0", "qbt-id", "sync-id", "gluetun-id"],
            [call for call in run.podman_calls if call and call[0] == "stop"],
        )
        self.assertTrue(
            any("down" in call for call in run.podman_calls),
            "the leak shutdown must also remove the Compose project",
        )

    def test_matching_public_address_stops_every_container(self) -> None:
        # The exit address equalling the Mac's is the one positive leak verdict:
        # traffic is leaving through the host connection rather than the tunnel.
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_HOST_IP="198.51.100.10",
            FAKE_VPN_IP="198.51.100.10",
        )
        self.assert_emergency_shutdown(run)
        self.assertIn("LEAK", run.result.stderr)

    def test_ipv6_egress_stops_every_container(self) -> None:
        # Proton's WireGuard tunnel carries no IPv6, so an answer over IPv6 is
        # the namespace reaching the internet outside the tunnel.
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_IPV6_ROUTES="default via fe80::1 dev eth0",
            FAKE_VPN_IPV6="2001:db8::1",
        )
        self.assert_emergency_shutdown(run)
        self.assertIn("outside the tunnel", run.result.stderr)

    def test_a_global_ipv6_route_without_a_default_entry_is_probed(self) -> None:
        # `ip -6 route show default` prints nothing for a more specific route
        # that still covers global unicast space, which reads exactly like the
        # normal passing state while leaving the probe unrun.
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_IPV6_ROUTES="2000::/3 dev eth0 metric 1024 pref medium",
            FAKE_VPN_IPV6="2001:db8::1",
        )
        self.assert_emergency_shutdown(run)
        self.assertIn("outside the tunnel", run.result.stderr)

    def test_ipv6_without_a_global_route_passes(self) -> None:
        # The default fake serves the link-local route a plain Podman container
        # carries. It reaches nothing off the machine, so it must pass rather
        # than probe on every healthy run.
        run = self.run_connection_checker("8080/tcp -> 127.0.0.1:8080")
        self.assertEqual(run.result.returncode, 0, run.result.stderr)
        self.assertIn("no IPv6 route to the global internet", run.result.stdout)

    def test_failed_ipv6_probe_is_not_route_absence(self) -> None:
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_IPV6_ROUTES="default via fe80::1 dev eth0",
            FAKE_VPN_IPV6_WGET_EXIT="4",
        )
        self.assertEqual(run.result.returncode, 2)
        self.assertIn("UNKNOWN", run.result.stderr)
        self.assertIn("despite an IPv6 route to the global internet", run.result.stderr)
        self.assertNotIn("no IPv6 route to the global internet", run.result.stdout)
        self.assertNotIn(
            "stop", [call[0] for call in run.podman_calls if call]
        )

    def test_an_ipv6_leak_is_not_masked_by_a_non_ipv4_answer(self) -> None:
        # The two assertions are not independent in the direction that matters.
        # Busybox wget prefers IPv6, so the very route that gives the namespace
        # a path out is what makes the container answer the *IPv4* probe with
        # an IPv6 address — and that answer reports an unmade check. Behind the
        # family check, a live IPv6 leak would exit 2 and tear nothing down, so
        # the IPv6 assertion runs first.
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_IPV6_ROUTES="default via fe80::1 dev eth0",
            FAKE_VPN_IP="2001:db8::1",
            FAKE_VPN_IPV6="2001:db8::1",
        )
        self.assert_emergency_shutdown(run)
        self.assertIn("outside the tunnel", run.result.stderr)

    def test_a_route_type_prefix_is_read_or_reported_never_dropped(self) -> None:
        # `ip` may prefix a route with its type. Dropping a line the parser
        # cannot read produces an empty result, which is indistinguishable from
        # the normal passing state — so a known forwarding type is read, and
        # anything else reports an unmade check.
        probed = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_IPV6_ROUTES="unicast 2000::/3 via fe80::1 dev eth0",
            FAKE_VPN_IPV6="2001:db8::1",
        )
        self.assert_emergency_shutdown(probed)

        unreadable = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_IPV6_ROUTES="wormhole 2000::/3 via fe80::1 dev eth0",
        )
        self.assertEqual(unreadable.result.returncode, 2)
        self.assertIn("UNKNOWN", unreadable.result.stderr)
        self.assertNotIn(
            "no IPv6 route to the global internet", unreadable.result.stdout
        )
        self.assertNotIn(
            "stop", [call[0] for call in unreadable.podman_calls if call]
        )

    def test_unexpected_ipv6_body_is_not_a_verdict(self) -> None:
        # A non-address answer — even colon-bearing error text — says nothing
        # about IPv6 egress, so it must report an unmade check rather than tear
        # the stack down.
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_IPV6_ROUTES="default via fe80::1 dev eth0",
            FAKE_VPN_IPV6="error: denied",
        )
        self.assertEqual(run.result.returncode, 2)
        self.assertIn("UNKNOWN", run.result.stderr)
        self.assertNotIn(
            "stop", [call[0] for call in run.podman_calls if call]
        )

    def test_a_tun0_preference_does_not_stand_in_for_the_bound_socket(self) -> None:
        # `current_network_interface` is what qBittorrent was told to bind, not
        # what libtorrent bound. With the interface missing as the session
        # starts, the pinned image binds nothing at all and other builds bind
        # every interface — while the preference reads back "tun0" either way,
        # so the socket has to be observed rather than inferred.
        cases = (
            ({"FAKE_BT_LISTEN_ADDRESS": "0.0.0.0"}, "bound on 0.0.0.0, not tun0"),
            ({"FAKE_BT_LISTEN_ADDRESS": ""}, "listens on qBittorrent's port 6881"),
            ({"FAKE_TUN0_ADDRESS": ""}, "tun0 does not exist"),
        )
        for overrides, expected in cases:
            with self.subTest(**overrides):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    LISTEN_RECHECK_SECONDS="0",
                    **overrides,
                )
                self.assertEqual(
                    run.result.returncode, 1, run.result.stdout + run.result.stderr
                )
                self.assertIn(expected, run.result.stderr)
                # A binding fault is not a leak verdict: the firewall still
                # blocks eth0 egress, so nothing is torn down over it.
                self.assertNotIn(
                    "stop", [call[0] for call in run.podman_calls if call]
                )

    def test_an_unread_socket_table_is_not_an_absent_one(self) -> None:
        # Both come back as no IPv6 sockets, and only one of them is an answer.
        # A kernel with IPv6 compiled out has no socket that could disagree
        # with the IPv4 ones; a read that did not happen would hide a `::`
        # wildcard bind — the exact fault this assertion exists to catch —
        # behind the same empty result.
        absent = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", FAKE_NO_TCP6="1"
        )
        self.assertEqual(absent.result.returncode, 0, absent.result.stderr)
        self.assertIn("is bound on tun0", absent.result.stdout)

        unread = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", FAKE_SOCKETS_EXIT="1"
        )
        self.assertEqual(unread.result.returncode, 2)
        self.assertIn("socket tables", unread.result.stderr)
        self.assertNotIn("is bound on tun0", unread.result.stdout)

    def test_an_absent_listener_is_re_observed_before_it_is_a_verdict(self) -> None:
        # tun0 is recreated on every Gluetun reconnect and libtorrent re-binds
        # a moment later. Under the stack monitor a verdict tears the whole
        # stack down, which is a heavy answer to a socket that is one second
        # from existing — and to the absence of any traffic at all.
        root = self.temporary_directory()
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_BT_LISTEN_AFTER="1",
            FAKE_BT_COUNTER=str(root / "listen.count"),
            LISTEN_RECHECK_SECONDS="0",
        )
        self.assertEqual(run.result.returncode, 0, run.result.stderr)
        self.assertIn("is bound on tun0", run.result.stdout)
        # The first observation really did see nothing, so this cannot pass by
        # never having had anything to re-observe.
        self.assertEqual(len(self.lines(root / "listen.count")), 2)

    def test_the_observed_socket_is_reported_on_the_passing_path(self) -> None:
        # Without this the assertion above could pass by never observing
        # anything at all. The fixture binds tun0's link-local IPv6 alongside
        # its IPv4, the way libtorrent does, so it also pins that both families
        # of a tunnel address count as the tunnel.
        run = self.run_connection_checker("8080/tcp -> 127.0.0.1:8080")
        self.assertEqual(run.result.returncode, 0, run.result.stderr)
        self.assertIn(
            "listen port 6881 is bound on tun0 "
            "(10.2.0.2, fe80::2056:a4ff:fe03:1d)",
            run.result.stdout,
        )

    def test_noncanonical_or_non_ipv4_public_addresses_are_not_compared(self) -> None:
        # The equality backstop only means something while both sides are the
        # same family *and* each spelling has one unambiguous interpretation.
        # An IPv6 answer or a leading-zero IPv4 form must report an unmade check
        # rather than a mismatch that can never fire.
        for side, value in (
            ("FAKE_HOST_IP", "2001:db8::1"),
            ("FAKE_HOST_IP", "198.051.100.010"),
            ("FAKE_VPN_IP", "2001:db8::1"),
            ("FAKE_VPN_IP", "203.000.113.020"),
        ):
            with self.subTest(side=side, value=value):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080", **{side: value}
                )
                self.assertEqual(run.result.returncode, 2)
                self.assertIn("IPv4 address", run.result.stderr)
                # The Mac's public address stays behind SHOW_IPS even while
                # refusing it, and a malformed result never stops the stack.
                self.assertNotIn(value, run.result.stdout + run.result.stderr)
                self.assertNotIn(
                    "stop", [call[0] for call in run.podman_calls if call]
                )
    def test_operational_checker_failures_are_unknown_not_verdicts(self) -> None:
        # An engine/API failure did not observe a bad stack value. Under the
        # monitor it must remain exit 2, otherwise transient Podman failures
        # become destructive teardowns.
        for overrides in (
            {"FAKE_INFO_EXIT": "1"},
            {"FAKE_COMPOSE_PS_EXIT": "1"},
            {"FAKE_INSPECT_EXIT": "1"},
            {"FAKE_PREFERENCES_EXIT": "1"},
        ):
            with self.subTest(**overrides):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080", **overrides
                )
                self.assertEqual(run.result.returncode, 2, run.result.stderr)
                self.assertIn("UNKNOWN", run.result.stderr)
                self.assertNotIn(
                    "stop", [call[0] for call in run.podman_calls if call]
                )

    def test_env_file_ip_check_url_sticks_and_an_export_wins(self) -> None:
        # IP_CHECK_URL recorded in .env applies to every run without a prefix,
        # while an exported variable still wins for one invocation — the same
        # precedence Compose gives the shell over .env. The built-in default
        # holds when neither has it.
        project = self.temporary_directory() / "project"
        project.mkdir()
        for name in (
            "check-connection.sh",
            "vpn-mode.sh",
            "stack-compose.sh",
            "env-file.sh",
            "env-file.py",
        ):
            shutil.copy2(REPO / name, project / name)
        env_file = project / ".env"
        env_file.write_text("IP_CHECK_URL=https://from-env-file.example/ip\n")

        def public_ip_call(run: CheckerRun) -> str:
            (call,) = (args for args in run.curl_calls if "-w" not in args)
            return " ".join(call)

        stuck = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", project=project
        )
        self.assertEqual(stuck.result.returncode, 0, stuck.result.stderr)
        self.assertIn("https://from-env-file.example/ip", public_ip_call(stuck))

        exported = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            project=project,
            IP_CHECK_URL="https://exported.example/ip",
        )
        self.assertEqual(exported.result.returncode, 0, exported.result.stderr)
        exported_call = public_ip_call(exported)
        self.assertIn("https://exported.example/ip", exported_call)
        self.assertNotIn("from-env-file", exported_call)

        env_file.write_text("TZ=Europe/Berlin\n")
        defaulted = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", project=project
        )
        self.assertEqual(defaulted.result.returncode, 0, defaulted.result.stderr)
        self.assertIn("https://api.ipify.org", public_ip_call(defaulted))

    def test_exit_address_is_identified_against_the_proton_catalog(self) -> None:
        catalog = self.temporary_directory() / "protonvpn.json"
        catalog.write_text(
            json.dumps(
                {
                    "servers": [
                        {
                            "vpn": "wireguard",
                            "country": "Switzerland",
                            "server_name": "CH#1",
                            "ips": ["203.0.113.20"],
                        }
                    ]
                }
            )
        )
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            PROTON_CATALOG_PATH=str(catalog),
        )
        self.assertEqual(run.result.returncode, 0, run.result.stderr)
        self.assertIn("Proton server CH#1 in Switzerland", run.result.stdout)
        self.assertIn("Proton server:     CH#1 (Switzerland)", run.result.stdout)

    def test_unlisted_exit_address_is_reported_without_failing(self) -> None:
        # The catalog records the addresses Gluetun connects to, which need not
        # be the address it exits from. That is not a leak and must not fail.
        catalog = self.temporary_directory() / "protonvpn.json"
        catalog.write_text(
            json.dumps({"servers": [{"country": "Chile", "ips": ["192.0.2.7"]}]})
        )
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            PROTON_CATALOG_PATH=str(catalog),
        )
        self.assertEqual(run.result.returncode, 0, run.result.stderr)
        self.assertIn("does not list the exit address", run.result.stdout)

    def test_geoip_expansion_limit_prevents_installation(self) -> None:
        root = self.temporary_directory()
        project = root / "project"
        fake_bin = root / "bin"
        project.mkdir()
        fake_bin.mkdir()
        shutil.copy2(REPO / "update-geoip.sh", project / "update-geoip.sh")
        archive = root / "oversized.mmdb.gz"
        with gzip.open(archive, "wb") as output:
            output.write(b"A" * 2048)
        curl_log = root / "curl.jsonl"
        write_executable(
            fake_bin / "curl",
            r'''
            #!/usr/bin/env python3
            import json
            import os
            import shutil
            import sys
            from pathlib import Path

            args = sys.argv[1:]
            with open(os.environ["CURL_LOG"], "a") as handle:
                handle.write(json.dumps(args) + "\n")
            destination = Path(args[args.index("-o") + 1])
            shutil.copyfile(os.environ["FAKE_ARCHIVE"], destination)
            ''',
        )
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "CURL_LOG": str(curl_log),
                "FAKE_ARCHIVE": str(archive),
                "GEOIP_DB_PATH": "geoip/test.mmdb",
                "GEOIP_ARCHIVE_MAX_BYTES": "4096",
                "GEOIP_DATABASE_MAX_BYTES": "1024",
            }
        )

        result = subprocess.run(
            [str(project / "update-geoip.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("expanded database exceeds 1024 bytes", result.stderr)
        self.assertFalse((project / "geoip/test.mmdb").exists())
        curl_calls = read_json_lines(curl_log)
        self.assertEqual(len(curl_calls), 2)
        for args in curl_calls:
            self.assertEqual(args[0], "--disable")
            self.assertEqual(args[args.index("--proto") + 1], "=https")
            self.assertEqual(args[args.index("--proto-redir") + 1], "=https")
            self.assertEqual(args[args.index("--max-filesize") + 1], "4096")

    def test_failed_startup_rolls_back_the_project(self) -> None:
        root = self.temporary_directory()
        fake_bin = root / "bin"
        fake_bin.mkdir()
        project = build_start_stack_project(root)
        write_executable(project / "update-geoip.sh", "#!/bin/sh\nexit 0\n")
        write_executable(project / "check-connection.sh", "#!/bin/sh\nexit 1\n")
        write_executable(
            project / "stop-stack.sh",
            "#!/bin/sh\nprintf 'rolled back\\n' > \"$ROLLBACK_MARKER\"\n",
        )

        install_fake_podman(fake_bin)
        write_executable(
            fake_bin / "date",
            r'''
            #!/usr/bin/env python3
            import os
            from pathlib import Path

            state = Path(os.environ["FAKE_DATE_STATE"])
            if state.exists():
                print(101)
            else:
                state.write_text("called")
                print(100)
            ''',
        )
        podman_log = root / "podman.jsonl"
        rollback_marker = root / "rollback"
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(podman_log),
                "FAKE_COMPOSE_CONFIG": json.dumps(EFFECTIVE_COMPOSE_CONFIG),
                "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
                "FAKE_DATE_STATE": str(root / "date-state"),
                "ROLLBACK_MARKER": str(rollback_marker),
                "STARTUP_TIMEOUT_SECONDS": "1",
            }
        )

        result = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertTrue(rollback_marker.exists())
        self.assertIn("stopping the stack", result.stderr)
        calls = [entry["argv"] for entry in read_json_lines(podman_log)]
        self.assertTrue(any("up" in call for call in calls))

class StackMonitorTests(ScriptTestCase):
    """The event-driven watch start-stack.sh leaves behind.

    Its contract is narrow: silent and packet-free in steady state, one full
    live check when something locally observable changed, teardown strictly
    through the verified path on a verdict — and never a teardown for an
    unmade check.
    """

    def build_monitor_project(self, root: Path) -> Path:
        project = root / "project"
        fake_bin = root / "bin"
        project.mkdir()
        fake_bin.mkdir()
        for name in (
            "monitor-stack.sh",
            "stack-compose.sh",
            "vpn-mode.sh",
            "monitor-lock.sh",
            "monitor-files.py",
        ):
            shutil.copy2(REPO / name, project / name)
        env_file = project / ".env"
        env_file.write_text("TZ=Europe/Berlin\n")
        env_file.chmod(0o600)
        # The checker and the teardown are stubs because the monitor's own
        # behaviour under test is *which* of them it invokes, and with what.
        write_executable(
            project / "check-connection.sh",
            '#!/bin/sh\n'
            'printf "check\\n" >>"$CHECK_LOG"\n'
            '[ -z "${CHECK_PID_FILE:-}" ] || printf "%s\\n" "$$" >"$CHECK_PID_FILE"\n'
            '[ -z "${FAKE_CHECK_SLEEP:-}" ] || sleep "$FAKE_CHECK_SLEEP"\n'
            'exit "${FAKE_CHECK_EXIT:-0}"\n',
        )
        write_executable(
            project / "stop-stack.sh",
            '#!/bin/sh\n'
            'printf "stop-stack %s\\n" "$*" >>"$STOP_LOG"\n'
            'exit "${FAKE_STOP_EXIT:-0}"\n',
        )
        return project

    def run_monitor(
        self, project: Path, fake_bin: Path, root: Path, **extra_env: str
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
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
            [str(project / "monitor-stack.sh")],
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
            ["/bin/sh", "-c", f". ./monitor-lock.sh && monitor_lock_record {pid}"],
            cwd=project,
            check=True,
        )
        return lock_dir

    def install_changing_route(self, fake_bin: Path) -> None:
        # The first call describes one default route, every later call another,
        # so a host-network change lands deterministically between two ticks.
        write_executable(
            fake_bin / "route",
            r'''
            #!/usr/bin/env python3
            import os
            from pathlib import Path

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
            ''',
        )

    def monitor_sequence(self, root: Path, sequence: list[dict]) -> dict[str, str]:
        path = root / "sequence.json"
        path.write_text(json.dumps(sequence))
        return {
            "FAKE_MONITOR_SEQUENCE": str(path),
            "FAKE_MONITOR_TICK_FILE": str(root / "ticks"),
        }

    def test_recovery_is_checked_even_when_the_signature_returns_to_normal(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        sequence = self.monitor_sequence(
            root, [{}, {"gluetun-id": {"health": "unhealthy"}}, {}, {}]
        )
        result = self.run_monitor(project, root / "bin", root, **sequence,
                                  MONITOR_BACKSTOP_SECONDS="0",
                                  MONITOR_MAX_TICKS="4")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check", "check"])
        self.assertIn("live check (the stack recovered",
                      (project / ".monitor/monitor.log").read_text())

    def test_rate_limited_recovery_stays_pending(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        sequence = self.monitor_sequence(
            root, [{}, {"gluetun-id": {"health": "unhealthy"}}, {}, {}, {}]
        )
        # The recovery at tick 3 is within the 60-second interval. Only tick 5
        # permits a check, so clearing the event early would lose it entirely.
        write_executable(fake_bin / "date", r'''
            #!/usr/bin/env python3
            import os
            from pathlib import Path
            tick = Path(os.environ["FAKE_MONITOR_TICK_FILE"])
            seen = int(tick.read_text()) if tick.exists() else 0
            print(100 if seen < 5 else 200)
        ''')
        result = self.run_monitor(project, fake_bin, root, **sequence,
                                  MONITOR_MIN_CHECK_INTERVAL_SECONDS="60",
                                  MONITOR_BACKSTOP_SECONDS="0",
                                  MONITOR_MAX_TICKS="5")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check", "check"])

    def test_changes_during_later_verification_are_checked_again(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        self.install_changing_route(fake_bin)
        state = root / "state.json"
        state.write_text("{}")
        write_executable(project / "check-connection.sh", r'''
            #!/usr/bin/env python3
            import json, os
            from pathlib import Path
            log = Path(os.environ["CHECK_LOG"])
            previous = log.read_text() if log.exists() else ""
            log.write_text(previous + "check\n")
            if previous == "check\n":
                Path(os.environ["FAKE_INSPECT_STATE_FILE"]).write_text(json.dumps({
                    "gluetun-id": {"restart_count": 1,
                                   "started_at": "2026-09-04T12:00:00Z"}
                }))
        ''')
        result = self.run_monitor(
            project, fake_bin, root, ROUTE_COUNTER=str(root / "route.count"),
            ROUTE_CHANGES_AFTER="3", FAKE_INSPECT_STATE_FILE=str(state),
            MONITOR_MAX_TICKS="4", MONITOR_BACKSTOP_SECONDS="0",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check"] * 3)
        self.assertIn("changed during verification; retrying",
                      (project / ".monitor/monitor.log").read_text())

    def test_failed_degraded_teardown_keeps_retrying(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        sequence = self.monitor_sequence(
            root, [{"gluetun-id": {"health": "unhealthy"}}]
        )
        result = self.run_monitor(
            project, root / "bin", root, **sequence,
            MONITOR_UNHEALTHY_GRACE_SECONDS="1", MONITOR_MAX_TICKS="4",
            FAKE_STOP_EXIT="1",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(len(self.lines(root / "stop.log")), 2)
        self.assertIn("reached MONITOR_MAX_TICKS=4",
                      (project / ".monitor/monitor.log").read_text())

    def test_each_partial_removal_is_degraded_until_teardown(self):
        for missing in ("gluetun", "qbittorrent", "trackers-sync"):
            with self.subTest(service=missing):
                root = self.temporary_directory()
                project = self.build_monitor_project(root)
                install_fake_podman(root / "bin")
                sequence = self.monitor_sequence(root, [{}, {"missing": [missing]}])
                result = self.run_monitor(
                    project, root / "bin", root, **sequence,
                    MONITOR_UNHEALTHY_GRACE_SECONDS="1", MONITOR_MAX_TICKS="4",
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(self.lines(root / "check.log"), ["check"])
                self.assertEqual(self.lines(root / "stop.log"),
                                 ["stop-stack --timeout 0"])
                self.assertNotIn("the project's containers are gone",
                                 (project / ".monitor/monitor.log").read_text())

    def test_monitor_state_is_private_and_outside_container_mounts(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        # A hostile legacy log/rotation link must not affect the host-only state.
        old = project / "state/monitor"
        old.mkdir(parents=True)
        victim = root / "host-file"
        victim.write_text("untouched\n")
        (old / "monitor.log").write_text("controlled\n" * 2100)
        (old / "monitor.log.tail").symlink_to(victim)
        result = self.run_monitor(project, root / "bin", root, MONITOR_MAX_TICKS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(victim.read_text(), "untouched\n")
        self.assertEqual((project / ".monitor").stat().st_mode & 0o777, 0o700)
        self.assertEqual((project / ".monitor/monitor.log").stat().st_mode & 0o777,
                         0o600)
        for service in ("gluetun", "qbittorrent", "trackers-sync"):
            volumes = compose_service(REPO / "compose.yaml", service)["volumes"]
            self.assertFalse(any(".monitor" in volume for volume in volumes))

    def test_monitor_rejects_linked_state_without_touching_targets(self):
        for target in ("directory", "log", "hardlink", "lock", "pid"):
            with self.subTest(target=target):
                root = self.temporary_directory()
                project = self.build_monitor_project(root)
                install_fake_podman(root / "bin")
                external = root / "external"
                external.mkdir()
                victim = external / "victim"
                victim.write_text("untouched\n")
                state = project / ".monitor"
                if target == "directory":
                    state.symlink_to(external)
                else:
                    state.mkdir()
                    if target == "log":
                        (state / "monitor.log").symlink_to(victim)
                    elif target == "hardlink":
                        (state / "monitor.log").hardlink_to(victim)
                    elif target == "lock":
                        (state / "lock").symlink_to(external)
                    else:
                        (state / "lock").mkdir()
                        (state / "lock/pid").symlink_to(victim)
                result = self.run_monitor(project, root / "bin", root,
                                          MONITOR_MAX_TICKS="1")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("could not open private monitor state", result.stderr)
                self.assertEqual(victim.read_text(), "untouched\n")
                self.assertEqual(self.lines(root / "check.log"), [])

    def test_log_rotation_never_uses_a_planted_temporary_link(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        state = project / ".monitor"
        state.mkdir()
        log = state / "monitor.log"
        log.write_text("x" * (2 * 1024 * 1024))
        victim = root / "host-file"
        victim.write_text("untouched\n")
        (state / "monitor.log.tail").symlink_to(victim)
        result = self.run_monitor(project, root / "bin", root, MONITOR_MAX_TICKS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(victim.read_text(), "untouched\n")
        self.assertLess(log.stat().st_size, 1024 * 1024)
        self.assertIn("reached MONITOR_MAX_TICKS", log.read_text())

    def test_steady_state_runs_no_checks_and_stops_nothing(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")

        result = self.run_monitor(project, root / "bin", root)

        self.assertEqual(result.returncode, 0, result.stderr)
        # The first snapshot must be freshly checked before it is accepted as a
        # baseline; a startup check cannot prove a restart did not land in the
        # handoff gap.
        self.assertEqual(self.lines(root / "check.log"), ["check"])
        self.assertEqual(self.lines(root / "stop.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("initial verification completed", log)
        self.assertNotIn("the stack or the host network changed", log)

    def test_a_host_network_change_runs_the_live_check_once(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        self.install_changing_route(fake_bin)

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            ROUTE_COUNTER=str(root / "route.count"),
            ROUTE_CHANGES_AFTER="3",
            MONITOR_MAX_TICKS="4",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        # One initial check establishes the handoff baseline; the changed route
        # then causes exactly one more check, and its refreshed baseline does
        # not re-trigger on later ticks.
        self.assertEqual(len(self.lines(root / "check.log")), 2)
        self.assertEqual(self.lines(root / "stop.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("the stack or the host network changed", log)
        self.assertIn("the live check passed", log)

    def test_a_container_restart_runs_the_live_check_once(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        # The first stable handoff consumes nine state reads; the twelfth lands
        # between later ticks and simulates Gluetun restarting after readiness.
        after = root / "after.json"
        after.write_text(
            json.dumps(
                {
                    "gluetun-id": {
                        "restart_count": 1,
                        "started_at": "2026-01-02T00:00:00Z",
                    }
                }
            )
        )

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_INSPECT_STATE_AFTER_FILE=str(after),
            FAKE_INSPECT_MUTATE_AFTER="12",
            FAKE_INSPECT_COUNTER=str(root / "inspect.count"),
            MONITOR_MAX_TICKS="4",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.lines(root / "check.log")), 2)
        self.assertEqual(self.lines(root / "stop.log"), [])
        self.assertIn(
            "the stack or the host network changed",
            (project / ".monitor/monitor.log").read_text(),
        )

    def test_a_failed_verdict_tears_the_stack_down_through_stop_stack(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        self.install_changing_route(fake_bin)

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_CHECK_EXIT="1",
            ROUTE_COUNTER=str(root / "route.count"),
        )

        # Exit 1 is a verdict about the stack, so it comes down — through the
        # verified teardown, never a stop sequence of the monitor's own.
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(len(self.lines(root / "check.log")), 1)
        stop_calls = self.lines(root / "stop.log")
        self.assertEqual(stop_calls, ["stop-stack --timeout 0"])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("ALERT", log)
        self.assertIn("the live check failed", log)

    def test_unmade_checks_never_tear_the_stack_down(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_CHECK_EXIT="2",
            MONITOR_BACKSTOP_SECONDS="1",
            MONITOR_BACKSTOP_JITTER_SECONDS="0",
            MONITOR_MAX_CONSECUTIVE_UNKNOWN="3",
            MONITOR_MAX_TICKS="7",
        )

        # Exit 2 says nothing about the stack, so no number of them may take it
        # down; the operator is told once that it runs unverified.
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(len(self.lines(root / "check.log")), 3)
        self.assertEqual(self.lines(root / "stop.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("UNKNOWN", log)
        self.assertEqual(log.count("ALERT"), 1)

    def test_unexpected_checker_exit_remains_unknown_and_retries(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_CHECK_EXIT="125",
            MONITOR_MAX_CONSECUTIVE_UNKNOWN="2",
            MONITOR_MAX_TICKS="3",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(len(self.lines(root / "check.log")), 2)
        self.assertEqual(self.lines(root / "stop.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("exited unexpectedly", log)
        self.assertIn("ALERT", log)

    def test_a_leak_verdict_alerts_without_touching_the_stack(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        self.install_changing_route(fake_bin)

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_CHECK_EXIT="3",
            ROUTE_COUNTER=str(root / "route.count"),
        )

        # The checker has already torn the stack down; a second teardown would
        # only race it. The lock goes with the monitor, the log stays behind.
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.lines(root / "stop.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("LEAK", log)
        self.assertFalse((project / ".monitor/lock").exists())
        self.assertTrue((project / ".monitor/monitor.log").exists())

    def test_an_incomplete_leak_shutdown_falls_back_to_verified_teardown(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)

        result = self.run_monitor(project, fake_bin, root, FAKE_CHECK_EXIT="4")

        # Exit 4 confirms a leak but says the checker's own emergency stop did
        # not finish. It must therefore go through stop-stack, unlike exit 3.
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.lines(root / "stop.log"), ["stop-stack --timeout 0"])
        self.assertIn(
            "could not stop every container",
            (project / ".monitor/monitor.log").read_text(),
        )

    def test_a_failed_teardown_keeps_the_monitor_retrying(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_CHECK_EXIT="1",
            FAKE_STOP_EXIT="1",
            MONITOR_MAX_TICKS="3",
        )

        # A failed teardown must not make a known-bad stack unwatched. The
        # monitor keeps its event unacknowledged and retries on later ticks.
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(len(self.lines(root / "stop.log")), 2)
        self.assertIn(
            "teardown failed",
            (project / ".monitor/monitor.log").read_text(),
        )

    def test_a_degraded_stack_is_never_probed(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        state = root / "state.json"
        state.write_text(json.dumps({"gluetun-id": {"health": "unhealthy"}}))

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_INSPECT_STATE_FILE=str(state),
            MONITOR_UNHEALTHY_GRACE_SECONDS="2",
            MONITOR_MAX_TICKS="6",
        )

        # While degraded the checker must never run: its own running and
        # health assertions would fail and read as a verdict about a stack that
        # might have recovered seconds later.
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), [])
        self.assertEqual(self.lines(root / "stop.log"), ["stop-stack --timeout 0"])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("degraded state", log)
        self.assertIn("stayed degraded", log)

    def test_the_monitor_exits_when_the_project_is_gone(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)

        result = self.run_monitor(project, fake_bin, root, FAKE_PS_MISSING="1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), [])
        self.assertEqual(self.lines(root / "stop.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("the project's containers are gone", log)

    def test_an_unreadable_engine_never_tears_the_stack_down(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_INSPECT_EXIT="1",
            MONITOR_UNHEALTHY_GRACE_SECONDS="1",
            MONITOR_MAX_CONSECUTIVE_UNKNOWN="2",
            MONITOR_MAX_TICKS="4",
        )

        # A Podman machine restarting or a Mac waking up makes every inspect
        # fail, which is not the same answer as "the containers are not
        # running". Read as degradation it would tear down a healthy stack
        # whose kill switch never lapsed — the unmade-check distinction in the
        # direction that destroys something.
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "stop.log"), [])
        self.assertEqual(self.lines(root / "check.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("could not be read", log)
        self.assertNotIn("degraded state", log)
        self.assertEqual(log.count("ALERT"), 1)

    def test_a_failed_container_listing_is_not_an_absent_project(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)

        result = self.run_monitor(
            project, fake_bin, root, FAKE_COMPOSE_PS_EXIT="1", MONITOR_MAX_TICKS="2"
        )

        # Every service is named in compose.yaml, so an empty listing means the
        # containers are gone. A listing that *failed* says nothing — and
        # exiting on it would leave a running stack with no watcher at all.
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (project / ".monitor/monitor.log").read_text()
        self.assertNotIn("the project's containers are gone", log)
        self.assertIn("could not be read", log)

    def test_the_log_is_re_bounded_while_the_monitor_runs(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        monitor_log = project / ".monitor/monitor.log"

        def flood() -> None:
            # Appended *after* startup, so a monitor that bounds its log once
            # and then never again cannot pass this. It is the growth a
            # long-lived process actually sees: a flapping stack writing
            # several lines a tick, plus a checker transcript per check.
            for _ in range(50):
                if monitor_log.exists() and "watching" in monitor_log.read_text():
                    break
                time.sleep(0.1)
            with monitor_log.open("a") as handle:
                handle.write("".join(f"filler {n}\n" for n in range(3000)))

        flooder = threading.Thread(target=flood)
        flooder.start()
        self.addCleanup(flooder.join)
        result = self.run_monitor(project, fake_bin, root, MONITOR_MAX_TICKS="4")
        flooder.join()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(len(self.lines(monitor_log)), 2000)
        # Bounded by discarding the oldest, so the newest lines survive.
        self.assertIn("reached MONITOR_MAX_TICKS", monitor_log.read_text())

    def test_a_signal_reaps_an_active_live_checker(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        checker_pid_file = root / "checker.pid"
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
                "CHECK_LOG": str(root / "check.log"),
                "STOP_LOG": str(root / "stop.log"),
                "CHECK_PID_FILE": str(checker_pid_file),
                "FAKE_CHECK_SLEEP": "120",
            }
        )
        monitor = subprocess.Popen(
            [str(project / "monitor-stack.sh")], cwd=project, env=env
        )
        self.addCleanup(monitor.wait)
        self.addCleanup(monitor.kill)
        for _ in range(50):
            if checker_pid_file.exists():
                break
            time.sleep(0.1)
        self.assertTrue(checker_pid_file.exists(), "the checker did not start")
        checker_pid = checker_pid_file.read_text().strip()

        monitor.terminate()
        self.assertEqual(monitor.wait(timeout=15), 143)
        state = subprocess.run(
            ["ps", "-p", checker_pid, "-o", "state="],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        self.assertEqual(state, "", "the active checker outlived its monitor")

    def test_the_monitor_stops_on_a_signal_without_waiting_out_its_tick(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
                "CHECK_LOG": str(root / "check.log"),
                "STOP_LOG": str(root / "stop.log"),
                # Far longer than the window stop-stack.sh waits, so a tick
                # that swallowed the signal could not pass this.
                "MONITOR_TICK_SECONDS": "120",
            }
        )
        monitor = subprocess.Popen(
            [str(project / "monitor-stack.sh")], cwd=project, env=env
        )
        self.addCleanup(monitor.wait)
        self.addCleanup(monitor.kill)
        monitor_log = project / ".monitor/monitor.log"
        for _ in range(50):
            if monitor_log.exists() and "watching" in monitor_log.read_text():
                break
            time.sleep(0.1)
        # Long enough to be inside the tick rather than still setting up.
        time.sleep(0.5)

        monitor.terminate()

        # A foreground `sleep` defers every trap until it finishes, which would
        # make stop-stack.sh escalate to SIGKILL on essentially every teardown
        # — taking with it the EXIT trap that releases the lock.
        self.assertEqual(monitor.wait(timeout=15), 143)
        self.assertFalse((project / ".monitor/lock").exists())
        self.assertTrue((project / ".monitor/monitor.log").exists())

    def test_stop_stack_keeps_the_log_that_records_the_teardown(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        shutil.copy2(REPO / "stop-stack.sh", project / "stop-stack.sh")
        write_executable(fake_bin / "curl", "#!/bin/sh\nexit 7\n")
        monitor_log = project / ".monitor/monitor.log"
        monitor_log.parent.mkdir(parents=True)
        monitor_log.write_text("ALERT: the live check failed\n")

        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_COMPOSE_DOWN_MARKER": str(root / "down.marker"),
            }
        )
        result = subprocess.run(
            [str(project / "stop-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )

        # The monitor's teardown path runs this script, so this is the log the
        # reason for a leak teardown was just written to — and it is the only
        # record of why a stack the operator did not stop is stopped.
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(monitor_log.read_text(), "ALERT: the live check failed\n")

    def test_a_pid_that_is_not_this_monitor_is_left_alone(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        shutil.copy2(REPO / "stop-stack.sh", project / "stop-stack.sh")
        write_executable(fake_bin / "curl", "#!/bin/sh\nexit 7\n")
        # A live process whose command line names the script — a recycled pid
        # landing on an editor, a `tail` on the log, another checkout's monitor
        # — but whose start time is not the one the lock recorded.
        write_executable(project / "monitor-stack.sh", "#!/bin/sh\nsleep 30\n")
        impostor = self.spawn_stand_in(project / "monitor-stack.sh")
        lock_dir = project / ".monitor/lock"
        lock_dir.mkdir(parents=True)
        (lock_dir / "pid").write_text(f"{impostor.pid}\n")
        (lock_dir / "started").write_text("Thu Jan  1 00:00:00 1970\n")

        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_COMPOSE_DOWN_MARKER": str(root / "down.marker"),
            }
        )
        result = subprocess.run(
            [str(project / "stop-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("does not name a running stack monitor", result.stderr)
        self.assertIsNone(impostor.poll(), "an unrelated process was signalled")

    def test_a_monitor_initiated_teardown_does_not_kill_its_caller(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        shutil.copy2(REPO / "stop-stack.sh", project / "stop-stack.sh")
        write_executable(fake_bin / "curl", "#!/bin/sh\nexit 7\n")
        write_executable(project / "monitor-stack.sh", "#!/bin/sh\nsleep 30\n")
        monitor = self.spawn_stand_in(project / "monitor-stack.sh")
        self.claim_monitor_lock(project, monitor.pid)

        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_COMPOSE_DOWN_MARKER": str(root / "down.marker"),
                "STACK_MONITOR_PID": str(monitor.pid),
            }
        )
        result = subprocess.run(
            [str(project / "stop-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )

        # The monitor's own teardown path runs this script and is blocked on
        # it. Signalling it here kills it mid-call, so the line it logs when
        # the teardown *fails* — the one that says the stack is still up — is
        # never written. It stops itself once this returns, and its EXIT trap
        # is what releases the lock.
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("it stops itself", result.stdout)
        self.assertIsNone(monitor.poll(), "the calling monitor was killed")
        self.assertTrue((project / ".monitor/lock").exists())

    def test_stop_stack_stops_the_monitor_before_the_containers(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        # This test exercises the real stop-stack.sh, so it replaces the stub
        # the monitor fixture installs for the delegation tests above.
        shutil.copy2(REPO / "stop-stack.sh", project / "stop-stack.sh")
        # A stand-in whose command line names it as the monitor; the real
        # stop-stack must confirm that before signalling it.
        write_executable(project / "monitor-stack.sh", "#!/bin/sh\nsleep 300\n")
        write_executable(fake_bin / "curl", "#!/bin/sh\nexit 7\n")
        monitor = self.spawn_stand_in(project / "monitor-stack.sh")
        self.claim_monitor_lock(project, monitor.pid)

        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_MONITOR_PID": str(monitor.pid),
                "FAKE_COMPOSE_DOWN_MARKER": str(root / "down.marker"),
            }
        )
        result = subprocess.run(
            [str(project / "stop-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("the stack monitor is stopped", result.stdout)
        monitor.wait(timeout=10)
        self.assertFalse((project / ".monitor/lock").exists())
        # The ordering this test exists for: by the time the first container
        # stop ran, the monitor was already gone.
        entries = read_json_lines(root / "podman.jsonl")
        self.assertIn({"stop_saw_monitor_alive": False}, entries)

    # A stand-in that takes the lock the way the real monitor does and then
    # stays alive: start-stack.sh confirms the watcher it reports rather than
    # assuming the spawn worked, so a monitor fixture has to hold the lock.
    LIVE_MONITOR: ClassVar[str] = (
        '#!/bin/sh\n'
        'printf "monitor\\n" >>"$ORDER_LOG"\n'
        '. ./monitor-lock.sh\n'
        'mkdir -p "$monitor_lock_dir"\n'
        'monitor_lock_record "$$"\n'
        ': >"$monitor_ready_file"\n'
        'trap \'rm -rf "$monitor_lock_dir"\' EXIT\n'
        'sleep 3\n'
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
        write_executable(
            fake_bin / "date",
            r'''
            #!/usr/bin/env python3
            import os
            from pathlib import Path

            state = Path(os.environ["FAKE_DATE_STATE"])
            if state.exists():
                print(101)
            else:
                state.write_text("called")
                print(100)
            ''',
        )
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

    def test_a_monitor_that_did_not_start_is_reported_as_such(self) -> None:
        root = self.temporary_directory()
        # Every one of the monitor's own startup failures looks like this: an
        # invalid MONITOR_* value, a lock it declines to take, a mkdir race.
        # It exits within milliseconds, and its diagnostic used to go to
        # /dev/null while start-stack printed PASS — leaving the operator
        # believing a stack is continuously verified with nothing watching it.
        project, env, order_log = self.build_spawn_project(
            root,
            '#!/bin/sh\n'
            'printf "monitor\\n" >>"$ORDER_LOG"\n'
            'printf "FAIL: MONITOR_TICK_SECONDS must be a positive integer\\n" >&2\n'
            'exit 1\n',
        )

        result = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("stack monitor is watching", result.stdout)
        self.assertIn("the stack monitor did not start", result.stderr)
        self.assertEqual(self.lines(order_log), ["check", "monitor"])
        # Its reason is kept rather than discarded, which is the only way the
        # operator can act on it.
        self.assertIn(
            "MONITOR_TICK_SECONDS",
            (project / ".monitor/monitor.log").read_text(),
        )

    def test_start_stack_spawns_the_monitor_only_after_the_check_commits(self) -> None:
        root = self.temporary_directory()
        project, env, order_log = self.build_spawn_project(root, self.LIVE_MONITOR)

        spawned = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )
        self.assertEqual(spawned.returncode, 0, spawned.stderr)
        self.assertIn("stack monitor is watching", spawned.stdout)
        # The monitor is spawned after the commit, so the live check it exists
        # to repeat has itself run first.
        for _ in range(50):
            if "monitor" in self.lines(order_log):
                break
            time.sleep(0.1)
        self.assertEqual(self.lines(order_log), ["check", "monitor"])

        disabled = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env={**env, "MONITOR_DISABLE": "1"},
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )
        self.assertEqual(disabled.returncode, 0, disabled.stderr)
        time.sleep(1.5)
        self.assertEqual(self.lines(order_log), ["check", "monitor", "check"])



class VpnModeTableTests(ScriptTestCase):
    """`vpn-mode.sh` is the single source of truth for mode <-> switch triples.

    A wrong entry here silently runs a different mode than the one selected —
    Secure Core turned off while the label still says it is on, say — and every
    other check would still pass.
    """

    def run_mode_script(self, body: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/bin/sh", "-c", textwrap.dedent(body)],
            cwd=REPO,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_every_mode_round_trips_through_its_switch_triple(self) -> None:
        result = self.run_mode_script(
            """
            . ./vpn-mode.sh
            for mode in port-forwarding secure-core port-forwarding-off; do
              vpn_flags_from_mode "$mode" || exit 1
              triple="$vpn_port_forwarding $port_forward_only $secure_core_only"
              back=$(vpn_mode_from_flags $triple) || exit 1
              echo "$mode | $triple | $back"
            done
            """
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip().splitlines(),
            [
                "port-forwarding | on on off | port-forwarding",
                "secure-core | off off on | secure-core",
                "port-forwarding-off | off off off | port-forwarding-off",
            ],
        )

    def test_unsupported_names_and_triples_are_rejected(self) -> None:
        # Every combination the table does not name has to be reported rather
        # than guessed at, so an unexpected Gluetun configuration cannot be
        # silently mapped onto the nearest supported mode.
        result = self.run_mode_script(
            """
            . ./vpn-mode.sh
            vpn_flags_from_mode nonsense && echo ACCEPTED-NAME
            vpn_flags_from_mode '' && echo ACCEPTED-NAME
            for triple in 'on off on' 'on on on' 'off on off' 'yes yes no'; do
              vpn_mode_from_flags $triple && echo ACCEPTED-TRIPLE
            done
            echo finished
            """
        )
        self.assertNotIn("ACCEPTED", result.stdout)
        self.assertIn("finished", result.stdout)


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


class GeoIpReaderTests(ScriptTestCase):
    """`geoip-lookup.py` parses a downloaded binary with no third-party library.

    Its `--validate` mode is also the gate `update-geoip.sh` uses to decide
    whether a freshly downloaded file may replace the installed database.
    """

    CITY_RECORD: ClassVar[dict[str, object]] = {
        "city": {"names": {"en": "Testville"}},
        "subdivisions": [{"names": {"en": "Test Province"}}],
        "country": {"names": {"en": "Testland"}},
        "location": {"latitude": 1.5, "longitude": 2.5},
    }

    def test_repeated_pointers_cannot_expand_past_the_decoding_budget(self):
        data = bytearray(mmdb_encode("x"))
        previous = 0
        for _ in range(16):
            offset = len(data)
            pointer = bytes([0x20 | (previous >> 8), previous & 255])
            data.extend(mmdb_control(11, 2) + pointer + pointer)
            previous = offset
        record_offset = len(data)
        data.extend(mmdb_control(7, 1) + mmdb_encode("unused")
                    + bytes([0x20 | (previous >> 8), previous & 255]))
        metadata = {"node_count": 1, "record_size": 24, "ip_version": 4,
                    "database_type": "DB-IP-City-Lite"}
        blob = ((17 + record_offset).to_bytes(3, "big") * 2 + b"\0" * 16
                + data + MMDB_METADATA_MARKER + mmdb_encode(metadata))
        self.assertLess(len(blob), 300)
        result = self.run_lookup(self.write_database(blob), "198.51.100.7")
        self.assertEqual(result.returncode, 1)
        self.assertIn("decoding budget exceeded", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_metadata_and_scalar_decoding_are_also_bounded(self):
        with (
            patch.object(GEOIP, "MAX_DECODE_VALUES", 5),
            self.assertRaisesRegex(GEOIP.InvalidDatabaseError, "decoding budget"),
        ):
            GEOIP.MmdbReader(self.write_database(build_mmdb(self.CITY_RECORD)))
        with (
            patch.object(GEOIP, "MAX_DECODE_BYTES", 10),
            self.assertRaisesRegex(GEOIP.InvalidDatabaseError, "byte budget"),
        ):
            GEOIP.Decoder(mmdb_encode(["123456", "123456"]), 0).decode(0)

    def test_decoding_deadline_reports_a_database_error(self):
        with (
            patch.object(GEOIP.time, "monotonic", side_effect=[0, 2]),
            self.assertRaisesRegex(GEOIP.InvalidDatabaseError, "decoding budget"),
        ):
            GEOIP.Decoder(mmdb_encode("x"), 0).decode(0)

    def write_database(self, content: bytes) -> Path:
        database = self.temporary_directory() / "test.mmdb"
        database.write_bytes(content)
        return database

    def run_lookup(self, database: Path, *arguments: str):
        return subprocess.run(
            [sys.executable, str(REPO / "geoip-lookup.py"), str(database), *arguments],
            cwd=REPO,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_reader_formats_the_located_record(self) -> None:
        database = self.write_database(build_mmdb(self.CITY_RECORD))
        result = self.run_lookup(database, "198.51.100.7")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(),
            "Testville, Test Province, Testland [1.50, 2.50]",
        )

    def test_repeated_place_names_are_collapsed(self) -> None:
        record = {
            "city": {"names": {"en": "Zurich"}},
            "subdivisions": [{"names": {"en": "Zurich"}}],
            "country": {"names": {"en": "Switzerland"}},
        }
        database = self.write_database(build_mmdb(record))
        result = self.run_lookup(database, "198.51.100.7")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "Zurich, Switzerland")

    def test_validation_accepts_a_city_database(self) -> None:
        database = self.write_database(build_mmdb(self.CITY_RECORD))
        result = self.run_lookup(database, "--validate")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_validation_rejects_a_non_city_database(self) -> None:
        database = self.write_database(
            build_mmdb(self.CITY_RECORD, database_type="DB-IP-Country-Lite")
        )
        result = self.run_lookup(database, "--validate")
        self.assertEqual(result.returncode, 1)
        self.assertIn("expected a city database", result.stderr)

    def test_corrupt_database_is_rejected_without_a_traceback(self) -> None:
        # update-geoip.sh reads this exit status to decide whether to install a
        # download, so a malformed file has to fail as a message, not a crash.
        database = self.write_database(build_mmdb(self.CITY_RECORD)[:24])
        result = self.run_lookup(database, "--validate")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
        self.assertTrue(result.stderr.startswith("geoip-lookup:"), result.stderr)

    def test_missing_record_is_distinguished_from_a_corrupt_one(self) -> None:
        empty_tree = (
            (1).to_bytes(3, "big") * 2
            + b"\x00" * 16
            + mmdb_encode({"unused": True})
            + MMDB_METADATA_MARKER
            + mmdb_encode(
                {
                    "binary_format_major_version": 2,
                    "binary_format_minor_version": 0,
                    "build_epoch": 1700000000,
                    "database_type": "DB-IP-City-Lite",
                    "description": {"en": "no records"},
                    "ip_version": 4,
                    "languages": ["en"],
                    "node_count": 1,
                    "record_size": 24,
                }
            )
        )
        result = self.run_lookup(self.write_database(empty_tree), "198.51.100.7")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no GeoIP record found", result.stderr)


class TrackerSyncTests(ScriptTestCase):
    """The synchronizer writes network-controlled text into qBittorrent.

    Its validation is the boundary between an upstream list anyone can edit and
    a preference qBittorrent applies to every newly added torrent.
    """

    def run_sync(self, tracker_list: str, **extra_env: str):
        root = self.temporary_directory()
        fake_bin = root / "bin"
        fake_bin.mkdir()
        (root / "trackers.txt").write_text(tracker_list)
        write_executable(
            fake_bin / "timeout",
            r'''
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
            ''',
        )
        write_executable(
            fake_bin / "wget",
            r'''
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
            posted = next(
                (a[len("--post-data="):] for a in args
                 if a.startswith("--post-data=")),
                None,
            )
            state = Path(os.environ["PREFERENCES_STATE"])

            if posted is not None:
                # Echo the applied preferences back, the way qBittorrent would.
                state.write_text(urllib.parse.parse_qs(posted)["json"][0])
            elif url.endswith("/api/v2/app/preferences"):
                body = state.read_text() if state.exists() else "{}"
                Path(output).write_text(body)
            elif url.endswith("/api/v2/app/version"):
                Path(output).write_text("5.2.3")
            else:
                sys.stdout.write(Path(os.environ["TRACKER_FIXTURE"]).read_text())
            ''',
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
            if argument.startswith("--post-data=")
        ]

    def test_a_valid_list_is_applied_and_verified(self) -> None:
        result, calls = self.run_sync(
            "udp://tracker-one.example:1337/announce\n"
            "https://tracker-two.example/announce\n"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("synchronized and verified 2 trackers", result.stdout)
        self.assertEqual(len(self.posted_preferences(calls)), 1)

    def test_a_quote_bearing_entry_never_reaches_qbittorrent(self) -> None:
        # The list is interpolated into a JSON body. An unescaped quote would
        # close the string and let the rest of the line set other preferences.
        result, calls = self.run_sync(
            'udp://tracker-one.example:1337/announce\n'
            'udp://evil.example","add_trackers_enabled":false\n'
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("invalid tracker URL", result.stdout)
        self.assertEqual(self.posted_preferences(calls), [])

    def test_a_non_url_entry_never_reaches_qbittorrent(self) -> None:
        result, calls = self.run_sync(
            "udp://tracker-one.example:1337/announce\njavascript:alert(1)\n"
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("invalid tracker URL", result.stdout)
        self.assertEqual(self.posted_preferences(calls), [])

    def test_an_oversized_list_never_reaches_qbittorrent(self) -> None:
        result, calls = self.run_sync(
            "udp://tracker-one.example:1337/announce\n"
            "udp://tracker-two.example:1337/announce\n",
            MAX_TRACKERS="1",
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("unexpected tracker count", result.stdout)
        self.assertEqual(self.posted_preferences(calls), [])


class EnvFileTests(ScriptTestCase):
    """`start-stack.sh` rewrites the operator's real `.env` in place.

    A mistake here loses `DOWNLOADS_PATH`, which is the one value the file
    cannot regenerate.
    """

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
            [str(project / "start-stack.sh")],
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

    def test_recording_a_selection_preserves_the_rest_of_the_file(self) -> None:
        project, fake_bin = self.prepared_project()
        env_file = project / ".env"
        downloads_line = env_file.read_text().strip()
        env_file.write_text(f"{downloads_line}\nTZ=Europe/Berlin\n")
        env_file.chmod(0o600)

        result = self.run_preflight(project, fake_bin, VPN_MODE="secure-core")
        self.assertEqual(result.returncode, 0, result.stderr)

        written = env_file.read_text()
        self.assertIn(downloads_line, written)
        self.assertIn("TZ=Europe/Berlin", written)
        for line in (
            "VPN_MODE=secure-core",
            "VPN_PORT_FORWARDING=off",
            "PORT_FORWARD_ONLY=off",
            "SECURE_CORE_ONLY=on",
        ):
            self.assertIn(line, written)
        self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)

    def test_repeated_runs_do_not_accumulate_managed_keys(self) -> None:
        project, fake_bin = self.prepared_project()
        env_file = project / ".env"

        self.assertEqual(
            self.run_preflight(project, fake_bin, VPN_MODE="secure-core").returncode, 0
        )
        second = self.run_preflight(
            project, fake_bin, VPN_MODE="port-forwarding-off"
        )
        self.assertEqual(second.returncode, 0, second.stderr)

        written = env_file.read_text().splitlines()
        for key in (
            "DOWNLOADS_PATH",
            "VPN_MODE",
            "VPN_PORT_FORWARDING",
            "PORT_FORWARD_ONLY",
            "SECURE_CORE_ONLY",
            "SERVER_COUNTRIES",
        ):
            occurrences = [line for line in written if line.startswith(f"{key}=")]
            self.assertEqual(len(occurrences), 1, f"{key}: {occurrences}")
        self.assertIn("SECURE_CORE_ONLY=off", written)
        self.assertIn("VPN_MODE=port-forwarding-off", written)

    def test_an_unsupported_mode_is_refused_before_anything_is_written(self) -> None:
        project, fake_bin = self.prepared_project()
        env_file = project / ".env"
        before = env_file.read_text()

        result = self.run_preflight(project, fake_bin, VPN_MODE="wide-open")
        self.assertEqual(result.returncode, 1)
        self.assertIn("VPN_MODE must be one of", result.stderr)
        self.assertEqual(env_file.read_text(), before)


if __name__ == "__main__":
    unittest.main()
