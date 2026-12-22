"""lib/gluetun_stack/journal.py: the local history of checks and lifecycle events."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import time
from datetime import UTC, datetime, timedelta
from unittest import mock

from support import JOURNAL as journal
from support import ScriptTestCase, fcntl_lock_holder

# support puts lib/ on sys.path, so the package imports must follow it.
# isort: split
from gluetun_stack import helper_verbs as HELPER_VERBS


class JournalTests(ScriptTestCase):
    def setUp(self) -> None:
        self.state = self.temporary_directory()

    def files(self) -> list[str]:
        return sorted(p.name for p in (self.state / ".monitor").glob("history-*.jsonl"))

    def lines(self) -> list[bytes]:
        monitor = self.state / ".monitor"
        return b"".join(
            (monitor / name).read_bytes() for name in self.files()
        ).splitlines()

    def history(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = journal.manage_history(self.state, list(args))
        return status, out.getvalue(), err.getvalue()

    def test_records_are_private_chained_and_free_of_addresses(self) -> None:
        self.assertTrue(journal.append_event(self.state, "start", {"exit": 0}))
        self.assertTrue(
            journal.append_event(
                self.state,
                "check",
                {
                    "exit": 3,
                    "reason": "the VPN exit address equals 198.51.100.10\nsecond line",
                    "server": "CH#12",
                },
                checks=[
                    ("PASS", "route 2606:4700:4700::1111 via fe80::1"),
                    ("LEAK", "/Users/example/stack leaked to 203.0.113.9:443"),
                ],
            )
        )
        name = self.files()[0]
        self.assertEqual(
            (self.state / ".monitor" / name).stat().st_mode & 0o777, 0o600
        )
        raw = b"\n".join(self.lines()).decode()
        self.assertIsNone(re.search(r"\d+\.\d+\.\d+\.\d+", raw), raw)
        self.assertNotIn("2606:4700", raw)
        self.assertNotIn("/Users/example", raw)
        self.assertEqual(len(self.lines()), 2)
        self.assertEqual(journal.verify_chain(self.state)[2], [])

    def test_verify_reports_edited_removed_and_damaged_records(self) -> None:
        for number in range(4):
            journal.append_event(self.state, "alert", {"message": f"event {number}"})
        path = self.state / ".monitor" / self.files()[0]
        intact = path.read_bytes()
        self.assertEqual(self.history("--verify")[0], 0)

        rows = intact.splitlines(keepends=True)
        for label, changed in (
            ("edited", intact.replace(b"event 1", b"event 9")),
            ("removed", b"".join(rows[:1] + rows[2:])),
            ("reordered", b"".join([rows[0], rows[2], rows[1], rows[3]])),
            ("damaged", intact.replace(rows[2], rows[2][:20] + b"\n")),
        ):
            with self.subTest(label):
                path.write_bytes(changed)
                status, _, err = self.history("--verify")
                self.assertEqual(status, 1)
                self.assertIn("changed or damaged", err)

    def test_a_torn_last_line_only_costs_that_record(self) -> None:
        journal.append_event(self.state, "start", {"exit": 0})
        path = self.state / ".monitor" / self.files()[0]
        path.write_bytes(path.read_bytes() + b'{"time":"2026-')
        self.assertTrue(journal.append_event(self.state, "stop", {"exit": 0}))
        events = [record["event"] for record in journal.read_events(self.state)]
        self.assertEqual(events, ["start", "stop"])
        self.assertEqual(len(journal.verify_chain(self.state)[2]), 1)

    def test_old_months_are_pruned_and_the_chain_crosses_files(self) -> None:
        monitor = self.state / ".monitor"
        monitor.mkdir(mode=0o700)
        previous = None
        for month in range(1, 13):
            stamp = f"2024-{month:02}-01T00:00:00Z"
            record = {"time": stamp, "event": "x", "prev": previous}
            line = json.dumps(record).encode()
            path = monitor / f"history-2024-{month:02}.jsonl"
            path.write_bytes(line + b"\n")
            path.chmod(0o600)
            previous = journal._digest(line)
        self.assertTrue(journal.append_event(self.state, "start", {"exit": 0}))
        names = self.files()
        self.assertEqual(len(names), journal.RETAINED_MONTHS)
        self.assertNotIn("history-2024-01.jsonl", names)
        self.assertEqual(journal.verify_chain(self.state)[2], [])

    def test_unusable_storage_never_raises_or_follows_links(self) -> None:
        outside = self.temporary_directory() / "target"
        outside.write_text("untouched")
        month = f"history-{datetime.now(UTC):%Y-%m}.jsonl"
        for label in ("symlink", "fifo", "read-only"):
            state = self.temporary_directory()
            monitor = state / ".monitor"
            monitor.mkdir(mode=0o700)
            with self.subTest(label):
                if label == "symlink":
                    (monitor / month).symlink_to(outside)
                elif label == "fifo":
                    os.mkfifo(monitor / month, 0o600)
                else:
                    (monitor / month).mkdir()
                started = time.monotonic()
                self.assertFalse(journal.append_event(state, "alert", {"message": "x"}))
                self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(outside.read_text(), "untouched")

    def test_a_held_lock_gives_up_instead_of_blocking(self) -> None:
        journal.append_event(self.state, "start", {"exit": 0})
        with (
            fcntl_lock_holder(self.state / ".monitor/history.lock"),
            mock.patch.object(journal, "LOCK_ATTEMPTS", 2),
        ):
            self.assertFalse(journal.append_event(self.state, "stop", {"exit": 0}))
        self.assertEqual(len(self.lines()), 1)

    def test_history_reads_as_plain_sentences(self) -> None:
        journal.append_event(self.state, "start", {"exit": 0})
        journal.append_event(self.state, "monitor-start")
        journal.append_event(
            self.state,
            "check",
            {"exit": 0, "trigger": "the system woke from sleep", "server": "CH#12"},
            checks=[("PASS", "one"), ("PASS", "two"), ("WARN", "three")],
        )
        journal.append_event(self.state, "monitor-start")
        journal.append_event(
            self.state, "check", {"exit": 3, "reason": "the exit equals the Mac"}
        )
        status, out, _ = self.history()
        self.assertEqual(status, 0)
        for expected in (
            "Stack started and verified",
            "Check passed (the system woke from sleep): 2 checks passed, exit CH#12",
            "The previous monitor left no exit record",
            "LEAK, stack stopped (manual check): the exit equals the Mac",
        ):
            self.assertIn(expected, out)
        self.assertNotIn("WARN: three", out)
        self.assertIn("WARN: three", self.history("--details")[1])
        self.assertEqual(len(json.loads(self.history("--json")[1])["records"]), 5)

    def test_history_filters_by_day_and_validates_arguments(self) -> None:
        journal.append_event(self.state, "start", {"exit": 0})
        path = self.state / ".monitor" / self.files()[0]
        old = datetime.now(UTC) - timedelta(days=30)
        record = json.loads(path.read_bytes())
        record["time"] = f"{old:%Y-%m-%dT%H:%M:%SZ}"
        path.write_text(json.dumps(record) + "\n")
        self.assertIn("Nothing was recorded", self.history()[1])
        self.assertIn("Stack started", self.history("--days", "0")[1])
        self.assertIn("Usage:", self.history("--help")[1])
        for bad in (["--days"], ["--days", "x"], ["--since", "1"]):
            with self.assertRaises(ValueError):
                journal.manage_history(self.state, bad)

    def test_the_gluetun_log_tail_is_kept_redacted(self) -> None:
        secrets = self.state / "secrets"
        secrets.mkdir(mode=0o700, exist_ok=True)
        pw = secrets / "proxy_upstream_password"
        pw.write_text("ProxySecretWithoutEqualsPadding1234567890\n")
        pw.chmod(0o600)
        sample = (
            "connecting to 203.0.113.9 and "
            "2001:0db8:85a3:0000:0000:8a2e:0370:7334:51820 "
            "pw=ProxySecretWithoutEqualsPadding1234567890\n"
        )
        with mock.patch("sys.stdin", io.StringIO(sample)):
            self.assertEqual(
                HELPER_VERBS.main(["save-container-log", "--", str(self.state)]), 0
            )
        saved = self.state / ".monitor/gluetun-last.log"
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        text = saved.read_text()
        self.assertIn("connecting to", text)
        self.assertNotIn("203.0.113.9", text)
        self.assertNotIn("2001:0db8:85a3", text)
        self.assertNotIn("ProxySecretWithoutEqualsPadding1234567890", text)

    def test_empty_newest_month_file_keeps_hash_chain_intact(self) -> None:
        monitor = self.state / ".monitor"
        monitor.mkdir(mode=0o700)
        prior = {"time": "2026-01-01T00:00:00Z", "event": "start", "prev": None}
        prior_path = monitor / "history-2026-01.jsonl"
        prior_path.write_bytes(json.dumps(prior).encode() + b"\n")
        prior_path.chmod(0o600)
        empty_current = monitor / f"history-{datetime.now(UTC):%Y-%m}.jsonl"
        empty_current.write_bytes(b"")
        empty_current.chmod(0o600)

        self.assertTrue(journal.append_event(self.state, "stop", {"exit": 0}))
        self.assertEqual(journal.verify_chain(self.state)[2], [])

    def test_non_ascii_digits_rejected_in_days_and_verb(self) -> None:
        with self.assertRaises(ValueError):
            journal.manage_history(self.state, ["--days", "\u00b2"])
        self.assertEqual(
            journal.verb_journal_append([str(self.state), "alert", "code=\u00b2"]), 0
        )
        events = journal.read_events(self.state)
        self.assertEqual(events[-1]["code"], "\u00b2")
