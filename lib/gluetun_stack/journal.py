"""Private, append-only local history of checks, starts, stops, and alerts.

Records are JSON lines in `.monitor/history-YYYY-MM.jsonl`. Each one carries the
SHA-256 of the line before it, so an edited, removed, or damaged line shows up
in `gluetun-stack history --verify`. That is protection against accidents and
casual edits, not against the owner of the files, who can rewrite the chain.

Nothing here may influence a safety decision: `append_event` never raises, waits
at most a second, and is only called after the action it describes.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from gluetun_stack.diagnose_redact import (
    build_diagnostic_path_replacements,
    collect_local_secret_scrub_values,
    redact_diagnostic_text,
)
from gluetun_stack.monitor_state import (
    ensure_private_monitor_dir,
    open_monitor_directory,
    open_monitor_file,
)
from gluetun_stack.text_sanitize import printable
from gluetun_stack.verb_args import strip_separator

RETAINED_MONTHS = 12
# A month this large keeps its verdicts but drops the per-check detail.
DETAIL_LIMIT_BYTES = 16 * 1024 * 1024
MAX_TEXT_CHARS = 300
MAX_CHECKS = 64
MAX_RECORD_BYTES = 32 * 1024
LOCK_ATTEMPTS = 50
LOCK_RETRY_SECONDS = 0.02

_FILE_RE = re.compile(r"history-\d{4}-\d{2}\.jsonl")
_REASON_KINDS = {
    1: ("FAIL",),
    2: ("UNKNOWN",),
    3: ("LEAK",),
    4: ("LEAK",),
    5: ("NOT READY",),
}
_CHECK_TITLES = {
    0: "Check passed",
    1: "CHECK FAILED",
    2: "Check inconclusive",
    3: "LEAK, stack stopped",
    4: "LEAK, stack could not be fully stopped",
    5: "Check found the stack not ready",
}


def _clean_text(
    value: object,
    *,
    secret_literals: Collection[str] = (),
    path_replacements: Sequence[tuple[str, str]] = (),
) -> str:
    text = printable(
        redact_diagnostic_text(
            str(value),
            path_replacements=path_replacements,
            secret_literals=secret_literals,
        )
    )
    return text if len(text) <= MAX_TEXT_CHARS else text[: MAX_TEXT_CHARS - 1] + "…"


def _history_names(directory: int) -> list[str]:
    return sorted(name for name in os.listdir(directory) if _FILE_RE.fullmatch(name))


def _last_line(descriptor: int) -> tuple[bytes, bool]:
    """Return the last line without its newline, and whether it was complete."""
    window = MAX_RECORD_BYTES * 2
    offset = max(0, os.fstat(descriptor).st_size - window)
    tail = os.pread(descriptor, window, offset)
    complete = tail.endswith(b"\n") or not tail
    return tail.rstrip(b"\n").rpartition(b"\n")[2], complete


def _digest(line: bytes) -> str:
    return hashlib.sha256(line).hexdigest()


def _take_lock(directory: int) -> int | None:
    descriptor = open_monitor_file(directory, "history.lock", create=True)
    for _ in range(LOCK_ATTEMPTS):
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            time.sleep(LOCK_RETRY_SECONDS)
        else:
            return descriptor
    os.close(descriptor)
    return None


def _append_locked(directory: int, record: dict[str, Any], now: datetime) -> None:
    names = _history_names(directory)
    current = f"history-{now:%Y-%m}.jsonl"
    # After the clock moves back, keep appending to the newest file so the
    # order of the lines stays the order in which things happened.
    name = max([current, *names[-1:]])
    previous = b""
    complete = True
    for idx, candidate in enumerate(reversed(names)):
        opened = open_monitor_file(directory, candidate)
        try:
            line, is_complete = _last_line(opened)
        finally:
            os.close(opened)
        if idx == 0:
            complete = is_complete
        if line:
            previous = line
            break
    record["prev"] = _digest(previous) if previous else None

    descriptor = open_monitor_file(directory, name, create=True, append=True)
    try:
        if os.fstat(descriptor).st_size > DETAIL_LIMIT_BYTES:
            record.pop("checks", None)
        encoded = _encode(record)
        if len(encoded) > MAX_RECORD_BYTES:
            record.pop("checks", None)
            encoded = _encode(record)
        # A crash can leave half a line. End it, so only that record is lost.
        if name in names and not complete:
            encoded = b"\n" + encoded
        view = memoryview(encoded)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise OSError("short write to history file")
            view = view[written:]
    finally:
        os.close(descriptor)
    if name not in names:
        for old in names[: max(0, len(names) + 1 - RETAINED_MONTHS)]:
            os.unlink(old, dir_fd=directory)


def _encode(record: Mapping[str, Any]) -> bytes:
    text = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    return text.encode("utf-8", "replace") + b"\n"


def append_event(
    state_dir: Path,
    event: str,
    fields: Mapping[str, object] | None = None,
    *,
    checks: Sequence[tuple[str, str]] = (),
) -> bool:
    """Record one event. Returns False instead of raising when it cannot."""
    now = datetime.now(UTC)
    secret_literals: set[str] = set()
    path_replacements: list[tuple[str, str]] = []
    with suppress(OSError, ValueError):
        secret_literals = collect_local_secret_scrub_values(state_dir)
    with suppress(OSError, ValueError):
        path_replacements = build_diagnostic_path_replacements(state_dir, state_dir)
    record: dict[str, Any] = {"time": f"{now:%Y-%m-%dT%H:%M:%SZ}", "event": event}
    for key, value in (fields or {}).items():
        if value is None or value == "":
            continue
        record[key] = (
            value
            if isinstance(value, int)
            else _clean_text(
                value,
                secret_literals=secret_literals,
                path_replacements=path_replacements,
            )
        )
    if checks:
        record["checks"] = [
            [
                kind,
                _clean_text(
                    text,
                    secret_literals=secret_literals,
                    path_replacements=path_replacements,
                ),
            ]
            for kind, text in checks[:MAX_CHECKS]
        ]
    try:
        directory = ensure_private_monitor_dir(state_dir)
        try:
            lock = _take_lock(directory)
            if lock is None:
                return False
            try:
                _append_locked(directory, record, now)
            finally:
                os.close(lock)
        finally:
            os.close(directory)
    except (OSError, ValueError):
        return False
    return True


def parse_checks(text: str) -> list[tuple[str, str]]:
    """Parse the checker's `KIND<TAB>message` result lines."""
    parsed = (line.partition("\t") for line in text.splitlines())
    return [(kind, message) for kind, tab, message in parsed if tab]


