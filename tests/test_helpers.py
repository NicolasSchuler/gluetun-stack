"""lib/: the VPN mode table, country grammar, and dotenv reader."""

from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from support import (
    LIB,
    REPO,
    ScriptTestCase,
    gluetun_environment,
)

# support puts lib/ on sys.path, so the package imports must follow it.
# isort: split
import stack_helpers
from gluetun_stack import catalog as CATALOG
from gluetun_stack import compose as COMPOSE
from gluetun_stack import compose_checks as COMPOSE_CHECKS
from gluetun_stack import constants as CONSTANTS
from gluetun_stack import dotenv as DOTENV
from gluetun_stack import errors as ERRORS
from gluetun_stack import fs_security as FS_SECURITY
from gluetun_stack import geoip as GEOIP_FILES
from gluetun_stack import helper_verbs as HELPER_VERBS
from gluetun_stack import host_paths as HOST_PATHS
from gluetun_stack import monitor_state as MONITOR_STATE
from gluetun_stack import netns as NETNS
from gluetun_stack import qbt_policy as QBT_POLICY
from gluetun_stack import runtime_notes as RUNTIME_NOTES
from gluetun_stack import vpn_proxy as VPN_PROXY
from gluetun_stack.cli import diagnose as DIAGNOSE

# The shape of `iptables -S` on a running stack with gluetun/post-rules.txt loaded.
LIVE_IPTABLES_RULES = (
    "-P INPUT DROP\n"
    "-P FORWARD DROP\n"
    "-P OUTPUT DROP\n"
    "-A INPUT -i lo -j ACCEPT\n"
    "-A INPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT\n"
    "-A INPUT -d 172.18.0.0/16 -i eth0 -j ACCEPT\n"
    "-A OUTPUT -o lo -j ACCEPT\n"
    "-A OUTPUT ! -o tun0 -p tcp -m tcp --dport 53 -j DROP\n"
    "-A OUTPUT ! -o tun0 -p udp -m udp --dport 53 -j DROP\n"
    "-A OUTPUT -s 10.2.0.2/32 ! -o tun0 -j DROP\n"
    "-A OUTPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT\n"
    "-A OUTPUT -s 172.18.0.2/32 -d 172.18.0.0/16 -o eth0 -j ACCEPT\n"
    "-A OUTPUT -d 185.159.157.10/32 -o eth0 -p udp -m udp --dport 51820 -j ACCEPT\n"
    "-A OUTPUT -o tun0 -j ACCEPT"
)


class VpnModeTableTests(ScriptTestCase):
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
            . ./lib/vpn-mode.sh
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
            . ./lib/vpn-mode.sh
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


class CountryGrammarTests(ScriptTestCase):
    def test_catalog_country_names_cannot_inject_dotenv_syntax(self) -> None:
        catalog = self.temporary_directory() / "servers.json"
        valid_server = {"vpn": "wireguard", "country": "Switzerland"}
        catalog.write_text(
            json.dumps({"version": 1, "protonvpn": {"servers": [valid_server]}})
        )
        self.assertEqual(
            CATALOG.countries_from_catalog(catalog, "port-forwarding-off"),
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
                catalog.write_text(
                    json.dumps(
                        {"version": 1, "protonvpn": {"servers": [malicious_server]}}
                    )
                )
                with self.assertRaises(ERRORS.CatalogError):
                    CATALOG.countries_from_catalog(
                        catalog, "port-forwarding-off"
                    )

        # Comma-containing ISO labels (e.g. Gluetun's "Palestine, State of")
        # are skipped instead of breaking the whole catalog, while real dotenv
        # injection attempts still fail closed even alongside valid servers.
        catalog.write_text(
            json.dumps(
                {
                    "version": 1,
                    "protonvpn": {
                        "servers": [
                            valid_server,
                            {"vpn": "wireguard", "country": "Palestine, State of"},
                        ]
                    },
                }
            )
        )
        self.assertEqual(
            CATALOG.countries_from_catalog(catalog, "port-forwarding-off"),
            ["Switzerland"],
        )
        for injection in (
            "Switzerland\nCOMPOSE_FILE=elsewhere.yaml",
            "Switzerland=Chile",
            "${COMPOSE_FILE}",
        ):
            catalog.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "protonvpn": {
                            "servers": [
                                valid_server,
                                {"vpn": "wireguard", "country": injection},
                            ]
                        },
                    }
                )
            )
            with self.assertRaises(ERRORS.CatalogError):
                CATALOG.countries_from_catalog(catalog, "port-forwarding-off")


class DotenvTests(ScriptTestCase):
    """The checker's literal dotenv reader for script-only settings."""

    def env_value(self, content: str, key: str = "IP_CHECK_URL"):
        path = self.temporary_directory() / ".env"
        path.write_text(content)
        return subprocess.run(
            [sys.executable, str(LIB / "stack_helpers.py"), "env-value",
             str(path), key],
            capture_output=True, text=True, check=False,
        )

    def test_comments_quotes_and_last_definition_win(self):
        path = self.temporary_directory() / ".env"
        path.write_text(
            "IP_CHECK_URL=https://discard.example\n"
            "export IP_CHECK_URL='https://kept.example/ip' # trailing comment\n"
            "EMPTY= # empty\n"
            "QUOTED=\"https://double.example/ip\"\n"
            "DOWNLOADS_PATH=${HOME}/qbit\n"
        )
        self.assertEqual(
            DOTENV.dotenv_value(path, "IP_CHECK_URL"), "https://kept.example/ip"
        )
        self.assertEqual(DOTENV.dotenv_value(path, "EMPTY"), "")
        self.assertEqual(
            DOTENV.dotenv_value(path, "QUOTED"), "https://double.example/ip"
        )
        # Interpolation elsewhere stays Compose's business and is not an error.
        self.assertIsNone(DOTENV.dotenv_value(path, "MISSING"))

    def test_interpolation_in_the_requested_key_is_refused(self):
        for line in ('IP_CHECK_URL=${BASE}/ip', 'IP_CHECK_URL="${BASE}/ip"'):
            with self.subTest(line=line):
                result = self.env_value(f"BASE=https://x.example\n{line}\n")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("interpolation", result.stderr)
        # Single quotes are literal, exactly as Compose reads them.
        literal = self.env_value("IP_CHECK_URL='${BASE}/ip'\n")
        self.assertEqual(literal.returncode, 0, literal.stderr)
        self.assertEqual(literal.stdout.strip(), "${BASE}/ip")

    def test_absent_key_and_malformed_input_have_distinct_statuses(self):
        self.assertEqual(self.env_value("TZ=Europe/Berlin\n").returncode, 1)
        malformed = self.env_value('IP_CHECK_URL="private-value\n')
        self.assertEqual(malformed.returncode, 2)
        self.assertNotIn("private-value", malformed.stderr)
        self.assertEqual(self.env_value("not an assignment\n").returncode, 2)


class ManagedEnvTests(ScriptTestCase):
    def test_managed_block_replaces_exported_and_spaced_assignments(self):
        path = self.temporary_directory() / ".env"
        path.write_text(
            "DOWNLOADS_PATH=/data\n"
            "export VPN_MODE=secure-core\n"
            "SERVER_COUNTRIES = Chile\n"
            "# SERVER_COUNTRIES=commented stays\n"
        )
        DOTENV.write_managed_env(
            path, {"VPN_MODE": "port-forwarding", "SERVER_COUNTRIES": "Switzerland"}
        )
        lines = path.read_text().splitlines()
        self.assertIn("DOWNLOADS_PATH=/data", lines)
        self.assertIn("# SERVER_COUNTRIES=commented stays", lines)
        self.assertEqual(
            [line for line in lines if "VPN_MODE=" in line],
            ["VPN_MODE=port-forwarding"],
        )
        self.assertEqual(
            [line for line in lines if line.startswith("SERVER_COUNTRIES")],
            ["SERVER_COUNTRIES=Switzerland"],
        )
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class QbittorrentSettingsTests(ScriptTestCase):
    """One table drives the startup file check and the runtime API check."""

    def test_the_tracked_seed_satisfies_the_startup_check(self):
        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        self.assertEqual(QBT_POLICY.qbt_config_problems(seed), [])

    def test_qbittorrent_values_must_be_in_their_effective_sections(self):
        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        misplaced = seed.replace("[BitTorrent]", "[Other]")
        problems = QBT_POLICY.qbt_config_problems(misplaced)
        self.assertTrue(any("Session\\Encryption" in problem for problem in problems))
        self.assertTrue(any("must be bound" in problem for problem in problems))
        duplicate = seed.replace(
            "Session\\Interface=lo", "Session\\Interface=lo\nSession\\Interface=eth0"
        )
        self.assertIn(
            "duplicate settings", QBT_POLICY.qbt_config_problems(duplicate)[0]
        )
        for extra_block, expected in (
            ("\n[%41utoRun]\nenabled=true\n", "[AutoRun]"),
            ("\n[AutoRun\\OnTorrentAdded]\nEnabled=true\n", "[AutoRun]"),
            (
                "\n[Preferences/WebUI]\nReverseProxySupportEnabled=true\n",
                "[Preferences]",
            ),
            ("\n[General]\nAutoRun\\enabled=true\n", "[AutoRun]"),
            ("\n[%ZZ]\nKey=1\n", "malformed or duplicate"),
        ):
            with self.subTest(extra_block=extra_block):
                problems = QBT_POLICY.qbt_config_problems(seed + extra_block)
                self.assertTrue(
                    any(expected in problem for problem in problems), problems
                )
        # Unrelated keys in [General] remain accepted.
        self.assertEqual(
            QBT_POLICY.qbt_config_problems(seed + "\n[General]\nUnrelated=1\n"), []
        )

    def test_a_missing_line_or_interface_is_reported(self):
        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        broken = seed.replace(
            "WebUI\\CSRFProtection=true", "WebUI\\CSRFProtection=false"
        )
        broken = broken.replace("Session\\Interface=lo", "Session\\Interface=eth0")
        problems = QBT_POLICY.qbt_config_problems(broken)
        self.assertEqual(len(problems), 2, problems)

    def safe_preferences(self) -> dict[str, object]:
        preferences = {
            key: expected for _, key, expected in QBT_POLICY.QBT_SETTINGS if key
        }
        preferences.update(
            current_network_interface="tun0",
            listen_port=6881,
            web_ui_domain_list="127.0.0.1;localhost",
        )
        return preferences

    def test_runtime_violations_are_named(self):
        preferences = self.safe_preferences()
        self.assertEqual(QBT_POLICY.evaluate_preferences(preferences)[1], [])
        preferences["autorun_enabled"] = True
        # bool is an int subclass: True must not satisfy "encryption == 1".
        preferences["encryption"] = True
        violations = QBT_POLICY.evaluate_preferences(preferences)[1]
        self.assertEqual(len(violations), 2, violations)
        self.assertTrue(any("autorun_enabled" in v for v in violations))
        self.assertTrue(any("encryption" in v for v in violations))

    def test_only_the_parked_port_zero_may_read_as_random(self):
        # qBittorrent reports random_port as `port == 0`, so the down hook's
        # parked state (lo, port 0) always reads random_port=true.
        parked = self.safe_preferences()
        parked.update(current_network_interface="lo", listen_port=0, random_port=True)
        self.assertEqual(QBT_POLICY.evaluate_preferences(parked)[1], [])
        for change in (
            {"current_network_interface": "tun0"},
            {"current_network_interface": "eth0"},
            {"listen_port": 6881},
            # bool is an int subclass: False must not pass for port 0.
            {"listen_port": False},
        ):
            with self.subTest(**change):
                preferences = dict(parked, **change)
                violations = QBT_POLICY.evaluate_preferences(preferences)[1]
                self.assertTrue(any("random_port" in v for v in violations))
        # Parking excuses nothing else.
        parked["upnp"] = True
        violations = QBT_POLICY.evaluate_preferences(parked)[1]
        self.assertEqual(len(violations), 1, violations)
        self.assertIn("upnp", violations[0])
        # A parked state still has to report the preference at all.
        parked["upnp"] = False
        del parked["random_port"]
        with self.assertRaises(QBT_POLICY.PreferencesError):
            QBT_POLICY.evaluate_preferences(parked)
        parked["upnp"] = True
        self.assertIn("upnp", QBT_POLICY.evaluate_preferences(parked)[1][0])

    def test_a_missing_safety_preference_is_not_a_pass(self):
        preferences = self.safe_preferences()
        del preferences["autorun_on_torrent_added_enabled"]
        with self.assertRaises(QBT_POLICY.PreferencesError):
            QBT_POLICY.evaluate_preferences(preferences)


class NamespaceParserTests(ScriptTestCase):
    def test_firewall_requires_complete_unshadowed_dns_rules(self):
        loopback = "-A OUTPUT -o lo -j ACCEPT"
        rules = (
            "-P INPUT DROP\n-P FORWARD DROP\n-P OUTPUT DROP\n"
            f"{loopback}\n"
            "-A OUTPUT ! -o tun0 -p tcp -m tcp --dport 53 -j DROP\n"
            "-A OUTPUT ! -o tun0 -p udp --dport 53 -j DROP\n"
            "-A OUTPUT -s 10.2.0.2/32 ! -o tun0 -j DROP"
        )
        for ipv6 in (False, True):
            self.assertIsNone(NETNS._firewall_rule_problem(rules, ipv6=ipv6))
            for bad in (
                rules.replace("tcp --dport", "tcp ! --dport"),
                rules.replace("-p udp", "! -p udp"),
                rules.replace(loopback, loopback + "\n-A OUTPUT ! -o tun0 -j ACCEPT"),
                rules.replace(loopback, loopback + "\n-A OUTPUT -j OTHER"),
                rules.replace(loopback, "-A OUTPUT -o eth0 -j ACCEPT"),
                rules.replace("-p udp", "-p tcp"),
            ):
                with self.subTest(ipv6=ipv6, rules=bad):
                    self.assertIsNotNone(NETNS._firewall_rule_problem(bad, ipv6=ipv6))

    def test_ipv6_routes_keep_only_global_paths(self):
        table = "\n".join(
            (
                "fe80::/64 dev eth0 proto kernel metric 256 pref medium",
                "fd00::/8 dev eth0 metric 1024",
                "unreachable 2000::/3 dev lo",
                "2001:db8::/32 via fe80::1 dev eth0",
                "default via fe80::1 dev eth0",
                "    nexthop via fe80::2 dev eth0",
            )
        )
        self.assertEqual(
            NETNS.ipv6_global_routes(table),
            ["2001:db8::/32 via fe80::1 dev eth0", "default via fe80::1 dev eth0"],
        )
        with self.assertRaises(ValueError):
            NETNS.ipv6_global_routes("wormhole 2000::/3 dev eth0")

    def test_listen_binding_reads_kernel_byte_order(self):
        addresses = "3: tun0    inet 10.2.0.2/32 scope global tun0"
        header = "  sl  local_address rem_address   st"
        # 10.2.0.2:6881 written the way the kernel does: each word reversed.
        on_tun0 = "   0: 0200020A:1AE1 00000000:0000 0A 0"
        wildcard = "   1: 00000000:1AE1 00000000:0000 0A 0"
        self.assertEqual(
            NETNS.listen_binding(addresses, f"{header}\n{on_tun0}", 6881),
            "bound 10.2.0.2",
        )
        self.assertEqual(
            NETNS.listen_binding(addresses, f"{header}\n{on_tun0}\n{wildcard}", 6881),
            "elsewhere 0.0.0.0",
        )
        self.assertEqual(NETNS.listen_binding(addresses, header, 6881), "not-listening")
        self.assertEqual(
            NETNS.listen_binding("", f"{header}\n{on_tun0}", 6881),
            "elsewhere 10.2.0.2",
        )
        self.assertEqual(NETNS.listen_binding("", header, 6881), "no-tunnel-interface")

    def test_ipv4_canonicalization_rejects_ambiguous_spellings(self):
        self.assertEqual(NETNS.canonical_ipv4("203.0.113.7"), "203.0.113.7")
        for value in ("203.000.113.007", "2001:db8::1", "<html>", ""):
            with self.subTest(value=value):
                self.assertIsNone(NETNS.canonical_ipv4(value))


