"""Offline regression tests for the E2E harness safety interlocks and reporting."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from e2e import common, engine_integration_e2e, fault_injection_e2e, live_vpn_e2e  # noqa: E402


class E2ESafetyInterlockTests(unittest.TestCase):
    def test_require_opt_in_env_blocks_missing_or_zero(self) -> None:
        with self.assertRaises(common.E2ESafetyError):
            common.require_opt_in_env(common.ENGINE_E2E_ENV, environ={})
        with self.assertRaises(common.E2ESafetyError):
            common.require_opt_in_env(
                common.LIVE_E2E_ENV, environ={"GLUETUN_LIVE_E2E": "0"}
            )
        common.require_opt_in_env(
            common.ENGINE_E2E_ENV, environ={"GLUETUN_ENGINE_E2E": "1"}
        )

    def test_validate_isolated_home_blocks_repo_production_and_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as fake_home_str:
            fake_home = Path(fake_home_str).resolve()
            # Reject /tmp and /private/tmp
            with self.assertRaises(common.E2ESafetyError):
                common.validate_isolated_home(
                    "/tmp/e2e-home", home_dir=fake_home  # noqa: S108
                )
            with self.assertRaises(common.E2ESafetyError):
                common.validate_isolated_home(
                    "/private/tmp/e2e-home", home_dir=fake_home
                )
            # Reject repo root & subdirectory
            with self.assertRaises(common.E2ESafetyError):
                common.validate_isolated_home(REPO_ROOT, home_dir=fake_home)
            with self.assertRaises(common.E2ESafetyError):
                common.validate_isolated_home(REPO_ROOT / "e2e", home_dir=fake_home)
            # Reject default production ~/.local/share/gluetun-stack
            with self.assertRaises(common.E2ESafetyError):
                common.validate_isolated_home(
                    fake_home / ".local" / "share" / "gluetun-stack",
                    home_dir=fake_home,
                )
            # Reject the parent cache dir itself (must be dedicated subdir)
            with self.assertRaises(common.E2ESafetyError):
                common.validate_isolated_home(
                    fake_home / ".cache" / "gluetun-stack-e2e",
                    home_dir=fake_home,
                )
            # Accept dedicated subdir under ~/.cache/gluetun-stack-e2e/
            good = fake_home / ".cache" / "gluetun-stack-e2e" / "run-colima"
            resolved = common.validate_isolated_home(good, home_dir=fake_home)
            self.assertEqual(resolved, good.resolve(strict=False))

    def test_live_tests_refuse_to_run_behind_a_vpn_app(self) -> None:
        def route_through(low: str, high: str):
            def fake_route(cmd, **_kwargs):
                interface = low if cmd[-1] == "1.1.1.1" else high
                return subprocess.CompletedProcess(
                    args=cmd,
                    returncode=0,
                    stdout=f"   route to: {cmd[-1]}\n  interface: {interface}\n",
                    stderr="",
                )

            return fake_route

        for low, high in (("utun4", "utun4"), ("feth20", "feth20"), ("en0", "ppp0")):
            with (
                self.subTest(low=low, high=high),
                self.assertRaises(common.E2ESafetyError),
            ):
                common.check_no_active_macos_vpn(
                    runner=route_through(low, high), platform_name="darwin"
                )
        for hardware in ("en0", "en10", "bridge0"):
            common.check_no_active_macos_vpn(
                runner=route_through(hardware, hardware), platform_name="darwin"
            )

    def test_check_no_existing_stack_containers_blocks_running_stack(self) -> None:
        def fake_ps_nonempty(*_args, **_kwargs):
            return subprocess.CompletedProcess(
                args=[], returncode=0, stdout="gluetun-stack-gluetun-1\n", stderr=""
            )

        with self.assertRaises(common.E2ESafetyError):
            common.check_no_existing_stack_containers(
                "docker", "colima", runner=fake_ps_nonempty
            )

        def fake_ps_empty(*_args, **_kwargs):
            return subprocess.CompletedProcess(
                args=[], returncode=0, stdout="", stderr=""
            )

        common.check_no_existing_stack_containers(
            "docker", "colima", runner=fake_ps_empty
        )

    def test_raw_fault_rule_builder_uses_raw_table_only_and_forbids_flushes(
        self,
    ) -> None:
        ins = common.build_raw_fault_rule_args(
            action="-I", match_args=("-o", "eth0", "-p", "udp", "--dport", "51820")
        )
        delete = common.build_raw_fault_rule_args(
            action="-D", match_args=("-o", "eth0", "-p", "udp", "--dport", "51820")
        )
        self.assertEqual(ins[:4], ["iptables", "-t", "raw", "-I"])
        self.assertIn("--comment", ins)
        self.assertIn(common.RAW_FAULT_RULE_COMMENT, ins)
        self.assertNotIn("filter", ins)

        watchdog = common.build_in_container_watchdog_shell(delete, 45)
        self.assertTrue(watchdog.startswith("sleep 45; "))
        self.assertIn("'-t' 'raw' '-D'", watchdog)

        for bad_action in ("-F", "--flush", "-X", "-P"):
            with self.assertRaises(ValueError):
                common.build_raw_fault_rule_args(action=bad_action, match_args=())
        with self.assertRaises(ValueError):
            common.build_raw_fault_rule_args(action="-I", match_args=("-F",))
        with self.assertRaises(ValueError):
            common.build_in_container_watchdog_shell(["iptables", "-F"], 10)
        # The one rule outside the raw table opens a documentation address only.
        hole = common.build_self_test_hole_args("-D")
        watchdog = common.build_in_container_watchdog_shell(hole, 5)
        self.assertIn("'198.51.100.77'", watchdog)
        observer = (REPO_ROOT / "gluetun/observer.py").read_text()
        self.assertIn('BYPASS_IPV4 = "198.51.100.77"', observer)
        with self.assertRaises(ValueError):
            common.build_in_container_watchdog_shell(
                ["iptables", "-D", "OUTPUT", "-d", "192.0.2.1", "-j", "ACCEPT"], 5
            )

    def test_markdown_report_redacts_secrets_and_private_paths(self) -> None:
        fake_state = Path("/Users/alice/.cache/gluetun-stack-e2e/run-1")
        dummy_credential = "e2e-redaction-sample-987654"
        results = [
            common.ScenarioResult(
                name="Proxy Egress",
                status="PASS",
                duration_seconds=4.2,
                detail=(
                    f"Tested in {fake_state} with pass {dummy_credential} "
                    "exit 198.51.100.42"
                ),
            )
        ]
        md = common.format_markdown_report(
            suite_title="Live VPN Acceptance",
            engine="docker",
            target_name="colima",
            results=results,
            image_digests={"docker.io/qmcgaw/gluetun:latest": '["sha256:abc"]'},
            state_dir=fake_state,
            extra_secrets=(dummy_credential,),
            run_date="2026-12-20",
        )
        self.assertIn("## Live VPN Acceptance (2026-12-20)", md)
        self.assertIn("**PASS**", md)
        self.assertNotIn(dummy_credential, md)
        self.assertNotIn("198.51.100.42", md)
        self.assertNotIn("/Users/alice", md)

    def test_runner_entrypoints_refuse_execution_without_opt_in_env(self) -> None:
        # Ensure invoking CLI entrypoints without opt-in fails closed with exit code 2.
        for mod, argv in (
            (engine_integration_e2e, ["--engine", "docker", "--target", "colima"]),
            (live_vpn_e2e, ["--wg-conf", "/nonexistent/wg.conf"]),
            (fault_injection_e2e, ["--wg-conf", "/nonexistent/wg.conf"]),
        ):
            rc = mod.main(argv)
            self.assertEqual(rc, 2)

    def test_create_isolated_home_mode_700_and_lifo_cleanup(self) -> None:
        import stat
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as fake_home_str:
            fake_home = Path(fake_home_str).resolve()
            target = fake_home / ".cache" / "gluetun-stack-e2e" / "run-cleanup"
            with patch.object(Path, "home", return_value=fake_home):
                created = common.create_isolated_home(target)
                self.assertTrue(created.is_dir())
                self.assertEqual(stat.S_IMODE(created.stat().st_mode), 0o700)
                (created / "marker").write_text("x", encoding="utf-8")

                order: list[str] = []
                reg = common.CleanupRegistry()
                common.register_isolated_home_cleanup(reg, created)
                reg.add(lambda: order.append(f"stop:{created.exists()}"))
                reg.run_all()
                self.assertEqual(order, ["stop:True"])
                self.assertFalse(created.exists())


if __name__ == "__main__":
    unittest.main()