def verdict_reason(exit_code: int, checks: Sequence[tuple[str, str]]) -> str:
    """Return the message behind a verdict, redacted, or an empty string."""
    wanted = _REASON_KINDS.get(exit_code, ())
    for kind, message in checks:
        if kind in wanted:
            return _clean_text(message)
    return ""


def _read_lines(state_dir: Path) -> Iterator[tuple[str, int, bytes]]:
    """Yield (file, line number, raw line) for the whole history, oldest first."""
    try:
        directory = open_monitor_directory(state_dir / ".monitor")
    except FileNotFoundError:
        return
    try:
        for name in _history_names(directory):
            with os.fdopen(open_monitor_file(directory, name), "rb") as handle:
                for number, line in enumerate(handle, start=1):
                    yield name, number, line.rstrip(b"\n")
    finally:
        os.close(directory)


def _parse_record(line: bytes) -> dict[str, Any] | None:
    try:
        record = json.loads(line)
    except ValueError:
        return None
    if not isinstance(record, dict) or not isinstance(record.get("time"), str):
        return None
    return record


def read_events(state_dir: Path) -> list[dict[str, Any]]:
    """Return every readable record, oldest first."""
    records = (_parse_record(line) for _, _, line in _read_lines(state_dir))
    return [record for record in records if record is not None]


def verify_chain(state_dir: Path) -> tuple[int, str, list[str]]:
    """Return (records, digest of the last line, problems) for the history."""
    problems: list[str] = []
    count = 0
    previous: str | None = None
    for name, number, line in _read_lines(state_dir):
        record = _parse_record(line)
        if record is None:
            problems.append(f"{name} line {number} is damaged")
        elif previous is not None and record.get("prev") != previous:
            problems.append(f"{name} line {number} does not follow the line before it")
        count += 1
        previous = _digest(line)
    return count, previous or "", problems


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _describe_check(record: Mapping[str, Any]) -> str:
    exit_code = record.get("exit")
    title = _CHECK_TITLES.get(
        exit_code if isinstance(exit_code, int) else -1,
        f"Check ended unexpectedly (exit {exit_code})",
    )
    text = f"{title} ({record.get('trigger', 'manual check')})"
    if reason := record.get("reason"):
        return f"{text}: {reason}"
    passed = sum(1 for item in record.get("checks", []) if item[:1] == ["PASS"])
    details = [_plural(passed, "check") + " passed"] if passed else []
    if place := record.get("server") or record.get("country"):
        details.append(f"exit {place}")
    return f"{text}: {', '.join(details)}" if details else text


