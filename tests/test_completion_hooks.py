"""Offline regression tests for host-side completion hooks & notification channels."""

from __future__ import annotations

import http.server
import io
import json
import os
import plistlib
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import ClassVar

from support import REPO, ScriptTestCase, write_executable

# support puts lib/ on sys.path, so the package imports must follow it.
# isort: split
from gluetun_stack import completion_hooks as hooks
from gluetun_stack.cli import config as CLI_CONFIG


class _CaptureWebhookHandler(http.server.BaseHTTPRequestHandler):
    received: ClassVar[list[dict[str, object]]] = []
    status_to_return: ClassVar[int] = 200
    redirect_to: ClassVar[str | None] = None

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        type(self).received.append(
            {
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": body.decode("utf-8", errors="replace"),
            }
        )
        if type(self).redirect_to:
            self.send_response(302)
            self.send_header("Location", type(self).redirect_to)
            self.end_headers()
            return
        self.send_response(type(self).status_to_return)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, format: str, *args: object) -> None:
        return


class CompletionHooksTests(ScriptTestCase):
    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state_dir = Path(self._tmp.name) / "state"
        self.state_dir.mkdir(mode=0o755)
        self.downloads_dir = Path(self._tmp.name) / "downloads"
        self.downloads_dir.mkdir(mode=0o755)
        env = self.state_dir / ".env"
        env.write_text(f"DOWNLOADS_PATH={self.downloads_dir}\nTZ=UTC\n")
        env.chmod(0o600)

    def test_finder_tag_and_webhook_validation(self) -> None:
        self.assertEqual(hooks.parse_finder_tag("Green"), "Green")
        self.assertEqual(hooks.parse_finder_tag("Anime 1080p"), "Anime 1080p")
        with self.assertRaises(ValueError):
            hooks.parse_finder_tag("bad;rm -rf /")
        with self.assertRaises(ValueError):
            hooks.parse_finder_tag("x" * 33)

        self.assertEqual(
            hooks.validate_webhook_url("https://ntfy.sh/my-secret-topic"),
            "https://ntfy.sh/my-secret-topic",
        )
        self.assertEqual(
            hooks.validate_webhook_url("http://127.0.0.1:9999/hook"),
            "http://127.0.0.1:9999/hook",
        )
        with self.assertRaises(ValueError):
            hooks.validate_webhook_url("http://example.com/hook")
        with self.assertRaises(ValueError):
            hooks.validate_webhook_url("file:///etc/passwd")
        with self.assertRaises(ValueError):
            hooks.validate_webhook_url("https://ntfy.sh/topic with space")

    def test_webhook_secret_storage_mode_600_and_clear(self) -> None:
        url = "https://ntfy.sh/super-secret-topic-12345"
        secret_path = hooks.write_webhook_url_secret(self.state_dir, url)
        self.assertEqual(stat.S_IMODE(secret_path.lstat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(secret_path.parent.lstat().st_mode), 0o700)
        self.assertEqual(hooks.read_webhook_url_secret(self.state_dir), url)

        # Loosened permissions must fail closed.
        secret_path.chmod(0o644)
        with self.assertRaises(ValueError):
            hooks.read_webhook_url_secret(self.state_dir)
        secret_path.chmod(0o600)

        self.assertTrue(hooks.clear_webhook_url_secret(self.state_dir))
        self.assertIsNone(hooks.read_webhook_url_secret(self.state_dir))

    def test_safe_host_download_path_rejects_traversal_and_symlink_escape(self) -> None:
        inside = self.downloads_dir / "movie.mkv"
        inside.write_bytes(b"data")
        outside = Path(self._tmp.name) / "outside.txt"
        outside.write_text("secret")
        symlink_escape = self.downloads_dir / "escape.mkv"
        symlink_escape.symlink_to(outside)

        resolved = hooks.resolve_safe_host_download_path(
            container_content_path="/downloads/movie.mkv",
            container_save_path="/downloads",
            host_downloads_path=str(self.downloads_dir),
        )
        self.assertEqual(resolved, inside.resolve())

        self.assertIsNone(
            hooks.resolve_safe_host_download_path(
                container_content_path="/downloads/../outside.txt",
                container_save_path="/etc",
                host_downloads_path=str(self.downloads_dir),
            )
        )
        self.assertIsNone(
            hooks.resolve_safe_host_download_path(
                container_content_path="/downloads/escape.mkv",
                container_save_path="/config",
                host_downloads_path=str(self.downloads_dir),
            )
        )

    def test_finder_tag_applies_idempotent_binary_plist_via_xattr(self) -> None:
        target = self.downloads_dir / "-leading-dash.mkv"
        target.write_bytes(b"video")
        log_file = Path(self._tmp.name) / "xattr.log"
        fake_xattr = Path(self._tmp.name) / "fake-xattr"
        existing_hex = plistlib.dumps(["Blue"], fmt=plistlib.FMT_BINARY).hex()
        write_executable(
            fake_xattr,
            f"""#!/bin/sh
            printf '%s\\n' "$*" >> "{log_file}"
            if [ "$1" = "-px" ]; then
              printf '%s\\n' "{existing_hex}"
              exit 0
            fi
            exit 0
            """,
        )

        res = hooks.apply_finder_tag(target, "Green", xattr_bin=str(fake_xattr))
        self.assertEqual(res["status"], "ok")
        lines = log_file.read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn(" -- ", lines[1])
        written_hex = lines[1].split()[2]
        written_tags = plistlib.loads(bytes.fromhex(written_hex))
        self.assertEqual(written_tags, ["Blue", "Green"])

    def test_webhook_delivery_redaction_and_redirect_refusal(self) -> None:
        _CaptureWebhookHandler.received = []
        _CaptureWebhookHandler.status_to_return = 200
        _CaptureWebhookHandler.redirect_to = None

        with socketserver.TCPServer(("127.0.0.1", 0), _CaptureWebhookHandler) as srv:
            port = srv.server_address[1]
            thread = threading.Thread(
                target=srv.serve_forever,
                kwargs={"poll_interval": 0.01},
                daemon=True,
            )
            thread.start()
            try:
                event = {
                    "event": "torrent.completed",
                    "hash": "a" * 40,
                    "name": "Linux ISO\n\x1b[31mEvil",
                    "category": "isos",
                    "size_bytes": 2 * 1024 * 1024,
                    "content_path": "/downloads/secret-folder/iso.img",
                }
                for fmt in ("generic", "ntfy", "discord", "pushover"):
                    url = (
                        f"http://127.0.0.1:{port}/hook?token=tok123&user=usr456"
                        if fmt == "pushover"
                        else f"http://127.0.0.1:{port}/hook"
                    )
                    res = hooks.send_webhook_notification(url, fmt, event)
                    self.assertEqual(res["status"], "ok", fmt)
                    self.assertNotIn("tok123", json.dumps(res))
                    self.assertNotIn("http://127.0.0.1", json.dumps(res))

                self.assertEqual(len(_CaptureWebhookHandler.received), 4)
                generic_body = json.loads(
                    str(_CaptureWebhookHandler.received[0]["body"])
                )
                self.assertEqual(generic_body["event"], "torrent.completed")
                self.assertNotIn("\x1b", generic_body["name"])
                self.assertNotIn("secret-folder", json.dumps(generic_body))

                pushover_body = json.loads(
                    str(_CaptureWebhookHandler.received[3]["body"])
                )
                self.assertEqual(pushover_body["token"], "tok123")
                self.assertEqual(pushover_body["user"], "usr456")
                self.assertEqual(_CaptureWebhookHandler.received[3]["path"], "/hook")

                # Redirects must be refused.
                _CaptureWebhookHandler.redirect_to = "http://127.0.0.1:1/other"
                redir_res = hooks.send_webhook_notification(
                    f"http://127.0.0.1:{port}/hook", "generic", event
                )
                self.assertEqual(redir_res["status"], "error")
                self.assertEqual(redir_res["http_status"], 302)
            finally:
                srv.shutdown()

    def test_command_hook_uses_env_only_and_enforces_timeout(self) -> None:
        marker = Path(self._tmp.name) / "pwned"
        capture = Path(self._tmp.name) / "env.json"
        cmd = (
            f'python3 -c "import json, os; '
            f"open('{capture}', 'w').write(json.dumps({{"
            f"'name': os.environ.get('GLUETUN_TORRENT_NAME'), "
            f"'hash': os.environ.get('GLUETUN_TORRENT_HASH'), "
            f"'host_path': os.environ.get('GLUETUN_TORRENT_HOST_PATH'), "
            f"'stack_var': os.environ.get('STACK_LIFECYCLE_PID'), "
            f"'proxy_var': os.environ.get('HTTP_PROXY')"
            f'}}))"'
        )
        old_stack = os.environ.get("STACK_LIFECYCLE_PID")
        old_proxy = os.environ.get("HTTP_PROXY")
        os.environ["STACK_LIFECYCLE_PID"] = "99999"
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:8888"
        try:
            res = hooks.run_completion_command(
                cmd,
                {
                    "event": "completed",
                    "hash": "b" * 40,
                    "name": f"$(touch {marker}); `touch {marker}`",
                    "category": "anime",
                    "size_bytes": 1234,
                },
                host_path=self.downloads_dir / "file.mkv",
                downloads_path=str(self.downloads_dir),
                timeout=5,
            )
        finally:
            if old_stack is None:
                os.environ.pop("STACK_LIFECYCLE_PID", None)
            else:
                os.environ["STACK_LIFECYCLE_PID"] = old_stack
            if old_proxy is None:
                os.environ.pop("HTTP_PROXY", None)
            else:
                os.environ["HTTP_PROXY"] = old_proxy

        self.assertEqual(res["status"], "ok")
        self.assertFalse(marker.exists())
        captured = json.loads(capture.read_text())
        self.assertIn("$(touch", captured["name"])
        self.assertIsNone(captured["stack_var"])
        self.assertIsNone(captured["proxy_var"])

        timeout_res = hooks.run_completion_command(
            "sleep 5",
            {"event": "completed", "hash": "c" * 40, "name": "Slow"},
            host_path=None,
            downloads_path=str(self.downloads_dir),
            timeout=1,
        )
        self.assertEqual(timeout_res["status"], "timeout")

    def test_dispatch_deduplication_and_cli_config_and_diagnose_redaction(self) -> None:
        webhook_url = "https://ntfy.sh/never-leak-this-topic-xyz"
        old_stdin = sys.stdin
        sys.stdin = io.StringIO(webhook_url + "\n")
        try:
            rc = CLI_CONFIG.manage_config(
                REPO,
                self.state_dir,
                [
                    "set",
                    "--complete-finder-tag",
                    "Green",
                    "--complete-webhook",
                    "on",
                    "--complete-webhook-format",
                    "ntfy",
                    "--complete-webhook-url-stdin",
                    "--complete-command",
                    "echo done",
                    "--complete-timeout",
                    "15",
                    "--json",
                ],
            )
        finally:
            sys.stdin = old_stdin
        self.assertEqual(rc, 0)

        # Deduplication: first claim succeeds, second skips.
        target = self.downloads_dir / "episode.mkv"
        target.write_bytes(b"ok")
        event = {
            "event": "torrent.completed",
            "hash": "d" * 40,
            "name": "Episode 01",
            "content_path": "/downloads/episode.mkv",
            "save_path": "/downloads",
        }
        # Disable webhook for local dedup test so no network is attempted.
        self.assertEqual(
            CLI_CONFIG.manage_config(
                REPO, self.state_dir, ["set", "--complete-webhook", "off", "--json"]
            ),
            0,
        )
        first = hooks.dispatch_completion(
            self.state_dir, event, xattr_bin="/usr/bin/true"
        )
        second = hooks.dispatch_completion(
            self.state_dir, event, xattr_bin="/usr/bin/true"
        )
        self.assertTrue(first["dispatched"])
        self.assertFalse(second["dispatched"])
        self.assertTrue(second["deduplicated"])

        # Diagnostic bundle must never expose the webhook secret literal.
        diag_proc = subprocess.run(
            [str(REPO / "gluetun-stack"), "diagnose", "--json"],
            env={**os.environ, "GLUETUN_STACK_HOME": str(self.state_dir)},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(diag_proc.returncode, 0, diag_proc.stderr)
        self.assertNotIn(webhook_url, diag_proc.stdout)
        diag = json.loads(diag_proc.stdout)
        self.assertTrue(
            diag["config"]["secrets"]["completion_webhook_url"]["present"]
        )

    def test_bounded_command_output_and_webhook_via_proxy_opt_in(self) -> None:
        # 1. Oversized stdout/stderr from a completion command is bounded cleanly
        # without buffering megabytes in memory.
        noisy = hooks.run_completion_command(
            "python3 -c 'import sys; sys.stdout.write(\"A\" * 65536); "
            "sys.stderr.write(\"B\" * 65536)'",
            {"event": "completed", "hash": "e" * 40, "name": "Noisy"},
            host_path=None,
            downloads_path=str(self.downloads_dir),
            timeout=10,
        )
        self.assertEqual(noisy["status"], "ok")
        self.assertLessEqual(
            len(noisy["stdout"]), hooks.MAX_COMMAND_OUTPUT_BYTES + 24
        )
        self.assertLessEqual(
            len(noisy["stderr"]), hooks.MAX_COMMAND_OUTPUT_BYTES + 24
        )

        # 2. --complete-webhook-via-proxy toggles TORRENT_COMPLETE_WEBHOOK_VIA_PROXY
        # and fails closed if VPN_PROXY_ENABLED=0 when dispatching.
        old_stdin = sys.stdin
        sys.stdin = io.StringIO("https://ntfy.sh/proxy-fail-closed-test\n")
        try:
            self.assertEqual(
                CLI_CONFIG.manage_config(
                    REPO,
                    self.state_dir,
                    [
                        "set",
                        "--complete-webhook",
                        "on",
                        "--complete-webhook-via-proxy",
                        "on",
                        "--complete-webhook-url-stdin",
                        "--json",
                    ],
                ),
                0,
            )
        finally:
            sys.stdin = old_stdin
        cfg = hooks.load_hook_config(self.state_dir)
        self.assertTrue(cfg["webhook_via_proxy"])
        dispatched = hooks.dispatch_completion(
            self.state_dir,
            {"event": "completed", "hash": "f" * 40, "name": "ProxyCheck"},
            force=True,
            xattr_bin="/usr/bin/true",
        )
        webhook_res = dispatched["channels"]["webhook"]
        self.assertEqual(webhook_res["status"], "error")
        self.assertIn("VPN_PROXY_ENABLED", webhook_res["error"])

    def test_webhook_url_validation_and_http_exception_handling(self) -> None:
        import http.client
        import socket

        for bad_url in (
            "https://user:TOP_SECRET_PASS@ntfy.sh/topic",
            "https://tok_SECRET@ntfy.sh/topic",
            "https://ntfy.sh:badport/topic",
            "https://ntfy.sh:99999/topic",
        ):
            with self.subTest(bad_url=bad_url), self.assertRaises(ValueError):
                hooks.validate_webhook_url(bad_url)

        # post_webhook must reject userinfo without leaking the password.
        res = hooks.post_webhook(
            "https://user:TOP_SECRET_PASS@ntfy.sh/topic",
            b"hi",
            {},
            fmt="generic",
            timeout=1.0,
        )
        self.assertEqual(res["status"], "error")
        self.assertNotIn("TOP_SECRET_PASS", str(res))

        # post_webhook must catch http.client.HTTPException (e.g. BadStatusLine).
        fake_opener = unittest.mock.Mock()
        fake_opener.open.side_effect = http.client.BadStatusLine("garbage")
        with unittest.mock.patch.object(
            hooks, "_webhook_opener", return_value=fake_opener
        ):
            res = hooks.post_webhook(
                "https://ntfy.example/topic", b"hi", {}, fmt="generic", timeout=1.0
            )
        self.assertEqual(res["status"], "error")

        # NO_PROXY="*" and proxy_bypass=True must NOT bypass an explicit proxy_url.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as unused_sock:
            unused_sock.bind(("127.0.0.1", 0))
            unused_port = unused_sock.getsockname()[1]
        with (
            unittest.mock.patch.dict(os.environ, {"NO_PROXY": "*", "no_proxy": "*"}),
            unittest.mock.patch(
                "urllib.request.proxy_bypass", return_value=True
            ),
        ):
            proxy_res = hooks.post_webhook(
                "https://ntfy.example/topic",
                b"hi",
                {},
                fmt="generic",
                timeout=1.0,
                proxy_url=f"http://u:p@127.0.0.1:{unused_port}",
            )
        self.assertEqual(proxy_res["status"], "error")
        # Confirm _AlwaysProxyHandler actually forces req.set_proxy on the request.
        import urllib.request

        opener = hooks._webhook_opener(
            {"https": f"http://cli:sec@127.0.0.1:{unused_port}"}
        )
        proxy_handler = next(
            h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)
        )
        probe_req = urllib.request.Request("https://ntfy.example/topic", method="POST")
        with (
            unittest.mock.patch.dict(os.environ, {"NO_PROXY": "*", "no_proxy": "*"}),
            unittest.mock.patch(
                "urllib.request.proxy_bypass", return_value=True
            ),
        ):
            proxy_handler.proxy_open(
                probe_req, f"http://cli:sec@127.0.0.1:{unused_port}", "https"
            )
        self.assertEqual(probe_req.host, f"127.0.0.1:{unused_port}")
        self.assertEqual(probe_req._tunnel_host, "ntfy.example")  # type: ignore[attr-defined]
        self.assertTrue(probe_req.has_header("Proxy-authorization"))

    def test_monitor_alert_command_stdin_and_removed_cli_webhook_url_flag(self) -> None:
        from gluetun_stack.cli import completion as CLI_COMPLETION
        from gluetun_stack.config_schema import format_config_usage

        self.assertNotIn("--complete-webhook-url ", format_config_usage())
        self.assertIn("--monitor-alert-command-stdin", format_config_usage())
        self.assertNotIn("--complete-webhook-url", CLI_COMPLETION.WORDS["config"])
        self.assertIn("--monitor-alert-command-stdin", CLI_COMPLETION.WORDS["config"])

        old_stdin = sys.stdin
        sys.stdin = io.StringIO("curl -sS https://alerts.example/hook-secret\n")
        try:
            rc = CLI_CONFIG.manage_config(
                REPO,
                self.state_dir,
                ["set", "--monitor-alert-command-stdin", "--json"],
            )
        finally:
            sys.stdin = old_stdin
        self.assertEqual(rc, 0)
        self.assertIn(
            "MONITOR_ALERT_COMMAND='curl -sS https://alerts.example/hook-secret'",
            (self.state_dir / ".env").read_text(encoding="utf-8"),
        )


if __name__ == "__main__":
    unittest.main()
