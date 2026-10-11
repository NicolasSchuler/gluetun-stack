"""start-stack.sh and stop-stack.sh: preflight, transaction, teardown."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import threading
import time
import unittest

from support import (
    EFFECTIVE_COMPOSE_CONFIG,
    REPO,
    MonitorFixture,
    PreflightFixture,
    build_start_stack_project,
    install_fake_podman,
    read_json_lines,
    write_executable,
)


class StartupTests(MonitorFixture):
    def test_failed_runtime_save_preserves_existing_monitor_and_checker(self):
        root = self.temporary_directory()
        stand_in = "#!/usr/bin/env python3\nimport time\ntime.sleep(300)\n"
        project, env, order_log = self.build_spawn_project(root, stand_in)
        env["FAKE_COMPOSE_PROJECT_CONTAINERS"] = "gluetun-id\nqbt-id\nsync-id"
        write_executable(project / "check-connection.sh", stand_in)
        monitor = self.spawn_stand_in(project / "monitor-stack.sh")
        checker = self.spawn_stand_in(project / "check-connection.sh")
        lock_dir = self.claim_monitor_lock(project, monitor.pid)
        recorded = subprocess.run(
            [
                "/bin/sh",
                "-c",
                '. ./lib/monitor-lock.sh; monitor_checker_record "$1"; '
                "monitor_lock_holder; monitor_checker_holder",
                "sh",
                str(checker.pid),
            ],
            cwd=project,
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertEqual(
            recorded.stdout.splitlines(), [str(monitor.pid), str(checker.pid)]
        )
        # Make the durable record unwritable after runtime preflight, so the
        # failure is at the real save boundary rather than an earlier check.
        write_executable(
            project / "update-geoip.sh",
            "#!/bin/sh\nrm -f .runtime.json\nmkdir .runtime.json\n",
        )

        result = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("could not save the container runtime selection", result.stderr)
        self.assertIsNone(monitor.poll(), "runtime save failure stopped the monitor")
        self.assertIsNone(checker.poll(), "runtime save failure stopped the checker")
        self.assertEqual((lock_dir / "pid").read_text().strip(), str(monitor.pid))
        self.assertEqual(
            (lock_dir / "checker-pid").read_text().strip(), str(checker.pid)
        )
        self.assertEqual(self.lines(order_log), [])
        calls = [entry["argv"] for entry in read_json_lines(root / "podman.jsonl")]
        mutations = {"up", "down", "start", "stop", "restart", "rm", "kill", "exec"}
        self.assertFalse([call for call in calls if mutations.intersection(call)])

    def test_failed_startup_rolls_back_the_project(self) -> None:
        root = self.temporary_directory()
        fake_bin = root / "bin"
        fake_bin.mkdir()
        project = build_start_stack_project(root)
        write_executable(project / "update-geoip.sh", "#!/bin/sh\nexit 0\n")
        write_executable(project / "check-connection.sh", "#!/bin/sh\nexit 1\n")
        write_executable(
            project / "stop-stack.sh",
            "#!/bin/sh\nprintf 'rolled back\\n' > \"$ROLLBACK_MARKER\"\n",
        )

        install_fake_podman(fake_bin)
        write_executable(
            fake_bin / "date",
            r'''
            #!/usr/bin/env python3
            import os
            from pathlib import Path

            state = Path(os.environ["FAKE_DATE_STATE"])
            if state.exists():
                print(101)
            else:
                state.write_text("called")
                print(100)
            ''',
        )
        podman_log = root / "podman.jsonl"
        rollback_marker = root / "rollback"
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(podman_log),
                "FAKE_COMPOSE_CONFIG": json.dumps(EFFECTIVE_COMPOSE_CONFIG),
                "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
                "FAKE_DATE_STATE": str(root / "date-state"),
                "ROLLBACK_MARKER": str(rollback_marker),
                "STARTUP_TIMEOUT_SECONDS": "1",
            }
        )

        result = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertTrue(rollback_marker.exists())
        self.assertIn("stopping the stack", result.stderr)
        calls = [entry["argv"] for entry in read_json_lines(podman_log)]
        self.assertTrue(any("up" in call for call in calls))

    def test_a_monitor_that_did_not_start_is_reported_as_such(self) -> None:
        root = self.temporary_directory()
        # Every one of the monitor's own startup failures looks like this: an
        # invalid MONITOR_* value, a lock it declines to take, a mkdir race.
        # It exits within milliseconds, and its diagnostic used to go to
        # /dev/null while start-stack printed PASS — leaving the operator
        # believing a stack is continuously verified with nothing watching it.
        project, env, order_log = self.build_spawn_project(
            root,
            '#!/bin/sh\n'
            'printf "monitor\\n" >>"$ORDER_LOG"\n'
            'printf "FAIL: MONITOR_TICK_SECONDS must be a positive integer\\n" >&2\n'
            'exit 1\n',
        )

        result = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("stack monitor is watching", result.stdout)
        self.assertIn("the stack monitor did not start", result.stderr)
        self.assertEqual(self.lines(order_log), ["check", "monitor"])
        # Its reason is kept rather than discarded, which is the only way the
        # operator can act on it.
        self.assertIn(
            "MONITOR_TICK_SECONDS",
            (project / ".monitor/monitor.log").read_text(),
        )

    def test_start_stack_spawns_the_monitor_only_after_the_check_commits(self) -> None:
        root = self.temporary_directory()
        project, env, order_log = self.build_spawn_project(root, self.LIVE_MONITOR)

        spawned = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )
        self.assertEqual(spawned.returncode, 0, spawned.stderr)
        self.assertIn("stack monitor is watching", spawned.stdout)
        # The monitor is spawned after the commit, so the live check it exists
        # to repeat has itself run first.
        for _ in range(50):
            if "monitor" in self.lines(order_log):
                break
            time.sleep(0.1)
        self.assertEqual(self.lines(order_log), ["check", "monitor"])

        disabled = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env={**env, "MONITOR_DISABLE": "1"},
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )
        self.assertEqual(disabled.returncode, 0, disabled.stderr)
        time.sleep(1.5)
        self.assertEqual(self.lines(order_log), ["check", "monitor", "check"])

    def test_startup_replaces_monitor_with_selected_mode(self):
        root = self.temporary_directory()
        script = '''
            #!/bin/sh
            . ./lib/monitor-lock.sh
            mkdir "$monitor_lock_dir"
            monitor_lock_record "$$"
            printf '%s\\n' "$VPN_MODE" >> "$MODE_LOG"
            : > "$monitor_ready_file"
            sleep 300 &
            sleeper=$!
            trap 'kill "$sleeper"; wait "$sleeper"; rm -rf "$monitor_lock_dir"' EXIT
            trap 'exit 143' TERM
            wait "$sleeper"
        '''
        project, env, _ = self.build_spawn_project(root, script)
        env["MODE_LOG"] = str(root / "modes")
        self.addCleanup(
            subprocess.run, ["/bin/sh", "-c", ". ./lib/monitor-lock.sh; monitor_stop"],
            cwd=project, env=env, capture_output=True, timeout=20,
        )
        for mode in ("secure-core", "port-forwarding-off"):
            result = subprocess.run(
                [str(project / "start-stack.sh")], cwd=project,
                env={**env, "VPN_MODE": mode}, capture_output=True, text=True,
                timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("stack monitor is watching", result.stdout)
        self.assertIn("Stopping the stack monitor", result.stdout)
        self.assertEqual(self.lines(root / "modes"),
                         ["secure-core", "port-forwarding-off"])


class PreflightTests(PreflightFixture):
    def test_recording_a_selection_preserves_the_rest_of_the_file(self) -> None:
        project, fake_bin = self.prepared_project()
        env_file = project / ".env"
        downloads_line = env_file.read_text().strip()
        env_file.write_text(f"{downloads_line}\nTZ=Europe/Berlin\n")
        env_file.chmod(0o600)

        result = self.run_preflight(project, fake_bin, VPN_MODE="secure-core")
        self.assertEqual(result.returncode, 0, result.stderr)

        written = env_file.read_text()
        self.assertIn(downloads_line, written)
        self.assertIn("TZ=Europe/Berlin", written)
        for line in (
            "VPN_MODE=secure-core",
            "VPN_PORT_FORWARDING=off",
            "PORT_FORWARD_ONLY=off",
            "SECURE_CORE_ONLY=on",
        ):
            self.assertIn(line, written)
        self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)

    def test_repeated_runs_do_not_accumulate_managed_keys(self) -> None:
        project, fake_bin = self.prepared_project()
        env_file = project / ".env"

        self.assertEqual(
            self.run_preflight(project, fake_bin, VPN_MODE="secure-core").returncode, 0
        )
        second = self.run_preflight(
            project, fake_bin, VPN_MODE="port-forwarding-off"
        )
        self.assertEqual(second.returncode, 0, second.stderr)

        written = env_file.read_text().splitlines()
        for key in (
            "DOWNLOADS_PATH",
            "VPN_MODE",
            "VPN_PORT_FORWARDING",
            "PORT_FORWARD_ONLY",
            "SECURE_CORE_ONLY",
            "SERVER_COUNTRIES",
        ):
            occurrences = [line for line in written if line.startswith(f"{key}=")]
            self.assertEqual(len(occurrences), 1, f"{key}: {occurrences}")
        self.assertIn("SECURE_CORE_ONLY=off", written)
        self.assertIn("VPN_MODE=port-forwarding-off", written)

    def test_an_unsupported_mode_is_refused_before_anything_is_written(self) -> None:
        project, fake_bin = self.prepared_project()
        env_file = project / ".env"
        before = env_file.read_text()

        result = self.run_preflight(project, fake_bin, VPN_MODE="wide-open")
        self.assertEqual(result.returncode, 1)
        self.assertIn("VPN_MODE must be one of", result.stderr)
        self.assertEqual(env_file.read_text(), before)

    def test_preflight_validates_resolved_mount_instead_of_dotenv_text(self):
        project, fake_bin = self.prepared_project()
        (project / ".env").write_text('DOWNLOADS_PATH="${BASE}/old" # comment\n')
        override = project / "shell-downloads"
        override.mkdir()
        result = self.run_preflight(
            project, fake_bin, DOWNLOADS_PATH=str(override),
            FAKE_DOWNLOADS_PATH=str(override),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        failed = self.run_preflight(
            project, fake_bin, FAKE_DOWNLOADS_PATH=str(project / "missing"),
        )
        self.assertEqual(failed.returncode, 1)
        self.assertIn("download directory does not exist", failed.stderr)

    def test_a_one_run_country_override_is_not_recorded_by_a_mode_change(self):
        # The override applies to this start; the mode change is what gets
        # written. Recording the override too made a "one-run" value stick.
        project, fake_bin = self.prepared_project()
        env_file = project / ".env"
        result = self.run_preflight(
            project, fake_bin, VPN_MODE="secure-core", SERVER_COUNTRIES="Chile"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("selected VPN countries: Chile", result.stdout)
        written = env_file.read_text().splitlines()
        self.assertIn("VPN_MODE=secure-core", written)
        self.assertIn("SERVER_COUNTRIES=Switzerland", written)
        self.assertNotIn("SERVER_COUNTRIES=Chile", written)

    def test_countries_without_a_server_in_the_new_mode_fail_early(self):
        project, fake_bin = self.prepared_project()
        catalog = project / "state/servers/protonvpn.json"
        catalog.parent.mkdir(parents=True)
        catalog.write_text(json.dumps({"servers": [
            {"vpn": "wireguard", "country": "Switzerland", "port_forward": True},
            {"vpn": "wireguard", "country": "Chile", "secure_core": True},
        ]}))
        before = (project / ".env").read_text()
        refused = self.run_preflight(project, fake_bin, VPN_MODE="secure-core")
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn("none of the selected countries offers a secure-core server",
                      refused.stderr)
        self.assertEqual((project / ".env").read_text(), before)

        accepted = self.run_preflight(project, fake_bin)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)

    def test_without_a_catalog_the_country_check_is_skipped(self):
        project, fake_bin = self.prepared_project()
        result = self.run_preflight(project, fake_bin, VPN_MODE="secure-core")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("were not checked against secure-core mode", result.stdout)

    def test_a_weakened_qbittorrent_configuration_is_refused(self):
        project, fake_bin = self.prepared_project()
        self.assertEqual(self.run_preflight(project, fake_bin).returncode, 0)
        config = project / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        config.write_text(config.read_text().replace(
            "WebUI\\AuthSubnetWhitelistEnabled=false",
            "WebUI\\AuthSubnetWhitelistEnabled=true",
        ))
        result = self.run_preflight(project, fake_bin)
        self.assertEqual(result.returncode, 1)
        self.assertIn("WebUI\\AuthSubnetWhitelistEnabled=false", result.stderr)

class TeardownTests(MonitorFixture):
    def test_stop_stack_keeps_the_log_that_records_the_teardown(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        shutil.copy2(REPO / "stop-stack.sh", project / "stop-stack.sh")
        write_executable(fake_bin / "curl", "#!/bin/sh\nexit 7\n")
        monitor_log = project / ".monitor/monitor.log"
        monitor_log.parent.mkdir(parents=True)
        monitor_log.write_text("ALERT: the live check failed\n")

        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_COMPOSE_DOWN_MARKER": str(root / "down.marker"),
            }
        )
        result = subprocess.run(
            [str(project / "stop-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )

        # The monitor's teardown path runs this script, so this is the log the
        # reason for a leak teardown was just written to — and it is the only
        # record of why a stack the operator did not stop is stopped.
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(monitor_log.read_text(), "ALERT: the live check failed\n")

    def test_a_pid_that_is_not_this_monitor_is_left_alone(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        shutil.copy2(REPO / "stop-stack.sh", project / "stop-stack.sh")
        write_executable(fake_bin / "curl", "#!/bin/sh\nexit 7\n")
        # A live process whose command line names the script — a recycled pid
        # landing on an editor, a `tail` on the log, another checkout's monitor
        # — but whose start time is not the one the lock recorded.
        write_executable(project / "monitor-stack.sh", "#!/bin/sh\nsleep 30\n")
        impostor = self.spawn_stand_in(project / "monitor-stack.sh")
        lock_dir = project / ".monitor/lock"
        lock_dir.mkdir(parents=True)
        (lock_dir / "pid").write_text(f"{impostor.pid}\n")
        (lock_dir / "started").write_text("Thu Jan  1 00:00:00 1970\n")

        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_COMPOSE_DOWN_MARKER": str(root / "down.marker"),
            }
        )
        result = subprocess.run(
            [str(project / "stop-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("does not name a running stack monitor", result.stderr)
        self.assertIsNone(impostor.poll(), "an unrelated process was signalled")

    def test_a_monitor_initiated_teardown_does_not_kill_its_caller(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        shutil.copy2(REPO / "stop-stack.sh", project / "stop-stack.sh")
        write_executable(fake_bin / "curl", "#!/bin/sh\nexit 7\n")
        write_executable(project / "monitor-stack.sh", "#!/bin/sh\nsleep 30\n")
        monitor = self.spawn_stand_in(project / "monitor-stack.sh")
        self.claim_monitor_lock(project, monitor.pid)

        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_COMPOSE_DOWN_MARKER": str(root / "down.marker"),
                "STACK_MONITOR_PID": str(monitor.pid),
            }
        )
        result = subprocess.run(
            [str(project / "stop-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )

        # The monitor's own teardown path runs this script and is blocked on
        # it. Signalling it here kills it mid-call, so the line it logs when
        # the teardown *fails* — the one that says the stack is still up — is
        # never written. It stops itself once this returns, and its EXIT trap
        # is what releases the lock.
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("it stops itself", result.stdout)
        self.assertIsNone(monitor.poll(), "the calling monitor was killed")
        self.assertTrue((project / ".monitor/lock").exists())

    def test_stop_stack_stops_the_monitor_before_the_containers(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        # This test exercises the real stop-stack.sh, so it replaces the stub
        # the monitor fixture installs for the delegation tests above.
        shutil.copy2(REPO / "stop-stack.sh", project / "stop-stack.sh")
        # A stand-in whose command line names it as the monitor; the real
        # stop-stack must confirm that before signalling it.
        write_executable(project / "monitor-stack.sh", "#!/bin/sh\nsleep 300\n")
        write_executable(fake_bin / "curl", "#!/bin/sh\nexit 7\n")
        monitor = self.spawn_stand_in(project / "monitor-stack.sh")
        self.claim_monitor_lock(project, monitor.pid)

        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_MONITOR_PID": str(monitor.pid),
                "FAKE_COMPOSE_DOWN_MARKER": str(root / "down.marker"),
            }
        )
        result = subprocess.run(
            [str(project / "stop-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("the stack monitor is stopped", result.stdout)
        monitor.wait(timeout=10)
        self.assertFalse((project / ".monitor/lock").exists())
        # The ordering this test exists for: by the time the first container
        # stop ran, the monitor was already gone.
        entries = read_json_lines(root / "podman.jsonl")
        self.assertIn({"stop_saw_monitor_alive": False}, entries)

    def test_shutdown_does_not_need_a_usable_monitor_log(self):
        for kind in ("hardlink", "symlink", "directory"):
            with self.subTest(kind=kind):
                root, project, env = self.prepare_stop()
                state = project / ".monitor"
                state.mkdir()
                target = root / "untouched"
                target.write_text("preserve\n")
                log = state / "monitor.log"
                if kind == "hardlink":
                    log.hardlink_to(target)
                elif kind == "symlink":
                    log.symlink_to(target)
                else:
                    log.mkdir()
                result = subprocess.run(
                    [str(project / "stop-stack.sh"), "--timeout", "0"],
                    cwd=project, env=env, capture_output=True, text=True, timeout=20,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(target.read_text(), "preserve\n")
                calls = read_json_lines(root / "podman.jsonl")
                self.assertEqual(sum(c["argv"][0] == "stop" for c in calls), 3)

    def test_failed_label_sweeps_never_report_verified_teardown(self):
        for label in ("com.docker.compose.project", "io.podman.compose.project"):
            _root, project, env = self.prepare_stop()
            env["FAKE_LABEL_FAILURE"] = label
            result = subprocess.run(
                [str(project / "stop-stack.sh")], cwd=project, env=env,
                capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("could not enumerate project-labelled containers",
                          result.stderr)
            self.assertIn("could not enumerate project-labelled networks",
                          result.stderr)
            self.assertNotIn("no container from this project remains", result.stdout)
            self.assertNotIn("the project network is gone", result.stdout)

    def test_connected_but_silent_webui_probe_is_bounded_and_unverified(self):
        root, project, env = self.prepare_stop()
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(30)
        release = threading.Event()

        def stall():
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                return
            with connection:
                release.wait(30)

        thread = threading.Thread(target=stall)
        thread.start()
        curl = shutil.which("curl")
        write_executable(
            root / "bin/curl",
            f"""
            #!/usr/bin/env python3
            import os, sys
            os.execv({curl!r}, [{curl!r}, *sys.argv[1:-1],
                     "http://127.0.0.1:{listener.getsockname()[1]}/"])
        """,
        )
        try:
            # Runtime target validation adds work before the HTTP probe. Keep
            # that setup budget separate from curl's five-second timeout,
            # whose exit status remains the assertion below.
            result = subprocess.run(
                [str(project / "stop-stack.sh")],
                cwd=project,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
        finally:
            release.set()
            thread.join(timeout=31)
            listener.close()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("curl exit status 28", result.stderr)
        self.assertNotIn("stack stopped, removed, and verified", result.stdout)

    def test_one_failed_stop_does_not_abandon_the_rest(self):
        root, project, env = self.prepare_stop()
        env["FAKE_STOP_FAIL_ID"] = "qbt-id"
        result = subprocess.run(
            [str(project / "stop-stack.sh"), "--timeout", "0"],
            cwd=project, env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("could not stop qbittorrent", result.stderr)
        stops = [c["argv"] for c in read_json_lines(root / "podman.jsonl")
                 if c.get("argv", [""])[0] == "stop"]
        # Gluetun is still stopped after qBittorrent's stop failed.
        self.assertIn("gluetun-id", stops[-1])
        self.assertNotIn("stack stopped, removed, and verified", result.stdout)

    def test_already_stopped_unclean_containers_keep_their_logs(self):
        # The monitor stops the containers before its verified teardown, so
        # stop-stack.sh finds them already stopped. Compose down removes their
        # logs, so an unclean exit is still shown before that happens.
        for exit_code, shown in (("137", True), ("0", False)):
            with self.subTest(exit_code=exit_code):
                root, project, env = self.prepare_stop()
                env.update(
                    FAKE_CONTAINER_STATUS="exited",
                    FAKE_CONTAINER_EXIT_CODE=exit_code,
                    FAKE_CONTAINER_LOGS="final container output",
                )
                result = subprocess.run(
                    [str(project / "stop-stack.sh"), "--timeout", "0"],
                    cwd=project,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode, 0, output)
                self.assertIn("qbittorrent was already stopped", result.stdout)
                self.assertEqual("Last log lines from qbittorrent" in output, shown)
                calls = [
                    c["argv"]
                    for c in read_json_lines(root / "podman.jsonl")
                    if "argv" in c
                ]
                self.assertFalse(any(c[0] == "stop" for c in calls))

    def test_a_broken_compose_project_is_still_stopped_by_label(self):
        # A missing or broken .env makes Compose unable to render the project;
        # that must not make a running stack impossible to stop.
        root, project, env = self.prepare_stop()
        env["FAKE_COMPOSE_PS_EXIT"] = "1"
        env["FAKE_LABELLED_SERVICES"] = "gluetun qbittorrent trackers-sync"
        result = subprocess.run(
            [str(project / "stop-stack.sh"), "--timeout", "0"],
            cwd=project, env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("finding its containers by label", result.stderr)
        calls = [
            c["argv"] for c in read_json_lines(root / "podman.jsonl") if "argv" in c
        ]
        self.assertEqual(
            [c[-1] for c in calls if c[0] == "stop"],
            ["sync-id", "qbt-id", "gluetun-id"],
        )
        self.assertEqual(
            sorted(c[-1] for c in calls if c[0] == "rm"),
            ["gluetun-id", "qbt-id", "sync-id"],
        )
        self.assertFalse(any(c[0] == "compose" and "down" in c for c in calls))

if __name__ == "__main__":
    unittest.main()
