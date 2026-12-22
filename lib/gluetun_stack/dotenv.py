"""Single-pass dotenv parsing and unified atomic .env rewriting."""

from __future__ import annotations

import os
import re
from pathlib import Path

from gluetun_stack.fs_security import (
    atomic_write_in_dir,
    check_private_owner,
    open_dir_fd,
    read_safe_text,
)
from gluetun_stack.verb_args import expect_args, strip_separator

DOTENV_ASSIGNMENT = re.compile(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)")
ENV_BANNER = (
    "# Written by start-stack.sh. VPN_MODE and SERVER_COUNTRIES are the",
    "# selection; the three Gluetun switches are derived from VPN_MODE.",
)
MAX_DOTENV_BYTES = 1024 * 1024


def parse_dotenv_value(name: str, value: str) -> str:
    """One literal dotenv value: comments, quotes, no interpolation."""
    if value.startswith("#"):
        return ""
    if value[:1] in ("'", '"'):
        quote = value[0]
        end = value.find(quote, 1)
        if end < 0:
            raise ValueError(
                f"{name}: unterminated quote; multiline values are unsupported"
            )
        remainder = value[end + 1 :].strip()
        if remainder and not remainder.startswith("#"):
            raise ValueError(f"{name}: unexpected text after the quoted value")
        parsed = value[1:end]
        if quote == '"' and ("$" in parsed or "\\" in parsed):
            raise ValueError(
                f"{name}: interpolation and escapes are unsupported; "
                "write the value literally or single-quote it"
            )
        return parsed
    parsed = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
    if "$" in parsed:
        raise ValueError(
            f"{name}: interpolation is unsupported; write the value literally"
        )
    return parsed


def parse_dotenv_raw_text(text: str) -> dict[str, str]:
    """Validate assignment lines once and map each key to its last raw RHS string.

    Leaves RHS strings unparsed until a specific key is requested, so
    Compose-only interpolation in unrelated keys (e.g. DOWNLOADS_PATH) remains
    usable when reading other keys.
    """
    raw_map: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = DOTENV_ASSIGNMENT.fullmatch(line)
        if not match:
            raise ValueError(f"invalid dotenv assignment on line {number}")
        raw_map[match.group(1)] = match.group(2)
    return raw_map


def parse_dotenv_raw(path: Path) -> dict[str, str]:
    """Read and validate a dotenv file in a single pass."""
    return parse_dotenv_raw_text(read_safe_text(path, max_bytes=MAX_DOTENV_BYTES))


def dotenv_lookup(raw_map: dict[str, str], key: str) -> str | None:
    """Decode one key from a pre-parsed raw dotenv mapping."""
    raw_val = raw_map.get(key)
    return None if raw_val is None else parse_dotenv_value(key, raw_val)


def dotenv_value(
    path: Path, key: str, *, raw_map: dict[str, str] | None = None
) -> str | None:
    """Return the last definition of KEY in path, or None when absent."""
    table = parse_dotenv_raw(path) if raw_map is None else raw_map
    return dotenv_lookup(table, key)


def format_dotenv_assignment(key: str, value: str) -> str:
    """Format a safe single-line dotenv assignment that round-trips cleanly."""
    if not value:
        return f"{key}="
    needs_quotes = any(ch.isspace() or ch in ("#", "'", '"', "$", "\\") for ch in value)
    if needs_quotes:
        if "'" not in value:
            return f"{key}='{value}'"
        if any(ch in value for ch in ('"', "$", "\\")):
            raise ValueError(
                f"{key}: value cannot combine a single quote with "
                "double quotes, '$', or '\\'"
            )
        return f'{key}="{value}"'
    return f"{key}={value}"


def update_dotenv_atomically(
    env_path: Path,
    *,
    updates: dict[str, str] | None = None,
    removals: set[str] | None = None,
    managed: dict[str, str] | None = None,
) -> None:
    """Apply key updates, key removals, and/or managed block in one atomic replace."""
    upd = updates or {}
    rem = removals or set()
    mng = managed or {}

    for key, value in (*upd.items(), *mng.items()):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f"invalid dotenv key: {key!r}")
        if any(ch in value for ch in ("\n", "\r", "\0")):
            raise ValueError(f"invalid dotenv value for {key}")

    env_path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    directory = open_dir_fd(env_path.parent)
    try:
        try:
            existing_fd = os.open(
                env_path.name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=directory,
            )
        except FileNotFoundError:
            existing_text = ""
        else:
            with os.fdopen(existing_fd, "rb") as handle:
                check_private_owner(os.fstat(handle.fileno()), regular=True)
                raw_bytes = handle.read(MAX_DOTENV_BYTES + 1)
                if len(raw_bytes) > MAX_DOTENV_BYTES:
                    raise ValueError(f"{env_path} exceeds {MAX_DOTENV_BYTES} bytes")
                existing_text = raw_bytes.decode("utf-8")

        managed_keys = set(mng)
        out_lines: list[str] = []
        seen_updates: set[str] = set()
        for raw_line in existing_text.splitlines():
            stripped = raw_line.strip()
            match = DOTENV_ASSIGNMENT.fullmatch(stripped)
            if mng and stripped in ENV_BANNER:
                continue
            if match:
                key = match.group(1)
                if key in managed_keys or key in rem:
                    continue
                if key in upd:
                    if key not in seen_updates:
                        out_lines.append(format_dotenv_assignment(key, upd[key]))
                        seen_updates.add(key)
                    continue
            out_lines.append(raw_line)

        for key, value in upd.items():
            if key not in seen_updates and key not in managed_keys:
                out_lines.append(format_dotenv_assignment(key, value))

        if mng:
            while out_lines and not out_lines[-1].strip():
                out_lines.pop()
            block = [*ENV_BANNER, *(f"{key}={value}" for key, value in mng.items())]
            if out_lines:
                out_lines.extend(["", *block])
            else:
                out_lines.extend(block)

        content = ("\n".join(out_lines) + "\n") if out_lines else ""
        atomic_write_in_dir(
            directory,
            env_path.name,
            content.encode("utf-8"),
            mode=0o600,
            check_existing_owner=True,
        )
    finally:
        os.close(directory)


def write_managed_env(env_path: Path, managed: dict[str, str]) -> None:
    """Replaces the managed block in .env atomically via unified dotenv writer."""
    update_dotenv_atomically(env_path, managed=managed)


def verb_write_env(raw: list[str]) -> int:
    """`write-env FILE KEY=VALUE...`: update the managed .env block."""
    clean = strip_separator(raw)
    if len(clean) < 2:
        raise ValueError("write-env requires a file and assignments")
    managed = dict(item.split("=", 1) for item in clean[1:])
    write_managed_env(Path(clean[0]), managed)
    return 0


def verb_env_value(raw: list[str]) -> int:
    """`env-value FILE KEY`: print the value; 1 when absent, 2 unreadable."""
    file_arg, key_arg = expect_args("env-value", raw, 2)
    value = dotenv_value(Path(file_arg), key_arg)
    if value is None:
        return 1
    print(value)
    return 0
