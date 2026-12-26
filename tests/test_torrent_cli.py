"""Offline regression tests for `gluetun-stack torrent` and loopback client."""

from __future__ import annotations

import base64
import contextlib
import http.server
import io
import json
import threading
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import parse_qs

from support import REPO, ScriptTestCase

# support puts lib/ on sys.path, so the package imports must follow it.
# isort: split
from gluetun_stack import qbt_client as QBT_CLIENT
from gluetun_stack.cli import config as CLI_CONFIG
from gluetun_stack.cli import torrent as CLI_TORRENT
from gluetun_stack.cli import torrent_session as CLI_TORRENT_SESSION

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
        v53_auth: bool = False,
    ) -> None:
        self.expected_cred = expected_cred
        self.webapi_version = webapi_version
        self.ban_on_login = ban_on_login
        self.v53_auth = v53_auth
        self.login_attempts = 0
        self.logouts = 0
        self.server_state: dict[str, Any] = {"last_external_address_v4": "203.0.113.20"}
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
        self.turtle_mode = False
        self.preferences: dict[str, Any] = {
            "dl_limit": 0,
            "up_limit": 0,
            "alt_dl_limit": 512 * 1024,
            "alt_up_limit": 100 * 1024,
            "scheduler_enabled": False,
            "schedule_from_hour": 8,
            "schedule_from_min": 0,
            "schedule_to_hour": 20,
            "schedule_to_min": 0,
            "scheduler_days": 0,
            "max_ratio_enabled": False,
            "max_ratio": -1,
            "max_seeding_time_enabled": False,
            "max_seeding_time": -1,
            "max_inactive_seeding_time_enabled": False,
            "max_inactive_seeding_time": -1,
            "max_ratio_act": 0,
            "share_limits_mode": "MatchAny",
        }
        self.export_payload: bytes = (
            b"d4:infod6:lengthi100e4:name11:private.iso"
            b"12:piece lengthi16384e6:pieces20:01234567890123456789"
            b"7:privatei1eee"
        )
        self.export_status = 200
        self.categories: set[str] = set()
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
                if outer.v53_auth:
                    return f"QBT_SID_{outer.port}=test-v53-token" in cookie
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
                elif self.path == "/api/v2/app/preferences":
                    self._send(
                        200,
                        json.dumps(outer.preferences).encode("utf-8"),
                        content_type="application/json",
                    )
                elif self.path == "/api/v2/transfer/speedLimitsMode":
                    self._send(200, b"1" if outer.turtle_mode else b"0")
                elif self.path == "/api/v2/transfer/info":
                    self._send(
                        200,
                        json.dumps(outer.transfer).encode("utf-8"),
                        content_type="application/json",
                    )
                elif self.path.startswith("/api/v2/sync/maindata"):
                    self._send(
                        200,
                        json.dumps({"server_state": outer.server_state}).encode(),
                        content_type="application/json",
                    )
                elif self.path.startswith("/api/v2/torrents/info"):
                    self._send(
                        200,
                        json.dumps(outer.torrents).encode("utf-8"),
                        content_type="application/json",
                    )
                elif self.path.startswith("/api/v2/torrents/export"):
                    if outer.export_status == 200:
                        self._send(
                            200,
                            outer.export_payload,
                            content_type="application/x-bittorrent",
                        )
                    else:
                        self._send(outer.export_status, b"Metadata not available")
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
                        if outer.v53_auth:
                            self._send(
                                204,
                                b"",
                                headers={
                                    "Set-Cookie": (
                                        f"QBT_SID_{outer.port}=test-v53-token; "
                                        "HttpOnly; SameSite=Lax; path=/"
                                    )
                                },
                            )
                        else:
                            self._send(
                                200,
                                b"Ok.",
                                headers={
                                    "Set-Cookie": "SID=test-sid-token; HttpOnly; Path=/"
                                },
                            )
                    elif outer.v53_auth:
                        self._send(401, b"Unauthorized")
                    else:
                        self._send(200, b"Fails.")
                    return

                if not self._authed():
                    self._send(403, b"Forbidden")
                    return
                if self.path == "/api/v2/auth/logout":
                    outer.logouts += 1
                    self._send(200, b"")
                elif self.path == "/api/v2/torrents/add":
                    self._send(200, b"Ok.")
                elif self.path == "/api/v2/transfer/toggleSpeedLimitsMode":
                    outer.turtle_mode = not outer.turtle_mode
                    self._send(200, b"")
                elif self.path == "/api/v2/app/setPreferences":
                    parsed = parse_qs(raw_body.decode("utf-8"))
                    patch_raw = parsed.get("json", ["{}"])[0]
                    outer.preferences.update(json.loads(patch_raw))
                    self._send(200, b"")
                elif self.path in (
                    "/api/v2/torrents/setDownloadLimit",
                    "/api/v2/torrents/setUploadLimit",
                ):
                    parsed = parse_qs(raw_body.decode("utf-8"))
                    target_hashes = set(parsed.get("hashes", [""])[0].split("|"))
                    lim = int(parsed.get("limit", ["0"])[0])
                    key = (
                        "dl_limit"
                        if self.path.endswith("DownloadLimit")
                        else "up_limit"
                    )
                    for item in outer.torrents:
                        if item["hash"] in target_hashes:
                            item[key] = lim
                    self._send(200, b"")
                elif self.path in (
                    "/api/v2/torrents/createCategory",
                    "/api/v2/torrents/setCategory",
                ):
                    form = parse_qs(raw_body.decode("utf-8"), keep_blank_values=True)
                    name = form["category"][0]
                    known = name in outer.categories
                    if self.path.endswith("createCategory"):
                        outer.categories.add(name)
                        self._send(409 if known else 200, b"")
                    elif name and not known:
                        self._send(409, b"Category does not exist")
                    else:
                        for item in outer.torrents:
                            if item["hash"] in form["hashes"][0].split("|"):
                                item["category"] = name
                        self._send(200, b"")
                elif self.path in (
                    "/api/v2/torrents/addTags",
                    "/api/v2/torrents/removeTags",
                ):
                    form = parse_qs(raw_body.decode("utf-8"))
                    named = set(form["tags"][0].split(","))
                    for item in outer.torrents:
                        if item["hash"] in form["hashes"][0].split("|"):
                            have = {t for t in item.get("tags", "").split(", ") if t}
                            have = (
                                have | named
                                if self.path.endswith("addTags")
                                else have - named
                            )
                            item["tags"] = ", ".join(sorted(have))
                    self._send(200, b"")
                elif self.path in (
                    "/api/v2/torrents/pause",
                    "/api/v2/torrents/stop",
                    "/api/v2/torrents/resume",
                    "/api/v2/torrents/start",
                    "/api/v2/torrents/delete",
                    "/api/v2/torrents/setShareLimits",
                    "/api/v2/torrents/reannounce",
                    "/api/v2/torrents/recheck",
                ):
                    self._send(200, b"")
                else:
                    self._send(404, b"Not found")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        self._thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )

    def __enter__(self) -> _FakeQbtServer:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=2)


