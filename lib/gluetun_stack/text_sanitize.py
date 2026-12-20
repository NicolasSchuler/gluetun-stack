"""Lightweight text sanitization and byte formatting helpers (zero heavy imports)."""

from __future__ import annotations

import unicodedata


def printable(value: object) -> str:
    """Strip Unicode control/format/surrogate/unassigned characters."""
    text = str(value)
    return "".join(
        ch for ch in text if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Cn")
    )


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
