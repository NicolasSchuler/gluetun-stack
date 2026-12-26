"""Layered secret, path, credential, and IP redaction for diagnostics & E2E logs."""

from __future__ import annotations

import ipaddress
import os
import re
import stat
from collections.abc import Collection, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from gluetun_stack.constants import ALL_SECRET_FILES
from gluetun_stack.dotenv import dotenv_lookup, parse_dotenv_raw
from gluetun_stack.fs_security import read_safe_text
from gluetun_stack.text_sanitize import printable

MAX_DIAGNOSTIC_SECRET_BYTES = 4096
MAX_DIAGNOSTIC_LOG_BYTES = 512 * 1024
MAX_QBT_CONFIG_BYTES = 1024 * 1024
DIAGNOSE_DEFAULT_LOG_LINES = 80
DIAGNOSE_MAX_LOG_LINES = 500
DIAGNOSE_VERDICT_MAP: dict[int, str] = {
    0: "pass",
    1: "fail",
    2: "unknown",
    3: "leak_stopped",
    4: "leak_unconfirmed",
    5: "not_ready",
}

_ANSI_ESCAPE_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
)
_USER_PATH_RE = re.compile(r"/(?:private/)?Users/[^/\s\"'`:;,)\]]+")
_HOME_PATH_RE = re.compile(r"/home/[^/\s\"'`:;,)\]]+")
_SSH_USER_RE = re.compile(r"(ssh://)[^@\s/]+@")
# A bare `user@` counts too: tokens are often passed as the user name.
_URL_USERINFO_RE = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]*://)(?!<REDACTED)([^@/\s\"'<>]+)@"
)
_URL_QUERY_RE = re.compile(
    r"(?i)((?:https?|udp|wss?)://[^\s?#\"']+)\?[^\s#\"']+"
)
_MAGNET_QUERY_RE = re.compile(r"(?i)\b(magnet:)\?[^\s\"']+")
# Webhook tokens and tracker passkeys live in the path, not the query.
_URL_RE = re.compile(r"(?i)\b(?:https?|udp|wss?)://[^\s\"'<>]+")
_URL_PATH_TOKEN_RE = re.compile(
    r"(?<=/)(?=[A-Za-z0-9_-]*[0-9])(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{20,}"
)
_VOLUME_PATH_RE = re.compile(r"/Volumes/[^/\s\"'`:;,)\]]+")
_LOCAL_HOSTNAME_RE = re.compile(r"(?i)\b[a-z0-9][a-z0-9-]*\.local\b(?!/)")
_AUTH_HEADER_RE = re.compile(
    r"(?i)(Proxy-Authorization|Authorization)\s*:\s*"
    r"(?:Basic|Bearer|Digest|Token|ApiKey)\s+\S+"
)
_COOKIE_HEADER_RE = re.compile(r"(?i)(Set-Cookie|Cookie)\s*:\s*[^\r\n]+")
_SID_COOKIE_RE = re.compile(r"(?i)\bSID=[A-Za-z0-9._~+/=-]+")
_BYTEARRAY_RE = re.compile(r"@ByteArray\([^)\r\n]*\)")
_SENSITIVE_KV_RE = re.compile(
    r"(?i)\b("
    r"Private\s*Key|Preshared\s*Key|WIREGUARD_PRIVATE_KEY|WIREGUARD_PRESHARED_KEY|"
    r"HTTPPROXY_USER|HTTPPROXY_PASSWORD|Password_PBKDF2|web_ui_password|"
    r"password|passwd|secret|token|api_key"
    r")(\s*[=:]\s*)([^\s,;'\"}\]]+)"
)
# Only quoted values: rewriting `"token": true` would break the JSON around it.
_SENSITIVE_JSON_RE = re.compile(
    r"(?i)([\"'](?:[a-z0-9_]*(?:private_?key|preshared_?key|password|passwd|secret|"
    r"token|api_?key|webhook_url))[\"']\s*:\s*)([\"'])(?!<REDACTED)[^\"'\r\n]+\2"
)
_WG_KEY_LITERAL_RE = re.compile(
    r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{43}=(?![A-Za-z0-9+/=])"
)
_IPV4_CANDIDATE_RE = re.compile(
    r"(?<![0-9.vV])(\d{1,3}(?:\.\d{1,3}){3})(?![0-9.])"
)
_IPV6_CANDIDATE_RE = re.compile(
    r"(?<![0-9A-Fa-f:])([0-9A-Fa-f:]{2,46}(?:%[A-Za-z0-9_.-]+)?)(?![0-9A-Fa-f:])"
)


