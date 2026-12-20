"""Offline regression tests for `gluetun-stack torrent` and loopback client."""

from __future__ import annotations

import base64
import contextlib
import http.server
import io
import json
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import parse_qs

from support import REPO, ScriptTestCase, load_script

STACK_CLI = load_script("stack_cli_torrent_test", "stack_cli.py")

HASH_A = "0123456789abcdef0123456789abcdef01234567"
HASH_B = "01234567fedcba9876543210fedcba9876543210"
HASH_C = "deadbeef0123456789abcdef0123456789abcdef"
TEST_CRED = "correct-horse-battery"


class _FakeQbtServer:
    """Ephemeral loopback HTTP server emulating qBittorrent v4/v5 Web API."""

    def __init__(
        self,
        *,
        expected_cred: str = TEST_CRED,
        webapi_version: str = "2.11.0",
        ban_on_login: bool = False,
    ) -> None:
        self.expected_cred = expected_cred
        self.webapi_version = webapi_version
        self.ban_on_login = ban_on_login
        self.login_attempts = 0
        self.requests: list[dict[str, Any]] = []
        self.torrents: list[dict[str, Any]] = [
            {
                "hash": HASH_A,
                "name": "Ubuntu Desktop ISO",
                "state": "downloading",
                "progress": 0.5,
                "size": 1000,
                "total_size": 2000,
                "dlspeed": 102400,
                "upspeed": 1024,
                "eta": 60,
                "save_path": "/downloads",
            },
            {
                "hash": HASH_B,
                "name": "Debian Netinst ISO",
                "state": "stalledUP",
                "progress": 1.0,
                "size": 500,
                "total_size": 500,
                "dlspeed": 0,
                "upspeed": 2048,
                "eta": 8640000,
                "save_path": "/downloads",
            },
            {
                "hash": HASH_C,
                "name": "Arch Linux ISO",
                "state": "pausedDL",
                "progress": 0.25,
                "size": 800,
                "total_size": 800,
                "dlspeed": 0,
                "upspeed": 0,
                "eta": 8640000,
                "save_path": "/downloads",
            },
        ]
        self.transfer: dict[str, Any] = {
            "dl_info_speed": 102400,
            "up_info_speed": 3072,
            "dl_info_data": 5000,
            "up_info_data": 1000,
            "connection_status": "connected",
        }
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: Any) -> None:
                return

            def _send(
                self,
                status: int,
                body: bytes,
                *,
                content_type: str = "text/plain; charset=utf-8",
                headers: dict[str, str] | None = None,
            ) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                if headers:
                    for key, val in headers.items():
                        self.send_header(key, val)
                self.end_headers()
                self.wfile.write(body)

            def _check_origin(self) -> bool:
                origin = self.headers.get("Origin")
                referer = self.headers.get("Referer")
                expected_origin = f"http://127.0.0.1:{outer.port}"
                return (
                    origin == expected_origin
                    and referer is not None
                    and referer.startswith(expected_origin)
                )

            def _authed(self) -> bool:
                cookie = self.headers.get("Cookie", "")
                return "SID=test-sid-token" in cookie

            def do_GET(self) -> None:
                outer.requests.append(
                    {
                        "method": "GET",
                        "path": self.path,
                        "origin": self.headers.get("Origin"),
                        "referer": self.headers.get("Referer"),
                    }
                )
                if not self._check_origin():
                    self._send(403, b"Bad origin")
                    return
                if not self._authed():
                    self._send(403, b"Forbidden")
                    return
                if self.path == "/api/v2/app/webapiVersion":
                    self._send(200, outer.webapi_version.encode("utf-8"))
                elif self.path == "/api/v2/transfer/info":
                    self._send(
                        200,
                        json.dumps(outer.transfer).encode("utf-8"),
                        content_type="application/json",
                    )
                elif self.path.startswith("/api/v2/torrents/info"):
                    self._send(
                        200,
                        json.dumps(outer.torrents).encode("utf-8"),
                        content_type="application/json",
                    )
                else:
                    self._send(404, b"Not found")

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length)
                outer.requests.append(
                    {
                        "method": "POST",
                        "path": self.path,
                        "origin": self.headers.get("Origin"),
                        "referer": self.headers.get("Referer"),
                        "content_type": self.headers.get("Content-Type", ""),
                        "body": raw_body,
                    }
                )
                if not self._check_origin():
                    self._send(403, b"Bad origin")
                    return
                if self.path == "/api/v2/auth/login":
                    outer.login_attempts += 1
                    if outer.ban_on_login:
                        self._send(403, b"Your IP address has been banned")
                        return
                    parsed = parse_qs(raw_body.decode("utf-8"))
                    user = parsed.get("username", [""])[0]
                    pw = parsed.get("password", [""])[0]
                    if user == "admin" and pw == outer.expected_cred:
                        self._send(
                            200,
                            b"Ok.",
                            headers={
                                "Set-Cookie": "SID=test-sid-token; HttpOnly; Path=/"
                            },
                        )
                    else:
                        self._send(200, b"Fails.")
                    return

                if not self._authed():
                    self._send(403, b"Forbidden")
                    return
                if self.path == "/api/v2/torrents/add":
                    self._send(200, b"Ok.")
                elif self.path in (
                    "/api/v2/torrents/pause",
                    "/api/v2/torrents/stop",
                    "/api/v2/torrents/resume",
                    "/api/v2/torrents/start",
                    "/api/v2/torrents/delete",
                ):
                    self._send(200, b"")
                else:
                    self._send(404, b"Not found")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        self._thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )

    def __enter__(self) -> _FakeQbtServer:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=2)


