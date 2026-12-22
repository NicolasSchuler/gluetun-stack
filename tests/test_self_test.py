"""`gluetun-stack self-test`: trying to get around the VPN on purpose."""

from __future__ import annotations

import errno
import importlib.util
import io
import json
import socket
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

import support
from gluetun_stack.cli import self_test
from gluetun_stack.errors import CommandTimeout

_OBSERVER_SPEC = importlib.util.spec_from_file_location(
    "gluetun_observer", support.REPO / "gluetun" / "observer.py"
)
assert _OBSERVER_SPEC is not None and _OBSERVER_SPEC.loader is not None
OBSERVER = importlib.util.module_from_spec(_OBSERVER_SPEC)
_OBSERVER_SPEC.loader.exec_module(OBSERVER)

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

    def test_live_check_safety_failure_triggers_emergency_stop(self) -> None:
        self.answers["run_live_check"] = 1
        status, report = self.run_test()
        self.assertEqual((status, report["result"]), (1, "fail"))
        self.assertEqual(report["by_id"]["live_check"], "fail")
        self.assertEqual(report["by_id"]["emergency_stop"], "pass")
        self.assertIn("stop_stack_now", self.calls)

    def test_live_check_unconfirmed_leak_retries_stop(self) -> None:
        self.answers["run_live_check"] = 4
        status, report = self.run_test()
        self.assertEqual((status, report["result"]), (1, "fail"))
        self.assertEqual(report["by_id"]["emergency_stop"], "pass")
        self.assertIn("stop_stack_now", self.calls)


class ObserverTests(unittest.TestCase):
    def _make_fake_socket(
        self,
        *,
        create_err: int | None = None,
        setsockopt_err: int | None = None,
        sendto_err: int | None = errno.EPERM,
    ) -> Any:
        class _FakeSocket:
            def __init__(self, _family: int, socktype: int) -> None:
                if create_err is not None:
                    raise PermissionError(create_err, "socket denied")
                self._socktype = socktype

            def __enter__(self) -> _FakeSocket:
                return self

            def __exit__(self, *_exc: object) -> None:
                return None

            def setsockopt(self, *_args: object) -> None:
                if setsockopt_err is not None:
                    raise PermissionError(setsockopt_err, "denied")

            def sendto(self, _data: bytes, _addr: object) -> int:
                if sendto_err is not None:
                    raise OSError(sendto_err, "sendto")
                return 1

        return _FakeSocket

    def test_socket_and_setsockopt_eperm_are_errors_never_blocked(self) -> None:
        for label, kwargs in (
            ("socket", {"create_err": errno.EPERM}),
            ("setsockopt", {"setsockopt_err": errno.EPERM}),
        ):
            with self.subTest(label):
                fake = self._make_fake_socket(**kwargs)
                with mock.patch.object(OBSERVER.socket, "socket", fake):
                    outcome = OBSERVER.send_around_tunnel(
                        "eth0", socket.AF_INET, "198.51.100.77"
                    )
                self.assertEqual(outcome, "error:EPERM")
                verdict = self_test.judge_kill_switch(
                    {"interfaces": {"eth0": {"ipv4": outcome, "ipv6": "no-route"}}}
                )
                self.assertEqual(verdict["status"], "unknown")

    def test_sendto_eperm_is_blocked_and_sendto_success_is_sent(self) -> None:
        blocked = self._make_fake_socket(sendto_err=errno.EPERM)
        with mock.patch.object(OBSERVER.socket, "socket", blocked):
            self.assertEqual(
                OBSERVER.send_around_tunnel("eth0", socket.AF_INET, "198.51.100.77"),
                "blocked",
            )
        sent = self._make_fake_socket(sendto_err=None)
        with mock.patch.object(OBSERVER.socket, "socket", sent):
            self.assertEqual(
                OBSERVER.send_around_tunnel("eth0", socket.AF_INET, "198.51.100.77"),
                "sent",
            )

    def test_public_ipv4_rejects_private_addresses_and_redirects(self) -> None:
        class _Resp:
            def __init__(self, body: bytes) -> None:
                self._body = body

            def __enter__(self) -> _Resp:
                return self

            def __exit__(self, *_exc: object) -> None:
                return None

            def read(self, _limit: int) -> bytes:
                return self._body

        for private_ip in (b"127.0.0.1\n", b"10.2.0.2\n", b"192.168.1.5\n"):
            fake_opener = mock.Mock()
            fake_opener.open.return_value = _Resp(private_ip)
            with (
                self.subTest(private_ip=private_ip),
                mock.patch.object(
                    OBSERVER.urllib.request, "build_opener", return_value=fake_opener
                ),
            ):
                self.assertIsNone(OBSERVER.public_ipv4("https://api.ipify.org"))

        handler = OBSERVER._NoRedirectHandler()
        with self.assertRaises(ValueError):
            handler.redirect_request(
                mock.Mock(), None, 302, "Found", {}, "http://127.0.0.1:8080/api/v2"
            )


