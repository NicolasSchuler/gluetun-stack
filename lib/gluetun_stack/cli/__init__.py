"""User-facing `gluetun-stack` commands that are implemented in Python.

`COMMANDS` is the one list of them. `lib/cli_main.py` dispatches through it and
imports only the module of the command being run. Each entry names the module,
the function, and the leading positional arguments the `gluetun-stack` launcher
passes before the user's own arguments; the function receives those (paths as
`Path`, the interpreter as a string) followed by the remaining arguments.
"""

from __future__ import annotations

import importlib
from pathlib import Path

from gluetun_stack.errors import UsageError

_STATE = ("state_dir",)
_CODE_STATE = ("code_dir", "state_dir")
_CODE_STATE_PYTHON = ("code_dir", "state_dir", "python")

COMMANDS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "status": ("status", "run_status", _CODE_STATE),
    "qbt-password": ("qbt_password", "cmd_qbt_password", _CODE_STATE),
    "init": ("init", "run_init", _CODE_STATE_PYTHON),
    "launchd": ("launchd", "manage_launchd", _CODE_STATE_PYTHON),
    "migrate": ("migrate", "cmd_migrate", _CODE_STATE),
    "config": ("config", "manage_config", _CODE_STATE),
    "countries": ("countries", "manage_countries", _STATE),
    "wireguard-key": ("wireguard_key", "manage_wireguard_key", _STATE),
    "runtime": ("runtime", "manage_runtime", _CODE_STATE),
    "proxy": ("proxy", "manage_proxy", _CODE_STATE),
    "run": ("proxy", "run_via_proxy", _CODE_STATE),
    "torrent": ("torrent", "manage_torrent", _CODE_STATE),
    "upgrade-images": ("upgrade", "manage_upgrade_images", _CODE_STATE),
    "reconnect": ("reconnect", "manage_reconnect", _CODE_STATE),
    "history": ("history", "cmd_history", _CODE_STATE),
    "diagnose": ("diagnose", "manage_diagnose", _CODE_STATE),
    "self-test": ("self_test", "manage_self_test", _CODE_STATE),
    "alerts": ("alerts", "manage_alerts", _STATE),
    "images": ("images", "manage_images", _STATE),
    "prune-images": ("images", "manage_prune_images", _STATE),
    "completion": ("completion", "manage_completion", ()),
}


# --mode and --vpn-mode mean the same wherever a VPN mode is chosen. Each command
# parses the one that its help shows.
_MODE_OPTION = {
    "init": "--mode",
    "reconnect": "--mode",
    "countries": "--mode",
    "wireguard-key": "--mode",
    "config": "--vpn-mode",
}


def _with_one_mode_option(command: str, args: list[str]) -> list[str]:
    wanted = _MODE_OPTION.get(command)
    if wanted is None:
        return args
    other = "--mode" if wanted == "--vpn-mode" else "--vpn-mode"
    return [
        wanted + arg[len(other) :] if arg.partition("=")[0] == other else arg
        for arg in args
    ]


def _join_names(names: tuple[str, ...]) -> str:
    if len(names) <= 2:
        return " and ".join(names)
    return ", ".join(names[:-1]) + f", and {names[-1]}"


def run_command(command: str, clean: list[str]) -> int | None:
    """Run one command; None when `command` is not a Python command."""
    entry = COMMANDS.get(command)
    if entry is None:
        return None
    module_name, function_name, positionals = entry
    if len(clean) < len(positionals):
        raise UsageError(f"{command} requires {_join_names(positionals)}")
    leading: list[object] = [
        value if name == "python" else Path(value)
        for name, value in zip(positionals, clean, strict=False)
    ]
    module = importlib.import_module(f"gluetun_stack.cli.{module_name}")
    args = _with_one_mode_option(command, clean[len(positionals) :])
    return getattr(module, function_name)(*leading, args)
