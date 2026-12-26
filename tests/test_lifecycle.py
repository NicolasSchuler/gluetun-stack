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
    JOURNAL,
    REPO,
    MonitorFixture,
    PreflightFixture,
    build_start_stack_project,
    install_fake_podman,
    link_project_script,
    read_json_lines,
    write_cached_executable,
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
        time.sleep(0.2)
        self.assertEqual(self.lines(order_log), ["check", "monitor", "check"])

    def start_with_the_real_monitor(self, check_script: str):
        root = self.temporary_directory()
        project, env, order_log = self.build_spawn_project(root, "")
        link_project_script(REPO / "monitor-stack.sh", project / "monitor-stack.sh")
        write_executable(project / "check-connection.sh", check_script)
        # Real time: the monitor accepts a recent check only.
        (root / "bin/date").unlink()
        self.addCleanup(
            subprocess.run,
            ["/bin/sh", "-c", ". ./lib/monitor-lock.sh; monitor_stop"],
            cwd=project,
            env=env,
            capture_output=True,
            timeout=20,
        )
        write_executable(root / "bin/route", "#!/bin/sh\necho 'interface: en0'\n")
        started = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env={
                **env,
                "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
                "MONITOR_ALERT_COMMAND": ":",
                "MONITOR_BACKSTOP_SECONDS": "0",
                "MONITOR_MAX_TICKS": "4",
                "MONITOR_TICK_SECONDS": "1",
                "STARTUP_TIMEOUT_SECONDS": "30",
            },
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertIn("stack monitor is watching", started.stdout)
        self.assertEqual(list((project / ".monitor").glob(".checker-report.*")), [])
        return order_log, (project / ".monitor/monitor.log").read_text()

    def test_a_start_checks_the_stack_once(self) -> None:
        order_log, log = self.start_with_the_real_monitor(
            '#!/bin/sh\nprintf "check\\n" >>"$ORDER_LOG"\n'
            '[ -z "${STACK_CHECKER_REPORT_FILE:-}" ] || '
            'printf \'{"exit_code":0}\\n\' >"$STACK_CHECKER_REPORT_FILE"\n'
        )
        self.assertEqual(self.lines(order_log), ["check"])
        self.assertIn("accepted the check that startup has just made", log)

    def test_a_change_after_the_startup_check_is_checked_again(self) -> None:
        # The stand-in for a change: the check itself rewrites qBittorrent's
        # settings, so the stack is not the one that was being checked.
        order_log, log = self.start_with_the_real_monitor(
            '#!/bin/sh\nprintf "check\\n" >>"$ORDER_LOG"\n'
            '[ -z "${STACK_CHECKER_REPORT_FILE:-}" ] || '
            'printf \'{"exit_code":0}\\n\' >"$STACK_CHECKER_REPORT_FILE"\n'
            'cd "$(dirname "$0")/qbittorrent/config/qBittorrent/config"\n'
            '[ -e changed ] || printf "\\n" >>qBittorrent.conf\n'
            ": >changed\n"
        )
        self.assertEqual(self.lines(order_log), ["check", "check"])
        self.assertNotIn("accepted the check", log)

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
    def test_downloads_must_be_separate_from_host_controls(self):
        project, fake_bin = self.prepared_project()
        alias = project.parent / "alias"
        alias.symlink_to(project / "secrets", target_is_directory=True)
        nested = project / "secrets/nested"
        nested.mkdir()
        protected = [project, project.parent, alias, nested, project / ".monitor"]
        if (project / "SECRETS").exists():
            protected.append(project / "SECRETS")
        for path in protected:
            with self.subTest(path=path):
                result = self.run_preflight(
                    project, fake_bin, FAKE_DOWNLOADS_PATH=str(path)
                )
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("DOWNLOADS_PATH", result.stderr)
        sibling = project.parent / "outside downloads"
        sibling.mkdir()
        result = self.run_preflight(project, fake_bin, FAKE_DOWNLOADS_PATH=str(sibling))
        self.assertEqual(result.returncode, 0, result.stderr)
        external_state = sibling / "private-state"
        external_state.mkdir()
        (project / "state").symlink_to(external_state, target_is_directory=True)
        result = self.run_preflight(project, fake_bin, FAKE_DOWNLOADS_PATH=str(sibling))
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("protected directory state", result.stderr)
        (project / "state").unlink()
        (project / "state").symlink_to(
            sibling / "future-state", target_is_directory=True
        )
        result = self.run_preflight(project, fake_bin, FAKE_DOWNLOADS_PATH=str(sibling))
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("protected directory state", result.stderr)

    def test_control_policy_must_be_present_and_deny_all(self):
        project, fake_bin = self.prepared_project()
        auth = project / "gluetun/control-server-auth.toml"
        original = auth.read_text()
        for content in (
            None,
            "",
            "secret-sentinel = [",
            original.replace("routes = []", 'routes = ["GET /v1/vpn/status"]'),
            original + '\n[[roles]]\nname = "secret-sentinel"\n',
            "symlink",
        ):
            with self.subTest(content=content):
                auth.unlink(missing_ok=True)
                if content == "symlink":
                    auth.symlink_to(REPO / "gluetun/control-server-auth.toml")
                elif content is not None:
                    auth.write_text(content)
                result = self.run_preflight(project, fake_bin)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(auth.name, result.stderr)
                self.assertNotIn("secret-sentinel", result.stderr)

    def test_both_profiles_reject_wrong_section_case_and_reverse_proxy(self):
        project, fake_bin = self.prepared_project()
        self.assertEqual(self.run_preflight(project, fake_bin).returncode, 0)
        active = project / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        seed = active.read_text()
        for profile in (active, active.with_name("qBittorrent_new.conf")):
            for content in (
                seed.replace("[BitTorrent]", "[bittorrent]"),
                seed.replace(
                    "ReverseProxySupportEnabled=false",
                    "ReverseProxySupportEnabled=true",
                ),
            ):
                with self.subTest(profile=profile.name):
                    profile.write_text(content)
                    result = self.run_preflight(project, fake_bin)
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertIn("qBittorrent", result.stderr)
                    profile.write_text(seed)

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
        catalog = project / "state/servers.json"
        catalog.parent.mkdir(parents=True)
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
                                "port_forward": True,
                            },
                            {
                                "vpn": "wireguard",
                                "country": "Chile",
                                "secure_core": True,
                            },
                        ],
                    },
                }
            )
        )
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

    def test_invalid_boolean_flags_are_refused_before_startup(self):
        for env_var in ("CHECK_ONLY", "MONITOR_DISABLE"):
            with self.subTest(env_var=env_var):
                project, fake_bin = self.prepared_project()
                result = self.run_preflight(project, fake_bin, **{env_var: "true"})
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"{env_var} must be 0 or 1", result.stderr)
                self.assertFalse((project.parent / "podman.jsonl").exists())

    def test_hardlinked_secret_and_reserved_ports_are_refused_before_startup(
        self,
    ) -> None:
        project, fake_bin = self.prepared_project()
        key = project / "secrets/wireguard_private_key"
        hardlink = project / "shared-wg-link"
        hardlink.hardlink_to(key)
        linked_res = self.run_preflight(project, fake_bin)
        self.assertEqual(linked_res.returncode, 1)
        self.assertIn("unshared", linked_res.stderr)
        hardlink.unlink()

        for reserved_port in ("8000", "8080"):
            port_res = self.run_preflight(
                project, fake_bin, QBT_UNFORWARDED_PORT=reserved_port
            )
            self.assertEqual(port_res.returncode, 1)
            self.assertIn("reserved", port_res.stderr)

    def test_qbt_webui_password_secret_permissions_are_enforced(self) -> None:
        project, fake_bin = self.prepared_project()
        secret = project / "secrets/qbt_webui_password"

        # Absent is allowed for backward compatibility with existing installs
        absent_res = self.run_preflight(project, fake_bin)
        self.assertEqual(absent_res.returncode, 0, absent_res.stderr)

        # Bad mode (0644) is rejected
        secret.write_text("hud-secret-pw\n", encoding="utf-8")
        secret.chmod(0o644)
        bad_mode_res = self.run_preflight(project, fake_bin)
        self.assertEqual(bad_mode_res.returncode, 1)
        self.assertIn("qbt_webui_password", bad_mode_res.stderr)
        self.assertIn("600", bad_mode_res.stderr)

        # Symlink is rejected
        secret.unlink()
        decoy = project / "decoy-qbt-pw"
        decoy.write_text("hud-secret-pw\n", encoding="utf-8")
        decoy.chmod(0o600)
        secret.symlink_to(decoy)
        symlink_res = self.run_preflight(project, fake_bin)
        self.assertEqual(symlink_res.returncode, 1)
        self.assertIn("symbolic link", symlink_res.stderr)

        # Mode 0600 regular file passes
        secret.unlink()
        secret.write_text("hud-secret-pw\n", encoding="utf-8")
        secret.chmod(0o600)
        ok_res = self.run_preflight(project, fake_bin)
        self.assertEqual(ok_res.returncode, 0, ok_res.stderr)

    def test_completion_webhook_url_secret_permissions_are_enforced(self) -> None:
        project, fake_bin = self.prepared_project()
        secret = project / "secrets/completion_webhook_url"

        secret.write_text("https://hooks.example.test/abc\n", encoding="utf-8")
        secret.chmod(0o644)
        bad_mode = self.run_preflight(project, fake_bin)
        self.assertEqual(bad_mode.returncode, 1)
        self.assertIn("completion_webhook_url", bad_mode.stderr)
        self.assertIn("600", bad_mode.stderr)

        secret.unlink()
        decoy = project / "decoy-webhook"
        decoy.write_text("https://hooks.example.test/abc\n", encoding="utf-8")
        decoy.chmod(0o600)
        secret.symlink_to(decoy)
        symlink_res = self.run_preflight(project, fake_bin)
        self.assertEqual(symlink_res.returncode, 1)
        self.assertIn("symbolic link", symlink_res.stderr)

        secret.unlink()
        secret.write_text("https://hooks.example.test/abc\n", encoding="utf-8")
        secret.chmod(0o600)
        ok_res = self.run_preflight(project, fake_bin)
        self.assertEqual(ok_res.returncode, 0, ok_res.stderr)


