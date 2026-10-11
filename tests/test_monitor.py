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
    REPO,
    MonitorFixture,
    compose_service,
    install_fake_podman,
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
        self.assertEqual(self.lines(root / "check.log"), ["check", "check"])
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
                self.assertEqual(self.lines(root / "check.log"), ["check"])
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
        for service in ("gluetun", "qbittorrent", "trackers-sync"):
            volumes = compose_service(REPO / "compose.yaml", service)["volumes"]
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
        log.write_text("x" * (2 * 1024 * 1024))
        victim = root / "host-file"
        victim.write_text("untouched\n")
        (state / "monitor.log.tail").symlink_to(victim)
        result = self.run_monitor(project, root / "bin", root, MONITOR_MAX_TICKS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(victim.read_text(), "untouched\n")
        self.assertLess(log.stat().st_size, 1024 * 1024)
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
        # The first stable handoff consumes nine state reads; the twelfth lands
        # between later ticks and simulates Gluetun restarting after readiness.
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
            FAKE_INSPECT_MUTATE_AFTER="12",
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
            stack_lifecycle_lock "$@" || exit 1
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

    def test_a_degraded_stack_is_never_probed(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        state = root / "state.json"
        state.write_text(json.dumps({"gluetun-id": {"health": "unhealthy"}}))

        result = self.run_monitor(
            project,
            fake_bin,
            root,
            FAKE_INSPECT_STATE_FILE=str(state),
            MONITOR_UNHEALTHY_GRACE_SECONDS="2",
            MONITOR_MAX_TICKS="6",
        )

        # While degraded the checker must never run: its own running and
        # health assertions would fail and read as a verdict about a stack that
        # might have recovered seconds later.
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), [])
        self.assertEqual(self.lines(root / "stop.log"), ["stop-stack --timeout 0"])
        log = (project / ".monitor/monitor.log").read_text()
        self.assertIn("degraded state", log)
        self.assertIn("stayed degraded", log)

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
            project, fake_bin, root, FAKE_COMPOSE_PS_EXIT="1", MONITOR_MAX_TICKS="2"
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
                handle.write("".join(f"filler {n}\n" for n in range(3000)))

        flooder = threading.Thread(target=flood)
        flooder.start()
        self.addCleanup(flooder.join)
        result = self.run_monitor(project, fake_bin, root, MONITOR_MAX_TICKS="4")
        flooder.join()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(len(self.lines(monitor_log)), 2000)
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
        self.assertTrue((project / ".monitor/monitor.log").exists())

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
                self.assertEqual(self.lines(root / "check.log"), ["check"] * 3)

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
        self.assertEqual(self.lines(root / "check.log"), ["check"] * 2)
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

if __name__ == "__main__":
    unittest.main()
