"""Regression tests for Phase 1 packaging: code/state split, staging, and CLI."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from support import (
    EFFECTIVE_COMPOSE_CONFIG,
    ENTRY_POINTS,
    GEOIP,
    HELPERS,
    REPO,
    ScriptTestCase,
    build_mmdb,
    build_start_stack_project,
    install_fake_podman,
    install_fake_runtime_curl,
    load_script,
    read_json_lines,
    write_executable,
)

CLI = load_script("stack_cli", "stack_cli.py")
VALID_WG_KEY = "A" * 43 + "="


def _install_code_bundle(code_dir: Path) -> None:
    """Copy immutable repo code/assets into a standalone code_dir."""
    code_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        REPO / "lib",
        code_dir / "lib",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    for name in (*ENTRY_POINTS, "gluetun-stack", "compose.yaml", ".env.example"):
        shutil.copy2(REPO / name, code_dir / name)
    for name in ("compose.podman.yaml", "compose.docker.yaml"):
        shutil.copy2(REPO / name, code_dir / name)
    shutil.copytree(REPO / "gluetun", code_dir / "gluetun")
    (code_dir / "qbittorrent/defaults").mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        REPO / "qbittorrent/sync-trackers.sh",
        code_dir / "qbittorrent/sync-trackers.sh",
    )
    shutil.copy2(
        REPO / "qbittorrent/defaults/qBittorrent.conf",
        code_dir / "qbittorrent/defaults/qBittorrent.conf",
    )
    (code_dir / "VERSION").write_text("1.0.0-test\n")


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
                HELPERS.resolve_state_dir(bad)

        target = root / "dedicated-state"
        resolved = HELPERS.resolve_state_dir(str(target), create=True)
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

        assets_dir = HELPERS.stage_assets(code_dir, state_dir)
        self.assertEqual(assets_dir, (state_dir / "assets").resolve())
        self.assertFalse(extra_file.exists())
        self.assertFalse(extra_link.is_symlink())
        self.assertEqual(stat.S_IMODE(assets_dir.stat().st_mode), 0o755)

        for subdir, filename in HELPERS.STAGE_ASSET_FILES:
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
            HELPERS.stage_assets(code_dir, state_dir)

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
        HELPERS.validate_compose_mounts(
            valid, state_dir=state_dir, assets_dir=assets_dir
        )

        # Writable control mount must fail.
        writable = json.loads(json.dumps(valid))
        writable["services"]["gluetun"]["volumes"][1]["read_only"] = False
        with self.assertRaises(ValueError):
            HELPERS.validate_compose_mounts(
                writable, state_dir=state_dir, assets_dir=assets_dir
            )

        # Redirected secret path must fail.
        hijacked = json.loads(json.dumps(valid))
        hijacked["secrets"]["wireguard_private_key"]["file"] = str(root / "other-key")
        with self.assertRaises(ValueError):
            HELPERS.validate_compose_mounts(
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
        status = CLI.collect_stack_status(code_dir, state_dir, probe=False)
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
        leak_status = CLI.collect_stack_status(code_dir, state_dir, probe=False)
        self.assertEqual(leak_status["state"], "leak")
        self.assertEqual(leak_status["last_alert"]["id"], 1)

    def test_qbt_password_generates_valid_pbkdf2_and_honors_lifecycle_lock(
        self,
    ) -> None:
        root = self.temporary_directory()
        code_dir = root / "code"
        state_dir = root / "state"
        _install_code_bundle(code_dir)
        state_dir.mkdir()

        CLI.set_qbt_password(code_dir, state_dir, "first-secret", check_running=False)
        conf_path = state_dir / "qbittorrent/config/qBittorrent/config/qBittorrent.conf"
        self.assertTrue(conf_path.is_file())
        self.assertEqual(stat.S_IMODE(conf_path.stat().st_mode), 0o600)
        text = conf_path.read_text()
        self.assertEqual(HELPERS.qbt_config_problems(text), [])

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
        CLI.set_qbt_password(code_dir, state_dir, "second-secret", check_running=False)
        text2 = conf_path.read_text()
        self.assertEqual(HELPERS.qbt_config_problems(text2), [])
        pw_lines2 = [
            line
            for line in text2.splitlines()
            if line.startswith("WebUI\\Password_PBKDF2=")
        ]
        self.assertEqual(len(pw_lines2), 1)

        # Holding lifecycle.guard must cause set_qbt_password to refuse.
        guard = HELPERS.lifecycle_guard(state_dir, create=True)
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(ValueError):
                CLI.set_qbt_password(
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
        before = CLI.collect_stack_status(code_dir, state_dir, probe=False)
        self.assertFalse(before["configured"]["qbt_password_set"])
        self.assertFalse(before["webui"]["password_configured"])

        CLI.set_qbt_password(code_dir, state_dir, "migrated-pw-1", check_running=False)
        text = conf_path.read_text()
        self.assertEqual(HELPERS.qbt_config_problems(text), [])
        self.assertNotIn("WebUI\\Password_PBKDF2=", text)
        pw_lines = [
            line for line in text.splitlines() if line.startswith("Password_PBKDF2=")
        ]
        self.assertEqual(len(pw_lines), 1)
        after = CLI.collect_stack_status(code_dir, state_dir, probe=False)
        self.assertTrue(after["configured"]["qbt_password_set"])
        self.assertTrue(after["webui"]["password_configured"])

        # Updating again replaces the [WebUI] entry without duplicating it.
        CLI.set_qbt_password(code_dir, state_dir, "migrated-pw-2", check_running=False)
        text2 = conf_path.read_text()
        self.assertEqual(HELPERS.qbt_config_problems(text2), [])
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

        rc = CLI.manage_launchd(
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
        rc2 = CLI.manage_launchd(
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
                CLI.build_launchd_plist(bad_code, state_dir, py_exe)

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
            CLI.helpers, "_resolve_live_endpoint", return_value=(2, "", "")
        ):
            rc = CLI.migrate_checkout(old_checkout, code_dir, new_state)
        self.assertEqual(rc, 0)
        self.assertTrue((new_state / ".env").is_file())
        self.assertEqual(stat.S_IMODE((new_state / ".env").stat().st_mode), 0o600)
        self.assertTrue((new_state / "secrets/wireguard_private_key").is_file())
        self.assertEqual(
            stat.S_IMODE((new_state / "secrets").stat().st_mode), 0o700
        )
        self.assertTrue((new_state / "state/servers.json").is_file())
        self.assertTrue(
            (new_state / "assets/gluetun/control-server-auth.toml").is_file()
        )
        self.assertFalse((new_state / ".monitor/monitor.log").exists())
        self.assertFalse((new_state / ".monitor/monitor.guard").exists())

        # Re-running without --force must refuse.
        with (
            patch.object(
                CLI.helpers, "_resolve_live_endpoint", return_value=(2, "", "")
            ),
            self.assertRaises(ValueError),
        ):
            CLI.migrate_checkout(old_checkout, code_dir, new_state)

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
        self.assertIn("gluetun-stack-1.2.3/lib/stack_cli.py", listing)
        self.assertIn("gluetun-stack-1.2.3/lib/country_ranking.py", listing)
        self.assertIn("gluetun-stack-1.2.3/VERSION", listing)
        self.assertFalse(
            any(
                "/.env" in item and not item.endswith(".env.example")
                for item in listing
            )
        )
        self.assertFalse(any("/secrets/" in item for item in listing))
        self.assertFalse(any("/tests/" in item for item in listing))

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
        self.assertIn('depends_on "python3"', formula_out.read_text())
        self.assertIn('opt_libexec', formula_out.read_text())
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
        env = {
            **os.environ,
            "GLUETUN_STACK_HOME": str(state_dir),
            "GLUETUN_STACK_PYTHON": sys.executable,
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
        pre_pf = json.loads(
            self._run_cli(code_dir, env, "countries", "--json").stdout
        )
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

        live_pf = json.loads(
            self._run_cli(code_dir, env, "countries", "--json").stdout
        )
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
            'stack_init_state_dir\n'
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
            HELPERS.dotenv_value(link_env, "TZ")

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
            HELPERS.dotenv_value(fresh_state / ".env", "DOWNLOADS_PATH"),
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

        starting = CLI.build_monitor_status(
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
        fresh = CLI.build_monitor_status(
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
        CLI.set_qbt_password(code_dir, state_dir, "first-password", check_running=False)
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
        before = CLI.collect_stack_status(code_dir, state_dir, probe=False)
        self.assertFalse(before["configured"]["qbt_password_set"])

        CLI.set_qbt_password(code_dir, state_dir, "rotated-both", check_running=False)
        after = CLI.collect_stack_status(code_dir, state_dir, probe=False)
        self.assertTrue(after["configured"]["qbt_password_set"])
        self.assertTrue(HELPERS.qbt_password_configured(conf_path.read_text()))
        self.assertTrue(HELPERS.qbt_password_configured(new_conf.read_text()))
        self.assertEqual(HELPERS.qbt_config_problems(new_conf.read_text()), [])

        # 2. Leak state never retains leaked exit_ip; degraded sets reachable=False.
        report_file = root / "leak-report.json"
        report_file.write_text(
            json.dumps({"exit_ip": "198.51.100.10", "webui_reachable": True}) + "\n"
        )
        report_file.chmod(0o600)
        leak_st = CLI.build_monitor_status(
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

        degraded_st = CLI.build_monitor_status(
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
            CLI.build_launchd_plist(downloads_bundle, state_dir, "/usr/bin/python3")

        (state_dir / ".env").write_text(
            "DOWNLOADS_PATH=/tmp\nPODMAN_COMPOSE_PROVIDER=/opt/homebrew/bin/docker-compose\n"
        )
        (state_dir / ".env").chmod(0o600)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PODMAN_COMPOSE_PROVIDER", None)
            plist_obj = CLI.build_launchd_plist(code_dir, state_dir, "/usr/bin/python3")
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
                CLI._validate_config_value(
                    bad_key, bad_val, code_dir=code_dir, state_dir=state_dir
                )

        # 5. Non-normalized /Volumes traversal and active-monitor key replacement fail.
        self.assertTrue(
            CLI.is_untrusted_code_location(
                Path("/Applications/../Volumes/Gluetun Stack/Gluetun Stack.app")
            )
        )
        wg_conf = root / "rotate.conf"
        wg_conf.write_text(f"[Interface]\nPrivateKey = {VALID_WG_KEY}\n")
        wg_conf.chmod(0o600)
        with (
            patch.object(
                CLI,
                "_assert_monitor_and_checker_inactive",
                side_effect=ValueError("a monitor or checker is still active"),
            ),
            self.assertRaises(ValueError),
        ):
            CLI.manage_wireguard_key(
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

        real_run_bounded = HELPERS._run_bounded

        def fake_bounded(cmd, *args, **kwargs):
            if cmd[0] == "podman" and "info" in cmd:
                return 0, b"false\n"
            if cmd[0] == "docker" and "info" in cmd:
                return 0, b"linux\n"
            if cmd[0] == "docker" and "version" in cmd:
                return 0, b"28.1.0\n"
            return real_run_bounded(cmd, *args, **kwargs)

        with (
            patch.object(CLI.shutil, "which", return_value="/usr/bin/podman"),
            patch.object(HELPERS, "_resolve_live_endpoint", side_effect=fake_resolve),
            patch.object(HELPERS, "_run_bounded", side_effect=fake_bounded),
            patch.object(HELPERS, "_cmd_compose_ready", return_value=0),
        ):
            rc = CLI.manage_runtime(
                code_dir,
                docker_state,
                ["select", "--runtime", "docker", "--context", "desktop-linux"],
            )
        self.assertEqual(rc, 0)
        saved_rt = HELPERS.runtime_load(docker_state / ".runtime.json")
        self.assertIsNotNone(saved_rt)
        assert saved_rt is not None
        self.assertEqual(saved_rt["engine"], "docker")
        self.assertEqual(saved_rt["name"], "desktop-linux")


if __name__ == "__main__":
    unittest.main()
