"""Structured machine-readable progress events for long-running stack operations.

Emitted on stderr only when ``GLUETUN_PROGRESS_EVENTS=1`` is set (for example by
Gluetun Stack.app), keeping human terminal output unchanged while freeing the
GUI from fragile English-prose log scraping.
"""

from __future__ import annotations

import json
import os
import sys
from typing import TextIO

from gluetun_stack.constants import SCHEMA_VERSION, STACK_PROGRESS_EVENTS_ENV
from gluetun_stack.verb_args import strip_separator

PROGRESS_EVENT_PREFIX = "PROGRESS_EVENT: "


def progress_events_enabled() -> bool:
    """Return True when structured stderr progress events are opted in via env."""
    return os.environ.get(STACK_PROGRESS_EVENTS_ENV, "") == "1"


def emit_progress_event(
    stage: str,
    step: str,
    detail: str = "",
    *,
    stream: TextIO | None = None,
) -> None:
    """Emit a single-line JSON progress event when GLUETUN_PROGRESS_EVENTS=1."""
    if not progress_events_enabled():
        return
    target = sys.stderr if stream is None else stream
    payload: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "stage": stage,
        "step": step,
    }
    if detail:
        payload["detail"] = detail
    target.write(
        f"{PROGRESS_EVENT_PREFIX}"
        f"{json.dumps(payload, separators=(',', ':'), sort_keys=True)}\n"
    )
    target.flush()


def verb_emit_progress(raw: list[str]) -> int:
    """`emit-progress STAGE STEP [DETAIL]`: emit one progress event."""
    clean = strip_separator(raw)
    if len(clean) not in (2, 3):
        raise ValueError("emit-progress expects stage, step[, detail]")
    emit_progress_event(clean[0], clean[1], clean[2] if len(clean) == 3 else "")
    return 0
