from __future__ import annotations

import gzip
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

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
            if "api.ipify.org" in joined:
                print("203.0.113.20")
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


class SecurityRegressionTests(unittest.TestCase):
    def temporary_directory(self) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        return Path(temporary.name)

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
                "COMPOSE_FILE": "/tmp/redirected.yaml",
                "COMPOSE_PROJECT_NAME": "redirected",
                "COMPOSE_PROFILES": "surprise",
                "COMPOSE_ENV_FILES": "/tmp/redirected.env",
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

    def run_connection_checker(self, ports: str) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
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
                print("198.51.100.10")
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
            }
        )
        result = subprocess.run(
            [str(REPO / "check-connection.sh")],
            cwd=REPO,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        return result, [entry for entry in read_json_lines(curl_log)]

    def test_connection_checker_bypasses_host_curl_configuration(self) -> None:
        result, curl_calls = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(curl_calls), 2)
        for args in curl_calls:
            self.assertEqual(args[0], "--disable")
            self.assertEqual(args[args.index("--noproxy") + 1], "*")

    def test_connection_checker_rejects_any_extra_published_port(self) -> None:
        result, curl_calls = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080\n9000/tcp -> 127.0.0.1:9000"
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("unexpected published-port set", result.stderr)
        self.assertEqual(curl_calls, [])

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
        project = root / "project"
        fake_bin = root / "bin"
        project.mkdir()
        fake_bin.mkdir()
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
        compose_config = {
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
        podman_log = root / "podman.jsonl"
        rollback_marker = root / "rollback"
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(podman_log),
                "FAKE_COMPOSE_CONFIG": json.dumps(compose_config),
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


if __name__ == "__main__":
    unittest.main()
