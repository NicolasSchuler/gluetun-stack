"""`gluetun-stack qbt-password`: qBittorrent Web UI PBKDF2 password."""

from __future__ import annotations

import base64
import fcntl
import getpass
import hashlib
import os
import secrets
import sys
from pathlib import Path

from gluetun_stack.cli.engine import ensure_qbt_not_running
from gluetun_stack.compose import resolve_tracker_mode
from gluetun_stack.constants import DEFAULT_TRACKER_MODE, QBT_PASSWORD_SECRET_NAME
from gluetun_stack.errors import UsageError
from gluetun_stack.fs_security import atomic_write_private, open_dir_fd, read_safe_text
from gluetun_stack.lifecycle import acquire_lifecycle_flock, lifecycle_guard
from gluetun_stack.qbt_policy import (
    MAX_QBT_CONFIG_BYTES,
    QBT_CONFIG_FULL,
    QBT_CONFIG_REL,
    QBT_CONFIG_ROOT,
    QBT_WEBUI_SECTION_MIGRATION_VERSION,
    qbt_config_problems,
    qbt_migration_version,
    qbt_prepare_config,
)

PBKDF2_ITERATIONS = 100_000


PBKDF2_SALT_BYTES = 16


PBKDF2_HASH_BYTES = 64


def _write_qbt_password_secret(state_dir: Path, password: str) -> Path:
    secrets_dir = state_dir / "secrets"
    if secrets_dir.is_symlink():
        raise ValueError("secrets must not be a symbolic link")
    secrets_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    dir_fd = open_dir_fd(secrets_dir)
    try:
        os.fchmod(dir_fd, 0o700)
    finally:
        os.close(dir_fd)
    secret_path = secrets_dir / QBT_PASSWORD_SECRET_NAME
    atomic_write_private(secret_path, password.encode("utf-8"), mode=0o600)
    return secret_path


