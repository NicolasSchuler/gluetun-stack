"""Regression tests for DNS presets/blocking, SOCKS5h overlay, and client audit."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from support import (
    REPO,
    ScriptTestCase,
    compose_environment,
    compose_service,
)

# support puts lib/ on sys.path, so the package imports must follow it.
# isort: split
from gluetun_stack import compose as COMPOSE
from gluetun_stack import config_schema as CONFIG_SCHEMA
from gluetun_stack import dotenv as DOTENV
from gluetun_stack import netns as NETNS
from gluetun_stack import runtime as RUNTIME
from gluetun_stack import vpn_proxy as VPN_PROXY
from gluetun_stack.cli import config as CLI_CONFIG
from gluetun_stack.cli import engine as CLI_ENGINE
from gluetun_stack.cli import proxy as CLI_PROXY


class DnsPresetsAndBlockingTests(ScriptTestCase):
    def test_parse_dns_resolvers_presets_and_allowlist(self) -> None:
        self.assertEqual(
            COMPOSE.parse_dns_resolvers("default"), "cloudflare,quad9"
        )
        self.assertEqual(
            COMPOSE.parse_dns_resolvers("privacy"), "quad9,libredns"
        )
        self.assertEqual(
            COMPOSE.parse_dns_resolvers("Quad9, LibreDNS, quad9"),
            "quad9,libredns",
        )
        self.assertEqual(
            COMPOSE.parse_dns_resolvers("cloudflare security, quad9 secured"),
            "cloudflare security,quad9 secured",
        )
        for bad in (
            "",
            "mullvad",
            "adguard",
            "quad9 unsecured",
            "1.1.1.1",
            "dns.google",
        ):
            with self.assertRaises(ValueError, msg=f"should reject {bad!r}"):
                COMPOSE.parse_dns_resolvers(bad)

    def test_gluetun_env_enforces_mandatory_invariants_and_opt_in_dns(self) -> None:
        base_env = "\n".join(
            [
                "FIREWALL_ENABLED_DISABLING_IT_SHOOTS_YOU_IN_YOUR_FOOT=on",
                "VPN_SERVICE_PROVIDER=protonvpn",
                "VPN_TYPE=wireguard",
                "VPN_INTERFACE=tun0",
                "HTTP_CONTROL_SERVER_ADDRESS=127.0.0.1:8000",
                "HTTP_CONTROL_SERVER_AUTH_CONFIG_FILEPATH=/gluetun-control/control-server-auth.toml",
                "DNS_UPSTREAM_RESOLVER_TYPE=dot",
                "DNS_UPSTREAM_RESOLVERS=quad9,libredns",
                "DNS_UPSTREAM_IPV6=off",
                "BLOCK_MALICIOUS=on",
                "BLOCK_ADS=on",
                "BLOCK_SURVEILLANCE=on",
                "VPN_PORT_FORWARDING=on",
                "PORT_FORWARD_ONLY=on",
                "SECURE_CORE_ONLY=off",
                "SERVER_COUNTRIES=Switzerland",
            ]
        )
        _, violations = NETNS.gluetun_env_settings(
            base_env,
            expected_dns_resolvers="quad9,libredns",
            expected_block_ads="on",
            expected_block_surveillance="on",
        )
        self.assertEqual(violations, [])

        # BLOCK_MALICIOUS=off must fail
        _, bad_mal = NETNS.gluetun_env_settings(
            base_env.replace("BLOCK_MALICIOUS=on", "BLOCK_MALICIOUS=off")
        )
        self.assertTrue(any("BLOCK_MALICIOUS" in v for v in bad_mal))

        # Disallowed DoT provider must fail
        _, bad_dot = NETNS.gluetun_env_settings(
            base_env.replace(
                "DNS_UPSTREAM_RESOLVERS=quad9,libredns",
                "DNS_UPSTREAM_RESOLVERS=quad9 unsecured",
            )
        )
        self.assertTrue(any("DNS_UPSTREAM_RESOLVERS" in v for v in bad_dot))

        # Mismatched BLOCK_ADS must fail
        _, mismatch = NETNS.gluetun_env_settings(
            base_env,
            expected_dns_resolvers="quad9,libredns",
            expected_block_ads="off",
            expected_block_surveillance="on",
        )
        self.assertTrue(any("BLOCK_ADS" in v for v in mismatch))

    def test_compose_files_keep_dns_parity(self) -> None:
        base_env = compose_environment(REPO / "compose.yaml", "gluetun")
        for key in (
            "DNS_UPSTREAM_RESOLVER_TYPE",
            "DNS_UPSTREAM_RESOLVERS",
            "DNS_UPSTREAM_IPV6",
            "BLOCK_MALICIOUS",
            "BLOCK_ADS",
            "BLOCK_SURVEILLANCE",
        ):
            self.assertIn(key, base_env, key)
        self.assertEqual(base_env["BLOCK_MALICIOUS"], '"on"')
        # Both profiles share compose.yaml as the sole Gluetun DNS definition.
        for profile in ("full", "vpn-only"):
            files = COMPOSE.compose_file_paths(
                REPO, "docker", profile=profile, proxy_enabled=True
            )
            self.assertEqual(files[0], str(REPO / "compose.yaml"))


class Socks5OverlayAndClientAuditTests(ScriptTestCase):
    def test_socks5_compose_overlay_is_loopback_only_and_layered(self) -> None:
        svc = compose_service(REPO / "compose.socks5.yaml", "vpn-proxy")
        self.assertEqual(
            svc["ports"], ['"127.0.0.1:${VPN_SOCKS5_PORT:-1080}:1080/tcp"']
        )
        with_s5 = COMPOSE.compose_file_paths(
            REPO,
            "docker",
            profile="full",
            proxy_enabled=True,
            socks5_enabled=True,
        )
        self.assertTrue(any(p.endswith("compose.socks5.yaml") for p in with_s5))
        without_s5 = COMPOSE.compose_file_paths(
            REPO,
            "docker",
            profile="full",
            proxy_enabled=True,
            socks5_enabled=False,
        )
        self.assertFalse(any(p.endswith("compose.socks5.yaml") for p in without_s5))

    def test_resolve_socks5_config_enforces_dependencies_and_port_collisions(
        self,
    ) -> None:
        with self.assertRaises(ValueError):
            COMPOSE.resolve_socks5_config(
                None,
                proxy_enabled=False,
                proxy_port=8888,
                environ={"VPN_SOCKS5_ENABLED": "1"},
            )
        with self.assertRaises(ValueError):
            COMPOSE.resolve_socks5_config(
                None,
                proxy_enabled=True,
                proxy_port=8888,
                environ={"VPN_SOCKS5_ENABLED": "1", "VPN_SOCKS5_PORT": "8888"},
            )
        enabled, port = COMPOSE.resolve_socks5_config(
            None,
            proxy_enabled=True,
            proxy_port=8888,
            environ={"VPN_SOCKS5_ENABLED": "1", "VPN_SOCKS5_PORT": "1081"},
        )
        self.assertTrue(enabled)
        self.assertEqual(port, 1081)

    def test_an_unreadable_client_is_never_reported_as_no_client(self) -> None:
        network = json.dumps([{"Internal": True, "Containers": {"a": {}, "b": {}}}])
        one = json.dumps([{"Id": "a", "Name": "/a"}])
        answers = {
            "network inspect": (0, network),
            "network ls": (0, "gluetun-vpn-clients"),
            "ps": (0, "a\nb"),
            "inspect": (0, one),
        }

        def fake_run(
            command: list[str], *_args: object, **_kwargs: object
        ) -> tuple[int, bytes]:
            name = " ".join(command[1:3]) if command[1] == "network" else command[1]
            status, text = answers[name]
            return status, text.encode()

        for name, answer in {
            "one of two containers": ("inspect", (0, one)),
            "inspect failed": ("inspect", (1, "")),
            "list failed": ("ps", (1, "")),
            "network unreadable": ("network inspect", (1, "")),
        }.items():
            with (
                self.subTest(name),
                patch.dict(answers, dict([answer])),
                patch.object(CLI_PROXY, "pinned_engine_cmd", return_value=(["e"], {})),
                patch.object(CLI_PROXY, "find_service_container_id", return_value="g"),
                patch.object(CLI_PROXY, "run_bounded", side_effect=fake_run),
                self.assertRaises(ValueError),
            ):
                CLI_PROXY._audit_external_proxy_clients(Path("/nonexistent"))
        absent = {"network inspect": (1, ""), "network ls": (0, "bridge")}
        with (
            patch.dict(answers, absent),
            patch.object(CLI_PROXY, "pinned_engine_cmd", return_value=(["e"], {})),
            patch.object(CLI_PROXY, "run_bounded", side_effect=fake_run),
        ):
            report = CLI_PROXY._audit_external_proxy_clients(Path("/nonexistent"))
        self.assertFalse(report["network_present"])

    def test_audit_proxy_clients_detects_isolated_vs_leak_risk_vs_critical(
        self,
    ) -> None:
        containers: list[dict[str, object]] = [
            {
                "Id": "aaaa111122223333",
                "Name": "/gluetun-stack-vpn-proxy-1",
                "Config": {
                    "Image": "python:3-alpine",
                    "Labels": {
                        "com.docker.compose.project": "gluetun-stack",
                        "com.docker.compose.service": "vpn-proxy",
                    },
                },
                "State": {"Running": True, "Status": "running"},
                "HostConfig": {"NetworkMode": "default"},
                "NetworkSettings": {
                    "Networks": {"gluetun-vpn-clients": {}, "proxy-upstream": {}}
                },
            },
            {
                "Id": "bbbb111122223333",
                "Name": "/safe-irc",
                "Config": {
                    "Image": "weechat/weechat",
                    "Env": ["ALL_PROXY=socks5h://user:SUPERSECRET@vpn-proxy:1080"],
                },
                "State": {"Running": True, "Status": "running"},
                "HostConfig": {"NetworkMode": "gluetun-vpn-clients"},
                "NetworkSettings": {"Networks": {"gluetun-vpn-clients": {}}},
            },
            {
                "Id": "cccc111122223333",
                "Name": "/leaky-app",
                "Config": {"Image": "alpine:latest", "Env": []},
                "State": {"Running": True, "Status": "running"},
                "HostConfig": {"NetworkMode": "bridge"},
                "NetworkSettings": {
                    "Networks": {"gluetun-vpn-clients": {}, "bridge": {}}
                },
            },
            {
                "Id": "dddd111122223333",
                "Name": "/ns-intruder",
                "Config": {"Image": "alpine:latest", "Env": []},
                "State": {"Running": True, "Status": "running"},
                "HostConfig": {"NetworkMode": "container:gluetun999"},
                "NetworkSettings": {"Networks": {"gluetun-vpn-clients": {}}},
            },
        ]
        report = VPN_PROXY.audit_proxy_clients(
            True,
            containers,
            extra_network_internal={"bridge": False},
            gluetun_id="gluetun999",
        )
        self.assertTrue(report["issues_found"])
        self.assertEqual(report["client_count"], 3)
        by_name = {c["name"]: c for c in report["clients"]}
        self.assertEqual(by_name["safe-irc"]["severity"], "ok")
        self.assertEqual(by_name["safe-irc"]["proxy_env_keys"], ["ALL_PROXY"])
        self.assertEqual(by_name["leaky-app"]["severity"], "leak_risk")
        self.assertEqual(by_name["ns-intruder"]["severity"], "critical")
        # Never leak credentials in audit output
        self.assertNotIn("SUPERSECRET", json.dumps(report))

    def test_cli_config_set_dns_and_socks5_and_diagnose_allowlist(self) -> None:
        root = self.temporary_directory()
        state = root / "state"
        dl = root / "downloads"
        state.mkdir(mode=0o700)
        dl.mkdir()
        env_file = state / ".env"
        env_file.write_text(f"DOWNLOADS_PATH={dl}\nTZ=Europe/Berlin\n")
        env_file.chmod(0o600)

        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = CLI_CONFIG.manage_config(
                REPO,
                state,
                [
                    "set",
                    "--json",
                    "--dns-resolvers",
                    "privacy",
                    "--dns-block-ads",
                    "on",
                    "--dns-block-surveillance",
                    "on",
                    "--socks5",
                    "on",
                    "--socks5-port",
                    "1081",
                ],
            )
        self.assertEqual(rc, 0)
        res = json.loads(buf.getvalue())
        for key, expected in (
            ("DNS_UPSTREAM_RESOLVERS", "quad9,libredns"),
            ("DNS_BLOCK_ADS", "on"),
            ("DNS_BLOCK_SURVEILLANCE", "on"),
            ("VPN_PROXY_ENABLED", "1"),
            ("VPN_SOCKS5_ENABLED", "1"),
            ("VPN_SOCKS5_PORT", "1081"),
        ):
            self.assertIn(key, res["updated"])
            self.assertEqual(DOTENV.dotenv_value(env_file, key), expected)
        for key in (
            "DNS_UPSTREAM_RESOLVERS",
            "DNS_BLOCK_ADS",
            "DNS_BLOCK_SURVEILLANCE",
            "VPN_SOCKS5_ENABLED",
            "VPN_SOCKS5_PORT",
        ):
            self.assertIn(key, CONFIG_SCHEMA.DIAGNOSE_ENV_ALLOWLIST)

        # Verify socks5 url generation
        VPN_PROXY.ensure_proxy_secrets(state)
        s5_url = CLI_PROXY._build_proxy_url(state, 1081, scheme="socks5h")
        self.assertTrue(s5_url.startswith("socks5h://"))
        self.assertTrue(s5_url.endswith("@127.0.0.1:1081"))

        # Verify _run_verified_compose_capture layers compose.socks5.yaml
        from unittest.mock import patch

        captured_cmd: list[str] = []

        def fake_run_bounded(
            cmd: list[str], *_args: object, **_kwargs: object
        ) -> tuple[int, bytes]:
            captured_cmd.extend(cmd)
            return 0, b"{}"

        with (
            patch.object(CLI_ENGINE, "verify_live_endpoint", return_value=0),
            patch.object(
                CLI_ENGINE,
                "_resolve_compose_ready",
                return_value=("plugin", "2.29.0", ""),
            ),
        ):
            rc_cap, _ = CLI_ENGINE._run_verified_compose_capture(
                REPO,
                state,
                {
                    "engine": "docker",
                    "name": "colima",
                    "endpoint": "unix:///tmp/colima.sock",
                },
                ["config", "--format", "json"],
                access=RUNTIME.EngineAccess(runner=fake_run_bounded),
            )
        self.assertEqual(rc_cap, 0)
        self.assertTrue(
            any(arg.endswith("compose.socks5.yaml") for arg in captured_cmd),
            captured_cmd,
        )


if __name__ == "__main__":
    unittest.main()