def _describe(record: Mapping[str, Any]) -> str:
    event = record.get("event")
    exit_code = record.get("exit")
    if event == "check":
        return _describe_check(record)
    if event == "start":
        if exit_code == 0:
            return "Stack started and verified"
        return f"START FAILED, stack rolled back (exit {exit_code})"
    if event == "stop":
        by = record.get("by", "command")
        if exit_code == 0:
            return f"Stack stopped and removal verified (by {by})"
        if exit_code == 2:
            return f"Stack stopped, but a service did not exit cleanly (by {by})"
        return f"STOP INCOMPLETE (by {by}, exit {exit_code})"
    if event == "monitor-start":
        return "Monitor started"
    if event == "monitor-stop":
        return f"Monitor ended ({record.get('cause', 'unknown cause')})"
    if event == "self-test":
        result = {"pass": "passed", "fail": "FAILED"}.get(
            str(record.get("result")), "could not be completed"
        )
        failed = record.get("failed")
        return f"Kill switch test {result}" + (f": {failed}" if failed else "")
    if event == "alert":
        return f"Alert: {record.get('message', '')}"
    return str(event)


def _local_time(record: Mapping[str, Any]) -> datetime | None:
    try:
        parsed = datetime.strptime(record["time"], "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC).astimezone()


def format_history(records: Sequence[Mapping[str, Any]], *, details: bool) -> list[str]:
    """Render records as plain sentences, grouped by local day."""
    lines: list[str] = []
    day = ""
    watching = False
    for record in records:
        when = _local_time(record)
        if when is None:
            continue
        heading = f"{when:%Y-%m-%d} (times in {when:%Z}, UTC{when:%z})"
        if heading != day:
            lines += ["", heading] if lines else [heading]
            day = heading
        event = record.get("event")
        if event == "monitor-start" and watching:
            lines.append("            The previous monitor left no exit record")
        watching = event == "monitor-start" or (watching and event != "monitor-stop")
        lines.append(f"  {when:%H:%M:%S}  {printable(_describe(record))}")
        if details:
            lines += [
                f"              {printable(str(kind))}: {printable(str(text))}"
                for kind, text in record.get("checks", [])
            ]
    return lines


def _print_verification(state_dir: Path) -> int:
    count, head, problems = verify_chain(state_dir)
    if not count:
        print("No history has been recorded yet.")
        return 0
    if problems:
        print("FAIL: the history was changed or damaged:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    print(f"PASS: all {_plural(count, 'record')} follow each other without a break")
    print(f"Fingerprint of the latest record: {head}")
    print(
        "Keep that fingerprint somewhere else to prove later that nothing before "
        "it was rewritten."
    )
    return 0


HISTORY_USAGE = """\
Usage: gluetun-stack history [--days N] [--details] [--json]
       gluetun-stack history --verify

Show what happened on this Mac: checks and their results, starts, stops,
alerts, and when the monitor was running. Everything is local and contains no
IP addresses or torrent names.

  --days N    Show the last N days (default 7; 0 shows everything)
  --details   List every individual result of each check
  --json      Print the records as JSON
  --verify    Report records that were changed, removed, or damaged

Exit status: 0 on success, 1 when --verify finds a problem."""


def manage_history(state_dir: Path, args: Sequence[str]) -> int:
    """Run `gluetun-stack history`."""
    days = 7
    details = as_json = verify = False
    remaining = list(args)
    while remaining:
        flag = remaining.pop(0)
        if flag in ("-h", "--help"):
            print(HISTORY_USAGE)
            return 0
        if flag == "--details":
            details = True
        elif flag == "--json":
            as_json = True
        elif flag == "--verify":
            verify = True
        elif (
            flag == "--days"
            and remaining
            and remaining[0].isascii()
            and remaining[0].isdigit()
        ):
            days = min(int(remaining.pop(0)), 36500)
        elif flag == "--days":
            raise ValueError("--days requires a whole number")
        else:
            raise ValueError(f"unknown history argument: {flag}")
    if verify:
        return _print_verification(state_dir)

    records = read_events(state_dir)
    if days:
        cutoff = datetime.now(UTC) - timedelta(days=days)
        records = [
            record
            for record in records
            if (when := _local_time(record)) is not None and when >= cutoff
        ]
    if as_json:
        print(json.dumps({"schema_version": 1, "records": records}, indent=2))
        return 0
    if not records:
        print("Nothing was recorded in this period.")
        return 0
    print("\n".join(format_history(records, details=details)))
    return 0


def verb_journal_append(raw: list[str]) -> int:
    """`journal-append STATE_DIR EVENT [KEY=VALUE...]`: 2 when nothing was recorded."""
    clean = strip_separator(raw)
    if len(clean) < 2:
        raise ValueError("journal-append requires a state directory and an event")
    journal_fields: dict[str, object] = {}
    for item in clean[2:]:
        key, _, value = item.partition("=")
        journal_fields[key] = (
            int(value) if value.isascii() and value.isdigit() else value
        )
    recorded = append_event(Path(clean[0]), clean[1], journal_fields)
    return 0 if recorded else 2
