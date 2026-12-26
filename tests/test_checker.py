"""check-connection.sh: verdicts, unmade checks, leak shutdown."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import time
import unittest
from typing import ClassVar

from support import (
    JOURNAL,
    REPO,
    CheckerFixture,
    CheckerRun,
    ScriptTestCase,
    copy_project_files,
    install_fake_podman,
    write_executable,
)

# support puts lib/ on sys.path, so the package imports must follow it.
# isort: split
from gluetun_stack import qbt_policy as QBT_POLICY
from gluetun_stack import status_report as STATUS_REPORT
from gluetun_stack import vpn_proxy as VPN_PROXY


class CheckerTests(CheckerFixture):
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

    def test_matching_vm_address_stops_every_container(self) -> None:
        # A VM attached straight to the LAN (Colima's bridged network address)
        # bypasses a host VPN: the Mac then reports the host VPN's address, and
        # only the VM-side baseline can recognise a leak out of the VM.
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_HOST_IP="198.51.100.10",
            FAKE_ENGINE_IP="192.0.2.44",
            FAKE_VPN_IP="192.0.2.44",
        )
        self.assert_emergency_shutdown(run)
        self.assertIn("container VM's own public address", run.result.stderr)

    def test_the_vm_baseline_is_an_isolated_throwaway_container(self) -> None:
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_HOST_IP="198.51.100.10",
            FAKE_ENGINE_IP="192.0.2.44",
        )
        self.assertEqual(run.result.returncode, 0, run.result.stderr)
        self.assertIn("differs from the container VM", run.result.stdout)
        runs = [call for call in run.podman_calls if call and call[0] == "run"]
        self.assertEqual(len(runs), 1, run.podman_calls)
        call = runs[0]
        # The running Gluetun image, never a pull, and nothing the stack has:
        # no capabilities, mounts, network override, or Compose labels.
        image = call.index("sha256:fake-gluetun")
        options = call[:image]
        for expected in ("--rm", "--pull=never", "--read-only"):
            self.assertIn(expected, options)
        self.assertEqual(options[options.index("--cap-drop") + 1], "ALL")
        self.assertEqual(
            options[options.index("--security-opt") + 1], "no-new-privileges"
        )
        self.assertEqual(options[options.index("--user") + 1], "65534:65534")
        self.assertEqual(options[options.index("--entrypoint") + 1], "timeout")
        for absent in (
            "--network",
            "--net",
            "-v",
            "--volume",
            "--mount",
            "--label",
            "-l",
            "--privileged",
            "--cap-add",
        ):
            self.assertNotIn(absent, options)
        probe = call[image + 1 :]
        self.assertEqual(probe[:4], ["-k", "2", "25", "wget"])
        self.assertIn("-4", probe)
        self.assertEqual(probe[probe.index("-t") + 1], "1")
        self.assertIn("--max-redirect=0", probe)
        self.assertEqual(probe[-1], "https://api.ipify.org")
        # The VM's address stays behind SHOW_IPS like the Mac's.
        self.assertNotIn("192.0.2.44", run.result.stdout + run.result.stderr)
        shown = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", FAKE_ENGINE_IP="192.0.2.44", SHOW_IPS="1"
        )
        self.assertIn("Mac IP (no VPN):   198.51.100.10", shown.result.stdout)
        self.assertIn("VM IP (no VPN):    192.0.2.44", shown.result.stdout)

    def test_an_unmeasured_vm_address_is_an_unmade_check(self) -> None:
        for extra in (
            {"FAKE_ENGINE_IPV4_EXIT": "1"},
            {"FAKE_ENGINE_IP": "2001:db8::1"},
            {"FAKE_ENGINE_IP": "192.000.2.44"},
            {"FAKE_GLUETUN_IMAGE": ""},
        ):
            with self.subTest(**extra):
                project = self.checker_project()
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080", project=project, **extra
                )
                self.assertEqual(run.result.returncode, 2, run.result.stderr)
                self.assertIn("container VM", run.result.stderr)
                self.assertNotIn("stop", [call[0] for call in run.podman_calls if call])
                event = JOURNAL.read_events(project)[-1]
                self.assertTrue(
                    any(
                        kind == "UNKNOWN" and "container VM" in msg
                        for kind, msg in event.get("checks", [])
                    ),
                    event,
                )
        # The baseline runs after the Mac comparison, so failing to measure it
        # never hides a leak that comparison already proves.
        leak = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_HOST_IP="198.51.100.10",
            FAKE_VPN_IP="198.51.100.10",
            FAKE_ENGINE_IPV4_EXIT="1",
        )
        self.assert_emergency_shutdown(leak)

    def test_emergency_stop_survives_a_failed_endpoint_recheck(self) -> None:
        # The IDs come from the verified engine moments earlier; a metadata
        # failure at the moment of the leak verdict must not leave it running.
        marker = self.temporary_directory() / "metadata-broken"
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_HOST_IP="198.51.100.10",
            FAKE_VPN_IP="198.51.100.10",
            FAKE_METADATA_FAILS_AFTER_ECHO=str(marker),
        )
        output = run.result.stdout + run.result.stderr
        self.assertEqual(run.result.returncode, 3, output)
        self.assertIn("STOPPED", run.result.stderr)
        stops = [call for call in run.podman_calls if call and call[0] == "stop"]
        self.assertEqual(len(stops), 1, run.podman_calls)
        self.assertEqual(stops[0][-4:], ["0", "qbt-id", "sync-id", "gluetun-id"])
        # Compose removal still re-verifies the endpoint and is only warned
        # about; the containers are already stopped.
        self.assertIn("Compose removal did not complete", run.result.stderr)

    def test_a_leak_that_cannot_be_stopped_exits_4(self) -> None:
        # Both bounded attempts on the original endpoint fail. The verdict stands,
        # and the caller (startup or the monitor) must fall back to teardown.
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_HOST_IP="198.51.100.10",
            FAKE_VPN_IP="198.51.100.10",
            FAKE_STOP_FAIL_ID="qbt-id",
        )
        self.assertEqual(run.result.returncode, 4, run.result.stderr)
        self.assertIn("LEAK", run.result.stderr)
        self.assertIn("could not stop every container", run.result.stderr)
        stops = [call for call in run.podman_calls if call and call[0] == "stop"]
        self.assertEqual(len(stops), 2, run.podman_calls)
        self.assertFalse(any("down" in call for call in run.podman_calls))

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

    def test_an_ipv6_leak_that_cannot_be_stopped_exits_4(self) -> None:
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_IPV6_ROUTES="default via fe80::1 dev eth0",
            FAKE_VPN_IPV6="2001:db8::1",
            FAKE_STOP_FAIL_ID="qbt-id",
        )
        self.assertEqual(run.result.returncode, 4, run.result.stderr)

    def checker_project(self):
        project = self.temporary_directory() / "project"
        project.mkdir()
        copy_project_files(project, "check-connection.sh", "stack-compose.sh")
        (project / ".env").write_text("TZ=Europe/Berlin\n")
        return project

    def test_every_check_leaves_a_record_and_a_leak_stays_visible(self) -> None:
        project = self.checker_project()
        run = self.run_connection_checker("8080/tcp -> 127.0.0.1:8080", project=project)
        self.assertEqual(run.result.returncode, 0, run.result.stderr)
        passed = JOURNAL.read_events(project)[-1]
        self.assertEqual((passed["event"], passed["exit"]), ("check", 0))
        self.assertEqual(passed["trigger"], "manual check")
        kinds = {kind for kind, _ in passed["checks"]}
        self.assertEqual(kinds, {"PASS"}, passed["checks"])
        printed = [
            line
            for line in run.result.stdout.splitlines()
            # Docker's preflight names the target before the checks begin.
            if line[:6] == "PASS: " and "selected Docker context" not in line
        ]
        self.assertEqual(len(passed["checks"]), len(printed), printed)
        self.assertFalse((project / ".monitor/status.json").exists())

        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            project=project,
            FAKE_VPN_IP="198.51.100.10",
            SHOW_IPS="1",
        )
        self.assertEqual(run.result.returncode, 3, run.result.stderr)
        leak = JOURNAL.read_events(project)[-1]
        self.assertIn("equals the Mac's public address", leak["reason"])
        status = json.loads((project / ".monitor/status.json").read_text())
        self.assertEqual(status["state"], "leak")
        alert = status["last_alert"]["message"]
        self.assertIn("equals the Mac's public address", alert)
        for path in (project / ".monitor").glob("history-*.jsonl"):
            self.assertNotIn("198.51.100.10", path.read_text())

    def test_a_leak_during_startup_stays_visible(self) -> None:
        # Startup asks for a report to hand to the monitor, but no monitor is
        # running yet that would record a leak.
        project = self.checker_project()
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            project=project,
            FAKE_VPN_IP="198.51.100.10",
            STACK_CHECK_TRIGGER="startup",
            STACK_CHECKER_REPORT_FILE=str(project / "report.json"),
        )
        self.assertEqual(run.result.returncode, 3, run.result.stderr)
        status = json.loads((project / ".monitor/status.json").read_text())
        self.assertEqual(status["state"], "leak")

    def test_an_unusable_history_cannot_change_a_leak_verdict(self) -> None:
        project = self.checker_project()
        (project / ".monitor").mkdir(mode=0o700)
        (project / ".monitor/history.lock").symlink_to(project / "elsewhere")
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", project=project, FAKE_VPN_IP="198.51.100.10"
        )
        self.assert_emergency_shutdown(run)
        self.assertFalse((project / "elsewhere").exists())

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
        # An echo service that answers the IPv4 probe with an IPv6 address is
        # an unmade check. With an IPv6 path out of the namespace, that must
        # not hide the leak itself: the IPv6 assertion runs first and decides.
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
        # A socket elsewhere is a verdict (exit 1); no socket, or no tun0, is
        # the absence of traffic and reports not ready (exit 5).
        cases = (
            ({"FAKE_BT_LISTEN_ADDRESS": "0.0.0.0"}, "bound on 0.0.0.0, not tun0", 1),
            ({"FAKE_BT_LISTEN_ADDRESS": ""}, "listens on qBittorrent's port 6881", 5),
            ({"FAKE_TUN0_ADDRESS": ""}, "tun0 does not exist", 5),
        )
        for overrides, expected, status in cases:
            with self.subTest(**overrides):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    LISTEN_RECHECK_SECONDS="0",
                    **overrides,
                )
                self.assertEqual(
                    run.result.returncode, status, run.result.stdout + run.result.stderr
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
            ("FAKE_HOST_IP", "198.51.\n100.10"),
            ("FAKE_HOST_IP", "--help"),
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
                self.assertNotIn("stop", [call[0] for call in run.podman_calls])

    def test_namespace_mismatch_and_unreadable_namespace_have_distinct_verdicts(self):
        mismatch = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_NAMESPACES=json.dumps({"sync-id": "net:[4026532345]"}),
        )
        self.assertEqual(mismatch.result.returncode, 1, mismatch.result.stderr)
        self.assertIn(
            "does not share Gluetun's network namespace", mismatch.result.stderr
        )
        self.assertFalse(mismatch.curl_calls)

        unreadable = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", FAKE_NAMESPACE_FAILURE="qbt-id"
        )
        self.assertEqual(unreadable.result.returncode, 2, unreadable.result.stderr)
        self.assertIn("could not read the network namespace", unreadable.result.stderr)

    def test_stopped_service_stays_visible_to_the_checker(self):
        state = self.temporary_directory() / "state.json"
        state.write_text(json.dumps({"sync-id": {"running": False}}))
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", FAKE_INSPECT_STATE_FILE=str(state)
        )
        self.assert_not_ready(run, "container sync-id is not running")
        listing = next(c for c in run.podman_calls if c[0] == "compose" and "ps" in c)
        self.assertIn("-a", listing)
        self.assertIn("--no-trunc", listing)

    def test_unavailable_echo_does_not_hide_observed_local_violations(self):
        for overrides, expected in (
            ({"FAKE_PREFERENCES": '{"autorun_enabled": true}'}, "autorun_enabled"),
            (
                {"FAKE_TUN0_ADDRESS": "", "FAKE_BT_LISTEN_ADDRESS": "0.0.0.0"},
                "bound on 0.0.0.0",
            ),
        ):
            with self.subTest(**overrides):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080", FAKE_HOST_IPV4_EXIT="28", **overrides
                )
                self.assertEqual(run.result.returncode, 1, run.result.stderr)
                self.assertIn(expected, run.result.stderr)

    def test_env_file_ip_check_url_sticks_and_an_export_wins(self) -> None:
        # IP_CHECK_URL recorded in .env applies to every run without a prefix,
        # while an exported variable still wins for one invocation — the same
        # precedence Compose gives the shell over .env. The built-in default
        # holds when neither has it.
        project = self.temporary_directory() / "project"
        project.mkdir()
        copy_project_files(project, "check-connection.sh", "stack-compose.sh")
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

        # HOST_IP_CHECK_URL splits Mac + VM legs from the VPN tunnel leg.
        env_file.write_text("HOST_IP_CHECK_URL=https://host-only.example/ip\n")
        split = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", project=project
        )
        self.assertEqual(split.result.returncode, 0, split.result.stderr)
        self.assertIn("https://host-only.example/ip", public_ip_call(split))
        vpn_wgets = [
            " ".join(c)
            for c in split.podman_calls
            if c[:2] == ["exec", "gluetun-id"] and "wget" in c
        ]
        vm_wgets = [
            " ".join(c)
            for c in split.podman_calls
            if c[:1] == ["run"] and "wget" in c
        ]
        self.assertTrue(
            any(
                "https://api.ipify.org" in c and "host-only" not in c
                for c in vpn_wgets
            ),
            vpn_wgets,
        )
        self.assertTrue(
            any("https://host-only.example/ip" in c for c in vm_wgets),
            vm_wgets,
        )

        empty_host = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            project=project,
            HOST_IP_CHECK_URL="",
        )
        self.assertEqual(empty_host.result.returncode, 2, empty_host.result.stderr)
        self.assertIn("HOST_IP_CHECK_URL is explicitly empty", empty_host.result.stderr)
    def test_exit_address_is_identified_against_the_proton_catalog(self) -> None:
        catalog = self.temporary_directory() / "servers.json"
        catalog.write_text(
            json.dumps(
                {
                    "version": 1,
                    "protonvpn": {
                        "version": 1,
                        "timestamp": 1700000000,
                        "servers": [
                            {
                                "vpn": "wireguard",
                                "country": "Switzerland",
                                "server_name": "CH#1",
                                "ips": ["203.0.113.20"],
                            }
                        ],
                    },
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
        catalog = self.temporary_directory() / "servers.json"
        catalog.write_text(
            json.dumps(
                {
                    "version": 1,
                    "protonvpn": {
                        "servers": [{"country": "Chile", "ips": ["192.0.2.7"]}]
                    },
                }
            )
        )
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            PROTON_CATALOG_PATH=str(catalog),
        )
        self.assertEqual(run.result.returncode, 0, run.result.stderr)
        self.assertIn("does not list the exit address", run.result.stdout)

    def test_explicitly_empty_echo_url_is_unknown(self):
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", IP_CHECK_URL="",
        )
        self.assertEqual(run.result.returncode, 2, run.result.stderr)
        self.assertTrue(all("-w" in args for args in run.curl_calls))


    # --- not ready (exit 5): fail-closed or mid-transition, never a verdict --

    def assert_not_ready(self, run: CheckerRun, expected: str) -> None:
        output = run.result.stdout + run.result.stderr
        self.assertEqual(run.result.returncode, 5, output)
        self.assertIn("NOT READY", run.result.stderr)
        self.assertIn(expected, run.result.stderr)
        self.assertNotIn("stop", [call[0] for call in run.podman_calls if call])

    def test_a_qbittorrent_parked_on_lo_is_not_ready(self) -> None:
        # The port-forward down command parks qBittorrent on lo, port 0, while
        # Gluetun reconnects, and qBittorrent then reports random_port=true
        # (its API derives that from port 0), as the 2026-10-11 Colima run saw.
        # Under the monitor an exit 1 here would tear down a stack that was
        # fail-closed and seconds from recovering.
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_PREFERENCES=json.dumps(
                {
                    "current_network_interface": "lo",
                    "listen_port": 0,
                    "random_port": True,
                }
            ),
        )
        self.assert_not_ready(run, "parked on lo")

    def test_parking_excuses_only_the_random_port_it_implies(self) -> None:
        for overrides, expected in (
            # Another unsafe setting while parked is still a verdict.
            (
                {
                    "current_network_interface": "lo",
                    "listen_port": 0,
                    "random_port": True,
                    "upnp": True,
                },
                "qBittorrent preference upnp",
            ),
            # Random-port operation on the tunnel is not parking.
            (
                {"listen_port": 0, "random_port": True},
                "qBittorrent preference random_port",
            ),
        ):
            with self.subTest(**overrides):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    FAKE_PREFERENCES=json.dumps(overrides),
                )
                self.assertEqual(run.result.returncode, 1, run.result.stderr)
                self.assertIn(expected, run.result.stderr)
                self.assertNotIn("NOT READY", run.result.stderr)

    def test_an_unhealthy_or_stopped_gluetun_is_not_ready(self) -> None:
        state = self.temporary_directory() / "state.json"
        for container_state, expected in (
            ({"health": "starting"}, "Gluetun health is 'starting'"),
            ({"running": False}, "container gluetun-id is not running"),
        ):
            with self.subTest(**container_state):
                state.write_text(json.dumps({"gluetun-id": container_state}))
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    FAKE_INSPECT_STATE_FILE=str(state),
                )
                self.assert_not_ready(run, expected)

    def test_another_interface_is_still_a_failed_check(self) -> None:
        # Only lo is the fail-closed parking spot; an empty interface means
        # "any", and eth0 is the path the kill switch exists to close.
        for interface in ("", "eth0"):
            with self.subTest(interface=interface):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    FAKE_PREFERENCES=json.dumps(
                        {"current_network_interface": interface}
                    ),
                )
                self.assertEqual(run.result.returncode, 1, run.result.stderr)
                self.assertIn("expected 'tun0'", run.result.stderr)

    # --- port-forwarding mode, the default ------------------------------------

    PORT_FORWARDING_ENV: ClassVar[str] = json.dumps({
        "VPN_PORT_FORWARDING": "on",
        "PORT_FORWARD_ONLY": "on",
        "SECURE_CORE_ONLY": "off",
    })

    def test_port_forwarding_mode_passes_when_the_ports_agree(self) -> None:
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_GLUETUN_ENV=self.PORT_FORWARDING_ENV,
            FAKE_FORWARDED_PORT="6881\n",
            VPN_MODE="port-forwarding",
        )
        self.assertEqual(run.result.returncode, 0, run.result.stderr)
        self.assertIn("synchronized to Proton's forwarded port", run.result.stdout)

    def test_an_unapplied_forwarded_port_is_not_ready(self) -> None:
        for forwarded, expected in (
            ("51413", "Gluetun forwards 51413"),
            ("0", "not been assigned a forwarded port"),
            ("", "not been assigned a forwarded port"),
        ):
            with self.subTest(forwarded=forwarded):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    FAKE_GLUETUN_ENV=self.PORT_FORWARDING_ENV,
                    FAKE_FORWARDED_PORT=forwarded,
                )
                self.assert_not_ready(run, expected)

    def test_the_mode_assertion_rejects_a_different_running_mode(self) -> None:
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", VPN_MODE="port-forwarding"
        )
        self.assertEqual(run.result.returncode, 1, run.result.stderr)
        self.assertIn("expected port-forwarding", run.result.stderr)

    def test_an_exit_country_outside_the_selection_is_warned_about(self) -> None:
        catalog = self.temporary_directory() / "servers.json"
        catalog.write_text(
            json.dumps(
                {
                    "version": 1,
                    "protonvpn": {
                        "servers": [
                            {
                                "country": "Chile",
                                "server_name": "CL#3",
                                "ips": ["203.0.113.20"],
                            }
                        ]
                    },
                }
            )
        )
        for mode_env, expected in (
            ({}, "WARN: the exit server is in Chile"),
            ({"SECURE_CORE_ONLY": "on"}, "expected in Secure Core"),
        ):
            with self.subTest(**mode_env):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    PROTON_CATALOG_PATH=str(catalog),
                    FAKE_GLUETUN_ENV=json.dumps(
                        {"SERVER_COUNTRIES": "Switzerland, Japan", **mode_env}
                    ),
                )
                self.assertEqual(run.result.returncode, 0, run.result.stderr)
                self.assertIn(expected, run.result.stderr)

    # --- qBittorrent's running safety settings --------------------------------

    def _assert_dangerous_runtime_preferences(
        self, pairs: tuple[tuple[str, object], ...]
    ) -> None:
        # Changed in the Web UI these apply at once; the config-file check at
        # startup would only notice on the next start.
        for key, value in pairs:
            with self.subTest(key=key):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    FAKE_PREFERENCES=json.dumps({key: value}),
                )
                self.assertEqual(run.result.returncode, 1, run.result.stderr)
                self.assertIn(f"qBittorrent preference {key}", run.result.stderr)
                self.assertNotIn(
                    "stop", [call[0] for call in run.podman_calls if call]
                )

    def test_dangerous_webui_and_binding_preferences_fail_the_check(self) -> None:
        self._assert_dangerous_runtime_preferences(
            (
                ("autorun_enabled", True),
                ("autorun_on_torrent_added_enabled", True),
                ("bypass_auth_subnet_whitelist_enabled", True),
                ("web_ui_reverse_proxy_enabled", True),
                ("current_network_interface", "tun\n0"),
                ("listen_port", "6881"),
            )
        )

    def test_dangerous_privacy_and_discovery_preferences_fail_the_check(self) -> None:
        self._assert_dangerous_runtime_preferences(
            (
                ("listen_port", 6881.0),
                ("anonymous_mode", False),
                ("lsd", True),
                ("encryption", 0),
                ("upnp", True),
            )
        )

    def test_a_missing_safety_preference_is_an_unmade_check(self) -> None:
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_PREFERENCES=json.dumps({"autorun_enabled": None}),
        )
        self.assertEqual(run.result.returncode, 2, run.result.stderr)

    def test_an_empty_tracker_list_is_a_warning_not_a_verdict(self) -> None:
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_PREFERENCES=json.dumps({"add_trackers": ""}),
        )
        self.assertEqual(run.result.returncode, 0, run.result.stderr)
        self.assertIn("no automatic tracker list yet", run.result.stderr)

    # --- transport ------------------------------------------------------------

    def test_plain_http_echo_urls_are_never_probed(self) -> None:
        for variable in ("IP_CHECK_URL", "HOST_IP_CHECK_URL", "IPV6_CHECK_URL"):
            with self.subTest(variable=variable):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    **{variable: "http://ip.example/"},
                )
                self.assertEqual(run.result.returncode, 2, run.result.stderr)
                self.assertIn("must be an https:// URL", run.result.stderr)
                for call in run.curl_calls + run.podman_calls:
                    self.assertNotIn("http://ip.example/", call)

    def test_every_probe_is_bounded_and_pinned_to_its_family(self) -> None:
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_IPV6_ROUTES="default via fe80::1 dev eth0",
            FAKE_VPN_IPV6="error: no answer",
        )
        self.assertEqual(run.result.returncode, 2, run.result.stderr)
        wget_calls = [call for call in run.podman_calls if "wget" in call]
        self.assertTrue(wget_calls)
        for call in wget_calls:
            # GNU wget retries twenty times by default.
            self.assertIn("-t", call)
            self.assertEqual(call[call.index("-t") + 1], "1")
            self.assertIn("--max-redirect=0", call)
            self.assertIn("timeout", call)
            self.assertIn("--no-proxy", call)
            self.assertIn("--no-config", call)
        ipv6 = next(call for call in wget_calls if call[-1] == "https://api6.ipify.org")
        self.assertIn("-6", ipv6)

        passing = self.run_connection_checker("8080/tcp -> 127.0.0.1:8080")
        passing_wget = [c for c in passing.podman_calls if "wget" in c]
        for call in passing_wget:
            self.assertEqual(call[call.index("-t") + 1], "1")
            self.assertIn("timeout", call)
            self.assertIn("--no-proxy", call)
        # The namespace's probe; the VM-side baseline is a separate `run`.
        ipv4 = [
            c for c in passing_wget if c[0] == "exec" and c[-1].startswith("https")
        ]
        self.assertEqual(len(ipv4), 1)
        self.assertIn("-4", ipv4[0])
        host = next(args for args in passing.curl_calls if "-w" not in args)
        self.assertEqual(host[host.index("--proto") + 1], "=https")
        self.assertEqual(host[host.index("--proto-redir") + 1], "=https")

    def test_webui_auth_bypass_fails_after_leak_checks_and_000_is_unknown(self) -> None:
        # Web UI returning 200 (auth bypass) must fail (exit 1), but leak checks
        # still run first so a concurrent leak triggers emergency shutdown (exit 3).
        bypass = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", FAKE_WEBUI_STATUS="200"
        )
        self.assertEqual(bypass.result.returncode, 1, bypass.result.stderr)
        self.assertIn("returned HTTP 200, expected 403", bypass.result.stderr)

        bypass_with_leak = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_WEBUI_STATUS="200",
            FAKE_HOST_IP="198.51.100.10",
            FAKE_VPN_IP="198.51.100.10",
        )
        self.assert_emergency_shutdown(bypass_with_leak)

        unresponsive = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_WEBUI_STATUS="000",
            FAKE_WEBUI_EXIT="7",
        )
        self.assertEqual(unresponsive.result.returncode, 2, unresponsive.result.stderr)
        self.assertIn("did not answer a probe from the Mac", unresponsive.result.stderr)

    def test_leak_takes_precedence_over_qbittorrent_failure_or_not_ready(self) -> None:
        for overrides in (
            {"FAKE_PREFERENCES": json.dumps({"autorun_enabled": True})},
            {
                "FAKE_PREFERENCES": json.dumps(
                    {
                        "current_network_interface": "lo",
                        "listen_port": 0,
                        "random_port": True,
                    }
                )
            },
        ):
            with self.subTest(**overrides):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    FAKE_HOST_IP="198.51.100.10",
                    FAKE_VPN_IP="198.51.100.10",
                    **overrides,
                )
                self.assert_emergency_shutdown(run)

    def test_rootful_podman_and_empty_ipv6_url_and_port_file_edges(self) -> None:
        bad_runtime = (
            {"FAKE_INFO_OS": "windows"}
            if os.environ.get("TEST_CONTAINER_ENGINE") == "docker"
            else {"FAKE_INFO_ROOTLESS": "false"}
        )
        rootful = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", **bad_runtime
        )
        self.assertEqual(rootful.result.returncode, 1, rootful.result.stderr)
        self.assertIn("violates the runtime requirements", rootful.result.stderr)

        skip_v6 = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", IPV6_CHECK_URL=""
        )
        self.assertEqual(skip_v6.result.returncode, 0, skip_v6.result.stderr)
        self.assertIn("SKIP: IPv6 egress check disabled", skip_v6.result.stdout)

        missing_port = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_GLUETUN_ENV=self.PORT_FORWARDING_ENV,
            FAKE_FORWARDED_PORT_MISSING="1",
        )
        # The hook has already run, so waiting longer cannot produce the file.
        self.assert_not_ready(missing_port, "may have dropped the file")

        unreadable_port = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_GLUETUN_ENV=self.PORT_FORWARDING_ENV,
            FAKE_FORWARDED_PORT_EXIT="1",
        )
        self.assertEqual(
            unreadable_port.result.returncode, 2, unreadable_port.result.stderr
        )

    def test_mid_check_stopped_gluetun_on_empty_ports_is_not_ready(self) -> None:
        state_file = self.temporary_directory() / "state.json"
        # First 4 inspect calls (DNS/env/running/health) see running=True; after that
        # Gluetun stops right before `port` returns empty output.
        state_file.write_text(json.dumps({"gluetun-id": {"running": False}}))
        counter = self.temporary_directory() / "inspect.count"
        run = self.run_connection_checker(
            "",
            FAKE_INSPECT_STATE_AFTER_FILE=str(state_file),
            FAKE_INSPECT_MUTATE_AFTER="5",
            FAKE_INSPECT_COUNTER=str(counter),
        )
        self.assert_not_ready(run, "container gluetun-id is not running")

    def test_invalid_listen_port_and_leading_dash_image_are_rejected(self) -> None:
        bad_port = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_PREFERENCES=json.dumps({"listen_port": 70000}),
        )
        self.assertEqual(bad_port.result.returncode, 1, bad_port.result.stderr)

        bad_image = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", FAKE_GLUETUN_IMAGE="--privileged"
        )
        self.assertEqual(bad_image.result.returncode, 2, bad_image.result.stderr)
        self.assertIn("invalid image", bad_image.result.stderr)

    def test_policy_table_ipv6_leak_and_host_failure_still_catches_vm_leak(
        self,
    ) -> None:
        # H2: Checker reads `ip -6 route show table all`; local table entries
        # pass while a global route in a custom policy table triggers detection.
        local_only = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_IPV6_ROUTES="local ::1 dev lo table local proto kernel metric 0",
        )
        self.assertEqual(local_only.result.returncode, 0, local_only.result.stderr)
        route_calls = [
            c
            for c in local_only.podman_calls
            if " ".join(c).find("ip -6 route show table all") != -1
        ]
        self.assertTrue(route_calls)

        policy_leak = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_IPV6_ROUTES="2000::/3 via fe80::1 dev eth0 table 100",
            FAKE_VPN_IPV6="2001:db8::1",
        )
        self.assert_emergency_shutdown(policy_leak)

        # H3: If the Mac echo fails, the VM baseline still catches a leak (exit
        # 3), and if they differ the overall result remains unknown (exit 2).
        vm_leak = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_HOST_IPV4_EXIT="28",
            FAKE_VPN_IP="198.51.100.10",
            FAKE_ENGINE_IP="198.51.100.10",
        )
        self.assert_emergency_shutdown(vm_leak)

        host_down_only = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_HOST_IPV4_EXIT="28",
            FAKE_VPN_IP="203.0.113.20",
            FAKE_ENGINE_IP="198.51.100.10",
        )
        self.assertEqual(host_down_only.result.returncode, 2)

    def test_unassigned_binding_retries_and_signal_cleans_nested_workers(self) -> None:
        # M7: Stale unassigned tun0 IP retries and recovers when tun0 rebinds,
        # persists to exit 1 after 3 tries, and eth0/0.0.0.0 fail immediately.
        root = self.temporary_directory()
        recovered = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_BT_LISTEN_FIRST="10.2.0.1",
            FAKE_BT_LISTEN_AFTER="1",
            FAKE_BT_COUNTER=str(root / "stale.count"),
            LISTEN_RECHECK_SECONDS="0",
        )
        self.assertEqual(recovered.result.returncode, 0, recovered.result.stderr)
        self.assertEqual(len(self.lines(root / "stale.count")), 2)

        stuck_stale = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_BT_LISTEN_ADDRESS="10.2.0.1",
            LISTEN_RECHECK_SECONDS="0",
        )
        self.assertEqual(stuck_stale.result.returncode, 1, stuck_stale.result.stderr)
        self.assertIn(
            "does not match tun0's current address", stuck_stale.result.stderr
        )

        # H4: Killing check-connection.sh with SIGTERM kills descendant workers.
        sig_root = self.temporary_directory()
        project = sig_root / "project"
        fake_bin = sig_root / "bin"
        project.mkdir()
        fake_bin.mkdir()
        copy_project_files(project, "check-connection.sh", "stack-compose.sh")
        (project / ".env").write_text("TZ=Europe/Berlin\n")
        (project / ".env").chmod(0o600)
        install_fake_podman(fake_bin)
        grandchild_pid_file = sig_root / "grandchild.pid"
        write_executable(
            fake_bin / "curl",
            f"""
            #!/usr/bin/env python3
            import os, pathlib, subprocess, sys, time
            if "-w" in sys.argv:
                print("403", end="")
                raise SystemExit(0)
            p = subprocess.Popen(["sleep", "60"])
            pathlib.Path({str(grandchild_pid_file)!r}).write_text(str(p.pid))
            p.wait()
            """,
        )
        env = {
            **os.environ,
            "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
            "PODMAN_LOG": str(sig_root / "podman.jsonl"),
            "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
        }
        proc = subprocess.Popen(
            [str(project / "check-connection.sh")],
            cwd=project,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.stderr.close)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + 10
        while not grandchild_pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(grandchild_pid_file.exists())
        grandchild_pid = grandchild_pid_file.read_text().strip()
        proc.terminate()
        self.assertEqual(proc.wait(timeout=10), 143)
        time.sleep(0.2)
        state = subprocess.run(
            ["ps", "-p", grandchild_pid, "-o", "state="],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        self.assertEqual(state, "")

        # H4: Mixed throw + forwarding IPv6 policy table still detects leak.
        mixed_ipv6 = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_IPV6_ROUTES=(
                "throw 2000::/3 dev lo table 50\n"
                "2000::/3 via fe80::1 dev eth0 table 100"
            ),
            FAKE_VPN_IPV6="2001:db8::1",
        )
        self.assert_emergency_shutdown(mixed_ipv6)

        # H5: Failed down in emergency_shutdown exits 4 if running orphans remain
        # or label sweep fails, and exits 3 only when running sweep is clean.
        orphan_marker = self.temporary_directory() / "orphan-down-fail"
        orphan_leak = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_HOST_IP="198.51.100.10",
            FAKE_VPN_IP="198.51.100.10",
            FAKE_METADATA_FAILS_AFTER_ECHO=str(orphan_marker),
            FAKE_RUNNING_ORPHANS="stray-orphan-id",
        )
        self.assertEqual(orphan_leak.result.returncode, 4, orphan_leak.result.stderr)

        sweep_fail_marker = self.temporary_directory() / "sweep-fail"
        sweep_fail = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_HOST_IP="198.51.100.10",
            FAKE_VPN_IP="198.51.100.10",
            FAKE_METADATA_FAILS_AFTER_ECHO=str(sweep_fail_marker),
            FAKE_LABEL_FAILURE="compose.project=gluetun-stack",
        )
        self.assertEqual(sweep_fail.result.returncode, 4, sweep_fail.result.stderr)

        # M8: VM baseline probe passes --init and --cidfile and removes cid on fail.
        vm_ok = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_HOST_IP="198.51.100.10",
            FAKE_ENGINE_IP="192.0.2.44",
        )
        vm_run = next(c for c in vm_ok.podman_calls if c and c[0] == "run")
        self.assertIn("--init", vm_run)
        self.assertIn("--cidfile", vm_run)
        vm_fail = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", FAKE_ENGINE_IPV4_EXIT="1"
        )
        self.assertEqual(vm_fail.result.returncode, 2)
        self.assertIn(
            ["rm", "-f", "vm-probe-cid"],
            [c for c in vm_fail.podman_calls if c and c[0] == "rm"],
        )

        # M3: Pipeline peer stays alive when checker receives SIGTERM during a
        # stalled early engine call (`podman info`).
        pipe_root = self.temporary_directory()
        p_proj = pipe_root / "project"
        p_bin = pipe_root / "bin"
        p_proj.mkdir()
        p_bin.mkdir()
        copy_project_files(p_proj, "check-connection.sh", "stack-compose.sh")
        (p_proj / ".env").write_text("TZ=Europe/Berlin\n")
        (p_proj / ".env").chmod(0o600)
        install_fake_podman(p_bin)
        info_pid_file = pipe_root / "info.pid"
        p_env = {
            **os.environ,
            "PATH": f"{p_bin}{os.pathsep}{os.environ['PATH']}",
            "PODMAN_LOG": str(pipe_root / "podman.jsonl"),
            "FAKE_INFO_PID_FILE": str(info_pid_file),
            "FAKE_INFO_SLEEP": "60",
        }
        checker_proc = subprocess.Popen(
            [str(p_proj / "check-connection.sh")],
            cwd=p_proj,
            env=p_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        peer_proc = subprocess.Popen(
            ["cat"], stdin=checker_proc.stdout, stdout=subprocess.PIPE
        )
        checker_proc.stdout.close()
        self.addCleanup(peer_proc.stdout.close)
        self.addCleanup(checker_proc.stderr.close)
        self.addCleanup(peer_proc.wait)
        self.addCleanup(peer_proc.kill)
        self.addCleanup(checker_proc.wait)
        self.addCleanup(checker_proc.kill)
        dl = time.monotonic() + 10
        while not info_pid_file.exists() and time.monotonic() < dl:
            time.sleep(0.05)
        self.assertTrue(info_pid_file.exists())
        info_pid = info_pid_file.read_text().strip()
        checker_proc.terminate()
        self.assertEqual(checker_proc.wait(timeout=10), 143)
        self.assertEqual(peer_proc.wait(timeout=5), 0)
        time.sleep(0.2)
        info_state = subprocess.run(
            ["ps", "-p", info_pid, "-o", "state="],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        self.assertEqual(info_state, "")

        # L4: Missing host `curl` still catches VM leak (exit 3) cleanly.
        no_curl_root = self.temporary_directory()
        nc_proj = no_curl_root / "project"
        nc_bin = no_curl_root / "bin"
        nc_proj.mkdir()
        nc_bin.mkdir()
        copy_project_files(nc_proj, "check-connection.sh", "stack-compose.sh")
        (nc_proj / ".env").write_text("TZ=Europe/Berlin\n")
        (nc_proj / ".env").chmod(0o600)
        install_fake_podman(nc_bin)
        symlinks = [
            "sh",
            "env",
            "python3",
            "tr",
            "sed",
            "awk",
            "grep",
            "rm",
            "mktemp",
            "cat",
            "ps",
            "sleep",
            "printf",
            "dirname",
        ]
        for tool_name in symlinks:
            found = shutil.which(tool_name)
            if found and not (nc_bin / tool_name).exists():
                (nc_bin / tool_name).symlink_to(found)
        nc_env = {
            "PATH": str(nc_bin),
            "HOME": os.environ.get("HOME", str(no_curl_root)),
            "PODMAN_LOG": str(no_curl_root / "podman.jsonl"),
            "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
            "FAKE_VPN_IP": "198.51.100.10",
            "FAKE_ENGINE_IP": "198.51.100.10",
        }
        nc_res = subprocess.run(
            [str(nc_proj / "check-connection.sh")],
            cwd=nc_proj,
            env=nc_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(nc_res.returncode, 3, nc_res.stdout + nc_res.stderr)

    def test_help_unknown_args_show_ips_and_leak_log_tail(self) -> None:
        project = self.temporary_directory() / "project"
        project.mkdir()
        copy_project_files(project, "check-connection.sh", "stack-compose.sh")
        (project / ".env").write_text("TZ=Europe/Berlin\n")

        help_res = subprocess.run(
            ["/bin/sh", str(project / "check-connection.sh"), "--help"],
            cwd=project,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(help_res.returncode, 0, help_res.stderr)
        self.assertIn("Usage: check-connection.sh", help_res.stdout)

        bad_arg = subprocess.run(
            ["/bin/sh", str(project / "check-connection.sh"), "--bogus"],
            cwd=project,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(bad_arg.returncode, 2, bad_arg.stderr)
        self.assertIn("UNKNOWN: unknown argument: --bogus", bad_arg.stderr)

        bad_show = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", SHOW_IPS="true"
        )
        self.assertEqual(bad_show.result.returncode, 2, bad_show.result.stderr)
        self.assertIn("SHOW_IPS must be 0 or 1", bad_show.result.stderr)
        self.assertEqual(bad_show.podman_calls, [])

        leak_logs = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_HOST_IP="198.51.100.10",
            FAKE_VPN_IP="198.51.100.10",
            FAKE_CONTAINER_LOGS="gluetun-line-1\ngluetun-line-2",
        )
        self.assert_emergency_shutdown(leak_logs)
        self.assertIn("Last Gluetun logs before removal:", leak_logs.result.stderr)
        self.assertIn("gluetun-line-2", leak_logs.result.stderr)
        # Log capture happens after immediate stop and before compose down.
        commands = [c[0] for c in leak_logs.podman_calls if c]
        self.assertLess(commands.index("stop"), commands.index("logs"))
        down_index = next(
            i for i, c in enumerate(leak_logs.podman_calls) if "down" in c
        )
        self.assertLess(commands.index("logs"), down_index)

        # Default PROTON_CATALOG_PATH reads state/servers.json in the project.
        catalog = project / "state/servers.json"
        catalog.parent.mkdir(parents=True)
        catalog.write_text(
            json.dumps(
                {
                    "version": 1,
                    "protonvpn": {
                        "servers": [
                            {
                                "vpn": "wireguard",
                                "country": "Iceland",
                                "server_name": "IS#7",
                                "ips": ["203.0.113.20"],
                            }
                        ]
                    },
                }
            )
        )
        root = self.temporary_directory()
        fake_bin = root / "bin"
        fake_bin.mkdir()
        install_fake_podman(fake_bin)
        from support import install_fake_runtime_curl

        install_fake_runtime_curl(fake_bin)
        env = {
            **os.environ,
            "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
            "PODMAN_LOG": str(root / "podman.jsonl"),
            "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
            "GEOIP_DB_PATH": str(root / "missing.mmdb"),
        }
        env.pop("PROTON_CATALOG_PATH", None)
        default_cat = subprocess.run(
            ["/bin/sh", str(project / "check-connection.sh")],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(default_cat.returncode, 0, default_cat.stderr)
        self.assertIn("Proton server IS#7 in Iceland", default_cat.stdout)

    def test_dns_listeners_must_serve_ipv4_loopback(self):
        for tcp, udp, probe, expected in (
            ("127.0.0.11", "127.0.0.1", "0", 5),
            ("127.0.0.1", "::1", "0", 5),
            ("0.0.0.0", "127.0.0.1", "1", 0),
            ("::", "::", "0", 0),
            ("::", "::", "1", 2),
        ):
            with self.subTest(tcp=tcp, udp=udp, probe=probe):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    LISTEN_RECHECK_SECONDS="0",
                    FAKE_DNS_TCP_ADDRESS=tcp,
                    FAKE_DNS_UDP_ADDRESS=udp,
                    FAKE_DNS_PROBE_EXIT=probe,
                )
                self.assertEqual(run.result.returncode, expected, run.result.stderr)
                self.assertEqual(
                    any("busybox nslookup" in str(c) for c in run.podman_calls),
                    "::" in (tcp, udp),
                )

    def test_not_ready_stack_skips_wildcard_dns_probe(self) -> None:
        # A parked, tunnel-absent, or not-listening stack stays NOT READY (5)
        # without probing upstream DNS through a wildcard listener.
        for extra in (
            {
                "FAKE_PREFERENCES": json.dumps(
                    {
                        "current_network_interface": "lo",
                        "listen_port": 0,
                        "random_port": True,
                    }
                )
            },
            {"FAKE_TUN0_ADDRESS": "", "FAKE_BT_LISTEN_ADDRESS": ""},
            {"FAKE_BT_LISTEN_ADDRESS": ""},
        ):
            with self.subTest(extra=extra):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    LISTEN_RECHECK_SECONDS="0",
                    FAKE_DNS_TCP_ADDRESS="::",
                    FAKE_DNS_UDP_ADDRESS="::",
                    FAKE_DNS_PROBE_EXIT="1",
                    **extra,
                )
                self.assertEqual(run.result.returncode, 5, run.result.stderr)
                self.assertFalse(
                    any("busybox nslookup" in str(c) for c in run.podman_calls)
                )

    def test_wildcard_dns_probe_retries_once_on_transient_failure(self):
        for sequence, expected in (("1,0", 0), ("1,1", 2)):
            with self.subTest(sequence=sequence):
                counter = self.temporary_directory() / "dns-probe.count"
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    LISTEN_RECHECK_SECONDS="0",
                    FAKE_DNS_TCP_ADDRESS="::",
                    FAKE_DNS_UDP_ADDRESS="::",
                    FAKE_DNS_PROBE_EXIT=sequence,
                    FAKE_DNS_PROBE_COUNTER=str(counter),
                )
                self.assertEqual(run.result.returncode, expected, run.result.stderr)
                probe_calls = [
                    c for c in run.podman_calls if "busybox nslookup" in str(c)
                ]
                self.assertEqual(len(probe_calls), 2)
                if expected == 2:
                    self.assertIn(
                        "UNKNOWN: could not confirm TCP and UDP service "
                        "on 127.0.0.1:53 for wildcard DNS sockets",
                        run.result.stderr,
                    )

    def test_control_server_denies_read_only_probe(self):
        for controls, status in (
            ({"FAKE_CONTROL_STATUS": "401"}, 0),
            ({"FAKE_CONTROL_STATUS": "200"}, 1),
            ({"FAKE_CONTROL_STATUS": "500"}, 2),
            ({"FAKE_CONTROL_STATUS": "unreadable"}, 2),
            ({"FAKE_CONTROL_EXIT": "1"}, 2),
        ):
            with self.subTest(controls=controls):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080", project=None, **controls
                )
                self.assertEqual(run.result.returncode, status, run.result.stderr)
                self.assertNotIn("secret-header", run.result.stdout + run.result.stderr)
                probe = next(
                    " ".join(call)
                    for call in run.podman_calls
                    if "127.0.0.1:8000/v1/vpn/status" in " ".join(call)
                )
                self.assertIn("--max-redirect=0", probe)
                self.assertNotIn("--post", probe)
                self.assertNotIn("PUT", probe)

    def test_unavailable_preferences_do_not_skip_containment(self):
        for unavailable in (
            {"FAKE_PREFERENCES_EXIT": "8"},
            {"FAKE_PREFERENCES": '{"encryption":null}'},
        ):
            for status in (1, 2):
                with self.subTest(unavailable=unavailable, status=status):
                    controls = dict(unavailable)
                    if status == 1:
                        controls["FAKE_IPTABLES_RULES"] = (
                            "-P INPUT DROP\n-P OUTPUT ACCEPT\n-P FORWARD DROP"
                        )
                    run = self.run_connection_checker(
                        "8080/tcp -> 127.0.0.1:8080", project=None, **controls
                    )
                    self.assertEqual(run.result.returncode, status, run.result.stderr)
                    self.assertTrue(
                        any("iptables -S" in str(c) for c in run.podman_calls)
                    )
                    if status == 1:
                        self.assertIn("firewall policy for OUTPUT", run.result.stderr)

    def test_dns_readiness_cannot_hide_a_persistently_stale_binding(self):
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_NO_DNS_PORT_53="1",
            FAKE_BT_LISTEN_ADDRESS="10.2.0.1",
            LISTEN_RECHECK_SECONDS="0",
        )
        self.assertEqual(run.result.returncode, 1, run.result.stderr)
        self.assertIn("does not match tun0's current address", run.result.stderr)
        self.assertEqual(sum("iptables -S" in str(c) for c in run.podman_calls), 3)

    def test_dns_readiness_never_hides_an_unsafe_peer_socket(self):
        for protocol in ("tcp", "udp"):
            for transient in (True, False):
                with self.subTest(protocol=protocol, transient=transient):
                    controls = {
                        "FAKE_NO_DNS_PORT_53": "1",
                        "LISTEN_RECHECK_SECONDS": "0",
                        "FAKE_BT_LISTEN_ADDRESS": "0.0.0.0",
                    }
                    if transient:
                        controls["FAKE_RECOVER_AFTER_SNAPSHOT"] = str(
                            self.temporary_directory() / "seen"
                        )
                    if protocol == "tcp":
                        controls["FAKE_BT_UDP_LISTEN_ADDRESS"] = ""
                    else:
                        controls["FAKE_BT_NO_TCP"] = "1"
                    run = self.run_connection_checker(
                        "8080/tcp -> 127.0.0.1:8080", project=None, **controls
                    )
                    self.assertEqual(run.result.returncode, 1, run.result.stderr)
                    self.assertIn("bound on 0.0.0.0", run.result.stderr)
                    self.assertEqual(
                        sum("iptables -S" in str(c) for c in run.podman_calls), 1
                    )

    def test_gluetun_env_and_dot_readiness_checks(self) -> None:
        # Weakened Gluetun DNS/firewall env fails before network probes.
        for bad_gluetun in (
            {"FIREWALL_ENABLED_DISABLING_IT_SHOOTS_YOU_IN_YOUR_FOOT": "off"},
            {"HTTPPROXY": "on"},
            {"HTTP_CONTROL_SERVER_ADDRESS": ":8000"},
            {"HTTP_CONTROL_SERVER_AUTH_CONFIG_FILEPATH": ""},
            {"HTTP_CONTROL_SERVER_AUTH_DEFAULT_ROLE": '{"auth":"none"}'},
            {"DNS_KEEP_NAMESERVER": "on"},
            {"DNS_UPSTREAM_RESOLVER_TYPE": "plain"},
        ):
            with self.subTest(**bad_gluetun):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    FAKE_GLUETUN_ENV=json.dumps(bad_gluetun),
                )
                self.assertEqual(run.result.returncode, 1, run.result.stderr)
                self.assertIn("control-server settings are unsafe", run.result.stderr)

        # Bootstrap plaintext /etc/resolv.conf or inactive port 53 is NOT READY (5).
        for not_ready_env, expected in (
            ({"FAKE_RESOLV_CONF": "nameserver 1.1.1.1\n"}, "bootstrap plaintext DNS"),
            ({"FAKE_NO_DNS_PORT_53": "1"}, "not listening on 127.0.0.1:53"),
        ):
            with self.subTest(**not_ready_env):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    LISTEN_RECHECK_SECONDS="0",
                    **not_ready_env,
                )
                self.assert_not_ready(run, expected)

    def test_live_resolv_conf_and_firewall_containment_checks(self) -> None:
        # Leaked /etc/resolv.conf, search domain, or missing firewall DROP fails (1),
        # even when qBittorrent is parked on lo; an active IP leak still takes
        # precedence and triggers emergency shutdown (3).
        for fail_env, expected in (
            (
                {"FAKE_RESOLV_CONF": "nameserver 10.89.0.1\n"},
                "does not point exclusively to 127.0.0.1",
            ),
            (
                {"FAKE_RESOLV_CONF": "search dns.podman\nnameserver 127.0.0.1\n"},
                "search domain",
            ),
            (
                {
                    "FAKE_IPTABLES_RULES": (
                        "-P INPUT DROP\n-P FORWARD DROP\n-P OUTPUT ACCEPT"
                    ),
                    "FAKE_PREFERENCES": json.dumps(
                        {
                            "current_network_interface": "lo",
                            "listen_port": 0,
                            "random_port": True,
                        }
                    ),
                },
                "firewall policy for OUTPUT is not DROP",
            ),
        ):
            with self.subTest(expected=expected):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080", **fail_env
                )
                self.assertEqual(run.result.returncode, 1, run.result.stderr)
                self.assertIn(expected, run.result.stderr)

        leak_over_dns = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_RESOLV_CONF="nameserver 10.89.0.1\n",
            FAKE_HOST_IP="198.51.100.10",
            FAKE_VPN_IP="198.51.100.10",
        )
        self.assert_emergency_shutdown(leak_over_dns)

    def test_fail_fast_reports_an_open_firewall_without_address_requests(self) -> None:
        open_firewall = {
            "FAKE_IPTABLES_RULES": "-P INPUT DROP\n-P FORWARD DROP\n-P OUTPUT ACCEPT"
        }
        for fail_fast, requests_expected in (("1", False), ("0", True)):
            with self.subTest(fail_fast=fail_fast):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    STACK_CHECK_FAIL_FAST=fail_fast,
                    **open_firewall,
                )
                self.assertEqual(run.result.returncode, 1, run.result.stderr)
                self.assertIn("OUTPUT is not DROP", run.result.stderr)
                probes = [c for c in run.podman_calls if "--cidfile" in c]
                self.assertEqual(bool(probes), requests_expected)

        # Failing fast must never downgrade a leak that was already confirmed.
        leak = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            STACK_CHECK_FAIL_FAST="1",
            FAKE_HOST_IP="198.51.100.10",
            FAKE_VPN_IP="198.51.100.10",
        )
        self.assert_emergency_shutdown(leak)

    def test_address_requests_run_at_the_same_time(self) -> None:
        # Each fake request answers only once the other two have started, so a
        # sequential checker times out here instead of passing.
        meeting_point = self.temporary_directory()
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", FAKE_EGRESS_RENDEZVOUS=str(meeting_point)
        )
        self.assertEqual(run.result.returncode, 0, run.result.stderr)

    def test_udp_sockets_qbt_leak_preferences_and_nat64_checks(self) -> None:
        # UDP wildcard socket fails (1) despite TCP on tun0; uTP-only on tun0 passes.
        udp_leak = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_BT_UDP_LISTEN_ADDRESS="0.0.0.0",
        )
        self.assertEqual(udp_leak.result.returncode, 1, udp_leak.result.stderr)
        self.assertIn("bound on 0.0.0.0, not tun0", udp_leak.result.stderr)

        utp_only = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_BT_NO_TCP="1",
        )
        self.assertEqual(utp_only.result.returncode, 0, utp_only.result.stderr)

        # Protocol-level qBittorrent leak preferences fail (1).
        for pref_key, pref_val in (
            ("announce_ip", "198.51.100.10"),
            ("proxy_type", "SOCKS5"),
            ("current_interface_address", "0.0.0.0"),
        ):
            run = self.run_connection_checker(
                "8080/tcp -> 127.0.0.1:8080",
                FAKE_PREFERENCES=json.dumps({pref_key: pref_val}),
            )
            self.assertEqual(run.result.returncode, 1, run.result.stderr)
            self.assertIn(f"qBittorrent preference {pref_key}", run.result.stderr)

        # Empty IPV6_CHECK_URL still inspects local IPv6 routes; NAT64 triggers probe.
        empty_v6_with_route = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            IPV6_CHECK_URL="",
            FAKE_IPV6_ROUTES="64:ff9b::/96 via fe80::1 dev eth0",
        )
        self.assertEqual(
            empty_v6_with_route.result.returncode, 2, empty_v6_with_route.result.stderr
        )
        self.assertIn(
            "IPV6_CHECK_URL is empty despite", empty_v6_with_route.result.stderr
        )

        nat64_leak = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_IPV6_ROUTES="64:ff9b::/96 via fe80::1 dev eth0",
            FAKE_VPN_IPV6="2001:db8::99",
        )
        self.assert_emergency_shutdown(nat64_leak)

    def test_publicip_control_route_and_wildcard_control_port_fail(self) -> None:
        # 1. /v1/vpn/status 401 + /v1/publicip/ip 200 fails (1).
        publicip_open = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_CONTROL_STATUS="401",
            FAKE_CONTROL_PUBLICIP_STATUS="200",
        )
        self.assertEqual(
            publicip_open.result.returncode, 1, publicip_open.result.stderr
        )
        self.assertIn("/v1/publicip/ip", publicip_open.result.stderr)

        # 2. Wildcard port-8000 listener fails (1).
        wildcard_ctrl = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_CONTROL_LISTEN_ADDRESS="0.0.0.0",
        )
        self.assertEqual(
            wildcard_ctrl.result.returncode, 1, wildcard_ctrl.result.stderr
        )
        self.assertIn("port 8000", wildcard_ctrl.result.stderr)

    def test_unhealthy_leak_orphan_sweep_and_private_echo_checks(self) -> None:
        # 3. Unhealthy Gluetun with an active IP leak triggers emergency shutdown (3)
        # rather than masking the leak behind NOT READY (5), and omits host IP when
        # SHOW_IPS=0.
        state = self.temporary_directory() / "unhealthy.json"
        state.write_text(json.dumps({"gluetun-id": {"health": "unhealthy"}}))
        unhealthy_leak = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_INSPECT_STATE_FILE=str(state),
            FAKE_HOST_IP="198.51.100.10",
            FAKE_VPN_IP="198.51.100.10",
        )
        self.assert_emergency_shutdown(unhealthy_leak)
        self.assertNotIn("198.51.100.10", unhealthy_leak.result.stderr)

        # 4. Successful `compose down` that still leaves a running project container
        # fails closed with exit 4 instead of claiming exit 3.
        orphan_after_ok_down = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_HOST_IP="198.51.100.10",
            FAKE_VPN_IP="198.51.100.10",
            FAKE_RUNNING_ORPHANS="stray-running-orphan",
        )
        self.assertEqual(
            orphan_after_ok_down.result.returncode,
            4,
            orphan_after_ok_down.result.stderr,
        )

        # 5. Internal echo URL and private echo IP response become UNKNOWN (2).
        internal_url = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            IP_CHECK_URL="https://127.0.0.1:8443/ip",
        )
        self.assertEqual(internal_url.result.returncode, 2, internal_url.result.stderr)

        private_ip_body = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_VPN_IP="10.0.0.1",
        )
        self.assertEqual(
            private_ip_body.result.returncode, 2, private_ip_body.result.stderr
        )

    def test_saved_qbt_config_validation_and_stopped_qbt_not_ready(self) -> None:
        # 6. Tampered host-side qBittorrent.conf fails (1) even if Web API is 403/500.
        proj = self.temporary_directory() / "tampered-proj"
        proj.mkdir()
        copy_project_files(proj, "check-connection.sh", "stack-compose.sh")
        (proj / ".env").write_text("TZ=Europe/Berlin\n")
        qbt_conf = proj / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        qbt_conf.parent.mkdir(parents=True, mode=0o700)
        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        qbt_conf.write_text(
            seed.replace("WebUI\\LocalHostAuth=false", "WebUI\\LocalHostAuth=true")
        )
        qbt_conf.chmod(0o600)
        tampered_run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            project=proj,
            FAKE_PREFERENCES_EXIT="8",
        )
        self.assertEqual(tampered_run.result.returncode, 1, tampered_run.result.stderr)
        self.assertIn("LocalHostAuth", tampered_run.result.stderr)

        # 7. Valid saved config + empty pending qBittorrent_new.conf still passes.
        qbt_conf.write_text(seed)
        qbt_new = qbt_conf.with_name("qBittorrent_new.conf")
        qbt_new.write_text("")
        qbt_new.chmod(0o600)
        clean_run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            project=proj,
        )
        self.assertEqual(clean_run.result.returncode, 0, clean_run.result.stderr)

        # 8. Missing tracker-sync + stopped qBittorrent reports NOT READY (5) without
        # probing qBittorrent's stopped Web API.
        both_state = self.temporary_directory() / "stopped-qbt.json"
        both_state.write_text(json.dumps({"qbt-id": {"running": False}}))
        both_down = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_MISSING_SERVICES="trackers-sync",
            FAKE_INSPECT_STATE_FILE=str(both_state),
            FAKE_PREFERENCES_EXIT="8",
        )
        self.assertEqual(both_down.result.returncode, 5, both_down.result.stderr)
        self.assertNotIn("qBittorrent's preferences", both_down.result.stderr)


class SharedProxyCheckerTests(CheckerFixture):
    PROXY_GLUETUN_ENV: ClassVar[dict[str, str]] = {
        "HTTPPROXY": "on",
        "HTTPPROXY_LISTENING_ADDRESS": ":8889",
        "HTTPPROXY_STEALTH": "on",
        "HTTPPROXY_LOG": "off",
        "HTTPPROXY_USER": "",
        "HTTPPROXY_PASSWORD": "",
        "HTTPPROXY_USER_SECRETFILE": "/run/secrets/proxy_upstream_user",
        "HTTPPROXY_PASSWORD_SECRETFILE": "/run/secrets/proxy_upstream_password",
    }

    def _make_proxy_project(self, env_text: str):
        project = self.temporary_directory() / "project"
        project.mkdir()
        copy_project_files(project, "check-connection.sh", "stack-compose.sh")
        (project / ".env").write_text(env_text)
        (project / ".env").chmod(0o600)
        VPN_PROXY.ensure_proxy_secrets(project)
        return project, VPN_PROXY.read_proxy_client_credentials(project)

    def test_full_profile_with_proxy_passes_without_leaking_credentials_in_argv(
        self,
    ) -> None:
        project, (client_user, client_pass) = self._make_proxy_project(
            "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\nVPN_PROXY_PORT=8890\n"
        )
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            project=project,
            FAKE_GLUETUN_ENV=json.dumps(self.PROXY_GLUETUN_ENV),
            FAKE_PROXY_PORTS="8888/tcp -> 127.0.0.1:8890",
        )
        output = run.result.stdout + run.result.stderr
        self.assertEqual(run.result.returncode, 0, output)
        self.assertIn("shared VPN proxy is host-loopback only (127.0.0.1:8890)", output)
        self.assertIn(
            "the shared VPN proxy refuses unauthenticated requests (HTTP 407)", output
        )
        self.assertIn(
            "the shared VPN proxy routes HTTPS traffic through Gluetun's VPN exit",
            output,
        )
        # Proxy client credentials must never appear in curl argv or output.
        for args in run.curl_calls:
            joined = " ".join(args)
            self.assertNotIn(client_user, joined)
            self.assertNotIn(client_pass, joined)
        self.assertNotIn(client_pass, output)

    def test_vpn_only_profile_passes_without_qbittorrent_or_8080(self) -> None:
        project, _ = self._make_proxy_project(
            "TZ=Europe/Berlin\nSTACK_PROFILE=vpn-only\n"
        )
        run = self.run_connection_checker(
            "",
            project=project,
            FAKE_GLUETUN_ENV=json.dumps(self.PROXY_GLUETUN_ENV),
            FAKE_PROXY_PORTS="8888/tcp -> 127.0.0.1:8888",
            FAKE_MISSING_SERVICES="qbittorrent trackers-sync",
            FAKE_PREFERENCES_EXIT="8",
        )
        output = run.result.stdout + run.result.stderr
        self.assertEqual(run.result.returncode, 0, output)
        self.assertIn("Gluetun publishes no host ports in vpn-only profile", output)
        self.assertIn(
            "the shared VPN proxy routes HTTPS traffic through Gluetun's VPN exit",
            output,
        )
        self.assertNotIn("qBittorrent", run.result.stderr)

    def test_vpn_only_wildcard_dns_probe_retries_once_on_transient_failure(
        self,
    ) -> None:
        for sequence, expected in (("1,0", 0), ("1,1", 2)):
            with self.subTest(sequence=sequence):
                project, _ = self._make_proxy_project(
                    "TZ=Europe/Berlin\nSTACK_PROFILE=vpn-only\n"
                )
                counter = self.temporary_directory() / "dns-probe.count"
                run = self.run_connection_checker(
                    "",
                    project=project,
                    LISTEN_RECHECK_SECONDS="0",
                    FAKE_GLUETUN_ENV=json.dumps(self.PROXY_GLUETUN_ENV),
                    FAKE_PROXY_PORTS="8888/tcp -> 127.0.0.1:8888",
                    FAKE_MISSING_SERVICES="qbittorrent trackers-sync",
                    FAKE_PREFERENCES_EXIT="8",
                    FAKE_DNS_TCP_ADDRESS="::",
                    FAKE_DNS_UDP_ADDRESS="::",
                    FAKE_DNS_PROBE_EXIT=sequence,
                    FAKE_DNS_PROBE_COUNTER=str(counter),
                )
                self.assertEqual(run.result.returncode, expected, run.result.stderr)
                probe_calls = [
                    c for c in run.podman_calls if "busybox nslookup" in str(c)
                ]
                self.assertEqual(len(probe_calls), 2)
                if expected == 2:
                    self.assertIn(
                        "UNKNOWN: could not confirm TCP and UDP service "
                        "on 127.0.0.1:53 for wildcard DNS sockets",
                        run.result.stderr,
                    )

    def _assert_proxy_security_violations(
        self, cases: list[tuple[str, str, str, dict[str, str], str]]
    ) -> None:
        for label, env_text, gluetun_ports, overrides, expected_err in cases:
            with self.subTest(case=label):
                project, _ = self._make_proxy_project(env_text)
                env_kwargs = {
                    "FAKE_GLUETUN_ENV": json.dumps(self.PROXY_GLUETUN_ENV),
                    "FAKE_PROXY_PORTS": "8888/tcp -> 127.0.0.1:8888",
                    **overrides,
                }
                run = self.run_connection_checker(
                    gluetun_ports, project=project, **env_kwargs
                )
                self.assertEqual(
                    run.result.returncode,
                    1,
                    f"{label}: {run.result.stdout}\n{run.result.stderr}",
                )
                self.assertIn(expected_err, run.result.stderr)

    def test_proxy_topology_and_network_violations_fail_with_exit_1(self) -> None:
        self._assert_proxy_security_violations(
            [
            (
                "proxy-shares-gluetun-netns",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_NAMESPACES": json.dumps({"proxy-id": "net:[4026531234]"}),
                },
                "must not share Gluetun's network namespace",
            ),
            (
                "proxy-wildcard-port",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_PROXY_PORTS": "8888/tcp -> 0.0.0.0:8888",
                },
                "vpn-proxy is not published exclusively on 127.0.0.1:8888",
            ),
            (
                "vpn-only-publishes-8080",
                "TZ=Europe/Berlin\nSTACK_PROFILE=vpn-only\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_MISSING_SERVICES": "qbittorrent trackers-sync",
                },
                "Gluetun must not publish host ports in vpn-only profile",
            ),
            (
                "vpn-clients-not-internal",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_NON_INTERNAL_NETWORKS": "gluetun-vpn-clients",
                },
                "must be configured with internal: true",
            ),
            (
                "proxy-upstream-not-internal",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_NON_INTERNAL_NETWORKS": "gluetun-stack_proxy-upstream",
                },
                "must be configured with internal: true",
            ),
            (
                "gluetun-attached-to-vpn-clients",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_GLUETUN_NETS": (
                        "gluetun-stack_default\n"
                        "gluetun-stack_proxy-upstream\n"
                        "gluetun-vpn-clients"
                    ),
                },
                "Gluetun must not attach directly to gluetun-vpn-clients",
            ),
            (
                "gluetun-missing-from-proxy-upstream",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {"FAKE_GLUETUN_NETS": "gluetun-stack_default"},
                "Gluetun is missing from the internal proxy-upstream network",
            ),
            (
                "stray-qbittorrent-in-vpn-only",
                "TZ=Europe/Berlin\nSTACK_PROFILE=vpn-only\n",
                "",
                {
                    "FAKE_MISSING_SERVICES": "qbittorrent trackers-sync",
                    "FAKE_LABELLED_SERVICES": "qbittorrent",
                },
                "unexpected qbittorrent container exists while STACK_PROFILE=vpn-only",
            ),
            ]
        )

    def test_proxy_guard_probe_and_config_violations_fail_with_exit_1(self) -> None:
        self._assert_proxy_security_violations(
            [
            (
                "unauth-proxy-returns-200",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_PROXY_UNAUTH_STATUS": "200",
                },
                "expected 407",
            ),
            (
                "ssrf-http-returns-200",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_PROXY_SSRF_STATUS": "200",
                },
                "returned HTTP 200 for forbidden target",
            ),
            (
                "ssrf-connect-returns-200",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_PROXY_CONNECT_STATUS": "200",
                    "FAKE_PROXY_CONNECT_EXIT": "0",
                },
                "returned CONNECT HTTP 200 for forbidden target 127.0.0.1:8080",
            ),
            (
                "proxy-stealth-disabled",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_GLUETUN_ENV": json.dumps(
                        {**self.PROXY_GLUETUN_ENV, "HTTPPROXY_STEALTH": "off"}
                    ),
                },
                "HTTPPROXY_STEALTH",
            ),
            (
                "dns-rebinding-exempt-nonempty",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_GLUETUN_ENV": json.dumps(
                        {
                            **self.PROXY_GLUETUN_ENV,
                            "DNS_REBINDING_PROTECTION_EXEMPT_HOSTNAMES": "evil.example",
                        }
                    ),
                },
                "DNS_REBINDING_PROTECTION_EXEMPT_HOSTNAMES",
            ),
            (
                "proxy-egress-mismatches-vpn-ip",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_PROXY_EXIT_IP": "198.51.100.99",
                },
                "exited via a different public address than Gluetun",
            ),
            (
                "proxy-missing-dns-search",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_PROXY_DNS_SEARCH": "",
                },
                "vpn-proxy must set dns_search to '.'",
            ),
            (
                "unexpected-container-on-proxy-upstream",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_UPSTREAM_NET_CONTAINERS": (
                        "gluetun-id\nproxy-id\nrogue-client-id"
                    ),
                },
                "unexpected container rogue-client-id is attached to internal network",
            ),
            (
                "proxy-missing-clients-self-host-env",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_PROXY_ENV": json.dumps({"PROXY_CLIENTS_SELF_HOST": ""}),
                },
                "vpn-proxy must set PROXY_CLIENTS_SELF_HOST=vpn-proxy-clients-net",
            ),
            (
                "rogue-client-claims-upstream-alias-on-vpn-clients",
                "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n",
                "8080/tcp -> 127.0.0.1:8080",
                {
                    "FAKE_CLIENTS_NET_CONTAINERS": "proxy-id\nrogue-client-id",
                    "FAKE_INSPECT_EXTRA_CONTAINERS": json.dumps(
                        {
                            "rogue-client-id": {
                                "Id": "rogue-client-id",
                                "Name": "/rogue-client",
                                "NetworkSettings": {
                                    "Networks": {
                                        "gluetun-vpn-clients": {
                                            "Aliases": ["gluetun-proxy-upstream"]
                                        }
                                    }
                                },
                            }
                        }
                    ),
                },
                "claims reserved upstream name gluetun-proxy-upstream",
            ),
            ]
        )

    def test_http_proxy_mismatch_does_not_skip_socks5_leak_tripwire(self) -> None:
        project, _ = self._make_proxy_project(
            "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\nVPN_SOCKS5_ENABLED=1\n"
        )
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            project=project,
            FAKE_GLUETUN_ENV=json.dumps(self.PROXY_GLUETUN_ENV),
            FAKE_PROXY_PORTS=(
                "8888/tcp -> 127.0.0.1:8888\n1080/tcp -> 127.0.0.1:1080"
            ),
            FAKE_ENGINE_IP="192.0.2.44",
            FAKE_PROXY_EXIT_IP="203.0.113.99",
            FAKE_SOCKS5_EXIT_IP="198.51.100.10",
        )
        self.assertEqual(
            run.result.returncode, 3, run.result.stdout + run.result.stderr
        )
        self.assertIn(
            "SOCKS5h exit address equals the Mac's public address",
            run.result.stderr,
        )

    def test_proxy_egress_leak_triggers_emergency_shutdown_stopping_proxy_first(
        self,
    ) -> None:
        for leak_target, env_overrides in (
            # The VM's address differs in each case, so only one comparison
            # can catch the leak.
            (
                "host-ip",
                {
                    "FAKE_ENGINE_IP": "192.0.2.44",
                    "FAKE_PROXY_EXIT_IP": "198.51.100.10",
                },
            ),
            (
                "vm-ip",
                {
                    "FAKE_ENGINE_IP": "192.0.2.44",
                    "FAKE_PROXY_EXIT_IP": "192.0.2.44",
                },
            ),
        ):
            with self.subTest(leak_target=leak_target):
                project, _ = self._make_proxy_project(
                    "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n"
                )
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    project=project,
                    FAKE_GLUETUN_ENV=json.dumps(self.PROXY_GLUETUN_ENV),
                    FAKE_PROXY_PORTS="8888/tcp -> 127.0.0.1:8888",
                    **env_overrides,
                )
                self.assertEqual(
                    run.result.returncode, 3, run.result.stdout + run.result.stderr
                )
                self.assertIn("LEAK", run.result.stderr)
                stop_calls = [c for c in run.podman_calls if c and c[0] == "stop"]
                self.assertTrue(stop_calls, run.podman_calls)
                self.assertEqual(stop_calls[0][3], "proxy-id", stop_calls[0])

    def test_proxy_and_socks5_leak_triggers_shutdown_even_when_vpn_probe_fails(
        self,
    ) -> None:
        # Even if Gluetun's IPv4 echo probe times out or returns non-IPv4, the
        # checker must still inspect already-launched proxy egress probes
        # against the Mac and VM baselines instead of aborting early with exit 2.
        leak_cases = [
            (
                "vpn-timeout-proxy-matches-host-ip",
                {
                    "FAKE_VPN_IPV4_EXIT": "1",
                    "FAKE_ENGINE_IP": "192.0.2.44",
                    "FAKE_PROXY_EXIT_IP": "198.51.100.10",
                },
                3,
            ),
            (
                "vpn-non-ipv4-proxy-matches-vm-ip",
                {
                    "FAKE_VPN_IP": "rate-limited",
                    "FAKE_ENGINE_IP": "192.0.2.44",
                    "FAKE_PROXY_EXIT_IP": "192.0.2.44",
                },
                3,
            ),
            (
                "vpn-timeout-non-leaking-proxy-stays-unknown",
                {
                    "FAKE_VPN_IPV4_EXIT": "1",
                    "FAKE_ENGINE_IP": "192.0.2.44",
                    "FAKE_PROXY_EXIT_IP": "203.0.113.55",
                },
                2,
            ),
        ]
        for label, overrides, expected_rc in leak_cases:
            with self.subTest(case=label):
                project, _ = self._make_proxy_project(
                    "TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n"
                )
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    project=project,
                    FAKE_GLUETUN_ENV=json.dumps(self.PROXY_GLUETUN_ENV),
                    FAKE_PROXY_PORTS="8888/tcp -> 127.0.0.1:8888",
                    **overrides,
                )
                self.assertEqual(
                    run.result.returncode,
                    expected_rc,
                    f"{label}: {run.result.stdout}\n{run.result.stderr}",
                )
                if expected_rc == 3:
                    self.assertIn("LEAK", run.result.stderr)
                    stop_calls = [
                        c for c in run.podman_calls if c and c[0] == "stop"
                    ]
                    self.assertTrue(stop_calls, run.podman_calls)
                    self.assertEqual(stop_calls[0][3], "proxy-id", stop_calls[0])
                else:
                    self.assertIn("UNKNOWN", run.result.stderr)
                    self.assertNotIn("LEAK", run.result.stderr)

    def _private_tracker_prefs(self, **overrides: object) -> str:
        prefs = {
            "current_network_interface": "tun0",
            "listen_port": 6881,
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
        prefs.update(overrides)
        return json.dumps(prefs)

    def test_private_tracker_mode_passes_without_trackers_sync_or_warn(self) -> None:
        project, _ = self._make_proxy_project(
            "TZ=Europe/Berlin\nTRACKER_MODE=private\n"
        )
        conf_dir = project / "qbittorrent/config/qBittorrent/config"
        conf_dir.mkdir(parents=True, exist_ok=True)
        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        priv_conf, _ = QBT_POLICY.qbt_apply_tracker_mode_text(seed, "private")
        (conf_dir / "qBittorrent.conf").write_text(priv_conf)
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            project=project,
            FAKE_PREFERENCES=self._private_tracker_prefs(),
            FAKE_PS_SERVICES="gluetun,qbittorrent",
        )
        self.assertEqual(
            run.result.returncode, 0, run.result.stdout + run.result.stderr
        )
        self.assertIn("private-tracker mode", run.result.stdout)
        self.assertNotIn("logs trackers-sync", run.result.stderr)

    def test_private_tracker_mode_rejects_live_drift_and_stale_url_cache(self) -> None:
        project, _ = self._make_proxy_project(
            "TZ=Europe/Berlin\nTRACKER_MODE=private\n"
        )
        conf_dir = project / "qbittorrent/config/qBittorrent/config"
        data_dir = project / "qbittorrent/config/qBittorrent/data"
        conf_dir.mkdir(parents=True, exist_ok=True)
        data_dir.mkdir(parents=True, exist_ok=True)
        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        priv_conf, _ = QBT_POLICY.qbt_apply_tracker_mode_text(seed, "private")
        (conf_dir / "qBittorrent.conf").write_text(priv_conf)

        bad_prefs = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            project=project,
            FAKE_PREFERENCES=self._private_tracker_prefs(
                dht=True, add_trackers_enabled=True, add_trackers="udp://bad:80"
            ),
            FAKE_PS_SERVICES="gluetun,qbittorrent",
        )
        self.assertEqual(
            bad_prefs.result.returncode,
            1,
            bad_prefs.result.stdout + bad_prefs.result.stderr,
        )

        (data_dir / "additional_trackers_from_url.txt").write_text(
            "https://stale.example.org/announce\n"
        )
        bad_cache = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            project=project,
            FAKE_PREFERENCES=self._private_tracker_prefs(),
            FAKE_PS_SERVICES="gluetun,qbittorrent",
        )
        self.assertEqual(
            bad_cache.result.returncode,
            1,
            bad_cache.result.stdout + bad_cache.result.stderr,
        )
        self.assertIn("additional_trackers_from_url.txt", bad_cache.result.stderr)

    def test_private_tracker_mode_rejects_stray_trackers_sync_container(self) -> None:
        project, _ = self._make_proxy_project(
            "TZ=Europe/Berlin\nTRACKER_MODE=private\n"
        )
        conf_dir = project / "qbittorrent/config/qBittorrent/config"
        conf_dir.mkdir(parents=True, exist_ok=True)
        seed = (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text()
        priv_conf, _ = QBT_POLICY.qbt_apply_tracker_mode_text(seed, "private")
        (conf_dir / "qBittorrent.conf").write_text(priv_conf)
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            project=project,
            FAKE_PREFERENCES=self._private_tracker_prefs(),
            FAKE_PS_SERVICES="gluetun,qbittorrent",
            FAKE_LABELLED_SERVICES="trackers-sync",
        )
        self.assertEqual(
            run.result.returncode, 1, run.result.stdout + run.result.stderr
        )
        self.assertIn("trackers-sync", run.result.stderr)

    def test_socks5_enabled_passes_live_guard_probe_and_catches_egress_leak(
        self,
    ) -> None:
        import importlib.util
        import threading

        spec = importlib.util.spec_from_file_location(
            "proxy_guard_checker_test", REPO / "gluetun/proxy-guard.py"
        )
        assert spec and spec.loader
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)

        # Start a real Socks5GuardServer on an ephemeral loopback port so
        # check-connection.sh exercises `helper socks5-probe` end to end.
        client_secret = "-".join(("cli", "fixture", "cred"))
        s5_server = guard.Socks5GuardServer(
            ("127.0.0.1", 0),
            client_user="cliuser",
            client_password=client_secret,
            upstream_auth_header="Basic dXA6cHc=",
            upstream_host="127.0.0.1",
            upstream_port=1,
        )
        s5_port = s5_server.server_address[1]
        s5_thread = threading.Thread(
            target=s5_server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        s5_thread.start()
        try:
            project, _ = self._make_proxy_project(
                f"TZ=Europe/Berlin\nVPN_PROXY_ENABLED=1\n"
                f"VPN_SOCKS5_ENABLED=1\nVPN_SOCKS5_PORT={s5_port}\n"
            )
            (project / "secrets/proxy_client_user").write_text("cliuser\n")
            (project / "secrets/proxy_client_user").chmod(0o600)
            (project / "secrets/proxy_client_password").write_text(
                f"{client_secret}\n"
            )
            (project / "secrets/proxy_client_password").chmod(0o600)

            proxy_ports = (
                f"8888/tcp -> 127.0.0.1:8888\n1080/tcp -> 127.0.0.1:{s5_port}"
            )
            ok_run = self.run_connection_checker(
                "8080/tcp -> 127.0.0.1:8080",
                project=project,
                FAKE_GLUETUN_ENV=json.dumps(self.PROXY_GLUETUN_ENV),
                FAKE_PROXY_PORTS=proxy_ports,
            )
            self.assertEqual(
                ok_run.result.returncode,
                0,
                ok_run.result.stdout + ok_run.result.stderr,
            )
            self.assertIn("SOCKS5h listener routes HTTPS", ok_run.result.stdout)
            self.assertIn(
                "PASS: the SOCKS5h listener refuses unauthenticated",
                ok_run.result.stdout,
            )
            self.assertNotIn("PASS: the SOCKS5h listener", ok_run.result.stderr)

            for source, address, extra_env in (
                ("Mac", "198.51.100.10", {}),
                ("VM", "192.0.2.44", {}),
                (
                    "Mac-when-vpn-probe-fails",
                    "198.51.100.10",
                    {
                        "FAKE_VPN_IPV4_EXIT": "1",
                        "FAKE_PROXY_EXIT_IP": "203.0.113.55",
                    },
                ),
            ):
                with self.subTest(leak_target=source):
                    leak_run = self.run_connection_checker(
                        "8080/tcp -> 127.0.0.1:8080",
                        project=project,
                        FAKE_GLUETUN_ENV=json.dumps(self.PROXY_GLUETUN_ENV),
                        FAKE_PROXY_PORTS=proxy_ports,
                        FAKE_ENGINE_IP="192.0.2.44",
                        FAKE_SOCKS5_EXIT_IP=address,
                        **extra_env,
                    )
                    self.assertEqual(
                        leak_run.result.returncode,
                        3,
                        leak_run.result.stdout + leak_run.result.stderr,
                    )
                    self.assertIn("LEAK", leak_run.result.stderr)
        finally:
            s5_server.shutdown()
            s5_server.server_close()
            s5_thread.join(timeout=2)

    def test_corrupt_catalog_does_not_fail_and_report_writes_typed_ports_and_geoip(
        self,
    ) -> None:
        from support import build_mmdb

        root = self.temporary_directory()
        corrupt_catalog = root / "servers.json"
        corrupt_catalog.write_text("{not valid json", encoding="utf-8")
        geoip_db = root / "dbip-city-lite.mmdb"
        geoip_db.write_bytes(
            build_mmdb(
                {
                    "country": {"names": {"en": "Switzerland"}},
                    "city": {"names": {"en": "Zurich"}},
                }
            )
        )
        report_file = root / "checker-report.json"

        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_GLUETUN_ENV=json.dumps(
                {
                    "VPN_PORT_FORWARDING": "on",
                    "PORT_FORWARD_ONLY": "on",
                    "SECURE_CORE_ONLY": "off",
                }
            ),
            FAKE_FORWARDED_PORT="6881\n",
            VPN_MODE="port-forwarding",
            PROTON_CATALOG_PATH=str(corrupt_catalog),
            GEOIP_DB_PATH=str(geoip_db),
            STACK_CHECKER_REPORT_FILE=str(report_file),
        )
        self.assertEqual(
            run.result.returncode, 0, run.result.stdout + run.result.stderr
        )
        self.assertIn("could not be read", run.result.stdout)
        report = json.loads(report_file.read_text(encoding="utf-8"))
        self.assertIsInstance(report["listen_port"], int)
        self.assertEqual(report["listen_port"], 6881)
        self.assertIsInstance(report["forwarded_port"], int)
        self.assertEqual(report["forwarded_port"], 6881)
        self.assertEqual(report["geoip_country"], "Switzerland")
        self.assertEqual(report["geoip_city"], "Zurich")

    def test_degraded_not_ready_returns_unknown_when_containment_or_baseline_unverified(
        self,
    ) -> None:
        state_file = self.temporary_directory() / "state.json"
        state_file.write_text(json.dumps({"gluetun-id": {"health": "unhealthy"}}))
        for label, extra_env in (
            ("control-server-unknown", {"FAKE_CONTROL_EXIT": "1"}),
            (
                "ipv6-probe-unknown",
                {
                    "FAKE_IPV6_ROUTES": "2000::/3 dev eth0\n",
                    "FAKE_VPN_IPV6_WGET_EXIT": "1",
                },
            ),
            (
                "active-egress-without-host-baseline",
                {"FAKE_HOST_IPV4_EXIT": "1"},
            ),
            (
                "unattempted-ipv4-empty-check-url",
                {"IP_CHECK_URL": ""},
            ),
            (
                "unattempted-ipv4-broken-tmpdir",
                {"TMPDIR": str(self.temporary_directory() / "absent-tmp")},
            ),
            (
                "non-ipv4-http-200-body-from-gluetun",
                {"FAKE_VPN_IP": "<html>rate-limited</html>"},
            ),
        ):
            with self.subTest(case=label):
                run = self.run_connection_checker(
                    "8080/tcp -> 127.0.0.1:8080",
                    FAKE_INSPECT_STATE_FILE=str(state_file),
                    **extra_env,
                )
                self.assertEqual(
                    run.result.returncode,
                    2,
                    run.result.stdout + run.result.stderr,
                )

    def test_stopped_qbittorrent_still_checks_wildcard_dns_and_mtu(self) -> None:
        state_file = self.temporary_directory() / "state.json"
        state_file.write_text(json.dumps({"qbt-id": {"running": False}}))

        # Wildcard [::]:53 socket with failing 127.0.0.1:53 probe must exit 2, not 5.
        run_dns = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_INSPECT_STATE_FILE=str(state_file),
            FAKE_DNS_TCP_ADDRESS="::",
            FAKE_DNS_UDP_ADDRESS="::",
            FAKE_DNS_PROBE_EXIT="1",
            LISTEN_RECHECK_SECONDS="0",
        )
        self.assertEqual(
            run_dns.result.returncode,
            2,
            run_dns.result.stdout + run_dns.result.stderr,
        )

        # Mismatched WIREGUARD_MTU while qBittorrent is stopped must exit 1 (FAIL).
        run_mtu = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            FAKE_INSPECT_STATE_FILE=str(state_file),
            WIREGUARD_MTU="1320",
            FAKE_GLUETUN_ENV=json.dumps({"WIREGUARD_MTU": "1320"}),
            FAKE_TUN0_LINK=(
                "3: tun0: <POINTOPOINT,UP> mtu 1420 qdisc noqueue state UNKNOWN"
            ),
        )
        self.assertEqual(
            run_mtu.result.returncode,
            1,
            run_mtu.result.stdout + run_mtu.result.stderr,
        )
        self.assertIn("tun0 MTU is 1420", run_mtu.result.stderr)

    def test_ipv6_leak_persists_status_and_journal_even_with_broken_tmpdir(
        self,
    ) -> None:
        project, _ = self._make_proxy_project("TZ=Europe/Berlin\n")
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            project=project,
            FAKE_IPV6_ROUTES="2000::/3 dev eth0\n",
            FAKE_VPN_IPV6="2001:db8::55\n",
            TMPDIR=str(project.parent / "missing-tmpdir"),
        )
        self.assertEqual(
            run.result.returncode, 3, run.result.stdout + run.result.stderr
        )
        status = json.loads(
            (project / ".monitor/status.json").read_text(encoding="utf-8")
        )
        self.assertEqual(status["state"], "leak")
        self.assertEqual(status["monitor"]["last_exit_code"], 3)
        history_files = list((project / ".monitor").glob("history-*.jsonl"))
        self.assertTrue(history_files, "expected journal entry despite broken TMPDIR")

    def test_empty_catalog_and_geoip_env_vars_fall_back_to_defaults(self) -> None:
        project, _ = self._make_proxy_project("TZ=Europe/Berlin\n")
        catalog = project / "state/servers.json"
        catalog.parent.mkdir(parents=True, exist_ok=True)
        catalog.write_text(
            json.dumps(
                {
                    "protonvpn": {
                        "servers": [
                            {
                                "vpn": "wireguard",
                                "country": "Switzerland",
                                "server_name": "CH#42",
                                "ips": ["203.0.113.20"],
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        run = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080",
            project=project,
            PROTON_CATALOG_PATH="",
            GEOIP_DB_PATH="",
        )
        self.assertEqual(
            run.result.returncode, 0, run.result.stdout + run.result.stderr
        )
        self.assertIn("Proton server CH#42 in Switzerland", run.result.stdout)

    def test_cleanup_vm_cidfile_runs_after_tracker_cancelled(self) -> None:
        from unittest.mock import patch

        from gluetun_stack import checker as CHECKER
        from gluetun_stack import checker_egress as CHECKER_EGRESS

        root = self.temporary_directory()
        session = CHECKER.CheckerSession(
            code_dir=REPO,
            state_dir=root,
            show_ips=False,
            listen_recheck_seconds=0,
        )
        session.engine = "docker"
        session.endpoint = "unix:///tmp/colima.sock"
        cidfile = root / "vm.cid"
        cidfile.write_text("vmprobe12345\n", encoding="utf-8")
        session.tracker.kill_all()
        self.assertTrue(session.tracker.cancelled.is_set())

        seen_calls: list[list[str]] = []

        def fake_tracked(tracker, cmd, seconds, byte_limit, **kwargs):
            del seconds, byte_limit, kwargs
            self.assertFalse(tracker.cancelled.is_set())
            seen_calls.append(list(cmd))
            return 0, b""

        with patch.object(
            CHECKER_EGRESS, "run_tracked_bounded", side_effect=fake_tracked
        ):
            CHECKER_EGRESS.cleanup_vm_cidfile(session, cidfile)
        self.assertEqual(
            seen_calls,
            [
                [
                    "docker",
                    "--host",
                    "unix:///tmp/colima.sock",
                    "rm",
                    "-f",
                    "vmprobe12345",
                ]
            ],
        )

    def test_checker_reuses_parsed_dotenv_for_dns_and_maps_oserror_to_unknown(
        self,
    ) -> None:
        from unittest.mock import patch

        from gluetun_stack import checker as CHECKER
        from gluetun_stack import checker_egress as CHECKER_EGRESS

        project, _ = self._make_proxy_project(
            "TZ=Europe/Berlin\nDNS_UPSTREAM_RESOLVERS=not-a-valid-provider\n"
        )
        bad_dns = self.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", project=project
        )
        self.assertEqual(bad_dns.result.returncode, 1, bad_dns.result.stderr)
        self.assertIn("invalid DNS_UPSTREAM_RESOLVERS", bad_dns.result.stderr)

        # An OSError during DNS config resolution must yield exit 2 (UNKNOWN),
        # never exit 1 (FAIL), and resolve_dns_config must receive the cached
        # dotenv_raw map rather than re-reading .env from disk.
        env_path = project / ".env"
        env_path.write_text("DNS_UPSTREAM_RESOLVERS=cloudflare,quad9\n")
        env_path.chmod(0o600)
        session = CHECKER.CheckerSession(
            code_dir=REPO,
            state_dir=project,
            show_ips=False,
            listen_recheck_seconds=0,
        )
        seen_dotenv_raw: list[object] = []

        def fake_resolve_dns(path, *, dotenv_raw=None, **_kwargs):
            del path
            seen_dotenv_raw.append(dotenv_raw)
            raise OSError("simulated unreadable .env")

        def fake_engine_bounded(seconds, byte_limit, args, *, stderr=None):
            del seconds, byte_limit, stderr
            if args[:2] == ["inspect", "--format"]:
                fmt = args[2]
                if "#SEARCH#" in fmt:
                    return 0, b"1.1.1.1\n#SEARCH#\n.\n"
                if ".Config.Env" in fmt:
                    return 0, b"FIREWALL=on\n"
            return 0, b""

        with (
            patch.object(
                CHECKER,
                "resolve_runtime_init",
                return_value=(
                    0,
                    {
                        "engine": "podman",
                        "name": "podman-machine-default",
                        "endpoint": "unix:///tmp/podman.sock",
                    },
                    "",
                    "",
                ),
            ),
            patch.object(CHECKER, "runtime_preflight", return_value=0),
            patch.object(
                CHECKER,
                "probe_compose_ready",
                return_value=(0, "podman", True, "podman-machine-default"),
            ),
            patch.object(
                session,
                "_read_service_ids",
                side_effect=lambda: (
                    setattr(session, "gluetun_id", "gluetun-id"),
                    setattr(session, "qbt_id", "qbt-id"),
                    setattr(session, "sync_id", "sync-id"),
                    True,
                )[-1],
            ),
            patch.object(session, "engine_bounded", side_effect=fake_engine_bounded),
            patch.object(
                CHECKER, "resolve_dns_config", side_effect=fake_resolve_dns
            ),
            self.assertRaises(CHECKER_EGRESS.CheckerExit) as ctx,
        ):
            session.check_prepare()
        self.assertEqual(ctx.exception.code, 2)
        self.assertEqual(len(seen_dotenv_raw), 1)
        self.assertIsInstance(seen_dotenv_raw[0], dict)


class CheckerReportVerbTests(ScriptTestCase):
    def test_named_options_reach_the_report(self) -> None:
        report = self.temporary_directory() / "report.json"
        STATUS_REPORT.write_checker_report(
            report,
            0,
            "port-forwarding",
            "",
            "",
            0,
            0,
            stack_profile="full",
            proxy_enabled=True,
            proxy_port=8890,
            proxy_failed=0,
            proxy_unknown=1,
            tracker_mode="private",
            socks5_enabled=True,
            socks5_port=1081,
            socks5_failed=1,
            socks5_unknown=0,
        )
        written = json.loads(report.read_text())
        expected = {
            "exit_code": 0,
            "vpn_mode": "port-forwarding",
            "tracker_mode": "private",
            "webui_reachable": True,
            "proxy_enabled": True,
            "proxy_port": 8890,
            "socks5_enabled": True,
            "socks5_port": 1081,
        }
        self.assertEqual({key: written[key] for key in expected}, expected)
        self.assertEqual(stat.S_IMODE(report.stat().st_mode), 0o600)

        STATUS_REPORT.write_checker_report(
            report,
            0,
            "port-forwarding",
            "",
            "",
            0,
            1,
            stack_profile="full",
            proxy_enabled=True,
            proxy_port=8888,
            proxy_failed=0,
            proxy_unknown=1,
            tracker_mode="private",
            socks5_enabled=True,
            socks5_port=1081,
            socks5_failed=1,
            socks5_unknown=0,
        )
        written = json.loads(report.read_text())
        self.assertFalse(written["webui_reachable"])
        self.assertEqual(written["proxy_port"], 8888)


if __name__ == "__main__":
    unittest.main()
