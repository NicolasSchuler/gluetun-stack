"""`gluetun-stack history`: the local event history."""

from __future__ import annotations

from typing import TYPE_CHECKING

from gluetun_stack.journal import manage_history

if TYPE_CHECKING:
    from pathlib import Path


def cmd_history(_code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    """Show the history; it lives in the state directory alone."""
    return manage_history(state_dir, argv)
