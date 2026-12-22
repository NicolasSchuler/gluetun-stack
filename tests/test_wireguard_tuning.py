"""Offline regression tests for Proton .conf preflight, cities/hostnames & MTU."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from support import (
    REPO,
    ScriptTestCase,
    compose_environment,
    copy_project_files,
    install_fake_podman,
)

# support puts lib/ on sys.path, so the package imports must follow it.
# isort: split
from gluetun_stack import catalog as CATALOG
from gluetun_stack import compose as COMPOSE
from gluetun_stack import wireguard as WIREGUARD
from gluetun_stack.cli import config as CLI_CONFIG
from gluetun_stack.cli import countries as CLI_COUNTRIES

SAMPLE_WG_KEY = "A" * 43 + "="


class WireGuardPreflightAndTuningTests(ScriptTestCase):
    def test_proton_conf_comment_parser_and_preflight_warnings(self) -> None:
        conf_off = f"""
[Interface]
# Bouncing = 0
# NetShield = 1
# Moderate NAT = on
# NAT-PMP (Port Forwarding) = off
# VPN Accelerator = on
PrivateKey = {SAMPLE_WG_KEY}
Address = 10.2.0.2/32
DNS = 10.2.0.1

[Peer]
# CH#1
PublicKey = {"B" * 43}=
AllowedIPs = 0.0.0.0/0
Endpoint = 198.51.100.1:51820
"""
        meta = WIREGUARD.parse_wireguard_conf_metadata(conf_off)
        self.assertTrue(meta["is_proton_conf"])
        self.assertIs(meta["nat_pmp"], False)
        self.assertIs(meta["moderate_nat"], True)
        self.assertEqual(meta["netshield"], 1)
        self.assertIs(meta["vpn_accelerator"], True)
        self.assertEqual(meta["bouncing"], 0)
        # Never expose key or endpoint in metadata.
        self.assertNotIn(SAMPLE_WG_KEY, json.dumps(meta))
        self.assertNotIn("198.51.100.1", json.dumps(meta))

        pf_warnings = WIREGUARD.preflight_wireguard_warnings(meta, "port-forwarding")
        codes = {w["code"] for w in pf_warnings}
        self.assertIn("nat_pmp_disabled", codes)
        self.assertIn("moderate_nat_conflict", codes)

        no_pf_warnings = WIREGUARD.preflight_wireguard_warnings(
            meta, "port-forwarding-off"
        )
        self.assertEqual(no_pf_warnings, [])

        conf_on = f"""
