#!/usr/bin/env python3
"""Cached-bytecode entry point for the Python `gluetun-stack` commands.

The `gluetun-stack` launcher runs ``cli_main.py COMMAND -- POSITIONALS ARGS``;
`gluetun_stack.cli.COMMANDS` lists the commands and the positionals each takes.
"""

from __future__ import annotations

import sys
from pathlib import Path

_LIB_DIR = str(Path(__file__).resolve().parent)
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)


def _strip_separator(args: list[str]) -> list[str]:
    return args[1:] if args and args[0] == "--" else args


def _report_failure(command: str, args: list[str], exc: Exception) -> None:
    from gluetun_stack.errors import UsageError

    print(f"FAIL: {exc}", file=sys.stderr)
    if isinstance(exc, UsageError):
        print(f"See: gluetun-stack {command} --help", file=sys.stderr)
    # Scripts that asked for JSON get JSON. After `run`, options belong to the
    # command that the user wants to run.
    if "--json" in args and command != "run":
        import json

        payload = {"schema_version": 1, "status": "error", "error": str(exc)}
        print(json.dumps(payload, indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if not arguments or arguments[0] in ("-h", "--help"):
        print("Usage: cli_main.py <command> [args...]")
        return 0 if arguments else 2

    command, raw = arguments[0], arguments[1:]
    clean = _strip_separator(raw)
    try:
        from gluetun_stack.cli import run_command

        status = run_command(command, clean)
    except (EOFError, OSError, ValueError, KeyError, TypeError) as exc:
        _report_failure(command, clean, exc)
        return 1
    if status is None:
        print(f"FAIL: unknown command: {command}", file=sys.stderr)
        return 2
    return status


if __name__ == "__main__":
    raise SystemExit(main())
