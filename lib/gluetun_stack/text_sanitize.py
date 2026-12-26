"""Lightweight text sanitization and byte formatting helpers (zero heavy imports)."""

from __future__ import annotations

import sys
import unicodedata

from gluetun_stack.verb_args import expect_args

# Upstream container log substrings that look like warnings/errors but are
# expected under this stack's hardened defaults and active verification probes.
_BENIGN_CONTAINER_LOG_NOTES: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("401 GET /v1/vpn/status",),
        "benign: expected monitor control-server lockout probe",
    ),
    (
        ("401 GET /v1/publicip/ip",),
        "benign: expected monitor control-server lockout probe",
    ),
    (
        ("listening for ICMP packets: socket open not permitted",),
        "benign: NET_RAW is intentionally dropped",
    ),
    (
        ("reverting VPN interface tun0 MTU to", "PMTUD failed"),
        "benign: NET_RAW is intentionally dropped",
    ),
    (
        ("permanently falling back to plain DNS over UDP checks",),
        "benign: NET_RAW is intentionally dropped",
    ),
    (
        ("BLOCK_SURVEILLANCE is obsolete",),
        "benign: upstream Gluetun deprecated its surveillance blocklist",
    ),
    (
        ("/api/v2/app/setPreferences", '[0/0] -> "-" [1]'),
        "benign: HTTP 200 port sync; wget wrote progress to stderr",
    ),
    (
        ("LocalPeer: failed to listen on local socket",),
        "benign: harmless Qt single-instance socket warning in container",
    ),
)


def printable(value: object) -> str:
    """Strip Unicode control/format/surrogate/unassigned characters."""
    text = str(value)
    return "".join(
        ch for ch in text if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Cn")
    )


def annotate_benign_container_log_line(line: str) -> str:
    """Append a concise [benign: ...] note to known-harmless container log lines."""
    clean = printable(line)
    for needles, note in _BENIGN_CONTAINER_LOG_NOTES:
        if all(needle in clean for needle in needles):
            return f"{clean} [{note}]"
    return clean


def format_bytes_human(num_bytes: int, *, short: bool = False) -> str:
    """Format a byte count cleanly for CLI, telemetry, or webhook summaries."""
    if num_bytes < 0:
        return "0 B"
    if num_bytes < 1024:
        return f"{num_bytes} B"
    value = float(num_bytes)
    units = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            if unit == "B":
                return f"{int(value)} B"
            if short:
                return f"{value:.1f} {unit}" if value < 100 else f"{value:.0f} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} PiB"


def verb_sanitize_lines(raw: list[str]) -> int:
    """`sanitize-lines [--annotate-benign]`: print stdin printable."""
    annotate_benign = False
    if raw == ["--annotate-benign"]:
        annotate_benign = True
    else:
        expect_args("sanitize-lines", raw, 0)
    raw_lines = (
        sys.stdin.buffer.read().decode("utf-8", errors="replace")
        if hasattr(sys.stdin, "buffer")
        else sys.stdin.read()
    )
    for line in raw_lines.splitlines():
        if annotate_benign:
            print(annotate_benign_container_log_line(line))
        else:
            print(printable(line))
    return 0
