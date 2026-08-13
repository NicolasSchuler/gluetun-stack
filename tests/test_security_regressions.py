from __future__ import annotations

import gzip
import importlib.util
import json
import os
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
SELECT_SPEC = importlib.util.spec_from_file_location(
    "select_countries", REPO / "select-countries.py"
)
assert SELECT_SPEC and SELECT_SPEC.loader
SELECT_COUNTRIES = importlib.util.module_from_spec(SELECT_SPEC)
SELECT_SPEC.loader.exec_module(SELECT_COUNTRIES)


def write_executable(path: Path, content: str) -> None:
    path.write_text(textwrap.dedent(content).lstrip())
    path.chmod(0o755)


def read_json_lines(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def install_fake_podman(fake_bin: Path) -> None:
    write_executable(
        fake_bin / "podman",
        r'''
        #!/usr/bin/env python3
        import json
        import os
        import sys

        args = sys.argv[1:]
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
            print("true")
        elif command == "stop":
            pass
        elif command == "compose":
            if "config" in args and "--format" in args:
                print(os.environ.get("FAKE_COMPOSE_CONFIG", "{}"))
            elif "ps" in args and ("-q" in args or "-aq" in args):
                service = args[-1]
                print({
                    "gluetun": "gluetun-id",
                    "qbittorrent": "qbt-id",
                    "trackers-sync": "sync-id",
                }.get(service, ""))
        elif command == "inspect":
            template = args[args.index("--format") + 1]
            if "range .Config.Env" in template:
                print("VPN_PORT_FORWARDING=off")
                print("PORT_FORWARD_ONLY=off")
                print("SECURE_CORE_ONLY=off")
            elif ".State.Running" in template:
                print("true")
            elif ".State.Health.Status" in template:
                print("healthy")
        elif command == "port":
            print(os.environ["FAKE_PORTS"])
        elif command == "exec":
            joined = " ".join(args)
            if "ip -6 route show default" in joined:
                if os.environ.get("FAKE_IPV6_DEFAULT_ROUTE"):
                    print(os.environ["FAKE_IPV6_DEFAULT_ROUTE"])
            elif "api6.ipify.org" in joined:
                if os.environ.get("FAKE_VPN_IPV6_WGET_EXIT"):
                    raise SystemExit(int(os.environ["FAKE_VPN_IPV6_WGET_EXIT"]))
                if os.environ.get("FAKE_VPN_IPV6"):
                    print(os.environ["FAKE_VPN_IPV6"])
            elif "api.ipify.org" in joined:
                print(os.environ.get("FAKE_VPN_IP", "203.0.113.20"))
            elif "/api/v2/app/preferences" in joined:
                print(json.dumps({
                    "current_network_interface": "tun0",
                    "listen_port": 6881,
                    "random_port": False,
                    "upnp": False,
                    "encryption": 1,
                    "add_trackers_enabled": True,
                    "add_trackers": "udp://tracker-one.example\nudp://tracker-two.example",
                }))
        ''',
    )


def build_start_stack_project(root: Path) -> Path:
    """A self-contained copy of the startup scripts and the files they require."""
    project = root / "project"
    project.mkdir()
    for name in ("start-stack.sh", "vpn-mode.sh", "stack-compose.sh"):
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


class SecurityRegressionTests(ScriptTestCase):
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

        current = SELECT_COUNTRIES.countries_from_catalog(
            REPO / "state/servers/protonvpn.json", "port-forwarding-off"
        )
        self.assertIn("Switzerland", current)

    def test_compose_wrapper_pins_project_inputs_and_drops_controls(self) -> None:
        root = self.temporary_directory()
        fake_bin = root / "bin"
        fake_bin.mkdir()
        install_fake_podman(fake_bin)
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
            [str(REPO / "stack-compose.sh"), "config", "--quiet"],
            cwd=REPO,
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
                str(REPO / "compose.yaml"),
                "--env-file",
                str(REPO / ".env"),
                "config",
                "--quiet",
            ],
        )
        self.assertTrue(all(value is None for value in call["compose_env"].values()))

    def run_connection_checker(self, ports: str, **extra_env: str) -> CheckerRun:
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
            [str(REPO / "check-connection.sh")],
            cwd=REPO,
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

    def test_connection_checker_bypasses_host_curl_configuration(self) -> None:
        run = self.run_connection_checker("8080/tcp -> 127.0.0.1:8080")
        self.assertEqual(run.result.returncode, 0, run.result.stderr)
        self.assertEqual(len(run.curl_calls), 2)
        for args in run.curl_calls:
            self.assertEqual(args[0], "--disable")
            self.assertEqual(args[args.index("--noproxy") + 1], "*")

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
            FAKE_IPV6_DEFAULT_ROUTE="default via fe80::1 dev eth0",
            FAKE_VPN_IPV6="2001:db8::1",
        )
        self.assert_emergency_shutdown(run)
        self.assertIn("outside the tunnel", run.result.stderr)

    def test_absent_ipv6_path_passes(self) -> None:
        run = self.run_connection_checker("8080/tcp -> 127.0.0.1:8080")
        self.assertEqual(run.result.returncode, 0, run.result.stderr)
        self.assertIn("no IPv6 default route out", run.result.stdout)

    def test_failed_ipv6_probe_is_not_route_absence(self) -> None:
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_IPV6_DEFAULT_ROUTE="default via fe80::1 dev eth0",
            FAKE_VPN_IPV6_WGET_EXIT="4",
        )
        self.assertEqual(run.result.returncode, 2)
        self.assertIn("UNKNOWN", run.result.stderr)
        self.assertIn("despite an IPv6 default route", run.result.stderr)
        self.assertNotIn("no IPv6 default route out", run.result.stdout)
        self.assertNotIn(
            "stop", [call[0] for call in run.podman_calls if call]
        )

    def test_unexpected_ipv6_body_is_not_a_verdict(self) -> None:
        # A non-address answer says nothing about IPv6 egress either way, so it
        # must report an unmade check rather than tear the stack down.
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_IPV6_DEFAULT_ROUTE="default via fe80::1 dev eth0",
            FAKE_VPN_IPV6="<html>blocked</html>",
        )
        self.assertEqual(run.result.returncode, 2)
        self.assertIn("UNKNOWN", run.result.stderr)
        self.assertNotIn(
            "stop", [call[0] for call in run.podman_calls if call]
        )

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