[Interface]
# NAT-PMP (Port Forwarding) = on
# Moderate NAT = off
PrivateKey = {SAMPLE_WG_KEY}
"""
        meta_on = WIREGUARD.parse_wireguard_conf_metadata(conf_on)
        self.assertIs(meta_on["nat_pmp"], True)
        self.assertEqual(
            WIREGUARD.preflight_wireguard_warnings(meta_on, "port-forwarding"), []
        )

    def test_wireguard_key_inspect_cli_json_redacts_private_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            state_dir.mkdir(mode=0o755)
            conf = Path(tmp) / "proton.conf"
            conf.write_text(
                f"[Interface]\n"
                f"# NAT-PMP (Port Forwarding) = off\n"
                f"# NetShield = 2\n"
                f"PrivateKey = {SAMPLE_WG_KEY}\n"
            )
            proc = subprocess.run(
                [
                    str(REPO / "gluetun-stack"),
                    "wireguard-key",
                    "inspect",
                    "--wg-conf",
                    str(conf),
                    "--vpn-mode",
                    "port-forwarding",
                    "--json",
                ],
                env={**os.environ, "GLUETUN_STACK_HOME": str(state_dir)},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn(SAMPLE_WG_KEY, proc.stdout)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["valid_private_key"])
            self.assertIs(payload["metadata"]["nat_pmp"], False)
            self.assertEqual(payload["warnings"][0]["code"], "nat_pmp_disabled")

    def test_city_hostname_and_mtu_validation(self) -> None:
        for city in ("Zurich", "São Paulo", "San José", "Bogotá", "New York"):
            self.assertTrue(CATALOG.is_safe_city_name(city), city)
        for bad_city in ("", "Zurich,Geneva", "Bad$City", "Bad\nCity", " Leading"):
            self.assertFalse(CATALOG.is_safe_city_name(bad_city), bad_city)

        self.assertTrue(CATALOG.is_safe_hostname("ch-01.protonvpn.net"))
        self.assertTrue(CATALOG.is_safe_hostname("node-ar-04.protonvpn.net"))
        for bad_host in ("", "localhost", "UPPER.protonvpn.net", "a b.net", "a;b.net"):
            self.assertFalse(CATALOG.is_safe_hostname(bad_host), bad_host)

        for valid_mtu in ("1280", "1320", "1380", "1420"):
            self.assertEqual(COMPOSE.parse_wireguard_mtu(valid_mtu), int(valid_mtu))
        for bad_mtu in ("", "0", "1279", "1421", "01320", "-1320", "abc"):
            with self.assertRaises(ValueError, msg=bad_mtu):
                COMPOSE.parse_wireguard_mtu(bad_mtu)

        self.assertEqual(
            WIREGUARD.parse_link_mtu(
                "3: tun0: <POINTOPOINT,NOARP,UP,LOWER_UP> mtu 1320 qdisc fq_codel"
            ),
            1320,
        )
        self.assertIsNone(
            WIREGUARD.parse_link_mtu("1: lo: <LOOPBACK,UP> mtu 65536 qdisc noqueue")
        )

    def test_catalog_cities_and_selection_intersection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            catalog = Path(tmp) / "servers.json"
            catalog.write_text(
                json.dumps(
                    {
                        "protonvpn": {
                            "version": 1,
                            "timestamp": 1700000000,
                            "servers": [
                                {
                                    "vpn": "wireguard",
                                    "country": "Switzerland",
                                    "city": "Zurich",
                                    "hostname": "ch-01.protonvpn.net",
                                    "port_forward": True,
                                    "ips": ["198.51.100.10"],
                                },
                                {
                                    "vpn": "wireguard",
                                    "country": "Switzerland",
                                    "city": "Geneva",
                                    "hostname": "ch-02.protonvpn.net",
                                    "port_forward": False,
                                    "ips": ["198.51.100.11"],
                                },
                                {
                                    "vpn": "wireguard",
                                    "country": "Brazil",
                                    "city": "São Paulo",
                                    "hostname": "br-01.protonvpn.net",
                                    "port_forward": True,
                                    "ips": ["198.51.100.12"],
                                },
                            ],
                        }
                    }
                )
            )
            by_country = CATALOG.cities_by_country_from_catalog(
                catalog, "port-forwarding"
            )
            self.assertEqual([c["name"] for c in by_country["Switzerland"]], ["Zurich"])
            self.assertEqual([c["name"] for c in by_country["Brazil"]], ["São Paulo"])

            ok = CATALOG.servers_for_selection(
                catalog,
                "port-forwarding",
                ["Switzerland", "Brazil"],
                cities=["Zurich", "Geneva"],
            )
            self.assertEqual(ok["matched_count"], 1)
            self.assertEqual(ok["missing_cities"], ["Geneva"])

            empty = CATALOG.servers_for_selection(
                catalog,
                "port-forwarding",
                ["Switzerland"],
                cities=["Geneva"],
            )
            self.assertEqual(empty["matched_count"], 0)

    def test_compose_mtu_overlay_and_parity(self) -> None:
        mtu_env = compose_environment(REPO / "compose.mtu.yaml", "gluetun")
        self.assertIn("WIREGUARD_MTU", mtu_env)

        for profile in ("full", "vpn-only"):
            with_mtu = COMPOSE.compose_file_paths(
                REPO, "docker", profile=profile, proxy_enabled=True, mtu_enabled=True
            )
            without_mtu = COMPOSE.compose_file_paths(
                REPO, "docker", profile=profile, proxy_enabled=True, mtu_enabled=False
            )
            self.assertTrue(any(p.endswith("compose.mtu.yaml") for p in with_mtu))
            self.assertFalse(any(p.endswith("compose.mtu.yaml") for p in without_mtu))

        base_env = compose_environment(REPO / "compose.yaml", "gluetun")
        for key in ("SERVER_CITIES", "SERVER_HOSTNAMES"):
            self.assertIn(key, base_env)

    def test_config_set_and_countries_json_include_cities_hostnames_mtu(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            state_dir.mkdir(mode=0o755)
            downloads = Path(tmp) / "downloads"
            downloads.mkdir(mode=0o755)
            (state_dir / ".env").write_text(
                f"DOWNLOADS_PATH={downloads}\nTZ=UTC\n"
            )
            (state_dir / ".env").chmod(0o600)
            (state_dir / "state").mkdir(mode=0o755)
            (state_dir / "state/servers.json").write_text(
                json.dumps(
                    {
                        "protonvpn": {
                            "version": 1,
                            "timestamp": 1700000000,
                            "servers": [
                                {
                                    "vpn": "wireguard",
                                    "country": "Switzerland",
                                    "city": "Zurich",
                                    "hostname": "ch-01.protonvpn.net",
                                    "port_forward": True,
                                    "ips": ["198.51.100.10"],
                                }
                            ],
                        }
                    }
                )
            )
            rc = CLI_CONFIG.manage_config(
                REPO,
                state_dir,
                [
                    "set",
                    "--cities",
                    "Zurich",
                    "--hostnames",
                    "ch-01.protonvpn.net",
                    "--wireguard-mtu",
                    "1320",
                    "--json",
                ],
            )
            self.assertEqual(rc, 0)
            resp = CLI_COUNTRIES.build_countries_response(state_dir, "port-forwarding")
            ch = next(c for c in resp["countries"] if c["name"] == "Switzerland")
            self.assertEqual(ch["cities"][0]["name"], "Zurich")
            self.assertEqual(ch["cities"][0]["hostnames"], ["ch-01.protonvpn.net"])

    def test_checker_verifies_configured_wireguard_mtu(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "project"
            project.mkdir()
            copy_project_files(
                project,
                "compose.yaml",
                "stack-compose.sh",
                "check-connection.sh",
            )
            (project / "gluetun").mkdir()
            for name in ("control-server-auth.toml", "post-rules.txt"):
                (project / "gluetun" / name).write_text(
                    (REPO / "gluetun" / name).read_text()
                )
            downloads = Path(tmp) / "downloads"
            downloads.mkdir()
            env_file = project / ".env"
            env_file.write_text(
                f"DOWNLOADS_PATH={downloads}\n"
                "TZ=UTC\n"
                "VPN_MODE=port-forwarding\n"
                "VPN_PORT_FORWARDING=on\n"
                "PORT_FORWARD_ONLY=on\n"
                "SECURE_CORE_ONLY=off\n"
                "SERVER_COUNTRIES=Switzerland\n"
                "WIREGUARD_MTU=1320\n"
            )
            env_file.chmod(0o600)
            qbt_conf = project / "qbittorrent/config/qBittorrent/config"
            qbt_conf.mkdir(parents=True)
            (qbt_conf / "qBittorrent.conf").write_text(
                (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
            )
            fake_bin = Path(tmp) / "bin"
            fake_bin.mkdir()
            install_fake_podman(fake_bin)
            env_missing = {
                **os.environ,
                "PATH": f"{fake_bin}:{os.environ['PATH']}",
                "PODMAN_LOG": str(Path(tmp) / "podman.log"),
            }
            proc = subprocess.run(
                ["sh", str(project / "check-connection.sh")],
                cwd=project,
                env=env_missing,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("WIREGUARD_MTU=1320", proc.stderr)


if __name__ == "__main__":
    unittest.main()
