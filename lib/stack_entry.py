#!/usr/bin/env python3
"""Lightweight cached-bytecode entrypoint for stack_helpers.

Executing `python3 lib/stack_helpers.py` compiles 6,900+ lines from source on
every call because CPython never caches `.pyc` for `__main__`. Routing shell
helper calls through this tiny shim imports `stack_helpers` from `.pyc` instead.
"""

from __future__ import annotations

import sys
from pathlib import Path

_LIB_DIR = str(Path(__file__).resolve().parent)
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

import stack_helpers  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(stack_helpers.main())
