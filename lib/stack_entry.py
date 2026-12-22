#!/usr/bin/env python3
"""Cached-bytecode entry point for the shell helper verbs.

CPython never caches `.pyc` for `__main__`, so the shell runs this shim and it
imports `stack_helpers` (which checks the Python version first) from its cached
bytecode; the verb's own module is then imported from `.pyc` as well.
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