def generate_qbt_pbkdf2_value(password: str) -> str:
    """Quoted qBittorrent @ByteArray PBKDF2-SHA512 value with a fresh random salt.

    Rejects empty passwords and those containing NUL, CR, or LF.
    """
    if not password:
        raise ValueError("password must not be empty")
    if any(ch in password for ch in ("\n", "\r", "\x00")):
        raise ValueError("password must not contain NUL or newline characters")
    salt = secrets.token_bytes(PBKDF2_SALT_BYTES)
    digest = hashlib.pbkdf2_hmac(
        "sha512",
        password.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
        dklen=PBKDF2_HASH_BYTES,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    digest_b64 = base64.b64encode(digest).decode("ascii")
    return f'"@ByteArray({salt_b64}:{digest_b64})"'


def update_qbt_password_text(config_text: str, pbkdf2_value: str) -> str:
    """Set the Web UI hash in the section the config's migration version uses.

    Drops the key from the other section so only one hash stays effective.
    """
    migration_version = qbt_migration_version(config_text)
    use_webui_section = (
        migration_version is not None
        and migration_version >= QBT_WEBUI_SECTION_MIGRATION_VERSION
    )
    if use_webui_section:
        target_section = "[WebUI]"
        target_prefix = "Password_PBKDF2="
        stale_section = "[Preferences]"
        stale_prefix = "WebUI\\Password_PBKDF2="
    else:
        target_section = "[Preferences]"
        target_prefix = "WebUI\\Password_PBKDF2="
        stale_section = "[WebUI]"
        stale_prefix = "Password_PBKDF2="

    lines = config_text.splitlines()
    target_line = f"{target_prefix}{pbkdf2_value}"
    output: list[str] = []
    current_section = ""
    inserted = False
    found_target_section = False
    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if current_section == target_section and not inserted:
                output.append(target_line)
                inserted = True
            current_section = stripped
            if current_section == target_section:
                found_target_section = True
            output.append(raw)
            continue
        if current_section == target_section and stripped.startswith(target_prefix):
            if not inserted:
                output.append(target_line)
                inserted = True
            continue
        if current_section == stale_section and stripped.startswith(stale_prefix):
            continue
        output.append(raw)
    if current_section == target_section and not inserted:
        output.append(target_line)
        inserted = True
    if not found_target_section:
        if output and output[-1] != "":
            output.append("")
        output.extend([target_section, target_line])
    return "\n".join(output) + "\n"


def set_qbt_password(
    code_dir: Path,
    state_dir: Path,
    password: str,
    *,
    check_running: bool = True,
) -> None:
    """Safely seed (if needed) and set WebUI\\Password_PBKDF2 under lifecycle lock."""
    pbkdf2_value = generate_qbt_pbkdf2_value(password)
    state_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    guard = lifecycle_guard(state_dir, create=True)
    try:
        acquire_lifecycle_flock(guard)
        try:
            if check_running:
                ensure_qbt_not_running(state_dir, code_dir=code_dir)
            seed = code_dir / "qbittorrent/defaults/qBittorrent.conf"
            prev_cwd = Path.cwd()
            os.chdir(state_dir)
            try:
                env_path = state_dir / ".env"
                tracker_mode = (
                    resolve_tracker_mode(env_path, environ={})
                    if env_path.is_file()
                    else DEFAULT_TRACKER_MODE
                )
                _, problems = qbt_prepare_config(
                    QBT_CONFIG_ROOT,
                    QBT_CONFIG_REL,
                    seed,
                    tracker_mode=tracker_mode,
                )
                if problems:
                    raise ValueError("; ".join(problems))
                conf_path = state_dir / QBT_CONFIG_FULL
                current = read_safe_text(
                    conf_path, max_bytes=MAX_QBT_CONFIG_BYTES
                )
                updated = update_qbt_password_text(current, pbkdf2_value)
                post_problems = qbt_config_problems(
                    updated, tracker_mode=tracker_mode
                )
                if post_problems:
                    raise ValueError("; ".join(post_problems))
                atomic_write_private(conf_path, updated.encode("utf-8"), mode=0o600)

                new_conf_path = conf_path.with_name("qBittorrent_new.conf")
                if new_conf_path.exists() or new_conf_path.is_symlink():
                    new_current = read_safe_text(
                        new_conf_path, max_bytes=MAX_QBT_CONFIG_BYTES
                    )
                    if new_current.strip():
                        new_updated = update_qbt_password_text(
                            new_current, pbkdf2_value
                        )
                        new_problems = qbt_config_problems(
                            new_updated, tracker_mode=tracker_mode
                        )
                        if new_problems:
                            raise ValueError("; ".join(new_problems))
                        atomic_write_private(
                            new_conf_path, new_updated.encode("utf-8"), mode=0o600
                        )
                _write_qbt_password_secret(state_dir, password)
            finally:
                os.chdir(prev_cwd)
        finally:
            fcntl.flock(guard, fcntl.LOCK_UN)
    finally:
        os.close(guard)


def cmd_qbt_password(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    """`gluetun-stack qbt-password`: set the admin Web UI password while stopped.

    Prompts twice on a TTY, otherwise needs --password-stdin; refusals exit 1.
    """
    from_stdin = False
    skip_running_check = False
    for item in argv:
        if item == "--password-stdin":
            from_stdin = True
        elif item == "--no-running-check":
            skip_running_check = True
        elif item in ("-h", "--help"):
            print("Usage: gluetun-stack qbt-password [--password-stdin]")
            return 0
        elif item.startswith("-"):
            raise UsageError(f"unknown qbt-password option: {item}")
        else:
            raise UsageError(f"unexpected qbt-password argument: {item}")
    if from_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        if not sys.stdin.isatty():
            raise ValueError("pass --password-stdin when stdin is not a terminal")
        password = getpass.getpass("New qBittorrent Web UI password (user admin): ")
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            raise ValueError("passwords do not match")
    set_qbt_password(
        code_dir,
        state_dir,
        password,
        check_running=not skip_running_check,
    )
    print("PASS: updated qBittorrent Web UI password (username: admin)")
    return 0
