"""`gluetun-stack migrate`: move state out of a legacy git checkout."""

from __future__ import annotations

import fcntl
import os
import stat
from pathlib import Path

from gluetun_stack.cli.engine import ensure_qbt_not_running
from gluetun_stack.constants import ALL_SECRET_FILES
from gluetun_stack.errors import UsageError
from gluetun_stack.fs_security import atomic_write_private, read_safe_bytes
from gluetun_stack.host_paths import stage_assets
from gluetun_stack.lifecycle import (
    acquire_lifecycle_flock,
    lifecycle_guard,
    probe_lifecycle_lock,
)


def _copy_tree_safe(src: Path, dst: Path) -> None:
    if src.is_symlink():
        raise ValueError(f"refusing to migrate symbolic link: {src}")
    dst.mkdir(mode=0o700, parents=True, exist_ok=True)
    for entry in os.scandir(src):
        entry_path = Path(entry.path)
        info = os.lstat(entry_path)
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(f"refusing to migrate symbolic link: {entry_path}")
        target = dst / entry.name
        if stat.S_ISDIR(info.st_mode):
            _copy_tree_safe(entry_path, target)
            target.chmod(stat.S_IMODE(info.st_mode) & 0o755)
        elif stat.S_ISREG(info.st_mode):
            data = read_safe_bytes(entry_path, max_bytes=256 * 1024 * 1024)
            atomic_write_private(target, data, mode=stat.S_IMODE(info.st_mode) & 0o600)


def migrate_checkout(
    old_dir: Path,
    code_dir: Path,
    state_dir: Path,
    *,
    force: bool = False,
) -> int:
    """Copy config, secrets, and state from an old checkout under the target lock.

    Refuses while the source is busy or running, symlinks, and an already
    configured target unless force; .env and secrets are written mode 600.
    """
    old_root = old_dir.resolve(strict=True)
    state_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    target_root = state_dir.resolve(strict=True)
    if old_root == target_root:
        raise ValueError("source and target state directories are identical")
    guard = lifecycle_guard(target_root, create=True)
    try:
        acquire_lifecycle_flock(guard)
        try:
            return _migrate_checkout_locked(
                old_root, code_dir, target_root, force=force
            )
        finally:
            fcntl.flock(guard, fcntl.LOCK_UN)
    finally:
        os.close(guard)


def _migrate_checkout_locked(
    old_root: Path,
    code_dir: Path,
    target_root: Path,
    *,
    force: bool = False,
) -> int:
    if probe_lifecycle_lock(old_root):
        raise ValueError(
            "a lifecycle operation is active in the source checkout; "
            "wait for it to finish"
        )
    ensure_qbt_not_running(old_root, code_dir=code_dir)
    if not force and (
        (target_root / ".env").exists()
        or (target_root / "secrets/wireguard_private_key").exists()
    ):
        raise ValueError(
            f"target {target_root} already contains configuration "
            "(pass --force to overwrite)"
        )

    copied: list[str] = []
    for filename in (".env", ".runtime.json"):
        src_file = old_root / filename
        if src_file.is_symlink():
            raise ValueError(f"refusing to migrate symbolic link: {src_file}")
        if src_file.is_file():
            data = read_safe_bytes(src_file, max_bytes=1024 * 1024)
            atomic_write_private(target_root / filename, data, mode=0o600)
            copied.append(filename)

    for secret_name in ALL_SECRET_FILES:
        old_secret = old_root / "secrets" / secret_name
        if old_secret.is_symlink():
            raise ValueError(f"refusing to migrate symbolic link: {old_secret}")
        if old_secret.is_file():
            secret_bytes = read_safe_bytes(old_secret, max_bytes=4096)
            secrets_dir = target_root / "secrets"
            secrets_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            secrets_dir.chmod(0o700)
            atomic_write_private(secrets_dir / secret_name, secret_bytes, mode=0o600)
            copied.append(f"secrets/{secret_name}")

    for dirname in ("qbittorrent/config", "state", "geoip"):
        src_dir = old_root / dirname
        if src_dir.is_symlink():
            raise ValueError(f"refusing to migrate symbolic link: {src_dir}")
        if src_dir.is_dir():
            _copy_tree_safe(src_dir, target_root / dirname)
            copied.append(f"{dirname}/")

    if not copied:
        raise ValueError(f"no gluetun-stack state files found in {old_root}")
    stage_assets(code_dir, target_root)
    print(f"PASS: migrated {', '.join(copied)} to {target_root}")
    print(
        "Next: run `CHECK_ONLY=1 gluetun-stack start` to verify, and do not start "
        f"containers from {old_root} again."
    )
    return 0


def cmd_migrate(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    """`gluetun-stack migrate OLD_CHECKOUT_DIR [--force]`; refusals exit 1."""
    force = False
    old_arg = ""
    for item in argv:
        if item in ("-h", "--help"):
            print("Usage: gluetun-stack migrate OLD_CHECKOUT_DIR [--force]")
            return 0
        if item == "--force":
            force = True
        elif item.startswith("-"):
            raise UsageError(f"unknown migrate option: {item}")
        elif not old_arg:
            old_arg = item
        else:
            raise UsageError(f"unexpected migrate argument: {item}")
    if not old_arg:
        raise UsageError("migrate requires OLD_CHECKOUT_DIR")
    return migrate_checkout(Path(old_arg), code_dir, state_dir, force=force)
