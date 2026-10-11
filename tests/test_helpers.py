"""lib/: the VPN mode table, country grammar, and dotenv reader."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import textwrap
import unittest
from datetime import date
from pathlib import Path

from support import (
    HELPERS,
    LIB,
    REPO,
    ScriptTestCase,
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
        catalog = self.temporary_directory() / "catalog.json"
        valid_server = {"vpn": "wireguard", "country": "Switzerland"}
        catalog.write_text(json.dumps({"servers": [valid_server]}))
        self.assertEqual(
            HELPERS.countries_from_catalog(catalog, "port-forwarding-off"),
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
                with self.assertRaises(HELPERS.CatalogError):
                    HELPERS.countries_from_catalog(
                        catalog, "port-forwarding-off"
                    )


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
            HELPERS.dotenv_value(path, "IP_CHECK_URL"), "https://kept.example/ip"
        )
        self.assertEqual(HELPERS.dotenv_value(path, "EMPTY"), "")
        self.assertEqual(
            HELPERS.dotenv_value(path, "QUOTED"), "https://double.example/ip"
        )
        # Interpolation elsewhere stays Compose's business and is not an error.
        self.assertIsNone(HELPERS.dotenv_value(path, "MISSING"))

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
        HELPERS.write_managed_env(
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
        self.assertEqual(HELPERS.qbt_config_problems(seed), [])

    def test_a_missing_line_or_interface_is_reported(self):
        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        broken = seed.replace(
            "WebUI\\CSRFProtection=true", "WebUI\\CSRFProtection=false"
        )
        broken = broken.replace("Session\\Interface=lo", "Session\\Interface=eth0")
        problems = HELPERS.qbt_config_problems(broken)
        self.assertEqual(len(problems), 2, problems)

    def safe_preferences(self) -> dict[str, object]:
        preferences = {
            key: expected for _, key, expected in HELPERS.QBT_SETTINGS if key
        }
        preferences.update(current_network_interface="tun0", listen_port=6881)
        return preferences

    def test_runtime_violations_are_named(self):
        preferences = self.safe_preferences()
        self.assertEqual(HELPERS.evaluate_preferences(preferences)[1], [])
        preferences["autorun_enabled"] = True
        # bool is an int subclass: True must not satisfy "encryption == 1".
        preferences["encryption"] = True
        violations = HELPERS.evaluate_preferences(preferences)[1]
        self.assertEqual(len(violations), 2, violations)
        self.assertTrue(any("autorun_enabled" in v for v in violations))
        self.assertTrue(any("encryption" in v for v in violations))

    def test_only_the_parked_port_zero_may_read_as_random(self):
        # qBittorrent reports random_port as `port == 0`, so the down hook's
        # parked state (lo, port 0) always reads random_port=true.
        parked = self.safe_preferences()
        parked.update(current_network_interface="lo", listen_port=0, random_port=True)
        self.assertEqual(HELPERS.evaluate_preferences(parked)[1], [])
        for change in (
            {"current_network_interface": "tun0"},
            {"current_network_interface": "eth0"},
            {"listen_port": 6881},
            # bool is an int subclass: False must not pass for port 0.
            {"listen_port": False},
        ):
            with self.subTest(**change):
                preferences = dict(parked, **change)
                violations = HELPERS.evaluate_preferences(preferences)[1]
                self.assertEqual(len(violations), 1, violations)
                self.assertIn("random_port", violations[0])
        # Parking excuses nothing else.
        parked["upnp"] = True
        violations = HELPERS.evaluate_preferences(parked)[1]
        self.assertEqual(len(violations), 1, violations)
        self.assertIn("upnp", violations[0])
        # A parked state still has to report the preference at all.
        del parked["random_port"]
        with self.assertRaises(HELPERS.PreferencesError):
            HELPERS.evaluate_preferences(parked)

    def test_a_missing_safety_preference_is_not_a_pass(self):
        preferences = self.safe_preferences()
        del preferences["autorun_on_torrent_added_enabled"]
        with self.assertRaises(HELPERS.PreferencesError):
            HELPERS.evaluate_preferences(preferences)


class NamespaceParserTests(ScriptTestCase):
    def test_ipv6_routes_keep_only_global_paths(self):
        table = "\n".join((
            "fe80::/64 dev eth0 proto kernel metric 256 pref medium",
            "fd00::/8 dev eth0 metric 1024",
            "unreachable 2000::/3 dev lo",
            "2001:db8::/32 via fe80::1 dev eth0",
            "default via fe80::1 dev eth0",
            "    nexthop via fe80::2 dev eth0",
        ))
        self.assertEqual(
            HELPERS.ipv6_global_routes(table),
            ["2001:db8::/32 via fe80::1 dev eth0", "default via fe80::1 dev eth0"],
        )
        with self.assertRaises(ValueError):
            HELPERS.ipv6_global_routes("wormhole 2000::/3 dev eth0")

    def test_listen_binding_reads_kernel_byte_order(self):
        addresses = "3: tun0    inet 10.2.0.2/32 scope global tun0"
        header = "  sl  local_address rem_address   st"
        # 10.2.0.2:6881 written the way the kernel does: each word reversed.
        on_tun0 = "   0: 0200020A:1AE1 00000000:0000 0A 0"
        wildcard = "   1: 00000000:1AE1 00000000:0000 0A 0"
        self.assertEqual(
            HELPERS.listen_binding(addresses, f"{header}\n{on_tun0}", 6881),
            "bound 10.2.0.2",
        )
        self.assertEqual(
            HELPERS.listen_binding(addresses, f"{header}\n{on_tun0}\n{wildcard}", 6881),
            "elsewhere 0.0.0.0",
        )
        self.assertEqual(
            HELPERS.listen_binding(addresses, header, 6881), "not-listening"
        )
        self.assertEqual(
            HELPERS.listen_binding("", on_tun0, 6881), "no-tunnel-interface"
        )

    def test_ipv4_canonicalization_rejects_ambiguous_spellings(self):
        self.assertEqual(HELPERS.canonical_ipv4("203.0.113.7"), "203.0.113.7")
        for value in ("203.000.113.007", "2001:db8::1", "<html>", ""):
            with self.subTest(value=value):
                self.assertIsNone(HELPERS.canonical_ipv4(value))


class CatalogTests(ScriptTestCase):
    def write_catalog(self, servers: list[dict[str, object]]) -> Path:
        catalog = self.temporary_directory() / "protonvpn.json"
        catalog.write_text(json.dumps({"servers": servers}))
        return catalog

    def countries_for_mode(self, catalog: Path, mode: str, selected: str):
        return subprocess.run(
            [sys.executable, str(LIB / "stack_helpers.py"), "countries-for-mode",
             "--catalog", str(catalog), "--mode", mode, "--selected", selected],
            capture_output=True, text=True, check=False,
        )

    def test_mode_compatibility_is_checked_before_startup(self):
        catalog = self.write_catalog([
            {"vpn": "wireguard", "country": "Switzerland", "secure_core": True},
            {"vpn": "wireguard", "country": "Chile", "port_forward": True},
        ])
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
        catalog = self.write_catalog([{
            "country": "Switzerland\x1b]0;owned\x07",
            "server_name": "CH#1\x1b[2J",
            "ips": ["203.0.113.20"],
        }])
        self.assertEqual(
            HELPERS.proton_server(catalog, "203.0.113.20"),
            ("Switzerland]0;owned", "CH#1[2J"),
        )


class SmallHelperTests(ScriptTestCase):
    def test_port_in_use_tells_a_listener_from_a_free_port(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            self.assertTrue(HELPERS.port_in_use(port))
        self.assertFalse(HELPERS.port_in_use(port))

    def test_geoip_releases_roll_back_across_the_year(self):
        self.assertEqual(
            HELPERS.geoip_release_candidates(date(2027, 1, 3)), ["2027-01", "2026-12"]
        )
        self.assertEqual(
            HELPERS.geoip_release_candidates(date(2026, 10, 7)), ["2026-10", "2026-09"]
        )


if __name__ == "__main__":
    unittest.main()
