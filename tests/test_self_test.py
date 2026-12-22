"""`gluetun-stack self-test`: trying to get around the VPN on purpose."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

import support  # noqa: F401  (puts lib/ on the import path)
from gluetun_stack.cli import self_test

VPN = "203.0.113.20"
MAC = "198.51.100.10"
CLOSED = {
    "interfaces": {
        "eth0": {"ipv4": "blocked", "ipv6": "no-route"},
        "eth1": {"ipv4": "blocked", "ipv6": "blocked"},
    },
    "tunnel_address": "10.2.0.2",
    "route_address": "10.2.0.2",
    "exit_ip": VPN,
}


class SelfTestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.calls: list[str] = []
        self.answers: dict[str, Any] = {
            "run_observer": CLOSED,
            "mac_public_address": MAC,
            "torrent_peer_address": VPN,
            "run_live_check": 0,
            "stop_stack_now": True,
        }
        for name in self.answers:
            patch = mock.patch.object(self_test, name, self.answer(name))
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(self_test, "append_event")
        self.journal = patch.start()
        self.addCleanup(patch.stop)

    def answer(self, name: str) -> Any:
        def call(*_arguments: object) -> Any:
            self.calls.append(name)
            return self.answers[name]

        return call

    def run_test(self) -> tuple[int, dict[str, Any]]:
        self.calls.clear()
        with redirect_stdout(io.StringIO()) as shown:
            status = self_test.manage_self_test(
                Path("/nonexistent"), Path("/nonexistent"), ["--json"]
            )
        report = json.loads(shown.getvalue())
        self.assertNotIn(MAC, shown.getvalue())
        self.assertNotIn(VPN, shown.getvalue())
        report["by_id"] = {item["id"]: item["status"] for item in report["checks"]}
        return status, report

    def test_a_closed_kill_switch_passes(self) -> None:
        status, report = self.run_test()
        self.assertEqual((status, report["result"]), (0, "pass"))
        self.assertEqual(set(report["by_id"].values()), {"pass"})
        self.assertNotIn("stop_stack_now", self.calls)

    def test_anything_that_gets_out_stops_the_stack_at_once(self) -> None:
        escaped = {**CLOSED, "interfaces": {"eth0": {"ipv4": "sent"}}}
        beside_tunnel = {**CLOSED, "route_address": "172.18.0.2"}
        for name, changes in {
            "packet": {"run_observer": escaped},
            "route": {"run_observer": beside_tunnel},
            "exit": {"mac_public_address": VPN},
            "torrent peers": {"torrent_peer_address": MAC},
        }.items():
            with self.subTest(name), mock.patch.dict(self.answers, changes):
                status, report = self.run_test()
                self.assertEqual((status, report["result"]), (1, "fail"))
                self.assertEqual(report["by_id"]["emergency_stop"], "pass")
                self.assertEqual(self.calls[-1], "stop_stack_now")
                self.assertNotIn("run_live_check", self.calls)

    def test_a_failed_stop_says_what_to_do(self) -> None:
        self.answers["stop_stack_now"] = False
        self.answers["mac_public_address"] = VPN
        status, report = self.run_test()
        self.assertEqual((status, report["by_id"]["emergency_stop"]), (1, "fail"))
        self.assertIn("stop --timeout 0", report["checks"][-1]["message"])

    def test_what_could_not_be_tried_is_never_a_pass(self) -> None:
        nothing_tried = {**CLOSED, "interfaces": {"eth0": {"ipv4": "error:ENODEV"}}}
        only_ipv6 = {
            **CLOSED,
            "interfaces": {"eth0": {"ipv4": "no-route", "ipv6": "blocked"}},
        }
        for name, changes in {
            "no container": {"run_observer": None},
            "no attempt over IPv4": {"run_observer": only_ipv6},
            "no attempt": {"run_observer": nothing_tried},
            "no interfaces": {"run_observer": {**CLOSED, "interfaces": {}}},
            "no tunnel": {"run_observer": {**CLOSED, "tunnel_address": None}},
            "no exit address": {"run_observer": {**CLOSED, "exit_ip": None}},
            "no address of the Mac": {"mac_public_address": None},
            "live check not completed": {"run_live_check": 2},
            "still connecting": {"run_live_check": 5},
        }.items():
            with self.subTest(name), mock.patch.dict(self.answers, changes):
                status, report = self.run_test()
                self.assertEqual((status, report["result"]), (2, "unknown"))
                self.assertNotIn("stop_stack_now", self.calls)

    def test_silent_or_outdated_torrent_peers_do_not_spoil_a_pass(self) -> None:
        for peers_see in (None, "203.0.113.99"):
            with self.subTest(peers_see=peers_see):
                self.answers["torrent_peer_address"] = peers_see
                status, report = self.run_test()
                self.assertEqual(status, 0)
                self.assertEqual(report["by_id"]["torrent_address"], "unknown")

    def test_the_result_is_kept_in_the_history_without_addresses(self) -> None:
        self.answers["mac_public_address"] = VPN
        self.run_test()
        self.journal.assert_called_once()
        self.assertNotIn(VPN, repr(self.journal.call_args))


class MacAddressTests(unittest.TestCase):
    def test_a_mac_with_ipv6_still_reports_its_ipv4_address(self) -> None:
        def echo(command: list[str], *_: object, **__: object) -> tuple[int, bytes]:
            return 0, (MAC if "-4" in command else "2001:db8::10").encode()

        with mock.patch.object(self_test, "run_bounded", echo):
            self.assertEqual(self_test.mac_public_address(Path("/nonexistent")), MAC)

    def test_no_usable_answer_is_no_address(self) -> None:
        for answer in ((0, b"2001:db8::10"), (0, b"<html>"), (0, b"\xff"), (22, b"")):
            with (
                self.subTest(answer),
                mock.patch.object(self_test, "run_bounded", return_value=answer),
            ):
                self.assertIsNone(
                    self_test.mac_public_address(Path("/nonexistent"))
                )


if __name__ == "__main__":
    unittest.main()
