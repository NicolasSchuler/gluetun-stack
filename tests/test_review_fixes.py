from __future__ import annotations

import importlib.util
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import test_security_regressions as fixtures

REPO = fixtures.REPO
spec = importlib.util.spec_from_file_location("env_file", REPO / "env-file.py")
assert spec and spec.loader
ENV_FILE = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ENV_FILE)


def monitor_environment(root: Path) -> dict[str, str]:
    return {
        **os.environ,
        "PATH": f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "PODMAN_LOG": str(root / "podman.jsonl"),
        "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
        "CHECK_LOG": str(root / "check.log"),
        "STOP_LOG": str(root / "stop.log"),
        "MONITOR_TICK_SECONDS": "1",
        "MONITOR_MIN_CHECK_INTERVAL_SECONDS": "0",
        "MONITOR_MAX_TICKS": "1",
        "MONITOR_BACKSTOP_SECONDS": "0",
        "MONITOR_ALERT_COMMAND": ":",
    }


class MonitorFixTests(fixtures.ScriptTestCase):
    def setUp(self):
        self.fixture = fixtures.StackMonitorTests()
        self.addCleanup(self.fixture.doCleanups)

    def route_sequence(self, root: Path):
        sequence = self.fixture.monitor_sequence(root, [{}, {}, {}, {}])
        fixtures.write_executable(root / "bin/route", '''
            #!/usr/bin/env python3
            import os
            from pathlib import Path
            tick = int(Path(os.environ["FAKE_MONITOR_TICK_FILE"]).read_text())
            print("interface: en1" if tick == 2 else "interface: en0")
        ''')
        return sequence

    def test_failed_verification_remains_pending_after_route_returns(self):
        for failed_check in (1, 2, 125):
            with self.subTest(check_status=failed_check):
                root = self.temporary_directory()
                project = self.fixture.build_monitor_project(root)
                fixtures.install_fake_podman(root / "bin")
                sequence = self.route_sequence(root)
                fixtures.write_executable(project / "check-connection.sh", '''
                    #!/bin/sh
                    printf 'check\\n' >> "$CHECK_LOG"
                    [ "$(wc -l < "$CHECK_LOG")" -eq 2 ] || exit 0
                    exit "$FAILED_CHECK"
                ''')
                result = self.fixture.run_monitor(
                    project, root / "bin", root, **sequence,
                    FAILED_CHECK=str(failed_check), FAKE_STOP_EXIT="1",
                    MONITOR_ALERT_COMMAND=":", MONITOR_MAX_TICKS="4",
                    MONITOR_BACKSTOP_SECONDS="0",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.lines(root / "check.log"), ["check"] * 3)

    def test_rate_limited_route_event_survives_return_to_baseline(self):
        root = self.temporary_directory()
        project = self.fixture.build_monitor_project(root)
        fixtures.install_fake_podman(root / "bin")
        sequence = self.route_sequence(root)
        fixtures.write_executable(root / "bin/date", '''
            #!/usr/bin/env python3
            import os
            from pathlib import Path
            path = Path(os.environ["FAKE_MONITOR_TICK_FILE"])
            tick = int(path.read_text()) if path.exists() else 0
            print(100 if tick < 3 else 200)
        ''')
        result = self.fixture.run_monitor(
            project, root / "bin", root, **sequence,
            MONITOR_MIN_CHECK_INTERVAL_SECONDS="60", MONITOR_MAX_TICKS="4",
            MONITOR_BACKSTOP_SECONDS="0",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check"] * 2)

    def test_stopped_service_is_degraded_then_reverified(self):
        root = self.temporary_directory()
        project = self.fixture.build_monitor_project(root)
        fixtures.install_fake_podman(root / "bin")
        sequence = self.fixture.monitor_sequence(
            root, [{}, {"qbt-id": {"running": False}}, {}, {}]
        )
        result = self.fixture.run_monitor(
            project, root / "bin", root, **sequence,
            MONITOR_MAX_TICKS="4", MONITOR_BACKSTOP_SECONDS="0",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(root / "check.log"), ["check"] * 2)
        self.assertEqual(self.lines(root / "stop.log"), [])
        self.assertIn("degraded state", (project / ".monitor/monitor.log").read_text())

    def test_concurrent_launch_cannot_steal_incomplete_lock(self):
        root = self.temporary_directory()
        project = self.fixture.build_monitor_project(root)
        fixtures.install_fake_podman(root / "bin")
        fixtures.write_executable(root / "bin/mkdir", '''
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

    def test_startup_replaces_monitor_with_selected_mode(self):
        root = self.temporary_directory()
        script = '''
            #!/bin/sh
            . ./monitor-lock.sh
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
        project, env, _ = self.fixture.build_spawn_project(root, script)
        env["MODE_LOG"] = str(root / "modes")
        self.addCleanup(
            subprocess.run, ["/bin/sh", "-c", ". ./monitor-lock.sh; monitor_stop"],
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


class TeardownFixTests(fixtures.ScriptTestCase):
    def prepare_stop(self):
        root = self.temporary_directory()
        project = fixtures.StackMonitorTests().build_monitor_project(root)
        fixtures.install_fake_podman(root / "bin")
        shutil.copy2(REPO / "stop-stack.sh", project / "stop-stack.sh")
        (project / "compose.yaml").write_text("name: gluetun-stack\nservices: {}\n")
        fixtures.write_executable(root / "bin/curl", "#!/bin/sh\nexit 7\n")
        env = monitor_environment(root)
        env["FAKE_COMPOSE_DOWN_MARKER"] = str(root / "down")
        return root, project, env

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
                calls = fixtures.read_json_lines(root / "podman.jsonl")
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
        listener.settimeout(15)
        release = threading.Event()

        def stall():
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                return
            with connection:
                release.wait(15)

        thread = threading.Thread(target=stall)
        thread.start()
        curl = shutil.which("curl")
        fixtures.write_executable(root / "bin/curl", f'''
            #!/usr/bin/env python3
            import os, sys
            os.execv({curl!r}, [{curl!r}, *sys.argv[1:-1],
                     "http://127.0.0.1:{listener.getsockname()[1]}/"])
        ''')
        try:
            result = subprocess.run(
                [str(project / "stop-stack.sh")], cwd=project, env=env,
                capture_output=True, text=True, timeout=12,
            )
        finally:
            release.set()
            thread.join(timeout=16)
            listener.close()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("curl exit status 28", result.stderr)
        self.assertNotIn("stack stopped, removed, and verified", result.stdout)


class ConfigurationFixTests(fixtures.ScriptTestCase):
    def test_dotenv_comments_quotes_duplicates_and_interpolation(self):
        path = self.temporary_directory() / ".env"
        path.write_text('''
BASE=https://old.example
IP_CHECK_URL=https://discard.example
IP_CHECK_URL="${BASE}/ip" # use the exported base
LITERAL='${BASE}/ip'
EMPTY= # empty
FALLBACK=${MISSING:-${BASE}/fallback}
''')
        values = ENV_FILE.read_values(path, {"BASE": "https://exported.example"})
        self.assertEqual(values["IP_CHECK_URL"], "https://exported.example/ip")
        self.assertEqual(values["LITERAL"], "${BASE}/ip")
        self.assertEqual(values["EMPTY"], "")
        self.assertEqual(values["FALLBACK"], "https://exported.example/fallback")

    def test_dotenv_rejects_malformed_values_without_echoing_input(self):
        path = self.temporary_directory() / ".env"
        path.write_text('IP_CHECK_URL="private-value\n')
        result = subprocess.run(
            [sys.executable, str(REPO / "env-file.py"), str(path), "IP_CHECK_URL"],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("private-value", result.stderr)

    def test_preflight_validates_resolved_mount_instead_of_dotenv_text(self):
        fixture = fixtures.EnvFileTests()
        self.addCleanup(fixture.doCleanups)
        project, fake_bin = fixture.prepared_project()
        (project / ".env").write_text('DOWNLOADS_PATH="${BASE}/old" # comment\n')
        override = project / "shell-downloads"
        override.mkdir()
        result = fixture.run_preflight(
            project, fake_bin, DOWNLOADS_PATH=str(override),
            FAKE_DOWNLOADS_PATH=str(override),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        failed = fixture.run_preflight(
            project, fake_bin, FAKE_DOWNLOADS_PATH=str(project / "missing"),
        )
        self.assertEqual(failed.returncode, 1)
        self.assertIn("download directory does not exist", failed.stderr)

    def test_explicitly_empty_echo_url_is_unknown(self):
        fixture = fixtures.SecurityRegressionTests()
        self.addCleanup(fixture.doCleanups)
        run = fixture.run_connection_checker(
            "8080/tcp -> 127.0.0.1:8080", IP_CHECK_URL="",
        )
        self.assertEqual(run.result.returncode, 2, run.result.stderr)
        self.assertEqual(run.curl_calls, [])


class DecoderFixTests(fixtures.ScriptTestCase):
    def test_signed_integers_use_only_the_four_byte_sign_bit(self):
        # Independent bytes, not the suite's unsigned-integer encoder.
        for encoded, expected in (("010180", 128), ("02018000", 32768),
                                  ("0301800000", 8388608),
                                  ("0401ffffffff", -1)):
            with self.subTest(encoded=encoded):
                data = bytes.fromhex(encoded)
                self.assertEqual(fixtures.GEOIP.Decoder(data, 0).decode(0),
                                 (expected, len(data)))

    def test_boolean_at_end_has_no_payload(self):
        for encoded, expected in (("0007", False), ("0107", True)):
            data = bytes.fromhex(encoded)
            self.assertEqual(fixtures.GEOIP.Decoder(data, 0).decode(0),
                             (expected, len(data)))
