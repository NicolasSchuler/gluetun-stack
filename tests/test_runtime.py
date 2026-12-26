"""Offline lifecycle routing for saved Podman connections and Docker contexts."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

from support import (
    EFFECTIVE_COMPOSE_CONFIG,
    ENTRY_POINTS,
    REPO,
    ScriptTestCase,
    build_start_stack_project,
    install_fake_podman,
    install_fake_runtime_curl,
    link_project_script,
    read_json_lines,
    write_cached_executable,
    write_executable,
)

# support puts lib/ on sys.path, so the package imports must follow it.
# isort: split
from gluetun_stack import runtime as RUNTIME


class RuntimeFixture(ScriptTestCase):
    def prepare(self) -> tuple[Path, Path, dict[str, str]]:
        root = self.temporary_directory()
        project = build_start_stack_project(root)
        (project / ".runtime.json").unlink(missing_ok=True)
        for name in ENTRY_POINTS:
            link_project_script(REPO / name, project / name)
        fake_bin = root / "bin"
        fake_bin.mkdir()
        install_fake_podman(fake_bin)
        write_cached_executable(project / "update-geoip.sh", "#!/bin/sh\nexit 0\n")
        install_fake_runtime_curl(fake_bin)
        env = {
            **os.environ,
            "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
            "PODMAN_LOG": str(root / "engine.jsonl"),
            "RUNTIME_METADATA_LOG": str(root / "metadata.jsonl"),
            "FAKE_COMPOSE_CONFIG": json.dumps(EFFECTIVE_COMPOSE_CONFIG),
            "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
            "FAKE_COMPOSE_DOWN_MARKER": str(root / "down"),
            "MONITOR_DISABLE": "1",
            "STARTUP_TIMEOUT_SECONDS": "1",
            "MONITOR_TICK_SECONDS": "1",
            "MONITOR_MIN_CHECK_INTERVAL_SECONDS": "0",
            "MONITOR_MAX_TICKS": "1",
            "MONITOR_BACKSTOP_SECONDS": "0",
            "MONITOR_ALERT_COMMAND": ":",
            "GEOIP_DB_PATH": str(root / "missing.mmdb"),
            "PROTON_CATALOG_PATH": str(root / "missing-catalog.json"),
        }
        return root, project, env

    def save_runtime(self, project: Path, engine="docker", name="colima") -> Path:
        endpoint = (
            f"unix:///tmp/{name}.sock"
            if engine == "docker"
            else "ssh://user@127.0.0.1:5555/run/user/501/podman/podman.sock"
        )
        path = project / ".runtime.json"
        path.write_text(
            json.dumps({"engine": engine, "name": name, "endpoint": endpoint}) + "\n"
        )
        path.chmod(0o600)
        return path

    def run_script(self, project, env, script, *args):
        return subprocess.run(
            ["/bin/sh", str(project / script), *args],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=40,
        )

    def assert_routed(self, root, engine="docker", name="colima"):
        calls = read_json_lines(root / "engine.jsonl")
        self.assertTrue(calls)
        for call in calls:
            self.assertEqual(call["engine"], engine, call)
            self.assertEqual(call["target"], name, call)
            selector = "--context" if engine == "docker" else "--connection"
            self.assertEqual(call["raw_argv"][:2], [selector, name], call)
        return calls


class ProductionHelperTests(RuntimeFixture):
    """Run the actual helper subprocesses with only the external tools faked."""

    def prepare(self):
        root, project, env = super().prepare()
        engine = os.environ.get("TEST_CONTAINER_ENGINE", "podman")
        name = "colima" if engine == "docker" else "podman-machine-default"
        self.save_runtime(project, engine, name)
        env["TEST_PRODUCTION_HELPERS"] = "1"
        return root, project, env

    def test_startup_checks_image_defaults_and_service_overrides(self):
        root, project, env = self.prepare()
        env["FAKE_GLUETUN_ENV"] = json.dumps(
            {"VPN_PORT_FORWARDING": "on", "PORT_FORWARD_ONLY": "on"}
        )
        result = self.run_script(project, env, "start-stack.sh")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("passed the live connection check", result.stdout)
        self.assertFalse((root / "down").exists())
        self.assertIn("Gluetun refused", result.stdout)

    def test_emergency_stays_on_original_endpoint_after_name_change(self):
        for replacement in ("unix:///tmp/replaced.sock", "tcp://changed.invalid:1234"):
            with self.subTest(replacement=replacement):
                root, project, env = self.prepare()
                record = json.loads((project / ".runtime.json").read_text())
                env.update(
                    FAKE_VPN_IP="198.51.100.10",
                    FAKE_METADATA_FAILS_AFTER_ECHO=str(root / "changed"),
                    FAKE_ENDPOINT_AFTER_ECHO=replacement,
                )
                result = self.run_script(project, env, "check-connection.sh")
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertIn("Compose removal did not complete", result.stderr)
                calls = read_json_lines(root / "engine.jsonl")
                emergency = [c for c in calls if c["argv"][0] in ("stop", "ps")]
                operations = [c["argv"][0] for c in emergency]
                self.assertEqual(operations, ["stop", "ps", "ps"])
                for call in emergency:
                    self.assertEqual(call["target"], record["endpoint"])
                    if record["engine"] == "podman":
                        self.assertIn("--identity", call["raw_argv"])
                self.assertFalse(any("down" in c["argv"] for c in calls))

    def test_failed_vm_probe_cleans_up_only_on_original_endpoint(self):
        root, project, env = self.prepare()
        env.update(
            FAKE_ENGINE_IPV4_EXIT="1",
            FAKE_METADATA_FAILS_AFTER_VM=str(root / "changed"),
        )
        result = self.run_script(project, env, "check-connection.sh")
        self.assertEqual(result.returncode, 2, result.stderr)
        calls = read_json_lines(root / "engine.jsonl")
        record = json.loads((project / ".runtime.json").read_text())
        cleanup = [c for c in calls if c["argv"] == ["rm", "-f", "vm-probe-cid"]]
        self.assertEqual([c["target"] for c in cleanup], [record["endpoint"]])

    def test_podman_without_an_identity_never_retries_an_unverified_name(self):
        root, project, env = self.prepare()
        self.save_runtime(project, "podman", "podman-machine-default")
        record = json.loads((project / ".runtime.json").read_text())
        env.update(
            FAKE_CONNECTIONS=json.dumps(
                [{"Name": record["name"], "URI": record["endpoint"]}]
            ),
            FAKE_VPN_IP="198.51.100.10",
            FAKE_METADATA_FAILS_AFTER_ECHO=str(root / "unavailable"),
        )
        result = self.run_script(project, env, "check-connection.sh")
        self.assertEqual(result.returncode, 4, result.stderr)
        calls = read_json_lines(root / "engine.jsonl")
        self.assertFalse(any(c["argv"][0] == "stop" for c in calls))

    def test_unresponsive_stop_reports_incomplete_leak_shutdown(self):
        root, project, env = self.prepare()
        env.update(FAKE_VPN_IP="198.51.100.10", FAKE_STOP_STALL="1")
        # Each fake stop sleeps 60s. The enclosing test has a 40s deadline.
        result = self.run_script(project, env, "check-connection.sh")
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertIn("could not stop every container", result.stderr)
        self.assertFalse((root / "down").exists())


class RuntimeTests(RuntimeFixture):
    def test_saved_docker_context_routes_checker_and_direct_engine_calls(self):
        root, project, env = self.prepare()
        self.save_runtime(project)
        result = self.run_script(project, env, "check-connection.sh")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.assert_routed(root)
        self.assertTrue(any(c["argv"][0] == "exec" for c in calls))
        self.assertIn("Docker DNS forwarding stays inside", result.stdout)

    def test_docker_checker_rejects_unsafe_dns_before_health_and_network_probes(self):
        for dns in ("", "192.168.5.1", "127.0.0.1", "1.1.1.1\n8.8.8.8"):
            with self.subTest(dns=dns):
                root, project, env = self.prepare()
                self.save_runtime(project)
                state = root / "state.json"
                state.write_text(json.dumps({"gluetun-id": {"health": "unhealthy"}}))
                env.update(FAKE_DOCKER_DNS=dns, FAKE_INSPECT_STATE_FILE=str(state))
                result = self.run_script(project, env, "check-connection.sh")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("Docker DNS must use only", result.stderr)
                calls = self.assert_routed(root)
                self.assertFalse(any(c["argv"][0] == "exec" for c in calls))
                self.assertFalse(
                    any(".State.Health.Status" in " ".join(c["argv"]) for c in calls)
                )

    def test_docker_checker_reports_unreadable_dns_as_unknown(self):
        root, project, env = self.prepare()
        self.save_runtime(project)
        env["FAKE_DNS_INSPECT_EXIT"] = "125"
        result = self.run_script(project, env, "check-connection.sh")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("could not inspect Docker's DNS", result.stderr)
        calls = self.assert_routed(root)
        self.assertFalse(any(c["argv"][0] in ("stop", "exec") for c in calls))

    def test_podman_checker_enforces_explicit_dns_and_search_policy(self):
        for controls in (
            {"FAKE_DOCKER_DNS": ""},
            {"FAKE_DOCKER_DNS": "10.89.0.1"},
            {"FAKE_DNS_SEARCH": ""},
            {"FAKE_DNS_SEARCH": "dns.podman"},
        ):
            with self.subTest(**controls):
                root, project, env = self.prepare()
                self.save_runtime(
                    project, engine="podman", name="podman-machine-default"
                )
                env.update(controls)
                result = self.run_script(project, env, "check-connection.sh")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("Podman DNS must use only", result.stderr)
                calls = self.assert_routed(
                    root, engine="podman", name="podman-machine-default"
                )
                self.assertFalse(any(c["argv"][0] == "exec" for c in calls))

        _root2, project2, env2 = self.prepare()
        self.save_runtime(project2, engine="podman", name="podman-machine-default")
        env2["FAKE_DNS_INSPECT_EXIT"] = "125"
        unreadable = self.run_script(project2, env2, "check-connection.sh")
        self.assertEqual(unreadable.returncode, 2, unreadable.stderr)
        self.assertIn("could not inspect Podman's DNS", unreadable.stderr)

    def test_saved_docker_context_routes_teardown(self):
        root, project, env = self.prepare()
        self.save_runtime(project)
        result = self.run_script(project, env, "stop-stack.sh", "--timeout", "0")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.assert_routed(root)
        self.assertEqual(
            [c["argv"][-1] for c in calls if c["argv"][0] == "stop"],
            ["sync-id", "qbt-id", "gluetun-id"],
        )

    def test_a_lost_record_can_stop_an_explicit_docker_target(self):
        root, project, env = self.prepare()
        result = self.run_script(
            project,
            env,
            "stop-stack.sh",
            "--timeout",
            "0",
            "--runtime",
            "docker",
            "--context",
            "colima",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("no saved runtime record", result.stderr)
        calls = self.assert_routed(root)
        self.assertEqual(
            [c["argv"][-1] for c in calls if c["argv"][0] == "stop"],
            ["sync-id", "qbt-id", "gluetun-id"],
        )
        # A stop never records a selection; the next start still chooses.
        self.assertFalse((project / ".runtime.json").exists())

    def test_an_explicit_stop_target_cannot_override_the_saved_record(self):
        root, project, env = self.prepare()
        record = self.save_runtime(project)
        before = record.read_bytes()
        for args in (
            ("--runtime", "docker", "--context", "desktop-linux"),
            ("--runtime", "podman"),
            ("--context", "colima"),
        ):
            with self.subTest(args=args):
                result = self.run_script(project, env, "stop-stack.sh", *args)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(read_json_lines(root / "engine.jsonl"), [])
        self.assertEqual(record.read_bytes(), before)
        # Naming the saved target itself is simply the normal stop.
        result = self.run_script(
            project, env, "stop-stack.sh", "--runtime", "docker", "--context", "colima"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("no saved runtime record", result.stderr)
        self.assert_routed(root)

    def test_saved_docker_context_routes_monitor(self):
        root, project, env = self.prepare()
        self.save_runtime(project)
        write_executable(project / "check-connection.sh", "#!/bin/sh\nexit 0\n")
        result = self.run_script(project, env, "monitor-stack.sh")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.assert_routed(root)
        self.assertTrue(any(c["argv"][0] == "inspect" for c in calls))

    def test_startup_reuses_saved_docker_context(self):
        root, project, env = self.prepare()
        self.save_runtime(project)
        write_executable(project / "check-connection.sh", "#!/bin/sh\nexit 0\n")
        result = self.run_script(project, env, "start-stack.sh")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.assert_routed(root)
        self.assertTrue(any("up" in c["argv"] for c in calls))

    def test_lifecycle_entry_points_work_from_parent_directory(self):
        for engine, name in (
            ("podman", "podman-machine-default"),
            ("docker", "colima"),
        ):
            for script, arguments, operation in (
                ("start-stack.sh", [], "up"),
                ("stop-stack.sh", ["--timeout", "0"], "stop"),
                ("stack-compose.sh", ["up", "-d"], "up"),
            ):
                with self.subTest(engine=engine, script=script):
                    root, project, env = self.prepare()
                    self.save_runtime(project, engine, name)
                    write_executable(
                        project / "check-connection.sh", "#!/bin/sh\nexit 0\n"
                    )
                    result = subprocess.run(
                        [f"./{project.name}/{script}", *arguments],
                        cwd=project.parent,
                        env=env,
                        capture_output=True,
                        text=True,
                        check=False,
                        timeout=40,
                    )
                    self.assertEqual(
                        result.returncode, 0, result.stdout + result.stderr
                    )
                    calls = self.assert_routed(root, engine, name)
                    self.assertTrue(any(operation in c["argv"] for c in calls))
                    self.assertTrue((project / ".monitor/lifecycle.guard").is_file())

    def test_ambient_and_dotenv_routing_cannot_redirect_saved_context(self):
        root, project, env = self.prepare()
        self.save_runtime(project)
        poisoned = {
            "DOCKER_HOST": "tcp://attacker.invalid:2375",
            "DOCKER_CONTEXT": "attacker",
            "DOCKER_TLS_VERIFY": "1",
            "DOCKER_CERT_PATH": "/attacker/certs",
            "CONTAINER_HOST": "ssh://attacker.invalid/root",
            "CONTAINER_CONNECTION": "attacker",
            "CONTAINER_SSHKEY": "/attacker/key",
        }
        env.update(poisoned)
        with (project / ".env").open("a") as handle:
            handle.writelines(f"{key}={value}\n" for key, value in poisoned.items())
        result = self.run_script(project, env, "stack-compose.sh", "config", "--quiet")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for call in self.assert_routed(root):
            for key in poisoned:
                value = call["routing_env"][key]
                expected = {
                    "DOCKER_HOST": "unix:///tmp/colima.sock",
                    "DOCKER_CONTEXT": "colima",
                }.get(key)
                if expected is not None and call["argv"][0] == "compose":
                    self.assertEqual(value, expected, (key, call))
                else:
                    self.assertIn(value, (None, ""), (key, call))

    def test_changed_or_missing_context_fails_before_container_operations(self):
        for contexts in ({}, {"colima": "unix:///tmp/replacement.sock"}):
            with self.subTest(contexts=contexts):
                root, project, env = self.prepare()
                self.save_runtime(project)
                env["FAKE_DOCKER_CONTEXTS"] = json.dumps(contexts)
                result = self.run_script(project, env, "stop-stack.sh")
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(read_json_lines(root / "engine.jsonl"), [])

    def test_unsafe_runtime_record_is_rejected_without_following_symlink(self):
        root, project, env = self.prepare()
        target = root / "operator-state"
        target.write_text(
            '{"engine":"docker","name":"colima","endpoint":"unix:///tmp/colima.sock"}\n'
        )
        target.chmod(0o600)
        (project / ".runtime.json").symlink_to(target)
        before = target.read_bytes()
        result = self.run_script(project, env, "stack-compose.sh", "config", "--quiet")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(read_json_lines(root / "engine.jsonl"), [])

    def test_unknown_engine_is_rejected_before_engine_commands(self):
        root, project, env = self.prepare()
        result = self.run_script(project, env, "start-stack.sh", "--runtime", "unknown")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(read_json_lines(root / "engine.jsonl"), [])
        self.assertFalse((project / ".runtime.json").exists())

    def test_first_docker_start_does_not_require_a_podman_connection(self):
        root, project, env = self.prepare()
        env["FAKE_CONNECTIONS"] = "[]"
        write_executable(project / "check-connection.sh", "#!/bin/sh\nexit 0\n")
        result = self.run_script(
            project, env, "start-stack.sh", "--runtime", "docker", "--context", "colima"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_routed(root)
        self.assertEqual(
            json.loads((project / ".runtime.json").read_text()),
            {
                "engine": "docker",
                "name": "colima",
                "endpoint": "unix:///tmp/colima.sock",
            },
        )
        self.assertEqual((project / ".runtime.json").stat().st_mode & 0o777, 0o600)

    def test_docker_preflight_refuses_non_linux_containers(self):
        root, project, env = self.prepare()
        env.update(CHECK_ONLY="1", FAKE_INFO_OS="windows", FAKE_CONNECTIONS="[]")
        result = self.run_script(
            project, env, "start-stack.sh", "--runtime", "docker", "--context", "colima"
        )
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.assert_routed(root)
        self.assertFalse(any("up" in c["argv"] for c in calls))
        self.assertFalse((project / ".runtime.json").exists())

    def test_old_docker_server_is_rejected_for_start_but_can_be_stopped(self):
        root, project, env = self.prepare()
        self.save_runtime(project)
        env.update(CHECK_ONLY="1", FAKE_SERVER_VERSION="27.5.1")
        startup = self.run_script(project, env, "start-stack.sh")
        self.assertEqual(startup.returncode, 1, startup.stderr)
        self.assertIn("Docker Engine 28.0.0 or newer", startup.stderr)
        checker = self.run_script(project, env, "check-connection.sh")
        self.assertEqual(checker.returncode, 1, checker.stderr)
        self.assertIn("loopback-only publication", checker.stderr)
        calls = self.assert_routed(root)
        self.assertFalse(any(c["argv"][0] == "compose" for c in calls))
        stopped = self.run_script(project, env, "stop-stack.sh", "--timeout", "0")
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)

    def test_python_podman_compose_provider_is_rejected_before_rendering(self):
        root, project, env = self.prepare()
        env.update(
            CHECK_ONLY="1",
            FAKE_PODMAN_COMPOSE_VERSION_OUTPUT="podman-compose version 1.5.0",
        )
        result = self.run_script(project, env, "start-stack.sh")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("PODMAN_COMPOSE_PROVIDER", result.stderr)
        calls = self.assert_routed(root, "podman", "podman-machine-default")
        self.assertFalse(any(c["argv"][0] == "compose" for c in calls))

    def test_podman_preflight_still_refuses_rootful_connections(self):
        root, project, env = self.prepare()
        env.update(CHECK_ONLY="1", FAKE_INFO_ROOTLESS="false")
        result = self.run_script(project, env, "start-stack.sh")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.assert_routed(root, "podman", "podman-machine-default")
        self.assertFalse(any("up" in c["argv"] for c in calls))
        self.assertFalse((project / ".runtime.json").exists())

    def test_check_only_does_not_persist_runtime_selection(self):
        root, project, env = self.prepare()
        env.update(CHECK_ONLY="1", FAKE_CONNECTIONS="[]")
        result = self.run_script(
            project, env, "start-stack.sh", "--runtime", "docker", "--context", "colima"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((project / ".runtime.json").exists())
        self.assertFalse(any("up" in c["argv"] for c in self.assert_routed(root)))

    def test_runtime_switch_refuses_stopped_containers(self):
        root, project, env = self.prepare()
        saved = self.save_runtime(project, "podman", "podman-machine-default")
        before = saved.read_bytes()
        env.update(
            FAKE_PROJECT_CONTAINERS="stopped-container",
            FAKE_PROJECT_CONTAINERS_STOPPED="1",
        )
        result = self.run_script(
            project, env, "start-stack.sh", "--runtime", "docker", "--context", "colima"
        )
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(saved.read_bytes(), before)
        self.assertFalse(
            any("up" in c["argv"] for c in read_json_lines(root / "engine.jsonl"))
        )

    def test_runtime_switch_refuses_changed_podman_socket_forwarding(self):
        root, project, env = self.prepare()
        saved = self.save_runtime(project, "podman", "podman-machine-default")
        record = json.loads(saved.read_text())
        record["endpoint"] = "unix:///tmp/podman-machine-default.sock"
        saved.write_text(json.dumps(record) + "\n")
        before = saved.read_bytes()
        # Forwarding now exposes an empty rootful store at the same socket;
        # stopped project containers in the old rootless store are invisible.
        env.update(
            FAKE_CONNECTIONS=json.dumps(
                [{"Name": record["name"], "URI": record["endpoint"]}]
            ),
            FAKE_INFO_ROOTLESS="false",
            FAKE_PROJECT_CONTAINERS="",
        )
        write_executable(project / "check-connection.sh", "#!/bin/sh\nexit 0\n")
        result = self.run_script(
            project, env, "start-stack.sh", "--runtime", "docker", "--context", "colima"
        )
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("selected Podman connection is rootful", result.stderr)
        self.assertEqual(saved.read_bytes(), before)
        calls = self.assert_routed(root, "podman", record["name"])
        self.assertEqual([c["argv"][0] for c in calls], ["info"])

    def test_runtime_switch_from_empty_rootless_engine_saves_new_selection(self):
        root, project, env = self.prepare()
        saved = self.save_runtime(project, "podman", "podman-machine-default")
        write_executable(project / "check-connection.sh", "#!/bin/sh\nexit 0\n")
        result = self.run_script(
            project, env, "start-stack.sh", "--runtime", "docker", "--context", "colima"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            json.loads(saved.read_text()),
            {"engine": "docker", "name": "colima", "endpoint": "unix:///tmp/colima.sock"},
        )
        calls = read_json_lines(root / "engine.jsonl")
        previous_calls = [c for c in calls if c["engine"] == "podman"]
        self.assertEqual([c["argv"][0] for c in previous_calls], ["info", "ps", "ps"])
        for call in previous_calls:
            self.assertEqual(call["target"], "podman-machine-default")
        creation = next(c for c in calls if "up" in c["argv"])
        self.assertEqual((creation["engine"], creation["target"]), ("docker", "colima"))

    def test_runtime_switch_refuses_an_active_monitor(self):
        root, project, env = self.prepare()
        saved = self.save_runtime(project, "podman", "podman-machine-default")
        before = saved.read_bytes()
        # Keep the monitor script in the process arguments for the shared
        # identity guard, without running its container observer.
        write_executable(
            project / "monitor-stack.sh",
            "#!/bin/sh\nsleep 300 &\nsleeper=$!\n"
            'trap \'kill "$sleeper"; wait "$sleeper"; exit 0\' TERM\n'
            'wait "$sleeper"\n',
        )
        process = subprocess.Popen([str(project / "monitor-stack.sh")], cwd=project)
        self.addCleanup(process.wait)
        self.addCleanup(process.terminate)
        subprocess.run(
            [
                "/bin/sh",
                "-c",
                f'. ./lib/monitor-lock.sh; mkdir -p "$monitor_lock_dir"; '
                f"monitor_lock_record {process.pid}",
            ],
            cwd=project,
            check=True,
            capture_output=True,
        )
        result = self.run_script(
            project, env, "start-stack.sh", "--runtime", "docker", "--context", "colima"
        )
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(saved.read_bytes(), before)
        self.assertIsNone(process.poll(), "switch refusal signalled the old monitor")
        self.assertFalse(
            any("up" in c["argv"] for c in read_json_lines(root / "engine.jsonl"))
        )

    def test_runtime_switch_refuses_unreachable_old_engine(self):
        root, project, env = self.prepare()
        saved = self.save_runtime(project, "podman", "podman-machine-default")
        before = saved.read_bytes()
        env["FAKE_RUNTIME_UNREACHABLE"] = "podman"
        result = self.run_script(
            project, env, "start-stack.sh", "--runtime", "docker", "--context", "colima"
        )
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(saved.read_bytes(), before)
        self.assertFalse(
            any("up" in c["argv"] for c in read_json_lines(root / "engine.jsonl"))
        )

    def test_failed_docker_start_rolls_back_through_saved_context(self):
        root, project, env = self.prepare()
        env["FAKE_CONNECTIONS"] = "[]"
        write_executable(project / "check-connection.sh", "#!/bin/sh\nexit 3\n")
        result = self.run_script(
            project, env, "start-stack.sh", "--runtime", "docker", "--context", "colima"
        )
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.assert_routed(root)
        self.assertTrue(any("up" in c["argv"] for c in calls))
        self.assertTrue(any("down" in c["argv"] for c in calls))

    def test_broken_env_still_tears_down_docker_by_project_labels(self):
        root, project, env = self.prepare()
        self.save_runtime(project)
        (project / ".env").unlink()
        (project / "compose.yaml").unlink()
        env["FAKE_COMPOSE_PS_EXIT"] = "1"
        env["FAKE_LABELLED_SERVICES"] = "gluetun qbittorrent trackers-sync"
        result = self.run_script(project, env, "stop-stack.sh", "--timeout", "0")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.assert_routed(root)
        self.assertEqual(
            sorted(c["argv"][-1] for c in calls if c["argv"][0] == "rm"),
            ["gluetun-id", "qbt-id", "sync-id"],
        )

    def test_modern_standalone_compose_is_pinned_when_plugin_is_missing(self):
        root, project, env = self.prepare()
        self.save_runtime(project)
        env["FAKE_COMPOSE_PLUGIN_MISSING"] = "1"
        result = self.run_script(project, env, "stack-compose.sh", "config", "--quiet")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = read_json_lines(root / "engine.jsonl")
        call = next(c for c in calls if "config" in c["argv"])
        self.assertEqual(call["engine"], "docker-compose")
        self.assertEqual(call["target"], "colima")
        self.assertEqual(call["routing_env"]["DOCKER_CONTEXT"], "colima")
        self.assertEqual(call["routing_env"]["DOCKER_HOST"], "unix:///tmp/colima.sock")
        self.assertIn(call["routing_env"]["DOCKER_TLS_VERIFY"], (None, ""))
        self.assertIn(call["routing_env"]["DOCKER_CERT_PATH"], (None, ""))

    def test_podman_compose_provider_children_inherit_selected_connection(self):
        root, project, env = self.prepare()
        self.save_runtime(project, "podman", "selected-rootless")
        env.update(
            CONTAINER_CONNECTION="ambient-unrelated",
            FAKE_GLOBAL_CONNECTION="unrelated-default",
            FAKE_PODMAN_COMPOSE_CHILD="1",
            FAKE_CONNECTIONS=json.dumps(
                [
                    {
                        "Name": "selected-rootless",
                        "Default": False,
                        "URI": "ssh://user@127.0.0.1:5555/run/user/501/podman/podman.sock",
                    },
                    {
                        "Name": "unrelated-default",
                        "Default": True,
                        "URI": "ssh://user@127.0.0.1:7777/run/user/501/podman/podman.sock",
                    },
                ]
            ),
            FAKE_MACHINES=json.dumps(
                [
                    {"Name": "selected-machine", "Port": 5555},
                    {"Name": "unrelated-machine", "Port": 7777},
                ]
            ),
        )
        result = self.run_script(project, env, "stack-compose.sh", "config", "--quiet")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = read_json_lines(root / "engine.jsonl")
        compose = next(c for c in calls if c["argv"][0] == "compose")
        child = next(c for c in calls if c["raw_argv"][0] == "info")
        self.assertEqual(compose["target"], "selected-rootless")
        self.assertEqual(
            compose["routing_env"]["CONTAINER_CONNECTION"], "selected-rootless"
        )
        self.assertEqual(child["target"], "selected-rootless")
        self.assertEqual(
            child["routing_env"]["CONTAINER_CONNECTION"], "selected-rootless"
        )
        metadata = read_json_lines(root / "metadata.jsonl")
        inspect = next(c for c in metadata if c["argv"][:2] == ["machine", "inspect"])
        self.assertIn("selected-machine", inspect["argv"])
        self.assertNotIn("unrelated-machine", inspect["argv"])

    def test_podman_compose_rejects_rootful_vm_socket_before_compose_calls(self):
        root, project, env = self.prepare()
        self.save_runtime(project, "podman", "podman-machine-default")
        env.update(
            CHECK_ONLY="1", FAKE_MACHINE_ROOTFUL="true", FAKE_INFO_ROOTLESS="true"
        )
        result = self.run_script(project, env, "start-stack.sh")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = read_json_lines(root / "engine.jsonl")
        self.assertTrue(any(c["argv"][0] == "info" for c in calls))
        self.assertFalse(any(c["argv"][0] == "compose" for c in calls))

    def test_podman_compose_rejects_missing_or_unreadable_machine_metadata(self):
        for controls in (
            {"FAKE_MACHINES": "[]"},
            {"FAKE_MACHINES": "malformed"},
            {"FAKE_MACHINE_LIST_EXIT": "125"},
        ):
            with self.subTest(controls=controls):
                root, project, env = self.prepare()
                self.save_runtime(project, "podman", "podman-machine-default")
                env.update(controls)
                result = self.run_script(
                    project, env, "stack-compose.sh", "config", "--quiet"
                )
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(
                    any(
                        c["argv"][0] == "compose"
                        for c in read_json_lines(root / "engine.jsonl")
                    )
                )

    def test_rootless_label_teardown_remains_available_with_rootful_vm_socket(self):
        root, project, env = self.prepare()
        self.save_runtime(project, "podman", "podman-machine-default")
        env.update(
            FAKE_MACHINE_ROOTFUL="true",
            FAKE_INFO_ROOTLESS="true",
            FAKE_LABELLED_SERVICES="gluetun qbittorrent trackers-sync",
        )
        result = self.run_script(project, env, "stop-stack.sh", "--timeout", "0")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.assert_routed(root, "podman", "podman-machine-default")
        self.assertFalse(any(c["argv"][0] == "compose" for c in calls))
        self.assertEqual(
            sorted(c["argv"][-1] for c in calls if c["argv"][0] == "rm"),
            ["gluetun-id", "qbt-id", "sync-id"],
        )

    def test_legacy_standalone_compose_is_rejected_before_lifecycle_calls(self):
        root, project, env = self.prepare()
        self.save_runtime(project)
        env.update(FAKE_COMPOSE_PLUGIN_MISSING="1", FAKE_STANDALONE_VERSION="1.29.2")
        result = self.run_script(project, env, "stack-compose.sh", "config", "--quiet")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(
            any("config" in c["argv"] for c in read_json_lines(root / "engine.jsonl"))
        )

    def test_uninitialized_compose_provider_env_cannot_bypass_podman_guard(self):
        _root, project, env = self.prepare()
        self.save_runtime(project, "podman", "podman-machine-default")
        env.update(
            CHECK_ONLY="1",
            FAKE_MACHINE_ROOTFUL="true",
            stack_compose_provider="podman",
        )
        result = self.run_script(project, env, "start-stack.sh")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("rootless socket", result.stderr)

    def test_outdated_docker_compose_plugin_falls_back_to_modern_standalone(self):
        root, project, env = self.prepare()
        self.save_runtime(project, "docker", "colima")
        env.update(FAKE_COMPOSE_VERSION="1.29.2", FAKE_STANDALONE_VERSION="2.30.0")
        result = self.run_script(project, env, "stack-compose.sh", "config", "--quiet")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = read_json_lines(root / "engine.jsonl")
        cfg = next(c for c in calls if "config" in c["argv"])
        self.assertEqual(cfg["engine"], "docker-compose")

    def test_stack_runtime_target_mismatch_and_podman_explicit_stop(self):
        _root, project, env = self.prepare()
        self.save_runtime(project, "docker", "colima")
        env["STACK_RUNTIME_PROJECT"] = str(project)
        env["STACK_RUNTIME_TARGET"] = json.dumps(
            {"engine": "podman", "name": "other", "endpoint": "unix:///tmp/other.sock"}
        )
        res = self.run_script(project, env, "stack-compose.sh", "config", "--quiet")
        self.assertNotEqual(res.returncode, 0)

        # Lost record with explicit --runtime podman stops Podman target.
        root2, project2, env2 = self.prepare()
        res_stop = self.run_script(
            project2, env2, "stop-stack.sh", "--timeout", "0", "--runtime", "podman"
        )
        self.assertEqual(res_stop.returncode, 0, res_stop.stdout + res_stop.stderr)
        self.assert_routed(root2, "podman", "podman-machine-default")

    def test_occupied_legacy_podman_blocks_docker_switch(self):
        _root, project, env = self.prepare()
        env.update(
            FAKE_PROJECT_CONTAINERS="legacy-container",
            FAKE_PROJECT_CONTAINERS_STOPPED="1",
        )
        res = self.run_script(
            project, env, "start-stack.sh", "--runtime", "docker", "--context", "colima"
        )
        self.assertNotEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse((project / ".runtime.json").exists())

    def test_compose_no_trunc_tracks_version_and_metadata_is_bounded(self):
        # M1: Compose 2.22 omits --no-trunc while 2.23+ includes it.

        self.assertFalse(RUNTIME.compose_supports_no_trunc("2.22.5"))
        self.assertTrue(RUNTIME.compose_supports_no_trunc("2.23.0"))

        root, project, env = self.prepare()
        self.save_runtime(project, "docker", "colima")
        env.update(
            FAKE_COMPOSE_VERSION="2.22.5",
            FAKE_COMPOSE_PS_REJECT_NO_TRUNC="1",
        )
        res = self.run_script(project, env, "check-connection.sh")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        ps_calls = [
            c["argv"]
            for c in read_json_lines(root / "engine.jsonl")
            if c["argv"][0] == "compose" and "ps" in c["argv"]
        ]
        self.assertTrue(ps_calls)
        self.assertTrue(all("--no-trunc" not in c for c in ps_calls), ps_calls)

        # M5: Oversized metadata output fails via bounded-output instead of
        # buffering unboundedly.
        _root2, project2, env2 = self.prepare()
        self.save_runtime(project2, "docker", "colima")
        env2["FAKE_METADATA_OVERSIZED"] = "1"
        res_meta = self.run_script(
            project2, env2, "stack-compose.sh", "config", "--quiet"
        )
        self.assertNotEqual(res_meta.returncode, 0)
        self.assertIn("exceeds", res_meta.stderr)

    def test_stack_compose_exits_2_on_endpoint_mismatch(self):
        root, project, env = self.prepare()
        self.save_runtime(project, "docker", "colima")
        env["FAKE_DOCKER_CONTEXTS"] = json.dumps(
            {"colima": "unix:///tmp/different.sock"}
        )
        result = self.run_script(project, env, "stack-compose.sh", "config", "--quiet")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("now points to another endpoint", result.stderr)
        self.assertEqual(read_json_lines(root / "engine.jsonl"), [])


class AutoStartVMTests(RuntimeFixture):
    def _install_fake_colima(
        self, fake_bin: Path, marker: Path, log_path: Path
    ) -> None:
        write_executable(
            fake_bin / "colima",
            f"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
log = Path({str(log_path)!r})
with log.open("a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
if args == ["list", "--json"]:
    raw = os.environ.get("FAKE_COLIMA_PROFILES")
    if raw is not None:
        print(raw)
    else:
        print(json.dumps({{
            "name": "default", "status": "Stopped", "runtime": "docker"
        }}))
    raise SystemExit(0)
if args and args[0] == "start":
    if os.environ.get("FAKE_COLIMA_START_EXIT"):
        raise SystemExit(int(os.environ["FAKE_COLIMA_START_EXIT"]))
    if not os.environ.get("FAKE_VM_NEVER_READY"):
        Path({str(marker)!r}).write_text("started\\n")
    raise SystemExit(0)
raise SystemExit(1)
""",
        )

    def _install_fake_open(self, fake_bin: Path, marker: Path, log_path: Path) -> None:
        write_executable(
            fake_bin / "open",
            f"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
log = Path({str(log_path)!r})
with log.open("a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ.get("FAKE_OPEN_EXIT"):
    raise SystemExit(int(os.environ["FAKE_OPEN_EXIT"]))
if not os.environ.get("FAKE_VM_NEVER_READY"):
    Path({str(marker)!r}).write_text("started\\n")
raise SystemExit(0)
""",
        )

    def test_colima_auto_start_default_and_named_profile(self) -> None:
        for ctx, expected_start in (
            ("colima", ["start", "--activate=false"]),
            ("colima-work", ["start", "--profile", "work", "--activate=false"]),
        ):
            with self.subTest(context=ctx):
                root, project, env = self.prepare()
                self.save_runtime(project, "docker", ctx)
                marker = root / "vm-started"
                wake_log = root / "colima.jsonl"
                self._install_fake_colima(root / "bin", marker, wake_log)
                profile_name = "default" if ctx == "colima" else "work"
                env.update(
                    AUTO_START_VM="1",
                    VM_START_TIMEOUT_SECONDS="10",
                    FAKE_GLUETUN_ENV=json.dumps(
                        {"VPN_PORT_FORWARDING": "on", "PORT_FORWARD_ONLY": "on"}
                    ),
                    FAKE_DOCKER_CONTEXTS=json.dumps({ctx: f"unix:///tmp/{ctx}.sock"}),
                    FAKE_COLIMA_PROFILES=json.dumps(
                        {
                            "name": profile_name,
                            "status": "Stopped",
                            "runtime": "docker",
                        }
                    ),
                    FAKE_VM_STARTED_MARKER=str(marker),
                )
                res = self.run_script(project, env, "start-stack.sh")
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn(f"PASS: woke docker runtime VM ({ctx})", res.stdout)
                calls = read_json_lines(wake_log)
                self.assertEqual(calls, [["list", "--json"], expected_start])

    def test_colima_refuses_missing_or_non_docker_profile(self) -> None:
        for label, profiles in (
            ("missing", ""),
            (
                "containerd",
                json.dumps(
                    {"name": "default", "status": "Stopped", "runtime": "containerd"}
                ),
            ),
        ):
            with self.subTest(case=label):
                root, project, env = self.prepare()
                self.save_runtime(project, "docker", "colima")
                marker = root / "vm-started"
                wake_log = root / "colima.jsonl"
                self._install_fake_colima(root / "bin", marker, wake_log)
                env.update(
                    AUTO_START_VM="1",
                    VM_START_TIMEOUT_SECONDS="10",
                    FAKE_COLIMA_PROFILES=profiles,
                    FAKE_VM_STARTED_MARKER=str(marker),
                )
                res = self.run_script(project, env, "start-stack.sh")
                self.assertNotEqual(res.returncode, 0)
                calls = read_json_lines(wake_log)
                self.assertEqual(calls, [["list", "--json"]])

    def test_docker_desktop_auto_start_launches_app_in_background(self) -> None:
        root, project, env = self.prepare()
        self.save_runtime(project, "docker", "desktop-linux")
        marker = root / "vm-started"
        open_log = root / "open.jsonl"
        self._install_fake_open(root / "bin", marker, open_log)
        env.update(
            AUTO_START_VM="1",
            VM_START_TIMEOUT_SECONDS="10",
            FAKE_GLUETUN_ENV=json.dumps(
                {"VPN_PORT_FORWARDING": "on", "PORT_FORWARD_ONLY": "on"}
            ),
            FAKE_VM_STARTED_MARKER=str(marker),
        )
        res = self.run_script(project, env, "start-stack.sh")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("PASS: woke docker runtime VM (desktop-linux)", res.stdout)
        self.assertEqual(
            read_json_lines(open_log),
            [["-g", "-a", "/Applications/Docker.app"]],
        )

    def test_podman_auto_start_verifies_rootless_before_and_after(self) -> None:
        root, project, env = self.prepare()
        self.save_runtime(project, "podman", "podman-machine-default")
        marker = root / "vm-started"
        env.update(
            AUTO_START_VM="1",
            VM_START_TIMEOUT_SECONDS="10",
            FAKE_GLUETUN_ENV=json.dumps(
                {"VPN_PORT_FORWARDING": "on", "PORT_FORWARD_ONLY": "on"}
            ),
            FAKE_VM_STARTED_MARKER=str(marker),
            FAKE_MACHINE_ROOTFUL="false",
        )
        res = self.run_script(project, env, "start-stack.sh")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn(
            "PASS: woke podman runtime VM (podman-machine-default)", res.stdout
        )
        meta = read_json_lines(root / "metadata.jsonl")
        start_idx = next(
            i for i, c in enumerate(meta) if c["argv"][:2] == ["machine", "start"]
        )
        inspect_before = any(
            c["argv"][:2] == ["machine", "inspect"] for c in meta[:start_idx]
        )
        self.assertTrue(inspect_before, meta)
        self.assertEqual(
            meta[start_idx]["argv"],
            ["machine", "start", "podman-machine-default"],
        )

    def test_auto_start_disabled_by_default_and_during_check_only(self) -> None:
        for extra in ({}, {"CHECK_ONLY": "1", "AUTO_START_VM": "1"}):
            with self.subTest(extra=extra):
                root, project, env = self.prepare()
                self.save_runtime(project, "docker", "colima")
                marker = root / "vm-started"
                wake_log = root / "colima.jsonl"
                self._install_fake_colima(root / "bin", marker, wake_log)
                env.update(FAKE_VM_STARTED_MARKER=str(marker), **extra)
                res = self.run_script(project, env, "start-stack.sh")
                self.assertNotEqual(res.returncode, 0)
                self.assertFalse(wake_log.exists())

    def test_podman_refuses_rootful_or_ambiguous_machine_before_start(self) -> None:
        cases = [
            ("rootful", {"FAKE_MACHINE_ROOTFUL": "true"}),
            (
                "ambiguous",
                {
                    "FAKE_MACHINES": json.dumps(
                        [
                            {"Name": "m1", "Port": 5555},
                            {"Name": "m2", "Port": 5555},
                        ]
                    )
                },
            ),
            (
                "missing",
                {"FAKE_MACHINES": json.dumps([{"Name": "other", "Port": 6666}])},
            ),
        ]
        for label, overrides in cases:
            with self.subTest(case=label):
                root, project, env = self.prepare()
                self.save_runtime(project, "podman", "podman-machine-default")
                marker = root / "vm-started"
                env.update(
                    AUTO_START_VM="1",
                    VM_START_TIMEOUT_SECONDS="10",
                    FAKE_VM_STARTED_MARKER=str(marker),
                    **overrides,
                )
                res = self.run_script(project, env, "start-stack.sh")
                self.assertNotEqual(res.returncode, 0)
                meta = read_json_lines(root / "metadata.jsonl")
                self.assertFalse(
                    any(c["argv"][:2] == ["machine", "start"] for c in meta), meta
                )

    def test_post_wake_policy_violations_fail_closed(self) -> None:
        # 1. Docker Engine < 28 after wake fails closed.
        root, project, env = self.prepare()
        self.save_runtime(project, "docker", "colima")
        marker = root / "vm-started"
        self._install_fake_colima(root / "bin", marker, root / "colima.jsonl")
        env.update(
            AUTO_START_VM="1",
            VM_START_TIMEOUT_SECONDS="10",
            FAKE_VM_STARTED_MARKER=str(marker),
            FAKE_SERVER_VERSION="27.5.0",
        )
        res = self.run_script(project, env, "start-stack.sh")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Docker Engine 28.0.0", res.stderr)

        # 2. Docker returning non-Linux OS after wake fails closed.
        root2, project2, env2 = self.prepare()
        self.save_runtime(project2, "docker", "colima")
        marker2 = root2 / "vm-started"
        self._install_fake_colima(root2 / "bin", marker2, root2 / "colima.jsonl")
        env2.update(
            AUTO_START_VM="1",
            VM_START_TIMEOUT_SECONDS="10",
            FAKE_VM_STARTED_MARKER=str(marker2),
            FAKE_INFO_AFTER_WAKE_OS="windows",
        )
        res2 = self.run_script(project2, env2, "start-stack.sh")
        self.assertNotEqual(res2.returncode, 0)
        self.assertIn("Docker must run Linux containers", res2.stderr)

        # 3. Podman turning rootful after wake fails closed.
        root3, project3, env3 = self.prepare()
        self.save_runtime(project3, "podman", "podman-machine-default")
        marker3 = root3 / "vm-started"
        env3.update(
            AUTO_START_VM="1",
            VM_START_TIMEOUT_SECONDS="10",
            FAKE_VM_STARTED_MARKER=str(marker3),
            FAKE_MACHINE_ROOTFUL="false",
            FAKE_MACHINE_ROOTFUL_AFTER_WAKE="true",
        )
        res3 = self.run_script(project3, env3, "start-stack.sh")
        self.assertNotEqual(res3.returncode, 0)
        self.assertIn("rootless socket", res3.stderr)

    def test_wake_timeout_and_unsupported_context_fail_closed(self) -> None:
        root, project, env = self.prepare()
        self.save_runtime(project, "docker", "colima")
        marker = root / "vm-started"
        self._install_fake_colima(root / "bin", marker, root / "colima.jsonl")
        env.update(
            AUTO_START_VM="1",
            VM_START_TIMEOUT_SECONDS="1",
            FAKE_VM_STARTED_MARKER=str(marker),
            FAKE_VM_NEVER_READY="1",
        )
        res = self.run_script(project, env, "start-stack.sh")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("timed out", res.stderr)

        root2, project2, env2 = self.prepare()
        self.save_runtime(project2, "docker", "custom-remote-ctx")
        marker2 = root2 / "vm-started"
        env2.update(
            AUTO_START_VM="1",
            VM_START_TIMEOUT_SECONDS="5",
            FAKE_DOCKER_CONTEXTS=json.dumps(
                {"custom-remote-ctx": "unix:///tmp/custom-remote-ctx.sock"}
            ),
            FAKE_VM_STARTED_MARKER=str(marker2),
        )
        res2 = self.run_script(project2, env2, "start-stack.sh")
        self.assertNotEqual(res2.returncode, 0)
        self.assertIn("not supported for docker target custom-remote-ctx", res2.stderr)

    def test_runtime_switch_never_wakes_previous_runtime(self) -> None:
        root, project, env = self.prepare()
        self.save_runtime(project, "podman", "podman-machine-default")
        marker = root / "vm-started"
        env.update(
            AUTO_START_VM="1",
            VM_START_TIMEOUT_SECONDS="10",
            FAKE_VM_STARTED_MARKER=str(marker),
        )
        res = self.run_script(
            project,
            env,
            "start-stack.sh",
            "--runtime",
            "docker",
            "--context",
            "colima",
        )
        self.assertNotEqual(res.returncode, 0)
        meta = read_json_lines(root / "metadata.jsonl")
        self.assertFalse(
            any(c["argv"][:2] == ["machine", "start"] for c in meta), meta
        )

    def test_colima_auto_start_when_stopped_colima_deleted_docker_context(self) -> None:
        # Real `colima stop` removes the Docker context metadata until
        # `colima start` recreates it.
        root, project, env = self.prepare()
        self.save_runtime(project, "docker", "colima")
        marker = root / "vm-started"
        wake_log = root / "colima.jsonl"
        self._install_fake_colima(root / "bin", marker, wake_log)
        env.update(
            AUTO_START_VM="1",
            VM_START_TIMEOUT_SECONDS="10",
            FAKE_GLUETUN_ENV=json.dumps(
                {"VPN_PORT_FORWARDING": "on", "PORT_FORWARD_ONLY": "on"}
            ),
            FAKE_DOCKER_CONTEXTS=json.dumps({"colima": "unix:///tmp/colima.sock"}),
            FAKE_VM_STARTED_MARKER=str(marker),
            FAKE_CONTEXT_ABSENT_UNTIL_MARKER="1",
        )
        res = self.run_script(project, env, "start-stack.sh")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("context is absent; attempting automatic Colima VM", res.stdout)
        self.assertIn("PASS: woke docker runtime VM (colima)", res.stdout)
        self.assertEqual(
            read_json_lines(wake_log),
            [["list", "--json"], ["start", "--activate=false"]],
        )

        # Disabled by default and during CHECK_ONLY=1 when context is absent.
        for extra in ({}, {"CHECK_ONLY": "1", "AUTO_START_VM": "1"}):
            with self.subTest(extra=extra):
                r_root, r_proj, r_env = self.prepare()
                self.save_runtime(r_proj, "docker", "colima")
                r_marker = r_root / "vm-started"
                r_log = r_root / "colima.jsonl"
                self._install_fake_colima(r_root / "bin", r_marker, r_log)
                r_env.update(
                    FAKE_VM_STARTED_MARKER=str(r_marker),
                    FAKE_CONTEXT_ABSENT_UNTIL_MARKER="1",
                    **extra,
                )
                r_res = self.run_script(r_proj, r_env, "start-stack.sh")
                self.assertNotEqual(r_res.returncode, 0)
                self.assertFalse(r_log.exists())

        # Drifted existing colima context refuses immediately without waking.
        d_root, d_proj, d_env = self.prepare()
        self.save_runtime(d_proj, "docker", "colima")
        d_marker = d_root / "vm-started"
        d_log = d_root / "colima.jsonl"
        self._install_fake_colima(d_root / "bin", d_marker, d_log)
        d_env.update(
            AUTO_START_VM="1",
            VM_START_TIMEOUT_SECONDS="10",
            FAKE_DOCKER_CONTEXTS=json.dumps({"colima": "unix:///tmp/other.sock"}),
            FAKE_VM_STARTED_MARKER=str(d_marker),
        )
        d_res = self.run_script(d_proj, d_env, "start-stack.sh")
        self.assertNotEqual(d_res.returncode, 0)
        self.assertFalse(d_log.exists())

    def test_split_state_docker_start_ignores_stopped_unrelated_podman(self) -> None:
        # Fresh split-state GLUETUN_STACK_HOME installs targeting Docker must not
        # fail when an unrelated podman-machine-default exists and is stopped.
        root, code_proj, env = self.prepare()
        state_home = root / "split-state"
        state_home.mkdir(mode=0o700)
        dl_dir = state_home / "downloads"
        dl_dir.mkdir()
        (state_home / ".env").write_text(
            f"DOWNLOADS_PATH={dl_dir}\nTZ=Europe/Berlin\n", encoding="utf-8"
        )
        (state_home / ".env").chmod(0o600)
        shutil.copytree(code_proj / "secrets", state_home / "secrets")
        (state_home / "secrets").chmod(0o700)
        (state_home / "secrets/wireguard_private_key").chmod(0o600)
        env["GLUETUN_STACK_HOME"] = str(state_home)
        env["FAKE_RUNTIME_UNREACHABLE"] = "podman"
        env["CHECK_ONLY"] = "1"
        res = self.run_script(
            code_proj,
            env,
            "start-stack.sh",
            "--runtime",
            "docker",
            "--context",
            "colima",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)


if __name__ == "__main__":
    unittest.main()