class SelfTestHardeningTests(unittest.TestCase):
    def test_run_observer_removes_container_by_cidfile_on_timeout(self) -> None:
        calls: list[list[str]] = []

        def fake_run_bounded(
            cmd: list[str], *_args: object, **_kwargs: object
        ) -> tuple[int, bytes]:
            calls.append(cmd)
            if "run" in cmd:
                cid_idx = cmd.index("--cidfile") + 1
                Path(cmd[cid_idx]).write_text("observer-cid-123\n", encoding="utf-8")
                raise CommandTimeout("timed out")
            return 0, b""

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(
                self_test, "pinned_engine_cmd", return_value=(["docker"], {})
            ),
            mock.patch.object(
                self_test, "find_service_container_id", return_value="gluetun-1"
            ),
            mock.patch.object(self_test, "run_bounded", fake_run_bounded),
        ):
            state_dir = Path(tmp)
            result = self_test.run_observer(support.REPO, state_dir)

        self.assertIsNone(result)
        self.assertTrue(any("--init" in c and "--cidfile" in c for c in calls))
        self.assertTrue(
            any(c == ["docker", "rm", "-f", "observer-cid-123"] for c in calls), calls
        )

    def test_stop_stack_now_stops_containers_even_when_stop_script_fails(self) -> None:
        stopped_cids: list[str] = []

        def fake_run_bounded(
            cmd: list[str], *_args: object, **_kwargs: object
        ) -> tuple[int, bytes]:
            if "stop" in cmd:
                stopped_cids.append(cmd[-1])
                return 0, b""
            if "ps" in cmd:
                return 0, b"extra-cid\n"
            return 0, b""

        def fake_find(_cmd: list[str], _env: dict[str, str], svc: str) -> str:
            return {"qbittorrent": "qbt-cid", "gluetun": "glu-cid"}.get(svc, "")

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(
                self_test, "pinned_engine_cmd", return_value=(["docker"], {})
            ),
            mock.patch.object(self_test, "find_service_container_id", fake_find),
            mock.patch.object(self_test, "run_bounded", fake_run_bounded),
            mock.patch.object(
                self_test.subprocess,
                "run",
                return_value=mock.Mock(returncode=1),
            ),
        ):
            ok = self_test.stop_stack_now(support.REPO, Path(tmp))

        self.assertFalse(ok)
        self.assertEqual(stopped_cids, ["qbt-cid", "glu-cid", "extra-cid"])

    def test_self_test_persists_leak_status_for_confirmed_and_unconfirmed_stop(
        self,
    ) -> None:
        for stop_ok, expected_code in ((True, 3), (False, 4)):
            with (
                self.subTest(stop_ok=stop_ok),
                tempfile.TemporaryDirectory() as tmp,
            ):
                state_dir = Path(tmp)
                (state_dir / ".env").write_text(
                    "VPN_MODE=port-forwarding\n", encoding="utf-8"
                )
                with (
                    mock.patch.object(
                        self_test,
                        "run_observer",
                        return_value={
                            **CLOSED,
                            "interfaces": {"eth0": {"ipv4": "sent"}},
                        },
                    ),
                    mock.patch.object(
                        self_test, "mac_public_address", return_value=MAC
                    ),
                    mock.patch.object(
                        self_test, "torrent_peer_address", return_value=VPN
                    ),
                    mock.patch.object(
                        self_test, "stop_stack_now", return_value=stop_ok
                    ),
                    mock.patch.object(
                        self_test.safety_alerts, "send_safety_alert"
                    ) as mock_alert,
                ):
                    report = self_test.self_test(support.REPO, state_dir)

                self.assertEqual(report["result"], "fail")
                status_data = json.loads(
                    (state_dir / ".monitor" / "status.json").read_text(encoding="utf-8")
                )
                self.assertEqual(status_data["state"], "leak")
                self.assertEqual(
                    status_data["monitor"]["last_exit_code"], expected_code
                )
                mock_alert.assert_called_once()


class MacAddressTests(unittest.TestCase):
    def test_a_mac_with_ipv6_still_reports_its_ipv4_address(self) -> None:
        def echo(command: list[str], *_: object, **__: object) -> tuple[int, bytes]:
            return 0, (MAC if "-4" in command else "2001:db8::10").encode()

        with mock.patch.object(self_test, "run_bounded", echo):
            self.assertEqual(self_test.mac_public_address(Path("/nonexistent")), MAC)

    def test_no_usable_answer_is_no_address(self) -> None:
        for answer in (
            (0, b"2001:db8::10"),
            (0, b"127.0.0.1"),
            (0, b"10.2.0.2"),
            (0, b"<html>"),
            (0, b"\xff"),
            (22, b""),
        ):
            with (
                self.subTest(answer),
                mock.patch.object(self_test, "run_bounded", return_value=answer),
            ):
                self.assertIsNone(
                    self_test.mac_public_address(Path("/nonexistent"))
                )

    def test_unsafe_or_empty_echo_urls_fail_closed(self) -> None:
        for line in (
            "IP_CHECK_URL=\n",
            "IP_CHECK_URL=https://127.0.0.1/ip\n",
            "IP_CHECK_URL=https://user:pass@api.ipify.org\n",
            "HOST_IP_CHECK_URL=https://internal.local/ip\n",
        ):
            with self.subTest(line=line), tempfile.TemporaryDirectory() as tmp:
                state_dir = Path(tmp)
                (state_dir / ".env").write_text(line, encoding="utf-8")
                with mock.patch.object(
                    self_test, "run_bounded"
                ) as mock_run:
                    self.assertIsNone(self_test.mac_public_address(state_dir))
                    mock_run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