def strip_control_preserve_newlines(text: str) -> str:
    """Remove ANSI escapes and non-printable control chars while keeping line breaks."""
    cleaned = _ANSI_ESCAPE_RE.sub("", text)
    return "\n".join(printable(line) for line in cleaned.splitlines())


def safe_file_mode_octal(
    path: Path, *, base_dir: Path | None = None
) -> str | None:
    """Return the octal permission string of a non-symlink regular file, or None."""
    if base_dir is not None:
        from gluetun_stack.fs_security import open_parent_directory

        try:
            directory, name = open_parent_directory(path, base_dir=base_dir)
        except (OSError, ValueError):
            return None
        try:
            info = os.lstat(name, dir_fd=directory)
        except OSError:
            return None
        finally:
            os.close(directory)
    else:
        try:
            info = os.lstat(path)
        except OSError:
            return None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return None
    return oct(stat.S_IMODE(info.st_mode))


def collect_local_secret_scrub_values(state_dir: Path) -> set[str]:
    """Read local secret values purely in memory to scrub accidental echoes."""
    values: set[str] = set()
    secrets_dir = state_dir / "secrets"
    for name in ALL_SECRET_FILES:
        path = secrets_dir / name
        with suppress(OSError, ValueError):
            text = read_safe_text(
                path, max_bytes=MAX_DIAGNOSTIC_SECRET_BYTES, base_dir=state_dir
            ).strip()
            if len(text) >= 6:
                values.add(text)
    for conf_name in ("qBittorrent.conf", "qBittorrent_new.conf"):
        conf_path = (
            state_dir / "qbittorrent/config/qBittorrent/config" / conf_name
        )
        with suppress(OSError, ValueError):
            raw = read_safe_text(
                conf_path, max_bytes=MAX_QBT_CONFIG_BYTES, base_dir=state_dir
            )
            for line in raw.splitlines():
                stripped = line.strip()
                if "Password_PBKDF2" in stripped and "=" in stripped:
                    _, val = stripped.split("=", 1)
                    val = val.strip()
                    if len(val) >= 6:
                        values.add(val)
                    if val.startswith("@ByteArray(") and val.endswith(")"):
                        inner = val[len("@ByteArray(") : -1]
                        if len(inner) >= 6:
                            values.add(inner)
                        if ":" in inner:
                            for part in inner.split(":"):
                                if len(part) >= 6:
                                    values.add(part)
    return values


def build_diagnostic_path_replacements(
    code_dir: Path,
    state_dir: Path,
    *,
    dotenv_raw: dict[str, str] | None = None,
) -> list[tuple[str, str]]:
    """Build longest-first (host_path, placeholder) pairs for diagnostic scrubbing."""
    pairs: list[tuple[str, str]] = []
    raw_map = dotenv_raw
    if raw_map is None:
        env_path = state_dir / ".env"
        if env_path.is_file() and not env_path.is_symlink():
            with suppress(OSError, ValueError):
                raw_map = parse_dotenv_raw(env_path)
    if raw_map is not None:
        for env_key, placeholder in (
            ("DOWNLOADS_PATH", "<DOWNLOADS_PATH>"),
            ("TORRENT_WATCH_PATH", "<TORRENT_WATCH_PATH>"),
        ):
            with suppress(ValueError):
                val = dotenv_lookup(raw_map, env_key)
                if val:
                    pairs.append((val, placeholder))
                    with suppress(OSError):
                        pairs.append(
                            (str(Path(val).expanduser().resolve()), placeholder)
                        )
    for path, token in (
        (state_dir, "<STATE_DIR>"),
        (code_dir, "<CODE_DIR>"),
    ):
        pairs.append((str(path), token))
        with suppress(OSError):
            pairs.append((str(path.resolve()), token))
    with suppress(OSError, RuntimeError):
        home = str(Path.home())
        if home and home != "/":
            pairs.append((home, "<HOME>"))
    seen: set[str] = set()
    unique: list[tuple[str, str]] = []
    for raw, token in sorted(pairs, key=lambda item: len(item[0]), reverse=True):
        if raw and raw != "/" and raw not in seen:
            seen.add(raw)
            unique.append((raw, token))
    return unique