class QbtSessionTests(ScriptTestCase):
    def test_a_session_ends_with_the_client(self) -> None:
        # qBittorrent keeps 15 sessions and drops the oldest, so sessions that
        # scripts leave behind would sign out the app.
        for v53_auth in (False, True):
            with (
                self.subTest(v53_auth=v53_auth),
                _FakeQbtServer(v53_auth=v53_auth) as srv,
            ):
                with QBT_CLIENT.QbtLoopbackClient(port=srv.port) as client:
                    client.login(TEST_CRED)
                    self.assertEqual(client.external_ipv4(), "203.0.113.20")
                    self.assertEqual(srv.logouts, 0)
                self.assertEqual(srv.logouts, 1)

    def test_a_torrent_command_leaves_no_session_behind(self) -> None:
        state = self.temporary_directory()
        running = mock.patch.object(
            CLI_TORRENT_SESSION, "require_verified_qbt_running"
        )
        password = mock.patch.object(
            CLI_TORRENT_SESSION, "read_qbt_password_secret", return_value=TEST_CRED
        )
        for arguments in (["list", "--json"], ["limit", "--json"]):
            with (
                self.subTest(arguments=arguments),
                running,
                password,
                _FakeQbtServer() as srv,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                CLI_TORRENT.manage_torrent(REPO, state, arguments, qbt_port=srv.port)
                self.assertEqual((srv.login_attempts, srv.logouts), (1, 1))

    def test_closing_without_a_session_or_a_server_is_quiet(self) -> None:
        with _FakeQbtServer() as srv:
            with QBT_CLIENT.QbtLoopbackClient(port=srv.port):
                pass
            self.assertEqual(srv.requests, [])
            client = QBT_CLIENT.QbtLoopbackClient(port=srv.port)
            client.login(TEST_CRED)
        client.close()

    def test_no_reported_address_is_an_empty_answer(self) -> None:
        with _FakeQbtServer() as srv:
            srv.server_state = {}
            with QBT_CLIENT.QbtLoopbackClient(port=srv.port) as client:
                client.login(TEST_CRED)
                self.assertEqual(client.external_ipv4(), "")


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
        uri, info_hash = QBT_CLIENT.validate_magnet_uri(hex_uri)
        self.assertEqual(uri, hex_uri)
        self.assertEqual(info_hash, HASH_A)

        b32 = base64.b32encode(bytes.fromhex(HASH_C)).decode("ascii")
        _, b32_hash = QBT_CLIENT.validate_magnet_uri(f"magnet:?xt=urn:btih:{b32}")
        self.assertEqual(b32_hash, HASH_C)

        v2_hex = "ab" * 32
        _, v2_hash = QBT_CLIENT.validate_magnet_uri(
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
                QBT_CLIENT.validate_magnet_uri(bad)

    def test_validate_subfolder_rejects_traversal_and_absolute_paths(self):
        self.assertEqual(QBT_CLIENT.validate_torrent_subfolder(""), "")
        self.assertEqual(
            QBT_CLIENT.validate_torrent_subfolder("Linux/ISOs"), "Linux/ISOs"
        )
        for bad in ("/etc", "../escape", "a/../b", "a\\b", "a//b", "./a", "a\x00b"):
            with self.assertRaises(ValueError):
                QBT_CLIENT.validate_torrent_subfolder(bad)

    def test_loopback_client_rejects_non_loopback_host(self):
        with self.assertRaises(QBT_CLIENT.QbtClientError):
            QBT_CLIENT.QbtLoopbackClient(host="192.168.1.10", port=8080)

    def test_secret_reader_enforces_existence_and_mode_600(self):
        missing = self._make_state(stored_value=None)
        with self.assertRaisesRegex(ValueError, "qbt-password"):
            QBT_CLIENT.read_qbt_password_secret(missing)

        bad_mode = self._make_state(stored_value="fake-val", secret_mode=0o644)
        with self.assertRaisesRegex(ValueError, "mode 0600"):
            QBT_CLIENT.read_qbt_password_secret(bad_mode)

        ok = self._make_state(stored_value="fake-val\n", secret_mode=0o600)
        self.assertEqual(QBT_CLIENT.read_qbt_password_secret(ok), "fake-val")

    def test_fail_closed_gate_rejects_vpn_only_stopped_and_unmonitored(self):
        vpn_only = self._make_state(profile="vpn-only")
        with self.assertRaisesRegex(ValueError, "vpn-only"):
            CLI_TORRENT.manage_torrent(REPO, vpn_only, ["list"])

        state = self._make_state()
        for status_obj in (
            self._running_status(state="stopped", ready=False),
            self._running_status(state="running_unmonitored", ready=False),
            self._running_status(state="running", ready=False),
        ):
            with (
                mock.patch.object(
                    CLI_TORRENT_SESSION, "collect_stack_status", return_value=status_obj
                ),
                self.assertRaisesRegex(ValueError, "not verified and running"),
            ):
                CLI_TORRENT.manage_torrent(REPO, state, ["list"])

    def test_single_auth_failure_never_retries_login(self):
        state = self._make_state(stored_value="wrong-cred")
        with (
            _FakeQbtServer(expected_cred="right-cred") as srv,
            mock.patch.object(
                CLI_TORRENT_SESSION,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(CLI_TORRENT_SESSION, "port_in_use", return_value=True),
        ):
            with self.assertRaisesRegex(
                QBT_CLIENT.QbtClientError, "invalid qBittorrent password"
            ):
                CLI_TORRENT.manage_torrent(REPO, state, ["list"], qbt_port=srv.port)
            self.assertEqual(srv.login_attempts, 1)

        with (
            _FakeQbtServer(ban_on_login=True) as srv,
            mock.patch.object(
                CLI_TORRENT_SESSION,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(CLI_TORRENT_SESSION, "port_in_use", return_value=True),
        ):
            with self.assertRaisesRegex(QBT_CLIENT.QbtClientError, "IP banned"):
                CLI_TORRENT.manage_torrent(REPO, state, ["list"], qbt_port=srv.port)
            self.assertEqual(srv.login_attempts, 1)

    def test_list_filters_and_json_schema(self):
        state = self._make_state()
        with (
            _FakeQbtServer() as srv,
            mock.patch.object(
                CLI_TORRENT_SESSION,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(CLI_TORRENT_SESSION, "port_in_use", return_value=True),
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = CLI_TORRENT.manage_torrent(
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
                CLI_TORRENT.manage_torrent(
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
            CLI_TORRENT.manage_torrent(REPO, state, ["add", str(symlink_file)])

        with (
            _FakeQbtServer(webapi_version="2.11.0") as srv,
            mock.patch.object(
                CLI_TORRENT_SESSION,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(CLI_TORRENT_SESSION, "port_in_use", return_value=True),
        ):
            stdin_buf = io.StringIO(
                f"magnet:?xt=urn:btih:{HASH_A}\n\n{torrent_file}\n"
            )
            out_buf = io.StringIO()
            with contextlib.redirect_stdout(out_buf):
                rc = CLI_TORRENT.manage_torrent(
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

    @contextlib.contextmanager
    def _running_stack(self) -> Iterator[None]:
        with (
            mock.patch.object(
                CLI_TORRENT_SESSION,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(CLI_TORRENT_SESSION, "port_in_use", return_value=True),
        ):
            yield

    def test_labels_are_set_listed_and_filtered(self) -> None:
        state = self._make_state()
        magnet = "magnet:?xt=urn:btih:" + "c" * 40

        def run(*args: str) -> str:
            shown = io.StringIO()
            with contextlib.redirect_stdout(shown):
                self.assertEqual(
                    CLI_TORRENT.manage_torrent(
                        REPO, state, list(args), qbt_port=srv.port
                    ),
                    0,
                )
            return shown.getvalue()

        with _FakeQbtServer() as srv, self._running_stack():
            first = srv.torrents[0]["hash"]
            run("add", "--category", "films/old", "--tag", "a", "--tag=b c", magnet)
            body = next(
                r["body"]
                for r in srv.requests
                if r["path"] == "/api/v2/torrents/add"
            )
            self.assertIn(b'name="category"\r\n\r\nfilms/old\r\n', body)
            self.assertIn(b'name="tags"\r\n\r\na,b c\r\n', body)

            run("label", "--category", "tv", "--tag", "new", "--tag", "hd", first)
            # A category that exists already is no error.
            run("label", "--category=tv", "--untag", "new", first)
            self.assertEqual(srv.torrents[0]["category"], "tv")
            self.assertEqual(srv.torrents[0]["tags"], "hd")
            self.assertIn("[tv; hd]", run("list"))
            both = ("--category", "tv", "--tag", "hd", "--json")
            self.assertEqual(json.loads(run("list", *both))["count"], 1)
            for other in (("--category", "films"), ("--tag", "hd", "--tag", "x")):
                self.assertEqual(json.loads(run("list", *other, "--json"))["count"], 0)
            run("label", "--no-category", first)
            self.assertEqual(srv.torrents[0]["category"], "")

    def test_bad_labels_never_reach_qbittorrent(self) -> None:
        state = self._make_state()
        with _FakeQbtServer() as srv, self._running_stack():
            for args in (
                ("label", "abcd"),
                ("label", "--category", "tv"),
                ("label", "--category", "/tv", "abcd"),
                ("label", "--category", "a//b", "abcd"),
                ("label", "--category", "a\\b", "abcd"),
                ("label", "--tag", "a,b", "abcd"),
                ("label", "--tag", "a\nb", "abcd"),
                ("label", "--tag", "x" * 65, "abcd"),
                ("label", "--tag"),
                ("add", "--category", "", "magnet:?xt=urn:btih:" + "c" * 40),
            ):
                with self.subTest(args=args), self.assertRaises(ValueError):
                    CLI_TORRENT.manage_torrent(
                        REPO, state, list(args), qbt_port=srv.port
                    )
            self.assertEqual(srv.requests, [])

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
                    CLI_TORRENT_SESSION,
                    "collect_stack_status",
                    return_value=self._running_status(),
                ),
                mock.patch.object(
                    CLI_TORRENT_SESSION, "port_in_use", return_value=True
                ),
            ):
                # Ambiguous prefix fails closed.
                with self.assertRaisesRegex(ValueError, "ambiguous"):
                    CLI_TORRENT.manage_torrent(
                        REPO, state, ["pause", "01234567"], qbt_port=srv.port
                    )
                # Unknown prefix fails closed.
                with self.assertRaisesRegex(ValueError, "no torrent found"):
                    CLI_TORRENT.manage_torrent(
                        REPO, state, ["pause", "ffffffff"], qbt_port=srv.port
                    )
                # remove --all is refused.
                with self.assertRaisesRegex(ValueError, "refusing --all"):
                    CLI_TORRENT.manage_torrent(
                        REPO, state, ["remove", "--all"], qbt_port=srv.port
                    )

                with contextlib.redirect_stdout(io.StringIO()):
                    CLI_TORRENT.manage_torrent(
                        REPO, state, ["pause", "012345678"], qbt_port=srv.port
                    )
                    CLI_TORRENT.manage_torrent(
                        REPO, state, ["resume", "--all"], qbt_port=srv.port
                    )
                    CLI_TORRENT.manage_torrent(
                        REPO, state, ["remove", "dead"], qbt_port=srv.port
                    )
                    CLI_TORRENT.manage_torrent(
                        REPO,
                        state,
                        ["remove", "--delete-files", "deadbeef"],
                        qbt_port=srv.port,
                    )

                paths = [r["path"] for r in srv.requests]
                self.assertIn(pause_path, paths)
                self.assertIn(resume_path, paths)
                del_reqs = [
                    r for r in srv.requests if r["path"] == "/api/v2/torrents/delete"
                ]
                self.assertEqual(len(del_reqs), 2)
                self.assertIn(b"deleteFiles=false", del_reqs[0]["body"])
                self.assertIn(b"deleteFiles=true", del_reqs[1]["body"])

    def test_check_flag_invokes_checker_and_fails_closed(self):
        state = self._make_state()
        fake_res = mock.Mock(returncode=3)
        with (
            mock.patch.object(
                CLI_TORRENT_SESSION,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(CLI_TORRENT_SESSION, "port_in_use", return_value=True),
            mock.patch.object(
                CLI_TORRENT_SESSION.subprocess, "run", return_value=fake_res
            ) as run_mock,
            self.assertRaisesRegex(ValueError, "exit 3"),
        ):
            CLI_TORRENT.manage_torrent(REPO, state, ["list", "--check"])
        self.assertTrue(
            str(run_mock.call_args[0][0][0]).endswith("check-connection.sh")
        )

    def test_empty_filter_human_output_add_hash_and_config_help(self):
        state = self._make_state()
        empty_transfer = {"dl_info_speed": 0, "up_info_speed": 0}
        self.assertIn(
            "No active torrents.",
            CLI_TORRENT._format_torrent_list_human(
                empty_transfer, [], filter_name="active"
            ),
        )
        self.assertIn(
            "No completed torrents.",
            CLI_TORRENT._format_torrent_list_human(
                empty_transfer, [], filter_name="completed"
            ),
        )
        self.assertIn(
            "No torrents.",
            CLI_TORRENT._format_torrent_list_human(
                empty_transfer, [], filter_name="all"
            ),
        )

        with (
            _FakeQbtServer() as srv,
            mock.patch.object(
                CLI_TORRENT_SESSION,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(CLI_TORRENT_SESSION, "port_in_use", return_value=True),
        ):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = CLI_TORRENT.manage_torrent(
                    REPO,
                    state,
                    ["add", f"magnet:?xt=urn:btih:{HASH_A}"],
                    qbt_port=srv.port,
                )
            self.assertEqual(rc, 0)
            self.assertIn(f"[{HASH_A[:8]}]", out.getvalue())

        help_buf = io.StringIO()
        with contextlib.redirect_stdout(help_buf):
            CLI_CONFIG.manage_config(REPO, state, ["--help"])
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
        self.assertTrue(QBT_CLIENT.torrent_is_private(priv_torrent))
        self.assertFalse(QBT_CLIENT.torrent_is_private(pub_torrent))
        self.assertFalse(QBT_CLIENT.torrent_is_private(zero_torrent))

        state = self._make_state()
        priv_path = state / "private.torrent"
        pub_path = state / "public.torrent"
        priv_path.write_bytes(priv_torrent)
        pub_path.write_bytes(pub_torrent)

        with (
            _FakeQbtServer() as srv,
            mock.patch.object(
                CLI_TORRENT_SESSION,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(CLI_TORRENT_SESSION, "port_in_use", return_value=True),
        ):
            # Private torrent added in public mode emits non-blocking warning.
            (state / ".env").write_text("TRACKER_MODE=public\n")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = CLI_TORRENT.manage_torrent(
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
                rc2 = CLI_TORRENT.manage_torrent(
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
        self.assertIsNone(QBT_CLIENT.torrent_is_private(b"di1e1:xe"))

    def test_throttle_idempotent_and_toggle_and_status(self) -> None:
        state = self._make_state()
        with (
            _FakeQbtServer() as srv,
            mock.patch.object(
                CLI_TORRENT_SESSION,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(CLI_TORRENT_SESSION, "port_in_use", return_value=True),
        ):

            def run_json(*args: str) -> dict[str, Any]:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = CLI_TORRENT.manage_torrent(
                        REPO, state, [*args, "--json"], qbt_port=srv.port
                    )
                self.assertEqual(rc, 0)
                return json.loads(buf.getvalue())

            st0 = run_json("throttle", "status")
            self.assertFalse(st0["turtle_mode"])
            self.assertFalse(st0["changed"])

            on1 = run_json("throttle", "on")
            self.assertTrue(on1["turtle_mode"])
            self.assertTrue(on1["changed"])

            # Idempotent: calling `on` again does not toggle.
            on2 = run_json("throttle", "on")
            self.assertTrue(on2["turtle_mode"])
            self.assertFalse(on2["changed"])

            tog = run_json("throttle", "toggle")
            self.assertFalse(tog["turtle_mode"])
            self.assertTrue(tog["changed"])

            off_noop = run_json("throttle", "off")
            self.assertFalse(off_noop["turtle_mode"])
            self.assertFalse(off_noop["changed"])

    def test_limit_global_alt_per_torrent_and_protected_pref_block(self) -> None:
        state = self._make_state()
        with self.assertRaisesRegex(ValueError, "cannot be combined"):
            CLI_TORRENT.manage_torrent(
                REPO, state, ["limit", "--alt", "--hash", "dead", "--down", "100"]
            )

        with (
            _FakeQbtServer() as srv,
            mock.patch.object(
                CLI_TORRENT_SESSION,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(CLI_TORRENT_SESSION, "port_in_use", return_value=True),
        ):
            # Protected QBT_SETTINGS key must always be refused by client.
            client = QBT_CLIENT.QbtLoopbackClient(port=srv.port)
            client.login(TEST_CRED)
            with self.assertRaisesRegex(QBT_CLIENT.QbtClientError, "protected"):
                client.set_preferences({"current_network_interface": "eth0"})

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                CLI_TORRENT.manage_torrent(
                    REPO,
                    state,
                    ["limit", "--down", "2000", "--up", "500", "--json"],
                    qbt_port=srv.port,
                )
            res = json.loads(buf.getvalue())
            self.assertEqual(res["dl_limit_bytes"], 2000 * 1024)
            self.assertEqual(res["up_limit_bytes"], 500 * 1024)

            buf_alt = io.StringIO()
            with contextlib.redirect_stdout(buf_alt):
                CLI_TORRENT.manage_torrent(
                    REPO,
                    state,
                    ["limit", "--alt", "--down", "300", "--up", "0", "--json"],
                    qbt_port=srv.port,
                )
            res_alt = json.loads(buf_alt.getvalue())
            self.assertEqual(res_alt["alt_dl_limit_bytes"], 300 * 1024)
            self.assertEqual(res_alt["alt_up_limit_bytes"], 0)

            buf_tor = io.StringIO()
            with contextlib.redirect_stdout(buf_tor):
                CLI_TORRENT.manage_torrent(
                    REPO,
                    state,
                    ["limit", "--hash", "dead", "--down", "250", "--json"],
                    qbt_port=srv.port,
                )
            res_tor = json.loads(buf_tor.getvalue())
            self.assertEqual(res_tor["scope"], "torrent")
            self.assertEqual(res_tor["torrents"][0]["dl_limit_bytes"], 250 * 1024)

    def test_schedule_pairs_hour_and_minute_and_validates_inputs(self) -> None:
        state = self._make_state()
        (state / ".env").write_text((state / ".env").read_text() + "TZ=Europe/Zurich\n")
        with self.assertRaisesRegex(ValueError, "HH:MM"):
            CLI_TORRENT.manage_torrent(REPO, state, ["schedule", "--from", "bad"])
        with self.assertRaisesRegex(ValueError, "24-hour time"):
            CLI_TORRENT.manage_torrent(REPO, state, ["schedule", "--from", "25:00"])
        with self.assertRaisesRegex(ValueError, "--days"):
            CLI_TORRENT.manage_torrent(REPO, state, ["schedule", "--days", "martian"])

        with (
            _FakeQbtServer() as srv,
            mock.patch.object(
                CLI_TORRENT_SESSION,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(CLI_TORRENT_SESSION, "port_in_use", return_value=True),
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = CLI_TORRENT.manage_torrent(
                    REPO,
                    state,
                    [
                        "schedule",
                        "on",
                        "--from",
                        "22:30",
                        "--to",
                        "07:15",
                        "--days",
                        "weekdays",
                        "--json",
                    ],
                    qbt_port=srv.port,
                )
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["enabled"])
            self.assertEqual(payload["from"], "22:30")
            self.assertEqual(payload["to"], "07:15")
            self.assertEqual(payload["days"], "weekdays")
            self.assertEqual(payload["tz"], "Europe/Zurich")

            pref_reqs = [
                r for r in srv.requests if r["path"] == "/api/v2/app/setPreferences"
            ]
            sent = json.loads(
                parse_qs(pref_reqs[-1]["body"].decode("utf-8"))["json"][0]
            )
            self.assertEqual(sent["schedule_from_hour"], 22)
            self.assertEqual(sent["schedule_from_min"], 30)
            self.assertEqual(sent["schedule_to_hour"], 7)
            self.assertEqual(sent["schedule_to_min"], 15)
            self.assertEqual(sent["scheduler_days"], 1)

    def test_share_limits_six_params_confirm_delete_and_private_warning(self) -> None:
        state = self._make_state()
        (state / ".env").write_text(
            (state / ".env").read_text() + "TRACKER_MODE=private\n"
        )
        # Refuse destructive action without --confirm-delete.
        with self.assertRaisesRegex(ValueError, "--confirm-delete"):
            CLI_TORRENT.manage_torrent(
                REPO,
                state,
                ["share-limits", "--action", "remove-with-content", "dead"],
            )

        with (
            _FakeQbtServer() as srv,
            mock.patch.object(
                CLI_TORRENT_SESSION,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(CLI_TORRENT_SESSION, "port_in_use", return_value=True),
        ):
            srv.torrents[2]["seeding_time_limit"] = 1440
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = CLI_TORRENT.manage_torrent(
                    REPO,
                    state,
                    [
                        "share-limits",
                        "--ratio",
                        "2.5",
                        "--mode",
                        "match-all",
                        "--action",
                        "remove-with-content",
                        "--confirm-delete",
                        "--json",
                        "dead",
                    ],
                    qbt_port=srv.port,
                )
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertTrue(out["updated"])
            self.assertTrue(any("Hit-and-Run" in w for w in out["warnings"]))

            req = [
                r
                for r in srv.requests
                if r["path"] == "/api/v2/torrents/setShareLimits"
            ][-1]
            form = parse_qs(req["body"].decode("utf-8"))
            self.assertEqual(form["hashes"], [HASH_C])
            self.assertEqual(form["ratioLimit"], ["2.50"])
            # Preserve existing seeding_time_limit on partial updates.
            self.assertEqual(form["seedingTimeLimit"], ["1440"])
            self.assertEqual(form["inactiveSeedingTimeLimit"], ["-2"])
            self.assertEqual(form["shareLimitAction"], ["RemoveWithContent"])
            self.assertEqual(form["shareLimitsMode"], ["MatchAll"])

    def test_seeding_defaults_exact_max_ratio_act_and_confirm_delete(self) -> None:
        state = self._make_state()
        with self.assertRaisesRegex(ValueError, "--confirm-delete"):
            CLI_TORRENT.manage_torrent(
                REPO,
                state,
                ["seeding-defaults", "--action", "remove-with-content"],
            )

        with (
            _FakeQbtServer() as srv,
            mock.patch.object(
                CLI_TORRENT_SESSION,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(CLI_TORRENT_SESSION, "port_in_use", return_value=True),
        ):
            buf1 = io.StringIO()
            with contextlib.redirect_stdout(buf1):
                CLI_TORRENT.manage_torrent(
                    REPO,
                    state,
                    [
                        "seeding-defaults",
                        "--ratio",
                        "2.0",
                        "--time",
                        "4320",
                        "--inactive-time",
                        "off",
                        "--action",
                        "super-seeding",
                        "--mode",
                        "match-all",
                        "--json",
                    ],
                    qbt_port=srv.port,
                )
            p1 = json.loads(buf1.getvalue())
            self.assertEqual(p1["max_ratio_act"], 2)
            self.assertEqual(p1["action"], "super-seeding")
            self.assertEqual(p1["share_limits_mode"], "MatchAll")
            self.assertTrue(p1["max_ratio_enabled"])
            self.assertFalse(p1["max_inactive_seeding_time_enabled"])

            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                CLI_TORRENT.manage_torrent(
                    REPO,
                    state,
                    [
                        "seeding-defaults",
                        "--action",
                        "remove-with-content",
                        "--confirm-delete",
                        "--json",
                    ],
                    qbt_port=srv.port,
                )
            p2 = json.loads(buf2.getvalue())
            self.assertEqual(p2["max_ratio_act"], 3)
            self.assertEqual(p2["action"], "remove-with-content")

    def test_issues_filter_reannounce_recheck_and_safe_export(self) -> None:
        state = self._make_state()
        out_file = state.parent / "exported.torrent"
        symlink_out = state.parent / "link.torrent"
        symlink_out.symlink_to(state.parent / "target.torrent")

        with self.assertRaisesRegex(ValueError, "symbolic link"):
            CLI_TORRENT.manage_torrent(
                REPO, state, ["export", "dead", "--output", str(symlink_out)]
            )

        with (
            _FakeQbtServer() as srv,
            mock.patch.object(
                CLI_TORRENT_SESSION,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(CLI_TORRENT_SESSION, "port_in_use", return_value=True),
        ):
            srv.torrents.append(
                {
                    "hash": "bbbb1111bbbb1111bbbb1111bbbb1111bbbb1111",
                    "name": "Broken Transfer",
                    "state": "error",
                    "progress": 0.1,
                    "size": 100,
                    "dlspeed": 0,
                    "upspeed": 0,
                    "eta": 8640000,
                    "save_path": "/downloads",
                }
            )
            buf_issues = io.StringIO()
            with contextlib.redirect_stdout(buf_issues):
                CLI_TORRENT.manage_torrent(
                    REPO,
                    state,
                    ["list", "--filter", "issues", "--json"],
                    qbt_port=srv.port,
                )
            issues = json.loads(buf_issues.getvalue())
            self.assertEqual(issues["count"], 1)
            self.assertEqual(
                issues["torrents"][0]["hash"],
                "bbbb1111bbbb1111bbbb1111bbbb1111bbbb1111",
            )

            with contextlib.redirect_stdout(io.StringIO()):
                CLI_TORRENT.manage_torrent(
                    REPO, state, ["reannounce", "--all"], qbt_port=srv.port
                )
                CLI_TORRENT.manage_torrent(
                    REPO, state, ["recheck", "dead"], qbt_port=srv.port
                )
            paths = [r["path"] for r in srv.requests]
            self.assertIn("/api/v2/torrents/reannounce", paths)
            self.assertIn("/api/v2/torrents/recheck", paths)

            # Export private torrent warns about passkey and writes mode 0600.
            buf_exp = io.StringIO()
            with contextlib.redirect_stdout(buf_exp):
                rc = CLI_TORRENT.manage_torrent(
                    REPO,
                    state,
                    ["export", "dead", "--output", str(out_file), "--json"],
                    qbt_port=srv.port,
                )
            self.assertEqual(rc, 0)
            exp = json.loads(buf_exp.getvalue())
            self.assertTrue(exp["is_private"])
            self.assertTrue(any("passkey" in w for w in exp["warnings"]))
            self.assertEqual(out_file.read_bytes(), srv.export_payload)
            self.assertEqual(out_file.stat().st_mode & 0o777, 0o600)

            # Existing file refused without --force.
            with self.assertRaisesRegex(ValueError, "--force"):
                CLI_TORRENT.manage_torrent(
                    REPO,
                    state,
                    ["export", "dead", "--output", str(out_file)],
                    qbt_port=srv.port,
                )

            # 409 metadata unavailable returns friendly error.
            srv.export_status = 409
            with self.assertRaisesRegex(QBT_CLIENT.QbtClientError, "metadata"):
                CLI_TORRENT.manage_torrent(
                    REPO,
                    state,
                    ["export", "dead", "--output", str(out_file), "--force"],
                    qbt_port=srv.port,
                )

    def test_hook_output_cannot_send_terminal_escapes(self) -> None:
        # Torrent names come from strangers; one could rewrite the terminal title
        # or hide the lines above it.
        state = self.temporary_directory()
        name = "\x1b]0;owned\x07\x1b[2JLinux ISO"
        out = io.StringIO()
        with (
            mock.patch.object(
                CLI_TORRENT, "collect_stack_status", return_value={"state": "running"}
            ),
            mock.patch(
                "gluetun_stack.completion_hooks.dispatch_completion",
                return_value={"ok": True, "dispatched": True},
            ),
            contextlib.redirect_stdout(out),
        ):
            code = CLI_TORRENT.manage_torrent(
                REPO,
                state,
                ["dispatch-completion", "--hash", HASH_A, "--name", name],
            )
        self.assertEqual(code, 0)
        self.assertIn("DISPATCHED: ", out.getvalue())
        self.assertIn("Linux ISO", out.getvalue())
        self.assertNotRegex(out.getvalue(), r"[\x00-\x09\x0b-\x1f\x7f]")

    def test_v53_auth_204_port_scoped_cookie_and_401_failure(self) -> None:
        state = self._make_state()
        with (
            _FakeQbtServer(webapi_version="2.16.2", v53_auth=True) as srv,
            mock.patch.object(
                CLI_TORRENT_SESSION,
                "collect_stack_status",
                return_value=self._running_status(),
            ),
            mock.patch.object(CLI_TORRENT_SESSION, "port_in_use", return_value=True),
        ):
            client = QBT_CLIENT.QbtLoopbackClient(port=srv.port)
            with self.assertRaisesRegex(
                QBT_CLIENT.QbtClientError, "invalid qBittorrent password"
            ):
                client.login("wrong-pass")
            self.assertEqual(srv.login_attempts, 1)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = CLI_TORRENT.manage_torrent(
                    REPO, state, ["throttle", "status", "--json"], qbt_port=srv.port
                )
            self.assertEqual(rc, 0)
            self.assertFalse(json.loads(buf.getvalue())["turtle_mode"])

    def test_watch_events_stops_when_monitor_dies_or_degrades(self) -> None:
        # When monitor-stack.sh dies without stop-stack.sh, status.json still
        # holds "state": "running" while probe_monitor_live returns False.
        # watch-events must exit immediately without polling or firing hooks.
        cases = [
            ("monitor-dead-stale-running", (False, None, False), "running"),
            ("monitor-not-ready", (True, 4242, False), "running"),
            ("monitor-live-degraded", (True, 4242, True), "degraded"),
            ("monitor-live-unknown", (True, 4242, True), "unknown"),
        ]
        for label, probe_result, saved_state in cases:
            with self.subTest(case=label):
                state = self._make_state()
                with (
                    _FakeQbtServer() as srv,
                    mock.patch.object(
                        CLI_TORRENT, "require_verified_qbt_running", return_value=None
                    ),
                    mock.patch.object(
                        CLI_TORRENT, "probe_monitor_live", return_value=probe_result
                    ),
                    mock.patch.object(
                        CLI_TORRENT,
                        "load_existing_status",
                        return_value={"state": saved_state},
                    ),
                    mock.patch.object(
                        CLI_TORRENT.hooks,
                        "dispatch_completion",
                        side_effect=AssertionError(
                            "must not dispatch hooks when unmonitored or degraded"
                        ),
                    ),
                ):
                    srv.torrents = [
                        {
                            "hash": HASH_A,
                            "name": "Completed ISO",
                            "state": "uploading",
                            "progress": 1.0,
                            "size": 1000,
                            "category": "",
                            "content_path": "/downloads/iso",
                            "save_path": "/downloads",
                        }
                    ]
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        rc = CLI_TORRENT.manage_torrent(
                            REPO,
                            state,
                            ["watch-events", "--once", "--json"],
                            qbt_port=srv.port,
                        )
                    self.assertEqual(rc, 0)
                    payload = json.loads(buf.getvalue())
                    self.assertEqual(payload["count"], 0)
                    torrent_info_calls = [
                        r for r in srv.requests if "/torrents/info" in r["path"]
                    ]
                    self.assertEqual(torrent_info_calls, [])


if __name__ == "__main__":
    unittest.main()
