"""Alerts about leaks and shutdowns that leave the Mac."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import support  # noqa: F401  (puts lib/ on the import path)
from gluetun_stack import safety_alerts
from gluetun_stack.cli.alerts import manage_alerts

LEAK = "LEAK: the exit address 198.51.100.10 is this Mac's own address"


class SafetyAlertTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state_dir = Path(folder.name).resolve()
        sender = mock.patch.object(
            safety_alerts, "post_webhook", return_value={"status": "ok"}
        )
        self.post = sender.start()
        self.addCleanup(sender.stop)

    def configure(self, *settings: str, url: str = "https://ntfy.example/t") -> None:
        env = self.state_dir / ".env"
        env.write_text("\n".join(settings) + "\n")
        env.chmod(0o600)
        secrets = self.state_dir / "secrets"
        secrets.mkdir(mode=0o700, exist_ok=True)
        secret = secrets / safety_alerts.WEBHOOK_SECRET_FILENAME
        secret.write_text(url)
        secret.chmod(0o600)

    def send(self, message: str = LEAK) -> dict[str, object]:
        return safety_alerts.send_safety_alert(self.state_dir, "leak", message)

    def test_nothing_is_sent_unless_it_is_switched_on(self) -> None:
        self.configure("SAFETY_ALERT_WEBHOOK_ENABLED=0")
        self.assertEqual(self.send(), {"status": "off"})
        (self.state_dir / ".env").unlink()
        self.assertEqual(self.send(), {"status": "off"})
        self.post.assert_not_called()

    def test_no_format_sends_an_address(self) -> None:
        for fmt in ("generic", "ntfy", "discord", "pushover"):
            with self.subTest(fmt=fmt):
                url, body, headers = safety_alerts.build_alert_request(
                    "https://alerts.example/x?token=t&user=u", fmt, "leak", LEAK
                )
                sent = " ".join([url, body.decode(), *headers.values()])
                self.assertNotIn("198.51.100.10", sent)
                self.assertIn("VPN leak detected", sent)

    def test_a_leak_is_urgent_and_a_discord_alert_cannot_ping_a_server(self) -> None:
        def build(fmt: str) -> tuple[bytes, dict[str, str]]:
            _, body, headers = safety_alerts.build_alert_request(
                "https://alerts.example/x?token=t&user=u", fmt, "leak", "@everyone"
            )
            return body, headers

        self.assertEqual(build("ntfy")[1]["Priority"], "5")
        self.assertEqual(json.loads(build("pushover")[0])["priority"], 1)
        discord = json.loads(build("discord")[0])
        self.assertEqual(discord["allowed_mentions"], {"parse": []})

    def test_an_alert_never_falls_back_from_the_proxy_to_a_direct_connection(
        self,
    ) -> None:
        self.configure(
            "SAFETY_ALERT_WEBHOOK_ENABLED=1", "TORRENT_COMPLETE_WEBHOOK_VIA_PROXY=1"
        )
        result = self.send()
        self.assertEqual(result["status"], "error")
        self.assertIn("proxy is off", str(result["error"]))
        self.post.assert_not_called()

    def test_a_bad_setup_is_reported_instead_of_raised(self) -> None:
        self.configure("SAFETY_ALERT_WEBHOOK_ENABLED=maybe")
        self.assertEqual(self.send()["status"], "error")
        self.configure("SAFETY_ALERT_WEBHOOK_ENABLED=1", url="ftp://alerts.example")
        self.assertEqual(self.send()["status"], "error")
        (self.state_dir / "secrets" / safety_alerts.WEBHOOK_SECRET_FILENAME).unlink()
        self.assertIn("no webhook address", str(self.send()["error"]))
        self.post.assert_not_called()

    def test_the_monitor_verb_reports_only_real_failures(self) -> None:
        self.configure("SAFETY_ALERT_WEBHOOK_ENABLED=1")
        arguments = [str(self.state_dir), "leak", LEAK]
        self.assertEqual(safety_alerts.verb_safety_alert(arguments), 0)
        self.post.return_value = {"status": "error", "error": "HTTP 500"}
        with redirect_stderr(io.StringIO()):
            self.assertEqual(safety_alerts.verb_safety_alert(arguments), 1)
            self.configure("SAFETY_ALERT_WEBHOOK_ENABLED=0")
            self.assertEqual(safety_alerts.verb_safety_alert(arguments), 0)

    def test_a_test_alert_works_before_real_alerts_are_switched_on(self) -> None:
        self.configure("SAFETY_ALERT_WEBHOOK_ENABLED=0")
        with redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(manage_alerts(self.state_dir, ["test"]), 0)
        self.assertIn("--safety-alert-webhook on", shown.getvalue())
        with redirect_stdout(io.StringIO()) as shown:
            manage_alerts(self.state_dir, ["test", "--json"])
        report = json.loads(shown.getvalue())
        self.assertEqual((report["enabled"], report["status"]), (False, "ok"))

    def test_local_secrets_and_full_ipv6_with_port_are_redacted_in_alerts(
        self,
    ) -> None:
        self.configure(
            "SAFETY_ALERT_WEBHOOK_ENABLED=1",
            url="https://ntfy.example/my-digit-free-private-topic-name",
        )
        proxy_secret = self.state_dir / "secrets" / "proxy_upstream_password"
        proxy_secret.write_text("UltraSecretProxyPasswordNoEqualsAtAll43Chars\n")
        proxy_secret.chmod(0o600)
        msg = (
            "leak to 2001:0db8:85a3:0000:0000:8a2e:0370:7334:51820 "
            "and ip:2001:0db8:85a3:0000:0000:8a2e:0370:7334 "
            "with UltraSecretProxyPasswordNoEqualsAtAll43Chars "
            "and https://ntfy.example/my-digit-free-private-topic-name"
        )
        self.assertEqual(self.send(msg), {"status": "ok"})
        _url, body, _headers = self.post.call_args.args
        sent = body.decode("utf-8")
        self.assertNotIn("2001:0db8:85a3", sent)
        self.assertNotIn("UltraSecretProxyPasswordNoEqualsAtAll43Chars", sent)
        self.assertNotIn("my-digit-free-private-topic-name", sent)


if __name__ == "__main__":
    unittest.main()
