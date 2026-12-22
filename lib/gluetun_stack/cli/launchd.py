"""`gluetun-stack launchd`: the managed monitor LaunchAgent."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack.constants import LAUNCHD_LABEL, SCHEMA_VERSION
from gluetun_stack.dotenv import dotenv_value
from gluetun_stack.errors import UsageError
from gluetun_stack.fs_security import atomic_write_private

if TYPE_CHECKING:
    from typing import Any


def default_runtime_path(home: Path | None = None) -> str:
    """Fixed LaunchAgent PATH that finds Homebrew, Podman, and Docker CLIs."""
    user_home = Path.home() if home is None else home
    entries = [
        "/opt/homebrew/bin",
        "/opt/podman/bin",
        "/usr/local/bin",
        "/Applications/Docker.app/Contents/Resources/bin",
        str(user_home / ".docker/bin"),
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]
    return ":".join(entries)


def is_untrusted_code_location(code_dir: Path) -> bool:
    """True when code_dir is unsafe for a login-time LaunchAgent to run.

    Covers symlinks, foreign-owned or group/world-writable dirs, and Downloads,
    Trash, mounted volume, or App Translocation paths.
    """
    if code_dir.is_symlink():
        return True
    home = Path.home()
    candidates = [Path(os.path.normpath(str(code_dir)))]
    if code_dir.exists():
        try:
            info = os.lstat(code_dir)
        except OSError:
            return True
        if info.st_uid not in (0, os.getuid()) or (info.st_mode & 0o022) != 0:
            return True
        with suppress(OSError):
            candidates.append(code_dir.resolve())
    for candidate in candidates:
        cand_str = str(candidate)
        if cand_str.startswith("/Volumes/") or "/AppTranslocation/" in cand_str:
            return True
        if cand_str.startswith("/Users/") and (
            "/Downloads/" in cand_str or "/.Trash/" in cand_str
        ):
            return True
        for folder in ("Downloads", ".Trash"):
            untrusted_root = home / folder
            if candidate == untrusted_root or untrusted_root in candidate.parents:
                return True
    return False


def build_launchd_plist(
    code_dir: Path,
    state_dir: Path,
    python_exe: str,
    *,
    podman_compose_provider: str = "",
) -> dict[str, Any]:
    """LaunchAgent plist that runs the host monitor once at login, never kept alive.

    Raises ValueError when code_dir is an untrusted location.
    """
    if is_untrusted_code_location(code_dir):
        raise ValueError(
            "cannot install LaunchAgent from an untrusted, writable, or "
            "translocated location; move the app to /Applications first"
        )
    env_vars: dict[str, str] = {
        "PATH": default_runtime_path(),
        "GLUETUN_STACK_PYTHON": python_exe,
    }
    if code_dir.resolve() != state_dir.resolve():
        env_vars["GLUETUN_STACK_HOME"] = str(state_dir)
    provider = podman_compose_provider or os.environ.get("PODMAN_COMPOSE_PROVIDER", "")
    if not provider and (state_dir / ".env").is_file():
        with suppress(OSError, ValueError):
            provider = (
                dotenv_value(state_dir / ".env", "PODMAN_COMPOSE_PROVIDER")
                or ""
            )
    if provider:
        env_vars["PODMAN_COMPOSE_PROVIDER"] = provider
    return {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": [
            python_exe,
            str(code_dir / "lib/monitor-files.py"),
            str(state_dir / ".monitor"),
            "run",
        ],
        "WorkingDirectory": str(state_dir),
        "EnvironmentVariables": env_vars,
        "RunAtLoad": True,
        "KeepAlive": False,
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/dev/null",
    }


def manage_launchd(
    code_dir: Path,
    state_dir: Path,
    python_exe: str,
    argv: list[str],
) -> int:
    """`gluetun-stack launchd install|uninstall|status` for the monitor agent.

    --no-load skips launchctl; an untrusted location or failed bootstrap exits 1.
    """
    action = ""
    plist_dir = Path.home() / "Library/LaunchAgents"
    load_agent = True
    as_json = False
    idx = 0
    while idx < len(argv):
        item = argv[idx]
        if item in ("-h", "--help"):
            print(
                "Usage: gluetun-stack launchd <install|uninstall|status> "
                "[--plist-dir DIR] [--no-load] [--json]"
            )
            return 0
        if item == "--no-load":
            load_agent = False
            idx += 1
            continue
        if item == "--json":
            as_json = True
            idx += 1
            continue
        if item == "--plist-dir":
            idx += 1
            if idx >= len(argv):
                raise UsageError("--plist-dir requires a directory")
            plist_dir = Path(argv[idx])
            idx += 1
            continue
        if item.startswith("-"):
            raise UsageError(f"unknown launchd option: {item}")
        if not action:
            action = item
            idx += 1
            continue
        raise UsageError(f"unexpected launchd argument: {item}")

    if action not in ("install", "uninstall", "status"):
        raise UsageError("launchd requires install, uninstall, or status")

    plist_path = plist_dir / f"{LAUNCHD_LABEL}.plist"
    domain = f"gui/{os.getuid()}"
    launchctl = shutil.which("launchctl")

    if action == "status":
        installed = plist_path.is_file()
        loaded = False
        if load_agent and installed and launchctl:
            res = subprocess.run(  # noqa: S603
                [launchctl, "print", f"{domain}/{LAUNCHD_LABEL}"],
                capture_output=True,
                text=True,
                check=False,
            )
            loaded = res.returncode == 0
        payload = {
            "schema_version": SCHEMA_VERSION,
            "label": LAUNCHD_LABEL,
            "plist_path": str(plist_path),
            "installed": installed,
            "loaded": loaded,
        }
        if as_json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            state_txt = "installed" if installed else "not installed"
            load_txt = ", loaded" if loaded else ""
            print(f"LaunchAgent {LAUNCHD_LABEL}: {state_txt}{load_txt} ({plist_path})")
        return 0

    if action == "uninstall":
        if load_agent and launchctl:
            subprocess.run(  # noqa: S603
                [launchctl, "bootout", f"{domain}/{LAUNCHD_LABEL}"],
                capture_output=True,
                text=True,
                check=False,
            )
        if plist_path.exists() or plist_path.is_symlink():
            plist_path.unlink()
        print(f"PASS: uninstalled LaunchAgent {LAUNCHD_LABEL}")
        return 0

    import plistlib

    plist_obj = build_launchd_plist(code_dir, state_dir, python_exe)
    plist_bytes = plistlib.dumps(plist_obj, fmt=plistlib.FMT_XML, sort_keys=True)
    plist_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    atomic_write_private(plist_path, plist_bytes, mode=0o644)
    if load_agent and launchctl:
        subprocess.run(  # noqa: S603
            [launchctl, "bootout", f"{domain}/{LAUNCHD_LABEL}"],
            capture_output=True,
            text=True,
            check=False,
        )
        boot = subprocess.run(  # noqa: S603
            [launchctl, "bootstrap", domain, str(plist_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if boot.returncode != 0:
            detail = (boot.stderr or boot.stdout).strip()
            raise ValueError(
                f"launchctl bootstrap failed ({detail}); check System Settings -> "
                "General -> Login Items if background items are disabled"
            )
    print(f"PASS: installed LaunchAgent at {plist_path}")
    return 0
