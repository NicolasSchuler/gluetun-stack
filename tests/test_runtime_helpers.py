"""Saved runtime safety and inherited lifecycle flock regressions."""

from __future__ import annotations

import fcntl
import io
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from support import LIB

# support puts lib/ on sys.path, so the package imports must follow it.
# isort: split
from gluetun_stack import fs_security as FS_SECURITY
from gluetun_stack import runtime as RUNTIME

HELPER = LIB / "stack_helpers.py"
RECORD = {"engine": "docker", "name": "colima", "endpoint": "unix:///tmp/docker.sock"}


class RuntimeRecordTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.record = self.directory / "runtime.json"

    def command(self, *arguments: str, body: str = "") -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(HELPER), *arguments],
            input=body,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_missing_record_is_empty_success(self) -> None:
        for path in (self.record, self.directory / "missing" / "runtime.json"):
            self.assertIsNone(RUNTIME.runtime_load(path))

    def test_atomic_save_and_read_preserve_read_modes(self) -> None:
        self.record.write_text("previous content")
        result = self.command("runtime-save", str(self.record), body=json.dumps(RECORD))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stat.S_IMODE(self.record.stat().st_mode), 0o600)
        self.record.chmod(0o640)
        self.directory.chmod(0o750)
        self.assertEqual(RUNTIME.runtime_load(self.record), RECORD)
        self.assertEqual(stat.S_IMODE(self.record.stat().st_mode), 0o640)
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o750)
        self.assertEqual(list(self.directory.iterdir()), [self.record])

    def test_save_mode_is_600_even_under_restrictive_umask(self) -> None:
        body = 'umask 777; exec "$1" "$2" runtime-save "$3"'
        result = subprocess.run(
            [
                "/bin/sh",
                "-c",
                body,
                "sh",
                sys.executable,
                str(HELPER),
                str(self.record),
            ],
            input=json.dumps(RECORD),
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stat.S_IMODE(self.record.stat().st_mode), 0o600)

    def test_unsafe_files_rejected_for_read_and_save(self) -> None:
        target = self.directory / "target"
        original = json.dumps(RECORD)
        target.write_text(original)
        for kind in ("symlink", "hardlink", "fifo", "directory"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    self.record.symlink_to(target)
                elif kind == "hardlink":
                    os.link(target, self.record)
                elif kind == "fifo":
                    os.mkfifo(self.record)
                else:
                    self.record.mkdir()
                with self.assertRaises((OSError, ValueError)):
                    RUNTIME.runtime_load(self.record)
                result = self.command("runtime-save", str(self.record), body=original)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertEqual(target.read_text(), original)
                if kind == "directory":
                    self.record.rmdir()
                else:
                    self.record.unlink()

    def test_symlink_directory_and_foreign_owner_rejected(self) -> None:
        link = self.directory / "link"
        link.symlink_to(self.directory, target_is_directory=True)
        result = self.command(
            "runtime-save", str(link / "runtime.json"), body=json.dumps(RECORD)
        )
        self.assertEqual(result.returncode, 2)
        self.record.write_text(json.dumps(RECORD))
        with (
            patch.object(os, "getuid", return_value=os.getuid() + 1),
            self.assertRaisesRegex(ValueError, "current user"),
        ):
            RUNTIME.runtime_load(self.record)
        with (
            patch.object(os, "getuid", return_value=os.getuid() + 1),
            self.assertRaisesRegex(ValueError, "current user"),
        ):
            FS_SECURITY.check_private_owner(self.record.stat(), regular=True)

    def test_invalid_save_keeps_existing_record(self) -> None:
        self.record.write_text(json.dumps(RECORD))
        for record in ({**RECORD, "extra": True}, {**RECORD, "name": "-remote"}, []):
            result = self.command(
                "runtime-save", str(self.record), body=json.dumps(record)
            )
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(self.record.read_text()), RECORD)

    def test_record_fields_and_normalization(self) -> None:
        result = self.command(
            "runtime-record", "docker", "desktop-linux", "unix:/tmp/docker.sock"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.command("runtime-fields", body=result.stdout)
        self.assertEqual(
            result.stdout, "docker\ndesktop-linux\nunix:///tmp/docker.sock\n"
        )

    def test_endpoints_are_local_and_errors_do_not_echo_input(self) -> None:
        for engine, endpoint in (
            ("docker", "tcp://secret.example:2375"),
            ("docker", "ssh://root@localhost/tmp/socket"),
            ("podman", "ssh://root@secret.example/tmp/socket"),
            ("docker", "unix://secret.example/tmp/socket"),
            ("docker", "unix:relative"),
            ("docker", "unix:///tmp/socket?token=secret"),
            ("docker", "unix:///tmp/\nsecret"),
        ):
            result = self.command("runtime-record", engine, "test", endpoint)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("secret", result.stderr)
        with patch.object(sys, "platform", "darwin"):
            for host in ("localhost", "127.0.0.1", "[::1]"):
                endpoint = f"ssh://user@{host}:1234/run/podman.sock"
                self.assertEqual(
                    RUNTIME.runtime_record("podman", "local", endpoint)["endpoint"],
                    endpoint,
                )
        with (
            patch.object(sys, "platform", "linux"),
            self.assertRaises(ValueError),
        ):
            RUNTIME.runtime_record("podman", "local", "ssh://localhost/run/socket")

    def test_uppercase_ssh_scheme_is_normalized(self) -> None:
        with patch.object(sys, "platform", "darwin"):
            rec = RUNTIME.runtime_record(
                "podman",
                "podman-machine-default",
                "SSH://user@127.0.0.1:50000/run/podman.sock",
            )
            self.assertEqual(
                rec["endpoint"], "ssh://user@127.0.0.1:50000/run/podman.sock"
            )

    def test_unrelated_stopped_machines_or_spaced_connections_do_not_break_lookup(
        self,
    ) -> None:
        records = [
            {"Name": "Other Connection", "Endpoints": {"docker": {"Host": "unix:///a"}}},
            {"Name": "colima", "Endpoints": {"docker": {"Host": RECORD["endpoint"]}}},
        ]
        self.assertEqual(
            RUNTIME.runtime_endpoint("docker", "colima", records), RECORD["endpoint"]
        )
        with patch.object(sys, "platform", "darwin"):
            machines = [
                {"Name": "stopped machine", "Port": 0},
                {"Name": "selected-machine", "Port": 54321},
            ]
            self.assertEqual(
                RUNTIME.podman_machine_name(
                    "ssh://user@127.0.0.1:54321/run/podman.sock", machines
                ),
                "selected-machine",
            )

    def test_inspect_lock_require_unlocked_detects_active_guard(self) -> None:
        from support import LIB

        monitor_files = LIB / "monitor-files.py"
        state = self.directory / ".monitor"
        state.mkdir(mode=0o700)
        guard = state / "monitor.guard"
        guard.write_text("")
        guard.chmod(0o600)
        with guard.open("r+") as handle:
            fcntl.lockf(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            res = subprocess.run(
                [
                    sys.executable,
                    str(monitor_files),
                    str(state),
                    "inspect-lock",
                    "--require-unlocked",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("owns the process lock", res.stderr)

    def test_runtime_endpoint_selects_explicit_name_and_distinguishes_missing(self):
        fixtures = (
            (
                "docker",
                [
                    {
                        "Name": "colima",
                        "Endpoints": {"docker": {"Host": RECORD["endpoint"]}},
                    }
                ],
            ),
            ("podman", [{"Name": "colima", "URI": RECORD["endpoint"]}]),
        )
        for engine, records in fixtures:
            self.assertEqual(
                RUNTIME.runtime_endpoint(engine, "colima", records), RECORD["endpoint"]
            )
            self.assertIsNone(RUNTIME.runtime_endpoint(engine, "missing", records))
        for records in ({}, [{}], [{"Name": "colima"}], "sensitive-invalid"):
            with self.assertRaises((TypeError, ValueError)) as caught:
                RUNTIME.runtime_endpoint("docker", "colima", records)
            self.assertNotIn("sensitive-invalid", str(caught.exception))

    def test_unusable_metadata_is_unresolved_without_echoing_it(self) -> None:
        # The live resolution path reports the failure; the metadata may hold
        # credentials, so none of it reaches stderr.
        for body in (b"sensitive-invalid", b'["sensitive-invalid"]', b"{}", b"\xff"):
            errors = io.StringIO()
            access = RUNTIME.EngineAccess(
                environ={},
                runner=lambda *_args, body=body, **_kwargs: (0, body),
                stderr=errors,
            )
            with self.subTest(body=body):
                self.assertEqual(
                    RUNTIME.verify_live_endpoint(
                        "docker", "colima", RECORD["endpoint"], access=access
                    ),
                    2,
                )
                self.assertIn("could not resolve docker target", errors.getvalue())
                self.assertNotIn("sensitive-invalid", errors.getvalue())

    def test_compose_version_requires_modern_structured_version(self) -> None:
        for value in (
            "2.20.2",
            "v2.39.2",
            "Docker Compose version v5.0.0",
            "Docker Compose version v2.35.1-desktop.1",
        ):
            self.assertTrue(RUNTIME.modern_compose_version(value), value)
        for value in ("1.29.2", "2.20.1", "junk 5.0.0", "2.20", "", "v2.20.2\njunk"):
            self.assertFalse(RUNTIME.modern_compose_version(value), value)


class PodmanMachineNameTests(unittest.TestCase):
    endpoint = "ssh://user@127.0.0.1:54321/run/user/501/podman/podman.sock"

    def setUp(self) -> None:
        self.machines = [
            {"Name": "podman-machine-default", "Port": 54320},
            {"Name": "selected-machine", "Port": 54321},
        ]

    def test_selected_endpoint_port_identifies_machine(self) -> None:
        with patch.object(sys, "platform", "darwin"):
            self.assertEqual(
                RUNTIME.podman_machine_name(self.endpoint, self.machines),
                "selected-machine",
            )
            self.assertEqual(
                RUNTIME.podman_machine_name(
                    self.endpoint.replace(":54321/", ":54320/"), self.machines
                ),
                "podman-machine-default",
            )

    def test_missing_duplicate_and_malformed_machine_records_rejected(self) -> None:
        malformed = (
            [],
            self.machines[:1],
            [*self.machines, {"Name": "duplicate-port", "Port": 54321}],
            [*self.machines, self.machines[1]],
            {},
            ["invalid-row"],
            [{"Name": "selected-machine"}],
            [{"Name": "-unsafe", "Port": 54321}],
            [{"Name": "selected-machine", "Port": "54321"}],
            [{"Name": "selected-machine", "Port": True}],
            [{"Name": "selected-machine", "Port": 65536}],
        )
        with patch.object(sys, "platform", "darwin"):
            for machines in malformed:
                with (
                    self.subTest(machines=machines),
                    self.assertRaises((ValueError, TypeError)),
                ):
                    RUNTIME.podman_machine_name(self.endpoint, machines)

    def test_machine_guard_requires_mac_local_ssh_with_explicit_port(self) -> None:
        with patch.object(sys, "platform", "darwin"):
            for endpoint in (
                "unix:///tmp/podman.sock",
                "ssh://user@127.0.0.1/run/podman.sock",
                "ssh://user@remote.example:54321/run/podman.sock",
            ):
                with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                    RUNTIME.podman_machine_name(endpoint, self.machines)
        with (
            patch.object(sys, "platform", "linux"),
            self.assertRaises(ValueError),
        ):
            RUNTIME.podman_machine_name(self.endpoint, self.machines)

    def test_failures_do_not_echo_invalid_machine_records(self) -> None:
        with patch.object(sys, "platform", "darwin"):
            for machines in ("sensitive-invalid", ["sensitive-invalid"], {}, []):
                with (
                    self.subTest(machines=machines),
                    self.assertRaises((ValueError, TypeError)) as caught,
                ):
                    RUNTIME.podman_machine_name(self.endpoint, machines)
                self.assertNotIn("sensitive-invalid", str(caught.exception))


class LifecycleGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.project = Path(self.temporary.name)
        self.helper = shlex.quote(str(HELPER))
        self.python = shlex.quote(sys.executable)
        self.quoted_project = shlex.quote(str(self.project))

    def write_script(self, name: str, body: str) -> None:
        (self.project / name).write_text("set -eu\n" + body)

    def command(
        self, command: str = "lifecycle-exec", script: str = "start-stack.sh", **kwargs
    ) -> subprocess.CompletedProcess:
        arguments = [sys.executable, str(HELPER), command, str(self.project)]
        if command == "lifecycle-exec":
            arguments.append(script)
        return subprocess.run(
            arguments, text=True, capture_output=True, check=False, **kwargs
        )

    def launch(self) -> subprocess.Popen:
        process = subprocess.Popen(
            [
                sys.executable,
                str(HELPER),
                "lifecycle-exec",
                str(self.project),
                "start-stack.sh",
            ],
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(self.cleanup_process, process)
        return process

    @staticmethod
    def cleanup_process(process: subprocess.Popen) -> None:
        if process.poll() is None:
            process.terminate()
        process.communicate(timeout=5)

    def test_contention_release_and_unusable_log(self) -> None:
        monitor = self.project / ".monitor"
        monitor.mkdir()
        (monitor / "monitor.log").mkdir()
        self.write_script("start-stack.sh", "echo ready\nread -r release\n")
        self.write_script("stop-stack.sh", "echo stopped\n")
        process = self.launch()
        self.assertEqual(process.stdout.readline(), "ready\n")
        result = self.command(script="stop-stack.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("another stack lifecycle", result.stderr)
        process.communicate("release\n", timeout=5)
        result = self.command(script="stop-stack.sh")
        self.assertEqual((result.returncode, result.stdout), (0, "stopped\n"))
        self.assertTrue((monitor / "lifecycle.guard").is_file())
        self.assertTrue((monitor / "monitor.log").is_dir())
        self.assertEqual(stat.S_IMODE(monitor.stat().st_mode), 0o700)
        self.assertEqual(
            stat.S_IMODE((monitor / "lifecycle.guard").stat().st_mode), 0o600
        )

    def test_nested_exec_reuses_flock_and_validates_descriptor(self) -> None:
        self.write_script(
            "start-stack.sh",
            (
                f"{self.python} {self.helper} lifecycle-check {self.quoted_project}\n"
                'test "$STACK_LIFECYCLE_PID" = "$$"\n'
                f"exec {self.python} {self.helper} lifecycle-exec "
                f"{self.quoted_project} stop-stack.sh\n"
            ),
        )
        self.write_script("stop-stack.sh", "echo nested\nread -r release\n")
        process = self.launch()
        self.assertEqual(process.stdout.readline(), "nested\n")
        self.assertNotEqual(self.command().returncode, 0)
        process.communicate("release\n", timeout=5)
        self.assertEqual(process.returncode, 0)
        self.assertEqual(self.command("lifecycle-check").returncode, 1)

    def test_closing_fd9_releases_lock_while_shell_lives(self) -> None:
        self.write_script("start-stack.sh", "exec 9>&-\necho released\nread -r hold\n")
        self.write_script("stop-stack.sh", "echo acquired\n")
        process = self.launch()
        self.assertEqual(process.stdout.readline(), "released\n")
        self.assertIsNone(process.poll())
        result = self.command(script="stop-stack.sh")
        self.assertEqual((result.returncode, result.stdout), (0, "acquired\n"))
        process.communicate("release\n", timeout=5)

    def test_unrelated_fd9_is_not_treated_as_lifecycle_ownership(self) -> None:
        unrelated = self.project / "unrelated"
        unrelated.write_text("keep")
        self.write_script(
            "start-stack.sh",
            (
                f"{self.python} {self.helper} lifecycle-check {self.quoted_project}\n"
                "echo acquired\n"
            ),
        )
        body = 'exec 9< "$1"; exec "$2" "$3" lifecycle-exec "$4" start-stack.sh'
        result = subprocess.run(
            [
                "/bin/sh",
                "-c",
                body,
                "sh",
                str(unrelated),
                sys.executable,
                str(HELPER),
                str(self.project),
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual((result.returncode, result.stdout), (0, "acquired\n"))
        self.assertEqual(unrelated.read_text(), "keep")

    def test_guard_must_be_safe_and_not_locked_by_another_description(self) -> None:
        monitor = self.project / ".monitor"
        monitor.mkdir()
        guard = monitor / "lifecycle.guard"
        target = self.project / "target"
        target.write_text("unchanged")
        guard.symlink_to(target)
        self.write_script("start-stack.sh", "echo should-not-run\n")
        self.assertNotEqual(self.command().returncode, 0)
        self.assertEqual(target.read_text(), "unchanged")
        guard.unlink()
        guard.write_text("")
        with guard.open("r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            body = 'exec 9< "$1"; exec "$2" "$3" lifecycle-check "$4"'
            result = subprocess.run(
                [
                    "/bin/sh",
                    "-c",
                    body,
                    "sh",
                    str(guard),
                    sys.executable,
                    str(HELPER),
                    str(self.project),
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 1)

    def test_guard_rejects_hardlinks_and_fifos(self) -> None:
        monitor = self.project / ".monitor"
        monitor.mkdir()
        guard = monitor / "lifecycle.guard"
        target = self.project / "target"
        target.write_text("unchanged")
        self.write_script("start-stack.sh", "echo should-not-run\n")
        os.link(target, guard)
        result = self.command()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target.read_text(), "unchanged")
        guard.unlink()
        os.mkfifo(guard)
        result = self.command()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_entry_point_allowlist_and_literal_arguments(self) -> None:
        self.write_script("start-stack.sh", 'printf "%s\\n" "$1"\n')
        argument = "$(touch unexpected); literal"
        result = subprocess.run(
            [
                sys.executable,
                str(HELPER),
                "lifecycle-exec",
                str(self.project),
                str(self.project / "start-stack.sh"),
                argument,
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual((result.returncode, result.stdout), (0, argument + "\n"))
        self.assertNotEqual(self.command(script="/bin/sh").returncode, 0)


if __name__ == "__main__":
    unittest.main()