class TorrentCLITests(ScriptTestCase):
    def _make_state(
        self,
        *,
        stored_value: str | None = TEST_CRED,
        secret_mode: int = 0o600,
        profile: str = "full",
    ) -> Path:
        root = self.temporary_directory()
        state = root / "state"
        state.mkdir(mode=0o755)
        env_text = (
            f"DOWNLOADS_PATH={root / 'downloads'}\nSTACK_PROFILE={profile}\n"
        )
        if profile == "vpn-only":
            env_text += "VPN_PROXY_ENABLED=1\nVPN_MODE=port-forwarding-off\n"
        (state / ".env").write_text(env_text)
        if stored_value is not None:
            secrets_dir = state / "secrets"
            secrets_dir.mkdir(mode=0o700)
            pw_file = secrets_dir / "qbt_webui_password"
            pw_file.write_text(stored_value)
            pw_file.chmod(secret_mode)
        return state

    def _running_status(
        self, state: str = "running", ready: bool = True
    ) -> dict[str, Any]:
        return {
            "state": state,
            "monitor": {"running": state == "running", "ready": ready},
        }

    def test_validate_magnet_uri_accepts_hex_base32_and_v2_and_rejects_bad(self):
        hex_uri = f"magnet:?xt=urn:btih:{HASH_A}&dn=Ubuntu"
        uri, info_hash = STACK_CLI._validate_magnet_uri(hex_uri)
        self.assertEqual(uri, hex_uri)
        self.assertEqual(info_hash, HASH_A)

        b32 = base64.b32encode(bytes.fromhex(HASH_C)).decode("ascii")
        _, b32_hash = STACK_CLI._validate_magnet_uri(f"magnet:?xt=urn:btih:{b32}")
        self.assertEqual(b32_hash, HASH_C)

        v2_hex = "ab" * 32
        _, v2_hash = STACK_CLI._validate_magnet_uri(
            f"magnet:?xt=urn:btmh:1220{v2_hex}"
        )
        self.assertEqual(v2_hash, v2_hex)

        for bad in (
            "",
            "https://example.com/file.torrent",
            "magnet:?dn=NoHash",
            f"magnet:?xt=urn:btih:{HASH_A}\n",
            "magnet:?xt=urn:btih:short",
        ):
            with self.assertRaises(ValueError):
                STACK_CLI._validate_magnet_uri(bad)

    def test_validate_subfolder_rejects_traversal_and_absolute_paths(self):
        self.assertEqual(STACK_CLI._validate_torrent_subfolder(""), "")
        self.assertEqual(
            STACK_CLI._validate_torrent_subfolder("Linux/ISOs"), "Linux/ISOs"
        )
        for bad in ("/etc", "../escape", "a/../b", "a\\b", "a//b", "./a", "a\x00b"):
            with self.assertRaises(ValueError):
                STACK_CLI._validate_torrent_subfolder(bad)

    def test_loopback_client_rejects_non_loopback_host(self):
        with self.assertRaises(STACK_CLI.QbtClientError):
            STACK_CLI.QbtLoopbackClient(host="192.168.1.10", port=8080)

    def test_secret_reader_enforces_existence_and_mode_600(self):
        missing = self._make_state(stored_value=None)
        with self.assertRaisesRegex(ValueError, "qbt-password"):
            STACK_CLI._read_qbt_password_secret(missing)

        bad_mode = self._make_state(stored_value="fake-val", secret_mode=0o644)
        with self.assertRaisesRegex(ValueError, "mode 0600"):
            STACK_CLI._read_qbt_password_secret(bad_mode)

        ok = self._make_state(stored_value="fake-val\n", secret_mode=0o600)
        self.assertEqual(STACK_CLI._read_qbt_password_secret(ok), "fake-val")

    def test_fail_closed_gate_rejects_vpn_only_stopped_and_unmonitored(self):
        vpn_only = self._make_state(profile="vpn-only")
        with self.assertRaisesRegex(ValueError, "vpn-only"):
            STACK_CLI.manage_torrent(REPO, vpn_only, ["list"])

        state = self._make_state()
        for status_obj in (
            self._running_status(state="stopped", ready=False),
            self._running_status(state="running_unmonitored", ready=False),
            self._running_status(state="running", ready=False),
        ):
            with (
                mock.patch.object(
                    STACK_CLI, "collect_stack_status", return_value=status_obj
                ),
                self.assertRaisesRegex(ValueError, "not verified and running"),
            ):
                STACK_CLI.manage_torrent(REPO, state, ["list"])

    def test_single_auth_failure_never_retries_login(self):
        state = self._make_state(stored_value="wrong-cred")
        with (
            _FakeQbtServer(expected_cred="right-cred") as srv,
            mock.patch.object(
                STACK_CLI,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(STACK_CLI.helpers, "port_in_use", return_value=True),
        ):
            with self.assertRaisesRegex(
                STACK_CLI.QbtClientError, "invalid qBittorrent password"
            ):
                STACK_CLI.manage_torrent(REPO, state, ["list"], qbt_port=srv.port)
            self.assertEqual(srv.login_attempts, 1)

        with (
            _FakeQbtServer(ban_on_login=True) as srv,
            mock.patch.object(
                STACK_CLI,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(STACK_CLI.helpers, "port_in_use", return_value=True),
        ):
            with self.assertRaisesRegex(STACK_CLI.QbtClientError, "IP banned"):
                STACK_CLI.manage_torrent(REPO, state, ["list"], qbt_port=srv.port)
            self.assertEqual(srv.login_attempts, 1)

    def test_list_filters_and_json_schema(self):
        state = self._make_state()
        with (
            _FakeQbtServer() as srv,
            mock.patch.object(
                STACK_CLI,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(STACK_CLI.helpers, "port_in_use", return_value=True),
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = STACK_CLI.manage_torrent(
                    REPO,
                    state,
                    ["list", "--filter", "completed", "--json"],
                    qbt_port=srv.port,
                )
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["schema_version"], 1)
            self.assertEqual(payload["filter"], "completed")
            self.assertEqual(payload["count"], 1)
            self.assertEqual(payload["torrents"][0]["hash"], HASH_B)

            buf_active = io.StringIO()
            with contextlib.redirect_stdout(buf_active):
                STACK_CLI.manage_torrent(
                    REPO,
                    state,
                    ["list", "--filter", "active", "--json"],
                    qbt_port=srv.port,
                )
            active_hashes = [
                t["hash"] for t in json.loads(buf_active.getvalue())["torrents"]
            ]
            self.assertEqual(active_hashes, [HASH_A, HASH_C])

    def test_add_magnet_torrent_file_and_stdin_with_v5_and_reject_symlink(self):
        state = self._make_state()
        torrent_file = state.parent / "sample.torrent"
        torrent_file.write_bytes(b"d4:info4:teste")
        symlink_file = state.parent / "link.torrent"
        symlink_file.symlink_to(torrent_file)

        # Symlink rejected before hitting API.
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            STACK_CLI.manage_torrent(REPO, state, ["add", str(symlink_file)])

        with (
            _FakeQbtServer(webapi_version="2.11.0") as srv,
            mock.patch.object(
                STACK_CLI,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(STACK_CLI.helpers, "port_in_use", return_value=True),
        ):
            stdin_buf = io.StringIO(
                f"magnet:?xt=urn:btih:{HASH_A}\n\n{torrent_file}\n"
            )
            out_buf = io.StringIO()
            with contextlib.redirect_stdout(out_buf):
                rc = STACK_CLI.manage_torrent(
                    REPO,
                    state,
                    ["add", "--paused", "--subfolder", "Linux", "--json", "-"],
                    qbt_port=srv.port,
                    stdin=stdin_buf,
                )
            self.assertEqual(rc, 0)
            parsed = json.loads(out_buf.getvalue())
            self.assertEqual(parsed["save_path"], "/downloads/Linux")
            self.assertTrue(parsed["paused"])
            self.assertEqual(len(parsed["added"]), 2)
            add_reqs = [
                r for r in srv.requests if r["path"] == "/api/v2/torrents/add"
            ]
            self.assertEqual(len(add_reqs), 2)
            self.assertIn(b'name="stopped"\r\n\r\ntrue', add_reqs[0]["body"])
            self.assertIn(
                b'name="savepath"\r\n\r\n/downloads/Linux', add_reqs[0]["body"]
            )
            self.assertIn(b'filename="sample.torrent"', add_reqs[1]["body"])

    def test_pause_resume_v4_vs_v5_and_prefix_resolution_and_safe_remove(self):
        state = self._make_state()
        for api_ver, pause_path, resume_path in (
            ("2.11.0", "/api/v2/torrents/stop", "/api/v2/torrents/start"),
            ("2.9.3", "/api/v2/torrents/pause", "/api/v2/torrents/resume"),
        ):
            with (
                self.subTest(api_ver=api_ver),
                _FakeQbtServer(webapi_version=api_ver) as srv,
                mock.patch.object(
                    STACK_CLI,
                    "collect_stack_status",
                    return_value=self._running_status(),
                ),
                mock.patch.object(STACK_CLI.helpers, "port_in_use", return_value=True),
            ):
                # Ambiguous prefix fails closed.
                with self.assertRaisesRegex(ValueError, "ambiguous"):
                    STACK_CLI.manage_torrent(
                        REPO, state, ["pause", "01234567"], qbt_port=srv.port
                    )
                # Unknown prefix fails closed.
                with self.assertRaisesRegex(ValueError, "no torrent found"):
                    STACK_CLI.manage_torrent(
                        REPO, state, ["pause", "ffffffff"], qbt_port=srv.port
                    )
                # remove --all is refused.
                with self.assertRaisesRegex(ValueError, "refusing --all"):
                    STACK_CLI.manage_torrent(
                        REPO, state, ["remove", "--all"], qbt_port=srv.port
                    )

                with contextlib.redirect_stdout(io.StringIO()):
                    STACK_CLI.manage_torrent(
                        REPO, state, ["pause", "012345678"], qbt_port=srv.port
                    )
                    STACK_CLI.manage_torrent(
                        REPO, state, ["resume", "--all"], qbt_port=srv.port
                    )
                    STACK_CLI.manage_torrent(
                        REPO, state, ["remove", "dead"], qbt_port=srv.port
                    )
                    STACK_CLI.manage_torrent(
                        REPO,
                        state,
                        ["remove", "--delete-files", "deadbeef"],
                        qbt_port=srv.port,
                    )

                paths = [r["path"] for r in srv.requests]
                self.assertIn(pause_path, paths)
                self.assertIn(resume_path, paths)
                del_reqs = [
                    r
                    for r in srv.requests
                    if r["path"] == "/api/v2/torrents/delete"
                ]
                self.assertEqual(len(del_reqs), 2)
                self.assertIn(b"deleteFiles=false", del_reqs[0]["body"])
                self.assertIn(b"deleteFiles=true", del_reqs[1]["body"])

    def test_check_flag_invokes_checker_and_fails_closed(self):
        state = self._make_state()
        fake_res = mock.Mock(returncode=3)
        with (
            mock.patch.object(
                STACK_CLI,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(STACK_CLI.helpers, "port_in_use", return_value=True),
            mock.patch.object(
                STACK_CLI.subprocess, "run", return_value=fake_res
            ) as run_mock,
            self.assertRaisesRegex(ValueError, "exit 3"),
        ):
            STACK_CLI.manage_torrent(REPO, state, ["list", "--check"])
        self.assertTrue(
            str(run_mock.call_args[0][0][0]).endswith("check-connection.sh")
        )

    def test_empty_filter_human_output_add_hash_and_config_help(self):
        state = self._make_state()
        empty_transfer = {"dl_info_speed": 0, "up_info_speed": 0}
        self.assertIn(
            "No active torrents.",
            STACK_CLI._format_torrent_list_human(
                empty_transfer, [], filter_name="active"
            ),
        )
        self.assertIn(
            "No completed torrents.",
            STACK_CLI._format_torrent_list_human(
                empty_transfer, [], filter_name="completed"
            ),
        )
        self.assertIn(
            "No torrents.",
            STACK_CLI._format_torrent_list_human(empty_transfer, [], filter_name="all"),
        )

        with (
            _FakeQbtServer() as srv,
            mock.patch.object(
                STACK_CLI,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(STACK_CLI.helpers, "port_in_use", return_value=True),
        ):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = STACK_CLI.manage_torrent(
                    REPO,
                    state,
                    ["add", f"magnet:?xt=urn:btih:{HASH_A}"],
                    qbt_port=srv.port,
                )
            self.assertEqual(rc, 0)
            self.assertIn(f"[{HASH_A[:8]}]", out.getvalue())

        help_buf = io.StringIO()
        with contextlib.redirect_stdout(help_buf):
            STACK_CLI.manage_config(REPO, state, ["--help"])
        self.assertIn("[--watch-path PATH]", help_buf.getvalue())
        self.assertIn("[--tracker-mode public|private]", help_buf.getvalue())

    def test_torrent_private_flag_and_mode_mismatch_warnings(self) -> None:
        priv_torrent = (
            b"d4:infod6:lengthi100e4:name11:private.iso"
            b"12:piece lengthi16384e6:pieces20:01234567890123456789"
            b"7:privatei1eee"
        )
        pub_torrent = (
            b"d4:infod6:lengthi100e4:name10:public.iso"
            b"12:piece lengthi16384e6:pieces20:01234567890123456789"
            b"ee"
        )
        zero_torrent = (
            b"d4:infod6:lengthi100e4:name8:zero.iso"
            b"12:piece lengthi16384e6:pieces20:01234567890123456789"
            b"7:privatei0eee"
        )
        self.assertTrue(STACK_CLI._torrent_is_private(priv_torrent))
        self.assertFalse(STACK_CLI._torrent_is_private(pub_torrent))
        self.assertFalse(STACK_CLI._torrent_is_private(zero_torrent))

        state = self._make_state()
        priv_path = state / "private.torrent"
        pub_path = state / "public.torrent"
        priv_path.write_bytes(priv_torrent)
        pub_path.write_bytes(pub_torrent)

        with (
            _FakeQbtServer() as srv,
            mock.patch.object(
                STACK_CLI,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(STACK_CLI.helpers, "port_in_use", return_value=True),
        ):
            # Private torrent added in public mode emits non-blocking warning.
            (state / ".env").write_text("TRACKER_MODE=public\n")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = STACK_CLI.manage_torrent(
                    REPO,
                    state,
                    ["add", "--json", str(priv_path)],
                    qbt_port=srv.port,
                )
            self.assertEqual(rc, 0)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["tracker_mode"], "public")
            self.assertTrue(payload["added"][0]["is_private"])
            self.assertTrue(
                any("public-tracker mode" in w for w in payload["warnings"])
            )

            # Magnet + public torrent in private mode emit non-blocking warnings.
            (state / ".env").write_text("TRACKER_MODE=private\n")
            out2 = io.StringIO()
            with contextlib.redirect_stdout(out2):
                rc2 = STACK_CLI.manage_torrent(
                    REPO,
                    state,
                    [
                        "add",
                        "--json",
                        f"magnet:?xt=urn:btih:{HASH_A}",
                        str(pub_path),
                    ],
                    qbt_port=srv.port,
                )
            self.assertEqual(rc2, 0)
            payload2 = json.loads(out2.getvalue())
            self.assertEqual(payload2["tracker_mode"], "private")
            self.assertEqual(len(payload2["warnings"]), 2)
            self.assertTrue(any("Magnet link" in w for w in payload2["warnings"]))
            self.assertTrue(any("Public torrent" in w for w in payload2["warnings"]))

    def test_torrent_is_private_handles_non_bytes_dict_key_cleanly(self) -> None:
        self.assertIsNone(STACK_CLI._torrent_is_private(b"di1e1:xe"))


if __name__ == "__main__":
    unittest.main()
