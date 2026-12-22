"""Argument parsing and failure reporting shared by helper verbs."""

from __future__ import annotations

import sys


def fail(message: str, status: int = 1) -> int:
    """Print a stack-helpers: message to stderr and return status."""
    print(f"stack-helpers: {message}", file=sys.stderr)
    return status


def strip_separator(args: list[str]) -> list[str]:
    """Drop one leading -- so option-like positionals pass through untouched."""
    return args[1:] if args and args[0] == "--" else args


def expect_args(command: str, args: list[str], count: int) -> list[str]:
    """Arguments without a leading --; ValueError unless exactly count remain."""
    clean = strip_separator(args)
    if len(clean) != count:
        raise ValueError(f"{command} expects {count} argument(s)")
    return clean
