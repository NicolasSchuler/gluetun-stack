#!/usr/bin/env python3
"""Direct cached-bytecode entrypoint for user-facing `gluetun-stack` CLI commands.

Breaks the circular dispatch where `gluetun-stack` previously invoked
`lib/stack_helpers.py` as `__main__`, which then imported `stack_cli`, which
re-imported `stack_helpers` a second time.
"""

from __future__ import annotations

import sys
from pathlib import Path

_LIB_DIR = str(Path(__file__).resolve().parent)
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)


def _strip_separator(args: list[str]) -> list[str]:
    return args[1:] if args and args[0] == "--" else args


def _dispatch_cli(command: str, clean: list[str]) -> int:
    import stack_cli

    if command == "status":
        if len(clean) < 2:
            raise ValueError("status requires code_dir and state_dir")
        code_arg, state_arg, rest = clean[0], clean[1], clean[2:]
        as_json = False
        probe = False
        for flag in rest:
            if flag == "--json":
                as_json = True
            elif flag == "--probe":
                probe = True
            elif flag in ("-h", "--help"):
                print("Usage: gluetun-stack status [--json] [--probe]")
                return 0
            elif flag.startswith("-"):
                raise ValueError(f"unknown status option: {flag}")
            else:
                raise ValueError(f"unexpected status argument: {flag}")
        return stack_cli.cmd_status(
            Path(code_arg), Path(state_arg), as_json=as_json, probe=probe
        )
    if command == "qbt-password":
        if len(clean) < 2:
            raise ValueError("qbt-password requires code_dir and state_dir")
        return stack_cli.cmd_qbt_password(
            Path(clean[0]), Path(clean[1]), clean[2:]
        )
    if command == "init":
        if len(clean) < 3:
            raise ValueError("init requires code_dir, state_dir, and python")
        return stack_cli.run_init(
            Path(clean[0]), Path(clean[1]), clean[2], clean[3:]
        )
    if command == "launchd":
        if len(clean) < 3:
            raise ValueError("launchd requires code_dir, state_dir, and python")
        return stack_cli.manage_launchd(
            Path(clean[0]), Path(clean[1]), clean[2], clean[3:]
        )
    if command == "migrate":
        if len(clean) < 2:
            raise ValueError("migrate requires code_dir and state_dir")
        return stack_cli.cmd_migrate(Path(clean[0]), Path(clean[1]), clean[2:])
    if command == "config":
        if len(clean) < 2:
            raise ValueError("config requires code_dir and state_dir")
        return stack_cli.manage_config(Path(clean[0]), Path(clean[1]), clean[2:])
    if command == "countries":
        if len(clean) < 1:
            raise ValueError("countries requires state_dir")
        return stack_cli.manage_countries(Path(clean[0]), clean[1:])
    if command == "wireguard-key":
        if len(clean) < 1:
            raise ValueError("wireguard-key requires state_dir")
        return stack_cli.manage_wireguard_key(Path(clean[0]), clean[1:])
    if command == "runtime":
        if len(clean) < 2:
            raise ValueError("runtime requires code_dir and state_dir")
        return stack_cli.manage_runtime(Path(clean[0]), Path(clean[1]), clean[2:])
    if command == "proxy":
        if len(clean) < 2:
            raise ValueError("proxy requires code_dir and state_dir")
        return stack_cli.manage_proxy(Path(clean[0]), Path(clean[1]), clean[2:])
    if command == "run":
        if len(clean) < 2:
            raise ValueError("run requires code_dir and state_dir")
        return stack_cli.run_via_proxy(Path(clean[0]), Path(clean[1]), clean[2:])
    if command == "torrent":
        if len(clean) < 2:
            raise ValueError("torrent requires code_dir and state_dir")
        return stack_cli.manage_torrent(Path(clean[0]), Path(clean[1]), clean[2:])
    if command == "upgrade-images":
        if len(clean) < 2:
            raise ValueError("upgrade-images requires code_dir and state_dir")
        return stack_cli.manage_upgrade_images(
            Path(clean[0]), Path(clean[1]), clean[2:]
        )
    if command == "reconnect":
        if len(clean) < 2:
            raise ValueError("reconnect requires code_dir and state_dir")
        return stack_cli.manage_reconnect(Path(clean[0]), Path(clean[1]), clean[2:])
    if command == "diagnose":
        if len(clean) < 2:
            raise ValueError("diagnose requires code_dir and state_dir")
        return stack_cli.manage_diagnose(Path(clean[0]), Path(clean[1]), clean[2:])
    print(f"FAIL: unknown command: {command}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if not arguments or arguments[0] in ("-h", "--help"):
        print("Usage: cli_main.py <command> [args...]")
        return 0 if arguments else 2

    command, raw = arguments[0], arguments[1:]
    clean = _strip_separator(raw)
    try:
        return _dispatch_cli(command, clean)
    except (EOFError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