class TeardownTests(MonitorFixture):
    def test_stop_stack_keeps_the_log_that_records_the_teardown(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        link_project_script(REPO / "stop-stack.sh", project / "stop-stack.sh")
        write_cached_executable(fake_bin / "curl", "#!/bin/sh\nexit 7\n")
        monitor_log = project / ".monitor/monitor.log"
        monitor_log.parent.mkdir(parents=True)
        monitor_log.write_text("ALERT: the live check failed\n")
        status = project / ".monitor/status.json"
        status.write_text('{"state": "leak", "monitor": {"last_exit_code": 4}}')
        status.chmod(0o600)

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
        # The verified stop also answers the open question of an earlier leak.
        saved = json.loads(status.read_text())
        self.assertEqual(saved["state"], "leak")
        self.assertEqual(saved["monitor"]["last_exit_code"], 3)

    def test_a_port_that_still_answers_is_not_a_verified_stop(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        link_project_script(REPO / "stop-stack.sh", project / "stop-stack.sh")
        write_cached_executable(fake_bin / "curl", "#!/bin/sh\nexit 0\n")
        write_cached_executable(fake_bin / "sleep", "#!/bin/sh\nexit 0\n")
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "PODMAN_LOG": str(root / "podman.jsonl"),
                "FAKE_COMPOSE_DOWN_MARKER": str(root / "down.marker"),
                "FAKE_CONTAINER_LOGS": "INFO [vpn] connecting to 203.0.113.9",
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
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("something still answers on 127.0.0.1:8080", result.stderr)
        self.assertNotIn("stack stopped, removed, and verified", result.stdout)
        record = JOURNAL.read_events(project)[-1]
        self.assertEqual((record["event"], record["exit"]), ("stop", 1))
        # Removal deletes the container's log, so a redacted tail is kept.
        saved = (project / ".monitor/gluetun-last.log").read_text()
        self.assertIn("connecting to", saved)
        self.assertNotIn("203.0.113.9", saved)

    def test_a_pid_that_is_not_this_monitor_is_left_alone(self) -> None:
        root = self.temporary_directory()
        project = self.build_monitor_project(root)
        fake_bin = root / "bin"
        install_fake_podman(fake_bin)
        link_project_script(REPO / "stop-stack.sh", project / "stop-stack.sh")
        write_cached_executable(fake_bin / "curl", "#!/bin/sh\nexit 7\n")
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
        link_project_script(REPO / "stop-stack.sh", project / "stop-stack.sh")
        write_cached_executable(fake_bin / "curl", "#!/bin/sh\nexit 7\n")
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
        link_project_script(REPO / "stop-stack.sh", project / "stop-stack.sh")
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
        down = next(
            entry["argv"] for entry in read_json_lines(root / "podman.jsonl")
            if "down" in entry["argv"]
        )
        self.assertEqual(down[down.index("down"):],
                         ["down", "--remove-orphans", "--timeout", "0"])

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
        (project / "compose.yaml").write_text("name: different-project\n")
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

    def test_failed_startup_does_not_spawn_monitor(self) -> None:
        root = self.temporary_directory()
        project, env, order_log = self.build_spawn_project(root, self.LIVE_MONITOR)
        write_executable(project / "check-connection.sh", "#!/bin/sh\nexit 1\n")
        result = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.lines(order_log), ["rollback"])
        self.assertFalse((project / ".monitor/lock").exists())

    def test_unforwarded_qbittorrent_binding_and_rollback_paths(self) -> None:
        root = self.temporary_directory()
        project, env, _order_log = self.build_spawn_project(root, self.LIVE_MONITOR)
        set_pref_log = root / "setprefs.jsonl"
        env["FAKE_SET_PREFERENCES_LOG"] = str(set_pref_log)
        env["FAKE_COMPOSE_CONFIG"] = json.dumps(
            {
                "services": {
                    "gluetun": {
                        "environment": {
                            "VPN_PORT_FORWARDING": "off",
                            "PORT_FORWARD_ONLY": "off",
                            "SECURE_CORE_ONLY": "off",
                            "SERVER_COUNTRIES": "Switzerland",
                        }
                    }
                }
            }
        )
        env["MONITOR_DISABLE"] = "1"
        result = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = read_json_lines(set_pref_log)
        self.assertTrue(calls)
        joined = " ".join(calls[0])
        self.assertIn("--max-redirect=0", joined)
        self.assertIn("--no-hsts", joined)
        self.assertIn('"listen_port":6881', joined)
        self.assertIn('"current_network_interface":"tun0"', joined)

        # Rollback accepts stop-stack exit 2 as clean enough, and falls back to
        # `compose down` when stop-stack exits 1. Also checker exit 4 triggers rollback.
        for stop_exit, check_exit, expect_down in (
            ("2", "1", False),
            ("1", "1", True),
            ("0", "4", False),
        ):
            with self.subTest(stop_exit=stop_exit, check_exit=check_exit):
                r_root = self.temporary_directory()
                r_proj, r_env, _ = self.build_spawn_project(r_root, self.LIVE_MONITOR)
                write_executable(
                    r_proj / "check-connection.sh", f"#!/bin/sh\nexit {check_exit}\n"
                )
                write_executable(
                    r_proj / "stop-stack.sh", f"#!/bin/sh\nexit {stop_exit}\n"
                )
                res = subprocess.run(
                    [str(r_proj / "start-stack.sh")],
                    cwd=r_proj,
                    env=r_env,
                    text=True,
                    capture_output=True,
                    check=False,
                    timeout=30,
                )
                self.assertEqual(res.returncode, 1)
                pod_calls = [
                    e["argv"] for e in read_json_lines(r_root / "podman.jsonl")
                ]
                self.assertEqual(
                    any("down" in c for c in pod_calls), expect_down, pod_calls
                )

    def test_early_dying_monitor_exits_wait_fast_and_does_not_hold_lock(self) -> None:
        root = self.temporary_directory()
        project, env, _ = self.build_spawn_project(
            root, "#!/bin/sh\nexit 1\n"
        )
        start = time.monotonic()
        result = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=20,
        )
        elapsed = time.monotonic() - start
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(elapsed, 15.0)
        self.assertIn("the stack monitor did not start", result.stderr)

    def test_preflight_rejects_symlinks_and_leading_zeros_and_occupied_8080(self):
        pre_root = self.temporary_directory()
        fake_bin = pre_root / "bin"
        fake_bin.mkdir()
        install_fake_podman(fake_bin)
        project = build_start_stack_project(pre_root)

        def run_pre(**extra_env: str) -> subprocess.CompletedProcess[str]:
            pre_env = {
                **os.environ,
                "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
                "PODMAN_LOG": str(pre_root / "podman.jsonl"),
                "FAKE_COMPOSE_CONFIG": json.dumps(EFFECTIVE_COMPOSE_CONFIG),
                "CHECK_ONLY": "1",
                **extra_env,
            }
            return subprocess.run(
                [str(project / "start-stack.sh")],
                cwd=project,
                env=pre_env,
                text=True,
                capture_output=True,
                check=False,
            )

        # Leading zero integers rejected.
        for var, val in (
            ("QBT_UNFORWARDED_PORT", "06881"),
            ("STARTUP_TIMEOUT_SECONDS", "08"),
        ):
            res = run_pre(**{var: val})
            self.assertEqual(res.returncode, 1, res.stderr)

        # Symlinked qBittorrent.conf or .env or secret rejected.
        qbt_dir = project / "qbittorrent/config/qBittorrent/config"
        qbt_dir.mkdir(parents=True, exist_ok=True)
        (qbt_dir / "qBittorrent.conf").unlink(missing_ok=True)
        victim = project / "victim"
        victim.write_text("keep")
        (qbt_dir / "qBittorrent.conf").symlink_to(victim)
        res = run_pre()
        self.assertEqual(res.returncode, 1)
        self.assertEqual(victim.read_text(), "keep")

        # Symlinked .env rejected.
        (qbt_dir / "qBittorrent.conf").unlink()
        env_target = project / "real.env"
        env_target.write_text((project / ".env").read_text())
        env_target.chmod(0o600)
        (project / ".env").unlink()
        (project / ".env").symlink_to(env_target)
        res_env = run_pre()
        self.assertEqual(res_env.returncode, 1)
        self.assertIn("symbolic link", res_env.stderr)

        # Port 8080 occupied when gluetun is stopped triggers port-in-use failure.
        root = self.temporary_directory()
        proj, env, _ = self.build_spawn_project(root, self.LIVE_MONITOR)
        state = root / "stopped.json"
        state.write_text(json.dumps({"gluetun-id": {"running": False}}))
        env["FAKE_INSPECT_STATE_FILE"] = str(state)
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", 8080))
                sock.listen()
                res_port = subprocess.run(
                    [str(proj / "start-stack.sh")],
                    cwd=proj,
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                    timeout=20,
                )
                self.assertEqual(res_port.returncode, 1)
                self.assertIn("127.0.0.1:8080 is already in use", res_port.stderr)
            except OSError:
                pass

    def test_stop_stack_states_stoptimeout_curl_retry_and_orphan_sweep(self) -> None:
        # Non-stopped states (restarting/paused/unknown) still get stopped;
        # StopTimeout=0 falls back to 10; exit 137 yields exit 2.
        for status in ("restarting", "paused", "unknown"):
            with self.subTest(status=status):
                root, project, env = self.prepare_stop()
                env.update(
                    FAKE_CONTAINER_STATUS=status,
                    FAKE_STOP_TIMEOUT="0",
                    FAKE_CONTAINER_EXIT_CODE="137",
                )
                res = subprocess.run(
                    [str(project / "stop-stack.sh")],
                    cwd=project,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
                stops = [
                    c["argv"]
                    for c in read_json_lines(root / "podman.jsonl")
                    if c.get("argv", [""])[0] == "stop"
                ]
                self.assertEqual(len(stops), 3)
                self.assertTrue(all(c[1:3] == ["-t", "10"] for c in stops), stops)

        # Transient curl 52/56 retries before succeeding on 7.
        root, project, env = self.prepare_stop()
        curl_count = root / "curl.count"
        write_cached_executable(
            root / "bin/curl",
            r"""
            #!/bin/sh
            n=0
            [ ! -r "$CURL_COUNT_FILE" ] || IFS= read -r n < "$CURL_COUNT_FILE"
            printf '%s\n' "$((n + 1))" > "$CURL_COUNT_FILE"
            case "$n" in
              0) exit 52 ;;
              1) exit 56 ;;
              *) exit 7 ;;
            esac
            """,
        )
        env["CURL_COUNT_FILE"] = str(curl_count)
        res_retry = subprocess.run(
            [str(project / "stop-stack.sh"), "--timeout", "0"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res_retry.returncode, 0, res_retry.stdout + res_retry.stderr)
        self.assertEqual(int(curl_count.read_text()), 3)

        # Fallback teardown sweeps orphan containers and networks.
        root2, project2, env2 = self.prepare_stop()
        env2.pop("FAKE_COMPOSE_DOWN_MARKER", None)
        env2["FAKE_COMPOSE_PS_EXIT"] = "1"
        env2["FAKE_LABELLED_SERVICES"] = "gluetun qbittorrent trackers-sync"
        env2["FAKE_PROJECT_CONTAINERS"] = "gluetun-id\nqbt-id\nsync-id\norphan-id"
        env2["FAKE_PROJECT_NETWORKS"] = "gluetun-stack_default"
        res_orphan = subprocess.run(
            [str(project2 / "stop-stack.sh"), "--timeout", "0"],
            cwd=project2,
            env=env2,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(
            res_orphan.returncode, 0, res_orphan.stdout + res_orphan.stderr
        )
        calls2 = [
            c["argv"] for c in read_json_lines(root2 / "podman.jsonl") if "argv" in c
        ]
        removed = [c[-1] for c in calls2 if c[0] == "rm"]
        self.assertIn("orphan-id", removed)
        self.assertTrue(
            any(c[:2] == ["network", "rm"] for c in calls2), calls2
        )

    def test_stack_compose_cli_guards_and_env_scrubbing(self) -> None:
        root, project, env = self.prepare_stop()
        # Extra COMPOSE_* vars scrubbed, stats/volumes read-only, watch/scale checked.
        env.update(
            COMPOSE_IGNORE_ORPHANS="true",
            COMPOSE_REMOVE_ORPHANS="true",
            COMPOSE_STATUS_STDOUT="1",
        )
        res_stats = subprocess.run(
            [str(project / "stack-compose.sh"), "stats", "--no-stream"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(res_stats.returncode, 0, res_stats.stderr)
        call = next(
            c
            for c in read_json_lines(root / "podman.jsonl")
            if "stats" in c["argv"]
        )
        self.assertEqual(call["compose_env"]["COMPOSE_PROJECT_NAME"], "gluetun-stack")
        self.assertEqual(call["compose_env"]["COMPOSE_IGNORE_ORPHANS"], "false")
        self.assertEqual(call["compose_env"]["COMPOSE_REMOVE_ORPHANS"], "false")
        self.assertIsNone(call["compose_env"]["COMPOSE_STATUS_STDOUT"])

        # Leading flag rejected.
        bad = subprocess.run(
            [str(project / "stack-compose.sh"), "--project-name", "evil", "ps"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(bad.returncode, 1)

        # Docker < 28 rejects `watch` and `scale`.
        if os.environ.get("TEST_CONTAINER_ENGINE") == "docker":
            for sub in ("watch", "scale"):
                res_old = subprocess.run(
                    [str(project / "stack-compose.sh"), sub],
                    cwd=project,
                    env={**env, "FAKE_SERVER_VERSION": "27.5.1"},
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                self.assertEqual(res_old.returncode, 1, res_old.stderr)

    def test_monitor_exit_after_teardown_fails_startup_and_partial_down_recovers(self):
        # M4: If the monitor tears the stack down and exits before the handoff
        # completes, start-stack.sh must fail rather than claiming it is running.
        root, env, _ = self.build_spawn_project(
            self.temporary_directory(),
            '#!/bin/sh\n: >"$FAKE_COMPOSE_DOWN_MARKER"\nexit 1\n',
        )
        env["FAKE_COMPOSE_DOWN_MARKER"] = str(root.parent / "torndown")
        res = subprocess.run(
            [str(root / "start-stack.sh")],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 1)
        self.assertIn("stack is no longer running", res.stderr)

        # M13: Fallback `rm` after partial `compose down` tolerates containers
        # that `down` already removed before failing.
        _s_root, s_project, s_env = self.prepare_stop()
        s_env.update(
            FAKE_COMPOSE_DOWN_REMOVE_IDS="qbt-id",
            FAKE_COMPOSE_DOWN_EXIT="1",
            FAKE_RM_FAIL_ON_MISSING="1",
        )
        res_stop = subprocess.run(
            [str(s_project / "stop-stack.sh"), "--timeout", "0"],
            cwd=s_project,
            env=s_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res_stop.returncode, 0, res_stop.stdout + res_stop.stderr)

        # L3: Vanished orphan container during fallback rm still exits 0.
        _o_root, o_proj, o_env = self.prepare_stop()
        o_env.update(
            FAKE_COMPOSE_DOWN_EXIT="1",
            FAKE_COMPOSE_DOWN_REMOVE_IDS="orphan-vanished",
            FAKE_PROJECT_CONTAINERS="orphan-vanished",
            FAKE_RM_FAIL_ON_MISSING="1",
            FAKE_LABELLED_SERVICES="gluetun qbittorrent trackers-sync",
        )
        o_env.pop("FAKE_COMPOSE_DOWN_MARKER", None)
        o_res = subprocess.run(
            [str(o_proj / "stop-stack.sh"), "--timeout", "0"],
            cwd=o_proj,
            env=o_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(o_res.returncode, 0, o_res.stdout + o_res.stderr)

    def test_pre_up_qbittorrent_stop_catches_tampering_and_aborts_on_stop_errors(
        self,
    ) -> None:
        # M10: Stopping a running qbittorrent before `up -d` catches config
        # tampering flushed on container exit before booting the new stack.
        qbt_root = self.temporary_directory()
        qbt_proj, qbt_env, order_log = self.build_spawn_project(
            qbt_root, self.LIVE_MONITOR
        )
        qbt_conf = qbt_proj / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        qbt_env.update(
            FAKE_COMPOSE_PROJECT_CONTAINERS="gluetun-id\nqbt-id\nsync-id",
            FAKE_STOP_REWRITE_QBT_CONF=str(qbt_conf),
        )
        res_qbt = subprocess.run(
            [str(qbt_proj / "start-stack.sh")],
            cwd=qbt_proj,
            env=qbt_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res_qbt.returncode, 1)
        self.assertIn("does not meet the stack's safety settings", res_qbt.stderr)
        self.assertIn("rollback", self.lines(order_log))
        up_calls = [
            c
            for c in read_json_lines(qbt_root / "podman.jsonl")
            if "up" in c.get("argv", [])
        ]
        self.assertEqual(up_calls, [])
        # H1: Failed `ps --status running qbittorrent` or failed `stop qbittorrent`
        # aborts startup cleanly before `compose up -d`.
        for fail_env in (
            {"FAKE_COMPOSE_PS_REJECT_SERVICE": "qbittorrent"},
            {
                "FAKE_COMPOSE_PROJECT_CONTAINERS": "gluetun-id\nqbt-id\nsync-id",
                "FAKE_COMPOSE_STOP_EXIT": "1",
            },
        ):
            with self.subTest(fail_env=fail_env):
                h1_root = self.temporary_directory()
                h1_proj, h1_env, h1_order = self.build_spawn_project(
                    h1_root, self.LIVE_MONITOR
                )
                h1_env.update(fail_env)
                h1_res = subprocess.run(
                    [str(h1_proj / "start-stack.sh")],
                    cwd=h1_proj,
                    env=h1_env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(h1_res.returncode, 1)
                self.assertIn("rollback", self.lines(h1_order))
                ups = [
                    c
                    for c in read_json_lines(h1_root / "podman.jsonl")
                    if "up" in c.get("argv", [])
                ]
                self.assertEqual(ups, [])

    def test_startup_reconciles_forwarded_port_when_hook_exhausted_retries(
        self,
    ) -> None:
        # M7: start-stack.sh reconciles forwarded port when hook exhausted retries.
        f_root = self.temporary_directory()
        f_proj, f_env, _ = self.build_spawn_project(f_root, self.LIVE_MONITOR)
        pref_log = f_root / "set_prefs.jsonl"
        f_env.update(
            FAKE_FORWARDED_PORT="51413",
            FAKE_PREFERENCES=json.dumps(
                {
                    "current_network_interface": "lo",
                    "listen_port": 0,
                    "random_port": True,
                }
            ),
            FAKE_SET_PREFERENCES_LOG=str(pref_log),
        )
        f_res = subprocess.run(
            [str(f_proj / "start-stack.sh")],
            cwd=f_proj,
            env=f_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(f_res.returncode, 0, f_res.stdout + f_res.stderr)
        self.assertIn("51413", pref_log.read_text())

    def test_partial_container_disappearance_at_monitor_handoff_fails_startup(
        self,
    ) -> None:
        # M6: Partial container disappearance at monitor handoff fails startup.
        m6_root = self.temporary_directory()
        m6_proj, m6_env, _ = self.build_spawn_project(
            m6_root, '#!/bin/sh\nexit 1\n'
        )
        m6_env["FAKE_PROJECT_CONTAINERS"] = "gluetun-id\nqbt-id"
        state_file = m6_root / "missing.json"
        state_file.write_text(json.dumps({"sync-id": {"running": False}}))
        m6_env["FAKE_COMPOSE_PS_ROWS"] = json.dumps(
            [
                {"Service": "gluetun", "ID": "gluetun-id", "State": "running"},
                {"Service": "qbittorrent", "ID": "qbt-id", "State": "running"},
            ]
        )
        m6_res = subprocess.run(
            [str(m6_proj / "start-stack.sh")],
            cwd=m6_proj,
            env=m6_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(m6_res.returncode, 1)
        self.assertIn("incomplete stack", m6_res.stderr)

    def test_detached_monitor_owns_new_session_and_reconcile_clears_iface_address(
        self,
    ) -> None:
        import signal

        root = self.temporary_directory()
        daemon_monitor = (
            "#!/bin/sh\n"
            ". ./lib/monitor-lock.sh\n"
            'mkdir -p "$monitor_lock_dir"\n'
            'monitor_lock_record "$$"\n'
            ': >"$monitor_ready_file"\n'
            "sleep 60 &\n"
            "sleeper=$!\n"
            'trap \'kill "$sleeper" 2>/dev/null || :; '\
            'wait "$sleeper" 2>/dev/null || :; '\
            'rm -rf "$monitor_lock_dir"\' EXIT\n'
            "trap 'exit 143' TERM\n"
            'wait "$sleeper"\n'
        )
        project, env, _ = self.build_spawn_project(root, daemon_monitor)
        pref_log = root / "reconcile_prefs.jsonl"
        env.update(
            FAKE_FORWARDED_PORT="6881",
            FAKE_PREFERENCES=json.dumps(
                {
                    "current_network_interface": "tun0",
                    "current_interface_address": "0.0.0.0",
                    "listen_port": 6881,
                }
            ),
            FAKE_SET_PREFERENCES_LOG=str(pref_log),
        )
        self.addCleanup(
            subprocess.run,
            ["/bin/sh", "-c", ". ./lib/monitor-lock.sh; monitor_stop"],
            cwd=project,
            env=env,
            capture_output=True,
            timeout=20,
        )
        launcher = subprocess.Popen(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        out, err = launcher.communicate(timeout=30)
        self.assertEqual(launcher.returncode, 0, out + err)
        self.assertIn("stack monitor is watching", out)
        self.assertIn(
            '"current_interface_address":""', " ".join(read_json_lines(pref_log)[0])
        )

        monitor_pid = int((project / ".monitor/lock/pid").read_text().strip())
        self.assertNotEqual(monitor_pid, launcher.pid)
        # Signalling the launching shell's entire process group must not kill the
        # detached monitor, which now leads its own session.
        with self.assertRaises(ProcessLookupError):
            os.killpg(launcher.pid, signal.SIGTERM)
        time.sleep(0.2)
        state = subprocess.run(
            ["ps", "-p", str(monitor_pid), "-o", "state="],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        self.assertTrue(state and not state.startswith("Z"), state)

    def test_immediate_exit1_rollback_does_not_retry_until_deadline(
        self,
    ) -> None:
        r_root = self.temporary_directory()
        r_proj, r_env, order_log = self.build_spawn_project(r_root, self.LIVE_MONITOR)
        check_count = r_root / "check.count"
        write_executable(
            r_proj / "check-connection.sh",
            f"#!/bin/sh\nprintf 'x\\n' >> {str(check_count)!r}\nexit 1\n",
        )
        r_env["STARTUP_TIMEOUT_SECONDS"] = "30"
        res = subprocess.run(
            [str(r_proj / "start-stack.sh")],
            cwd=r_proj,
            env=r_env,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(res.returncode, 1)
        self.assertEqual(len(self.lines(check_count)), 1)
        self.assertEqual(self.lines(order_log), ["rollback"])

    def test_second_sigterm_does_not_abort_startup_rollback(self) -> None:
        root = self.temporary_directory()
        project, env, order_log = self.build_spawn_project(root, self.LIVE_MONITOR)
        started_rollback = root / "rollback.started"
        finished_rollback = root / "rollback.done"
        write_executable(project / "check-connection.sh", "#!/bin/sh\nexit 1\n")
        write_executable(
            project / "stop-stack.sh",
            f"#!/bin/sh\n"
            f"printf 'started\\n' > {str(started_rollback)!r}\n"
            f"sleep 0.4\n"
            f"printf 'done\\n' > {str(finished_rollback)!r}\n"
            f"printf 'rollback\\n' >> {str(order_log)!r}\n",
        )
        proc = subprocess.Popen(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        for _ in range(300):
            if started_rollback.exists():
                break
            time.sleep(0.05)
        self.assertTrue(started_rollback.exists(), "rollback did not start")
        # SIGTERM during rollback_startup must not abort stop-stack.sh.
        proc.terminate()
        time.sleep(0.05)
        proc.terminate()
        stdout, stderr = proc.communicate(timeout=15)
        self.assertNotEqual(proc.returncode, 0, stdout + stderr)
        self.assertTrue(finished_rollback.exists(), "SIGTERM aborted startup rollback")
        self.assertEqual(self.lines(order_log), ["rollback"])

    def test_startup_backfills_missing_hardened_qbt_defaults(self) -> None:
        root = self.temporary_directory()
        project, env, _order_log = self.build_spawn_project(root, self.LIVE_MONITOR)
        env["MONITOR_DISABLE"] = "1"
        conf_path = (
            project / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        )
        conf_path.parent.mkdir(parents=True, exist_ok=True)
        seed_lines = [
            line
            for line in (
                REPO / "qbittorrent/defaults/qBittorrent.conf"
            ).read_text().splitlines()
            if not line.startswith(
                (
                    "Session\\BlockPeersOnPrivilegedPorts=",
                    "Session\\WebTorrentSTUNServer=",
                )
            )
        ]
        legacy_conf = "\n".join(seed_lines) + "\n"
        conf_path.write_text(legacy_conf)
        conf_path.chmod(0o600)

        # CHECK_ONLY validates without mutating an existing profile.
        check_res = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env={**env, "CHECK_ONLY": "1"},
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(check_res.returncode, 0, check_res.stdout + check_res.stderr)
        self.assertEqual(conf_path.read_text(), legacy_conf)

        # Full start backfills the missing keys once qBittorrent is quiescent.
        start_res = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(start_res.returncode, 0, start_res.stdout + start_res.stderr)
        self.assertIn(
            "applied missing hardened qBittorrent defaults to existing profile",
            start_res.stdout,
        )
        migrated = conf_path.read_text()
        self.assertIn("Session\\BlockPeersOnPrivilegedPorts=true\n", migrated)
        self.assertIn("Session\\WebTorrentSTUNServer=\n", migrated)
        self.assertEqual(conf_path.stat().st_mode & 0o777, 0o600)

        # Explicitly disabling a hardened setting is rejected rather than overwritten.
        unsafe_conf = migrated.replace(
            "Session\\BlockPeersOnPrivilegedPorts=true",
            "Session\\BlockPeersOnPrivilegedPorts=false",
        )
        conf_path.write_text(unsafe_conf)
        conf_path.chmod(0o600)
        fail_res = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(fail_res.returncode, 1)
        self.assertEqual(conf_path.read_text(), unsafe_conf)


class SharedProxyLifecycleTests(MonitorFixture):
    def test_start_stack_with_proxy_creates_secrets_and_rejects_port_conflicts(
        self,
    ) -> None:
        root = self.temporary_directory()
        project, env, _order = self.build_spawn_project(root, self.LIVE_MONITOR)
        with (project / ".env").open("a", encoding="utf-8") as fh:
            fh.write("VPN_PROXY_ENABLED=1\nVPN_PROXY_PORT=8892\n")
        (project / ".env").chmod(0o600)

        # Port collision with QBT_UNFORWARDED_PORT fails closed before Compose.
        clash = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env={
                **env,
                "CHECK_ONLY": "1",
                "VPN_MODE": "port-forwarding-off",
                "QBT_UNFORWARDED_PORT": "8892",
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(clash.returncode, 1, clash.stdout + clash.stderr)
        self.assertIn("VPN_PROXY_PORT", clash.stderr)

        # CHECK_ONLY=1 with VPN_PROXY_ENABLED=1 auto-creates mode-600 secrets.
        check_res = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env={**env, "CHECK_ONLY": "1"},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(check_res.returncode, 0, check_res.stdout + check_res.stderr)
        for name in (
            "proxy_client_user",
            "proxy_client_password",
            "proxy_upstream_user",
            "proxy_upstream_password",
        ):
            secret = project / "secrets" / name
            self.assertTrue(secret.is_file(), name)
            self.assertEqual(secret.stat().st_mode & 0o777, 0o600)

        # Full startup succeeds, waits for vpn-proxy health, and passes proxy env
        # to check-connection.sh.
        env_dump = root / "checker-env.txt"
        write_executable(
            project / "check-connection.sh",
            "#!/bin/sh\n"
            f'printf "%s|%s|%s\\n" "${{STACK_PROFILE:-}}" '
            f'"${{VPN_PROXY_ENABLED:-}}" "${{VPN_PROXY_PORT:-}}" > {str(env_dump)!r}\n'
            "exit 0\n",
        )
        start_res = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(start_res.returncode, 0, start_res.stdout + start_res.stderr)
        self.assertEqual(env_dump.read_text().strip(), "full|1|8892")

        # An occupied loopback port fails closed before bringing up containers.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            busy_port = listener.getsockname()[1]
            busy_root = self.temporary_directory()
            busy_proj, busy_env, _ = self.build_spawn_project(
                busy_root, self.LIVE_MONITOR
            )
            # Use vpn-only so preflight checks the proxy port directly even if a
            # live qBittorrent instance occupies 127.0.0.1:8080 on the host.
            (busy_proj / ".env").write_text(
                "TZ=Europe/Berlin\nSTACK_PROFILE=vpn-only\n"
                "VPN_MODE=port-forwarding-off\n"
                f"VPN_PROXY_ENABLED=1\nVPN_PROXY_PORT={busy_port}\n"
            )
            (busy_proj / ".env").chmod(0o600)
            busy_res = subprocess.run(
                [str(busy_proj / "start-stack.sh")],
                cwd=busy_proj,
                env={
                    **busy_env,
                    "FAKE_PS_MISSING": "1",
                    "VPN_MODE": "port-forwarding-off",
                },
                capture_output=True,
                text=True,
                timeout=30,
            )
        self.assertEqual(busy_res.returncode, 1, busy_res.stdout + busy_res.stderr)
        self.assertIn(f"127.0.0.1:{busy_port}", busy_res.stderr)

    def test_start_stack_vpn_only_succeeds_without_downloads_and_rejects_pf(
        self,
    ) -> None:
        root = self.temporary_directory()
        project, env, _ = self.build_spawn_project(root, self.LIVE_MONITOR)
        # Strip DOWNLOADS_PATH and remove downloads/ and qbittorrent/config/.
        (project / ".env").write_text(
            "TZ=Europe/Berlin\nSTACK_PROFILE=vpn-only\nVPN_PROXY_ENABLED=1\n"
            "VPN_MODE=port-forwarding-off\n"
        )
        (project / ".env").chmod(0o600)
        shutil.rmtree(project / "downloads", ignore_errors=True)
        shutil.rmtree(project / "qbittorrent/config", ignore_errors=True)

        # Rejects VPN_MODE=port-forwarding under STACK_PROFILE=vpn-only.
        bad_pf = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env={**env, "CHECK_ONLY": "1", "VPN_MODE": "port-forwarding"},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(bad_pf.returncode, 1, bad_pf.stdout + bad_pf.stderr)
        self.assertIn("port-forwarding", bad_pf.stderr)

        # Succeeds cleanly with VPN_MODE=port-forwarding-off and never creates
        # qbittorrent/config/.
        env["FAKE_COMPOSE_CONFIG"] = json.dumps(
            {
                "services": {
                    "gluetun": {
                        "environment": {
                            "VPN_PORT_FORWARDING": "off",
                            "PORT_FORWARD_ONLY": "off",
                            "SECURE_CORE_ONLY": "off",
                            "SERVER_COUNTRIES": "Switzerland",
                        }
                    }
                }
            }
        )
        ok_res = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(ok_res.returncode, 0, ok_res.stdout + ok_res.stderr)
        self.assertFalse((project / "qbittorrent/config").exists())

    def test_stop_stack_stops_vpn_proxy_first_and_notes_vpn_clients_network(
        self,
    ) -> None:
        root, project, env = self.prepare_stop()
        with (project / ".env").open("a", encoding="utf-8") as fh:
            fh.write("VPN_PROXY_ENABLED=1\nVPN_PROXY_PORT=8893\n")
        (project / ".env").chmod(0o600)
        # Keep gluetun-vpn-clients present after compose down to verify NOTE.
        env["FAKE_PROJECT_NETWORKS"] = "gluetun-vpn-clients"
        env.pop("FAKE_COMPOSE_DOWN_MARKER", None)
        env["FAKE_COMPOSE_DOWN_REMOVE_IDS"] = "gluetun-id qbt-id sync-id proxy-id"
        # Fake curl fails with exit 7 (port released) on both 8080 and 8893.
        write_executable(root / "bin/curl", "#!/bin/sh\nexit 7\n")

        res = subprocess.run(
            [str(project / "stop-stack.sh"), "--timeout", "0"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("nothing is listening on 127.0.0.1:8080", res.stdout)
        self.assertIn("nothing is listening on 127.0.0.1:8893", res.stdout)
        self.assertIn(
            "NOTE: gluetun-vpn-clients is an internal-only network", res.stderr
        )
        calls = read_json_lines(root / "podman.jsonl")
        stop_targets = [
            c["argv"][-1] for c in calls if c["argv"] and c["argv"][0] == "stop"
        ]
        self.assertTrue(stop_targets, calls)
        self.assertEqual(stop_targets[0], "proxy-id", stop_targets)

    def test_start_stack_rejects_watch_folder_overlapping_downloads(self) -> None:
        root = self.temporary_directory()
        project, env, _ = self.build_spawn_project(root, self.LIVE_MONITOR)
        downloads_dir = project / "downloads"
        nested_watch = downloads_dir / "nested-watch"
        nested_watch.mkdir(parents=True, exist_ok=True)
        wf_json = project / "qbittorrent/config/qBittorrent/config/watched_folders.json"
        # CHECK_ONLY=1 rejects TORRENT_WATCH_PATH overlapping DOWNLOADS_PATH.
        for bad_watch in (downloads_dir, nested_watch):
            with self.subTest(bad_watch=bad_watch):
                (project / ".env").write_text(
                    f"DOWNLOADS_PATH={downloads_dir}\n"
                    f"TORRENT_WATCH_PATH={bad_watch}\n"
                    "TZ=Europe/Berlin\n"
                )
                (project / ".env").chmod(0o600)
                bad_res = subprocess.run(
                    [str(project / "start-stack.sh")],
                    cwd=project,
                    env={**env, "CHECK_ONLY": "1", "FAKE_WATCH_PATH": str(bad_watch)},
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(bad_res.returncode, 1, bad_res.stdout + bad_res.stderr)
                self.assertIn("TORRENT_WATCH_PATH", bad_res.stderr)
                self.assertFalse(wf_json.exists())

    def test_start_stack_syncs_and_removes_watch_folder(self) -> None:
        root = self.temporary_directory()
        project, env, _ = self.build_spawn_project(root, self.LIVE_MONITOR)
        watch_dir = root / "watch-folder"
        watch_dir.mkdir()
        downloads_dir = project / "downloads"
        wf_json = project / "qbittorrent/config/qBittorrent/config/watched_folders.json"

        # Valid sibling TORRENT_WATCH_PATH writes /watch entry at mode 0600.
        (project / ".env").write_text(
            f"DOWNLOADS_PATH={downloads_dir}\n"
            f"TORRENT_WATCH_PATH={watch_dir}\n"
            "TZ=Europe/Berlin\n"
        )
        (project / ".env").chmod(0o600)
        ok_res = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env={**env, "FAKE_WATCH_PATH": str(watch_dir)},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(ok_res.returncode, 0, ok_res.stdout + ok_res.stderr)
        self.assertTrue(wf_json.is_file())
        self.assertEqual(wf_json.stat().st_mode & 0o777, 0o600)
        wf_data = json.loads(wf_json.read_text(encoding="utf-8"))
        self.assertEqual(
            wf_data["/watch"],
            {
                "add_torrent_params": {
                    "save_path": "/downloads",
                    "use_auto_tmm": False,
                },
                "recursive": False,
            },
        )

        # Removing TORRENT_WATCH_PATH and restarting removes /watch entry.
        (project / ".env").write_text(
            f"DOWNLOADS_PATH={downloads_dir}\nTZ=Europe/Berlin\n"
        )
        (project / ".env").chmod(0o600)
        clean_env = dict(env)
        clean_env.pop("FAKE_WATCH_PATH", None)
        off_res = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(off_res.returncode, 0, off_res.stdout + off_res.stderr)
        wf_after = json.loads(wf_json.read_text(encoding="utf-8"))
        self.assertNotIn("/watch", wf_after)

    def test_start_stack_private_tracker_mode_seed_and_drift_refusal(self) -> None:
        root = self.temporary_directory()
        project, env, _ = self.build_spawn_project(root, self.LIVE_MONITOR)
        downloads_dir = project / "downloads"
        qbt_conf = project / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        qbt_conf.unlink(missing_ok=True)
        (project / ".env").write_text(
            f"DOWNLOADS_PATH={downloads_dir}\n"
            "TZ=Europe/Berlin\n"
            "TRACKER_MODE=private\n"
        )
        (project / ".env").chmod(0o600)

        # Fresh seed install in private mode writes strict private settings.
        seed_res = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env={**env, "CHECK_ONLY": "1"},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(seed_res.returncode, 0, seed_res.stdout + seed_res.stderr)
        self.assertTrue(qbt_conf.is_file())
        seeded = qbt_conf.read_text(encoding="utf-8")
        for expected in (
            r"Session\DHTEnabled=false",
            r"Session\PeXEnabled=false",
            r"Session\LSDEnabled=false",
            r"Session\AddTrackersEnabled=false",
            r"Session\AddTrackersFromURLEnabled=false",
            r"Session\AnonymousModeEnabled=false",
            r"Session\Encryption=0",
            r"Session\AdditionalTrackers=",
        ):
            self.assertIn(expected, seeded, seeded)

        # Hand-edited .env drift fails closed without overwriting qBittorrent.conf.
        public_conf = (
            "[BitTorrent]\n"
            "Session\\Interface=tun0\n"
            "Session\\InterfaceName=tun0\n"
            "Session\\DHTEnabled=true\n"
            "Session\\PeXEnabled=true\n"
            "Session\\LSDEnabled=false\n"
            "Session\\AddTrackersEnabled=true\n"
            "Session\\AdditionalTrackers=udp://tracker.example:6969/announce\n"
            "Session\\AddTrackersFromURLEnabled=false\n"
            "Session\\AdditionalTrackersURL=\n"
            "Session\\AnonymousModeEnabled=true\n"
            "Session\\Encryption=1\n"
            "Session\\Port=6881\n"
            "[Preferences]\n"
            "WebUI\\LocalHostAuth=true\n"
            "WebUI\\AuthSubnetWhitelistEnabled=false\n"
            "WebUI\\CSRFProtection=true\n"
            "WebUI\\ClickjackingProtection=true\n"
            "WebUI\\HostHeaderValidation=true\n"
            "WebUI\\UseUPnP=false\n"
        )
        qbt_conf.write_text(public_conf, encoding="utf-8")
        qbt_conf.chmod(0o600)
        drift_res = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env={**env, "CHECK_ONLY": "1"},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(drift_res.returncode, 1, drift_res.stdout + drift_res.stderr)
        self.assertIn(
            "gluetun-stack config set --tracker-mode private",
            drift_res.stderr,
        )
        self.assertEqual(qbt_conf.read_text(encoding="utf-8"), public_conf)

    def test_stop_falls_back_to_labels_when_env_has_invalid_wireguard_mtu(
        self,
    ) -> None:
        _, project, env = self.prepare_stop()
        env_path = project / ".env"
        env_path.write_text(
            env_path.read_text(encoding="utf-8") + "WIREGUARD_MTU=invalid\n",
            encoding="utf-8",
        )
        env_path.chmod(0o600)
        res = subprocess.run(
            [str(project / "stop-stack.sh"), "--timeout", "0"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("finding its containers by label instead", res.stderr)
        self.assertIn("stack stopped, removed, and verified", res.stdout)

    def test_start_rejects_empty_csv_items_and_exports_runtime_target_to_checker(
        self,
    ) -> None:
        root = self.temporary_directory()
        project, env, _ = self.build_spawn_project(root, self.LIVE_MONITOR)
        base_cfg = json.loads(env["FAKE_COMPOSE_CONFIG"])
        for key, value in (
            ("SERVER_COUNTRIES", "Switzerland,,Iceland"),
            ("SERVER_COUNTRIES", "Switzerland,"),
            ("SERVER_CITIES", "Zurich,,Geneva"),
            ("SERVER_HOSTNAMES", "ch-01.protonvpn.net,"),
        ):
            with self.subTest(key=key, value=value):
                cfg = json.loads(json.dumps(base_cfg))
                cfg["services"]["gluetun"]["environment"][key] = value
                res = subprocess.run(
                    [str(project / "start-stack.sh")],
                    cwd=project,
                    env={
                        **env,
                        "CHECK_ONLY": "1",
                        "FAKE_COMPOSE_CONFIG": json.dumps(cfg),
                    },
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(res.returncode, 1, res.stdout + res.stderr)

        # Whitespace-only optional SERVER_CITIES is accepted as unset.
        ws_cfg = json.loads(json.dumps(base_cfg))
        ws_cfg["services"]["gluetun"]["environment"]["SERVER_CITIES"] = "   "
        ws_res = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env={
                **env,
                "CHECK_ONLY": "1",
                "FAKE_COMPOSE_CONFIG": json.dumps(ws_cfg),
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(ws_res.returncode, 0, ws_res.stdout + ws_res.stderr)

        # Child check-connection.sh inherits STACK_RUNTIME_TARGET & PROJECT.
        from pathlib import Path

        captured_env = root / "checker-env.txt"
        write_executable(
            project / "check-connection.sh",
            f"""
            #!/bin/sh
            printf '%s\\n%s\\n' \\
              "${{STACK_RUNTIME_TARGET:-}}" \\
              "${{STACK_RUNTIME_PROJECT:-}}" >{str(captured_env)!r}
            exit 0
            """,
        )
        start_res = subprocess.run(
            [str(project / "start-stack.sh")],
            cwd=project,
            env={**env, "MONITOR_DISABLE": "1"},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(
            start_res.returncode, 0, start_res.stdout + start_res.stderr
        )
        lines = captured_env.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2, lines)
        self.assertIn('"engine":', lines[0])
        self.assertEqual(Path(lines[1]).resolve(), project.resolve())

    def test_checker_holder_matches_python_check_cli_process(self) -> None:
        import sys

        from gluetun_stack.monitor_state import (
            CHECKER_COMMAND_MARKERS,
            find_process_holder,
        )

        root = self.temporary_directory()
        lock_dir = root / ".monitor/lock"
        lock_dir.mkdir(parents=True, mode=0o700)
        # Spawn a harmless Python process whose argv carries `check-cli`.
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)", "check-cli"]
        )
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        started = subprocess.run(
            ["ps", "-p", str(proc.pid), "-o", "lstart="],
            env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        started_norm = " ".join(started.split())
        (lock_dir / "checker-pid").write_text(f"{proc.pid}\n", encoding="utf-8")
        (lock_dir / "checker-started").write_text(
            f"UTC:{started_norm}\n", encoding="utf-8"
        )
        self.assertEqual(
            find_process_holder(
                lock_dir / "checker-pid",
                lock_dir / "checker-started",
                CHECKER_COMMAND_MARKERS,
            ),
            proc.pid,
        )
        shell_probe = subprocess.run(
            [
                "/bin/sh",
                "-c",
                f'. {str(REPO / "lib/monitor-lock.sh")!r} && monitor_checker_holder',
            ],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(shell_probe.returncode, 0, shell_probe.stderr)
        self.assertEqual(shell_probe.stdout.strip(), str(proc.pid))

    def test_interrupted_mutating_compose_holds_lifecycle_guard_until_child_exits(
        self,
    ) -> None:
        import fcntl
        import signal

        root = self.temporary_directory()
        project, env, _ = self.build_spawn_project(root, self.LIVE_MONITOR)
        orig_bin = root / "bin"
        wrap_bin = root / "wrap-bin"
        wrap_bin.mkdir()
        started = root / "compose-up-started"
        exited = root / "compose-up-exited"
        for tool in ("docker", "podman", "podman-compose"):
            orig_tool = orig_bin / tool
            if not orig_tool.exists():
                continue
            write_executable(
                wrap_bin / tool,
                f"""
                #!/bin/sh
                case " $* " in
                  *" up "*)
                    trap 'sleep 0.35; : >{str(exited)!r}; exit 0' TERM
                    : >{str(started)!r}
                    sleep 30 &
                    wait $! || :
                    exit 0
                    ;;
                esac
                exec {str(orig_tool)!r} "$@"
                """,
            )
        env = {**env, "PATH": f"{wrap_bin}:{env['PATH']}"}
        proc = subprocess.Popen(
            [str(project / "stack-compose.sh"), "up", "-d"],
            cwd=project,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(proc.wait)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not started.exists():
            time.sleep(0.02)
        self.assertTrue(started.exists(), "wrapped compose up did not start")

        proc.send_signal(signal.SIGTERM)
        guard_path = project / ".monitor/lifecycle.guard"
        saw_locked_before_child_exit = False
        fd = os.open(guard_path, os.O_RDWR)
        try:
            poll_end = time.monotonic() + 2.0
            while time.monotonic() < poll_end and not exited.exists():
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    saw_locked_before_child_exit = True
                    time.sleep(0.02)
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                    self.fail(
                        "lifecycle.guard released before interrupted compose exited"
                    )
        finally:
            os.close(fd)

        rc = proc.wait(timeout=10)
        self.assertEqual(rc, 143)
        self.assertTrue(exited.exists())
        self.assertTrue(saw_locked_before_child_exit)

    def test_sigterm_during_preflight_does_not_wake_vm(self) -> None:
        import fcntl
        import signal

        root = self.temporary_directory()
        project, env, _ = self.build_spawn_project(root, self.LIVE_MONITOR)
        orig_bin = root / "bin"
        wrap_bin = root / "wrap-bin"
        wrap_bin.mkdir()
        info_started = root / "info-started"
        wake_called = root / "wake-called"
        write_executable(
            wrap_bin / "colima",
            f"#!/bin/sh\n: >{str(wake_called)!r}\nexit 0\n",
        )
        for tool in ("docker", "podman"):
            orig_tool = orig_bin / tool
            if not orig_tool.exists():
                continue
            write_executable(
                wrap_bin / tool,
                f"""
                #!/bin/sh
                case " $* " in
                  *" machine start "*)
                    : >{str(wake_called)!r}
                    exit 0
                    ;;
                  *" info "*)
                    : >{str(info_started)!r}
                    sleep 30
                    exit 0
                    ;;
                esac
                exec {str(orig_tool)!r} "$@"
                """,
            )
        env = {**env, "PATH": f"{wrap_bin}:{env['PATH']}", "AUTO_START_VM": "1"}
        proc = subprocess.Popen(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(proc.wait)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not info_started.exists():
            time.sleep(0.02)
        self.assertTrue(info_started.exists(), "preflight info probe did not start")

        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=10)
        self.assertEqual(rc, 143)
        self.assertFalse(
            wake_called.exists(), "SIGTERM during preflight must not trigger VM wake"
        )
        fd = os.open(project / ".monitor/lifecycle.guard", os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def test_sigterm_during_compose_up_reaps_process_group_before_rollback(
        self,
    ) -> None:
        import signal

        root = self.temporary_directory()
        project, env, _ = self.build_spawn_project(root, self.LIVE_MONITOR)
        orig_bin = root / "bin"
        wrap_bin = root / "wrap-bin"
        wrap_bin.mkdir()
        up_started = root / "up-started"
        grandchild_marker = root / "grandchild-survived"
        for tool in ("docker", "podman", "podman-compose"):
            orig_tool = orig_bin / tool
            if not orig_tool.exists():
                continue
            write_executable(
                wrap_bin / tool,
                f"""
                #!/bin/sh
                case " $* " in
                  *" up "*)
                    (sleep 0.5; : >{str(grandchild_marker)!r}) &
                    : >{str(up_started)!r}
                    sleep 30
                    exit 0
                    ;;
                esac
                exec {str(orig_tool)!r} "$@"
                """,
            )
        env = {**env, "PATH": f"{wrap_bin}:{env['PATH']}", "MONITOR_DISABLE": "1"}
        proc = subprocess.Popen(
            [str(project / "start-stack.sh")],
            cwd=project,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(proc.wait)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not up_started.exists():
            time.sleep(0.02)
        self.assertTrue(up_started.exists(), "compose up did not start")

        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=15)
        self.assertEqual(rc, 143)
        time.sleep(0.7)
        self.assertFalse(
            grandchild_marker.exists(),
            "orphan grandchild survived SIGTERM during compose up",
        )

    def test_stop_preserves_inherited_sig_ign_for_rollback_and_nohup(self) -> None:
        import signal

        root, project, env = self.prepare_stop()
        orig_bin = root / "bin"
        wrap_bin = root / "wrap-bin"
        wrap_bin.mkdir()
        down_started = root / "down-started"
        for tool in ("docker", "podman", "podman-compose"):
            orig_tool = orig_bin / tool
            if not orig_tool.exists():
                continue
            write_executable(
                wrap_bin / tool,
                f"""
                #!/bin/sh
                case " $* " in
                  *" down "*)
                    if [ ! -e {str(down_started)!r} ]; then
                      : >{str(down_started)!r}
                      /bin/sleep 0.6
                    fi
                    ;;
                esac
                exec {str(orig_tool)!r} "$@"
                """,
            )
        env = {**env, "PATH": f"{wrap_bin}:{env['PATH']}"}
        # Simulate both `nohup` (SIGHUP=SIG_IGN) and startup rollback
        # (SIGINT/SIGTERM/SIGHUP=SIG_IGN): stop-stack.sh must not override
        # inherited SIG_IGN and abort mid-teardown on repeated signals.
        proc = subprocess.Popen(
            [
                "/bin/sh",
                "-c",
                'trap "" HUP INT TERM; exec "$1" --timeout 0',
                "sh",
                str(project / "stop-stack.sh"),
            ],
            cwd=project,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(proc.wait)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not down_started.exists():
            time.sleep(0.02)
        self.assertTrue(down_started.exists(), "compose down did not start")

        for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            proc.send_signal(sig)
        stdout, stderr = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, 0, stdout + stderr)
        self.assertIn("stack stopped, removed, and verified", stdout)


if __name__ == "__main__":
    unittest.main()