class CatalogTests(ScriptTestCase):
    def write_catalog(self, servers: list[dict[str, object]]) -> Path:
        catalog = self.temporary_directory() / "servers.json"
        catalog.write_text(
            json.dumps(
                {
                    "version": 1,
                    "othervpn": {
                        "version": 1,
                        "timestamp": 1700000000,
                        "servers": [
                            {
                                "vpn": "wireguard",
                                "country": "IgnoredProviderLand",
                                "secure_core": True,
                                "port_forward": True,
                                "ips": ["203.0.113.20"],
                            }
                        ],
                    },
                    "protonvpn": {
                        "version": 1,
                        "timestamp": 1700000000,
                        "servers": servers,
                    },
                }
            )
        )
        return catalog

    def countries_for_mode(self, catalog: Path, mode: str, selected: str):
        return subprocess.run(
            [
                sys.executable,
                str(LIB / "stack_helpers.py"),
                "countries-for-mode",
                "--catalog",
                str(catalog),
                "--mode",
                mode,
                "--selected",
                selected,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_mode_compatibility_is_checked_before_startup(self):
        catalog = self.write_catalog(
            [
                {"vpn": "wireguard", "country": "Switzerland", "secure_core": True},
                {"vpn": "wireguard", "country": "Chile", "port_forward": True},
            ]
        )
        some = self.countries_for_mode(catalog, "secure-core", "Switzerland,Chile")
        self.assertEqual(some.returncode, 0, some.stderr)
        self.assertEqual(some.stdout.strip(), "Chile")
        none = self.countries_for_mode(catalog, "secure-core", "Chile")
        self.assertEqual(none.returncode, 1)
        missing = self.countries_for_mode(
            catalog.with_name("absent.json"), "secure-core", "Chile"
        )
        self.assertEqual(missing.returncode, 3)

    def test_printed_catalog_text_cannot_carry_terminal_escapes(self):
        catalog = self.write_catalog(
            [
                {
                    "country": "Switzerland\x1b]0;owned\x07",
                    "server_name": "CH#1\x1b[2J",
                    "ips": ["203.0.113.20"],
                }
            ]
        )
        self.assertEqual(
            CATALOG.proton_server(catalog, "203.0.113.20"),
            ("Switzerland]0;owned", "CH#1[2J"),
        )

    def test_catalog_reads_protonvpn_section_and_rejects_flat_layout(self):
        catalog = self.write_catalog(
            [{"vpn": "wireguard", "country": "Iceland", "port_forward": True}]
        )
        self.assertEqual(
            CATALOG.countries_from_catalog(catalog, "port-forwarding"),
            ["Iceland"],
        )
        flat = self.temporary_directory() / "flat.json"
        flat.write_text(
            json.dumps({"servers": [{"vpn": "wireguard", "country": "Iceland"}]})
        )
        with self.assertRaises(ERRORS.CatalogError):
            CATALOG.load_servers(flat)


class RuntimeNoteTests(unittest.TestCase):
    ENDPOINT = "unix:///Users/me/.docker/run/docker.sock"

    def note(self, answer, engine="docker", name="desktop-linux", endpoint=ENDPOINT):
        with (
            patch.object(
                RUNTIME_NOTES,
                "verified_engine_command",
                side_effect=lambda eng, nm, _ep, args: (
                    0,
                    ["docker", "--context", nm, *args]
                    if eng == "docker"
                    else ["podman", "--connection", nm, *args],
                ),
            ),
            patch.object(
                RUNTIME_NOTES, "run_bounded", return_value=(0, answer)
            ) as run,
        ):
            return RUNTIME_NOTES.runtime_note(engine, name, endpoint), run.call_count

    def test_an_old_docker_desktop_is_named(self) -> None:
        for version, warned in {
            b"Docker Desktop 4.96.3 (1)\n": True,
            b"Docker Desktop 4.97.0 (2)\n": False,
            b"Docker Desktop 5.0.0 (3)\n": False,
            b"Docker Engine - Community\n": False,
            b"": False,
        }.items():
            with self.subTest(version):
                note, _ = self.note(version)
                self.assertEqual("CVE-2026-99999" in (note or ""), warned, note)

    def test_untested_runtimes_are_named(self) -> None:
        orbstack = "unix:///Users/me/.orbstack/run/docker.sock"
        self.assertIn("OrbStack", self.note(b"", name="orbstack")[0] or "")
        self.assertIn(
            "OrbStack", self.note(b"", name="default", endpoint=orbstack)[0] or ""
        )
        podman = (
            "podman",
            "mine",
            "ssh://core@127.0.0.1:2222/run/user/501/podman/podman.sock",
        )
        machines = [
            {"Name": "other", "Port": 1111, "VMType": "applehv"},
            {"Name": "mine", "Port": 2222, "VMType": "libkrun"},
        ]
        listed = json.dumps(machines).encode()
        self.assertIn("libkrun", self.note(listed, *podman)[0] or "")
        machines[0]["VMType"], machines[1]["VMType"] = "libkrun", "applehv"
        self.assertIsNone(self.note(json.dumps(machines).encode(), *podman)[0])
        self.assertIsNone(self.note(b"not json", *podman)[0])

    def test_colima_costs_no_question(self) -> None:
        colima = "unix:///Users/me/.colima/default/docker.sock"
        self.assertEqual(
            self.note(b"", name="colima", endpoint=colima), (None, 0)
        )

    def test_a_question_without_an_answer_gives_no_note(self) -> None:
        with (
            patch.object(
                RUNTIME_NOTES,
                "verified_engine_command",
                return_value=(0, ["docker", "version"]),
            ),
            patch.object(RUNTIME_NOTES, "run_bounded", side_effect=OSError),
        ):
            self.assertIsNone(
                RUNTIME_NOTES.runtime_note("docker", "desktop-linux", self.ENDPOINT)
            )

    def test_unverified_endpoint_never_runs_docker_version(self) -> None:
        with (
            patch.object(
                RUNTIME_NOTES, "verified_engine_command", return_value=(3, [])
            ),
            patch.object(RUNTIME_NOTES, "run_bounded") as run,
        ):
            self.assertIsNone(
                RUNTIME_NOTES.runtime_note("docker", "desktop-linux", self.ENDPOINT)
            )
            run.assert_not_called()


class BoundedCommandSignalTests(unittest.TestCase):
    def test_a_second_signal_does_not_interrupt_the_cleanup(self) -> None:
        # The second signal arrives at the worst moment: just before the kill.
        script = '''
import os, signal, subprocess, sys
from gluetun_stack import process
real = os.killpg
def killpg(group, number):
    os.kill(os.getpid(), signal.SIGTERM)
    real(group, number)
os.killpg = killpg
select = __import__("select")
wait = select.select
def first_signal(*arguments):
    os.kill(os.getpid(), signal.SIGTERM)
    return wait(*arguments)
select.select = first_signal
real_popen = subprocess.Popen
def popen(*arguments, **options):
    child = real_popen(*arguments, **options)
    print(child.pid, flush=True)
    return child
subprocess.Popen = popen
print(process.run_bounded(["sleep", "30"], 20, 64)[0])
'''
        result = subprocess.run(
            [sys.executable, "-c", script],
            env={**os.environ, "PYTHONPATH": str(LIB)},
            text=True,
            capture_output=True,
            check=False,
            timeout=20,
        )
        child, status = result.stdout.split()
        self.assertEqual(status, "143", result.stderr)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(child), 0)


class LongMonitorLogTests(unittest.TestCase):
    def test_rotation_keeps_the_newest_lines(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "monitor.log"
            lines = [f"line {number}" for number in range(MONITOR_STATE.MAX_LOG_LINES)]
            log.write_text("\n".join(lines) + "\n")
            with log.open("r+b") as handle:
                MONITOR_STATE.rotate_log_fd(handle.fileno())
                self.assertEqual(log.read_text().splitlines(), lines)
                handle.seek(0, 2)
                handle.write(b"one more\n")
                handle.flush()
                MONITOR_STATE.rotate_log_fd(handle.fileno())
            kept = log.read_text().splitlines()
            self.assertEqual(kept[-2:], [lines[-1], "one more"])
            self.assertEqual(len(kept), MONITOR_STATE.RETAINED_LOG_LINES)

    def test_diagnose_reads_the_end_of_a_long_log(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory).resolve()
            (state / ".monitor").mkdir(mode=0o700)
            log = state / ".monitor/monitor.log"
            # 26-byte lines never end on the 512 KiB limit, so one line is cut.
            log.write_text("203.0.113.250 is a line..\n" * 40_000 + "the end\n")
            log.chmod(0o600)
            self.assertGreater(
                log.stat().st_size, DIAGNOSE.MAX_DIAGNOSTIC_LOG_BYTES
            )
            lines = DIAGNOSE._read_recent_monitor_log_lines(state, 10**6)
            self.assertEqual(lines[-1], "the end")
            self.assertEqual(set(lines[:-1]), {"203.0.113.250 is a line.."})


class SmallHelperTests(ScriptTestCase):
    def test_compose_inventory_accepts_both_formats_and_rejects_duplicates(self):
        rows = [
            {"Service": "qbittorrent", "ID": "qbt-id"},
            {"Service": "gluetun", "ID": "gluetun-id"},
        ]
        for output in (json.dumps(rows), "\n".join(map(json.dumps, rows))):
            self.assertEqual(
                COMPOSE_CHECKS.compose_inventory(output), ["gluetun-id", "qbt-id", "-"]
            )
        with self.assertRaisesRegex(ValueError, "one per service"):
            COMPOSE_CHECKS.compose_inventory(json.dumps(rows + rows))

    def test_bounded_output_rejects_oversized_and_slow_streams(self):
        for script, expected in (
            ('print("x" * 65)', "output exceeds"),
            (
                "import time\nwhile True:\n print('x', flush=True)\n time.sleep(.1)",
                "deadline",
            ),
        ):
            with self.subTest(expected=expected):
                result = subprocess.run(
                    [
                        sys.executable,
                        str(LIB / "stack_helpers.py"),
                        "bounded-output",
                        "0.7",
                        "64",
                        sys.executable,
                        "-c",
                        script,
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=5,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertIn(expected, result.stderr)

    def test_port_in_use_tells_a_listener_from_a_free_port(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            self.assertTrue(NETNS.port_in_use(port))
        self.assertFalse(NETNS.port_in_use(port))

    def test_geoip_releases_roll_back_across_the_year(self):
        self.assertEqual(
            GEOIP_FILES.geoip_release_candidates(date(2027, 1, 3)),
            ["2027-01", "2026-12"],
        )
        self.assertEqual(
            GEOIP_FILES.geoip_release_candidates(date(2026, 10, 7)),
            ["2026-10", "2026-09"],
        )

    def test_validate_countries_rejects_help_flags_and_spaces(self) -> None:
        for flag in ("--help", "-h", "Switzerland,,Chile", "Switzerland\nChile"):
            res = subprocess.run(
                [
                    sys.executable,
                    str(LIB / "stack_helpers.py"),
                    "validate-countries",
                    "--",
                    flag,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res.returncode, 0, flag)
        ok = subprocess.run(
            [
                sys.executable,
                str(LIB / "stack_helpers.py"),
                "validate-countries",
                "--",
                "Switzerland, Chile",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)

    def test_hardened_helper_edges(self) -> None:
        # add_trackers_enabled sanitizes ANSI/newlines; missing required keys fails.
        prefs = {key: expected for _, key, expected in QBT_POLICY.QBT_SETTINGS if key}
        prefs.update(
            current_network_interface="tun0",
            listen_port=6881,
            web_ui_domain_list="127.0.0.1;localhost",
            add_trackers_enabled="true\nFAKE\x1b[2J",
        )
        fields, _ = QBT_POLICY.evaluate_preferences(prefs)
        self.assertEqual(fields[2], "truefake[2j")
        del prefs["listen_port"]
        with self.assertRaises(QBT_POLICY.PreferencesError):
            QBT_POLICY.evaluate_preferences(prefs)

        # ipv6_global_routes does not silently skip `throw`.
        with self.assertRaises(ValueError):
            NETNS.ipv6_global_routes("throw 2000::/3 dev lo")

        # listen_binding requires a header and a valid port.
        with self.assertRaises(ValueError):
            NETNS.listen_binding("", "0: 00000000:1AE1 00000000:0000 0A", 6881)
        with self.assertRaises(ValueError):
            NETNS.listen_binding("", "  sl  local_address rem_address   st", 0)

        # missing/true [Network] PortForwardingEnabled fails; unsafe value isn't echoed.
        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        autorun_bad = seed + "\nAutoRun\\enabled=SECRET_VALUE\n"
        autorun_problems = QBT_POLICY.qbt_config_problems(autorun_bad)
        self.assertTrue(autorun_problems)
        self.assertNotIn("SECRET_VALUE", "\n".join(autorun_problems))
        # H3: Qt %XX escapes, `/` subkeys, and case duplicates are rejected.
        for qt_variant in (
            seed + "\nWebUI%5CUseUPnP=true\n",
            seed.replace("WebUI\\CSRFProtection=true", "WebUI%5CCSRFProtection=true"),
            seed + "\nWebUI%5CUseUPnP=false\n",
            seed + "\n[preferences]\nWebUI\\csrfprotection=false\n",
            seed + "\nAutoRun/enabled=true\n",
        ):
            self.assertTrue(
                QBT_POLICY.qbt_config_problems(qt_variant), qt_variant[-60:]
            )

        upnp_bad = seed.replace("WebUI\\UseUPnP=false", "WebUI\\UseUPnP=true")
        self.assertTrue(QBT_POLICY.qbt_config_problems(upnp_bad))
        pf_missing = seed.replace("PortForwardingEnabled=false", "")
        self.assertTrue(QBT_POLICY.qbt_config_problems(pf_missing))
        pf_enabled = seed.replace(
            "PortForwardingEnabled=false", "PortForwardingEnabled=true"
        )
        self.assertTrue(QBT_POLICY.qbt_config_problems(pf_enabled))

        # L1 & H2: qbt_prepare_config validates seed, recovers interrupted temp
        # hardlink, rejects unrelated hardlink, and validates qBittorrent_new.conf.
        bad_seed = self.temporary_directory() / "bad-seed.conf"
        bad_seed.write_text("[BitTorrent]\nSession\\Encryption=0\n")
        qbt_root = self.temporary_directory() / "qbt-root"
        installed, seed_problems = QBT_POLICY.qbt_prepare_config(
            qbt_root, Path("qBittorrent/config/qBittorrent.conf"), bad_seed
        )
        self.assertFalse(installed)
        self.assertTrue(seed_problems)
        self.assertFalse((qbt_root / "qBittorrent/config/qBittorrent.conf").exists())

        good_seed = REPO / "qbittorrent/defaults/qBittorrent.conf"
        installed_ok, problems_ok = QBT_POLICY.qbt_prepare_config(
            qbt_root, Path("qBittorrent/config/qBittorrent.conf"), good_seed
        )
        self.assertTrue(installed_ok)
        self.assertEqual(problems_ok, [])
        conf_path = qbt_root / "qBittorrent/config/qBittorrent.conf"
        stale_tmp = conf_path.with_name(".qBittorrent.conf.tmp-" + "a" * 32)
        stale_tmp.hardlink_to(conf_path)
        _, recovered_problems = QBT_POLICY.qbt_prepare_config(
            qbt_root, Path("qBittorrent/config/qBittorrent.conf"), good_seed
        )
        self.assertEqual(recovered_problems, [])
        self.assertFalse(stale_tmp.exists())

        recovery_new = conf_path.with_name("qBittorrent_new.conf")
        recovery_new.write_text(seed + "\nAutoRun\\enabled=true\n")
        _, new_problems = QBT_POLICY.qbt_prepare_config(
            qbt_root, Path("qBittorrent/config/qBittorrent.conf"), good_seed
        )
        self.assertTrue(any("qBittorrent_new.conf" in p for p in new_problems))
        recovery_new.unlink()

        # geoip_is_fresh(path, 0) always returns False.
        db = self.temporary_directory() / "db.mmdb"
        db.write_bytes(b"x")
        self.assertFalse(GEOIP_FILES.geoip_is_fresh(db, 0))

        # gunzip_bounded cleans up on zlib.error, keeps existing target on
        # FileExistsError, and keeps pre-existing target if source is missing.
        import gzip
        import zlib

        corrupt_bytes = bytearray(gzip.compress(b"hello world" * 20))
        corrupt_bytes[10] = 0x06  # reserved deflate block type -> zlib.error
        corrupt_gz = self.temporary_directory() / "corrupt.gz"
        corrupt_gz.write_bytes(bytes(corrupt_bytes))
        corrupt_out = self.temporary_directory() / "corrupt.out"
        with self.assertRaises(zlib.error):
            GEOIP_FILES.gunzip_bounded(corrupt_gz, corrupt_out, 1024)
        self.assertFalse(corrupt_out.exists())

        valid_gz = self.temporary_directory() / "valid.gz"
        with gzip.open(valid_gz, "wb") as handle:
            handle.write(b"ok")
        existing = self.temporary_directory() / "existing.out"
        existing.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            GEOIP_FILES.gunzip_bounded(valid_gz, existing, 1024)
        self.assertEqual(existing.read_bytes(), b"keep")
        with self.assertRaises(FileNotFoundError):
            GEOIP_FILES.gunzip_bounded(valid_gz.with_name("missing.gz"), existing, 1024)
        self.assertEqual(existing.read_bytes(), b"keep")

        # load_servers handles UnicodeDecodeError and RecursionError as CatalogError.
        bad_utf8 = self.temporary_directory() / "bad.json"
        bad_utf8.write_bytes(b"\xff\xfe")
        with self.assertRaises(ERRORS.CatalogError):
            CATALOG.load_servers(bad_utf8)
        deep_json = self.temporary_directory() / "deep.json"
        deep_json.write_text('{"servers": []}')
        with (
            patch.object(
                json, "loads", side_effect=RecursionError("max recursion depth")
            ),
            self.assertRaises(ERRORS.CatalogError),
        ):
            CATALOG.load_servers(deep_json)

        # write_managed_env rejects symlinks and uses .env-* (not ..env-*).
        env_dir = self.temporary_directory()
        target = env_dir / "target"
        target.write_text("KEEP=1\n")
        link = env_dir / ".env"
        link.symlink_to(target)
        with self.assertRaises((OSError, ValueError)):
            DOTENV.write_managed_env(link, {"VPN_MODE": "secure-core"})
        self.assertEqual(target.read_text(), "KEEP=1\n")

        # M11 & L7: Inspect the actual temporary basename created by
        # write_managed_env and confirm .gitignore matches it.
        env_real_dir = self.temporary_directory()
        env_real = env_real_dir / ".env"
        env_real.write_text("KEEP=1\n")
        env_real.chmod(0o600)
        created_temps: list[str] = []
        orig_os_open = os.open

        def spy_open(path_arg, flags, mode=0o777, *, dir_fd=None):
            if isinstance(path_arg, str) and "env-" in path_arg:
                created_temps.append(path_arg)
            return orig_os_open(path_arg, flags, mode, dir_fd=dir_fd)

        with patch.object(os, "open", side_effect=spy_open):
            DOTENV.write_managed_env(env_real, {"VPN_MODE": "secure-core"})
        self.assertEqual(len(created_temps), 1)
        self.assertTrue(created_temps[0].startswith(".env-"))
        ignore_check = subprocess.run(
            ["git", "check-ignore", "-q", created_temps[0]],
            cwd=REPO,
            check=False,
        )
        self.assertEqual(ignore_check.returncode, 0)

        # M2: compose_inventory skips exited one-offs, rejects running one-offs
        # even alone, and handles Compose 2.20 rows lacking Labels.
        oneoff_rows = [
            {"Service": "gluetun", "ID": "gluetun-id", "State": "running"},
            {
                "Service": "gluetun",
                "ID": "oneoff-exited",
                "State": "exited",
                "Labels": "com.docker.compose.oneoff=True",
            },
        ]
        self.assertEqual(
            COMPOSE_CHECKS.compose_inventory(json.dumps(oneoff_rows)),
            ["gluetun-id", "-", "-"],
        )
        oneoff_rows[1]["State"] = "running"
        with self.assertRaisesRegex(ValueError, "one-off"):
            COMPOSE_CHECKS.compose_inventory(json.dumps(oneoff_rows))
        sole_oneoff = [
            {
                "Service": "trackers-sync",
                "ID": "sole-oneoff",
                "State": "running",
                "Labels": {"com.docker.compose.oneoff": "True"},
            }
        ]
        with self.assertRaisesRegex(ValueError, "one-off"):
            COMPOSE_CHECKS.compose_inventory(json.dumps(sole_oneoff))
        rows_220 = [
            {"Service": "gluetun", "ID": "gluetun-id", "State": "running"},
            {"Service": "gluetun", "ID": "oneoff-220", "State": "exited"},
        ]
        self.assertEqual(
            COMPOSE_CHECKS.compose_needs_label_ids(json.dumps(rows_220)),
            ["gluetun-id", "oneoff-220"],
        )
        self.assertEqual(
            COMPOSE_CHECKS.compose_inventory(
                json.dumps(rows_220), {"gluetun-id": False, "oneoff-220": True}
            ),
            ["gluetun-id", "-", "-"],
        )

        # H4 & H2: ipv6_global_routes skips table local route types and
        # preserves forwarding matches alongside `throw` in either order.
        self.assertEqual(
            NETNS.ipv6_global_routes(
                "local 2001:db8::1 dev lo table local\n"
                "multicast ff00::/8 dev eth0 table local\n"
                "anycast 2001:db8::/64 dev eth0 table local\n"
                "broadcast ff02::1 dev eth0 table local\n"
            ),
            [],
        )
        for mixed in (
            "throw 2000::/3 dev lo table 50\n"
            "2000::/3 via fe80::1 dev eth0 table 100 metric 100\n",
            "2000::/3 via fe80::1 dev eth0 table 100\nthrow default dev lo table 200\n",
        ):
            routes_out = NETNS.ipv6_global_routes(mixed)
            self.assertEqual(len(routes_out), 1, routes_out)

        # M7 & M9: listen_binding distinguishes unassigned, elsewhere, ambiguous.
        addrs = (
            "1: lo    inet 127.0.0.1/8 scope host lo\n"
            "2: eth0    inet 10.88.0.30/16 scope global eth0\n"
            "3: tun0    inet 10.2.0.2/32 scope global tun0"
        )
        header = "  sl  local_address rem_address   st"
        stale_tun0 = "   0: 0100020A:1AE1 00000000:0000 0A 0"  # 10.2.0.1:6881
        on_eth0 = "   1: 1E00580A:1AE1 00000000:0000 0A 0"  # 10.88.0.30:6881
        on_shared = "   2: 0200020A:1AE1 00000000:0000 0A 0"  # 10.2.0.2:6881
        self.assertEqual(
            NETNS.listen_binding(addrs, f"{header}\n{stale_tun0}", 6881),
            "unassigned 10.2.0.1",
        )
        self.assertEqual(
            NETNS.listen_binding(addrs, f"{header}\n{on_eth0}", 6881),
            "elsewhere 10.88.0.30",
        )
        overlap_addrs = addrs + "\n2: eth0    inet 10.2.0.2/32 scope global eth0"
        self.assertEqual(
            NETNS.listen_binding(overlap_addrs, f"{header}\n{on_shared}", 6881),
            "ambiguous 10.2.0.2",
        )

        # M1 & L5: partial parked preferences stay indeterminate; malformed values
        # are redacted; invalid tun0 port with missing key stays a violation.
        partial_parked = {
            key: expected for _, key, expected in QBT_POLICY.QBT_SETTINGS if key
        }
        partial_parked["random_port"] = True
        partial_parked["current_network_interface"] = "lo"
        with self.assertRaises(QBT_POLICY.PreferencesError):
            QBT_POLICY.evaluate_preferences(partial_parked)

        partial_bad_port = {"current_network_interface": "tun0", "listen_port": 70000}
        _, bad_port_violations = QBT_POLICY.evaluate_preferences(partial_bad_port)
        self.assertTrue(any("listen_port" in v for v in bad_port_violations))

        partial = {
            "current_network_interface": "tun0",
            "autorun_enabled": "UNTRUSTED_PAYLOAD",
        }
        _, partial_violations = QBT_POLICY.evaluate_preferences(partial)
        self.assertTrue(any("autorun_enabled" in v for v in partial_violations))
        self.assertNotIn("UNTRUSTED_PAYLOAD", "\n".join(partial_violations))
        partial_iface = {"current_network_interface": "SECRET_IFACE"}
        _, iface_violations = QBT_POLICY.evaluate_preferences(partial_iface)
        self.assertTrue(any("current_network_interface" in v for v in iface_violations))
        self.assertNotIn("SECRET_IFACE", "\n".join(iface_violations))

        # M6: bounded_output terminates child after stdout EOF when parent dies.
        child_pid_file = self.temporary_directory() / "post-eof-child.pid"
        helper_script = str(LIB / "stack_helpers.py")
        shell_cmd = (
            f"printf ok; exec >&-; echo $$ > {str(child_pid_file)!r}; exec sleep 60"
        )
        parent_script = (
            "import pathlib, subprocess, sys, time; "
            f"subprocess.Popen([{sys.executable!r}, {helper_script!r}, "
            "'bounded-output', '30', '1024', '/bin/sh', '-c', "
            f"{shell_cmd!r}]); "
            f"marker = pathlib.Path({str(child_pid_file)!r}); "
            "deadline = time.monotonic() + 5\n"
            "while not marker.exists() and time.monotonic() < deadline:\n"
            "    time.sleep(0.05)\n"
            "time.sleep(0.2)\n"
        )
        subprocess.run([sys.executable, "-c", parent_script], check=True)
        self.assertTrue(child_pid_file.exists())
        child_pid = child_pid_file.read_text().strip()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = subprocess.run(
                ["ps", "-p", child_pid, "-o", "state="],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
            if not state:
                break
            time.sleep(0.05)
        self.assertEqual(state, "")

    def test_select_countries_handles_empty_and_small_terminal(self) -> None:
        from support import load_script

        selector = load_script("select_countries", "select-countries.py")

        class FakeScreen:
            def __init__(self, maxyx, keys):
                self._maxyx = maxyx
                self._keys = list(keys)

            def keypad(self, _flag):
                return None

            def erase(self):
                return None

            def getmaxyx(self):
                return self._maxyx

            def addnstr(self, *_args):
                return None

            def refresh(self):
                return None

            def getch(self):
                return self._keys.pop(0) if self._keys else -1

        self.assertIsNone(
            selector.checklist(FakeScreen((24, 80), []), [], set(), "secure-core", [])
        )
        self.assertIsNone(
            selector.checklist(
                FakeScreen((3, 5), [-1]), ["Switzerland"], set(), "secure-core", []
            )
        )

    def test_python_version_guard_rejects_python_below_3_11(self) -> None:
        import io
        from unittest import mock

        stack_helpers.check_python_version((3, 11, 0))
        stderr = io.StringIO()
        with (
            mock.patch.object(sys, "stderr", stderr),
            self.assertRaises(SystemExit) as exited,
        ):
            stack_helpers.check_python_version((3, 9, 6))
        self.assertEqual(exited.exception.code, 2)
        self.assertIn("Python 3.11 or newer", stderr.getvalue())
        self.assertIn("3.9", stderr.getvalue())

    def test_leak_mitigation_rules_cover_qbt_nat64_udp_gluetun_env_and_firewall(
        self,
    ) -> None:
        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        for old_line, bad_line in (
            (
                "[BitTorrent]",
                "[BitTorrent]\nSession\\AnnounceIP=198.51.100.99",
            ),
            (
                "[BitTorrent]",
                "[BitTorrent]\nSession\\InterfaceAddress=0.0.0.0",
            ),
            (
                "PortForwardingEnabled=false",
                "PortForwardingEnabled=false\nProxy\\Type=SOCKS5",
            ),
            (
                "[Preferences]",
                "[Preferences]\nProxy\\Type=2",
            ),
        ):
            problems = QBT_POLICY.qbt_config_problems(
                seed.replace(old_line, bad_line, 1)
            )
            self.assertTrue(problems, bad_line)
            self.assertNotIn("198.51.100.99", "\n".join(problems))
        self.assertEqual(
            QBT_POLICY.qbt_config_problems(
                seed.replace(
                    "PortForwardingEnabled=false",
                    "PortForwardingEnabled=false\nProxy\\Type=None",
                    1,
                )
            ),
            [],
        )

        base_prefs = {
            key: expected for _, key, expected in QBT_POLICY.QBT_SETTINGS if key
        }
        base_prefs.update(
            current_network_interface="tun0",
            listen_port=6881,
            web_ui_domain_list="127.0.0.1;localhost",
        )
        self.assertEqual(
            QBT_POLICY.evaluate_preferences({**base_prefs, "proxy_type": 0})[1], []
        )
        for bad_key, bad_val in (
            ("announce_ip", "198.51.100.10"),
            ("current_interface_address", "0.0.0.0"),
            ("proxy_type", "SOCKS5"),
            ("proxy_type", 2),
            ("proxy_type", True),
        ):
            _, violations = QBT_POLICY.evaluate_preferences(
                {**base_prefs, bad_key: bad_val}
            )
            self.assertTrue(
                any(bad_key in v for v in violations), (bad_key, violations)
            )

        # NAT64 specific routes count as off-link IPv6 paths even without default.
        nat64_table = (
            "fe80::/64 dev eth0\n"
            "64:ff9b::/96 via fe80::1 dev eth0\n"
            "64:ff9b:1::/48 via fe80::1 dev eth0\n"
        )
        self.assertEqual(len(NETNS.ipv6_global_routes(nat64_table)), 2)

        # UDP listener on wildcard fails even when TCP is bound on tun0; connected
        # UDP sockets (rem_port != 0 or st != 07) do not count as listeners.
        addrs = (
            "1: lo    inet 127.0.0.1/8 scope host lo\n"
            "3: tun0    inet 10.2.0.2/32 scope global tun0"
        )
        hdr = "  sl  local_address rem_address   st"
        tcp_tun0 = f"{hdr}\n   0: 0200020A:1AE1 00000000:0000 0A 0"
        udp_wild = f"{hdr}\n   0: 00000000:1AE1 00000000:0000 07 0"
        udp_tun0 = (
            f"{hdr}\n"
            "   0: 0200020A:1AE1 00000000:0000 07 0\n"
            "   1: 00000000:1AE1 01010101:0050 01 0"
        )
        self.assertEqual(
            NETNS.listen_binding(addrs, tcp_tun0, 6881, udp_wild),
            "elsewhere 0.0.0.0",
        )
        self.assertEqual(
            NETNS.listen_binding(addrs, hdr, 6881, udp_tun0),
            "bound 10.2.0.2",
        )
        with self.assertRaises(ValueError):
            NETNS.listen_binding(addrs, tcp_tun0, 6881, "no-header")

        # Gluetun env containment checks.
        environment = gluetun_environment()
        valid_env = "\n".join(f"{key}={value}" for key, value in environment.items())
        self.assertEqual(NETNS.gluetun_env_settings(valid_env)[1], [])
        inherited = valid_env.replace("HTTPPROXY=off", "HTTPPROXY=")
        self.assertEqual(NETNS.gluetun_env_settings(inherited)[1], [])
        for alias in ("PROXY", "TINYPROXY"):
            self.assertTrue(NETNS.gluetun_env_settings(inherited + f"\n{alias}=on")[1])
        for bad_env in (
            "FIREWALL_ENABLED_DISABLING_IT_SHOOTS_YOU_IN_YOUR_FOOT=off",
            "FIREWALL_OUTBOUND_SUBNETS=10.89.0.0/24",
            "DNS_KEEP_NAMESERVER=on",
            "DNS_SERVER=off",
            "DNS_ADDRESS=1.1.1.1",
            "DNS_UPSTREAM_RESOLVER_TYPE=plain",
            "DNS_UPSTREAM_IPV6=on",
            "HTTPPROXY=on",
            "SHADOWSOCKS=on",
            "SOCKS5_ENABLED=on",
        ):
            _, env_violations = NETNS.gluetun_env_settings(valid_env + "\n" + bad_env)
            self.assertTrue(env_violations, bad_env)

        # Live namespace DNS and firewall containment rules.
        tcp_53 = f"{hdr}\n   0: 0100007F:0035 00000000:0000 0A 0"
        udp_53 = f"{hdr}\n   0: 0100007F:0035 00000000:0000 07 0"
        v4_fw = (
            "-P INPUT DROP\n-P FORWARD DROP\n-P OUTPUT DROP\n"
            "-A OUTPUT -o lo -j ACCEPT\n"
            "-A OUTPUT ! -o tun0 -p udp -m udp --dport 53 -j DROP\n"
            "-A OUTPUT ! -o tun0 -p tcp -m tcp --dport 53 -j DROP\n"
            "-A OUTPUT -s 10.2.0.2/32 ! -o tun0 -j DROP\n"
            "-A OUTPUT -s 10.89.0.2/32 -d 10.89.0.0/24 -o eth0 -j ACCEPT"
        )
        v6_fw = (
            "-P INPUT DROP\n-P FORWARD DROP\n-P OUTPUT DROP\n"
            "-A OUTPUT -o lo -j ACCEPT\n"
            "-A OUTPUT ! -o tun0 -p udp --dport 53 -j DROP\n"
            "-A OUTPUT ! -o tun0 -p tcp --dport 53 -j DROP"
        )
        self.assertEqual(
            NETNS.namespace_containment(
                "nameserver 127.0.0.1\n", tcp_53, udp_53, v4_fw, v6_fw
            ),
            "ok",
        )
        self.assertTrue(
            NETNS.namespace_containment(
                "nameserver 1.1.1.1\n", tcp_53, udp_53, v4_fw, v6_fw
            ).startswith("not-ready ")
        )
        self.assertTrue(
            NETNS.namespace_containment(
                "nameserver 127.0.0.1\n", hdr, udp_53, v4_fw, v6_fw
            ).startswith("not-ready ")
        )
        for bad_resolv in (
            "nameserver 10.89.0.1\n",
            "nameserver 127.0.0.11\n",
            "search dns.podman\nnameserver 127.0.0.1\n",
            "nameserver 127.0.0.1\nnameserver 1.1.1.1\n",
        ):
            self.assertTrue(
                NETNS.namespace_containment(
                    bad_resolv, tcp_53, udp_53, v4_fw, v6_fw
                ).startswith("fail "),
                bad_resolv,
            )
        shadowed_v4 = (
            "-P INPUT DROP\n-P FORWARD DROP\n-P OUTPUT DROP\n"
            "-A OUTPUT -o lo -j ACCEPT\n"
            "-A OUTPUT -s 10.89.0.2/32 -d 10.89.0.0/24 -o eth0 -j ACCEPT\n"
            "-A OUTPUT ! -o tun0 -p udp -m udp --dport 53 -j DROP\n"
            "-A OUTPUT ! -o tun0 -p tcp -m tcp --dport 53 -j DROP"
        )
        for bad_v4 in (
            v4_fw.replace("-P OUTPUT DROP", "-P OUTPUT ACCEPT"),
            v4_fw.replace("--dport 53 -j DROP", "-s 1.2.3.4 --dport 53 -j DROP"),
            shadowed_v4,
        ):
            self.assertTrue(
                NETNS.namespace_containment(
                    "nameserver 127.0.0.1\n", tcp_53, udp_53, bad_v4, v6_fw
                ).startswith("fail "),
                bad_v4,
            )

    def test_tunnel_source_drop_must_precede_conntrack(self) -> None:
        drop = "-A OUTPUT -s 10.2.0.2/32 ! -o tun0 -j DROP\n"
        conntrack = "-A OUTPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT\n"
        rules = LIVE_IPTABLES_RULES
        self.assertIn(drop + conntrack, rules)
        self.assertIsNone(NETNS._firewall_rule_problem(rules, ipv6=False))
        for name, broken in (
            ("missing", rules.replace(drop, "")),
            ("after conntrack", rules.replace(drop + conntrack, conntrack + drop)),
            ("narrowed", rules.replace(drop, drop.replace("! -o", "-p tcp ! -o"))),
            ("wrong interface", rules.replace(drop, drop.replace("! -o", "-o"))),
            ("wrong address", rules.replace("10.2.0.2/32", "10.2.0.3/32")),
        ):
            with self.subTest(name):
                self.assertNotEqual(broken, rules)
                self.assertIn(
                    "keeps tunnel traffic off other interfaces",
                    NETNS._firewall_rule_problem(broken, ipv6=False) or "",
                )

    def test_containment_fails_when_the_drop_rule_misses_the_tunnel_address(
        self,
    ) -> None:
        header = "  sl  local_address rem_address   st"
        listener = f"{header}\n   0: 0100007F:0035 00000000:0000 %s 0"

        def verdict(address: str) -> str:
            return NETNS.namespace_containment(
                "nameserver 127.0.0.1\n",
                listener % "0A",
                listener % "07",
                LIVE_IPTABLES_RULES,
                addresses=(
                    "2: eth0    inet 172.18.0.2/16 scope global eth0\n"
                    f"3: tun0    inet {address}/32 scope global tun0"
                ),
            )

        self.assertEqual(verdict("10.2.0.2"), "ok")
        self.assertTrue(verdict("10.2.0.9").startswith("fail tun0 uses 10.2.0.9"))

    def test_checker_launch_errors_are_unmade_checks(self) -> None:
        # Exit 1 means "observed unsafe"; an error before any observation is 2.
        for argv in (
            ["checker-exec", str(REPO), "/elsewhere/check-connection.sh"],
            ["checker-worker", str(REPO), "no-such-phase"],
        ):
            with self.subTest(argv[0]), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(HELPER_VERBS.main(argv), 2)

    def test_read_safe_text_handles_root_cwd_and_rejects_symlinks(self) -> None:
        if os.getuid() == 0:
            self.skipTest("requires a non-root user so / is not self-owned")
        root = self.temporary_directory().resolve()
        env_file = root / ".env"
        env_file.write_text("DOWNLOADS_PATH=/Users/example/Downloads\n")
        symlink_dir = root / "linked"
        symlink_dir.symlink_to(root)
        symlink_file = root / "linked.env"
        symlink_file.symlink_to(env_file)

        previous_cwd = Path.cwd()
        self.addCleanup(os.chdir, previous_cwd)
        os.chdir("/")

        # GUI apps launched from Finder/Dock/open run with cwd="/"; reading
        # absolute user-owned state files must succeed.
        self.assertEqual(
            FS_SECURITY.read_safe_text(env_file, max_bytes=1024),
            "DOWNLOADS_PATH=/Users/example/Downloads\n",
        )
        # Symlinked parents and files remain rejected even from cwd="/".
        with self.assertRaises((OSError, ValueError)):
            FS_SECURITY.read_safe_text(symlink_dir / ".env", max_bytes=1024)
        with self.assertRaises((OSError, ValueError)):
            FS_SECURITY.read_safe_text(symlink_file, max_bytes=1024)
        # Paths inside an explicit base_dir still walk strictly.
        sub = root / "sub"
        sub.mkdir()
        sub_link = sub / "dir-link"
        sub_link.symlink_to(root)
        with self.assertRaises((OSError, ValueError)):
            FS_SECURITY.open_parent_directory(sub_link / ".env", base_dir=root)

    def test_split_proton_catalog_and_qbt_hardening_defaults(self) -> None:
        # Gluetun v3.41+ writes per-provider files under state/servers/protonvpn.json.
        state_dir = self.temporary_directory() / "state"
        servers_dir = state_dir / "servers"
        servers_dir.mkdir(parents=True)
        split_file = servers_dir / "protonvpn.json"
        split_file.write_text(
            json.dumps(
                {
                    "version": 4,
                    "timestamp": 1765900000,
                    "servers": [
                        {
                            "vpn": "wireguard",
                            "country": "Switzerland",
                            "port_forward": True,
                            "server_name": "CH#42",
                            "ips": ["198.51.100.42"],
                        }
                    ],
                }
            )
            + "\n"
        )
        legacy_path = state_dir / "servers.json"
        self.assertEqual(CATALOG.resolve_proton_catalog_path(legacy_path), split_file)
        self.assertEqual(CATALOG.catalog_timestamp(legacy_path), 1765900000)
        self.assertEqual(
            CATALOG.countries_from_catalog(legacy_path, "port-forwarding"),
            ["Switzerland"],
        )
        self.assertEqual(
            CATALOG.proton_server(legacy_path, "198.51.100.42"),
            ("Switzerland", "CH#42"),
        )

        # Updated default seed passes validation cleanly and explicitly sets
        # security/privacy defaults; explicitly disabling SSRF or HTTPS cert
        # validation is rejected both on disk and in live Web API preferences.
        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        self.assertEqual(QBT_POLICY.qbt_config_problems(seed), [])
        self.assertIn("Session\\BlockPeersOnPrivilegedPorts=true", seed)
        self.assertIn("Session\\SSRFMitigation=true", seed)
        self.assertIn("Session\\ValidateHTTPSTrackerCertificate=true", seed)
        self.assertIn("Session\\WebTorrentSTUNServer=", seed)
        self.assertIn("Connection\\ResolvePeerHostNames=false", seed)
        for bad_seed in (
            seed.replace(
                "Session\\SSRFMitigation=true", "Session\\SSRFMitigation=false"
            ),
            seed.replace(
                "Session\\ValidateHTTPSTrackerCertificate=true",
                "Session\\ValidateHTTPSTrackerCertificate=false",
            ),
        ):
            self.assertTrue(QBT_POLICY.qbt_config_problems(bad_seed))

        base_prefs = {
            "current_network_interface": "tun0",
            "listen_port": 51820,
            "web_ui_domain_list": "127.0.0.1;localhost",
            **{key: expected for _, key, expected in QBT_POLICY.QBT_SETTINGS if key},
        }
        for bad_key in ("ssrf_mitigation", "validate_https_tracker_certificate"):
            _, violations = QBT_POLICY.evaluate_preferences(
                {**base_prefs, bad_key: False}
            )
            self.assertTrue(any(bad_key in v for v in violations), bad_key)

    def test_qbittorrent_53_migrated_webui_and_upnp_schema(self):
        migrated = (
            "[BitTorrent]\n"
            "Session\\AnonymousModeEnabled=true\n"
            "Session\\Encryption=1\n"
            "Session\\Interface=tun0\n"
            "Session\\LSDEnabled=false\n"
            "\n"
            "[Meta]\n"
            "MigrationVersion=12\n"
            "\n"
            "[Network]\n"
            "PortForwardingEnabled=false\n"
            "\n"
            "[Preferences]\n"
            "Connection\\NAT-PMP=false\n"
            "General\\Locale=en\n"
            "\n"
            "[WebUI]\n"
            "AuthSubnetWhitelistEnabled=false\n"
            "CSRFProtection=true\n"
            "ClickjackingProtection=true\n"
            "HostHeaderValidation=true\n"
            "LocalHostAuth=false\n"
            'Password_PBKDF2="@ByteArray(c2FsdA==:aGFzaA==)"\n'
            "Port=8080\n"
            "UseUPnP=false\n"
        )
        self.assertEqual(QBT_POLICY.qbt_migration_version(migrated), 12)
        self.assertEqual(QBT_POLICY.qbt_config_problems(migrated), [])
        self.assertTrue(QBT_POLICY.qbt_password_configured(migrated))

        # Missing/unsafe settings in [WebUI] or [Network] must be rejected.
        for bad_variant, expected in (
            (
                migrated.replace("CSRFProtection=true", "CSRFProtection=false"),
                "[WebUI] CSRFProtection=true",
            ),
            (
                migrated.replace("UseUPnP=false", "UseUPnP=true"),
                "[WebUI] UseUPnP",
            ),
            (
                migrated + "ReverseProxySupportEnabled=true\n",
                "[WebUI] ReverseProxySupportEnabled",
            ),
            (
                migrated.replace("PortForwardingEnabled=false", ""),
                "[Network] PortForwardingEnabled=false",
            ),
            (
                migrated.replace(
                    "Connection\\NAT-PMP=false",
                    "Connection\\NAT-PMP=false\nConnection\\UPnP=true",
                ),
                "[Preferences] Connection\\UPnP",
            ),
            (
                migrated.replace(
                    "Connection\\NAT-PMP=false",
                    "Connection\\NAT-PMP=false\nWebUI\\AuthSubnetWhitelistEnabled=true",
                ),
                "[Preferences] WebUI\\AuthSubnetWhitelistEnabled",
            ),
            (
                migrated.replace("[WebUI]", "[webui]"),
                "[WebUI]",
            ),
            (
                migrated.replace("[Meta]", "[meta]"),
                "[Meta]",
            ),
            (
                migrated.replace("MigrationVersion=12", "MigrationVersion=abc"),
                "malformed or duplicate",
            ),
            (
                migrated.replace("MigrationVersion=12", "MigrationVersion=8"),
                "[Preferences] Connection\\UPnP=false",
            ),
        ):
            with self.subTest(expected=expected):
                problems = QBT_POLICY.qbt_config_problems(bad_variant)
                self.assertTrue(
                    any(expected in problem for problem in problems), problems
                )

        # MigrationVersion=12 with WebUI keys left only in [Preferences] is
        # rejected because qBittorrent 5.3+ will not re-run migrateWebUISettings.
        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        seed_marked_v12 = seed.replace("MigrationVersion=8", "MigrationVersion=12")
        problems_v12 = QBT_POLICY.qbt_config_problems(seed_marked_v12)
        self.assertTrue(
            any("[WebUI] CSRFProtection=true" in p for p in problems_v12),
            problems_v12,
        )

        # Pre-5.3 config with an unsafe [WebUI] override is also rejected.
        self.assertTrue(
            QBT_POLICY.qbt_config_problems(seed + "\n[WebUI]\nCSRFProtection=false\n")
        )
        self.assertTrue(
            QBT_POLICY.qbt_config_problems(
                seed + "\n[WebUI]\nReverseProxySupportEnabled=true\n"
            )
        )

        # On MigrationVersion=12, a password only under [Preferences] is ignored
        # by qBittorrent 5.3+ and must not count as configured.
        stale_pw_only = migrated.replace(
            'Password_PBKDF2="@ByteArray(c2FsdA==:aGFzaA==)"\n', ""
        ).replace(
            "General\\Locale=en\n",
            'General\\Locale=en\nWebUI\\Password_PBKDF2="@ByteArray(c2FsdA==:aGFzaA==)"\n',
        )
        self.assertFalse(QBT_POLICY.qbt_password_configured(stale_pw_only))

    def test_qt_ini_differentials_firewall_chains_echo_urls_and_secret_links(
        self,
    ) -> None:
        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        for smuggled in (
            seed + "\n[General]\nSafe=1\n  Session\\AnnounceIP=198.51.100.1\n",
            seed.replace(
                "[BitTorrent]\n",
                "[BitTorrent]\nSession\\\\AnnounceIP=198.51.100.1\n",
            ),
            seed + "\n[\\AutoRun]\nenabled=true\n",
            seed + "\n[General]\n\\AutoRun\\enabled=true\n",
            seed.replace(
                "Session\\SSRFMitigation=true", "Session\\ssrfmitigation=true"
            ),
            seed.replace("Connection\\Interface=lo", "Connection\\Interface=eth0"),
            seed.replace("Session\\InterfaceName=lo", "Session\\InterfaceName=eth0"),
            seed.replace("Session\\Port=0", "Session\\Port=8080"),
            seed.replace(
                "OnTorrentFinished\\Enabled=false", "OnTorrentFinished\\Enabled=true"
            ),
            seed.replace(
                "Connection\\ResolvePeerHostNames=false",
                "Connection\\ResolvePeerHostNames=true",
            ),
            seed.replace(
                "Session\\BlockPeersOnPrivilegedPorts=true",
                "Session\\BlockPeersOnPrivilegedPorts=false",
            ),
            seed.replace(
                "Session\\WebTorrentSTUNServer=",
                "Session\\WebTorrentSTUNServer=stun.example:3478",
            ),
            seed + "\nConnection\\ProxyType=SOCKS5\n",
            seed + "\nBittorrent\\Encryption=0\n",
            seed + "\nBittorrent\\LSD=true\n",
            seed + "\nAdvanced\\AnonymousMode=false\n",
        ):
            self.assertTrue(QBT_POLICY.qbt_config_problems(smuggled), smuggled[-80:])

        base_prefs = {
            "current_network_interface": "tun0",
            "listen_port": 51820,
            "web_ui_domain_list": "127.0.0.1;localhost",
            **{key: expected for _, key, expected in QBT_POLICY.QBT_SETTINGS if key},
        }
        for bad_key, bad_val in (
            ("autorun_on_torrent_finished_enabled", True),
            ("resolve_peer_hostnames", True),
            ("block_peers_on_privileged_ports", False),
            ("webtorrent_stun_server", "stun.example:3478"),
            ("listen_port", 8000),
            ("listen_port", 8080),
        ):
            _, violations = QBT_POLICY.evaluate_preferences(
                {**base_prefs, bad_key: bad_val}
            )
            self.assertTrue(violations, (bad_key, bad_val))

        # Non-public IPs and unsafe echo URLs are rejected.
        for non_public_v4 in (
            "127.0.0.1",
            "10.0.0.1",
            "172.16.5.4",
            "192.168.1.1",
            "100.64.0.1",
            "169.254.169.254",
            "0.0.0.1",
            "255.255.255.255",
        ):
            self.assertIsNone(NETNS.canonical_ipv4(non_public_v4), non_public_v4)
        for non_public_v6 in (
            "::1",
            "::",
            "fe80::1",
            "fd00::1",
            "fc00::1",
            "ff02::1",
            "::ffff:203.0.113.1",
            "100::1",
        ):
            self.assertIsNone(NETNS.canonical_ipv6(non_public_v6), non_public_v6)
        self.assertEqual(NETNS.canonical_ipv6("2001:db8::1"), "2001:db8::1")
        self.assertEqual(NETNS.canonical_ipv6("64:ff9b::1.1.1.1"), "64:ff9b::101:101")
        for bad_url in (
            "@".join(("https://user:pass", "api.ipify.org/")),
            "https://127.0.0.1:8443/ip",
            "https://169.254.169.254/latest/meta-data",
            "https://localhost/ip",
            "https://echo.local/ip",
            "https://intranet/ip",
            "https://api..ipify.org/ip",
            "https://host.123/ip",
            "https://2130706433/ip",
            "https://[::1]/ip",
        ):
            self.assertFalse(NETNS.is_safe_https_echo_url(bad_url), bad_url)
        self.assertTrue(NETNS.is_safe_https_echo_url("https://api.ipify.org"))

        # HTTPPROXY=off no longer masks PROXY=on or TINYPROXY=on; drift vars checked.
        valid_env = "\n".join(f"{k}={v}" for k, v in gluetun_environment().items())
        for extra_bad in (
            "PROXY=on",
            "TINYPROXY=on",
            "VERSION_INFORMATION=on",
            "UPDATER_PERIOD=24h",
            "VPN_SERVICE_PROVIDER=pia",
            "VPN_TYPE=openvpn",
            "VPN_INTERFACE=wg0",
            "EXTRA_SUBNETS=10.0.0.0/8",
            "DNS_UPSTREAM_PLAIN_ADDRESSES=1.1.1.1:53",
            "DNS_UPSTREAM_RESOLVERS=quad9 unsecured",
            "BLOCK_MALICIOUS=off",
        ):
            _, env_v = NETNS.gluetun_env_settings(valid_env + "\n" + extra_bad)
            self.assertTrue(env_v, extra_bad)

        # Complete firewall chain & port-8000 listener checks (matching Gluetun's
        # live AcceptInputToSubnet and AcceptIpv6MulticastInput/Output rules).
        base_fw = (
            "-P INPUT DROP\n-P FORWARD DROP\n-P OUTPUT DROP\n"
            "-A OUTPUT -o lo -j ACCEPT\n"
            "-A OUTPUT ! -o tun0 -p tcp -m tcp --dport 53 -j DROP\n"
            "-A OUTPUT ! -o tun0 -p udp -m udp --dport 53 -j DROP\n"
            "-A OUTPUT -s 10.2.0.2/32 ! -o tun0 -j DROP\n"
            "-A OUTPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT\n"
            "-A OUTPUT -d 185.159.157.10/32 -o eth0 -p udp --dport 51820 -j ACCEPT\n"
            "-A OUTPUT -s 172.18.0.2/32 -d 172.18.0.0/16 -o eth0 -j ACCEPT\n"
            "-A OUTPUT -o tun0 -j ACCEPT\n"
            "-A INPUT -i lo -j ACCEPT\n"
            "-A INPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT\n"
            "-A INPUT -d 172.18.0.0/16 -i eth0 -j ACCEPT\n"
            "-A INPUT -d 10.89.0.0/24 -i eth0 -j ACCEPT\n"
            "-A INPUT -i tun0 -p tcp -m tcp --dport 49152 -j ACCEPT"
        )
        self.assertIsNone(NETNS._firewall_rule_problem(base_fw, ipv6=False))
        for bad_rule in (
            "-A OUTPUT -o eth0 -j ACCEPT",
            "-A OUTPUT -d 1.1.1.1/32 -o eth0 -j ACCEPT",
            "-A OUTPUT -d 1.1.1.1/32 -o eth0 -p udp --dport 53 -j ACCEPT",
            "-A OUTPUT -d 1.1.1.1/32 -o eth0 -p tcp --dport 443 -j ACCEPT",
            "-A OUTPUT -d 1.1.1.1/32 -p udp --dport 51820 -j ACCEPT",
            "-A OUTPUT -d 1.1.1.1/32 ! -o eth0 -p udp --dport 51820 -j ACCEPT",
            "-A OUTPUT -d 1.1.1.1/32 -o eth0 -p udp --dport 1:65535 -j ACCEPT",
            "-A OUTPUT -d 1.1.1.1/32 -o eth0 -p udp --dport 443 -j ACCEPT",
            "-A OUTPUT -m conntrack --ctstate NEW,RELATED,ESTABLISHED -j ACCEPT",
            "-A OUTPUT -m state --state NEW -j ACCEPT",
            "-A OUTPUT -j CUSTOM_CHAIN",
            "-A INPUT -j ACCEPT",
            "-A INPUT -i eth0 -j ACCEPT",
            "-A INPUT -i eth0 -p tcp --dport 8080 -j ACCEPT",
            "-A INPUT -i tun0 -j ACCEPT",
            "-A INPUT -i tun0 -d 10.2.0.2/32 -j ACCEPT",
            "-A INPUT -i tun0 -p tcp --dport 8080 -j ACCEPT",
            "-A INPUT -i tun0 -p tcp --dport 8000 -j ACCEPT",
            "-A INPUT -i tun0 -p tcp --dport 8889 -j ACCEPT",
            "-A FORWARD -j ACCEPT",
        ):
            self.assertIsNotNone(
                NETNS._firewall_rule_problem(base_fw + "\n" + bad_rule, ipv6=False),
                bad_rule,
            )

        for policy in ("INPUT", "FORWARD", "OUTPUT"):
            self.assertIsNotNone(
                NETNS._firewall_rule_problem(
                    base_fw.replace(f"-P {policy} DROP", f"-P {policy} ACCEPT"),
                    ipv6=False,
                ),
                policy,
            )

        base_fw6 = (
            "-P INPUT DROP\n-P FORWARD DROP\n-P OUTPUT DROP\n"
            "-A OUTPUT -o lo -j ACCEPT\n"
            "-A OUTPUT ! -o tun0 -p tcp -m tcp --dport 53 -j DROP\n"
            "-A OUTPUT ! -o tun0 -p udp -m udp --dport 53 -j DROP\n"
            "-A OUTPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT\n"
            "-A OUTPUT -d ff02::1:ff00:0/104 -o eth0 -j ACCEPT\n"
            "-A INPUT -i lo -j ACCEPT\n"
            "-A INPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT\n"
            "-A INPUT -d ff02::1:ff00:0/104 -i eth0 -j ACCEPT\n"
            "-A INPUT -d fe80::/64 -i eth0 -j ACCEPT"
        )
        self.assertIsNone(NETNS._firewall_rule_problem(base_fw6, ipv6=True))
        for bad_v6_rule in (
            "-A OUTPUT -d ff0e::/16 -o eth0 -j ACCEPT",
            "-A OUTPUT -d ::ffff:1.1.1.1/128 -o eth0 -j ACCEPT",
            "-A INPUT -d ff0e::/16 -i eth0 -j ACCEPT",
            "-A INPUT -d 2001:db8::/32 -i eth0 -j ACCEPT",
        ):
            self.assertIsNotNone(
                NETNS._firewall_rule_problem(base_fw6 + "\n" + bad_v6_rule, ipv6=True),
                bad_v6_rule,
            )

        # qbt-config --optional handles vanished files cleanly while failing symlinks.
        opt_root = self.temporary_directory()
        missing_conf = opt_root / "qBittorrent_new.conf"
        self.assertEqual(
            HELPER_VERBS.main(["qbt-config", "--optional", "--", str(missing_conf)]), 0
        )
        empty_conf = opt_root / "empty_new.conf"
        empty_conf.write_text("")
        empty_conf.chmod(0o600)
        self.assertEqual(
            HELPER_VERBS.main(
                ["qbt-config", "--optional", "--allow-empty", "--", str(empty_conf)]
            ),
            0,
        )
        dangling = opt_root / "dangling.conf"
        dangling.symlink_to(opt_root / "does-not-exist")
        self.assertEqual(
            HELPER_VERBS.main(["qbt-config", "--optional", "--", str(dangling)]), 1
        )

        # sanitize-lines tolerates invalid UTF-8 bytes without failing.
        san_res = subprocess.run(
            [sys.executable, str(REPO / "lib/stack_helpers.py"), "sanitize-lines"],
            input=b"ok\x1b[31mred\xffline\n",
            capture_output=True,
            check=False,
        )
        self.assertEqual(san_res.returncode, 0, san_res.stderr)
        self.assertIn(b"ok[31mred", san_res.stdout)

        # sanitize-lines --annotate-benign labels known harmless container lines
        # while leaving unrelated error lines untouched.
        benign_input = (
            "2026-12-21 INFO [http server] 401 GET /v1/vpn/status wrote 13B\n"
            "2026-12-21 INFO [MTU discovery] listening for ICMP packets: "
            "socket open not permitted\n"
            "2026-12-21 INFO [MTU discovery] reverting VPN interface tun0 MTU "
            "to 1320 (due to: PMTUD failed with both ICMP and TCP)\n"
            "2026-12-21 INFO [healthcheck] permanently falling back to plain "
            "DNS over UDP checks\n"
            "2026-12-21 ERROR [port forwarding] up command: "
            'URL:http://127.0.0.1:8080/api/v2/app/setPreferences [0/0] -> "-" [1]\n'
            "LocalPeer: failed to listen on local socket. Error: Unknown error 22\n"
            "ERROR: real failure\n"
        )
        ann_res = subprocess.run(
            [
                sys.executable,
                str(REPO / "lib/stack_helpers.py"),
                "sanitize-lines",
                "--annotate-benign",
            ],
            input=benign_input.encode("utf-8"),
            capture_output=True,
            check=False,
        )
        self.assertEqual(ann_res.returncode, 0, ann_res.stderr)
        ann_lines = ann_res.stdout.decode("utf-8").splitlines()
        self.assertEqual(len(ann_lines), 7)
        self.assertIn(
            "[benign: expected monitor control-server lockout probe]", ann_lines[0]
        )
        self.assertIn("[benign: NET_RAW is intentionally dropped]", ann_lines[1])
        self.assertIn("[benign: NET_RAW is intentionally dropped]", ann_lines[2])
        self.assertIn("[benign: NET_RAW is intentionally dropped]", ann_lines[3])
        self.assertIn("[benign: HTTP 200 port sync", ann_lines[4])
        self.assertIn(
            "[benign: harmless Qt single-instance socket warning", ann_lines[5]
        )
        self.assertEqual(ann_lines[6], "ERROR: real failure")

        hdr = "  sl  local_address rem_address   st"
        tcp_wild_8000 = (
            f"{hdr}\n"
            "   0: 0100007F:0035 00000000:0000 0A 0\n"
            "   1: 00000000:1F40 00000000:0000 0A 0"
        )
        udp_53 = f"{hdr}\n   0: 0100007F:0035 00000000:0000 07 0"
        self.assertIn(
            "port 8000",
            NETNS.namespace_containment(
                "nameserver 127.0.0.1\n", tcp_wild_8000, udp_53, base_fw
            ),
        )

        # Hard-linked secret file rejected by validate-secret-file.
        sec_root = self.temporary_directory()
        secrets_dir = sec_root / "secrets"
        secrets_dir.mkdir(mode=0o700)
        key_file = secrets_dir / "wireguard_private_key"
        key_file.write_text("test-wg-key\n")
        key_file.chmod(0o600)
        self.assertEqual(
            HELPER_VERBS.main(["validate-secret-file", "--", str(key_file)]), 0
        )
        hardlink = sec_root / "leaked-link"
        hardlink.hardlink_to(key_file)
        self.assertNotEqual(
            HELPER_VERBS.main(["validate-secret-file", "--", str(key_file)]), 0
        )

    def test_qbt_backfill_missing_upgrade_defaults(self):
        legacy_v12 = (
            "[BitTorrent]\n"
            "Session\\AnonymousModeEnabled=true\n"
            "Session\\Encryption=1\n"
            "Session\\Interface=tun0\n"
            "Session\\LSDEnabled=false\n"
            "Session\\Port=41637\n"
            "\n"
            "[Meta]\n"
            "MigrationVersion=12\n"
            "\n"
            "[Network]\n"
            "PortForwardingEnabled=false\n"
            "\n"
            "[Preferences]\n"
            "Connection\\NAT-PMP=false\n"
            "\n"
            "[WebUI]\n"
            "AuthSubnetWhitelistEnabled=false\n"
            "CSRFProtection=true\n"
            "ClickjackingProtection=true\n"
            "HostHeaderValidation=true\n"
            "LocalHostAuth=false\n"
            'Password_PBKDF2="@ByteArray(c2FsdA==:aGFzaA==)"\n'
            "Port=8080\n"
            "UseUPnP=false\n"
        )
        updated, added = QBT_POLICY.qbt_backfill_missing_defaults(legacy_v12)
        self.assertEqual(
            added,
            [
                "[BitTorrent] Session\\BlockPeersOnPrivilegedPorts=true",
                "[BitTorrent] Session\\WebTorrentSTUNServer=",
                '[WebUI] ServerDomains="127.0.0.1;localhost"',
            ],
        )
        self.assertIn(
            "Session\\Port=41637\n"
            "Session\\BlockPeersOnPrivilegedPorts=true\n"
            "Session\\WebTorrentSTUNServer=\n"
            "\n"
            "[Meta]\n",
            updated,
        )
        self.assertEqual(QBT_POLICY.qbt_config_problems(updated), [])
        self.assertTrue(QBT_POLICY.qbt_password_configured(updated))

        # Idempotent when all defaults are already present, and partial when one is.
        again, added_again = QBT_POLICY.qbt_backfill_missing_defaults(updated)
        self.assertEqual(added_again, [])
        self.assertEqual(again, updated)

        partial = legacy_v12.replace(
            "Session\\Port=41637\n",
            "Session\\Port=41637\nSession\\BlockPeersOnPrivilegedPorts=true\n",
        )
        partial_updated, partial_added = QBT_POLICY.qbt_backfill_missing_defaults(
            partial
        )
        self.assertEqual(
            partial_added,
            [
                "[BitTorrent] Session\\WebTorrentSTUNServer=",
                '[WebUI] ServerDomains="127.0.0.1;localhost"',
            ],
        )

        # qBittorrent's own default accepts every name and is replaced. Names that
        # someone chose are kept.
        for chosen, expected in {
            "*": '"127.0.0.1;localhost"',
            '"*;localhost"': '"127.0.0.1;localhost"',
            '"127.0.0.1;qbt.test"': '"127.0.0.1;qbt.test"',
        }.items():
            with self.subTest(chosen=chosen):
                section = f"[WebUI]\nServerDomains={chosen}\n"
                named, _ = QBT_POLICY.qbt_backfill_missing_defaults(
                    legacy_v12.replace("[WebUI]\n", section)
                )
                self.assertEqual(
                    [line for line in named.splitlines() if "ServerDomains" in line],
                    [f"ServerDomains={expected}"],
                )
        # Before 5.3 the key lives in [Preferences]. Private mode has its own rules.
        seed_text = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        self.assertIn('WebUI\\ServerDomains="127.0.0.1;localhost"\n', seed_text)
        private_base, _ = QBT_POLICY.qbt_apply_tracker_mode_text(
            seed_text, "private"
        )
        private = private_base.replace('"127.0.0.1;localhost"', "*")
        restored, added = QBT_POLICY.qbt_backfill_missing_defaults(
            private, tracker_mode="private"
        )
        self.assertEqual(
            added, ['[Preferences] WebUI\\ServerDomains="127.0.0.1;localhost"']
        )
        self.assertEqual(restored.count("ServerDomains"), 1)
        self.assertEqual(
            partial_updated.count("Session\\BlockPeersOnPrivilegedPorts="), 1
        )
        self.assertEqual(QBT_POLICY.qbt_config_problems(partial_updated), [])

        # CLI `qbt-prepare-config` leaves existing profiles untouched without
        # `--backfill-missing`, backfills both qBittorrent.conf and non-empty
        # qBittorrent_new.conf with `--backfill-missing`, and never overwrites
        # explicitly unsafe values.
        seed = REPO / "qbittorrent/defaults/qBittorrent.conf"
        qbt_root = self.temporary_directory() / "qbt-root"
        rel = Path("qBittorrent/config/qBittorrent.conf")
        conf_path = qbt_root / rel
        conf_path.parent.mkdir(parents=True, mode=0o700)
        conf_path.write_text(legacy_v12)
        conf_path.chmod(0o600)
        new_conf_path = conf_path.with_name("qBittorrent_new.conf")
        new_conf_path.write_text(legacy_v12)
        new_conf_path.chmod(0o600)

        res_check = subprocess.run(
            [
                sys.executable,
                str(REPO / "lib/stack_helpers.py"),
                "qbt-prepare-config",
                "--",
                str(qbt_root),
                str(rel),
                str(seed),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_check.returncode, 0, res_check.stderr)
        self.assertEqual(res_check.stdout.strip(), "")
        self.assertEqual(conf_path.read_text(), legacy_v12)

        res_migrate = subprocess.run(
            [
                sys.executable,
                str(REPO / "lib/stack_helpers.py"),
                "qbt-prepare-config",
                "--backfill-missing",
                "--",
                str(qbt_root),
                str(rel),
                str(seed),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_migrate.returncode, 0, res_migrate.stderr)
        self.assertEqual(res_migrate.stdout.strip(), "migrated")
        for target in (conf_path, new_conf_path):
            text = target.read_text()
            self.assertIn("Session\\BlockPeersOnPrivilegedPorts=true\n", text)
            self.assertIn("Session\\WebTorrentSTUNServer=\n", text)
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

        res_repeat = subprocess.run(
            [
                sys.executable,
                str(REPO / "lib/stack_helpers.py"),
                "qbt-prepare-config",
                "--backfill-missing",
                "--",
                str(qbt_root),
                str(rel),
                str(seed),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_repeat.returncode, 0, res_repeat.stderr)
        self.assertEqual(res_repeat.stdout.strip(), "")

        for unsafe_line in (
            "Session\\BlockPeersOnPrivilegedPorts=false\n",
            "Session\\WebTorrentSTUNServer=stun.l.google.com:19302\n",
        ):
            unsafe_text = legacy_v12.replace(
                "Session\\Port=41637\n", f"Session\\Port=41637\n{unsafe_line}"
            )
            conf_path.write_text(unsafe_text)
            conf_path.chmod(0o600)
            new_conf_path.unlink(missing_ok=True)
            res_unsafe = subprocess.run(
                [
                    sys.executable,
                    str(REPO / "lib/stack_helpers.py"),
                    "qbt-prepare-config",
                    "--backfill-missing",
                    "--",
                    str(qbt_root),
                    str(rel),
                    str(seed),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_unsafe.returncode, 1)
            self.assertEqual(conf_path.read_text(), unsafe_text)


class SharedProxyHelperTests(ScriptTestCase):
    def test_resolve_stack_topology_and_parse_proxy_port(self) -> None:
        self.assertEqual(
            COMPOSE.resolve_stack_topology(None, environ={}), ("full", False, 8888)
        )
        self.assertEqual(
            COMPOSE.resolve_stack_topology(
                None,
                environ={
                    "STACK_PROFILE": "full",
                    "VPN_PROXY_ENABLED": "1",
                    "VPN_PROXY_PORT": "8890",
                },
            ),
            ("full", True, 8890),
        )
        # vpn-only implicitly enables proxy when VPN_PROXY_ENABLED is unset.
        self.assertEqual(
            COMPOSE.resolve_stack_topology(None, environ={"STACK_PROFILE": "vpn-only"}),
            ("vpn-only", True, 8888),
        )
        self.assertEqual(
            COMPOSE.resolve_stack_topology(
                None,
                environ={
                    "STACK_PROFILE": "vpn-only",
                    "VPN_PROXY_ENABLED": "1",
                    "VPN_PROXY_PORT": "9001",
                },
            ),
            ("vpn-only", True, 9001),
        )
        for bad_env in (
            {"STACK_PROFILE": "vpn-only", "VPN_PROXY_ENABLED": "0"},
            {"STACK_PROFILE": "minimal", "VPN_PROXY_ENABLED": "1"},
            {"STACK_PROFILE": "full", "VPN_PROXY_ENABLED": "yes"},
            {"VPN_PROXY_ENABLED": "1", "VPN_PROXY_PORT": "8080"},
            {"VPN_PROXY_ENABLED": "1", "VPN_PROXY_PORT": "8000"},
            {"VPN_PROXY_ENABLED": "1", "VPN_PROXY_PORT": "8889"},
            {"VPN_PROXY_ENABLED": "1", "VPN_PROXY_PORT": "80"},
            {"VPN_PROXY_ENABLED": "1", "VPN_PROXY_PORT": "65536"},
            {"VPN_PROXY_ENABLED": "1", "VPN_PROXY_PORT": "08888"},
        ):
            with self.subTest(bad_env=bad_env), self.assertRaises(ValueError):
                COMPOSE.resolve_stack_topology(None, environ=bad_env)

    def test_ensure_proxy_secrets_lifecycle_and_validation(self) -> None:
        state_dir = self.temporary_directory() / "state"
        state_dir.mkdir(mode=0o700)
        self.assertTrue(VPN_PROXY.ensure_proxy_secrets(state_dir))

        secrets_dir = state_dir / "secrets"
        values = {}
        for name in CONSTANTS.PROXY_SECRET_FILES:
            path = secrets_dir / name
            self.assertTrue(path.is_file())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            values[name] = path.read_text().strip()
            self.assertTrue(values[name])
        # Client and upstream credentials must be distinct.
        self.assertNotEqual(values["proxy_client_user"], values["proxy_upstream_user"])
        self.assertNotEqual(
            values["proxy_client_password"], values["proxy_upstream_password"]
        )

        # Idempotent on repeat.
        self.assertFalse(VPN_PROXY.ensure_proxy_secrets(state_dir))
        self.assertEqual(
            VPN_PROXY.read_proxy_client_credentials(state_dir),
            (values["proxy_client_user"], values["proxy_client_password"]),
        )

        # Rotate replaces all four secret files.
        self.assertTrue(VPN_PROXY.ensure_proxy_secrets(state_dir, rotate=True))
        rotated = {
            name: (secrets_dir / name).read_text().strip()
            for name in CONSTANTS.PROXY_SECRET_FILES
        }
        for name in CONSTANTS.PROXY_SECRET_FILES:
            self.assertNotEqual(rotated[name], values[name])

        # Partial state fails closed rather than silently regenerating half.
        (secrets_dir / "proxy_upstream_password").unlink()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            VPN_PROXY.ensure_proxy_secrets(state_dir)

        # Group-readable secret file or colon in username fails closed.
        (secrets_dir / "proxy_upstream_password").write_text("fresh-secret\n")
        (secrets_dir / "proxy_upstream_password").chmod(0o644)
        with self.assertRaisesRegex(ValueError, "mode 600"):
            VPN_PROXY.ensure_proxy_secrets(state_dir)
        (secrets_dir / "proxy_upstream_password").chmod(0o600)
        (secrets_dir / "proxy_client_user").write_text("bad:user\n")
        with self.assertRaisesRegex(ValueError, "must not contain ':'"):
            VPN_PROXY.read_proxy_client_credentials(state_dir)

    def test_gluetun_env_settings_enforces_proxy_and_dns_rebinding_rules(self) -> None:
        base_env = [
            "FIREWALL_ENABLED_DISABLING_IT_SHOOTS_YOU_IN_YOUR_FOOT=on",
            "HTTP_CONTROL_SERVER_ADDRESS=127.0.0.1:8000",
            "HTTP_CONTROL_SERVER_AUTH_CONFIG_FILEPATH=/gluetun-control/control-server-auth.toml",
            "DNS_UPSTREAM_RESOLVER_TYPE=dot",
            "DNS_UPSTREAM_RESOLVERS=cloudflare,quad9",
            "DNS_UPSTREAM_IPV6=off",
            "SHADOWSOCKS=off",
            "SOCKS5_ENABLED=off",
            "HTTPPROXY=on",
            "HTTPPROXY_LISTENING_ADDRESS=:8889",
            "HTTPPROXY_STEALTH=on",
            "HTTPPROXY_LOG=off",
            "HTTPPROXY_USER=",
            "HTTPPROXY_PASSWORD=",
            "HTTPPROXY_USER_SECRETFILE=/run/secrets/proxy_upstream_user",
            "HTTPPROXY_PASSWORD_SECRETFILE=/run/secrets/proxy_upstream_password",
        ]
        _, violations = NETNS.gluetun_env_settings(
            "\n".join(base_env), proxy_enabled=True
        )
        self.assertEqual(violations, [])
        # When proxy_enabled=False, HTTPPROXY=on must be rejected.
        _, violations_off = NETNS.gluetun_env_settings(
            "\n".join(base_env), proxy_enabled=False
        )
        self.assertTrue(violations_off)
        for override in (
            "HTTPPROXY=off",
            "HTTPPROXY_STEALTH=off",
            "HTTPPROXY_LOG=on",
            "HTTPPROXY_USER=inline-user",
            "HTTPPROXY_PASSWORD=inline-pass",
            "HTTPPROXY_USER_SECRETFILE=/tmp/other",
            "HTTPPROXY_LISTENING_ADDRESS=:8888",
            "SOCKS5_ENABLED=on",
            "DNS_REBINDING_PROTECTION_EXEMPT_HOSTNAMES=internal.example",
            "DNS_PUBLIC_NAMES_AS_LOCAL=example.org",
        ):
            with self.subTest(override=override):
                key = override.split("=", 1)[0]
                mutated = [e for e in base_env if not e.startswith(f"{key}=")]
                mutated.append(override)
                _, problems = NETNS.gluetun_env_settings(
                    "\n".join(mutated), proxy_enabled=True
                )
                self.assertTrue(problems, override)

    def test_validate_network_internal_and_compose_inventory_with_proxy(self) -> None:
        self.assertTrue(
            VPN_PROXY.validate_network_internal(
                json.dumps([{"Name": "gluetun-vpn-clients", "Internal": True}])
            )
        )
        self.assertFalse(
            VPN_PROXY.validate_network_internal(
                json.dumps([{"Name": "gluetun-vpn-clients", "Internal": False}])
            )
        )
        rows = [
            {"Service": "gluetun", "ID": "gluetun-id"},
            {"Service": "vpn-proxy", "ID": "proxy-id"},
        ]
        self.assertEqual(
            COMPOSE_CHECKS.compose_inventory(json.dumps(rows), include_proxy=True),
            ["gluetun-id", "-", "-", "proxy-id"],
        )

    def test_validate_compose_mounts_for_proxy_and_vpn_only(self) -> None:
        root = self.temporary_directory().resolve()
        assets = root / "assets"
        state = root / "state"
        (assets / "gluetun").mkdir(parents=True)
        (assets / "gluetun/post-rules.txt").write_text("")
        (assets / "gluetun/proxy-guard.py").write_text("")
        (state / "state").mkdir(parents=True)
        (state / "secrets").mkdir(parents=True)
        (state / "secrets/wireguard_private_key").write_text("k\n")
        for secret in CONSTANTS.PROXY_SECRET_FILES:
            (state / "secrets" / secret).write_text("s\n")

        def mk_mount(src: Path, dst: str, rw: bool = False) -> dict[str, object]:
            return {
                "type": "bind",
                "source": str(src),
                "target": dst,
                "read_only": not rw,
            }

        gluetun_volumes = [
            mk_mount(state / "state", "/gluetun", rw=True),
            mk_mount(assets / "gluetun", "/gluetun-control", rw=False),
            mk_mount(
                assets / "gluetun/post-rules.txt", "/iptables/post-rules.txt", rw=False
            ),
        ]
        proxy_volumes = [
            mk_mount(
                assets / "gluetun/proxy-guard.py",
                "/usr/local/bin/proxy-guard.py",
                rw=False,
            )
        ]
        vpn_only_cfg = {
            "services": {
                "gluetun": {"volumes": gluetun_volumes},
                "vpn-proxy": {"volumes": proxy_volumes},
            },
            "secrets": {
                "wireguard_private_key": {
                    "file": str(state / "secrets/wireguard_private_key")
                },
                **{
                    name: {"file": str(state / "secrets" / name)}
                    for name in CONSTANTS.PROXY_SECRET_FILES
                },
            },
            "networks": {
                "proxy-upstream": {"internal": True},
                "vpn-clients": {"name": "gluetun-vpn-clients", "internal": True},
            },
        }
        COMPOSE_CHECKS.validate_compose_mounts(
            vpn_only_cfg,
            state_dir=state,
            assets_dir=assets,
            profile="vpn-only",
            proxy_enabled=True,
        )
        # Missing read_only on proxy-guard.py or non-internal proxy network is rejected.
        bad_cfg = json.loads(json.dumps(vpn_only_cfg))
        bad_cfg["services"]["vpn-proxy"]["volumes"][0]["read_only"] = False
        with self.assertRaisesRegex(ValueError, "proxy-guard.py"):
            COMPOSE_CHECKS.validate_compose_mounts(
                bad_cfg,
                state_dir=state,
                assets_dir=assets,
                profile="vpn-only",
                proxy_enabled=True,
            )
        bad_net = json.loads(json.dumps(vpn_only_cfg))
        bad_net["networks"]["vpn-clients"]["internal"] = False
        with self.assertRaisesRegex(ValueError, "internal"):
            COMPOSE_CHECKS.validate_compose_mounts(
                bad_net,
                state_dir=state,
                assets_dir=assets,
                profile="vpn-only",
                proxy_enabled=True,
            )

    def test_downloads_inside_a_cloud_synced_folder_are_refused(self) -> None:
        # Such a folder uploads finished torrents over the normal connection.
        home = self.temporary_directory()
        for parent in (
            "Library/Mobile Documents/com~apple~CloudDocs",
            "Library/CloudStorage/Dropbox",
        ):
            folder = home / parent / "Torrents"
            folder.mkdir(parents=True)
            link = home / f"link-{Path(parent).name}"
            link.symlink_to(folder)
            for candidate in (folder, link):
                with (
                    self.subTest(str(candidate)),
                    self.assertRaisesRegex(ValueError, "cloud-synced"),
                ):
                    HOST_PATHS._validate_bind_directory(
                        candidate, "DOWNLOADS_PATH", roots=[]
                    )
        local = home / "Library/Caches/Torrents"
        local.mkdir(parents=True)
        self.assertEqual(
            HOST_PATHS._validate_bind_directory(local, "DOWNLOADS_PATH", roots=[]),
            local.resolve(),
        )

    def test_validate_host_paths_rejects_watch_overlap_and_protected_dirs(self) -> None:
        root = self.temporary_directory()
        state = root / "state_root"
        state.mkdir()
        (state / "secrets").mkdir()
        auth = state / "control-server-auth.toml"
        auth.write_text('[[roles]]\nname = "deny-all"\nauth = "none"\nroutes = []\n')
        downloads = root / "downloads"
        downloads.mkdir()
        watch_ok = root / "watch"
        watch_ok.mkdir()
        watch_child = downloads / "nested-watch"
        watch_child.mkdir()

        HOST_PATHS.validate_host_paths(
            downloads,
            watch=watch_ok,
            code_dir=state,
            state_dir=state,
            auth_file=auth,
        )
        for bad_watch in (downloads, watch_child, root, state / "secrets"):
            with self.subTest(bad_watch=bad_watch), self.assertRaises(ValueError):
                HOST_PATHS.validate_host_paths(
                    downloads,
                    watch=bad_watch,
                    code_dir=state,
                    state_dir=state,
                    auth_file=auth,
                )

    def test_qbt_sync_watched_folders_upserts_preserves_and_removes(self) -> None:
        root = self.temporary_directory()
        cfg_root = root / "qbittorrent/config"
        target_dir = cfg_root / "qBittorrent/config"
        target_dir.mkdir(parents=True)
        wf = target_dir / "watched_folders.json"
        wf.write_text(json.dumps({"/custom": {"recursive": True}}))

        self.assertEqual(QBT_POLICY.qbt_sync_watched_folders(cfg_root, True), "updated")
        data = json.loads(wf.read_text())
        self.assertIn("/custom", data)
        self.assertEqual(
            data["/watch"],
            {
                "add_torrent_params": {
                    "save_path": "/downloads",
                    "use_auto_tmm": False,
                },
                "recursive": False,
            },
        )
        self.assertEqual(wf.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            QBT_POLICY.qbt_sync_watched_folders(cfg_root, True), "unchanged"
        )

        self.assertEqual(
            QBT_POLICY.qbt_sync_watched_folders(cfg_root, False), "removed"
        )
        after = json.loads(wf.read_text())
        self.assertNotIn("/watch", after)
        self.assertIn("/custom", after)
        self.assertEqual(
            QBT_POLICY.qbt_sync_watched_folders(cfg_root, False), "unchanged"
        )

    def test_alternative_webui_vuetorrent_passes_qbt_config_checks(self) -> None:
        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        pre_v11 = seed.replace(
            "WebUI\\Port=8080",
            "WebUI\\Port=8080\nWebUI\\AlternativeUIEnabled=true\nWebUI\\RootFolder=/config/vuetorrent",
        )
        self.assertEqual(QBT_POLICY.qbt_config_problems(pre_v11), [])
        self.assertTrue(
            QBT_POLICY.qbt_config_problems(
                pre_v11.replace(
                    "WebUI\\CSRFProtection=true",
                    "WebUI\\CSRFProtection=false",
                )
            )
        )

        v12 = (
            "[BitTorrent]\n"
            "Session\\AnonymousModeEnabled=true\n"
            "Session\\Encryption=1\n"
            "Session\\Interface=tun0\n"
            "Session\\LSDEnabled=false\n"
            "\n"
            "[Meta]\n"
            "MigrationVersion=12\n"
            "\n"
            "[Network]\n"
            "PortForwardingEnabled=false\n"
            "\n"
            "[Preferences]\n"
            "Connection\\NAT-PMP=false\n"
            "General\\Locale=en\n"
            "\n"
            "[WebUI]\n"
            "AlternativeUIEnabled=true\n"
            "AuthSubnetWhitelistEnabled=false\n"
            "CSRFProtection=true\n"
            "ClickjackingProtection=true\n"
            "HostHeaderValidation=true\n"
            "LocalHostAuth=false\n"
            "Port=8080\n"
            "RootFolder=/config/vuetorrent\n"
            "UseUPnP=false\n"
        )
        self.assertEqual(QBT_POLICY.qbt_config_problems(v12), [])
        self.assertTrue(
            QBT_POLICY.qbt_config_problems(
                v12.replace("HostHeaderValidation=true", "HostHeaderValidation=false")
            )
        )

    def test_private_tracker_mode_validation_and_sync_roundtrip(self) -> None:
        root = self.temporary_directory()
        env_file = root / ".env"
        env_file.write_text("TZ=Europe/Berlin\n")
        self.assertEqual(COMPOSE.resolve_tracker_mode(env_file, environ={}), "public")
        env_file.write_text("TZ=Europe/Berlin\nTRACKER_MODE=private\n")
        self.assertEqual(COMPOSE.resolve_tracker_mode(env_file, environ={}), "private")
        env_file.write_text("TZ=Europe/Berlin\nTRACKER_MODE=hybrid\n")
        with self.assertRaisesRegex(ValueError, "TRACKER_MODE"):
            COMPOSE.resolve_tracker_mode(env_file, environ={})

        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        # Public seed fails private mode validation (DHT/PeX/Anon/AddTrackers).
        self.assertTrue(QBT_POLICY.qbt_config_problems(seed, tracker_mode="private"))

        private_text, changed = QBT_POLICY.qbt_apply_tracker_mode_text(seed, "private")
        self.assertTrue(changed)
        self.assertEqual(
            QBT_POLICY.qbt_config_problems(private_text, tracker_mode="private"), []
        )
        # Encryption=0 and 1 are accepted in private mode; 2 is rejected.
        self.assertEqual(
            QBT_POLICY.qbt_config_problems(
                private_text.replace("Session\\Encryption=0", "Session\\Encryption=1"),
                tracker_mode="private",
            ),
            [],
        )
        self.assertTrue(
            QBT_POLICY.qbt_config_problems(
                private_text.replace("Session\\Encryption=0", "Session\\Encryption=2"),
                tracker_mode="private",
            )
        )
        # Non-empty AdditionalTrackers (quoted or unquoted), DHT, PeX, legacy keys fail.
        for bad_line, replacement in (
            ("Session\\DHTEnabled=false", "Session\\DHTEnabled=true"),
            ("Session\\PeXEnabled=false", "Session\\PeXEnabled=true"),
            ("Session\\AddTrackersEnabled=false", "Session\\AddTrackersEnabled=true"),
            (
                "Session\\AdditionalTrackers=",
                'Session\\AdditionalTrackers="udp://tracker.example.org:1337"',
            ),
            (
                "Session\\AddTrackersFromURLEnabled=false",
                "Session\\AddTrackersFromURLEnabled=true",
            ),
            (
                "Session\\AnonymousModeEnabled=false",
                "Session\\AnonymousModeEnabled=true",
            ),
        ):
            with self.subTest(bad_line=bad_line):
                self.assertTrue(
                    QBT_POLICY.qbt_config_problems(
                        private_text.replace(bad_line, replacement),
                        tracker_mode="private",
                    )
                )

        # Round-trip on disk with _new.conf, legacy keys, and URL tracker cache.
        config_root = root / "qbittorrent/config"
        conf_dir = config_root / "qBittorrent/config"
        data_dir = config_root / "qBittorrent/data"
        conf_dir.mkdir(parents=True)
        data_dir.mkdir(parents=True)
        legacy_conf = seed.replace(
            "[Preferences]\n",
            "[Preferences]\n"
            "Bittorrent\\DHT=true\n"
            "Bittorrent\\TrackersList=udp://stale.example.org:80\n",
            1,
        )
        (conf_dir / "qBittorrent.conf").write_text(legacy_conf)
        (conf_dir / "qBittorrent_new.conf").write_text(seed)
        cache_file = data_dir / "additional_trackers_from_url.txt"
        cache_file.write_text("https://stale.example.org/announce\n")

        self.assertIsNotNone(QBT_POLICY.qbt_url_trackers_cache_problem(config_root))
        self.assertEqual(
            QBT_POLICY.qbt_sync_tracker_mode(config_root, "private"), "updated"
        )
        self.assertFalse(cache_file.exists())
        self.assertIsNone(QBT_POLICY.qbt_url_trackers_cache_problem(config_root))
        synced_main = (conf_dir / "qBittorrent.conf").read_text()
        synced_new = (conf_dir / "qBittorrent_new.conf").read_text()
        self.assertEqual(
            QBT_POLICY.qbt_config_problems(synced_main, tracker_mode="private"), []
        )
        self.assertEqual(
            QBT_POLICY.qbt_config_problems(synced_new, tracker_mode="private"), []
        )
        self.assertNotIn("stale.example.org", synced_main)

        # Switching back to public restores public-mode invariants cleanly.
        self.assertEqual(
            QBT_POLICY.qbt_sync_tracker_mode(config_root, "public"), "updated"
        )
        restored = (conf_dir / "qBittorrent.conf").read_text()
        self.assertEqual(
            QBT_POLICY.qbt_config_problems(restored, tracker_mode="public"), []
        )

    def test_evaluate_preferences_private_mode(self) -> None:
        base_priv = {
            "current_network_interface": "tun0",
            "listen_port": 51413,
            "anonymous_mode": False,
            "lsd": False,
            "dht": False,
            "pex": False,
            "encryption": 0,
            "upnp": False,
            "random_port": False,
            "web_ui_csrf_protection_enabled": True,
            "web_ui_clickjacking_protection_enabled": True,
            "web_ui_host_header_validation_enabled": True,
            "web_ui_domain_list": "127.0.0.1;localhost",
            "bypass_auth_subnet_whitelist_enabled": False,
            "web_ui_upnp": False,
            "web_ui_reverse_proxy_enabled": False,
            "autorun_enabled": False,
            "autorun_on_torrent_added_enabled": False,
            "announce_ip": "",
            "current_interface_address": "",
            "proxy_type": "None",
            "add_trackers_enabled": False,
            "add_trackers": "",
            "add_trackers_from_url_enabled": False,
            "add_trackers_url": "",
            "add_trackers_url_list": "",
        }
        _, violations = QBT_POLICY.evaluate_preferences(
            base_priv, tracker_mode="private"
        )
        self.assertEqual(violations, [])

        # Encryption=1 is also accepted in private mode; 2 is rejected.
        _, v1 = QBT_POLICY.evaluate_preferences(
            {**base_priv, "encryption": 1}, tracker_mode="private"
        )
        self.assertEqual(v1, [])
        for key, bad_val in (
            ("encryption", 2),
            ("dht", True),
            ("pex", True),
            ("anonymous_mode", True),
            ("add_trackers_enabled", True),
            ("add_trackers", "udp://tracker.example.org:1337"),
            ("add_trackers_from_url_enabled", True),
            ("add_trackers_url", "https://example.org/trackers.txt"),
            ("add_trackers_url_list", "udp://stale.example.org:80"),
        ):
            with self.subTest(key=key):
                _, bad = QBT_POLICY.evaluate_preferences(
                    {**base_priv, key: bad_val}, tracker_mode="private"
                )
                self.assertTrue(bad, f"expected violation for {key}={bad_val!r}")

        for required_key in ("dht", "pex", "add_trackers_enabled", "add_trackers"):
            with self.subTest(missing=required_key):
                missing_prefs = dict(base_priv)
                missing_prefs.pop(required_key)
                with self.assertRaises(QBT_POLICY.PreferencesError):
                    QBT_POLICY.evaluate_preferences(
                        missing_prefs, tracker_mode="private"
                    )

        # Reserved internal port 8889 (Gluetun internal proxy) is rejected in
        # both live preferences and saved qBittorrent.conf validation.
        _, v8889 = QBT_POLICY.evaluate_preferences(
            {**base_priv, "listen_port": 8889}, tracker_mode="private"
        )
        self.assertTrue(any("listen_port" in msg for msg in v8889), v8889)
        seed_text = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        bad_conf = seed_text.replace("Session\\Port=0", "Session\\Port=8889", 1)
        problems = QBT_POLICY.qbt_config_problems(bad_conf)
        self.assertTrue(any("Session\\Port" in msg for msg in problems), problems)

    def test_stage_assets_skips_rewriting_unchanged_verified_files(self) -> None:
        state_dir = self.temporary_directory() / "split-state"
        state_dir.mkdir(mode=0o700)
        assets_dir = HOST_PATHS.stage_assets(REPO, state_dir)
        auth_file = assets_dir / "gluetun/control-server-auth.toml"
        first_ino = auth_file.stat().st_ino

        # Repeating stage_assets with identical verified content preserves inodes.
        HOST_PATHS.stage_assets(REPO, state_dir)
        self.assertEqual(auth_file.stat().st_ino, first_ino)

        # Tampering mode or content forces atomic replacement.
        auth_file.chmod(0o644)
        HOST_PATHS.stage_assets(REPO, state_dir)
        self.assertEqual(auth_file.stat().st_mode & 0o777, 0o444)

    def test_cloud_sync_check_is_case_insensitive(self) -> None:
        for bad in (
            Path("/Users/alice/library/cloudstorage/Dropbox/Torrents"),
            Path("/Users/alice/LIBRARY/mobile documents/com~apple~CloudDocs/DL"),
        ):
            self.assertTrue(HOST_PATHS._is_cloud_synced(bad), str(bad))

    def test_read_safe_text_with_base_dir_blocks_intermediate_symlinks(self) -> None:
        from gluetun_stack import fs_security, status_report
        from gluetun_stack.cli import diagnose

        root = self.temporary_directory()
        state_dir = root / "state"
        outside = root / "outside"
        outside.mkdir(mode=0o700)
        outside_cfg = outside / "config"
        outside_cfg.mkdir(mode=0o700)
        secret_conf = outside_cfg / "qBittorrent.conf"
        secret_conf.write_text(
            '[Preferences]\nWebUI\\Password_PBKDF2="@ByteArray(a:b)"\n'
        )
        secret_conf.chmod(0o600)
        qbt_parent = state_dir / "qbittorrent" / "config"
        qbt_parent.mkdir(mode=0o700, parents=True)
        (qbt_parent / "qBittorrent").symlink_to(outside)

        target = qbt_parent / "qBittorrent" / "config" / "qBittorrent.conf"
        with self.assertRaises((OSError, ValueError)):
            fs_security.read_safe_text(target, max_bytes=65536, base_dir=state_dir)
        self.assertFalse(status_report.qbt_password_configured_at(state_dir))
        diag = diagnose._collect_qbt_config_diagnostics(state_dir)
        self.assertFalse(diag["present"])

    def test_dotenv_format_round_trip_rejects_unparseable_quote_combos(self) -> None:
        from gluetun_stack import dotenv

        for val in (
            "/Users/O'Brien/Downloads",
            '/Users/alice/My "Downloads"',
            "/Users/alice/$torrents",
            "/Users/alice/plain",
        ):
            line = dotenv.format_dotenv_assignment("DOWNLOADS_PATH", val)
            rhs = line.split("=", 1)[1]
            self.assertEqual(dotenv.parse_dotenv_value("DOWNLOADS_PATH", rhs), val)

        for bad in (
            '/Users/O\'Brien/My "Downloads"',
            "/Users/O'Brien/$torrents",
            "/Users/O'Brien\\dir",
        ):
            with self.assertRaises(ValueError):
                dotenv.format_dotenv_assignment("DOWNLOADS_PATH", bad)

    def test_wireguard_key_default_code_dir_points_to_repo_root(self) -> None:
        from unittest import mock

        from gluetun_stack.cli import wireguard_key

        state_dir = self.temporary_directory() / "state"
        wg_conf = self.temporary_directory() / "wg.conf"
        wg_conf.write_text(
            "[Interface]\n"
            "PrivateKey = AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=\n"
        )
        seen_code_dirs: list[Path | None] = []

        def record_check(_state: Path, *, code_dir: Path | None = None) -> None:
            seen_code_dirs.append(code_dir)

        with mock.patch.object(
            wireguard_key, "ensure_qbt_not_running", side_effect=record_check
        ):
            rc = wireguard_key.manage_wireguard_key(
                state_dir, ["--wg-conf", str(wg_conf), "--force"]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(len(seen_code_dirs), 1)
        assert seen_code_dirs[0] is not None
        self.assertTrue((seen_code_dirs[0] / "compose.yaml").is_file())

    def test_init_force_refuses_when_lifecycle_guard_is_held(self) -> None:
        from gluetun_stack.cli import init as cli_init
        from support import fcntl_lock_holder

        root = self.temporary_directory()
        state_dir = root / "state"
        downloads = root / "downloads"
        downloads.mkdir()
        wg_conf = root / "wg.conf"
        wg_conf.write_text(
            "[Interface]\n"
            "PrivateKey = AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=\n"
        )
        (state_dir / ".monitor").mkdir(mode=0o700, parents=True)
        guard_file = state_dir / ".monitor" / "lifecycle.guard"
        guard_file.touch(mode=0o600)
        with (
            fcntl_lock_holder(guard_file),
            self.assertRaises(ValueError) as ctx,
        ):
            cli_init.run_init(
                REPO,
                state_dir,
                sys.executable,
                [
                    "--non-interactive",
                    "--runtime",
                    "podman",
                    "--connection",
                    "podman-machine-default",
                    "--downloads",
                    str(downloads),
                    "--tz",
                    "UTC",
                    "--wg-conf",
                    str(wg_conf),
                    "--skip-qbt-password",
                    "--skip-dry-run",
                    "--force",
                ],
            )
        self.assertIn(
            "another stack lifecycle operation is running", str(ctx.exception)
        )

    def test_server_domains_rejects_empty_missing_and_wildcards(self) -> None:
        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        for bad in ("*", '"*;localhost"', "?", "[a-z].local", "", '""'):
            with self.subTest(config=bad):
                mutated = seed.replace(
                    'WebUI\\ServerDomains="127.0.0.1;localhost"',
                    f"WebUI\\ServerDomains={bad}",
                )
                problems = QBT_POLICY.qbt_config_problems(mutated)
                self.assertTrue(
                    any("ServerDomains" in p for p in problems), (bad, problems)
                )

        base_prefs = {
            "current_network_interface": "tun0",
            "listen_port": 51820,
            "web_ui_domain_list": "127.0.0.1;localhost",
            **{key: expected for _, key, expected in QBT_POLICY.QBT_SETTINGS if key},
        }
        for bad in ("*", "?", "[a-z]", "", "   "):
            with self.subTest(pref=bad):
                _, violations = QBT_POLICY.evaluate_preferences(
                    {**base_prefs, "web_ui_domain_list": bad}
                )
                self.assertTrue(
                    any("web_ui_domain_list" in v for v in violations),
                    (bad, violations),
                )
        missing_prefs = dict(base_prefs)
        missing_prefs.pop("web_ui_domain_list")
        with self.assertRaises(QBT_POLICY.PreferencesError):
            QBT_POLICY.evaluate_preferences(missing_prefs)

    def test_run_bounded_sighup_terminates_child_group(self) -> None:
        import signal

        script = (
            "import os, subprocess, sys\n"
            "from gluetun_stack import process\n"
            "rc, _ = process.run_bounded([sys.executable, '-c', "
            "'import os, time; print(os.getpid(), flush=True); time.sleep(60)'], "
            "30.0, 1024)\n"
            "raise SystemExit(rc)\n"
        )
        env = {**os.environ, "PYTHONPATH": str(LIB)}
        proc = subprocess.Popen(
            [sys.executable, "-c", script],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        time.sleep(0.3)
        proc.send_signal(signal.SIGHUP)
        rc = proc.wait(timeout=10)
        self.assertEqual(rc, 128 + signal.SIGHUP)


if __name__ == "__main__":
    unittest.main()
