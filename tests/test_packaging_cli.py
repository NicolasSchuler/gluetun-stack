"""Regression tests for Phase 1 packaging: code/state split, staging, and CLI."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import plistlib
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from support import (
    EFFECTIVE_COMPOSE_CONFIG,
    ENTRY_POINTS,
    GEOIP,
    REPO,
    ScriptTestCase,
    build_mmdb,
    build_start_stack_project,
    hardlink_or_copy,
    install_fake_podman,
    install_fake_runtime_curl,
    read_json_lines,
    write_executable,
)

# support puts lib/ on sys.path, so the package imports must follow it.
# isort: split
from gluetun_stack import cli as CLI
from gluetun_stack import compose_checks as COMPOSE_CHECKS
from gluetun_stack import diagnose_redact as DIAGNOSE_REDACT
from gluetun_stack import dotenv as DOTENV
from gluetun_stack import host_paths as HOST_PATHS
from gluetun_stack import lifecycle as LIFECYCLE
from gluetun_stack import process as PROCESS
from gluetun_stack import qbt_policy as QBT_POLICY
from gluetun_stack import runtime as RUNTIME
from gluetun_stack import status_report as STATUS_REPORT
from gluetun_stack import vpn_proxy as VPN_PROXY
from gluetun_stack.cli import completion as CLI_COMPLETION
from gluetun_stack.cli import config as CLI_CONFIG
from gluetun_stack.cli import diagnose as CLI_DIAGNOSE
from gluetun_stack.cli import engine as CLI_ENGINE
from gluetun_stack.cli import launchd as CLI_LAUNCHD
from gluetun_stack.cli import migrate as CLI_MIGRATE
from gluetun_stack.cli import qbt_password as CLI_QBT_PASSWORD
from gluetun_stack.cli import reconnect as CLI_RECONNECT
from gluetun_stack.cli import restart as CLI_RESTART
from gluetun_stack.cli import runtime as CLI_RUNTIME
from gluetun_stack.cli import settings as CLI_SETTINGS
from gluetun_stack.cli import status as CLI_STATUS
from gluetun_stack.cli import upgrade as CLI_UPGRADE
from gluetun_stack.cli import wireguard_key as CLI_WIREGUARD_KEY

VALID_WG_KEY = "A" * 43 + "="




def _install_code_bundle(code_dir: Path) -> None:
    """Copy immutable repo code/assets into a standalone code_dir."""
    code_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(REPO / "lib", code_dir / "lib", copy_function=hardlink_or_copy)
    for name in (*ENTRY_POINTS, "gluetun-stack", ".env.example"):
        hardlink_or_copy(REPO / name, code_dir / name)
    for compose_file in sorted(REPO.glob("compose*.yaml")):
        if compose_file.name == "compose.yaml":
            shutil.copy2(compose_file, code_dir / compose_file.name)
        else:
            hardlink_or_copy(compose_file, code_dir / compose_file.name)
    shutil.copytree(REPO / "gluetun", code_dir / "gluetun")
    (code_dir / "qbittorrent/defaults").mkdir(parents=True, exist_ok=True)
    hardlink_or_copy(
        REPO / "qbittorrent/sync-trackers.sh",
        code_dir / "qbittorrent/sync-trackers.sh",
    )
    shutil.copy2(
        REPO / "qbittorrent/defaults/qBittorrent.conf",
        code_dir / "qbittorrent/defaults/qBittorrent.conf",
    )
    (code_dir / "VERSION").write_text("1.0.0-test\n")

class PythonLookupTests(ScriptTestCase):
    def _lookup(self, code_dir: Path) -> str:
        return subprocess.run(
            [
                "/bin/sh",
                "-c",
                'code_dir=$1; . "$2"; stack_require_python; printf %s "$stack_python"',
                "sh",
                str(code_dir),
                str(REPO / "lib/container-runtime.sh"),
            ],
            env={"PATH": os.environ["PATH"]},
            text=True,
            capture_output=True,
            check=True,
        ).stdout

    def test_command_inside_the_app_uses_the_python_shipped_with_it(self) -> None:
        root = self.temporary_directory()
        resources = root / "Gluetun Stack.app/Contents/Resources"
        shipped = resources / "python/bin/python3"
        shipped.parent.mkdir(parents=True)
        write_executable(shipped, "#!/bin/sh\n")
        self.assertEqual(self._lookup(resources / "stack"), str(shipped))

        # A folder that only happens to sit next to a checkout is not trusted.
        (root / "python/bin").mkdir(parents=True)
        write_executable(root / "python/bin/python3", "#!/bin/sh\n")
        self.assertEqual(self._lookup(root / "stack"), "python3")


class StateDirAndStagingTests(ScriptTestCase):
    def test_resolve_state_dir_rejects_unsafe_paths(self) -> None:
        root = self.temporary_directory()
        link = root / "state-link"
        link.symlink_to(root)
        for bad in (
            "",
            "relative/path",
            str(root / "bad:colon"),
            str(root / "bad\nline"),
            str(root / "a/../b"),
            "/",
            str(Path.home()),
            str(link),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                HOST_PATHS.resolve_state_dir(bad)

        target = root / "dedicated-state"
        resolved = HOST_PATHS.resolve_state_dir(str(target), create=True)
        self.assertEqual(resolved, target.resolve())
        self.assertTrue(target.is_dir())

    def test_stage_assets_copies_verifies_and_prunes_unexpected_files(self) -> None:
        root = self.temporary_directory()
        code_dir = root / "code"
        state_dir = root / "state"
        _install_code_bundle(code_dir)
        state_dir.mkdir()

        # Plant an unexpected extra file and a symlink in assets/gluetun.
        planted_dir = state_dir / "assets/gluetun"
        planted_dir.mkdir(parents=True)
        extra_file = planted_dir / "rogue.toml"
        extra_file.write_text("rogue = true\n")
        extra_link = planted_dir / "evil-link"
        extra_link.symlink_to("/etc/hosts")

        assets_dir = HOST_PATHS.stage_assets(code_dir, state_dir)
        self.assertEqual(assets_dir, (state_dir / "assets").resolve())
        self.assertFalse(extra_file.exists())
        self.assertFalse(extra_link.is_symlink())
        self.assertEqual(stat.S_IMODE(assets_dir.stat().st_mode), 0o755)

        for subdir, filename in HOST_PATHS.STAGE_ASSET_FILES:
            staged = assets_dir / subdir / filename
            self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o444)
            self.assertEqual(
                staged.read_bytes(), (code_dir / subdir / filename).read_bytes()
            )

    def test_stage_assets_rejects_non_deny_all_policy(self) -> None:
        root = self.temporary_directory()
        code_dir = root / "code"
        state_dir = root / "state"
        _install_code_bundle(code_dir)
        state_dir.mkdir()
        (code_dir / "gluetun/control-server-auth.toml").write_text(
            '[[roles]]\nname = "open"\nauth = "none"\nroutes = ["GET /v1/vpn/status"]\n'
        )
        with self.assertRaises(ValueError):
            HOST_PATHS.stage_assets(code_dir, state_dir)

    def test_validate_compose_mounts_catches_redirected_or_writable_assets(
        self,
    ) -> None:
        root = self.temporary_directory()
        state_dir = root / "state"
        assets_dir = state_dir / "assets"
        valid = {
            "services": {
                "gluetun": {
                    "volumes": [
                        {
                            "type": "bind",
                            "target": "/gluetun",
                            "source": str(state_dir / "state"),
                        },
                        {
                            "type": "bind",
                            "target": "/gluetun-control",
                            "source": str(assets_dir / "gluetun"),
                            "read_only": True,
                        },
                        {
                            "type": "bind",
                            "target": "/iptables/post-rules.txt",
                            "source": str(assets_dir / "gluetun/post-rules.txt"),
                            "read_only": True,
                        },
                    ]
                },
                "qbittorrent": {
                    "volumes": [
                        {
                            "type": "bind",
                            "target": "/config",
                            "source": str(state_dir / "qbittorrent/config"),
                        }
                    ]
                },
                "trackers-sync": {
                    "volumes": [
                        {
                            "type": "bind",
                            "target": "/usr/local/bin/sync-qbittorrent-trackers.sh",
                            "source": str(assets_dir / "qbittorrent/sync-trackers.sh"),
                            "read_only": True,
                        }
                    ]
                },
            },
            "secrets": {
                "wireguard_private_key": {
                    "file": str(state_dir / "secrets/wireguard_private_key")
                }
            },
        }
        COMPOSE_CHECKS.validate_compose_mounts(
            valid, state_dir=state_dir, assets_dir=assets_dir
        )

        # Writable control mount must fail.
        writable = json.loads(json.dumps(valid))
        writable["services"]["gluetun"]["volumes"][1]["read_only"] = False
        with self.assertRaises(ValueError):
            COMPOSE_CHECKS.validate_compose_mounts(
                writable, state_dir=state_dir, assets_dir=assets_dir
            )

        # Redirected secret path must fail.
        hijacked = json.loads(json.dumps(valid))
        hijacked["secrets"]["wireguard_private_key"]["file"] = str(root / "other-key")
        with self.assertRaises(ValueError):
            COMPOSE_CHECKS.validate_compose_mounts(
                hijacked, state_dir=state_dir, assets_dir=assets_dir
            )


class SplitLifecycleAndCliTests(ScriptTestCase):
    def _prepare_split_env(self) -> tuple[Path, Path, Path, dict[str, str]]:
        root = self.temporary_directory()
        # Deliberately include spaces in code_dir and GLUETUN_STACK_PYTHON to
        # match /Applications/Gluetun Stack.app/Contents/Resources/...
        code_dir = root / "Gluetun Stack.app/Contents/Resources/stack"
        _install_code_bundle(code_dir)
        py_bin = root / "Gluetun Stack.app/Contents/Resources/python/python3.13"
        py_bin.parent.mkdir(parents=True, exist_ok=True)
        write_executable(
            py_bin,
            f'#!/bin/sh\nexec "{sys.executable}" "$@"\n',
        )

        state_dir = root / "user-state"
        state_dir.mkdir()
        downloads = root / "downloads"
        downloads.mkdir()

        fake_bin = root / "bin"
        fake_bin.mkdir()
        install_fake_podman(fake_bin)
        install_fake_runtime_curl(fake_bin)
        write_executable(code_dir / "update-geoip.sh", "#!/bin/sh\nexit 0\n")

        engine = os.environ.get("TEST_CONTAINER_ENGINE", "podman")
        target = "colima" if engine == "docker" else "podman-machine-default"
        endpoint = (
            "unix:///tmp/colima.sock"
            if engine == "docker"
            else "ssh://user@127.0.0.1:5555/run/user/501/podman/podman.sock"
        )
        env = {
            **os.environ,
            "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
            "GLUETUN_STACK_HOME": str(state_dir),
            "GLUETUN_STACK_PYTHON": str(py_bin),
            "PODMAN_LOG": str(root / "engine.jsonl"),
            "FAKE_COMPOSE_CONFIG": json.dumps(EFFECTIVE_COMPOSE_CONFIG),
            "FAKE_GLUETUN_ENV": json.dumps(
                {"VPN_PORT_FORWARDING": "on", "PORT_FORWARD_ONLY": "on"}
            ),
            "FAKE_DOWNLOADS_PATH": str(downloads),
            "FAKE_PORTS": "8080/tcp -> 127.0.0.1:8080",
            "FAKE_COMPOSE_DOWN_MARKER": str(root / "down"),
            "STARTUP_TIMEOUT_SECONDS": "2",
            "MONITOR_TICK_SECONDS": "1",
            "MONITOR_MIN_CHECK_INTERVAL_SECONDS": "0",
            "MONITOR_BACKSTOP_SECONDS": "0",
            "MONITOR_ALERT_COMMAND": ":",
            "GEOIP_DB_PATH": str(root / "missing.mmdb"),
            "PROTON_CATALOG_PATH": str(root / "missing-catalog.json"),
            "TEST_PRODUCTION_HELPERS": "1",
            "TEST_SELECTED_ENGINE": engine,
            "TEST_SELECTED_TARGET": target,
            "TEST_SELECTED_ENDPOINT": endpoint,
        }
        return root, code_dir, state_dir, env

    def test_split_init_start_status_and_stop_with_spaces_in_app_paths(self) -> None:
        root, code_dir, state_dir, env = self._prepare_split_env()
        # Registered after _prepare_split_env() so LIFO cleanup stops any
        # detached monitor before temporary_directory() deletes root.
        self.addCleanup(
            subprocess.run,
            [
                "/bin/sh",
                "-c",
                (
                    "code_dir=$1; stack_python=$2; "
                    '. "$code_dir/lib/monitor-lock.sh"; monitor_stop'
                ),
                "cleanup",
                str(code_dir),
                env["GLUETUN_STACK_PYTHON"],
            ],
            cwd=state_dir,
            env=env,
            capture_output=True,
            timeout=20,
            check=False,
        )
        downloads = root / "downloads"
        wg_conf = root / "proton-wg.conf"
        wg_conf.write_text(
            f"[Interface]\nPrivateKey = {VALID_WG_KEY}\nAddress = 10.2.0.2/32\n"
        )

        engine = env["TEST_SELECTED_ENGINE"]
        target = env["TEST_SELECTED_TARGET"]
        runtime_args = (
            ["--runtime", "docker", "--context", target]
            if engine == "docker"
            else ["--runtime", "podman", "--connection", target]
        )

        # 1. Scripted `gluetun-stack init` with stdin qBittorrent password.
        init_res = subprocess.run(
            [
                str(code_dir / "gluetun-stack"),
                "init",
                "--non-interactive",
                *runtime_args,
                "--downloads",
                str(downloads),
                "--tz",
                "UTC",
                "--wg-conf",
                str(wg_conf),
                "--qbt-password-stdin",
                "--json",
            ],
            input="SuperSecretPass123!\n",
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=40,
        )
        self.assertEqual(init_res.returncode, 0, init_res.stdout + init_res.stderr)
        self.assertNotIn(VALID_WG_KEY, init_res.stdout + init_res.stderr)
        init_json = json.loads(init_res.stdout)
        self.assertTrue(init_json["dry_run_passed"])
        self.assertTrue(init_json["qbt_password_set"])
        self.assertEqual(init_json["qbt_username"], "admin")
        self.assertEqual(stat.S_IMODE((state_dir / ".env").stat().st_mode), 0o600)
        self.assertEqual(
            stat.S_IMODE((state_dir / "secrets/wireguard_private_key").stat().st_mode),
            0o600,
        )
        # Re-running init without --force must refuse to overwrite.
        refuse_res = subprocess.run(
            [
                str(code_dir / "gluetun-stack"),
                "init",
                "--non-interactive",
                *runtime_args,
                "--downloads",
                str(downloads),
                "--wg-conf",
                str(wg_conf),
                "--skip-qbt-password",
                "--skip-dry-run",
            ],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=20,
        )
        self.assertNotEqual(refuse_res.returncode, 0)

        # 2. Verify start pins STACK_ASSETS_DIR even if outer env tries to hijack it.
        start_env = {**env, "STACK_ASSETS_DIR": str(root / "hijacked-assets")}
        start_res = subprocess.run(
            [str(code_dir / "gluetun-stack"), "start", *runtime_args],
            env=start_env,
            text=True,
            capture_output=True,
            check=False,
            timeout=45,
        )
        self.assertEqual(start_res.returncode, 0, start_res.stdout + start_res.stderr)
        self.assertIn(
            "stack started and passed the live connection check", start_res.stdout
        )
        self.assertIn("stack monitor is watching", start_res.stdout)

        # Confirm Compose used --project-directory state_dir and staged assets.
        calls = read_json_lines(root / "engine.jsonl")
        compose_calls = [c for c in calls if "compose" in c["argv"]]
        self.assertTrue(compose_calls)
        self.assertIn("--project-directory", compose_calls[0]["argv"])
        idx = compose_calls[0]["argv"].index("--project-directory")
        self.assertEqual(compose_calls[0]["argv"][idx + 1], str(state_dir.resolve()))

        # 3. Verify structured .monitor/status.json and `gluetun-stack status --json`.
        status_file = state_dir / ".monitor/status.json"
        self.assertTrue(status_file.is_file())
        self.assertEqual(stat.S_IMODE(status_file.stat().st_mode), 0o600)

        status_res = subprocess.run(
            [str(code_dir / "gluetun-stack"), "status", "--json"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=20,
        )
        self.assertEqual(status_res.returncode, 0, status_res.stderr)
        status = json.loads(status_res.stdout)
        self.assertEqual(status["schema_version"], 1)
        self.assertEqual(status["code_version"], "1.0.0-test")
        self.assertEqual(status["state"], "running")
        self.assertTrue(status["monitor"]["running"])
        self.assertTrue(status["monitor"]["ready"])
        self.assertTrue(status["configured"]["qbt_password_set"])
        self.assertFalse(status["lifecycle_lock"]["active"])
        self.assertEqual(status["vpn"]["exit_ip"], "203.0.113.20")
        self.assertIsInstance(status["vpn"]["forwarded_port"], int)
        self.assertGreater(status["vpn"]["forwarded_port"], 0)

        # 4. Stop cleanly via unified CLI.
        stop_res = subprocess.run(
            [str(code_dir / "gluetun-stack"), "stop", "--timeout", "0"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(stop_res.returncode, 0, stop_res.stdout + stop_res.stderr)

        after_stop = json.loads(
            subprocess.run(
                [str(code_dir / "gluetun-stack"), "status", "--json"],
                env=env,
                text=True,
                capture_output=True,
                check=True,
                timeout=20,
            ).stdout
        )
        self.assertEqual(after_stop["state"], "stopped")
        self.assertFalse(after_stop["monitor"]["running"])


class StatusStalenessPasswordLaunchdMigrateTests(ScriptTestCase):
    def test_status_overrides_stale_running_state_but_preserves_leak_alert(
        self,
    ) -> None:
        root = self.temporary_directory()
        code_dir = root / "code"
        state_dir = root / "state"
        _install_code_bundle(code_dir)
        mon_dir = state_dir / ".monitor"
        mon_dir.mkdir(parents=True)
        (mon_dir / "status.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "state": "running",
                    "monitor": {"running": True, "pid": 999999, "ready": True},
                    "vpn": {"exit_ip": "203.0.113.50"},
                }
            )
            + "\n"
        )
        (mon_dir / "status.json").chmod(0o600)

        # Unlocked / absent monitor.guard -> stale running becomes stopped.
        status = CLI_STATUS.collect_stack_status(code_dir, state_dir, probe=False)
        self.assertEqual(status["state"], "stopped")
        self.assertFalse(status["monitor"]["running"])
        self.assertIsNone(status["vpn"]["exit_ip"])

        # Leak state with unacknowledged alert must persist after monitor exits.
        (mon_dir / "status.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "state": "leak",
                    "monitor": {"running": False, "pid": None, "ready": False},
                    "last_alert": {
                        "id": 1,
                        "severity": "leak",
                        "message": "LEAK: detected",
                    },
                }
            )
            + "\n"
        )
        leak_status = CLI_STATUS.collect_stack_status(code_dir, state_dir, probe=False)
        self.assertEqual(leak_status["state"], "leak")
        self.assertEqual(leak_status["last_alert"]["id"], 1)
        leak_human = CLI_STATUS.format_status_human(leak_status)
        self.assertIn("[leak] LEAK: detected", leak_human)
        self.assertNotIn("historical", leak_human)

        # An older alert superseded by a newer verified passing check is labeled
        # historical in human status output so it is not mistaken for active.
        historical_status = {
            **leak_status,
            "state": "running",
            "monitor": {
                "running": True,
                "pid": 12345,
                "ready": True,
                "last_check_at": "2026-12-21T10:19:48Z",
                "last_exit_code": 0,
            },
            "last_alert": {
                "id": 2,
                "severity": "warn",
                "timestamp": "2026-12-20T18:51:46Z",
                "message": "the containers' state has been unreadable 4 times",
            },
        }
        hist_human = CLI_STATUS.format_status_human(historical_status)
        self.assertIn("historical — superseded by passing check", hist_human)
        self.assertIn("2026-12-20T18:51:46Z", hist_human)

    def test_qbt_password_generates_valid_pbkdf2_and_honors_lifecycle_lock(
        self,
    ) -> None:
        root = self.temporary_directory()
        code_dir = root / "code"
        state_dir = root / "state"
        _install_code_bundle(code_dir)
        state_dir.mkdir()

        CLI_QBT_PASSWORD.set_qbt_password(
            code_dir, state_dir, "first-secret", check_running=False
        )
        conf_path = state_dir / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        self.assertTrue(conf_path.is_file())
        self.assertEqual(stat.S_IMODE(conf_path.stat().st_mode), 0o600)
        text = conf_path.read_text()
        self.assertEqual(QBT_POLICY.qbt_config_problems(text), [])

        pw_lines = [
            line
            for line in text.splitlines()
            if line.startswith("WebUI\\Password_PBKDF2=")
        ]
        self.assertEqual(len(pw_lines), 1)
        raw_val = pw_lines[0].split("=", 1)[1].strip('"')
        self.assertTrue(raw_val.startswith("@ByteArray("))
        inner = raw_val.removeprefix("@ByteArray(").removesuffix(")")
        salt_b64, hash_b64 = inner.split(":", 1)
        salt = base64.b64decode(salt_b64)
        expected = hashlib.pbkdf2_hmac(
            "sha512", b"first-secret", salt, 100_000, dklen=64
        )
        self.assertEqual(base64.b64decode(hash_b64), expected)

        # Updating password again must not create a duplicate key.
        CLI_QBT_PASSWORD.set_qbt_password(
            code_dir, state_dir, "second-secret", check_running=False
        )
        text2 = conf_path.read_text()
        self.assertEqual(QBT_POLICY.qbt_config_problems(text2), [])
        pw_lines2 = [
            line
            for line in text2.splitlines()
            if line.startswith("WebUI\\Password_PBKDF2=")
        ]
        self.assertEqual(len(pw_lines2), 1)

        # Holding lifecycle.guard must cause set_qbt_password to refuse.
        guard = LIFECYCLE.lifecycle_guard(state_dir, create=True)
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(ValueError):
                CLI_QBT_PASSWORD.set_qbt_password(
                    code_dir, state_dir, "blocked", check_running=False
                )
        finally:
            fcntl.flock(guard, fcntl.LOCK_UN)
            os.close(guard)

    def test_qbt_password_updates_webui_section_on_migrated_v53_config(self) -> None:
        root = self.temporary_directory()
        code_dir = root / "code"
        state_dir = root / "state"
        _install_code_bundle(code_dir)
        conf_path = state_dir / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        conf_path.parent.mkdir(parents=True, mode=0o700)
        conf_path.write_text(
            "[BitTorrent]\n"
            "Session\\AnonymousModeEnabled=true\n"
            "Session\\Encryption=1\n"
            "Session\\Interface=lo\n"
            "Session\\LSDEnabled=false\n"
            "\n"
            "[Meta]\n"
            "MigrationVersion=12\n"
            "\n"
            "[Network]\n"
            "PortForwardingEnabled=false\n"
            "\n"
            "[Preferences]\n"
            "Connection\\NAT-PMP=false\n"
            'WebUI\\Password_PBKDF2="@ByteArray(b2xk:c3RhbGU=)"\n'
            "\n"
            "[WebUI]\n"
            "AuthSubnetWhitelistEnabled=false\n"
            "CSRFProtection=true\n"
            "ClickjackingProtection=true\n"
            "HostHeaderValidation=true\n"
            "LocalHostAuth=false\n"
            "Port=8080\n"
            "UseUPnP=false\n"
        )
        conf_path.chmod(0o600)

        # Stale [Preferences] password does not count on MigrationVersion=12.
        before = CLI_STATUS.collect_stack_status(code_dir, state_dir, probe=False)
        self.assertFalse(before["configured"]["qbt_password_set"])
        self.assertFalse(before["webui"]["password_configured"])

        CLI_QBT_PASSWORD.set_qbt_password(
            code_dir, state_dir, "migrated-pw-1", check_running=False
        )
        text = conf_path.read_text()
        self.assertEqual(QBT_POLICY.qbt_config_problems(text), [])
        self.assertNotIn("WebUI\\Password_PBKDF2=", text)
        pw_lines = [
            line for line in text.splitlines() if line.startswith("Password_PBKDF2=")
        ]
        self.assertEqual(len(pw_lines), 1)
        after = CLI_STATUS.collect_stack_status(code_dir, state_dir, probe=False)
        self.assertTrue(after["configured"]["qbt_password_set"])
        self.assertTrue(after["webui"]["password_configured"])

        # Updating again replaces the [WebUI] entry without duplicating it.
        CLI_QBT_PASSWORD.set_qbt_password(
            code_dir, state_dir, "migrated-pw-2", check_running=False
        )
        text2 = conf_path.read_text()
        self.assertEqual(QBT_POLICY.qbt_config_problems(text2), [])
        pw_lines2 = [
            line for line in text2.splitlines() if line.startswith("Password_PBKDF2=")
        ]
        self.assertEqual(len(pw_lines2), 1)
        self.assertNotEqual(pw_lines[0], pw_lines2[0])

    def test_launchd_plist_generation_and_translocation_guard(self) -> None:
        root = self.temporary_directory()
        code_dir = root / "Gluetun Stack.app/Contents/Resources/stack"
        state_dir = root / "state"
        plist_dir = root / "LaunchAgents"
        _install_code_bundle(code_dir)
        state_dir.mkdir()
        py_exe = "/opt/homebrew/opt/python@3.13/bin/python3.13"

        rc = CLI_LAUNCHD.manage_launchd(
            code_dir,
            state_dir,
            py_exe,
            ["install", "--plist-dir", str(plist_dir), "--no-load"],
        )
        self.assertEqual(rc, 0)
        plist_path = plist_dir / "local.gluetun-stack.monitor.plist"
        self.assertTrue(plist_path.is_file())
        data = plistlib.loads(plist_path.read_bytes())
        self.assertEqual(data["KeepAlive"], False)
        self.assertEqual(data["RunAtLoad"], True)
        self.assertEqual(data["ProgramArguments"][0], py_exe)
        self.assertEqual(data["WorkingDirectory"], str(state_dir))
        self.assertEqual(
            data["EnvironmentVariables"]["GLUETUN_STACK_HOME"], str(state_dir)
        )
        self.assertIn(
            "/Applications/Docker.app/Contents/Resources/bin",
            data["EnvironmentVariables"]["PATH"],
        )

        # Uninstall cleans up the plist.
        rc2 = CLI_LAUNCHD.manage_launchd(
            code_dir,
            state_dir,
            py_exe,
            ["uninstall", "--plist-dir", str(plist_dir), "--no-load"],
        )
        self.assertEqual(rc2, 0)
        self.assertFalse(plist_path.exists())

        # Mounted DMG / AppTranslocation paths must be refused.
        for bad_code in (
            Path("/Volumes/Gluetun Stack/Gluetun Stack.app/Contents/Resources/stack"),
            Path("/private/var/folders/xx/AppTranslocation/1234/d/Gluetun Stack.app"),
        ):
            with self.subTest(bad_code=bad_code), self.assertRaises(ValueError):
                CLI_LAUNCHD.build_launchd_plist(bad_code, state_dir, py_exe)

    def test_migrate_checkout_copies_private_state_and_skips_monitor(self) -> None:
        root = self.temporary_directory()
        old_checkout = build_start_stack_project(root)
        (old_checkout / ".monitor").mkdir(exist_ok=True)
        (old_checkout / ".monitor/monitor.log").write_text("old log\n")
        (old_checkout / "state").mkdir(exist_ok=True)
        (old_checkout / "state/servers.json").write_text(
            '{"protonvpn":{"servers":[]}}\n'
        )

        code_dir = root / "installed-code"
        _install_code_bundle(code_dir)
        new_state = root / "new-state"

        with patch.object(
            CLI_ENGINE, "resolve_live_endpoint", return_value=(2, "", "")
        ):
            rc = CLI_MIGRATE.migrate_checkout(old_checkout, code_dir, new_state)
        self.assertEqual(rc, 0)
        self.assertTrue((new_state / ".env").is_file())
        self.assertEqual(stat.S_IMODE((new_state / ".env").stat().st_mode), 0o600)
        self.assertTrue((new_state / "secrets/wireguard_private_key").is_file())
        self.assertEqual(stat.S_IMODE((new_state / "secrets").stat().st_mode), 0o700)
        self.assertTrue((new_state / "state/servers.json").is_file())
        self.assertTrue(
            (new_state / "assets/gluetun/control-server-auth.toml").is_file()
        )
        self.assertFalse((new_state / ".monitor/monitor.log").exists())
        self.assertFalse((new_state / ".monitor/monitor.guard").exists())

        # Re-running without --force must refuse.
        with (
            patch.object(CLI_ENGINE, "resolve_live_endpoint", return_value=(2, "", "")),
            self.assertRaises(ValueError),
        ):
            CLI_MIGRATE.migrate_checkout(old_checkout, code_dir, new_state)

    def test_geoip_lookup_json_output(self) -> None:
        root = self.temporary_directory()
        db_path = root / "test.mmdb"
        db_path.write_bytes(
            build_mmdb(
                {
                    "city": {"names": {"en": "Zurich"}},
                    "country": {"names": {"en": "Switzerland"}},
                }
            )
        )
        result = subprocess.run(
            [
                sys.executable,
                str(REPO / "lib/geoip-lookup.py"),
                "--json",
                "--",
                str(db_path),
                "203.0.113.50",
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["country"], "Switzerland")
        self.assertEqual(data["city"], "Zurich")
        self.assertEqual(data["label"], "Zurich, Switzerland")
        # Also verify direct module call matches.
        reader = GEOIP.MmdbReader(db_path)
        self.assertEqual(
            GEOIP.describe_address_structured(reader, "203.0.113.50")["country"],
            "Switzerland",
        )

    def test_release_tarball_and_homebrew_renderer(self) -> None:
        root = self.temporary_directory()
        tar_res = subprocess.run(
            [
                str(REPO / "packaging/build-release-tarball.sh"),
                "--version",
                "1.2.3",
                "--output-dir",
                str(root),
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(tar_res.returncode, 0, tar_res.stderr)
        tarball = root / "gluetun-stack-1.2.3.tar.gz"
        sha_file = root / "gluetun-stack-1.2.3.tar.gz.sha256"
        self.assertTrue(tarball.is_file())
        self.assertTrue(sha_file.is_file())
        sha = sha_file.read_text().split()[0]
        self.assertEqual(len(sha), 64)

        listing = subprocess.run(
            ["tar", "-tzf", str(tarball)],
            text=True,
            capture_output=True,
            check=True,
        ).stdout.splitlines()
        self.assertIn("gluetun-stack-1.2.3/gluetun-stack", listing)
        # Every Python source in lib/ and gluetun/ is runtime code; one missing from
        # the tarball only fails when an operator reaches the verb that needs it.
        lib_sources = [
            str(path.relative_to(REPO))
            for folder in ("lib", "gluetun")
            for path in sorted((REPO / folder).rglob("*.py"))
            if "__pycache__" not in path.parts
        ]
        self.assertIn("gluetun/observer.py", lib_sources)
        self.assertIn("lib/gluetun_stack/cli/__init__.py", lib_sources)
        for source in lib_sources:
            self.assertIn(f"gluetun-stack-1.2.3/{source}", listing)
        self.assertIn("gluetun-stack-1.2.3/compose.proxy.yaml", listing)
        self.assertIn("gluetun-stack-1.2.3/compose.proxy.docker.yaml", listing)
        self.assertIn("gluetun-stack-1.2.3/compose.proxy.podman.yaml", listing)
        self.assertIn("gluetun-stack-1.2.3/compose.trackers.yaml", listing)
        self.assertIn("gluetun-stack-1.2.3/compose.trackers.docker.yaml", listing)
        self.assertIn("gluetun-stack-1.2.3/compose.trackers.podman.yaml", listing)
        for compose_file in sorted(REPO.glob("compose*.yaml")):
            self.assertIn(f"gluetun-stack-1.2.3/{compose_file.name}", listing)
        self.assertIn("gluetun-stack-1.2.3/gluetun/proxy-guard.py", listing)
        self.assertIn("gluetun-stack-1.2.3/VERSION", listing)
        self.assertFalse(
            any(
                "/.env" in item and not item.endswith(".env.example")
                for item in listing
            )
        )
        self.assertFalse(any("/secrets/" in item for item in listing))
        self.assertFalse(any("/tests/" in item for item in listing))

        # The same content must give the same bytes on any machine, so a changed
        # checkout time or umask must not show up in the archive.
        writer = REPO / "packaging/write-release-archive.py"
        digests = set()
        for label, stamp, mode in (("first", 1_000, 0o600), ("second", 2_000, 0o664)):
            source = root / label / "gluetun-stack-1.2.3"
            source.mkdir(parents=True)
            for name in ("b.txt", "a.txt"):
                member = source / name
                member.write_text(name)
                member.chmod(mode)
                os.utime(member, (stamp, stamp))
            archive = root / f"{label}.tar.gz"
            subprocess.run(
                [sys.executable, str(writer), str(source), str(archive), "1700000000"],
                check=True,
            )
            digests.add(hashlib.sha256(archive.read_bytes()).hexdigest())
        self.assertEqual(len(digests), 1)

        formula_out = root / "gluetun-stack.rb"
        cask_out = root / "gluetun-stack-cask.rb"
        for kind, url, out in (
            (
                "formula",
                "https://github.com/NicolasSchuler/gluetun-stack/releases/download/v1.2.3/gluetun-stack-1.2.3.tar.gz",
                formula_out,
            ),
            (
                "cask",
                "https://github.com/NicolasSchuler/gluetun-stack/releases/download/v1.2.3/Gluetun-Stack-1.2.3-arm64.dmg",
                cask_out,
            ),
        ):
            res = subprocess.run(
                [
                    sys.executable,
                    str(REPO / "packaging/render-homebrew.py"),
                    kind,
                    "--version",
                    "1.2.3",
                    "--url",
                    url,
                    "--sha256",
                    sha,
                    "--output",
                    str(out),
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            rendered = out.read_text()
            self.assertIn(sha, rendered)
            self.assertNotIn("__VERSION__", rendered)
            self.assertNotIn("--no-quarantine", rendered)
        formula_text = formula_out.read_text()
        self.assertIn('depends_on "python3"', formula_text)
        self.assertIn("opt_libexec", formula_text)
        self.assertIn('Dir["compose*.yaml"]', formula_text)
        self.assertIn('"completion", shells: [:bash, :zsh, :fish]', formula_text)
        self.assertIn('app "Gluetun Stack.app"', cask_out.read_text())


class ConfigCountriesKeyRuntimeTests(ScriptTestCase):
    def _cli_env(self) -> tuple[Path, Path, Path, dict[str, str]]:
        root = self.temporary_directory()
        code_dir = root / "code"
        state_dir = root / "state"
        downloads = root / "downloads"
        downloads.mkdir()
        _install_code_bundle(code_dir)
        state_dir.mkdir()
        (state_dir / ".env").write_text(
            f"DOWNLOADS_PATH={downloads}\n"
            "TZ=UTC\n"
            "# --- Managed by select-countries.py ---\n"
            "VPN_MODE=port-forwarding\n"
            "VPN_PORT_FORWARDING=on\n"
            "PORT_FORWARD_ONLY=on\n"
            "SECURE_CORE_ONLY=off\n"
            "SERVER_COUNTRIES=Switzerland,Iceland,Norway,Japan\n"
            "# --- End managed section ---\n"
        )
        (state_dir / ".env").chmod(0o600)
        cli_bin = root / ".cli-bin"
        cli_bin.mkdir()
        install_fake_podman(cli_bin)
        env = {
            **os.environ,
            "GLUETUN_STACK_HOME": str(state_dir),
            "GLUETUN_STACK_PYTHON": str(cli_bin / "python3"),
        }
        return root, code_dir, state_dir, env

    def _run_cli(
        self, code_dir: Path, env: dict[str, str], *args: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(code_dir / "gluetun-stack"), *args],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=20,
        )

    def test_help_explains_every_command_without_naming_a_script(self) -> None:
        _, code_dir, _, env = self._cli_env()
        top = self._run_cli(code_dir, env, "help")
        self.assertEqual(top.returncode, 0, top.stderr)
        dispatcher = (REPO / "gluetun-stack").read_text().partition('case "$cmd" in')[2]
        commands = {
            name
            for names in re.findall(r"^  ([a-z][a-z|-]+)\)$", dispatcher, re.M)
            for name in names.split("|")
        }
        self.assertGreater(len(commands), 15)
        for command in commands - {"help"}:
            self.assertRegex(top.stdout, rf"(?m)^  {command} +\S")

        for command, expected in {
            "start": ("CHECK_ONLY=1", "MONITOR_DISABLE=1"),
            "stop": ("--timeout SECONDS", "Exit status"),
            "check": ("LEAK", "NOT READY", "SHOW_IPS=1"),
            "monitor": ("monitor.log",),
            "update-geoip": ("DB-IP",),
            "compose": ("logs gluetun",),
            "history": ("--verify",),
        }.items():
            with self.subTest(command):
                shown = self._run_cli(code_dir, env, "help", command)
                self.assertEqual(shown.returncode, 0, shown.stderr)
                self.assertIn(f"Usage: gluetun-stack {command}", shown.stdout)
                self.assertNotIn(".sh", shown.stdout)
                for text in expected:
                    self.assertIn(text, shown.stdout)

    def test_completion_knows_every_command_and_option(self) -> None:
        _, code_dir, _, env = self._cli_env()
        top = self._run_cli(code_dir, env, "help").stdout
        listed = set(re.findall(r"(?m)^  ([a-z][a-z-]+)  +\S", top))
        self.assertEqual(set(CLI_COMPLETION.COMMANDS) - {"help"}, listed)
        # Options that a command's help mentions but that belong to another one.
        elsewhere = {"check": {"--timeout"}, "alerts": {"--safety-alert-webhook"}}

        def options_in_help(command: str) -> set[str]:
            shown = self._run_cli(code_dir, env, command, "--help")
            self.assertEqual(shown.returncode, 0, shown.stderr)
            return set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]+", shown.stdout))

        commands = sorted(listed - {"compose", "monitor", "version"})
        with ThreadPoolExecutor(4) as pool:
            for command, found in zip(
                commands, pool.map(options_in_help, commands), strict=True
            ):
                with self.subTest(command):
                    offered = {
                        word
                        for word in CLI_COMPLETION.WORDS.get(command, ())
                        if word.startswith("--")
                    }
                    self.assertEqual(offered, found - elsewhere.get(command, set()))

    def test_a_failure_is_json_when_json_was_asked_for(self) -> None:
        _, code_dir, _, env = self._cli_env()
        failed = self._run_cli(code_dir, env, "config", "get", "--json", "--nonsense")
        self.assertEqual(failed.returncode, 1)
        report = json.loads(failed.stdout)
        self.assertEqual((report["schema_version"], report["status"]), (1, "error"))
        self.assertIn(report["error"], failed.stderr)
        plain = self._run_cli(code_dir, env, "history", "--nonsense")
        self.assertEqual(plain.stdout, "")
        for command in ("countries", "reconnect", "status", "torrent", "launchd"):
            with self.subTest(command):
                wrong = self._run_cli(code_dir, env, command, "list", "--nonsense")
                self.assertIn(f"See: gluetun-stack {command} --help", wrong.stderr)

    def test_both_spellings_choose_a_vpn_mode(self) -> None:
        _, code_dir, state_dir, env = self._cli_env()
        for option in ("--mode", "--vpn-mode"):
            for form in ([option, "secure-core"], [f"{option}=secure-core"]):
                with self.subTest(form=form):
                    shown = self._run_cli(code_dir, env, "countries", *form)
                    self.assertNotIn("unknown", shown.stderr)
                    changed = self._run_cli(code_dir, env, "config", "set", *form)
                    self.assertEqual(changed.returncode, 0, changed.stderr)
                    saved = (state_dir / ".env").read_text()
                    self.assertIn("VPN_MODE=secure-core", saved)
        # The torrent command has a --mode of its own.
        self.assertEqual(
            CLI._with_one_mode_option("torrent", ["--mode", "match-any"]),
            ["--mode", "match-any"],
        )

    def test_a_completion_command_can_arrive_on_stdin(self) -> None:
        _, code_dir, state_dir, env = self._cli_env()
        script = str(code_dir / "gluetun-stack")
        saved = subprocess.run(
            [script, "config", "set", "--complete-command-stdin"],
            env=env,
            input="/usr/local/bin/notify --done\n",
            text=True,
            capture_output=True,
            check=False,
            timeout=20,
        )
        self.assertEqual(saved.returncode, 0, saved.stderr)
        self.assertIn("notify --done", (state_dir / ".env").read_text())

    def test_exported_overrides_are_named(self) -> None:
        _, code_dir, state_dir, env = self._cli_env()
        env_file = state_dir / ".env"
        env_file.write_text(env_file.read_text() + "VPN_PROXY_ENABLED=1\n")
        shown = subprocess.run(
            [
                sys.executable,
                str(code_dir / "lib/stack_helpers.py"),
                "exported-overrides",
                str(env_file),
            ],
            env={
                **env,
                "STACK_PROFILE": "vpn-only",
                "VPN_PROXY_ENABLED": "1",
                "TRACKER_MODE": "public",
            },
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(shown.stdout.split(), ["STACK_PROFILE"], shown.stderr)

    def test_the_completion_scripts_work(self) -> None:
        _, code_dir, _, env = self._cli_env()
        bash = self._run_cli(code_dir, env, "completion", "bash")
        self.assertEqual(bash.returncode, 0, bash.stderr)
        for typed, expected in {
            "self": "self-test",
            "config set --safety-alert-webhook ''": "on off",
            "config set --safety": "--safety-alert-webhook",
            "completion z": "zsh",
        }.items():
            with self.subTest(typed):
                shown = subprocess.run(
                    [
                        "/bin/bash",
                        "-c",
                        f'{bash.stdout}\nCOMP_WORDS=(gluetun-stack {typed})\n'
                        "COMP_CWORD=$((${#COMP_WORDS[@]} - 1))\n"
                        '_gluetun_stack; echo "${COMPREPLY[*]}"',
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(shown.stdout.strip(), expected, shown.stderr)
        for shell in ("zsh", "fish"):
            script = self._run_cli(code_dir, env, "completion", shell).stdout
            self.assertIn("self-test", script)
            if (binary := shutil.which(shell)) is None:
                continue
            with self.subTest(shell):
                parsed = subprocess.run(
                    [binary, "-n"],
                    input=script,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual((parsed.returncode, parsed.stderr), (0, ""))

    def test_status_names_the_next_step_and_an_ageing_key(self) -> None:
        _, code_dir, state_dir, env = self._cli_env()
        fresh = self._run_cli(code_dir, env, "status")
        self.assertIn("Not set up yet. Run: gluetun-stack init", fresh.stdout)

        key = state_dir / "secrets/wireguard_private_key"
        key.parent.mkdir(mode=0o700, exist_ok=True)
        key.write_text(VALID_WG_KEY)
        key.chmod(0o600)
        ready = self._run_cli(code_dir, env, "status")
        self.assertIn("Next:      Run: gluetun-stack start", ready.stdout)
        self.assertNotIn("Key: ", ready.stdout)
        # In a checkout the command isn't on PATH, so it has to be runnable as shown.
        self.assertEqual(CLI_STATUS.program_name(code_dir, code_dir), "./gluetun-stack")

        a_year_ago = time.time() - 350 * 86400
        os.utime(key, (a_year_ago, a_year_ago))
        old = self._run_cli(code_dir, env, "status")
        self.assertIn("350 days old", old.stdout)
        report = json.loads(self._run_cli(code_dir, env, "status", "--json").stdout)
        self.assertEqual(report["wireguard_key_age_days"], 350)

    def test_a_leak_asks_for_a_stop_until_one_is_confirmed(self) -> None:
        _, code_dir, state_dir, env = self._cli_env()
        for name in (".env", "secrets/wireguard_private_key"):
            path = state_dir / name
            path.parent.mkdir(mode=0o700, exist_ok=True)
            path.write_text(VALID_WG_KEY)
            path.chmod(0o600)
        saved = STATUS_REPORT.build_monitor_status(
            code_dir,
            state_dir,
            state="leak",
            pid=None,
            ready=False,
            last_exit_code=4,
            runtime_engine="",
            runtime_name="",
            vpn_mode="",
            alert_severity="leak",
            alert_message="LEAK: could not stop every container",
        )
        monitor = state_dir / ".monitor"
        monitor.mkdir(mode=0o700, exist_ok=True)
        status_file = monitor / "status.json"
        status_file.write_text(json.dumps(saved))
        status_file.chmod(0o600)

        before = self._run_cli(code_dir, env, "status")
        self.assertIn("Stop them now: gluetun-stack stop --timeout 0", before.stdout)

        STATUS_REPORT.confirm_leak_stopped(state_dir)
        after = self._run_cli(code_dir, env, "status")
        self.assertIn("State:     leak", after.stdout)
        self.assertNotIn("Stop them now", after.stdout)
        self.assertIn("gluetun-stack history", after.stdout)
        self.assertEqual(
            json.loads(status_file.read_text())["last_alert"], saved["last_alert"]
        )

        # Any other state is none of its business.
        saved["state"] = "running"
        status_file.write_text(json.dumps(saved))
        STATUS_REPORT.confirm_leak_stopped(state_dir)
        self.assertEqual(json.loads(status_file.read_text()), saved)

    def test_config_get_set_reset_and_allowlist_enforcement(self) -> None:
        root, code_dir, state_dir, env = self._cli_env()
        get_res = self._run_cli(code_dir, env, "config", "get", "--json")
        self.assertEqual(get_res.returncode, 0, get_res.stderr)
        snap = json.loads(get_res.stdout)
        self.assertEqual(snap["schema_version"], 1)
        self.assertEqual(snap["settings"]["TZ"]["value"], "UTC")
        self.assertEqual(snap["settings"]["VPN_MODE"]["value"], "port-forwarding")
        self.assertEqual(snap["settings"]["MONITOR_TICK_SECONDS"]["value"], "20")
        self.assertEqual(snap["settings"]["MONITOR_TICK_SECONDS"]["source"], "default")

        new_dl = root / "downloads-2"
        new_dl.mkdir()
        set_res = self._run_cli(
            code_dir,
            env,
            "config",
            "set",
            "--downloads",
            str(new_dl),
            "--tz",
            "Europe/Berlin",
            "--vpn-mode",
            "port-forwarding-off",
            "--countries",
            "Switzerland,Japan",
            "--ip-check-url",
            "https://ifconfig.me/ip",
            "--host-ip-check-url",
            "https://api.ipify.org",
            "--qbt-unforwarded-port",
            "51413",
            "--startup-timeout",
            "240",
            "--listen-recheck",
            "3",
            "--geoip-max-age",
            "14",
            "--monitor-tick",
            "15",
            "--monitor-min-check-interval",
            "45",
            "--monitor-backstop",
            "43200",
            "--monitor-backstop-jitter",
            "600",
            "--monitor-unhealthy-grace",
            "120",
            "--monitor-max-consecutive-unknown",
            "3",
            "--json",
        )
        self.assertEqual(set_res.returncode, 0, set_res.stdout + set_res.stderr)
        set_data = json.loads(set_res.stdout)
        self.assertTrue(set_data["requires_restart"])
        self.assertIn("VPN_MODE", set_data["updated"])
        self.assertIn("SERVER_COUNTRIES", set_data["updated"])
        self.assertEqual(stat.S_IMODE((state_dir / ".env").stat().st_mode), 0o600)

        env_text = (state_dir / ".env").read_text()
        self.assertIn("VPN_MODE=port-forwarding-off", env_text)
        self.assertIn("VPN_PORT_FORWARDING=off", env_text)
        self.assertIn("PORT_FORWARD_ONLY=off", env_text)
        self.assertIn("SECURE_CORE_ONLY=off", env_text)
        self.assertIn("SERVER_COUNTRIES=Switzerland,Japan", env_text)
        self.assertIn("QBT_UNFORWARDED_PORT=51413", env_text)

        # Forbidden security-invariant keys and invalid inputs must be rejected.
        for bad_args in (
            ("config", "set", "--monitor-disable", "1"),
            ("config", "reset", "MONITOR_DISABLE"),
            ("config", "reset", "IPV6_CHECK_URL"),
            ("config", "reset", "DOWNLOADS_PATH"),
            ("config", "set", "--ip-check-url", "http://insecure.example"),
            ("config", "set", "--qbt-unforwarded-port", "70000"),
            ("config", "set", "--tz", "Not/A_Real_Zone"),
            ("config", "set", "--countries", "Switzerland;rm -rf /"),
        ):
            with self.subTest(bad_args=bad_args):
                bad_res = self._run_cli(code_dir, env, *bad_args)
                self.assertNotEqual(bad_res.returncode, 0)

        # Reset returns keys to default values.
        reset_res = self._run_cli(
            code_dir,
            env,
            "config",
            "reset",
            "QBT_UNFORWARDED_PORT",
            "MONITOR_TICK_SECONDS",
            "--json",
        )
        self.assertEqual(reset_res.returncode, 0, reset_res.stderr)
        after_out = self._run_cli(code_dir, env, "config", "get", "--json").stdout
        after = json.loads(after_out)
        self.assertEqual(after["settings"]["QBT_UNFORWARDED_PORT"]["source"], "default")
        self.assertEqual(after["settings"]["MONITOR_TICK_SECONDS"]["value"], "20")

    def test_countries_catalog_and_mode_compatibility(self) -> None:
        _root, code_dir, state_dir, env = self._cli_env()

        # Before state/servers.json exists: built-in defaults only.
        pre_pf = json.loads(self._run_cli(code_dir, env, "countries", "--json").stdout)
        self.assertFalse(pre_pf["catalog_available"])
        self.assertEqual(len(pre_pf["defaults"]), 13)
        self.assertEqual(len(pre_pf["countries"]), 13)

        pre_sc = json.loads(
            self._run_cli(
                code_dir, env, "countries", "--mode", "secure-core", "--json"
            ).stdout
        )
        self.assertFalse(pre_sc["catalog_available"])
        self.assertEqual(len(pre_sc["defaults"]), 7)
        self.assertIn("Switzerland", pre_sc["incompatible_selected"])

        # Write a live servers.json fixture and verify counts, tiers, and checks.
        (state_dir / "state").mkdir(exist_ok=True)
        catalog = {
            "protonvpn": {
                "timestamp": 1765900000,
                "servers": [
                    {
                        "vpn": "wireguard",
                        "country": "Switzerland",
                        "port_forward": True,
                        "secure_core": False,
                    },
                    {
                        "vpn": "wireguard",
                        "country": "Switzerland",
                        "port_forward": True,
                        "secure_core": False,
                    },
                    {
                        "vpn": "wireguard",
                        "country": "Norway",
                        "port_forward": True,
                        "secure_core": True,
                    },
                    {
                        "vpn": "wireguard",
                        "country": "Japan",
                        "port_forward": True,
                        "secure_core": True,
                    },
                    {
                        "vpn": "wireguard",
                        "country": "Argentina",
                        "port_forward": True,
                        "secure_core": True,
                    },
                    {
                        "vpn": "wireguard",
                        "country": "Costa Rica",
                        "port_forward": True,
                        "secure_core": True,
                    },
                    {
                        "vpn": "wireguard",
                        "country": "Palestine, State of",
                        "port_forward": True,
                        "secure_core": True,
                    },
                ],
            }
        }
        (state_dir / "state/servers.json").write_text(json.dumps(catalog) + "\n")
        (state_dir / "state/servers.json").chmod(0o600)

        live_pf = json.loads(self._run_cli(code_dir, env, "countries", "--json").stdout)
        self.assertTrue(live_pf["catalog_available"])
        by_name = {c["name"]: c for c in live_pf["countries"]}
        self.assertEqual(by_name["Switzerland"]["server_count"], 2)
        self.assertEqual(by_name["Switzerland"]["privacy_tier"], "A")
        self.assertEqual(by_name["Switzerland"]["privacy_rank"], 1)
        self.assertEqual(by_name["Switzerland"]["routing"], "physical")
        self.assertIsNone(by_name["Switzerland"]["smart_routing_via"])
        # Mixed countries stay selectable with Smart Routing metadata;
        # Smart-Routing-only and comma-containing ISO entries are excluded.
        self.assertEqual(by_name["Argentina"]["routing"], "mixed")
        self.assertEqual(
            by_name["Argentina"]["smart_routing_via"], "United States (Miami)"
        )
        self.assertNotIn("Costa Rica", by_name)
        self.assertNotIn("Palestine, State of", by_name)
        self.assertEqual(live_pf["smart_routing_selected"], [])
        self.assertNotIn("Costa Rica", live_pf["defaults"])

        # Selecting a Smart-Routing-only country via .env/config stays accepted
        # by the catalog check, while countries --json flags it as excluded.
        set_smart = self._run_cli(
            code_dir,
            env,
            "config",
            "set",
            "--countries",
            "Switzerland,Argentina,Costa Rica",
            "--json",
        )
        self.assertEqual(set_smart.returncode, 0, set_smart.stderr)
        live_smart = json.loads(
            self._run_cli(code_dir, env, "countries", "--json").stdout
        )
        self.assertEqual(live_smart["smart_routing_selected"], ["Costa Rica"])
        self.assertIn("Costa Rica", live_smart["incompatible_selected"])

        # Partial overlap warns; zero overlap is rejected.
        partial = self._run_cli(
            code_dir,
            env,
            "config",
            "set",
            "--vpn-mode",
            "secure-core",
            "--countries",
            "Switzerland,Norway",
            "--json",
        )
        self.assertEqual(partial.returncode, 0, partial.stderr)
        partial_data = json.loads(partial.stdout)
        self.assertTrue(partial_data["warnings"])

        zero_overlap = self._run_cli(
            code_dir,
            env,
            "config",
            "set",
            "--vpn-mode",
            "secure-core",
            "--countries",
            "Switzerland",
            "--json",
        )
        self.assertNotEqual(zero_overlap.returncode, 0)

    def test_wireguard_key_status_and_rotation(self) -> None:
        root, code_dir, state_dir, env = self._cli_env()
        st_missing = json.loads(
            self._run_cli(code_dir, env, "wireguard-key", "status", "--json").stdout
        )
        self.assertFalse(st_missing["installed"])

        conf1 = root / "wg1.conf"
        conf1.write_text(f"[Interface]\nPrivateKey = {VALID_WG_KEY}\n")
        install_res = self._run_cli(
            code_dir, env, "wireguard-key", "--wg-conf", str(conf1), "--json"
        )
        self.assertEqual(install_res.returncode, 0, install_res.stderr)
        self.assertNotIn(VALID_WG_KEY, install_res.stdout + install_res.stderr)

        st_ok = json.loads(
            self._run_cli(code_dir, env, "wireguard-key", "status", "--json").stdout
        )
        self.assertTrue(st_ok["installed"])
        self.assertTrue(st_ok["permissions_ok"])

        # Replacing without --force fails; with --force succeeds.
        key2 = "B" * 43 + "="
        conf2 = root / "wg2.conf"
        conf2.write_text(f"[Interface]\nPrivateKey = {key2}\n")
        no_force = self._run_cli(
            code_dir, env, "wireguard-key", "--wg-conf", str(conf2)
        )
        self.assertNotEqual(no_force.returncode, 0)

        forced = self._run_cli(
            code_dir, env, "wireguard-key", "--wg-conf", str(conf2), "--force", "--json"
        )
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertEqual(
            (state_dir / "secrets/wireguard_private_key").read_text().strip(), key2
        )

    def test_runtime_list_and_select_with_fake_engine(self) -> None:
        root, code_dir, state_dir, env = self._cli_env()
        bin_dir = root / "bin"
        bin_dir.mkdir()
        install_fake_podman(bin_dir)
        engine = os.environ.get("TEST_CONTAINER_ENGINE", "podman")
        target = "colima" if engine == "docker" else "podman-machine-default"
        endpoint = (
            "unix:///Users/test/.colima/default/docker.sock"
            if engine == "docker"
            else "ssh://core@127.0.0.1:50000/run/user/501/podman/podman.sock"
        )
        rt_env = {
            **env,
            # Exclude Homebrew paths so Docker discovery relies on the faked
            # `docker context ls` output rather than a host `colima` binary.
            "PATH": f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin",
            "PODMAN_LOG": str(root / "engine.jsonl"),
            "FAKE_COMPOSE_CONFIG": json.dumps(EFFECTIVE_COMPOSE_CONFIG),
            "TEST_PRODUCTION_HELPERS": "1",
            "TEST_SELECTED_ENGINE": engine,
            "TEST_SELECTED_TARGET": target,
            "TEST_SELECTED_ENDPOINT": endpoint,
        }
        list_res = self._run_cli(code_dir, rt_env, "runtime", "list", "--json")
        self.assertEqual(list_res.returncode, 0, list_res.stderr)
        listed = json.loads(list_res.stdout)
        self.assertEqual(listed["schema_version"], 1)
        self.assertTrue(
            any(
                rt["engine"] == engine and rt["name"] == target
                for rt in listed["runtimes"]
            )
        )

        select_flags = (
            ("--runtime", "docker", "--context", target)
            if engine == "docker"
            else ("--runtime", "podman", "--connection", target)
        )
        sel_res = self._run_cli(
            code_dir, rt_env, "runtime", "select", *select_flags, "--json"
        )
        self.assertEqual(sel_res.returncode, 0, sel_res.stderr)
        selected = json.loads(sel_res.stdout)
        self.assertEqual(selected["engine"], engine)
        self.assertEqual(selected["name"], target)
        self.assertTrue((state_dir / ".runtime.json").is_file())

    def test_dotenv_default_helper_respects_shell_over_dotenv_over_default(
        self,
    ) -> None:
        _root, code_dir, state_dir, env = self._cli_env()
        with (state_dir / ".env").open("a", encoding="utf-8") as fh:
            fh.write("QBT_UNFORWARDED_PORT=55123\n")
            fh.write("MONITOR_TICK_SECONDS=33\n")
        probe_script = (
            f'project_dir="{code_dir}"\n'
            f'. "{code_dir}/lib/container-runtime.sh"\n'
            "stack_init_state_dir\n"
            'p1="$(stack_dotenv_default QBT_UNFORWARDED_PORT 6881)"\n'
            'p2="$(stack_dotenv_default MONITOR_TICK_SECONDS 20)"\n'
            'p3="$(stack_dotenv_default LISTEN_RECHECK_SECONDS 2)"\n'
            'printf "%s|%s|%s\\n" "$p1" "$p2" "$p3"\n'
        )
        res = subprocess.run(
            ["sh", "-eu", "-c", probe_script],
            env={**env, "MONITOR_TICK_SECONDS": "99"},
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        # QBT_UNFORWARDED_PORT from .env, MONITOR_TICK from shell, LISTEN from default
        self.assertEqual(res.stdout.strip(), "55123|99|2")

    def test_dotenv_value_rejects_symlink_and_init_quotes_spaces_and_validates_tz(
        self,
    ) -> None:
        root, code_dir, _state_dir, env = self._cli_env()
        real_env = root / "real.env"
        real_env.write_text("TZ=UTC\n")
        link_env = root / "link.env"
        link_env.symlink_to(real_env)
        with self.assertRaises((OSError, ValueError)):
            DOTENV.dotenv_value(link_env, "TZ")

        # Test init TZ injection rejection and spaced DOWNLOADS_PATH quoting.
        wg_conf = root / "proton.conf"
        wg_conf.write_text(f"[Interface]\nPrivateKey = {VALID_WG_KEY}\n")
        spaced_dl = root / "My Torrents"
        spaced_dl.mkdir()
        fresh_state = root / "fresh-state"
        fresh_env = {**env, "GLUETUN_STACK_HOME": str(fresh_state)}

        bad_tz = self._run_cli(
            code_dir,
            fresh_env,
            "init",
            "--non-interactive",
            "--runtime",
            "docker",
            "--context",
            "desktop-linux",
            "--downloads",
            str(spaced_dl),
            "--tz",
            "UTC\nMONITOR_ALERT_COMMAND=evil",
            "--wg-conf",
            str(wg_conf),
            "--skip-qbt-password",
            "--skip-dry-run",
        )
        self.assertNotEqual(bad_tz.returncode, 0)

        ok_init = self._run_cli(
            code_dir,
            fresh_env,
            "init",
            "--non-interactive",
            "--runtime",
            "docker",
            "--context",
            "desktop-linux",
            "--downloads",
            str(spaced_dl),
            "--tz",
            "Europe/Berlin",
            "--wg-conf",
            str(wg_conf),
            "--skip-qbt-password",
            "--skip-dry-run",
        )
        self.assertEqual(ok_init.returncode, 0, ok_init.stderr)
        self.assertEqual(
            DOTENV.dotenv_value(fresh_state / ".env", "DOWNLOADS_PATH"),
            str(spaced_dl.resolve()),
        )

    def test_build_monitor_status_clears_stale_vpn_fields_on_new_session_or_report(
        self,
    ) -> None:
        root, code_dir, state_dir, _env = self._cli_env()
        mon_dir = state_dir / ".monitor"
        mon_dir.mkdir(parents=True, exist_ok=True)
        (mon_dir / "status.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "state": "running",
                    "vpn": {
                        "mode": "port-forwarding",
                        "exit_ip": "203.0.113.10",
                        "country": "Switzerland",
                        "city": "Zurich",
                        "forwarded_port": 51820,
                    },
                }
            )
            + "\n"
        )
        (mon_dir / "status.json").chmod(0o600)

        starting = STATUS_REPORT.build_monitor_status(
            code_dir,
            state_dir,
            state="starting",
            pid=1234,
            ready=False,
            last_exit_code=None,
            runtime_engine="docker",
            runtime_name="desktop-linux",
            vpn_mode="port-forwarding-off",
        )
        self.assertIsNone(starting["vpn"]["exit_ip"])
        self.assertIsNone(starting["vpn"]["city"])
        self.assertIsNone(starting["vpn"]["forwarded_port"])

        report_file = root / "report.json"
        report_file.write_text(
            json.dumps(
                {
                    "timestamp": "2026-12-18T10:00:00Z",
                    "exit_ip": "203.0.113.99",
                    "proton_country": "Japan",
                    "geoip_city": None,
                    "forwarded_port": None,
                    "vpn_mode": "port-forwarding-off",
                    "webui_reachable": True,
                }
            )
            + "\n"
        )
        report_file.chmod(0o600)
        fresh = STATUS_REPORT.build_monitor_status(
            code_dir,
            state_dir,
            state="running",
            pid=1234,
            ready=True,
            last_exit_code=0,
            runtime_engine="docker",
            runtime_name="desktop-linux",
            vpn_mode="port-forwarding-off",
            checker_report_path=str(report_file),
        )
        self.assertEqual(fresh["vpn"]["country"], "Japan")
        self.assertIsNone(fresh["vpn"]["city"])
        self.assertIsNone(fresh["vpn"]["forwarded_port"])

    def test_qbt_new_conf_password_sync_leak_status_and_untrusted_launchd(
        self,
    ) -> None:
        root = self.temporary_directory()
        code_dir = root / "code"
        state_dir = root / "state"
        _install_code_bundle(code_dir)

        # 1. qBittorrent_new.conf (MigrationVersion=12) alongside MigrationVersion=8
        # main config must also be rotated and checked for password presence.
        CLI_QBT_PASSWORD.set_qbt_password(
            code_dir, state_dir, "first-password", check_running=False
        )
        conf_path = state_dir / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        new_conf = conf_path.with_name("qBittorrent_new.conf")
        new_conf.write_text(
            "[BitTorrent]\n"
            "Session\\AnonymousModeEnabled=true\n"
            "Session\\Encryption=1\n"
            "Session\\Interface=lo\n"
            "Session\\LSDEnabled=false\n\n"
            "[Meta]\nMigrationVersion=12\n\n"
            "[Network]\nPortForwardingEnabled=false\n\n"
            "[Preferences]\nConnection\\NAT-PMP=false\n\n"
            "[WebUI]\n"
            "AuthSubnetWhitelistEnabled=false\n"
            "CSRFProtection=true\n"
            "ClickjackingProtection=true\n"
            "HostHeaderValidation=true\n"
            "LocalHostAuth=false\n"
            "Port=8080\n"
            "UseUPnP=false\n"
        )
        new_conf.chmod(0o600)
        # Missing password in pending qBittorrent_new.conf marks password unconfigured.
        before = CLI_STATUS.collect_stack_status(code_dir, state_dir, probe=False)
        self.assertFalse(before["configured"]["qbt_password_set"])

        CLI_QBT_PASSWORD.set_qbt_password(
            code_dir, state_dir, "rotated-both", check_running=False
        )
        after = CLI_STATUS.collect_stack_status(code_dir, state_dir, probe=False)
        self.assertTrue(after["configured"]["qbt_password_set"])
        self.assertTrue(QBT_POLICY.qbt_password_configured(conf_path.read_text()))
        self.assertTrue(QBT_POLICY.qbt_password_configured(new_conf.read_text()))
        self.assertEqual(QBT_POLICY.qbt_config_problems(new_conf.read_text()), [])

        # 2. Leak state never retains leaked exit_ip; degraded sets reachable=False.
        report_file = root / "leak-report.json"
        report_file.write_text(
            json.dumps({"exit_ip": "198.51.100.10", "webui_reachable": True}) + "\n"
        )
        report_file.chmod(0o600)
        leak_st = STATUS_REPORT.build_monitor_status(
            code_dir,
            state_dir,
            state="leak",
            pid=1234,
            ready=True,
            last_exit_code=3,
            runtime_engine="docker",
            runtime_name="colima",
            vpn_mode="port-forwarding",
            checker_report_path=str(report_file),
        )
        self.assertIsNone(leak_st["vpn"]["exit_ip"])
        self.assertFalse(leak_st["webui"]["reachable"])

        degraded_st = STATUS_REPORT.build_monitor_status(
            code_dir,
            state_dir,
            state="degraded",
            pid=1234,
            ready=True,
            last_exit_code=1,
            runtime_engine="docker",
            runtime_name="colima",
            vpn_mode="port-forwarding",
            checker_report_path=str(report_file),
        )
        self.assertFalse(degraded_st["webui"]["reachable"])

        # 3. LaunchAgent refuses ~/Downloads and reads PODMAN_COMPOSE_PROVIDER.
        downloads_bundle = (
            Path.home() / "Downloads/Gluetun Stack.app/Contents/Resources/stack"
        )
        with self.assertRaises(ValueError):
            CLI_LAUNCHD.build_launchd_plist(
                downloads_bundle, state_dir, "/usr/bin/python3"
            )

        (state_dir / ".env").write_text(
            "DOWNLOADS_PATH=/tmp\nPODMAN_COMPOSE_PROVIDER=/opt/homebrew/bin/docker-compose\n"
        )
        (state_dir / ".env").chmod(0o600)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PODMAN_COMPOSE_PROVIDER", None)
            plist_obj = CLI_LAUNCHD.build_launchd_plist(
                code_dir, state_dir, "/usr/bin/python3"
            )
        self.assertEqual(
            plist_obj["EnvironmentVariables"].get("PODMAN_COMPOSE_PROVIDER"),
            "/opt/homebrew/bin/docker-compose",
        )

        # 4. Reserved ports and non-public HTTPS echo URLs are rejected by config.
        for bad_key, bad_val in (
            ("QBT_UNFORWARDED_PORT", "8080"),
            ("IP_CHECK_URL", "https://127.0.0.1/ip"),
            ("HOST_IP_CHECK_URL", "@".join(("https://user:pass", "api.ipify.org/"))),
        ):
            with self.assertRaises(ValueError):
                CLI_SETTINGS.validate_config_value(
                    bad_key, bad_val, code_dir=code_dir, state_dir=state_dir
                )

        # 5. Non-normalized /Volumes traversal and active-monitor key replacement fail.
        self.assertTrue(
            CLI_LAUNCHD.is_untrusted_code_location(
                Path("/Applications/../Volumes/Gluetun Stack/Gluetun Stack.app")
            )
        )
        wg_conf = root / "rotate.conf"
        wg_conf.write_text(f"[Interface]\nPrivateKey = {VALID_WG_KEY}\n")
        wg_conf.chmod(0o600)
        with (
            patch.object(
                CLI_ENGINE,
                "assert_monitor_and_checker_inactive",
                side_effect=ValueError("a monitor or checker is still active"),
            ),
            self.assertRaises(ValueError),
        ):
            CLI_WIREGUARD_KEY.manage_wireguard_key(
                state_dir,
                ["--wg-conf", str(wg_conf), "--force"],
                code_dir=code_dir,
            )

        # 6. Unconfigured rootful Podman default does not block Docker selection.
        docker_state = root / "docker-select-state"
        docker_state.mkdir()

        def fake_resolve(engine, name, **_kwargs):
            if engine == "docker" and name == "desktop-linux":
                return 0, "unix:///tmp/desktop-linux.sock", ""
            if engine == "podman" and name == "podman-machine-default":
                return 0, "ssh://root@127.0.0.1:5555/run/podman/podman.sock", ""
            return 3, "", ""

        real_run_bounded = PROCESS.run_bounded

        def fake_bounded(cmd, *args, **kwargs):
            if cmd[0] == "podman" and "info" in cmd:
                return 0, b"false\n"
            if cmd[0] == "docker" and "info" in cmd:
                return 0, b"linux\n"
            if cmd[0] == "docker" and "version" in cmd:
                return 0, b"28.1.0\n"
            return real_run_bounded(cmd, *args, **kwargs)

        with (
            patch.object(shutil, "which", return_value="/usr/bin/podman"),
            patch.object(
                CLI_RUNTIME, "resolve_live_endpoint", side_effect=fake_resolve
            ),
            patch.object(CLI_RUNTIME, "run_bounded", side_effect=fake_bounded),
            patch.object(CLI_RUNTIME, "cmd_compose_ready", return_value=0),
        ):
            rc = CLI_RUNTIME.manage_runtime(
                code_dir,
                docker_state,
                ["select", "--runtime", "docker", "--context", "desktop-linux"],
            )
        self.assertEqual(rc, 0)
        saved_rt = RUNTIME.runtime_load(docker_state / ".runtime.json")
        self.assertIsNotNone(saved_rt)
        assert saved_rt is not None
        self.assertEqual(saved_rt["engine"], "docker")
        self.assertEqual(saved_rt["name"], "desktop-linux")

    def test_proxy_config_cli_run_and_redacted_status(self) -> None:
        _root, code_dir, state_dir, env = self._cli_env()

        # 1. Enable proxy + custom port via `config set`, generating secrets.
        set_res = self._run_cli(
            code_dir, env, "config", "set", "--proxy", "on", "--proxy-port", "8895"
        )
        self.assertEqual(set_res.returncode, 0, set_res.stderr)
        self.assertEqual(
            DOTENV.dotenv_value(state_dir / ".env", "VPN_PROXY_ENABLED"), "1"
        )
        self.assertEqual(
            DOTENV.dotenv_value(state_dir / ".env", "VPN_PROXY_PORT"), "8895"
        )
        user1, pass1 = VPN_PROXY.read_proxy_client_credentials(state_dir)

        # Reject port collision with QBT_UNFORWARDED_PORT and invalid vpn-only + off.
        clash = self._run_cli(
            code_dir, env, "config", "set", "--unforwarded-port", "8895"
        )
        self.assertNotEqual(clash.returncode, 0)
        bad_combo = self._run_cli(
            code_dir, env, "config", "set", "--profile", "vpn-only", "--proxy", "off"
        )
        self.assertNotEqual(bad_combo.returncode, 0)

        # Switching to vpn-only auto-enables proxy and leaves port-forwarding.
        with (state_dir / ".env").open("a", encoding="utf-8") as fh:
            fh.write("VPN_MODE=port-forwarding\n")
        vpn_only_res = self._run_cli(
            code_dir, env, "config", "set", "--profile", "vpn-only"
        )
        self.assertEqual(vpn_only_res.returncode, 0, vpn_only_res.stderr)
        self.assertEqual(
            DOTENV.dotenv_value(state_dir / ".env", "STACK_PROFILE"), "vpn-only"
        )
        self.assertEqual(
            DOTENV.dotenv_value(state_dir / ".env", "VPN_MODE"),
            "port-forwarding-off",
        )

        # 2. `proxy status --json` and `status --json` must NEVER expose password.
        p_status = self._run_cli(code_dir, env, "proxy", "status", "--json")
        self.assertEqual(p_status.returncode, 0, p_status.stderr)
        self.assertNotIn(pass1, p_status.stdout)
        p_payload = json.loads(p_status.stdout)
        self.assertTrue(p_payload["enabled"])
        self.assertEqual(p_payload["port"], 8895)
        self.assertTrue(p_payload["credentials_configured"])

        s_status = self._run_cli(code_dir, env, "status", "--json")
        self.assertEqual(s_status.returncode, 0, s_status.stderr)
        self.assertNotIn(pass1, s_status.stdout)
        s_payload = json.loads(s_status.stdout)
        self.assertEqual(s_payload["profile"], "vpn-only")
        self.assertTrue(s_payload["proxy"]["enabled"])
        self.assertEqual(s_payload["proxy"]["port"], 8895)

        # 3. `proxy url` and `proxy env` embed client credentials; `container-example`
        # stays redacted.
        p_url = self._run_cli(code_dir, env, "proxy", "url")
        self.assertEqual(p_url.returncode, 0, p_url.stderr)
        expected_url = f"http://{user1}:{pass1}@127.0.0.1:8895"
        self.assertEqual(p_url.stdout.strip(), expected_url)

        p_env = self._run_cli(code_dir, env, "proxy", "env")
        self.assertEqual(p_env.returncode, 0, p_env.stderr)
        self.assertIn(f"HTTP_PROXY={expected_url}", p_env.stdout)
        self.assertIn(f"HTTPS_PROXY={expected_url}", p_env.stdout)
        self.assertIn(f"ALL_PROXY={expected_url}", p_env.stdout)
        self.assertIn("NO_PROXY=''", p_env.stdout)

        p_ex = self._run_cli(code_dir, env, "proxy", "container-example")
        self.assertEqual(p_ex.returncode, 0, p_ex.stderr)
        self.assertIn("gluetun-vpn-clients", p_ex.stdout)
        self.assertIn("vpn-proxy:8888", p_ex.stdout)
        self.assertNotIn(pass1, p_ex.stdout)

        # 4. `proxy rotate-credentials` replaces all four secrets.
        rot = self._run_cli(code_dir, env, "proxy", "rotate-credentials")
        self.assertEqual(rot.returncode, 0, rot.stderr)
        user2, pass2 = VPN_PROXY.read_proxy_client_credentials(state_dir)
        self.assertNotEqual(user2, user1)
        self.assertNotEqual(pass2, pass1)

        # 5. `run` fails closed when stack is stopped, then injects proxy env when
        # monitor is running + ready and an ephemeral loopback proxy answers.
        refused = self._run_cli(
            code_dir, env, "run", "--", sys.executable, "-c", "print('ran')"
        )
        self.assertNotEqual(refused.returncode, 0)
        self.assertNotIn("ran", refused.stdout)

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            live_port = listener.getsockname()[1]

            port_res = self._run_cli(
                code_dir, env, "config", "set", "--proxy-port", str(live_port)
            )
            self.assertEqual(port_res.returncode, 0, port_res.stderr)

            # Spawn a child process holding the POSIX monitor.guard lock and
            # write matching .monitor/lock/ready + status.json.
            mon_dir = state_dir / ".monitor"
            lock_dir = mon_dir / "lock"
            lock_dir.mkdir(parents=True, exist_ok=True)
            guard_path = mon_dir / "monitor.guard"
            guard_path.write_text("")
            guard_path.chmod(0o600)
            locked_flag = mon_dir / "locked"
            holder_code = (
                "import fcntl, pathlib, time\n"
                f"f = open({str(guard_path)!r}, 'r+b')\n"
                "fcntl.lockf(f.fileno(), fcntl.LOCK_EX)\n"
                f"pathlib.Path({str(locked_flag)!r}).write_text('ok')\n"
                "time.sleep(60)\n"
            )
            mon_proc = subprocess.Popen(
                [sys.executable, "-c", holder_code],
                cwd=state_dir,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.addCleanup(mon_proc.wait)
            self.addCleanup(mon_proc.kill)
            import time

            deadline = time.monotonic() + 5
            while not locked_flag.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(locked_flag.exists())
            (lock_dir / "ready").write_text("ready\n")
            (lock_dir / "ready").chmod(0o600)
            (mon_dir / "status.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "state": "running",
                        "profile": "vpn-only",
                        "proxy": {
                            "enabled": True,
                            "port": live_port,
                            "healthy": True,
                        },
                        "monitor": {
                            "pid": mon_proc.pid,
                            "running": True,
                            "ready": True,
                        },
                    }
                )
                + "\n"
            )
            (mon_dir / "status.json").chmod(0o600)

            probe_code = (
                "import json, os; "
                "print(json.dumps({k: os.environ.get(k) for k in "
                "('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY')}))"
            )
            run_res = self._run_cli(
                code_dir, env, "run", "--", sys.executable, "-c", probe_code
            )
            self.assertEqual(run_res.returncode, 0, run_res.stderr)
            injected = json.loads(run_res.stdout)
            expected_live_url = f"http://{user2}:{pass2}@127.0.0.1:{live_port}"
            self.assertEqual(injected["HTTP_PROXY"], expected_live_url)
            self.assertEqual(injected["HTTPS_PROXY"], expected_live_url)
            self.assertEqual(injected["ALL_PROXY"], expected_live_url)
            self.assertEqual(injected["NO_PROXY"], "")

    def test_config_auto_start_vm_and_status_exposure(self) -> None:
        _root, code_dir, _state_dir, env = self._cli_env()

        set_res = self._run_cli(
            code_dir,
            env,
            "config",
            "set",
            "--auto-start-vm",
            "on",
            "--vm-start-timeout",
            "90",
            "--json",
        )
        self.assertEqual(set_res.returncode, 0, set_res.stderr)
        set_payload = json.loads(set_res.stdout)
        self.assertFalse(set_payload["requires_restart"])
        self.assertEqual(
            set(set_payload["updated"]),
            {"AUTO_START_VM", "VM_START_TIMEOUT_SECONDS"},
        )

        get_res = self._run_cli(code_dir, env, "config", "get", "--json")
        self.assertEqual(get_res.returncode, 0, get_res.stderr)
        snap = json.loads(get_res.stdout)
        self.assertEqual(snap["settings"]["AUTO_START_VM"]["value"], "1")
        self.assertEqual(snap["settings"]["VM_START_TIMEOUT_SECONDS"]["value"], "90")

        status_res = self._run_cli(code_dir, env, "status", "--json")
        self.assertEqual(status_res.returncode, 0, status_res.stderr)
        status = json.loads(status_res.stdout)
        self.assertEqual(status["config"]["auto_start_vm"], "1")

        reset_res = self._run_cli(
            code_dir,
            env,
            "config",
            "reset",
            "AUTO_START_VM",
            "VM_START_TIMEOUT_SECONDS",
            "--json",
        )
        self.assertEqual(reset_res.returncode, 0, reset_res.stderr)
        snap2 = json.loads(
            self._run_cli(code_dir, env, "config", "get", "--json").stdout
        )
        self.assertEqual(snap2["settings"]["AUTO_START_VM"]["value"], "0")
        self.assertEqual(snap2["settings"]["VM_START_TIMEOUT_SECONDS"]["value"], "120")


class DiagnoseAndUpgradeTests(ScriptTestCase):
    """Offline regression tests for `diagnose` and `upgrade-images`."""

    def _run_cli(
        self, code_dir: Path, env: dict[str, str], *args: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(code_dir / "gluetun-stack"), *args],
            cwd=code_dir,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

    def _setup_project(
        self,
        *,
        running: bool = False,
        profile: str = "full",
        proxy_enabled: bool = False,
        extra_env: dict[str, str] | None = None,
    ) -> tuple[Path, Path, dict[str, str], Path]:
        root = self.temporary_directory()
        project = root / "project"
        _install_code_bundle(project)
        fake_bin = root / "bin"
        fake_bin.mkdir()
        install_fake_podman(fake_bin)
        install_fake_runtime_curl(fake_bin)
        downloads = root / "downloads"
        downloads.mkdir(exist_ok=True)
        (project / ".env").write_text(
            f"DOWNLOADS_PATH={downloads}\n"
            "TZ=UTC\n"
            f"STACK_PROFILE={profile}\n"
            f"VPN_PROXY_ENABLED={'1' if proxy_enabled else '0'}\n"
            "VPN_MODE=port-forwarding\n"
            "VPN_PORT_FORWARDING=on\n"
            "PORT_FORWARD_ONLY=on\n"
            "SECURE_CORE_ONLY=off\n"
            "SERVER_COUNTRIES=Switzerland\n"
        )
        (project / ".env").chmod(0o600)
        engine = os.environ.get("TEST_CONTAINER_ENGINE", "podman")
        target = "colima" if engine == "docker" else "podman-machine-default"
        endpoint = (
            "unix:///tmp/colima.sock"
            if engine == "docker"
            else "ssh://user@127.0.0.1:5555/run/user/501/podman/podman.sock"
        )
        runtime_record = {
            "engine": engine,
            "name": target,
            "endpoint": endpoint,
        }
        (project / ".runtime.json").write_text(json.dumps(runtime_record) + "\n")
        (project / ".runtime.json").chmod(0o600)

        img_state = root / "images.json"
        img_state.write_text(
            json.dumps(
                {
                    "docker.io/qmcgaw/gluetun:latest": {
                        "id": "sha256:gluetun-old",
                        "digests": ["docker.io/qmcgaw/gluetun@sha256:" + "a" * 64],
                    },
                    "docker.io/qbittorrentofficial/qbittorrent-nox:latest": {
                        "id": "sha256:qbt-old",
                        "digests": [
                            "docker.io/qbittorrentofficial/qbittorrent-nox@sha256:"
                            + "b" * 64
                        ],
                    },
                    "docker.io/library/python:3-alpine": {
                        "id": "sha256:py-old",
                        "digests": ["docker.io/library/python@sha256:" + "c" * 64],
                    },
                }
            )
        )
        services_cfg: dict[str, object] = {
            "gluetun": {
                "image": "docker.io/qmcgaw/gluetun:latest",
                "environment": {
                    "VPN_PORT_FORWARDING": "on",
                    "PORT_FORWARD_ONLY": "on",
                    "SECURE_CORE_ONLY": "off",
                    "SERVER_COUNTRIES": "Switzerland",
                },
            },
        }
        ps_rows: list[dict[str, str]] = []
        if profile == "full":
            services_cfg["qbittorrent"] = {
                "image": "docker.io/qbittorrentofficial/qbittorrent-nox:latest",
            }
            services_cfg["trackers-sync"] = {
                "image": "docker.io/qmcgaw/gluetun:latest",
            }
            if running:
                ps_rows.extend(
                    [
                        {
                            "ID": "gluetun-id",
                            "Service": "gluetun",
                            "State": "running",
                            "Image": "docker.io/qmcgaw/gluetun:latest",
                            "Labels": "com.docker.compose.oneoff=False",
                        },
                        {
                            "ID": "qbt-id",
                            "Service": "qbittorrent",
                            "State": "running",
                            "Image": (
                                "docker.io/qbittorrentofficial/qbittorrent-nox:latest"
                            ),
                            "Labels": "com.docker.compose.oneoff=False",
                        },
                        {
                            "ID": "sync-id",
                            "Service": "trackers-sync",
                            "State": "running",
                            "Image": "docker.io/qmcgaw/gluetun:latest",
                            "Labels": "com.docker.compose.oneoff=False",
                        },
                    ]
                )
        elif running:
            ps_rows.append(
                {
                    "ID": "gluetun-id",
                    "Service": "gluetun",
                    "State": "running",
                    "Image": "docker.io/qmcgaw/gluetun:latest",
                    "Labels": "com.docker.compose.oneoff=False",
                }
            )
        if proxy_enabled or profile == "vpn-only":
            services_cfg["vpn-proxy"] = {
                "image": "docker.io/library/python:3-alpine",
            }
            if running:
                ps_rows.append(
                    {
                        "ID": "proxy-id",
                        "Service": "vpn-proxy",
                        "State": "running",
                        "Image": "docker.io/library/python:3-alpine",
                        "Labels": "com.docker.compose.oneoff=False",
                    }
                )
        env = {
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "GLUETUN_STACK_PYTHON": str(fake_bin / "python3"),
            "PODMAN_LOG": str(root / "engine.jsonl"),
            "MONITOR_DISABLE": "1",
            "FAKE_IMAGE_STATE_FILE": str(img_state),
            "FAKE_COMPOSE_CONFIG": json.dumps({"services": services_cfg}),
            "FAKE_COMPOSE_PS_ROWS": json.dumps(ps_rows),
        }
        if not running:
            env["FAKE_PS_MISSING"] = "1"
            env["FAKE_COMPOSE_PROJECT_CONTAINERS"] = ""
            env["FAKE_CONTAINER_RUNNING"] = "false"
            env["FAKE_GLUETUN_RUNNING"] = "false"
        else:
            env["FAKE_COMPOSE_PROJECT_CONTAINERS"] = "\n".join(
                row["ID"] for row in ps_rows
            )
            env["FAKE_CONTAINER_RUNNING"] = "true"
            env["FAKE_GLUETUN_RUNNING"] = "true"
        if extra_env:
            env.update(extra_env)
        return root, project, env, img_state

    def test_diagnose_redacts_secrets_paths_cookies_and_ips(self) -> None:
        root, project, env, _ = self._setup_project(running=False)
        wg_key = "a" * 43 + "="
        proxy_user = "proxyuser_synthetic_99"
        proxy_pass = "proxypass_synthetic_secret_42"  # noqa: S105
        webhook_token = "whsec_super_secret_token_7890"  # noqa: S105
        custom_secret = "custom_dotenv_secret_value_123"  # noqa: S105
        pbkdf2_raw = "SALT1234567890:HASHabcdef1234567890"
        sid_val = "SIDsecretCookieValue98765"
        basic_tok = "cHJveHl1c2VyOnByb3h5cGFzcw=="
        synthetic_user = "alice_synthetic"
        public_v4_a = "203.0.113.42"
        public_v4_b = "198.51.100.7"
        public_v4_c = "89.12.34.56"
        public_v6_a = "2001:db8::42"
        public_v6_b = "2606:4700:4700::1111"

        secrets_dir = project / "secrets"
        secrets_dir.mkdir(mode=0o700, exist_ok=True)
        (secrets_dir / "wireguard_private_key").write_text(wg_key + "\n")
        (secrets_dir / "wireguard_private_key").chmod(0o600)
        (secrets_dir / "proxy_client_user").write_text(proxy_user + "\n")
        (secrets_dir / "proxy_client_user").chmod(0o600)
        (secrets_dir / "proxy_client_password").write_text(proxy_pass + "\n")
        (secrets_dir / "proxy_client_password").chmod(0o600)

        env_file = project / ".env"
        custom_echo_host = "private-echo.example.test"
        env_file.write_text(
            env_file.read_text()
            + f'\nMONITOR_ALERT_COMMAND="curl https://hooks.example.test/x?token={webhook_token}"\n'
            + f'CUSTOM_PRIVATE_TOKEN="{custom_secret}"\n'
            + f'HOST_IP_CHECK_URL="https://{custom_echo_host}/ip"\n'
            + 'IP_CHECK_URL="https://api.ipify.org"\n'
        )

        qbt_conf = project / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        qbt_conf.parent.mkdir(parents=True, exist_ok=True)
        qbt_conf.write_text(
            "[Preferences]\n"
            f"WebUI\\Password_PBKDF2=@ByteArray({pbkdf2_raw})\n"
            "WebUI\\LocalHostAuth=false\n"
        )
        qbt_conf.chmod(0o600)

        mon_dir = project / ".monitor"
        mon_dir.mkdir(mode=0o700, exist_ok=True)
        (mon_dir / "monitor.log").write_text(
            f"2026-12-20T10:00:00Z leaked key={wg_key} pw={proxy_pass}\n"
            f"2026-12-20T10:00:01Z Proxy-Authorization: Basic {basic_tok}\n"
            f"2026-12-20T10:00:02Z Set-Cookie: SID={sid_val}; HttpOnly\n"
            f"2026-12-20T10:00:03Z path /Users/{synthetic_user}/Downloads/secret\n"
            f"2026-12-20T10:00:04Z exit={public_v4_a} host={public_v4_b} "
            f"dns={public_v4_c} v6={public_v6_a} cf={public_v6_b}\n"
            "2026-12-20T10:00:05Z loopback 127.0.0.1:8080 ok\n"
        )

        forbidden = [
            wg_key,
            proxy_user,
            proxy_pass,
            webhook_token,
            custom_secret,
            pbkdf2_raw,
            sid_val,
            basic_tok,
            synthetic_user,
            public_v4_a,
            public_v4_b,
            public_v4_c,
            public_v6_a,
            public_v6_b,
            custom_echo_host,
        ]

        txt_res = self._run_cli(project, env, "diagnose")
        self.assertEqual(txt_res.returncode, 0, txt_res.stderr)
        for item in forbidden:
            self.assertNotIn(item, txt_res.stdout)
        self.assertIn("127.0.0.1", txt_res.stdout)
        self.assertIn("IPs redacted: True", txt_res.stdout)

        json_res = self._run_cli(project, env, "diagnose", "--json")
        self.assertEqual(json_res.returncode, 0, json_res.stderr)
        for item in forbidden:
            self.assertNotIn(item, json_res.stdout)
        parsed = json.loads(json_res.stdout)
        self.assertTrue(parsed["metadata"]["ips_redacted"])
        self.assertEqual(parsed["config"]["env"]["extra_env_keys_count"], 1)
        self.assertEqual(
            parsed["config"]["env"]["keys"]["MONITOR_ALERT_COMMAND"],
            "<REDACTED_SET>",
        )
        self.assertEqual(
            parsed["config"]["env"]["keys"]["HOST_IP_CHECK_URL"],
            "<CUSTOM_HTTPS_URL>",
        )
        self.assertEqual(
            parsed["config"]["env"]["keys"]["IP_CHECK_URL"],
            "https://api.ipify.org",
        )

        # --output writes mode 0600 and refuses symlinks.
        out_file = root / "diag.txt"
        out_res = self._run_cli(project, env, "diagnose", "--output", str(out_file))
        self.assertEqual(out_res.returncode, 0, out_res.stderr)
        self.assertEqual(stat.S_IMODE(out_file.stat().st_mode), 0o600)
        out_text = out_file.read_text()
        for item in forbidden:
            self.assertNotIn(item, out_text)

        link_path = root / "diag-link.txt"
        link_path.symlink_to(out_file)
        sym_res = self._run_cli(project, env, "diagnose", "--output", str(link_path))
        self.assertNotEqual(sym_res.returncode, 0)

        # --include-ips warns and keeps secrets/paths strictly redacted.
        inc_res = self._run_cli(project, env, "diagnose", "--include-ips")
        self.assertEqual(inc_res.returncode, 0, inc_res.stderr)
        self.assertIn("WARNING: --include-ips was enabled", inc_res.stdout)
        self.assertIn(public_v4_a, inc_res.stdout)
        for secret in [
            wg_key,
            proxy_user,
            proxy_pass,
            webhook_token,
            custom_secret,
            pbkdf2_raw,
            sid_val,
            basic_tok,
            synthetic_user,
        ]:
            self.assertNotIn(secret, inc_res.stdout)

    def test_diagnose_check_skips_when_stopped(self) -> None:
        _root, project, env, _ = self._setup_project(running=False)
        res = self._run_cli(project, env, "diagnose", "--check", "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertFalse(data["check"]["ran"])
        self.assertEqual(data["check"]["reason"], "stack is not running")

    def test_upgrade_images_stopped_pulls_without_starting(self) -> None:
        pull_updates = {
            "docker.io/qmcgaw/gluetun:latest": {
                "id": "sha256:gluetun-new",
                "digests": ["docker.io/qmcgaw/gluetun@sha256:" + "d" * 64],
            }
        }
        _root, project, env, _ = self._setup_project(
            running=False,
            extra_env={"FAKE_PULL_UPDATES": json.dumps(pull_updates)},
        )
        res = self._run_cli(project, env, "upgrade-images", "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data["status"], "pulled")
        self.assertFalse(data["was_running"])
        gluetun_entry = next(i for i in data["images"] if "gluetun" in i["image"])
        self.assertTrue(gluetun_entry["changed"])
        self.assertEqual(gluetun_entry["before_id"], "sha256:gluetun-old")
        self.assertEqual(gluetun_entry["after_id"], "sha256:gluetun-new")

    def test_upgrade_images_running_up_to_date_skips_restart(self) -> None:
        _root, project, env, _ = self._setup_project(
            running=True,
            extra_env={
                "FAKE_CONTAINER_IMAGES": json.dumps(
                    {
                        "gluetun-id": "sha256:gluetun-old",
                        "qbt-id": "sha256:qbt-old",
                        "sync-id": "sha256:gluetun-old",
                    }
                ),
            },
        )
        res = self._run_cli(project, env, "upgrade-images", "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data["status"], "up_to_date")
        self.assertTrue(data["was_running"])
        self.assertFalse(any(i["changed"] for i in data["images"]))

    def test_upgrade_images_running_success_and_rollback_paths(self) -> None:

        pull_updates = {
            "docker.io/qbittorrentofficial/qbittorrent-nox:latest": {
                "id": "sha256:qbt-new",
                "digests": [
                    "docker.io/qbittorrentofficial/qbittorrent-nox@sha256:" + "e" * 64
                ],
            }
        }
        _root, project, env, img_state = self._setup_project(
            running=True,
            extra_env={
                "FAKE_PULL_UPDATES": json.dumps(pull_updates),
                "FAKE_CONTAINER_IMAGES": json.dumps(
                    {
                        "gluetun-id": "sha256:gluetun-old",
                        "qbt-id": "sha256:qbt-old",
                        "sync-id": "sha256:gluetun-old",
                    }
                ),
            },
        )
        qbt_conf = project / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        qbt_conf.parent.mkdir(parents=True, exist_ok=True)
        original_conf = (
            "[Meta]\nMigrationVersion=8\n[Preferences]\nWebUI\\LocalHostAuth=false\n"
        )
        qbt_conf.write_text(original_conf)
        qbt_conf.chmod(0o600)

        start_calls: list[int] = []
        orig_stream = CLI_RESTART.stream_lifecycle_script

        def fake_stream(
            script_path: Path, args: list[str], **kwargs: object
        ) -> tuple[int, str]:
            if script_path.name == "start-stack.sh":
                start_calls.append(1)
                if len(start_calls) == 1:
                    # Simulate failed qBittorrent migration mutating config.
                    qbt_conf.write_text("[Meta]\nMigrationVersion=99\nBROKEN\n")
                    return 1, "FAIL: qBittorrent_new.conf migration error\n"
                return 0, "PASS: stack started and passed live check\n"
            if script_path.name == "stop-stack.sh":
                return 0, "PASS: stack stopped\n"
            return orig_stream(script_path, args, **kwargs)  # type: ignore[arg-type]

        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                CLI_UPGRADE, "stream_lifecycle_script", side_effect=fake_stream
            ),
        ):
            rc, result = CLI_UPGRADE.upgrade_images(project, project, pull_only=False)

        self.assertEqual(rc, 1)
        self.assertEqual(result["status"], "rolled_back")
        self.assertTrue(result["rollback"]["attempted"])
        self.assertTrue(result["rollback"]["tags_restored"])
        self.assertTrue(result["rollback"]["config_restored"])
        self.assertTrue(result["rollback"]["verified_running"])
        self.assertEqual(result["failure"]["category"], "qbt_config_migration")
        # Image tag rolled back to old image ID.
        final_db = json.loads(img_state.read_text())
        self.assertEqual(
            final_db["docker.io/qbittorrentofficial/qbittorrent-nox:latest"]["id"],
            "sha256:qbt-old",
        )
        # qBittorrent.conf restored atomically at mode 0600.
        self.assertEqual(qbt_conf.read_text(), original_conf)
        self.assertEqual(stat.S_IMODE(qbt_conf.stat().st_mode), 0o600)

    def test_upgrade_images_double_failure_reports_failed(self) -> None:

        pull_updates = {
            "docker.io/qmcgaw/gluetun:latest": {
                "id": "sha256:gluetun-new",
                "digests": ["docker.io/qmcgaw/gluetun@sha256:" + "f" * 64],
            }
        }
        _root, project, env, _ = self._setup_project(
            running=True,
            extra_env={
                "FAKE_PULL_UPDATES": json.dumps(pull_updates),
                "FAKE_CONTAINER_IMAGES": json.dumps(
                    {
                        "gluetun-id": "sha256:gluetun-old",
                        "qbt-id": "sha256:qbt-old",
                        "sync-id": "sha256:gluetun-old",
                    }
                ),
            },
        )
        orig_stream = CLI_RESTART.stream_lifecycle_script

        def fake_stream(
            script_path: Path, args: list[str], **kwargs: object
        ) -> tuple[int, str]:
            if script_path.name == "start-stack.sh":
                return 1, "FAIL: control server check returned 200\n"
            if script_path.name == "stop-stack.sh":
                return 0, "PASS: stack stopped\n"
            return orig_stream(script_path, args, **kwargs)  # type: ignore[arg-type]

        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                CLI_UPGRADE, "stream_lifecycle_script", side_effect=fake_stream
            ),
        ):
            rc, result = CLI_UPGRADE.upgrade_images(project, project, pull_only=False)

        self.assertEqual(rc, 1)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["rollback"]["attempted"])
        self.assertFalse(result["rollback"]["verified_running"])
        self.assertEqual(result["failure"]["category"], "gluetun_control_server")

    def test_upgrade_images_lock_contention_and_pull_failure(self) -> None:
        _root, project, env, _ = self._setup_project(
            running=True,
            extra_env={"FAKE_PULL_EXIT": "1"},
        )
        # Pull failure leaves running stack untouched.
        pull_res = self._run_cli(project, env, "upgrade-images", "--json")
        self.assertEqual(pull_res.returncode, 1)
        pull_data = json.loads(pull_res.stdout)
        self.assertEqual(pull_data["status"], "failed")
        self.assertEqual(pull_data["failure"]["stage"], "pull")
        self.assertFalse(pull_data["rollback"]["attempted"])

        # Busy lifecycle.guard fails immediately.
        mon_dir = project / ".monitor"
        mon_dir.mkdir(mode=0o700, exist_ok=True)
        guard_path = mon_dir / "lifecycle.guard"
        guard_path.touch(mode=0o600)
        with guard_path.open("r+") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock_res = self._run_cli(project, env, "upgrade-images", "--json")
            self.assertEqual(lock_res.returncode, 1)
            lock_data = json.loads(lock_res.stdout)
            self.assertEqual(lock_data["failure"]["category"], "lock_contention")

    def test_diagnose_check_running_forces_show_ips_off(self) -> None:
        _root, project, env, _ = self._setup_project(running=True)
        mon_dir = project / ".monitor"
        mon_dir.mkdir(mode=0o700, exist_ok=True)
        status_file = mon_dir / "status.json"
        original_status = '{"state":"running","sentinel":true}\n'
        status_file.write_text(original_status)
        status_file.chmod(0o600)

        fake_check = project / "check-connection.sh"
        write_executable(
            fake_check,
            "#!/bin/sh\n"
            'printf "SHOW_IPS=%s\\n" "${SHOW_IPS:-unset}"\n'
            'printf "VPN exit IP: 203.0.113.55\\n"\n'
            "exit 0\n",
        )
        env["SHOW_IPS"] = "1"
        res = self._run_cli(project, env, "diagnose", "--check", "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["check"]["ran"])
        self.assertEqual(data["check"]["verdict"], "pass")
        self.assertEqual(data["check"]["exit_code"], 0)
        joined = "\n".join(data["check"]["lines"])
        self.assertIn("SHOW_IPS=0", joined)
        self.assertNotIn("203.0.113.55", joined)
        self.assertEqual(status_file.read_text(), original_status)

    def test_upgrade_images_running_vpn_only_succeeds(self) -> None:

        pull_updates = {
            "docker.io/library/python:3-alpine": {
                "id": "sha256:py-new",
                "digests": ["docker.io/library/python@sha256:" + "9" * 64],
            }
        }
        _root, project, env, _ = self._setup_project(
            running=True,
            profile="vpn-only",
            proxy_enabled=True,
            extra_env={
                "FAKE_PULL_UPDATES": json.dumps(pull_updates),
                "FAKE_CONTAINER_IMAGES": json.dumps(
                    {
                        "gluetun-id": "sha256:gluetun-old",
                        "proxy-id": "sha256:py-old",
                    }
                ),
            },
        )
        calls: list[str] = []
        orig_stream = CLI_RESTART.stream_lifecycle_script

        def fake_stream(
            script_path: Path, args: list[str], **kwargs: object
        ) -> tuple[int, str]:
            calls.append(script_path.name)
            if script_path.name == "stop-stack.sh":
                return 0, "PASS: stack stopped\n"
            if script_path.name == "start-stack.sh":
                return 0, "PASS: stack started and verified\n"
            return orig_stream(script_path, args, **kwargs)  # type: ignore[arg-type]

        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                CLI_UPGRADE, "stream_lifecycle_script", side_effect=fake_stream
            ),
        ):
            rc, result = CLI_UPGRADE.upgrade_images(project, project, pull_only=False)

        self.assertEqual(rc, 0)
        self.assertEqual(result["status"], "upgraded")
        self.assertEqual(result["profile"], "vpn-only")
        self.assertEqual(calls, ["stack-compose.sh", "stop-stack.sh", "start-stack.sh"])
        py_entry = next(i for i in result["images"] if "python:3-alpine" in i["image"])
        self.assertTrue(py_entry["changed"])
        self.assertEqual(py_entry["before_id"], "sha256:py-old")
        self.assertEqual(py_entry["after_id"], "sha256:py-new")


class TorrentIntegrationCliTests(ScriptTestCase):
    def test_qbt_password_secret_persisted_status_redacted_and_migrated(
        self,
    ) -> None:

        root = self.temporary_directory()
        state_dir = root / "state"
        target_dir = root / "migrated"
        state_dir.mkdir(mode=0o755)
        sample_pw = "-".join(("hud", "fixture", "value", "98765"))

        CLI_QBT_PASSWORD.set_qbt_password(
            REPO, state_dir, sample_pw, check_running=False
        )
        secret_path = state_dir / "secrets" / "qbt_webui_password"
        self.assertTrue(secret_path.is_file())
        self.assertFalse(secret_path.is_symlink())
        self.assertEqual(stat.S_IMODE(secret_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((state_dir / "secrets").stat().st_mode), 0o700)
        self.assertEqual(secret_path.read_text(encoding="utf-8"), sample_pw)

        status = CLI_STATUS.collect_stack_status(REPO, state_dir, probe=False)
        self.assertTrue(status["webui"]["credentials_saved"])

        # diagnose must scrub plaintext literal and report only metadata
        scrub_vals = DIAGNOSE_REDACT.collect_local_secret_scrub_values(state_dir)
        self.assertIn(sample_pw, scrub_vals)
        scrubbed = DIAGNOSE_REDACT.redact_diagnostic_text(
            f"oops {sample_pw} leaked",
            secret_literals=scrub_vals,
        )
        self.assertNotIn(sample_pw, scrubbed)

        # Also verify completion_webhook_url secret migrates at mode 0600
        webhook_secret = state_dir / "secrets" / "completion_webhook_url"
        webhook_secret.write_text(
            "https://hooks.example.test/secret\n", encoding="utf-8"
        )
        webhook_secret.chmod(0o600)

        # migrate preserves mode 0600
        env_file = state_dir / ".env"
        env_file.write_text("DOWNLOADS_PATH=/tmp\n", encoding="utf-8")
        env_file.chmod(0o600)
        rc = CLI_MIGRATE.migrate_checkout(state_dir, REPO, target_dir)
        self.assertEqual(rc, 0)
        migrated_secret = target_dir / "secrets" / "qbt_webui_password"
        self.assertEqual(stat.S_IMODE(migrated_secret.stat().st_mode), 0o600)
        self.assertEqual(migrated_secret.read_text(encoding="utf-8"), sample_pw)
        migrated_webhook = target_dir / "secrets" / "completion_webhook_url"
        self.assertTrue(migrated_webhook.is_file())
        self.assertEqual(stat.S_IMODE(migrated_webhook.stat().st_mode), 0o600)
        self.assertEqual(
            migrated_webhook.read_text(encoding="utf-8"),
            "https://hooks.example.test/secret\n",
        )

    def test_diagnostic_text_redacts_transformed_secrets_and_addresses(self) -> None:

        token = "aBcD1234" * 3
        for text, gone in (
            ("exit ip:2001:db8:c0c:1234::1 ok", "2001:db8:c0c"),
            ("peer 2001:db8:1:2:3:4:5:6:51820 up", "2001:db8:1"),
            ('{"password": "hunter2x"}', "hunter2x"),
            ('"web_ui_password":"hunter2x"', "hunter2x"),
            (f"POST https://hooks.example.test/api/{token}/go", token),
            (f"announce http://tracker.example.test/{token}/announce", token),
            ("GET https://tk_secret1@ntfy.example.test/x", "tk_secret1"),
            ("magnet:?xt=urn:btih:abc&tr=http%3A%2F%2Ft%2Fkey", "btih:abc"),
            ("host Someones-MacBook-Pro.local up", "Someones"),
            ("saving to /Volumes/Private Disk/x", "/Volumes/Private "),
            ("|   ├── Private key: aBc...xYz=", "aBc"),
            ("Preshared key: pSk...123=", "pSk"),
        ):
            with self.subTest(text=text):
                self.assertNotIn(gone, DIAGNOSE_REDACT.redact_diagnostic_text(text))
        from gluetun_stack.text_sanitize import annotate_benign_container_log_line

        self.assertIn(
            "benign: upstream Gluetun deprecated",
            annotate_benign_container_log_line(
                "2026-12-26T11:14:52Z WARN BLOCK_SURVEILLANCE is obsolete"
            ),
        )
        for text in (
            "2026-12-22T11:22:33Z check passed",
            "listening on [::1]:8080 and 127.0.0.1:8080",
            '{"token": true, "webhook_url": null}',
            "see /srv/x/.local/share/gluetun-stack",
            "image https://hub.example.test/qmcgaw/gluetun",
        ):
            with self.subTest(text=text):
                self.assertEqual(DIAGNOSE_REDACT.redact_diagnostic_text(text), text)

    def test_diagnostic_check_scrubs_stack_checker_report_file(self) -> None:

        root = self.temporary_directory()
        code_dir = root / "code"
        state_dir = root / "state"
        code_dir.mkdir()
        state_dir.mkdir()
        report_file = root / "leaked-report.json"
        write_executable(
            code_dir / "check-connection.sh",
            "#!/bin/sh\n"
            'if [ -n "${STACK_CHECKER_REPORT_FILE:-}" ]; then\n'
            '  printf "LEAKED" >"$STACK_CHECKER_REPORT_FILE"\n'
            "fi\n"
            'printf "PASS: ok\\n"\n',
        )
        with patch.dict(
            os.environ,
            {"STACK_CHECKER_REPORT_FILE": str(report_file)},
            clear=False,
        ):
            res = CLI_DIAGNOSE._run_diagnostic_check(
                code_dir, state_dir, stack_running=True
            )
        self.assertTrue(res["ran"])
        self.assertEqual(res["exit_code"], 0)
        self.assertFalse(report_file.exists())

    def test_build_macos_app_registers_magnet_and_torrent_handlers(self) -> None:
        script = (REPO / "packaging/build-macos-app.sh").read_text(encoding="utf-8")
        self.assertIn("<key>CFBundleURLTypes</key>", script)
        self.assertIn("<string>magnet</string>", script)
        self.assertIn("<key>CFBundleDocumentTypes</key>", script)
        self.assertIn("<string>org.bittorrent.torrent</string>", script)
        self.assertIn("<key>UTImportedTypeDeclarations</key>", script)
        self.assertIn("<string>application/x-bittorrent</string>", script)

    def test_watch_path_config_status_diagnose_redaction_and_reset(self) -> None:

        root = self.temporary_directory()
        code_dir = root / "code"
        state_dir = root / "state"
        downloads = root / "downloads"
        watch_dir = root / "watch-secret-dir"
        code_dir.mkdir()
        state_dir.mkdir()
        downloads.mkdir()
        watch_dir.mkdir()
        _install_code_bundle(code_dir)
        (state_dir / ".env").write_text(
            f"DOWNLOADS_PATH={downloads}\nTZ=Europe/Berlin\n",
            encoding="utf-8",
        )
        (state_dir / ".env").chmod(0o600)

        cli_env = {
            **os.environ,
            "GLUETUN_STACK_HOME": str(state_dir),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        }

        def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [str(code_dir / "gluetun-stack"), *args],
                cwd=state_dir,
                env=cli_env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )

        # Reject overlap with DOWNLOADS_PATH fail-closed.
        bad = run_cli("config", "set", "--watch-path", str(downloads))
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("overlap", bad.stderr)

        # Set valid sibling directory and confirm status --json reflects it.
        ok_set = run_cli("config", "set", "--watch-path", str(watch_dir), "--json")
        self.assertEqual(ok_set.returncode, 0, ok_set.stderr)
        status = json.loads(run_cli("status", "--json").stdout)
        self.assertEqual(
            status["config"]["torrent_watch_path"], str(watch_dir.resolve())
        )

        # diagnose --json redacts the literal path as <TORRENT_WATCH_PATH>.
        diag = CLI_DIAGNOSE.collect_diagnostics(code_dir, state_dir, include_ips=False)
        diag_text = json.dumps(diag)
        self.assertNotIn(str(watch_dir), diag_text)
        self.assertNotIn(str(watch_dir.resolve()), diag_text)
        watch_info = diag["config"]["env"]["keys"]["TORRENT_WATCH_PATH"]
        self.assertTrue(watch_info["configured"])
        self.assertTrue(watch_info["exists"])
        self.assertEqual(watch_info["path"], "<TORRENT_WATCH_PATH>")

        # reset removes TORRENT_WATCH_PATH cleanly.
        ok_reset = run_cli("config", "reset", "TORRENT_WATCH_PATH", "--json")
        self.assertEqual(ok_reset.returncode, 0, ok_reset.stderr)
        status_after = json.loads(run_cli("status", "--json").stdout)
        self.assertIsNone(status_after["config"]["torrent_watch_path"])


class ReconnectCliTests(ScriptTestCase):
    """Offline regression tests for `gluetun-stack reconnect`."""

    def _run_cli(
        self, code_dir: Path, env: dict[str, str], *args: str
    ) -> subprocess.CompletedProcess[str]:
        return DiagnoseAndUpgradeTests._run_cli(self, code_dir, env, *args)  # type: ignore[arg-type]

    def _setup_project(
        self,
        *,
        running: bool = False,
        profile: str = "full",
        proxy_enabled: bool = False,
        extra_env: dict[str, str] | None = None,
    ) -> tuple[Path, Path, dict[str, str], Path]:
        return DiagnoseAndUpgradeTests._setup_project(  # type: ignore[arg-type]
            self,
            running=running,
            profile=profile,
            proxy_enabled=proxy_enabled,
            extra_env=extra_env,
        )

    def _write_status_ip(self, project: Path, ip: str) -> None:
        mon = project / ".monitor"
        mon.mkdir(exist_ok=True)
        (mon / "status.json").write_text(
            json.dumps({"vpn": {"exit_ip": ip}}) + "\n", encoding="utf-8"
        )

    def test_reconnect_happy_path_rotates_ip_and_releases_fd9(self) -> None:

        _root, project, env, _ = self._setup_project(running=True)
        env.pop("MONITOR_DISABLE", None)
        self._write_status_ip(project, "185.159.157.10")
        calls: list[tuple[str, bool]] = []

        def fake_stream(
            script_path: Path, args: list[str], **kwargs: object
        ) -> tuple[int, str]:
            calls.append((script_path.name, bool(kwargs.get("isolated_process_group"))))
            if script_path.name == "stop-stack.sh":
                return 0, "PASS: stack stopped\n"
            if script_path.name == "start-stack.sh":
                self._write_status_ip(project, "185.159.157.42")
                return 0, "PASS: stack started and verified\n"
            return 1, "unexpected\n"

        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                CLI_RECONNECT, "stream_lifecycle_script", side_effect=fake_stream
            ),
            patch.object(
                CLI_RECONNECT,
                "handoff_monitor_after_upgrade",
                return_value=(True, True, None),
            ) as mock_handoff,
        ):
            rc, result = CLI_RECONNECT.reconnect_stack(project, project)

        self.assertEqual(rc, 0)
        self.assertEqual(result["status"], "reconnected")
        self.assertEqual(result["previous_exit_ip"], "185.159.157.10")
        self.assertEqual(result["exit_ip"], "185.159.157.42")
        self.assertTrue(result["ip_changed"])
        self.assertFalse(result["config_changed"])
        self.assertFalse(result["reverted_config"])
        self.assertFalse(result["cancelled"])
        self.assertEqual(calls, [("stop-stack.sh", True), ("start-stack.sh", True)])
        mock_handoff.assert_called_once()

    def test_reconnect_same_exit_ip_notes_unchanged(self) -> None:

        _root, project, env, _ = self._setup_project(running=True)
        env.pop("MONITOR_DISABLE", None)
        self._write_status_ip(project, "185.159.157.10")

        def fake_stream(
            script_path: Path, args: list[str], **kwargs: object
        ) -> tuple[int, str]:
            return 0, "PASS\n"

        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                CLI_RECONNECT, "stream_lifecycle_script", side_effect=fake_stream
            ),
            patch.object(
                CLI_RECONNECT,
                "handoff_monitor_after_upgrade",
                return_value=(True, True, None),
            ),
        ):
            rc, result = CLI_RECONNECT.reconnect_stack(project, project)

        self.assertEqual(rc, 0)
        self.assertFalse(result["ip_changed"])
        human = CLI_RECONNECT._format_reconnect_result_human(result)
        self.assertIn("same exit IP", human)

    def test_reconnect_switches_mode_and_countries_atomically(self) -> None:

        _root, project, env, _ = self._setup_project(running=True)
        env.pop("MONITOR_DISABLE", None)
        self._write_status_ip(project, "185.159.157.10")

        def fake_stream(
            script_path: Path, args: list[str], **kwargs: object
        ) -> tuple[int, str]:
            if script_path.name == "start-stack.sh":
                self.assertEqual(
                    DOTENV.dotenv_value(project / ".env", "VPN_MODE"),
                    "secure-core",
                )
                self.assertEqual(
                    DOTENV.dotenv_value(project / ".env", "SECURE_CORE_ONLY"),
                    "on",
                )
                self.assertEqual(
                    DOTENV.dotenv_value(project / ".env", "VPN_PORT_FORWARDING"),
                    "off",
                )
                self.assertEqual(
                    DOTENV.dotenv_value(project / ".env", "SERVER_COUNTRIES"),
                    "Argentina,Chile",
                )
                self._write_status_ip(project, "190.10.20.30")
            return 0, "PASS\n"

        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                CLI_RECONNECT, "stream_lifecycle_script", side_effect=fake_stream
            ),
            patch.object(
                CLI_RECONNECT,
                "handoff_monitor_after_upgrade",
                return_value=(True, True, None),
            ),
        ):
            rc, result = CLI_RECONNECT.reconnect_stack(
                project,
                project,
                vpn_mode="secure-core",
                countries="Argentina,Chile",
            )

        self.assertEqual(rc, 0)
        self.assertEqual(result["status"], "reconnected")
        self.assertTrue(result["config_changed"])
        self.assertFalse(result["reverted_config"])
        self.assertEqual(result["mode"], "secure-core")
        self.assertEqual(result["countries"], ["Argentina", "Chile"])

    def test_reconnect_refuses_port_forwarding_in_vpn_only_without_stopping(
        self,
    ) -> None:

        _root, project, env, _ = self._setup_project(
            running=True, profile="vpn-only", proxy_enabled=True
        )
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(CLI_RECONNECT, "stream_lifecycle_script") as mock_stream,
        ):
            rc, result = CLI_RECONNECT.reconnect_stack(
                project, project, vpn_mode="port-forwarding"
            )

        self.assertEqual(rc, 1)
        self.assertEqual(result["status"], "failed")
        self.assertIn("vpn-only", result["error"])
        mock_stream.assert_not_called()

    def test_reconnect_refuses_when_stopped(self) -> None:

        _root, project, env, _ = self._setup_project(running=False)
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(CLI_RECONNECT, "stream_lifecycle_script") as mock_stream,
        ):
            rc, result = CLI_RECONNECT.reconnect_stack(project, project)

        self.assertEqual(rc, 1)
        self.assertEqual(result["status"], "not_running")
        mock_stream.assert_not_called()

        help_proc = self._run_cli(project, env, "reconnect", "--help")
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
        self.assertIn("Usage: gluetun-stack reconnect", help_proc.stdout)

        cli_proc = self._run_cli(project, env, "reconnect", "--json")
        self.assertEqual(cli_proc.returncode, 1, cli_proc.stderr)
        cli_json = json.loads(cli_proc.stdout)
        self.assertEqual(cli_json["status"], "not_running")

    def test_reconnect_fails_cleanly_under_lifecycle_lock_contention(
        self,
    ) -> None:
        import fcntl

        _root, project, env, _ = self._setup_project(running=True)
        guard_fd = LIFECYCLE.lifecycle_guard(project, create=True)
        try:
            fcntl.flock(guard_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.dict(os.environ, env, clear=True):
                rc, result = CLI_RECONNECT.reconnect_stack(project, project)
        finally:
            os.close(guard_fd)

        self.assertEqual(rc, 1)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["error"])

    def test_reconnect_reverts_env_on_failed_start_without_auto_restart(
        self,
    ) -> None:

        _root, project, env, _ = self._setup_project(running=True)
        start_calls = 0

        def fake_stream(
            script_path: Path, args: list[str], **kwargs: object
        ) -> tuple[int, str]:
            nonlocal start_calls
            if script_path.name == "stop-stack.sh":
                return 0, "PASS: stack stopped\n"
            start_calls += 1
            return 1, "FAIL: WireGuard handshake timed out\n"

        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                CLI_RECONNECT, "stream_lifecycle_script", side_effect=fake_stream
            ),
        ):
            rc, result = CLI_RECONNECT.reconnect_stack(
                project,
                project,
                vpn_mode="secure-core",
                countries="Japan",
            )

        self.assertEqual(rc, 1)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["config_changed"])
        self.assertTrue(result["reverted_config"])
        self.assertEqual(start_calls, 1)
        self.assertEqual(
            DOTENV.dotenv_value(project / ".env", "VPN_MODE"),
            "port-forwarding",
        )
        self.assertEqual(
            DOTENV.dotenv_value(project / ".env", "SERVER_COUNTRIES"),
            "Switzerland",
        )
        self.assertEqual(
            DOTENV.dotenv_value(project / ".env", "SECURE_CORE_ONLY"),
            "off",
        )

    def test_reconnect_sigterm_during_stop_finishes_stop_without_env_change(
        self,
    ) -> None:
        import signal

        _root, project, env, _ = self._setup_project(running=True)
        calls: list[str] = []

        def fake_stream(
            script_path: Path, args: list[str], **kwargs: object
        ) -> tuple[int, str]:
            calls.append(script_path.name)
            if script_path.name == "stop-stack.sh":
                os.kill(os.getpid(), signal.SIGTERM)
                return 0, "PASS: stack stopped cleanly\n"
            return 0, "unexpected\n"

        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                CLI_RECONNECT, "stream_lifecycle_script", side_effect=fake_stream
            ),
        ):
            rc, result = CLI_RECONNECT.reconnect_stack(
                project, project, countries="Iceland"
            )

        self.assertEqual(rc, 128 + signal.SIGTERM)
        self.assertEqual(result["status"], "cancelled")
        self.assertTrue(result["cancelled"])
        self.assertFalse(result["reverted_config"])
        self.assertEqual(calls, ["stop-stack.sh"])
        self.assertEqual(
            DOTENV.dotenv_value(project / ".env", "SERVER_COUNTRIES"),
            "Switzerland",
        )

    def test_reconnect_sigterm_during_start_reverts_env(self) -> None:
        import signal

        _root, project, env, _ = self._setup_project(running=True)

        def fake_stream(
            script_path: Path, args: list[str], **kwargs: object
        ) -> tuple[int, str]:
            if script_path.name == "stop-stack.sh":
                return 0, "PASS: stack stopped\n"
            if script_path.name == "start-stack.sh":
                os.kill(os.getpid(), signal.SIGTERM)
                return 143, "rolled back\n"
            return 0, "unexpected\n"

        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                CLI_RECONNECT, "stream_lifecycle_script", side_effect=fake_stream
            ),
        ):
            rc, result = CLI_RECONNECT.reconnect_stack(
                project, project, countries="Iceland"
            )

        self.assertEqual(rc, 128 + signal.SIGTERM)
        self.assertEqual(result["status"], "cancelled")
        self.assertTrue(result["cancelled"])
        self.assertTrue(result["reverted_config"])
        self.assertEqual(
            DOTENV.dotenv_value(project / ".env", "SERVER_COUNTRIES"),
            "Switzerland",
        )

    def _reconnect_with(self, *, start: int, stop_again: int) -> dict[str, object]:
        _root, project, env, _ = self._setup_project(running=True)
        env = {**env, "MONITOR_DISABLE": "0"}

        def fake_stream(
            script_path: Path, args: list[str], **_kwargs: object
        ) -> tuple[int, str]:
            if script_path.name == "start-stack.sh":
                return start, "FAIL: did not verify\n" if start else "PASS\n"
            return (stop_again if "--timeout" in args else 0), ""

        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                CLI_RECONNECT, "stream_lifecycle_script", side_effect=fake_stream
            ),
            patch.object(
                CLI_RESTART, "stream_lifecycle_script", side_effect=fake_stream
            ),
            patch.object(
                CLI_RECONNECT,
                "handoff_monitor_after_upgrade",
                return_value=(False, False, "monitor exited early"),
            ),
            patch.object(
                CLI_RECONNECT,
                "collect_container_inventory",
                return_value=[{"running": True}],
            ),
        ):
            return CLI_RECONNECT.reconnect_stack(project, project)[1]

    def test_a_failed_reconnect_claims_a_stop_only_after_verifying_it(self) -> None:
        stopped = self._reconnect_with(start=124, stop_again=0)
        self.assertEqual(stopped["status"], "failed")
        self.assertNotIn("could not be confirmed", str(stopped["error"]))
        unclear = self._reconnect_with(start=124, stop_again=1)
        self.assertIn("could not be confirmed stopped", str(unclear["error"]))

    def test_a_reconnect_without_a_monitor_says_so(self) -> None:
        result = self._reconnect_with(start=0, stop_again=0)
        self.assertEqual(result["status"], "reconnected")
        self.assertIn("monitor exited early", str(result["warnings"]))

    def test_inventory_and_reconnect_handle_containers_without_healthcheck(
        self,
    ) -> None:
        root, project, env, _ = self._setup_project(
            running=True,
            extra_env={
                "FAKE_CONTAINER_IMAGES": json.dumps(
                    {
                        "gluetun-id": "sha256:gluetun-old",
                        "qbt-id": "sha256:qbt-old",
                        "sync-id": "sha256:gluetun-old",
                    }
                ),
            },
        )
        record = RUNTIME.runtime_load(project / ".runtime.json")
        self.assertIsNotNone(record)
        assert record is not None

        with patch.dict(os.environ, env, clear=True):
            containers = CLI_ENGINE.collect_container_inventory(
                project,
                project,
                record,
                ("gluetun", "qbittorrent", "trackers-sync"),
            )

        by_service = {entry["service"]: entry for entry in containers}
        self.assertEqual(
            set(by_service), {"gluetun", "qbittorrent", "trackers-sync"}
        )
        self.assertEqual(by_service["gluetun"]["health"], "healthy")
        self.assertIsNone(by_service["qbittorrent"]["health"])
        self.assertIsNone(by_service["trackers-sync"]["health"])
        for svc, expected_img in (
            ("gluetun", "sha256:gluetun-old"),
            ("qbittorrent", "sha256:qbt-old"),
            ("trackers-sync", "sha256:gluetun-old"),
        ):
            self.assertTrue(by_service[svc]["running"])
            self.assertEqual(by_service[svc]["status"], "running")
            self.assertEqual(by_service[svc]["exit_code"], 0)
            self.assertEqual(by_service[svc]["restart_count"], 0)
            self.assertEqual(by_service[svc]["image_id"], expected_img)

        calls = read_json_lines(root / "engine.jsonl")
        inspect_calls = [c for c in calls if c["argv"] and c["argv"][0] == "inspect"]
        self.assertTrue(inspect_calls)
        self.assertFalse(
            any("--format" in c["argv"] for c in inspect_calls),
            inspect_calls,
        )

        # Real subprocess invocation captures OS stderr from the container
        # engine: ensure no Docker Go-template error leaks on diagnose.
        diag_res = self._run_cli(project, env, "diagnose", "--json")
        self.assertEqual(diag_res.returncode, 0, diag_res.stderr)
        self.assertNotIn("template parsing error", diag_res.stderr)
        self.assertNotIn('map has no entry for key "Health"', diag_res.stderr)
        diag_containers = {
            entry["service"]: entry
            for entry in json.loads(diag_res.stdout)["containers"]
        }
        self.assertEqual(diag_containers["gluetun"]["health"], "healthy")
        self.assertIsNone(diag_containers["qbittorrent"]["health"])
        self.assertIsNone(diag_containers["trackers-sync"]["health"])

        # Reconnect with MONITOR_DISABLE=1 depends on collect_container_inventory
        # seeing running=True on the full stack (not failing inspect on missing
        # State.Health).
        def fake_stream(
            script_path: Path, _args: list[str], **_kwargs: object
        ) -> tuple[int, str]:
            return 0, f"PASS: {script_path.name}\n"

        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                CLI_RECONNECT, "stream_lifecycle_script", side_effect=fake_stream
            ),
        ):
            rc, payload = CLI_RECONNECT.reconnect_stack(project, project)
        self.assertEqual(rc, 0, payload)
        self.assertEqual(payload["status"], "reconnected")

    def test_tracker_mode_init_config_set_reconnect_and_upgrade_note(self) -> None:

        # 1. `init --tracker-mode private` writes TRACKER_MODE=private.
        init_root = self.temporary_directory()
        init_code = init_root / "code"
        init_state = init_root / "state"
        init_downloads = init_root / "downloads"
        init_downloads.mkdir()
        init_bin = init_root / "bin"
        init_bin.mkdir()
        install_fake_podman(init_bin)
        _install_code_bundle(init_code)
        wg_conf = init_root / "proton.conf"
        wg_conf.write_text(
            f"[Interface]\nPrivateKey = {VALID_WG_KEY}\nAddress = 10.2.0.2/32\n"
        )
        wg_conf.chmod(0o600)
        engine = os.environ.get("TEST_CONTAINER_ENGINE", "podman")
        target = "colima" if engine == "docker" else "podman-machine-default"
        runtime_args = (
            ["--runtime", "docker", "--context", target]
            if engine == "docker"
            else ["--runtime", "podman", "--connection", target]
        )
        init_env = {
            **os.environ,
            "PATH": f"{init_bin}{os.pathsep}{os.environ['PATH']}",
            "PODMAN_LOG": str(init_root / "podman.jsonl"),
            "GLUETUN_STACK_HOME": str(init_state),
        }
        init_res = self._run_cli(
            init_code,
            init_env,
            "init",
            "--non-interactive",
            *runtime_args,
            "--wg-conf",
            str(wg_conf),
            "--downloads",
            str(init_downloads),
            "--tz",
            "UTC",
            "--tracker-mode",
            "private",
            "--skip-qbt-password",
            "--skip-dry-run",
            "--json",
        )
        self.assertEqual(init_res.returncode, 0, init_res.stdout + init_res.stderr)
        self.assertEqual(
            DOTENV.dotenv_value(init_state / ".env", "TRACKER_MODE"),
            "private",
        )
        st_res = self._run_cli(init_code, init_env, "status", "--json")
        self.assertEqual(st_res.returncode, 0, st_res.stderr)
        self.assertEqual(json.loads(st_res.stdout)["tracker_mode"], "private")

        # 2. Stopped `config set --tracker-mode private` cleans conf + URL cache.
        _root, stopped_proj, stopped_env, _ = self._setup_project(running=False)
        qbt_conf = (
            stopped_proj / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        )
        qbt_conf.parent.mkdir(parents=True, exist_ok=True)
        public_conf = (
            "[BitTorrent]\n"
            "Session\\Interface=tun0\n"
            "Session\\InterfaceName=tun0\n"
            "Session\\DHTEnabled=true\n"
            "Session\\PeXEnabled=true\n"
            "Session\\LSDEnabled=false\n"
            "Session\\AddTrackersEnabled=true\n"
            "Session\\AdditionalTrackers=udp://tracker.example:6969/announce\n"
            "Session\\AddTrackersFromURLEnabled=true\n"
            "Session\\AdditionalTrackersURL=https://example.com/list.txt\n"
            "Session\\AnonymousModeEnabled=true\n"
            "Session\\Encryption=1\n"
            "[Network]\n"
            "PortForwardingEnabled=false\n"
            "[Preferences]\n"
            "Connection\\NAT-PMP=false\n"
            "Connection\\UPnP=false\n"
            "WebUI\\LocalHostAuth=false\n"
            "WebUI\\AuthSubnetWhitelistEnabled=false\n"
            "WebUI\\CSRFProtection=true\n"
            "WebUI\\ClickjackingProtection=true\n"
            "WebUI\\HostHeaderValidation=true\n"
        )
        qbt_conf.write_text(public_conf, encoding="utf-8")
        qbt_conf.chmod(0o600)
        url_cache = (
            stopped_proj
            / "qbittorrent/config"
            / QBT_POLICY.ADDITIONAL_TRACKERS_URL_CACHE_REL
        )
        url_cache.parent.mkdir(parents=True, exist_ok=True)
        url_cache.write_text("http://tracker.example/announce\n", encoding="utf-8")

        set_res = self._run_cli(
            stopped_proj,
            stopped_env,
            "config",
            "set",
            "--tracker-mode",
            "private",
            "--json",
        )
        self.assertEqual(set_res.returncode, 0, set_res.stdout + set_res.stderr)
        self.assertEqual(
            DOTENV.dotenv_value(stopped_proj / ".env", "TRACKER_MODE"),
            "private",
        )
        updated_conf = qbt_conf.read_text(encoding="utf-8")
        for expected in (
            r"Session\DHTEnabled=false",
            r"Session\PeXEnabled=false",
            r"Session\AnonymousModeEnabled=false",
            r"Session\Encryption=0",
            r"Session\AddTrackersEnabled=false",
            r"Session\AdditionalTrackers=",
        ):
            self.assertIn(expected, updated_conf, updated_conf)
        self.assertFalse(url_cache.exists())

        # 3. Running `config set --tracker-mode private` refuses (use reconnect).
        _r2, run_proj, run_env, _ = self._setup_project(running=True)
        with (
            patch.dict(os.environ, run_env, clear=True),
            patch.object(
                CLI_ENGINE, "probe_monitor_live", return_value=(True, 1234, True)
            ),
            self.assertRaises(ValueError) as refuse_ctx,
        ):
            CLI_CONFIG._apply_config_mutation(
                run_proj,
                run_proj,
                "set",
                ["--tracker-mode", "private"],
                as_json=False,
            )
        self.assertIn(
            "gluetun-stack reconnect --tracker-mode private",
            str(refuse_ctx.exception),
        )

        # 4. `reconnect --tracker-mode private` success path.
        run_qbt_conf = (
            run_proj / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        )
        run_qbt_conf.parent.mkdir(parents=True, exist_ok=True)
        run_qbt_conf.write_text(public_conf, encoding="utf-8")
        run_qbt_conf.chmod(0o600)
        run_url_cache = (
            run_proj
            / "qbittorrent/config"
            / QBT_POLICY.ADDITIONAL_TRACKERS_URL_CACHE_REL
        )
        run_url_cache.parent.mkdir(parents=True, exist_ok=True)
        run_url_cache.write_text("http://tracker.example/announce\n", encoding="utf-8")

        def fake_ok(
            script_path: Path, args: list[str], **kwargs: object
        ) -> tuple[int, str]:
            return 0, f"PASS: {script_path.name}\n"

        with (
            patch.dict(os.environ, run_env, clear=True),
            patch.object(CLI_RECONNECT, "stream_lifecycle_script", side_effect=fake_ok),
        ):
            rc_ok, res_ok = CLI_RECONNECT.reconnect_stack(
                run_proj, run_proj, tracker_mode="private"
            )
        self.assertEqual(rc_ok, 0, res_ok)
        self.assertEqual(res_ok["tracker_mode"], "private")
        self.assertEqual(
            DOTENV.dotenv_value(run_proj / ".env", "TRACKER_MODE"), "private"
        )
        self.assertIn(
            r"Session\DHTEnabled=false", run_qbt_conf.read_text(encoding="utf-8")
        )
        self.assertFalse(run_url_cache.exists())

        # 5. `reconnect --tracker-mode private` rollback on failed start.
        _r3, rb_proj, rb_env, _ = self._setup_project(running=True)
        rb_qbt_conf = rb_proj / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        rb_qbt_conf.parent.mkdir(parents=True, exist_ok=True)
        rb_qbt_conf.write_text(public_conf, encoding="utf-8")
        rb_qbt_conf.chmod(0o600)
        rb_url_cache = (
            rb_proj
            / "qbittorrent/config"
            / QBT_POLICY.ADDITIONAL_TRACKERS_URL_CACHE_REL
        )
        rb_url_cache.parent.mkdir(parents=True, exist_ok=True)
        rb_url_cache.write_text("http://tracker.example/announce\n", encoding="utf-8")

        def fake_fail_start(
            script_path: Path, args: list[str], **kwargs: object
        ) -> tuple[int, str]:
            if script_path.name == "stop-stack.sh":
                return 0, "PASS: stopped\n"
            return 1, "FAIL: start failed\n"

        with (
            patch.dict(os.environ, rb_env, clear=True),
            patch.object(
                CLI_RECONNECT, "stream_lifecycle_script", side_effect=fake_fail_start
            ),
        ):
            rc_rb, res_rb = CLI_RECONNECT.reconnect_stack(
                rb_proj, rb_proj, tracker_mode="private"
            )
        self.assertEqual(rc_rb, 1, res_rb)
        self.assertTrue(res_rb["reverted_config"])
        self.assertEqual(DOTENV.dotenv_value(rb_proj / ".env", "TRACKER_MODE"), None)
        self.assertEqual(rb_qbt_conf.read_text(encoding="utf-8"), public_conf)
        self.assertEqual(
            rb_url_cache.read_text(encoding="utf-8"),
            "http://tracker.example/announce\n",
        )

        # 6. `upgrade-images` emits private-tracker client-whitelist note.
        _r4, upg_proj, upg_env, _ = self._setup_project(running=False, extra_env={})
        with (upg_proj / ".env").open("a", encoding="utf-8") as fh:
            fh.write("TRACKER_MODE=private\n")
        (upg_proj / ".env").chmod(0o600)
        with patch.dict(os.environ, upg_env, clear=True):
            rc_upg, res_upg = CLI_UPGRADE.upgrade_images(
                upg_proj, upg_proj, pull_only=True
            )
        self.assertEqual(rc_upg, 0, res_upg)
        notes = res_upg.get("notes", [])
        self.assertTrue(any("whitelist" in str(n).lower() for n in notes), notes)
        human_out = CLI_UPGRADE._format_upgrade_result_human(res_upg)
        self.assertIn("whitelist", human_out.lower())

        # 7. `diagnose` validates qBittorrent.conf under TRACKER_MODE=private.
        priv_conf_dir = upg_proj / "qbittorrent/config/qBittorrent/config"
        priv_conf_dir.mkdir(parents=True, exist_ok=True)
        priv_conf_text, _ = QBT_POLICY.qbt_apply_tracker_mode_text(
            (REPO / "qbittorrent/defaults/qBittorrent.conf").read_text(
                encoding="utf-8"
            ),
            "private",
        )
        priv_conf_file = priv_conf_dir / "qBittorrent.conf"
        priv_conf_file.write_text(priv_conf_text, encoding="utf-8")
        priv_conf_file.chmod(0o600)
        qbt_diag = CLI_DIAGNOSE._collect_qbt_config_diagnostics(upg_proj)
        self.assertEqual(qbt_diag["problem_count"], 0, qbt_diag)

    def test_status_probe_false_zero_subprocess_single_dotenv_and_schema_progress(
        self,
    ) -> None:
        import contextlib
        import io

        from gluetun_stack import dotenv as dotenv_mod

        _root, proj, env, _ = self._setup_project(running=False)
        with (proj / ".env").open("a", encoding="utf-8") as fh:
            fh.write(
                "VPN_PROXY_ENABLED=1\n"
                "TORRENT_COMPLETE_COMMAND=/Users/example/bin/secret-hook.sh\n"
            )
        (proj / ".env").chmod(0o600)
        VPN_PROXY.ensure_proxy_secrets(proj)

        # 1. collect_stack_status(probe=False) must NOT invoke container subprocesses
        # and should parse .env at most once.
        real_parse = DOTENV.parse_dotenv_raw
        parse_calls = 0

        def counting_parse(*args: object, **kwargs: object) -> dict[str, str]:
            nonlocal parse_calls
            parse_calls += 1
            return real_parse(*args, **kwargs)  # type: ignore[arg-type]

        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(CLI_STATUS, "parse_dotenv_raw", side_effect=counting_parse),
            patch.object(dotenv_mod, "parse_dotenv_raw", side_effect=counting_parse),
            patch.object(
                CLI_STATUS,
                "read_proxy_telemetry",
                side_effect=AssertionError("proxy telemetry forbidden on probe=False"),
            ),
            patch.object(
                subprocess,
                "run",
                side_effect=AssertionError("no subprocess expected on probe=False"),
            ),
            patch.object(
                subprocess,
                "Popen",
                side_effect=AssertionError("no subprocess expected on probe=False"),
            ),
        ):
            status = CLI_STATUS.collect_stack_status(proj, proj, probe=False)
        self.assertEqual(status["schema_version"], 1)
        self.assertEqual(parse_calls, 1)

        # 2. diagnose --json redacts TORRENT_COMPLETE_COMMAND and emits schema_version.
        diag_proc = subprocess.run(
            [str(REPO / "gluetun-stack"), "diagnose", "--json"],
            env={**env, "GLUETUN_STACK_HOME": str(proj)},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(diag_proc.returncode, 0, diag_proc.stderr)
        self.assertNotIn("secret-hook.sh", diag_proc.stdout)
        diag = json.loads(diag_proc.stdout)
        self.assertEqual(diag["schema_version"], 1)
        self.assertEqual(
            diag["config"]["env"]["keys"]["TORRENT_COMPLETE_COMMAND"],
            "<REDACTED_SET>",
        )

        # 3. Structured PROGRESS_EVENT lines are emitted when GLUETUN_PROGRESS_EVENTS=1.
        stderr_buf = io.StringIO()
        with (
            patch.dict(os.environ, {**env, "GLUETUN_PROGRESS_EVENTS": "1"}, clear=True),
            contextlib.redirect_stderr(stderr_buf),
        ):
            rc_upg, res_upg = CLI_UPGRADE.upgrade_images(proj, proj, pull_only=True)
        self.assertEqual(rc_upg, 0, res_upg)
        self.assertEqual(res_upg["schema_version"], 1)
        event_lines = [
            line.removeprefix("PROGRESS_EVENT:").strip()
            for line in stderr_buf.getvalue().splitlines()
            if line.startswith("PROGRESS_EVENT:")
        ]
        self.assertTrue(event_lines, stderr_buf.getvalue())
        parsed_event = json.loads(event_lines[0])
        self.assertEqual(parsed_event["schema_version"], 1)
        self.assertEqual(parsed_event["stage"], "upgrade")

    def test_status_probe_enforces_pinned_endpoint_and_fails_closed(self) -> None:
        root = self.temporary_directory()
        proj = root / "state"
        proj.mkdir(mode=0o700)
        RUNTIME.runtime_save(
            proj / ".runtime.json",
            {
                "engine": "docker",
                "name": "colima",
                "endpoint": "unix:///Users/example/.colima/default/docker.sock",
            },
        )
        mon_dir = proj / ".monitor"
        mon_dir.mkdir(mode=0o700)
        status_path = mon_dir / "status.json"
        status_path.write_text(
            json.dumps({"state": "running", "monitor": {"last_exit_code": 0}}) + "\n"
        )
        status_path.chmod(0o600)

        drifted_ep = (0, "unix:///Users/example/.colima/other/docker.sock", "local")
        # If the saved Docker context now points to a different endpoint,
        # status --probe must refuse to query it and must not claim "stopped"
        # for a previously active unmonitored stack.
        with (
            patch.object(
                CLI_ENGINE,
                "resolve_live_endpoint",
                return_value=drifted_ep,
            ),
            patch.object(
                CLI_ENGINE,
                "run_bounded",
                side_effect=AssertionError("must not query unpinned endpoint"),
            ),
        ):
            status = CLI_STATUS.collect_stack_status(REPO, proj, probe=True)
        self.assertIs(status["runtime"]["available"], False)
        self.assertIsNone(status["runtime"]["running_container_count"])
        self.assertEqual(status["state"], "unknown")

        # When previously stopped, an unavailable/drifted runtime stays stopped
        # with running_container_count=None rather than fabricating 0.
        status_path.write_text(json.dumps({"state": "stopped"}) + "\n")
        status_path.chmod(0o600)
        with (
            patch.object(
                CLI_ENGINE,
                "resolve_live_endpoint",
                return_value=drifted_ep,
            ),
            patch.object(
                CLI_ENGINE,
                "run_bounded",
                side_effect=AssertionError("must not query unpinned endpoint"),
            ),
        ):
            stopped = CLI_STATUS.collect_stack_status(REPO, proj, probe=True)
        self.assertIs(stopped["runtime"]["available"], False)
        self.assertIsNone(stopped["runtime"]["running_container_count"])
        self.assertEqual(stopped["state"], "stopped")

        # Saved unknown state must stay unknown when runtime is unavailable/drifted.
        status_path.write_text(json.dumps({"state": "unknown"}) + "\n")
        status_path.chmod(0o600)
        with (
            patch.object(
                CLI_ENGINE,
                "resolve_live_endpoint",
                return_value=drifted_ep,
            ),
            patch.object(
                CLI_ENGINE,
                "run_bounded",
                side_effect=AssertionError("must not query unpinned endpoint"),
            ),
        ):
            unk = CLI_STATUS.collect_stack_status(REPO, proj, probe=True)
        self.assertIs(unk["runtime"]["available"], False)
        self.assertIsNone(unk["runtime"]["running_container_count"])
        self.assertEqual(unk["state"], "unknown")

        # A saved leak state never clears or queries a drifted endpoint.
        status_path.write_text(
            json.dumps({"state": "leak", "monitor": {"last_exit_code": 4}}) + "\n"
        )
        status_path.chmod(0o600)
        with (
            patch.object(
                CLI_ENGINE,
                "resolve_live_endpoint",
                return_value=drifted_ep,
            ),
            patch.object(
                CLI_ENGINE,
                "run_bounded",
                side_effect=AssertionError("must not query unpinned endpoint"),
            ),
        ):
            leaked = CLI_STATUS.collect_stack_status(REPO, proj, probe=True)
        self.assertEqual(leaked["state"], "leak")
        self.assertIs(leaked["runtime"]["available"], False)
        self.assertIsNone(leaked["runtime"]["running_container_count"])

        # probe_engine_running_containers requires explicit expected_endpoint.
        with self.assertRaises(TypeError):
            CLI_ENGINE.probe_engine_running_containers("docker", "colima")  # type: ignore[call-arg]


if __name__ == "__main__":
    unittest.main()