def _scrub_ipv4_match(match: re.Match[str]) -> str:
    candidate = match.group(1)
    try:
        addr = ipaddress.IPv4Address(candidate)
    except ValueError:
        return candidate
    if addr.is_loopback or addr.is_unspecified:
        return candidate
    return "<REDACTED_IP>"


def _scrub_ipv6_match(match: re.Match[str]) -> str:
    candidate = match.group(1)
    if ":" not in candidate:
        return candidate
    base = candidate.split("%", 1)[0]
    # `ip:2a01:…` leaves a leading colon and `2a01:…:51820` a trailing port.
    head = ":" if base.startswith(":") and not base.startswith("::") else ""
    body = base[len(head) :]
    for text, tail in ((body, ""), (body.rpartition(":")[0], "<PORT>")):
        try:
            addr = ipaddress.IPv6Address(text)
        except ValueError:
            continue
        if addr.is_loopback or addr.is_unspecified:
            return candidate
        return f"{head}<REDACTED_IP>{':' + tail if tail else ''}"
    return candidate


def _scrub_url_path_tokens(match: re.Match[str]) -> str:
    scheme, sep, rest = match.group(0).partition("://")
    return f"{scheme}{sep}{_URL_PATH_TOKEN_RE.sub('<REDACTED_TOKEN>', rest)}"


def redact_diagnostic_text(
    text: str,
    *,
    redact_ips: bool = True,
    path_replacements: Sequence[tuple[str, str]] = (),
    secret_literals: Collection[str] = (),
) -> str:
    """Apply layered redaction to diagnostic text."""
    result = strip_control_preserve_newlines(text)
    for secret in sorted(secret_literals, key=len, reverse=True):
        if secret and len(secret) >= 6 and secret in result:
            result = result.replace(secret, "<REDACTED_SECRET>")
    for raw_path, placeholder in path_replacements:
        if raw_path and raw_path in result:
            result = result.replace(raw_path, placeholder)
    result = _USER_PATH_RE.sub("<HOME>", result)
    result = _HOME_PATH_RE.sub("<HOME>", result)
    result = _VOLUME_PATH_RE.sub("/Volumes/<VOLUME>", result)
    result = _SSH_USER_RE.sub(r"\1<REDACTED_USER>@", result)
    result = _URL_USERINFO_RE.sub(r"\1<REDACTED_CREDENTIALS>@", result)
    result = _URL_QUERY_RE.sub(r"\1?<REDACTED_QUERY>", result)
    result = _MAGNET_QUERY_RE.sub(r"\1?<REDACTED_QUERY>", result)
    result = _URL_RE.sub(_scrub_url_path_tokens, result)
    result = _LOCAL_HOSTNAME_RE.sub("<HOST>.local", result)
    result = _AUTH_HEADER_RE.sub(r"\1: <REDACTED>", result)
    result = _COOKIE_HEADER_RE.sub(r"\1: <REDACTED>", result)
    result = _SID_COOKIE_RE.sub("SID=<REDACTED>", result)
    result = _BYTEARRAY_RE.sub("@ByteArray(<REDACTED>)", result)
    result = _SENSITIVE_KV_RE.sub(r"\1\2<REDACTED>", result)
    result = _SENSITIVE_JSON_RE.sub(r"\1\2<REDACTED>\2", result)
    result = _WG_KEY_LITERAL_RE.sub("<REDACTED_KEY>", result)
    if redact_ips:
        result = _IPV4_CANDIDATE_RE.sub(_scrub_ipv4_match, result)
        result = _IPV6_CANDIDATE_RE.sub(_scrub_ipv6_match, result)
    return result


def redact_diagnostic_data(
    obj: Any,
    *,
    redact_ips: bool = True,
    path_replacements: Sequence[tuple[str, str]] = (),
    secret_literals: Collection[str] = (),
) -> Any:
    """Recursively redact every string value in a JSON-compatible structure."""
    if isinstance(obj, str):
        return redact_diagnostic_text(
            obj,
            redact_ips=redact_ips,
            path_replacements=path_replacements,
            secret_literals=secret_literals,
        )
    if isinstance(obj, dict):
        return {
            k: redact_diagnostic_data(
                v,
                redact_ips=redact_ips,
                path_replacements=path_replacements,
                secret_literals=secret_literals,
            )
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [
            redact_diagnostic_data(
                item,
                redact_ips=redact_ips,
                path_replacements=path_replacements,
                secret_literals=secret_literals,
            )
            for item in obj
        ]
    return obj
