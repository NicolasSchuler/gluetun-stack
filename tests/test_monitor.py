"""monitor-stack.sh: events, verdict handling, locking, private state."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import threading
import time
import unittest

from support import (
    JOURNAL,
    REPO,
    MonitorFixture,
    compose_service,
    install_fake_podman,
    link_project_script,
    monitor_environment,
    read_json_lines,
    write_executable,
)


class MonitorTests(MonitorFixture):
    def test_recovery_is_checked_even_when_the_signature_returns_to_normal(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        sequence = self.monitor_sequence(
            root, [{}, {"gluetun-id": {"health": "unhealthy"}}, {}, {}]
        )
        result = self.run_monitor(project, root / "bin", root, **sequence,
                                  MONITOR_BACKSTOP_SECONDS="0",
                                  MONITOR_MAX_TICKS="4")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check", "check", "check"])
        self.assertIn("live check (the stack recovered",
                      (project / ".monitor/monitor.log").read_text())

    def test_rate_limited_recovery_stays_pending(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        sequence = self.monitor_sequence(
            root, [{}, {"gluetun-id": {"health": "unhealthy"}}, {}, {}, {}]
        )
        # The recovery at tick 3 is within the 60-second interval. Only tick 5
        # permits a check, so clearing the event early would lose it entirely.
        write_executable(fake_bin / "date", r'''
            #!/usr/bin/env python3
            import os
            from pathlib import Path
            tick = Path(os.environ["FAKE_MONITOR_TICK_FILE"])
            seen = int(tick.read_text()) if tick.exists() else 0
            print(100 if seen < 5 else 200)
        ''')
        result = self.run_monitor(project, fake_bin, root, **sequence,
                                  MONITOR_MIN_CHECK_INTERVAL_SECONDS="60",
                                  MONITOR_BACKSTOP_SECONDS="0",
                                  MONITOR_MAX_TICKS="5")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check", "check"])

    def test_changes_during_later_verification_are_checked_again(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        self.install_changing_route(fake_bin)
        state = root / "state.json"
        state.write_text("{}")
        write_executable(project / "check-connection.sh", r'''
            #!/usr/bin/env python3
            import json, os
            from pathlib import Path
            log = Path(os.environ["CHECK_LOG"])
            previous = log.read_text() if log.exists() else ""
            log.write_text(previous + "check\n")
            if previous == "check\n":
                Path(os.environ["FAKE_INSPECT_STATE_FILE"]).write_text(json.dumps({
                    "gluetun-id": {"restart_count": 1,
                                   "started_at": "2026-09-04T12:00:00Z"}
                }))
        ''')
        result = self.run_monitor(
            project, fake_bin, root, ROUTE_COUNTER=str(root / "route.count"),
            ROUTE_CHANGES_AFTER="3", FAKE_INSPECT_STATE_FILE=str(state),
            MONITOR_MAX_TICKS="4", MONITOR_BACKSTOP_SECONDS="0",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check"] * 3)
        self.assertIn("changed during verification; retrying",
                      (project / ".monitor/monitor.log").read_text())

    def test_failed_degraded_teardown_keeps_retrying(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        sequence = self.monitor_sequence(
            root, [{"gluetun-id": {"health": "unhealthy"}}]
        )
        result = self.run_monitor(
            project, root / "bin", root, **sequence,
            MONITOR_UNHEALTHY_GRACE_SECONDS="1", MONITOR_MAX_TICKS="4",
            FAKE_STOP_EXIT="1",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(len(self.lines(root / "stop.log")), 2)
        self.assertIn("reached MONITOR_MAX_TICKS=4",
                      (project / ".monitor/monitor.log").read_text())

    def test_each_partial_removal_is_degraded_until_teardown(self):
        for missing in ("gluetun", "qbittorrent", "trackers-sync"):
            with self.subTest(service=missing):
                root = self.temporary_directory()
                project = self.build_monitor_project(root)
                install_fake_podman(root / "bin")
                sequence = self.monitor_sequence(root, [{}, {"missing": [missing]}])
                result = self.run_monitor(
                    project, root / "bin", root, **sequence,
                    MONITOR_UNHEALTHY_GRACE_SECONDS="1", MONITOR_MAX_TICKS="4",
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                expected_checks = (
                    ["check"] if missing == "gluetun" else ["check", "check"]
                )
                self.assertEqual(self.lines(root / "check.log"), expected_checks)
                self.assertEqual(self.lines(root / "stop.log"),
                                 ["stop-stack --timeout 0"])
                self.assertNotIn("the project's containers are gone",
                                 (project / ".monitor/monitor.log").read_text())

    def test_monitor_state_is_private_and_outside_container_mounts(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        # A hostile legacy log/rotation link must not affect the host-only state.
        old = project / "state/monitor"
        old.mkdir(parents=True)
        victim = root / "host-file"
        victim.write_text("untouched\n")
        (old / "monitor.log").write_text("controlled\n" * 2100)
        (old / "monitor.log.tail").symlink_to(victim)
        result = self.run_monitor(project, root / "bin", root, MONITOR_MAX_TICKS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(victim.read_text(), "untouched\n")
        self.assertEqual((project / ".monitor").stat().st_mode & 0o777, 0o700)
        self.assertEqual((project / ".monitor/monitor.log").stat().st_mode & 0o777,
                         0o600)
        for service, compose_file in (
            ("gluetun", "compose.yaml"),
            ("qbittorrent", "compose.qbittorrent.yaml"),
            ("trackers-sync", "compose.trackers.yaml"),
        ):
            volumes = compose_service(REPO / compose_file, service)["volumes"]
            self.assertFalse(any(".monitor" in volume for volume in volumes))

    def test_monitor_rejects_linked_state_without_touching_targets(self):
        for target in ("directory", "log", "hardlink", "lock", "pid"):
            with self.subTest(target=target):
                root = self.temporary_directory()
                project = self.build_monitor_project(root)
                install_fake_podman(root / "bin")
                external = root / "external"
                external.mkdir()
                victim = external / "victim"
                victim.write_text("untouched\n")
                state = project / ".monitor"
                if target == "directory":
                    state.symlink_to(external)
                else:
                    state.mkdir()
                    if target == "log":
                        (state / "monitor.log").symlink_to(victim)
                    elif target == "hardlink":
                        (state / "monitor.log").hardlink_to(victim)
                    elif target == "lock":
                        (state / "lock").symlink_to(external)
                    else:
                        (state / "lock").mkdir()
                        (state / "lock/pid").symlink_to(victim)
                result = self.run_monitor(project, root / "bin", root,
                                          MONITOR_MAX_TICKS="1")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("could not open private monitor state", result.stderr)
                self.assertEqual(victim.read_text(), "untouched\n")
                self.assertEqual(self.lines(root / "check.log"), [])

    def test_log_rotation_never_uses_a_planted_temporary_link(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        state = project / ".monitor"
        state.mkdir()
        log = state / "monitor.log"
        log.write_text("x" * (5 * 1024 * 1024))
        victim = root / "host-file"
        victim.write_text("untouched\n")
        (state / "monitor.log.tail").symlink_to(victim)
        result = self.run_monitor(project, root / "bin", root, MONITOR_MAX_TICKS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(victim.read_text(), "untouched\n")
        self.assertLess(log.stat().st_size, 3 * 1024 * 1024)
        self.assertIn("reached MONITOR_MAX_TICKS", log.read_text())

    def test_steady_state_runs_no_checks_and_stops_nothing(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")

        result = self.run_monitor(project, root / "bin", root)

        self.assertEqual(result.returncode, 0, result.stderr)
        # The first snapshot must be freshly checked before it is accepted as a
        # baseline; a startup check cannot prove a restart did not land in the
        # handoff gap.
        self.assertEqual(self.lines(root / "check.log"), ["check"])
        self.assertEqual(self.lines(root / "stop.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("initial verification completed", log)
        self.assertNotIn("the stack or the host network changed", log)

    def test_a_host_network_change_runs_the_live_check_once(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        self.install_changing_route(fake_bin)

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            ROUTE_COUNTER=str(root / "route.count"),
            ROUTE_CHANGES_AFTER="3",
            MONITOR_MAX_TICKS="4",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        # One initial check establishes the handoff baseline; the changed route
        # then causes exactly one more check, and its refreshed baseline does
        # not re-trigger on later ticks.
        self.assertEqual(len(self.lines(root / "check.log")), 2)
        self.assertEqual(self.lines(root / "stop.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("the stack or the host network changed", log)
        self.assertIn("the live check passed", log)

    def test_a_container_restart_runs_the_live_check_once(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        # The first stable handoff consumes six state reads (two batched
        # inspects across 3 services); the seventh lands on the next tick and
        # simulates Gluetun restarting after readiness.
        after = root / "after.json"
        after.write_text(
            json.dumps(
                {
                    "gluetun-id": {
                        "restart_count": 1,
                        "started_at": "2026-01-02T00:00:00Z",
                    }
                }
            )
        )

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_INSPECT_STATE_AFTER_FILE=str(after),
            FAKE_INSPECT_MUTATE_AFTER="7",
            FAKE_INSPECT_COUNTER=str(root / "inspect.count"),
            MONITOR_MAX_TICKS="4",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.lines(root / "check.log")), 2)
        self.assertEqual(self.lines(root / "stop.log"), [])
        self.assertIn(
            "the stack or the host network changed",
            (project / ".monitor/monitor.log").read_text(),
        )

    def test_a_failed_verdict_tears_the_stack_down_through_stop_stack(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        self.install_changing_route(fake_bin)

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_CHECK_EXIT="1",
            ROUTE_COUNTER=str(root / "route.count"),
        )

        # Exit 1 is a verdict about the stack, so it comes down: stopped at once
        # with the checker's leak-path stop, then removed through the verified
        # teardown rather than any removal sequence of the monitor's own.
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(len(self.lines(root / "check.log")), 1)
        stop_calls = self.lines(root / "stop.log")
        self.assertEqual(stop_calls, ["stop-stack --timeout 0"])
        self.assertEqual(
            self.engine_stops(root), [["0", "qbt-id", "sync-id", "gluetun-id"]]
        )
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("ALERT", log)
        self.assertIn("the live check failed", log)

    def test_unwritable_checker_state_does_not_trigger_shutdown(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        link_project_script(
            REPO / "check-connection.sh", project / "check-connection.sh"
        )
        result = self.run_monitor(
            project, fake_bin, root, TMPDIR=str(root / "absent"), MONITOR_MAX_TICKS="1"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn(
            "UNKNOWN: could not create a temporary checker state directory", log
        )
        self.assertEqual(self.lines(root / "stop.log"), [])
        self.assertEqual(self.engine_stops(root), [])

    def test_unmade_checks_never_tear_the_stack_down(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_CHECK_EXIT="2",
            MONITOR_BACKSTOP_SECONDS="1",
            MONITOR_BACKSTOP_JITTER_SECONDS="0",
            MONITOR_MAX_CONSECUTIVE_UNKNOWN="3",
            MONITOR_MAX_TICKS="7",
        )

        # Exit 2 says nothing about the stack, so no number of them may take it
        # down; the operator is told once that it runs unverified.
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(len(self.lines(root / "check.log")), 3)
        self.assertEqual(self.lines(root / "stop.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("UNKNOWN", log)
        self.assertEqual(log.count("ALERT"), 1)

    def test_unexpected_checker_exit_remains_unknown_and_retries(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_CHECK_EXIT="125",
            MONITOR_MAX_CONSECUTIVE_UNKNOWN="2",
            MONITOR_MAX_TICKS="3",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(len(self.lines(root / "check.log")), 2)
        self.assertEqual(self.lines(root / "stop.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("exited unexpectedly", log)
        self.assertIn("ALERT", log)

    def engine_stops(self, root) -> list[list[str]]:
        """Engine stop calls, without the engine-specific timeout option."""
        return [
            entry["argv"][2:]
            for entry in read_json_lines(root / "podman.jsonl")
            if entry["argv"] and entry["argv"][0] == "stop"
        ]

    def test_a_teardown_verdict_does_not_wait_for_the_lifecycle_lock(self) -> None:
        # An operator's Compose command (restart, pull, an interactive exec)
        # holds lifecycle.guard for as long as it runs, and stop-stack.sh
        # refuses while it does. A failed verdict must still stop the
        # containers at once, and the verified removal keeps being retried.
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        # The stub teardown takes the guard exactly as stop-stack.sh does.
        write_executable(
            project / "stop-stack.sh",
            """
            #!/bin/sh
            set -eu
            project_dir=$(cd -- "$(dirname -- "$0")" && pwd)
            . "$project_dir/lib/container-runtime.sh"
            if [ "${STACK_LIFECYCLE_PID:-}" != "$$" ]; then
              exec python3 "$project_dir/lib/stack_entry.py" lifecycle-exec \
                "$project_dir" "$project_dir/${0##*/}" "$@"
            fi
            printf 'stop-stack %s\\n' "$*" >>"$STOP_LOG"
            """,
        )
        monitor_dir = project / ".monitor"
        monitor_dir.mkdir(mode=0o700)
        guard = os.open(monitor_dir / "lifecycle.guard", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.run_monitor(
                project,
                fake_bin,
                root,
                FAKE_CHECK_EXIT="1",
                MONITOR_MAX_TICKS="2",
                MONITOR_ALERT_COMMAND=":",
            )
        finally:
            os.close(guard)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "stop.log"), [])
        stops = self.engine_stops(root)
        self.assertGreaterEqual(len(stops), 1)
        self.assertEqual(stops[0], ["0", "qbt-id", "sync-id", "gluetun-id"])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("stopped the project's containers immediately", log)
        self.assertIn("teardown failed", log)

    def test_a_leak_verdict_alerts_without_touching_the_stack(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        self.install_changing_route(fake_bin)

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_CHECK_EXIT="3",
            ROUTE_COUNTER=str(root / "route.count"),
        )

        # The checker has already torn the stack down; a second teardown would
        # only race it. The lock goes with the monitor, the log stays behind.
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.lines(root / "stop.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("LEAK", log)
        self.assertFalse((project / ".monitor/lock").exists())
        self.assertTrue((project / ".monitor/monitor.log").exists())

    def test_a_leak_alert_says_what_was_observed(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        reason = "the exit equals the Mac & do shell script"

        result = self.run_monitor(
            project, fake_bin, root, FAKE_CHECK_EXIT="3", FAKE_CHECK_REASON=reason
        )

        self.assertEqual(result.returncode, 1, result.stderr)
        status = json.loads((project / ".monitor/status.json").read_text())
        self.assertIn(reason, status["last_alert"]["message"])
        # The notification text is an argument to the script, never its source.
        arguments = (fake_bin / "osascript.args").read_text().splitlines()
        self.assertEqual(
            arguments[:6],
            [
                "-e",
                "on run argv",
                "-e",
                "display notification (item 1 of argv)",
                "-e",
                "end run",
            ],
        )
        self.assertTrue(arguments[6].startswith("stack monitor: LEAK:"), arguments)
        self.assertIn(reason, arguments[6])

    def test_the_monitor_records_how_it_ended(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)

        self.run_monitor(project, fake_bin, root, FAKE_CHECK_EXIT="1")
        events = [
            (record["event"], record.get("cause", ""))
            for record in JOURNAL.read_events(project)
        ]
        self.assertEqual(events[0][0], "monitor-start")
        self.assertIn("alert", [event for event, _ in events])
        self.assertEqual(
            events[-1],
            ("monitor-stop", "finished: the stack was stopped after a verdict"),
        )

    def test_an_incomplete_leak_shutdown_falls_back_to_verified_teardown(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)

        result = self.run_monitor(project, fake_bin, root, FAKE_CHECK_EXIT="4")

        # Exit 4 confirms a leak but says the checker's own emergency stop did
        # not finish. It must therefore go through stop-stack, unlike exit 3.
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.lines(root / "stop.log"), ["stop-stack --timeout 0"])
        self.assertIn(
            "could not stop every container",
            (project / ".monitor/monitor.log").read_text(),
        )

    def test_a_failed_teardown_keeps_the_monitor_retrying(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_CHECK_EXIT="1",
            FAKE_STOP_EXIT="1",
            MONITOR_MAX_TICKS="3",
        )

        # A failed teardown must not make a known-bad stack unwatched. The
        # monitor keeps its event unacknowledged and retries on later ticks.
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(len(self.lines(root / "stop.log")), 2)
        self.assertIn(
            "teardown failed",
            (project / ".monitor/monitor.log").read_text(),
        )

    def test_confirmed_leak_teardown_retries_without_another_probe(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        write_executable(
            project / "check-connection.sh",
            '''
            #!/bin/sh
            [ ! -e "$CHECK_LOG" ] || exit 2
            printf 'leak\n' >"$CHECK_LOG"
            exit 4
            ''',
        )
        result = self.run_monitor(
            project, fake_bin, root, FAKE_STOP_FAIL_ID="qbt-id", FAKE_STOP_EXIT="1",
            MONITOR_MAX_TICKS="3", MONITOR_ALERT_COMMAND=":",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "stop.log"), ["stop-stack --timeout 0"] * 3)
        self.assertEqual(self.lines(root / "check.log"), ["leak"])

    def test_status_says_when_a_leaked_stack_is_confirmed_down(self) -> None:
        # 4 means "containers may still be running", which makes the app offer an
        # emergency stop. It must end once a teardown has verified the removal.
        for fails, expected in ((True, 4), (False, 3)):
            with self.subTest(teardown_fails=fails):
                root = self.temporary_directory()
                project = self.build_monitor_project(root)
                fake_bin = root / "bin"
                install_fake_podman(fake_bin)
                self.run_monitor(
                    project,
                    fake_bin,
                    root,
                    FAKE_CHECK_EXIT="4",
                    FAKE_STOP_EXIT="1" if fails else "0",
                    MONITOR_MAX_TICKS="2",
                    MONITOR_ALERT_COMMAND=":",
                )
                status = json.loads((project / ".monitor/status.json").read_text())
                self.assertEqual(status["state"], "leak")
                self.assertEqual(status["monitor"]["last_exit_code"], expected)

    def test_stopped_gluetun_is_not_probed_until_degraded_teardown(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        state = root / "state.json"
        state.write_text(json.dumps({"gluetun-id": {"running": False}}))

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_INSPECT_STATE_FILE=str(state),
            MONITOR_UNHEALTHY_GRACE_SECONDS="2",
            MONITOR_MAX_TICKS="6",
        )

        # When Gluetun itself is not running there is no live namespace to
        # probe; honor the grace window and tear down if it persists.
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), [])
        self.assertEqual(self.lines(root / "stop.log"), ["stop-stack --timeout 0"])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("degraded state", log)
        self.assertIn("stayed degraded", log)

    def test_degraded_running_gluetun_tears_down_immediately_on_fail_or_leak(
        self,
    ) -> None:
        # While Gluetun is running in a degraded state (unhealthy Gluetun or
        # stopped sibling service), check-connection.sh must still run so a
        # firewall failure (1) or leak (3/4) tears down immediately instead of
        # hiding behind MONITOR_UNHEALTHY_GRACE_SECONDS (180s).
        cases = [
            (
                "unhealthy-gluetun-fail-1",
                {"gluetun-id": {"health": "unhealthy"}},
                1,
                True,
            ),
            (
                "unhealthy-gluetun-leak-3",
                {"gluetun-id": {"health": "unhealthy"}},
                3,
                False,
            ),
            (
                "unhealthy-gluetun-leak-4",
                {"gluetun-id": {"health": "unhealthy"}},
                4,
                True,
            ),
            ("stopped-sync-fail-1", {"sync-id": {"running": False}}, 1, True),
        ]
        for label, degraded_state, checker_rc, expect_stop_script in cases:
            with self.subTest(case=label):
                root = self.temporary_directory()
                project = self.build_monitor_project(root)
                fake_bin = root / "bin"
                install_fake_podman(fake_bin)
                write_executable(
                    project / "check-connection.sh",
                    "#!/bin/sh\n"
                    'echo check >>"$CHECK_LOG"\n'
                    f"exit {checker_rc}\n",
                )
                state = root / "state.json"
                state.write_text(json.dumps(degraded_state))
                result = self.run_monitor(
                    project,
                    fake_bin,
                    root,
                    FAKE_INSPECT_STATE_FILE=str(state),
                    MONITOR_UNHEALTHY_GRACE_SECONDS="180",
                    MONITOR_MAX_TICKS="3",
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(self.lines(root / "check.log"), ["check"])
                if expect_stop_script:
                    self.assertEqual(
                        self.lines(root / "stop.log"), ["stop-stack --timeout 0"]
                    )
                else:
                    self.assertEqual(self.lines(root / "stop.log"), [])

        # A NOT READY (5) degraded probe honors the grace window without early
        # teardown, keeps status=degraded, and tears down once grace expires.
        nr_root = self.temporary_directory()
        nr_project = self.build_monitor_project(nr_root)
        nr_bin = nr_root / "bin"
        install_fake_podman(nr_bin)
        write_executable(
            nr_project / "check-connection.sh",
            '#!/bin/sh\necho check >>"$CHECK_LOG"\nexit 5\n',
        )
        nr_state = nr_root / "state.json"
        nr_state.write_text(json.dumps({"gluetun-id": {"health": "unhealthy"}}))
        nr_result = self.run_monitor(
            nr_project,
            nr_bin,
            nr_root,
            FAKE_INSPECT_STATE_FILE=str(nr_state),
            MONITOR_UNHEALTHY_GRACE_SECONDS="180",
            MONITOR_MAX_TICKS="2",
        )
        self.assertEqual(nr_result.returncode, 0, nr_result.stderr)
        self.assertEqual(self.lines(nr_root / "check.log"), ["check"])
        self.assertEqual(self.lines(nr_root / "stop.log"), [])
        nr_status = json.loads((nr_project / ".monitor/status.json").read_text())
        self.assertEqual(nr_status["state"], "degraded")

    def test_degraded_signature_drift_retriggers_safety_check(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        # Tick 1: degraded (probe returns 5 -> cached).
        # Tick 2: same degraded state (must not re-probe).
        # Tick 3: Gluetun restarts/mutates while still degraded -> re-probes
        # and returns 1 -> immediate teardown before 180s grace.
        sequence = self.monitor_sequence(
            root,
            [
                {"gluetun-id": {"health": "unhealthy"}},
                {"gluetun-id": {"health": "unhealthy"}},
                {"gluetun-id": {"health": "unhealthy", "restart_count": 1}},
            ],
        )
        write_executable(
            project / "check-connection.sh",
            "#!/bin/sh\n"
            'echo check >>"$CHECK_LOG"\n'
            'count=$(wc -l <"$CHECK_LOG" | tr -d " ")\n'
            'if [ "$count" -eq 1 ]; then exit 5; fi\n'
            "exit 1\n",
        )
        result = self.run_monitor(
            project,
            fake_bin,
            root,
            **sequence,
            MONITOR_UNHEALTHY_GRACE_SECONDS="180",
            MONITOR_MAX_TICKS="4",
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check", "check"])
        self.assertEqual(self.lines(root / "stop.log"), ["stop-stack --timeout 0"])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("the degraded stack changed", log)

    def test_stray_running_extra_container_does_not_cause_clean_exit(self) -> None:
        # With VPN_PROXY_ENABLED=0, active services are gluetun/qbittorrent/
        # trackers-sync. If those disappear while a stray vpn-proxy container
        # remains running, the monitor must NOT exit 0 ("containers are gone");
        # it must stay in degraded mode and tear down the stray project.
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        sequence = self.monitor_sequence(
            root,
            [
                {"missing": ["gluetun", "qbittorrent", "trackers-sync"]},
                {"missing": ["gluetun", "qbittorrent", "trackers-sync"]},
                {"missing": ["gluetun", "qbittorrent", "trackers-sync"]},
            ],
        )
        result = self.run_monitor(
            project,
            fake_bin,
            root,
            **sequence,
            FAKE_EXTRA_SERVICES="vpn-proxy",
            MONITOR_UNHEALTHY_GRACE_SECONDS="1",
            MONITOR_MAX_TICKS="4",
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.lines(root / "stop.log"), ["stop-stack --timeout 0"])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertNotIn("the project's containers are gone", log)
        self.assertIn("degraded state", log)

    def test_immediate_stop_includes_extra_running_containers_alongside_active(
        self,
    ) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        write_executable(
            project / "stop-stack.sh",
            """
            #!/bin/sh
            set -eu
            project_dir=$(cd -- "$(dirname -- "$0")" && pwd)
            . "$project_dir/lib/container-runtime.sh"
            if [ "${STACK_LIFECYCLE_PID:-}" != "$$" ]; then
              exec python3 "$project_dir/lib/stack_entry.py" lifecycle-exec \
                "$project_dir" "$project_dir/${0##*/}" "$@"
            fi
            printf 'stop-stack %s\\n' "$*" >>"$STOP_LOG"
            """,
        )
        monitor_dir = project / ".monitor"
        monitor_dir.mkdir(mode=0o700)
        guard = os.open(monitor_dir / "lifecycle.guard", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.run_monitor(
                project,
                fake_bin,
                root,
                FAKE_CHECK_EXIT="1",
                FAKE_EXTRA_SERVICES="vpn-proxy",
                MONITOR_MAX_TICKS="2",
                MONITOR_ALERT_COMMAND=":",
            )
        finally:
            os.close(guard)

        self.assertEqual(result.returncode, 0, result.stderr)
        stops = self.engine_stops(root)
        self.assertGreaterEqual(len(stops), 1)
        self.assertEqual(
            stops[0], ["0", "proxy-id", "qbt-id", "sync-id", "gluetun-id"]
        )

    def test_the_monitor_exits_when_the_project_is_gone(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)

        result = self.run_monitor(project, fake_bin, root, FAKE_PS_MISSING="1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), [])
        self.assertEqual(self.lines(root / "stop.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("the project's containers are gone", log)

    def test_an_unreadable_engine_never_tears_the_stack_down(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_INSPECT_EXIT="1",
            MONITOR_UNHEALTHY_GRACE_SECONDS="1",
            MONITOR_MAX_CONSECUTIVE_UNKNOWN="2",
            MONITOR_MAX_TICKS="4",
        )

        # A Podman machine restarting or a Mac waking up makes every inspect
        # fail, which is not the same answer as "the containers are not
        # running". Read as degradation it would tear down a healthy stack
        # whose kill switch never lapsed — the unmade-check distinction in the
        # direction that destroys something.
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "stop.log"), [])
        self.assertEqual(self.lines(root / "check.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("could not be read", log)
        self.assertNotIn("degraded state", log)
        self.assertEqual(log.count("ALERT"), 1)

    def test_a_failed_container_listing_is_not_an_absent_project(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)

        result = self.run_monitor(
            project, fake_bin, root, FAKE_PROJECT_LIST_EXIT="1", MONITOR_MAX_TICKS="2"
        )

        # Every service is named in compose.yaml, so an empty listing means the
        # containers are gone. A listing that *failed* says nothing — and
        # exiting on it would leave a running stack with no watcher at all.
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (project / ".monitor/monitor.log").read_text()
        self.assertNotIn("the project's containers are gone", log)
        self.assertIn("could not be read", log)

    def test_the_log_is_re_bounded_while_the_monitor_runs(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        monitor_log = project / ".monitor/monitor.log"

        def flood() -> None:
            # Appended *after* startup, so a monitor that bounds its log once
            # and then never again cannot pass this. It is the growth a
            # long-lived process actually sees: a flapping stack writing
            # several lines a tick, plus a checker transcript per check.
            for _ in range(50):
                if monitor_log.exists() and "watching" in monitor_log.read_text():
                    break
                time.sleep(0.1)
            with monitor_log.open("a") as handle:
                handle.write("".join(f"filler {n}\n" for n in range(25_000)))

        flooder = threading.Thread(target=flood)
        flooder.start()
        self.addCleanup(flooder.join)
        result = self.run_monitor(
            project, fake_bin, root, virtual_clock=False, MONITOR_MAX_TICKS="4"
        )
        flooder.join()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(len(self.lines(monitor_log)), 20_000)
        # Bounded by discarding the oldest, so the newest lines survive.
        self.assertIn("reached MONITOR_MAX_TICKS", monitor_log.read_text())

    def test_a_signal_reaps_an_active_live_checker(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        checker_pid_file = root / "checker.pid"
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
                "CHECK_LOG": str(root / "check.log"),
                "STOP_LOG": str(root / "stop.log"),
                "CHECK_PID_FILE": str(checker_pid_file),
                "FAKE_CHECK_SLEEP": "120",
            }
        )
        monitor = subprocess.Popen(
            [str(project / "monitor-stack.sh")], cwd=project, env=env
        )
        self.addCleanup(monitor.wait)
        self.addCleanup(monitor.kill)
        for _ in range(50):
            if checker_pid_file.exists():
                break
            time.sleep(0.1)
        self.assertTrue(checker_pid_file.exists(), "the checker did not start")
        checker_pid = checker_pid_file.read_text().strip()

        monitor.terminate()
        self.assertEqual(monitor.wait(timeout=15), 143)
        state = subprocess.run(
            ["ps", "-p", checker_pid, "-o", "state="],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        self.assertEqual(state, "", "the active checker outlived its monitor")

    def test_a_second_sigterm_does_not_abort_monitor_cleanup(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        checker_pid_file = root / "checker.pid"
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
                "CHECK_LOG": str(root / "check.log"),
                "STOP_LOG": str(root / "stop.log"),
                "CHECK_PID_FILE": str(checker_pid_file),
                "FAKE_CHECK_SLEEP": "120",
            }
        )
        monitor = subprocess.Popen(
            [str(project / "monitor-stack.sh")], cwd=project, env=env
        )
        self.addCleanup(monitor.wait)
        self.addCleanup(monitor.kill)
        for _ in range(50):
            if checker_pid_file.exists():
                break
            time.sleep(0.1)
        self.assertTrue(checker_pid_file.exists(), "the checker did not start")
        checker_pid = checker_pid_file.read_text().strip()

        monitor.terminate()
        time.sleep(0.15)
        monitor.terminate()
        self.assertEqual(monitor.wait(timeout=15), 143)
        state = subprocess.run(
            ["ps", "-p", checker_pid, "-o", "state="],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        self.assertEqual(state, "", "the active checker outlived its monitor")
        self.assertFalse((project / ".monitor/lock").exists())
        self.assertIn(
            "exiting (signal TERM", (project / ".monitor/monitor.log").read_text()
        )

    def test_the_monitor_stops_on_a_signal_without_waiting_out_its_tick(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
                "CHECK_LOG": str(root / "check.log"),
                "STOP_LOG": str(root / "stop.log"),
                # Far longer than the window stop-stack.sh waits, so a tick
                # that swallowed the signal could not pass this.
                "MONITOR_TICK_SECONDS": "120",
            }
        )
        monitor = subprocess.Popen(
            [str(project / "monitor-stack.sh")], cwd=project, env=env
        )
        self.addCleanup(monitor.wait)
        self.addCleanup(monitor.kill)
        monitor_log = project / ".monitor/monitor.log"
        for _ in range(50):
            if monitor_log.exists() and "watching" in monitor_log.read_text():
                break
            time.sleep(0.1)
        # Long enough to be inside the tick rather than still setting up.
        time.sleep(0.5)

        monitor.terminate()

        # A foreground `sleep` defers every trap until it finishes, which would
        # make stop-stack.sh escalate to SIGKILL on essentially every teardown
        # — taking with it the EXIT trap that releases the lock.
        self.assertEqual(monitor.wait(timeout=15), 143)
        self.assertFalse((project / ".monitor/lock").exists())
        # A monitor that was asked to stop must not look like one that died.
        self.assertIn(
            "exiting (signal TERM: asked to stop)", monitor_log.read_text()
        )
        self.assertEqual(JOURNAL.read_events(project)[-1]["event"], "monitor-stop")

    def test_monitor_stop_waits_for_journal_before_clearing_lock(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
                "CHECK_LOG": str(root / "check.log"),
                "STOP_LOG": str(root / "stop.log"),
                "MONITOR_TICK_SECONDS": "120",
            }
        )
        monitor = subprocess.Popen(
            [str(project / "monitor-stack.sh")], cwd=project, env=env
        )
        self.addCleanup(monitor.wait)
        self.addCleanup(monitor.kill)
        ready = project / ".monitor/lock/ready"
        for _ in range(100):
            if ready.exists():
                break
            time.sleep(0.1)
        self.assertTrue(ready.exists(), "monitor did not become ready")

        stop = subprocess.run(
            ["/bin/sh", "-c", ". ./lib/monitor-lock.sh; monitor_stop"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(stop.returncode, 0, stop.stdout + stop.stderr)
        self.assertEqual(monitor.wait(timeout=15), 143)
        self.assertFalse((project / ".monitor/lock").exists())
        events = [record["event"] for record in JOURNAL.read_events(project)]
        self.assertEqual(events, ["monitor-start", "monitor-stop"])

    def test_failed_verification_remains_pending_after_route_returns(self):
        for failed_check in (1, 2, 125):
            with self.subTest(check_status=failed_check):
                root = self.temporary_directory()
                project = self.build_monitor_project(root)
                install_fake_podman(root / "bin")
                sequence = self.route_sequence(root)
                write_executable(project / "check-connection.sh", '''
                    #!/bin/sh
                    printf 'check\\n' >> "$CHECK_LOG"
                    [ "$(wc -l < "$CHECK_LOG")" -eq 2 ] || exit 0
                    exit "$FAILED_CHECK"
                ''')
                result = self.run_monitor(
                    project, root / "bin", root, **sequence,
                    FAILED_CHECK=str(failed_check), FAKE_STOP_EXIT="1",
                    MONITOR_ALERT_COMMAND=":", MONITOR_MAX_TICKS="4",
                    MONITOR_BACKSTOP_SECONDS="0",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                check_count = 2 if failed_check == 1 else 3
                self.assertEqual(
                    self.lines(root / "check.log"), ["check"] * check_count
                )

    def test_rate_limited_route_event_survives_return_to_baseline(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        sequence = self.route_sequence(root)
        write_executable(root / "bin/date", '''
            #!/usr/bin/env python3
            import os
            from pathlib import Path
            path = Path(os.environ["FAKE_MONITOR_TICK_FILE"])
            tick = int(path.read_text()) if path.exists() else 0
            print(100 if tick < 3 else 200)
        ''')
        result = self.run_monitor(
            project, root / "bin", root, **sequence,
            MONITOR_MIN_CHECK_INTERVAL_SECONDS="60", MONITOR_MAX_TICKS="4",
            MONITOR_BACKSTOP_SECONDS="0",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check"] * 2)

    def test_stopped_service_is_degraded_then_reverified(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        sequence = self.monitor_sequence(
            root, [{}, {"qbt-id": {"running": False}}, {}, {}]
        )
        result = self.run_monitor(
            project, root / "bin", root, **sequence,
            MONITOR_MAX_TICKS="4", MONITOR_BACKSTOP_SECONDS="0",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check"] * 3)
        self.assertEqual(self.lines(root / "stop.log"), [])
        self.assertIn("degraded state", (project / ".monitor/monitor.log").read_text())

    def test_concurrent_launch_cannot_steal_incomplete_lock(self):
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        write_executable(root / "bin/mkdir", '''
            #!/bin/sh
            /bin/mkdir "$@" || exit $?
            if [ "$1" = .monitor/lock ]; then
              touch "$LOCK_CREATED"
              while [ ! -f "$RELEASE_LOCK" ]; do sleep 0.1; done
            fi
        ''')
        env = monitor_environment(root)
        env.update(
            LOCK_CREATED=str(root / "created"), RELEASE_LOCK=str(root / "release")
        )
        first = subprocess.Popen(
            [str(project / "monitor-stack.sh")], cwd=project, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 10
            while not (root / "created").exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue((root / "created").exists())
            second = subprocess.run(
                [str(project / "monitor-stack.sh")], cwd=project, env=env,
                capture_output=True, text=True, timeout=5,
            )
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn("owns the process lock", second.stdout)
            self.assertEqual(self.lines(root / "check.log"), [])
        finally:
            (root / "release").touch()
            first.communicate(timeout=20)
        self.assertEqual(first.returncode, 0)
        self.assertEqual(self.lines(root / "check.log"), ["check"])
        # The permanent file survives; its OS lock is released on process exit.
        again = subprocess.run(
            [str(project / "monitor-stack.sh")], cwd=project, env=env,
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check"] * 2)

    def test_a_not_ready_stack_gets_the_grace_window_then_recovers(self):
        # Exit 5 is fail-closed or mid-transition. Torn down on sight, every
        # Gluetun reconnect that parks qBittorrent on lo would end the stack.
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        write_executable(project / "check-connection.sh", """
            #!/bin/sh
            printf 'check\\n' >> "$CHECK_LOG"
            [ "$(wc -l < "$CHECK_LOG")" -ge 3 ] || exit 5
        """)
        result = self.run_monitor(
            project, root / "bin", root,
            MONITOR_UNHEALTHY_GRACE_SECONDS="600", MONITOR_MAX_TICKS="4",
            MONITOR_BACKSTOP_SECONDS="0",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check"] * 3)
        self.assertEqual(self.lines(root / "stop.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("NOT READY", log)
        self.assertIn("initial verification completed", log)

    def test_a_stack_that_stays_not_ready_is_torn_down_after_the_grace(self):
        # Each check outlasts the grace on purpose: the window opens when the
        # first not-ready result arrives, so teardown always needs a second
        # observation, however long one check takes.
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        result = self.run_monitor(
            project, root / "bin", root, FAKE_CHECK_EXIT="5", FAKE_CHECK_SLEEP="2",
            MONITOR_UNHEALTHY_GRACE_SECONDS="1", MONITOR_MAX_TICKS="5",
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertGreaterEqual(len(self.lines(root / "check.log")), 2)
        self.assertEqual(self.lines(root / "stop.log"), ["stop-stack --timeout 0"])
        self.assertIn("stayed not ready",
                      (project / ".monitor/monitor.log").read_text())

    def test_fd9_collision_does_not_drop_monitor_guard_lock(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        env = monitor_environment(root)
        env["MONITOR_TICK_SECONDS"] = "30"
        env["MONITOR_MAX_TICKS"] = "2"
        marker = project / ".monitor/lock/ready"

        # Occupy FDs 3..7 with inheritable FDs so FDs 8 and 9 start free for
        # monitor-files.py's launcher and exercise its FD 8 guard pinning.
        opener = (
            "import os; "
            "fds = [os.open('/dev/null', os.O_RDONLY) for _ in range(5)]; "
            "[os.set_inheritable(fd, True) for fd in fds]; "
            "os.execv('/bin/sh', ['sh', './monitor-stack.sh'])"
        )
        first = subprocess.Popen(
            ["python3", "-c", opener], cwd=project, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.addCleanup(first.stdout.close)
        self.addCleanup(first.stderr.close)
        self.addCleanup(first.wait)
        self.addCleanup(first.kill)
        deadline = time.monotonic() + 15
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertTrue(marker.exists())
        second = subprocess.run(
            [str(project / "monitor-stack.sh")], cwd=project, env=env,
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("owns the process lock", second.stdout)
        first.terminate()
        first.wait(timeout=15)

    def test_tz_change_does_not_break_monitor_stop(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        write_executable(project / "monitor-stack.sh", "#!/bin/sh\nsleep 30\n")
        monitor = self.spawn_stand_in(project / "monitor-stack.sh")
        subprocess.run(
            [
                "/bin/sh",
                "-c",
                f'TZ=America/New_York . ./lib/monitor-lock.sh && '
                f'mkdir -p "$monitor_lock_dir" && monitor_lock_record {monitor.pid}',
            ],
            cwd=project,
            check=True,
        )
        holder = subprocess.run(
            [
                "/bin/sh",
                "-c",
                "TZ=Asia/Tokyo LC_ALL=C . ./lib/monitor-lock.sh && monitor_lock_holder",
            ],
            cwd=project,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(holder.returncode, 0, holder.stderr)
        self.assertEqual(holder.stdout.strip(), str(monitor.pid))

    def test_bounded_output_reaps_children_on_sigterm_and_parent_death(self) -> None:
        from support import LIB

        pid_file = self.temporary_directory() / "child.pid"
        helper_cmd = [
            "python3",
            str(LIB / "stack_helpers.py"),
            "bounded-output",
            "30",
            "1024",
            "python3",
            "-c",
            (
                "import os, pathlib, time; "
                f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); "
                "time.sleep(60)"
            ),
        ]
        proc = subprocess.Popen(helper_cmd)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + 10
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(pid_file.exists())
        child_pid = pid_file.read_text().strip()
        proc.terminate()
        self.assertEqual(proc.wait(timeout=10), 143)
        time.sleep(0.2)
        state = subprocess.run(
            ["ps", "-p", child_pid, "-o", "state="],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        self.assertEqual(state, "")

    def test_scheduled_backstop_and_alert_delivery_and_teardown_failure_alert(self):
        # Scheduled backstop triggers a periodic live check on steady state.
        b_root = self.temporary_directory()
        b_project = self.build_monitor_project(b_root)
        install_fake_podman(b_root / "bin")
        backstop_res = self.run_monitor(
            b_project,
            b_root / "bin",
            b_root,
            MONITOR_BACKSTOP_SECONDS="1",
            MONITOR_BACKSTOP_JITTER_SECONDS="0",
            MONITOR_TICK_SECONDS="1",
            MONITOR_MAX_TICKS="3",
        )
        self.assertEqual(backstop_res.returncode, 0, backstop_res.stderr)
        self.assertIn(
            "the backstop check is due",
            (b_project / ".monitor/monitor.log").read_text(),
        )

        # Failed teardown delivers alert reflecting verified teardown failure.
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        alert_log = root / "alerts.log"
        write_executable(
            root / "bin/alert-hook",
            f'#!/bin/sh\nprintf "%s\\n" "$1" >> {str(alert_log)!r}\n',
        )
        result = self.run_monitor(
            project,
            root / "bin",
            root,
            MONITOR_BACKSTOP_SECONDS="0",
            MONITOR_TICK_SECONDS="1",
            MONITOR_MAX_TICKS="3",
            MONITOR_ALERT_COMMAND=str(root / "bin/alert-hook"),
            FAKE_CHECK_EXIT="1",
            FAKE_STOP_EXIT="1",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        alerts = self.lines(alert_log)
        self.assertTrue(alerts)
        self.assertIn("verified teardown failed", alerts[0])

    def test_delayed_runtime_resolution_recovers_on_later_tick(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        # Break endpoint resolution on tick 1, then restore on tick 2.
        counter = root / "ctx.count"
        write_executable(
            root / "bin/date",
            "#!/bin/sh\n/bin/date \"$@\"\n",
        )
        runtime_json = project / ".runtime.json"
        if runtime_json.exists():
            saved = runtime_json.read_text()
        else:
            saved = json.dumps({
                "engine": "podman",
                "name": "podman-machine-default",
                "endpoint": "ssh://user@127.0.0.1:5555/run/user/501/podman/podman.sock",
            })
        runtime_json.write_text("{broken")
        runtime_json.chmod(0o600)

        def repair() -> None:
            time.sleep(1.5)
            runtime_json.write_text(saved + "\n")

        t = threading.Thread(target=repair)
        t.start()
        self.addCleanup(t.join)
        result = self.run_monitor(
            project,
            root / "bin",
            root,
            virtual_clock=False,
            MONITOR_TICK_SECONDS="1",
            MONITOR_MAX_TICKS="4",
            MONITOR_MAX_CONSECUTIVE_UNKNOWN="10",
        )
        t.join()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("initial verification completed",
                      (project / ".monitor/monitor.log").read_text())
        self.assertFalse(counter.exists())

    def test_alert_keeps_guard_lock_and_backstop_clamps_and_legacy_tz_lock(
        self,
    ) -> None:
        # H5: alert() must keep monitor.guard (FD 8) locked in the monitor.
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        install_fake_podman(root / "bin")
        alert_marker = root / "alerted"
        env = monitor_environment(root)
        env.update(
            FAKE_CHECK_EXIT="2",
            MONITOR_MAX_CONSECUTIVE_UNKNOWN="1",
            MONITOR_TICK_SECONDS="5",
            MONITOR_MAX_TICKS="6",
            MONITOR_ALERT_COMMAND=f"touch {str(alert_marker)!r}",
        )
        first = subprocess.Popen(
            [str(project / "monitor-stack.sh")],
            cwd=project,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(first.stdout.close)
        self.addCleanup(first.stderr.close)
        self.addCleanup(first.wait)
        self.addCleanup(first.kill)
        deadline = time.monotonic() + 15
        while not alert_marker.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertTrue(alert_marker.exists())
        second = subprocess.run(
            [str(project / "monitor-stack.sh")],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("owns the process lock", second.stdout)
        first.terminate()
        first.wait(timeout=15)

        # L4: A backward clock jump clamps next_backstop_epoch to now + backstop.
        b_root = self.temporary_directory()
        b_project = self.build_monitor_project(b_root)
        install_fake_podman(b_root / "bin")
        date_count = b_root / "date.count"
        write_executable(
            b_root / "bin/date",
            f"""
            #!/usr/bin/env python3
            import pathlib, sys
            if len(sys.argv) > 1 and sys.argv[1] != "+%s":
                print("2026-01-01T00:00:00Z")
                raise SystemExit(0)
            p = pathlib.Path({str(date_count)!r})
            n = int(p.read_text()) if p.exists() else 0
            p.write_text(str(n + 1))
            # Jump back from 10000 to 100 after initial verification, then step.
            print(10000 if n < 4 else 100 + n - 4)
            """,
        )
        backstop_jump = self.run_monitor(
            b_project,
            b_root / "bin",
            b_root,
            MONITOR_TICK_SECONDS="1",
            MONITOR_BACKSTOP_SECONDS="2",
            MONITOR_BACKSTOP_JITTER_SECONDS="0",
            MONITOR_MIN_CHECK_INTERVAL_SECONDS="0",
            MONITOR_MAX_TICKS="6",
        )
        self.assertEqual(backstop_jump.returncode, 0, backstop_jump.stderr)
        self.assertIn(
            "the backstop check is due",
            (b_project / ".monitor/monitor.log").read_text(),
        )

        # M3: Legacy unprefixed local-timezone lock records remain recognized.
        m_root = self.temporary_directory()
        m_project = self.build_monitor_project(m_root)
        write_executable(m_project / "monitor-stack.sh", "#!/bin/sh\nsleep 30\n")
        standin = self.spawn_stand_in(m_project / "monitor-stack.sh")
        lock_dir = m_project / ".monitor/lock"
        lock_dir.mkdir(parents=True)
        (lock_dir / "pid").write_text(f"{standin.pid}\n")
        legacy_lstart = subprocess.run(
            ["ps", "-p", str(standin.pid), "-o", "lstart="],
            env={**os.environ, "TZ": "America/Los_Angeles"},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        legacy_lstart = " ".join(legacy_lstart.split())
        (lock_dir / "started").write_text(f"{legacy_lstart}\n")
        legacy_check = subprocess.run(
            ["/bin/sh", "-c", ". ./lib/monitor-lock.sh && monitor_lock_holder"],
            cwd=m_project,
            env={**os.environ, "TZ": "America/Los_Angeles"},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(legacy_check.returncode, 0, legacy_check.stderr)
        self.assertEqual(legacy_check.stdout.strip(), str(standin.pid))

        # M4: An unreadable container list does not block a pending teardown retry.
        t_root = self.temporary_directory()
        t_project = self.build_monitor_project(t_root)
        install_fake_podman(t_root / "bin")
        ps_count = t_root / "ps.count"
        stop_count = t_root / "stop.count"
        write_executable(
            t_project / "stop-stack.sh",
            f"#!/bin/sh\np={str(stop_count)!r}\n"
            'n=0; [ ! -e "$p" ] || n=$(cat "$p")\n'
            'n=$((n + 1)); printf "%s\\n" "$n" >"$p"\n'
            'printf "stop-stack %s\\n" "$*" >>"$STOP_LOG"\n'
            '[ "$n" -ge 2 ] || exit 1\n',
        )
        pending_res = self.run_monitor(
            t_project,
            t_root / "bin",
            t_root,
            FAKE_CHECK_EXIT="1",
            FAKE_PROJECT_LIST_COUNT_FILE=str(ps_count),
            FAKE_PROJECT_LIST_OVERSIZED_AFTER="1",
            MONITOR_TICK_SECONDS="1",
            MONITOR_MAX_TICKS="5",
        )
        self.assertEqual(pending_res.returncode, 1, pending_res.stderr)
        self.assertEqual(len(self.lines(t_root / "stop.log")), 2)
        self.assertEqual(int(ps_count.read_text()), 1)

        # M5: Empty Podman inventory while rootful does not exit 0 cleanly.
        r_root = self.temporary_directory()
        r_project = self.build_monitor_project(r_root)
        install_fake_podman(r_root / "bin")
        if os.environ.get("TEST_CONTAINER_ENGINE") != "docker":
            rootful_res = self.run_monitor(
                r_project,
                r_root / "bin",
                r_root,
                FAKE_PS_MISSING="1",
                FAKE_INFO_ROOTLESS="false",
                MONITOR_TICK_SECONDS="1",
                MONITOR_MAX_TICKS="2",
            )
            self.assertEqual(rootful_res.returncode, 0, rootful_res.stderr)
            log_text = (r_project / ".monitor/monitor.log").read_text()
            self.assertNotIn("containers are gone; the monitor exits", log_text)
            self.assertIn("could not be read", log_text)

    def test_help_and_unknown_arguments_do_not_touch_monitor_state(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        help_res = subprocess.run(
            ["/bin/sh", str(project / "monitor-stack.sh"), "--help"],
            cwd=project,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(help_res.returncode, 0, help_res.stderr)
        self.assertIn("Usage: monitor-stack.sh", help_res.stdout)
        self.assertFalse((project / ".monitor").exists())

        bad_res = subprocess.run(
            ["/bin/sh", str(project / "monitor-stack.sh"), "--bogus"],
            cwd=project,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(bad_res.returncode, 1, bad_res.stderr)
        self.assertIn("FAIL: unknown argument: --bogus", bad_res.stderr)
        self.assertFalse((project / ".monitor").exists())

    def test_split_vpn_routes_tunnel_reconnects_and_qbt_conf_edits_trigger_checks(
        self,
    ) -> None:
        # 1. A macOS VPN installing 128.0.0.0/1 (leaving 1.1.1.1 / default on en0)
        # triggers re-verification.
        r_root = self.temporary_directory()
        r_proj = self.build_monitor_project(r_root)
        install_fake_podman(r_root / "bin")
        seq = self.monitor_sequence(r_root, [{}, {}, {}])
        write_executable(
            r_root / "bin/route",
            """
            #!/usr/bin/env python3
            import os, sys
            from pathlib import Path
            tick_file = Path(os.environ["FAKE_MONITOR_TICK_FILE"])
            tick = int(tick_file.read_text()) if tick_file.exists() else 1
            if sys.argv[-1] == "128.0.0.1" and tick >= 2:
                print("interface: utun4\\ngateway: 10.8.0.1")
            else:
                print("interface: en0\\ngateway: 192.168.1.1")
            """,
        )
        r_res = self.run_monitor(
            r_proj,
            r_root / "bin",
            r_root,
            **seq,
            MONITOR_BACKSTOP_SECONDS="0",
            MONITOR_MAX_TICKS="3",
        )
        self.assertEqual(r_res.returncode, 0, r_res.stderr)
        self.assertEqual(len(self.lines(r_root / "check.log")), 2)

        # 2. An in-process Gluetun WireGuard reconnect (tun0 ifindex / exit IP / port
        # rotation without container restart or health drop) triggers re-verification.
        t_root = self.temporary_directory()
        t_proj = self.build_monitor_project(t_root)
        install_fake_podman(t_root / "bin")
        t_seq = self.monitor_sequence(
            t_root,
            [
                {"tunnel_signature": "3|203.0.113.20|6881|"},
                {"tunnel_signature": "4|203.0.113.99|51413|"},
                {"tunnel_signature": "4|203.0.113.99|51413|"},
            ],
        )
        t_res = self.run_monitor(
            t_proj,
            t_root / "bin",
            t_root,
            **t_seq,
            MONITOR_BACKSTOP_SECONDS="0",
            MONITOR_MAX_TICKS="3",
        )
        self.assertEqual(t_res.returncode, 0, t_res.stderr)
        self.assertEqual(len(self.lines(t_root / "check.log")), 2)

        # 3. Host-side qBittorrent.conf flush from Web UI changes triggers a check.
        c_root = self.temporary_directory()
        c_proj = self.build_monitor_project(c_root)
        install_fake_podman(c_root / "bin")
        qbt_conf = c_proj / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        qbt_conf.parent.mkdir(parents=True)
        qbt_conf.write_text("[BitTorrent]\nSession\\Interface=tun0\n")
        write_executable(
            c_proj / "check-connection.sh",
            f"#!/bin/sh\nprintf 'check\\n' >>\"$CHECK_LOG\"\n"
            'if [ "$(wc -l < "$CHECK_LOG")" -eq 1 ]; then\n'
            f"  sleep 0.05\n"
            f"  printf '# edited\\n' >> {str(qbt_conf)!r}\n"
            "fi\nexit 0\n",
        )
        # Note: editing during check 1 causes verified_signature != current_signature,
        # which immediately queues a re-check on tick 2, then settles on tick 3.
        c_res = self.run_monitor(
            c_proj,
            c_root / "bin",
            c_root,
            MONITOR_BACKSTOP_SECONDS="0",
            MONITOR_MAX_TICKS="3",
        )
        self.assertEqual(c_res.returncode, 0, c_res.stderr)
        self.assertEqual(len(self.lines(c_root / "check.log")), 2)

    def test_monitor_writes_degraded_status_and_scrubs_show_ips(self) -> None:
        # 1. Entering degraded state immediately updates status.json to degraded.
        d_root = self.temporary_directory()
        d_proj = self.build_monitor_project(d_root)
        install_fake_podman(d_root / "bin")
        d_seq = self.monitor_sequence(
            d_root,
            [
                {},
                {"gluetun-id": {"health": "unhealthy"}},
            ],
        )
        d_res = self.run_monitor(
            d_proj,
            d_root / "bin",
            d_root,
            **d_seq,
            MONITOR_UNHEALTHY_GRACE_SECONDS="180",
            MONITOR_MAX_TICKS="2",
        )
        self.assertEqual(d_res.returncode, 0, d_res.stderr)
        status_data = json.loads((d_proj / ".monitor/status.json").read_text())
        self.assertEqual(status_data["state"], "degraded")
        self.assertFalse(status_data["webui"]["reachable"])

        # 2. SHOW_IPS=1 in the parent environment is scrubbed by monitor-files.py.
        s_root = self.temporary_directory()
        s_proj = self.build_monitor_project(s_root)
        install_fake_podman(s_root / "bin")
        write_executable(
            s_proj / "check-connection.sh",
            "#!/bin/sh\n"
            'printf "SHOW_IPS=%s\\n" "${SHOW_IPS:-unset}" >>"$CHECK_LOG"\n'
            "exit 0\n",
        )
        s_res = self.run_monitor(
            s_proj,
            s_root / "bin",
            s_root,
            SHOW_IPS="1",
            MONITOR_MAX_TICKS="1",
        )
        self.assertEqual(s_res.returncode, 0, s_res.stderr)
        self.assertEqual(self.lines(s_root / "check.log"), ["SHOW_IPS=unset"])

        # 3. Recovering from a transient unreadable tick re-verifies and restores
        # status.json from unknown back to running.
        u_root = self.temporary_directory()
        u_proj = self.build_monitor_project(u_root)
        install_fake_podman(u_root / "bin")
        u_seq = self.monitor_sequence(u_root, [{}, {"inspect_exit": 1}, {}])
        u_res = self.run_monitor(
            u_proj,
            u_root / "bin",
            u_root,
            **u_seq,
            MONITOR_MIN_CHECK_INTERVAL_SECONDS="0",
            MONITOR_BACKSTOP_SECONDS="0",
            MONITOR_MAX_TICKS="3",
        )
        self.assertEqual(u_res.returncode, 0, u_res.stderr)
        self.assertEqual(len(self.lines(u_root / "check.log")), 2)
        recovered = json.loads((u_proj / ".monitor/status.json").read_text())
        self.assertEqual(recovered["state"], "running")


class SharedProxyMonitorTests(MonitorFixture):
    def test_monitor_watches_vpn_proxy_rechecks_on_restart_and_tears_down_unhealthy(
        self,
    ) -> None:
        # 1. Steady + vpn-proxy restart triggers re-check and writes proxy status.
        r_root = self.temporary_directory()
        r_proj = self.build_monitor_project(r_root)
        with (r_proj / ".env").open("a", encoding="utf-8") as fh:
            fh.write("VPN_PROXY_ENABLED=1\nVPN_PROXY_PORT=8891\n")
        install_fake_podman(r_root / "bin")
        r_seq = self.monitor_sequence(
            r_root,
            [
                {},
                {"proxy-id": {"restart_count": 1}},
                {"proxy-id": {"restart_count": 1}},
            ],
        )
        r_res = self.run_monitor(
            r_proj,
            r_root / "bin",
            r_root,
            **r_seq,
            FAKE_PROXY_PORTS="8888/tcp -> 127.0.0.1:8891",
            MONITOR_BACKSTOP_SECONDS="0",
            MONITOR_MAX_TICKS="3",
        )
        self.assertEqual(r_res.returncode, 0, r_res.stderr)
        self.assertEqual(len(self.lines(r_root / "check.log")), 2)
        status = json.loads((r_proj / ".monitor/status.json").read_text())
        self.assertEqual(status["profile"], "full")
        self.assertTrue(status["proxy"]["enabled"])
        self.assertEqual(status["proxy"]["port"], 8891)

        # 2. vpn-proxy staying unhealthy past grace triggers teardown stopping
        # proxy-id first.
        u_root = self.temporary_directory()
        u_proj = self.build_monitor_project(u_root)
        with (u_proj / ".env").open("a", encoding="utf-8") as fh:
            fh.write("VPN_PROXY_ENABLED=1\nVPN_PROXY_PORT=8888\n")
        install_fake_podman(u_root / "bin")
        u_seq = self.monitor_sequence(
            u_root,
            [
                {},
                {"proxy-id": {"health": "unhealthy"}},
                {"proxy-id": {"health": "unhealthy"}},
                {"proxy-id": {"health": "unhealthy"}},
            ],
        )
        u_res = self.run_monitor(
            u_proj,
            u_root / "bin",
            u_root,
            **u_seq,
            MONITOR_UNHEALTHY_GRACE_SECONDS="1",
            MONITOR_TICK_SECONDS="1",
            MONITOR_BACKSTOP_SECONDS="0",
            MONITOR_MAX_TICKS="4",
        )
        self.assertEqual(u_res.returncode, 1, u_res.stderr)
        self.assertEqual(self.lines(u_root / "stop.log"), ["stop-stack --timeout 0"])
        calls = read_json_lines(u_root / "podman.jsonl")
        stop_calls = [c["argv"] for c in calls if c["argv"] and c["argv"][0] == "stop"]
        self.assertTrue(stop_calls, calls)
        self.assertEqual(stop_calls[0][3], "proxy-id", stop_calls[0])

    def test_monitor_runs_in_vpn_only_profile_without_qbittorrent(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        (project / ".env").write_text(
            "TZ=Europe/Berlin\nSTACK_PROFILE=vpn-only\nVPN_PROXY_ENABLED=1\n"
        )
        install_fake_podman(root / "bin")
        seq = self.monitor_sequence(
            root,
            [
                {"missing": ["qbittorrent", "trackers-sync"]},
                {"missing": ["qbittorrent", "trackers-sync"]},
            ],
        )
        res = self.run_monitor(
            project,
            root / "bin",
            root,
            **seq,
            FAKE_PORTS="",
            MONITOR_BACKSTOP_SECONDS="0",
            MONITOR_MAX_TICKS="2",
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        status = json.loads((project / ".monitor/status.json").read_text())
        self.assertEqual(status["state"], "running")
        self.assertEqual(status["profile"], "vpn-only")
        self.assertTrue(status["proxy"]["enabled"])
        self.assertEqual(status["proxy"]["port"], 8888)
        self.assertFalse(status["webui"]["reachable"])

    def _install_tick_clock(self, fake_bin, schedule: list[int]) -> None:
        encoded = json.dumps(schedule)
        write_executable(
            fake_bin / "date",
            f"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
if len(sys.argv) < 2 or sys.argv[1] != "+%s":
    print("2026-12-20T10:00:00Z")
    raise SystemExit(0)
schedule = json.loads({encoded!r})
tick_file = Path(os.environ["FAKE_MONITOR_TICK_FILE"])
tick = int(tick_file.read_text()) if tick_file.exists() else 0
print(schedule[min(tick, len(schedule) - 1)])
""",
        )

    def test_sleep_while_healthy_queues_post_wake_check(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        sequence = self.monitor_sequence(root, [{}, {}, {}])
        self._install_tick_clock(fake_bin, [1000, 1000, 4600, 4620])
        result = self.run_monitor(
            project,
            fake_bin,
            root,
            **sequence,
            MONITOR_TICK_SECONDS="20",
            MONITOR_MIN_CHECK_INTERVAL_SECONDS="60",
            MONITOR_BACKSTOP_SECONDS="0",
            MONITOR_MAX_TICKS="3",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check", "check"])
        self.assertEqual(self.lines(root / "stop.log"), [])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("detected system wake or clock jump (+3600s between ticks)", log)
        self.assertIn("live check (the system woke from sleep)", log)

    def test_sleep_while_degraded_does_not_cause_instant_teardown_on_wake(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        sequence = self.monitor_sequence(
            root,
            [
                {},
                {"gluetun-id": {"health": "unhealthy"}},
                {"gluetun-id": {"health": "unhealthy"}},
                {},
                {},
            ],
        )
        # Degrades at t=1020, sleeps to t=4000 (>180s grace, runs degraded
        # safety check on wake), recovers at tick 4 (t=4020, rate-limited), and
        # completes the recovery verification at tick 5 (t=4080).
        self._install_tick_clock(fake_bin, [1000, 1000, 1020, 4000, 4020, 4080])
        result = self.run_monitor(
            project,
            fake_bin,
            root,
            **sequence,
            MONITOR_TICK_SECONDS="20",
            MONITOR_UNHEALTHY_GRACE_SECONDS="180",
            MONITOR_MIN_CHECK_INTERVAL_SECONDS="60",
            MONITOR_BACKSTOP_SECONDS="0",
            MONITOR_MAX_TICKS="5",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "stop.log"), [])
        self.assertEqual(self.lines(root / "check.log"), ["check", "check", "check"])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("extended recovery grace window after wake (1/3)", log)
        self.assertIn("live check (the stack is degraded (safety check))", log)
        self.assertIn("live check (the stack recovered from a degraded state)", log)

    def test_persistent_post_wake_degraded_still_tears_down_after_grace(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        sequence = self.monitor_sequence(
            root,
            [{}] + [{"gluetun-id": {"health": "unhealthy"}}] * 6,
        )
        # Grace is 90s; wake jump threshold is max(60, 3*20)=60s.
        # Tick 1 (1000): baseline. Tick 2 (1020): degraded. Tick 3 (4000): wake
        # resets grace to 4000. Ticks 4-6 step by 30-40s (<60s, staying awake)
        # until 4095 (>=90s past 4000) triggers teardown.
        self._install_tick_clock(
            fake_bin, [1000, 1000, 1020, 4000, 4030, 4065, 4095]
        )
        result = self.run_monitor(
            project,
            fake_bin,
            root,
            **sequence,
            MONITOR_TICK_SECONDS="20",
            MONITOR_UNHEALTHY_GRACE_SECONDS="90",
            MONITOR_BACKSTOP_SECONDS="0",
            MONITOR_MAX_TICKS="7",
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.lines(root / "stop.log"), ["stop-stack --timeout 0"])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("extended recovery grace window after wake (1/3)", log)
        self.assertIn("the stack stayed degraded for over 90s", log)
        self.assertIn("and the monitor stopped the stack", log)
        status = json.loads((project / ".monitor/status.json").read_text())
        self.assertEqual(status["last_alert"]["severity"], "error")

    def test_wake_grace_resets_are_bounded_for_repeated_sleep_cycles(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        sequence = self.monitor_sequence(
            root,
            [{}] + [{"gluetun-id": {"health": "unhealthy"}}] * 6,
        )
        # 4 consecutive large jumps while continuously degraded: 3 resets, then
        # teardown on the 4th jump.
        self._install_tick_clock(
            fake_bin, [1000, 1000, 1020, 2000, 3000, 4000, 5000]
        )
        result = self.run_monitor(
            project,
            fake_bin,
            root,
            **sequence,
            MONITOR_TICK_SECONDS="20",
            MONITOR_UNHEALTHY_GRACE_SECONDS="180",
            MONITOR_BACKSTOP_SECONDS="0",
            MONITOR_MAX_TICKS="7",
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.lines(root / "stop.log"), ["stop-stack --timeout 0"])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("extended recovery grace window after wake (1/3)", log)
        self.assertIn("extended recovery grace window after wake (2/3)", log)
        self.assertIn("extended recovery grace window after wake (3/3)", log)
        self.assertIn(
            "wake grace extension limit reached; keeping existing recovery deadline",
            log,
        )

    def test_sleep_while_not_ready_extends_grace_without_bypassing_persistent_teardown(
        self,
    ) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        sequence = self.monitor_sequence(root, [{}] * 6)
        exit_file = root / "check-exits.json"
        exit_file.write_text(json.dumps([0, 5, 5, 5, 5, 5]))
        write_executable(
            project / "check-connection.sh",
            f"""#!/usr/bin/env python3
import json
from pathlib import Path
log = Path({str(root / "check.log")!r})
seen = len(log.read_text().splitlines()) if log.exists() else 0
with log.open("a") as fh:
    fh.write("check\\n")
exits = json.loads(Path({str(exit_file)!r}).read_text())
raise SystemExit(exits[min(seen, len(exits) - 1)])
""",
        )
        # Grace is 90s; wake threshold is 60s.
        # Tick 1 (1000): exit 0 (baseline).
        # Tick 2 (1020): route change -> exit 5 (opens not_ready grace at 1020).
        # Tick 3 (4000): wake jump resets not_ready grace to 4000; exit 5 does NOT
        # tear down yet.
        # Ticks 4-6 step by 30-35s (<60s) until 4095 (>=90s past 4000) tears down.
        self._install_tick_clock(
            fake_bin, [1000, 1000, 1020, 4000, 4030, 4065, 4095]
        )
        self.install_changing_route(fake_bin)
        result = self.run_monitor(
            project,
            fake_bin,
            root,
            **sequence,
            ROUTE_COUNTER=str(root / "route.count"),
            ROUTE_CHANGES_AFTER="2",
            MONITOR_TICK_SECONDS="20",
            MONITOR_UNHEALTHY_GRACE_SECONDS="90",
            MONITOR_MIN_CHECK_INTERVAL_SECONDS="0",
            MONITOR_BACKSTOP_SECONDS="0",
            MONITOR_MAX_TICKS="6",
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.lines(root / "stop.log"), ["stop-stack --timeout 0"])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("extended recovery grace window after wake (1/3)", log)
        self.assertIn("NOT READY: the stack is fail-closed or mid-transition", log)
        self.assertIn("the stack stayed not ready for over 90s", log)

    def test_wake_never_bypasses_leak_or_safety_failure_shutdown(self) -> None:
        for exit_code in (1, 3, 4):
            with self.subTest(exit_code=exit_code):
                root = self.temporary_directory()
                project = self.build_monitor_project(root)
                fake_bin = root / "bin"
                install_fake_podman(fake_bin)
                sequence = self.monitor_sequence(root, [{}, {}])
                write_executable(
                    project / "check-connection.sh",
                    f"""#!/usr/bin/env python3
from pathlib import Path
log = Path({str(root / "check.log")!r})
seen = len(log.read_text().splitlines()) if log.exists() else 0
with log.open("a") as fh:
    fh.write("check\\n")
raise SystemExit(0 if seen == 0 else {exit_code})
""",
                )
                self._install_tick_clock(fake_bin, [1000, 1000, 4600])
                result = self.run_monitor(
                    project,
                    fake_bin,
                    root,
                    **sequence,
                    MONITOR_TICK_SECONDS="20",
                    MONITOR_UNHEALTHY_GRACE_SECONDS="180",
                    MONITOR_MIN_CHECK_INTERVAL_SECONDS="60",
                    MONITOR_BACKSTOP_SECONDS="0",
                    MONITOR_MAX_TICKS="3",
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(self.lines(root / "check.log"), ["check", "check"])
                if exit_code == 3:
                    self.assertEqual(self.lines(root / "stop.log"), [])
                    self.assertIn(
                        "LEAK: the live check detected a leak and stopped the stack",
                        (project / ".monitor/monitor.log").read_text(),
                    )
                else:
                    self.assertEqual(
                        self.lines(root / "stop.log"), ["stop-stack --timeout 0"]
                    )

    def test_monitor_runs_cleanly_in_private_tracker_mode_without_trackers_sync(
        self,
    ) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        env_path = project / ".env"
        existing = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
        env_path.write_text(existing + "TRACKER_MODE=private\n", encoding="utf-8")
        env_path.chmod(0o600)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        sequence = self.monitor_sequence(root, [{}, {}])
        result = self.run_monitor(
            project,
            fake_bin,
            root,
            **sequence,
            MONITOR_MAX_TICKS="2",
            MONITOR_BACKSTOP_SECONDS="0",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "stop.log"), [])
        self.assertEqual(self.lines(root / "check.log"), ["check"])
        status = json.loads(
            (project / ".monitor/status.json").read_text(encoding="utf-8")
        )
        self.assertEqual(status.get("tracker_mode"), "private")

    def test_wake_clears_cached_degraded_signature_and_rechecks(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        sequence = self.monitor_sequence(
            root,
            [
                {},
                {"gluetun-id": {"health": "unhealthy"}},
                {"gluetun-id": {"health": "unhealthy"}},
            ],
        )
        write_executable(
            project / "check-connection.sh",
            f"""
            #!/usr/bin/env python3
            from pathlib import Path
            log = Path({str(root / "check.log")!r})
            seen = len(log.read_text().splitlines()) if log.exists() else 0
            with log.open("a") as fh:
                fh.write("check\\n")
            raise SystemExit(0 if seen == 0 else 5)
            """,
        )
        # Tick 1 healthy at t=1000 (initial check); tick 2 degraded at t=1100
        # (passes min_check_interval=60, caches degraded_checked_signature);
        # tick 3 after wake jump at t=4700 with IDENTICAL degraded signature ->
        # wake must clear degraded_checked_signature and run a third check.
        self._install_tick_clock(fake_bin, [1000, 1000, 1100, 4700])
        result = self.run_monitor(
            project,
            fake_bin,
            root,
            **sequence,
            MONITOR_TICK_SECONDS="20",
            MONITOR_UNHEALTHY_GRACE_SECONDS="180",
            MONITOR_MIN_CHECK_INTERVAL_SECONDS="60",
            MONITOR_BACKSTOP_SECONDS="0",
            MONITOR_MAX_TICKS="3",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check", "check", "check"])
        self.assertEqual(self.lines(root / "stop.log"), [])

    def test_initial_verification_retries_without_min_check_interval_delay(
        self,
    ) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        sequence = self.monitor_sequence(root, [{}, {}])
        write_executable(
            project / "check-connection.sh",
            f"""
            #!/usr/bin/env python3
            from pathlib import Path
            log = Path({str(root / "check.log")!r})
            seen = len(log.read_text().splitlines()) if log.exists() else 0
            with log.open("a") as fh:
                fh.write("check\\n")
            raise SystemExit(2 if seen == 0 else 0)
            """,
        )
        # Tick 1 at t=1000 gets UNKNOWN (2); tick 2 at t=1020 (< 60s
        # MONITOR_MIN_CHECK_INTERVAL_SECONDS) must still retry initial
        # verification so it can finish within the 45s handoff window.
        self._install_tick_clock(fake_bin, [1000, 1000, 1020])
        result = self.run_monitor(
            project,
            fake_bin,
            root,
            **sequence,
            MONITOR_TICK_SECONDS="20",
            MONITOR_MIN_CHECK_INTERVAL_SECONDS="60",
            MONITOR_BACKSTOP_SECONDS="0",
            MONITOR_MAX_TICKS="2",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check", "check"])
        log = (project / ".monitor/monitor.log").read_text(encoding="utf-8")
        self.assertIn("initial verification completed; the monitor is ready", log)


if __name__ == "__main__":
    unittest.main()
