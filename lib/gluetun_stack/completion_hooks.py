"""Safe host-side torrent completion hooks and notification channels.

Runs strictly on the macOS host outside containers using host-owned `.env`
settings and mode-600 `secrets/completion_webhook_url`. qBittorrent's
container-side AutoRun remains disabled and enforced by `QBT_SETTINGS`.
"""

from __future__ import annotations

import binascii
import concurrent.futures
import datetime as _dt
import fcntl
import json
import os
import plistlib
import re
import selectors
import signal
import stat
import subprocess
import time
import urllib.parse
from contextlib import suppress
from pathlib import Path
from typing import Any

from gluetun_stack.constants import WEBHOOK_SECRET_FILENAME
from gluetun_stack.dotenv import (
    dotenv_lookup,
    parse_dotenv_raw,
)
from gluetun_stack.fs_security import (
    atomic_write_in_dir,
    check_private_owner,
    ensure_owned_subdir,
    fchmod_if_needed,
    open_dir_fd,
    write_secret_atomically,
)
from gluetun_stack.monitor_state import ensure_private_monitor_dir
from gluetun_stack.text_sanitize import (
    format_bytes_human as format_human_size,
)

WEBHOOK_FORMATS: tuple[str, ...] = ("generic", "ntfy", "discord", "pushover")
DEFAULT_WEBHOOK_FORMAT = "generic"
DEFAULT_COMPLETION_TIMEOUT = 30
MIN_COMPLETION_TIMEOUT = 1
MAX_COMPLETION_TIMEOUT = 300
MAX_WEBHOOK_URL_BYTES = 2048
MAX_WEBHOOK_RESPONSE_BYTES = 16384
MAX_COMMAND_OUTPUT_BYTES = 16384
MAX_DEDUP_HASHES = 500
MAX_DEDUP_FILE_BYTES = 262144
FINDER_TAG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,31}\Z")
CONTAINER_DOWNLOADS_ROOT = "/downloads"
FINDER_TAGS_XATTR = "com.apple.metadata:_kMDItemUserTags"

_STRIPPED_ENV_PREFIXES = ("STACK_", "COMPOSE_", "DOCKER_", "CONTAINER_", "PODMAN_")
_STRIPPED_ENV_KEYS = frozenset(
    {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    }
)


def sanitize_single_line(value: str, *, max_len: int = 256) -> str:
    """Strip ASCII control characters and collapse whitespace safely."""
    cleaned = "".join(
        " " if ch in ("\r", "\n", "\t") else ch
        for ch in value
        if ord(ch) >= 32 and ord(ch) != 127
    ).strip()
    if len(cleaned) > max_len:
        return cleaned[: max_len - 1] + "…"
    return cleaned


def parse_finder_tag(raw: str) -> str:
    """Validated Finder tag (1-32 safe ASCII characters), or empty to disable."""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    if not FINDER_TAG_RE.fullmatch(cleaned):
        raise ValueError(
            "TORRENT_COMPLETE_FINDER_TAG must be 1-32 ASCII letters, digits, "
            "spaces, underscores, dots, or hyphens"
        )
    return cleaned


def parse_webhook_format(raw: str) -> str:
    """Normalised webhook payload format; blank means the default."""
    cleaned = raw.strip().lower()
    if not cleaned:
        return DEFAULT_WEBHOOK_FORMAT
    if cleaned not in WEBHOOK_FORMATS:
        raise ValueError(
            "TORRENT_COMPLETE_WEBHOOK_FORMAT must be one of: "
            + ", ".join(WEBHOOK_FORMATS)
        )
    return cleaned


def parse_completion_timeout(raw: str) -> int:
    """Hook timeout in seconds within the allowed range; blank means the default."""
    cleaned = raw.strip()
    if not cleaned:
        return DEFAULT_COMPLETION_TIMEOUT
    if not cleaned.isascii() or not cleaned.isdigit() or cleaned.startswith("0"):
        raise ValueError(
            f"TORRENT_COMPLETE_TIMEOUT_SECONDS must be an integer from "
            f"{MIN_COMPLETION_TIMEOUT} to {MAX_COMPLETION_TIMEOUT}"
        )
    value = int(cleaned)
    if value < MIN_COMPLETION_TIMEOUT or value > MAX_COMPLETION_TIMEOUT:
        raise ValueError(
            f"TORRENT_COMPLETE_TIMEOUT_SECONDS must be between "
            f"{MIN_COMPLETION_TIMEOUT} and {MAX_COMPLETION_TIMEOUT}"
        )
    return value


def validate_webhook_url(raw: str) -> str:
    """Validate a host completion webhook URL (HTTPS required except loopback)."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("webhook URL must not be empty")
    if len(cleaned.encode("utf-8")) > MAX_WEBHOOK_URL_BYTES:
        raise ValueError(f"webhook URL exceeds {MAX_WEBHOOK_URL_BYTES} bytes")
    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in cleaned):
        raise ValueError(
            "webhook URL must not contain whitespace or control characters"
        )
    try:
        parsed = urllib.parse.urlsplit(cleaned)
        port = parsed.port
    except ValueError:
        raise ValueError("webhook URL is malformed or has an invalid port") from None
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("webhook URL must not include embedded credentials")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("webhook URL port must be between 1 and 65535")
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme not in ("https", "http") or not host:
        raise ValueError("webhook URL must be an https:// URL (or loopback http://)")
    if scheme == "http" and host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(
            "remote completion webhook URLs must use https:// "
            "(http:// is allowed only for loopback 127.0.0.1 / localhost)"
        )
    return cleaned


def webhook_url_secret_path(state_dir: Path) -> Path:
    """Secret file holding the completion webhook URL, kept out of .env."""
    return state_dir / "secrets" / WEBHOOK_SECRET_FILENAME


def inspect_webhook_url_secret(state_dir: Path) -> dict[str, Any]:
    """Return non-secret presence/permission metadata for completion_webhook_url."""
    secret_path = webhook_url_secret_path(state_dir)
    if not secret_path.exists() and not secret_path.is_symlink():
        return {"present": False, "permissions_ok": False}
    try:
        info = secret_path.lstat()
        dir_info = secret_path.parent.lstat()
        ok = (
            not stat.S_ISLNK(info.st_mode)
            and stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600
            and dir_info.st_uid == os.getuid()
            and stat.S_IMODE(dir_info.st_mode) == 0o700
        )
    except OSError:
        return {"present": True, "permissions_ok": False}
    else:
        return {"present": True, "permissions_ok": ok}


def read_webhook_url_secret(state_dir: Path) -> str | None:
    """Safely read and validate secrets/completion_webhook_url (mode 0600)."""
    secrets_dir = state_dir / "secrets"
    if not secrets_dir.exists():
        return None
    secrets_fd = open_dir_fd(secrets_dir)
    try:
        dir_info = os.fstat(secrets_fd)
        if stat.S_IMODE(dir_info.st_mode) != 0o700:
            raise ValueError("secrets/ directory must have mode 0700")
        try:
            fd = os.open(
                WEBHOOK_SECRET_FILENAME,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=secrets_fd,
            )
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            check_private_owner(info, regular=True)
            if stat.S_IMODE(info.st_mode) != 0o600:
                raise ValueError(
                    f"secrets/{WEBHOOK_SECRET_FILENAME} must have mode 0600"
                )
            raw = handle.read(MAX_WEBHOOK_URL_BYTES + 2)
    finally:
        os.close(secrets_fd)
    if len(raw) > MAX_WEBHOOK_URL_BYTES + 1:
        raise ValueError(
            f"secrets/{WEBHOOK_SECRET_FILENAME} exceeds {MAX_WEBHOOK_URL_BYTES} bytes"
        )
    text = raw.decode("utf-8").strip()
    if not text:
        return None
    return validate_webhook_url(text)


def write_webhook_url_secret(state_dir: Path, url: str) -> Path:
    """Atomically write secrets/completion_webhook_url at mode 0600."""
    validated = validate_webhook_url(url)
    state_root = state_dir.resolve(strict=False)
    state_root.mkdir(mode=0o755, parents=True, exist_ok=True)
    state_fd = open_dir_fd(state_root)
    try:
        secrets_fd = ensure_owned_subdir(state_fd, "secrets", 0o700)
    finally:
        os.close(state_fd)
    try:
        write_secret_atomically(secrets_fd, WEBHOOK_SECRET_FILENAME, validated)
    finally:
        os.close(secrets_fd)
    return webhook_url_secret_path(state_root)


def clear_webhook_url_secret(state_dir: Path) -> bool:
    """Remove secrets/completion_webhook_url if present."""
    secrets_dir = state_dir / "secrets"
    if not secrets_dir.exists():
        return False
    secrets_fd = open_dir_fd(secrets_dir)
    try:
        try:
            info = os.lstat(WEBHOOK_SECRET_FILENAME, dir_fd=secrets_fd)
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(
                f"secrets/{WEBHOOK_SECRET_FILENAME} must not be a symbolic link"
            )
        check_private_owner(info, regular=True)
        os.unlink(WEBHOOK_SECRET_FILENAME, dir_fd=secrets_fd)
        return True
    finally:
        os.close(secrets_fd)


def load_hook_config(
    state_dir: Path, *, dotenv_raw: dict[str, str] | None = None
) -> dict[str, Any]:
    """Read host-owned completion hook configuration from .env and secrets/."""
    env_path = state_dir / ".env"
    parsed_raw: dict[str, str]
    if dotenv_raw is not None:
        parsed_raw = dotenv_raw
    elif env_path.is_file():
        parsed_raw = parse_dotenv_raw(env_path)
    else:
        parsed_raw = {}

    def _read(key: str, default: str = "") -> str:
        value = dotenv_lookup(parsed_raw, key)
        return default if value is None else value

    finder_tag = parse_finder_tag(_read("TORRENT_COMPLETE_FINDER_TAG", ""))
    webhook_raw = _read("TORRENT_COMPLETE_WEBHOOK_ENABLED", "0").strip()
    if webhook_raw not in ("", "0", "1"):
        raise ValueError("TORRENT_COMPLETE_WEBHOOK_ENABLED must be 0 or 1")
    webhook_enabled = webhook_raw == "1"
    webhook_format = parse_webhook_format(
        _read("TORRENT_COMPLETE_WEBHOOK_FORMAT", DEFAULT_WEBHOOK_FORMAT)
    )
    via_proxy_raw = _read("TORRENT_COMPLETE_WEBHOOK_VIA_PROXY", "0").strip()
    if via_proxy_raw not in ("", "0", "1"):
        raise ValueError("TORRENT_COMPLETE_WEBHOOK_VIA_PROXY must be 0 or 1")
    webhook_via_proxy = via_proxy_raw == "1"
    command = _read("TORRENT_COMPLETE_COMMAND", "").strip()
    timeout_seconds = parse_completion_timeout(
        _read("TORRENT_COMPLETE_TIMEOUT_SECONDS", str(DEFAULT_COMPLETION_TIMEOUT))
    )
    downloads_path = _read("DOWNLOADS_PATH", "").strip()
    webhook_secret = inspect_webhook_url_secret(state_dir)
    return {
        "finder_tag": finder_tag,
        "webhook_enabled": webhook_enabled,
        "webhook_format": webhook_format,
        "webhook_via_proxy": webhook_via_proxy,
        "webhook_url_configured": bool(
            webhook_secret["present"] and webhook_secret["permissions_ok"]
        ),
        "webhook_url_permissions_ok": bool(webhook_secret["permissions_ok"]),
        "command": command,
        "command_configured": bool(command),
        "timeout_seconds": timeout_seconds,
        "downloads_path": downloads_path,
        "any_enabled": bool(finder_tag or webhook_enabled or command),
    }


def public_hook_summary(
    state_dir: Path, *, dotenv_raw: dict[str, str] | None = None
) -> dict[str, Any]:
    """Return non-secret status summary suitable for `status --json`."""
    try:
        cfg = load_hook_config(state_dir, dotenv_raw=dotenv_raw)
    except ValueError as exc:
        return {
            "any_enabled": False,
            "finder_tag": "",
            "webhook_enabled": False,
            "webhook_format": DEFAULT_WEBHOOK_FORMAT,
            "webhook_via_proxy": False,
            "webhook_url_configured": False,
            "command_configured": False,
            "timeout_seconds": DEFAULT_COMPLETION_TIMEOUT,
            "config_error": str(exc),
        }
    return {
        "any_enabled": cfg["any_enabled"],
        "finder_tag": cfg["finder_tag"],
        "webhook_enabled": cfg["webhook_enabled"],
        "webhook_format": cfg["webhook_format"],
        "webhook_via_proxy": cfg["webhook_via_proxy"],
        "webhook_url_configured": cfg["webhook_url_configured"],
        "command_configured": cfg["command_configured"],
        "timeout_seconds": cfg["timeout_seconds"],
    }


def _is_path_contained(candidate: Path, canonical_root: Path) -> bool:
    root_str = str(canonical_root)
    prefix = root_str if root_str.endswith("/") else root_str + "/"
    probe = candidate
    while True:
        if probe.exists() or probe.is_symlink():
            try:
                resolved = str(probe.resolve(strict=False))
            except OSError:
                return False
            return resolved == root_str or resolved.startswith(prefix)
        parent = probe.parent
        if parent == probe:
            return False
        probe = parent


def _map_container_path(container_path: str, canonical_root: Path) -> Path | None:
    if container_path != CONTAINER_DOWNLOADS_ROOT and not container_path.startswith(
        CONTAINER_DOWNLOADS_ROOT + "/"
    ):
        return None
    if "\x00" in container_path or "\\" in container_path:
        return None
    suffix = (
        ""
        if container_path == CONTAINER_DOWNLOADS_ROOT
        else container_path[len(CONTAINER_DOWNLOADS_ROOT) + 1 :]
    )
    candidate = canonical_root
    if suffix:
        for seg in suffix.split("/"):
            if not seg or seg in (".", ".."):
                return None
            candidate = candidate / seg
    if not _is_path_contained(candidate, canonical_root):
        return None
    return candidate


def resolve_safe_host_download_path(
    *,
    container_content_path: str | None,
    container_save_path: str | None,
    host_downloads_path: str | None,
) -> Path | None:
    """Map a qBittorrent /downloads path strictly inside canonical DOWNLOADS_PATH."""
    if not host_downloads_path:
        return None
    root_candidate = Path(host_downloads_path).expanduser()
    if not root_candidate.is_absolute() or not root_candidate.exists():
        return None
    try:
        canonical_root = root_candidate.resolve(strict=True)
    except OSError:
        return None
    if not canonical_root.is_dir():
        return None

    for raw in (container_content_path, container_save_path):
        if not raw:
            continue
        mapped = _map_container_path(raw, canonical_root)
        if mapped is None:
            continue
        if (
            mapped.exists()
            and not mapped.is_symlink()
            and _is_path_contained(mapped, canonical_root)
        ):
            return mapped.resolve(strict=True)
        incomplete = Path(str(mapped) + ".!qB")
        if (
            incomplete.exists()
            and not incomplete.is_symlink()
            and _is_path_contained(incomplete, canonical_root)
        ):
            return incomplete.resolve(strict=True)
    return None


def _open_monitor_dir_fd(state_dir: Path) -> int:
    state_root = state_dir.resolve(strict=False)
    state_root.mkdir(mode=0o755, parents=True, exist_ok=True)
    return ensure_private_monitor_dir(state_root)


class CompletionDedupStore:
    """Atomic, flocked deduplication store under .monitor/completion-hooks.json."""

    STATE_FILE = "completion-hooks.json"
    LOCK_FILE = "completion-hooks.lock"

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir

    def _read_hashes_locked(self, mon_fd: int) -> list[str]:
        try:
            fd = os.open(
                self.STATE_FILE,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=mon_fd,
            )
        except FileNotFoundError:
            return []
        with os.fdopen(fd, "rb") as handle:
            check_private_owner(os.fstat(handle.fileno()), regular=True)
            raw = handle.read(MAX_DEDUP_FILE_BYTES + 1)
        if len(raw) > MAX_DEDUP_FILE_BYTES:
            return []
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return []
        items = data.get("completed_hashes") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        return [
            str(item).lower()
            for item in items
            if isinstance(item, str) and item.strip()
        ][-MAX_DEDUP_HASHES:]

    def _write_hashes_locked(self, mon_fd: int, hashes: list[str]) -> None:
        payload = (
            json.dumps(
                {"version": 1, "completed_hashes": hashes[-MAX_DEDUP_HASHES:]},
                indent=2,
                sort_keys=True,
            ).encode("utf-8")
            + b"\n"
        )
        atomic_write_in_dir(
            mon_fd,
            self.STATE_FILE,
            payload,
            mode=0o600,
            check_existing_owner=True,
        )

    def claim(self, torrent_hash: str) -> bool:
        """Atomically record torrent_hash if unseen. Returns True if claimed."""
        normalized = torrent_hash.strip().lower()
        mon_fd = _open_monitor_dir_fd(self.state_dir)
        try:
            lock_fd = os.open(
                self.LOCK_FILE,
                os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
                0o600,
                dir_fd=mon_fd,
            )
            try:
                info = os.fstat(lock_fd)
                check_private_owner(info, regular=True)
                fchmod_if_needed(lock_fd, 0o600, info)
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
                try:
                    hashes = self._read_hashes_locked(mon_fd)
                    if normalized in hashes:
                        return False
                    hashes.append(normalized)
                    self._write_hashes_locked(mon_fd, hashes)
                    return True
                finally:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)
        finally:
            os.close(mon_fd)


def apply_finder_tag(
    host_path: Path, tag: str, *, xattr_bin: str = "/usr/bin/xattr"
) -> dict[str, Any]:
    """Apply a macOS Finder tag without invoking a shell."""
    validated_tag = parse_finder_tag(tag)
    if not validated_tag:
        return {"status": "skipped", "reason": "no tag configured"}
    if not host_path.exists() or host_path.is_symlink():
        return {"status": "skipped", "reason": "target path not found"}

    existing_tags: list[str] = []
    read_proc = subprocess.run(  # noqa: S603
        [xattr_bin, "-px", FINDER_TAGS_XATTR, "--", str(host_path)],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if read_proc.returncode == 0 and read_proc.stdout.strip():
        hex_only = "".join(read_proc.stdout.split())
        with suppress(binascii.Error, plistlib.InvalidFileException, ValueError):
            parsed = plistlib.loads(bytes.fromhex(hex_only))
            if isinstance(parsed, list):
                existing_tags = [str(item) for item in parsed if isinstance(item, str)]

    if validated_tag in existing_tags:
        return {"status": "ok", "tag": validated_tag, "unchanged": True}
    existing_tags.append(validated_tag)

    plist_bytes = plistlib.dumps(existing_tags, fmt=plistlib.FMT_BINARY)
    write_proc = subprocess.run(  # noqa: S603
        [xattr_bin, "-wx", FINDER_TAGS_XATTR, plist_bytes.hex(), "--", str(host_path)],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if write_proc.returncode != 0:
        err = sanitize_single_line(write_proc.stderr or "xattr failed", max_len=160)
        return {"status": "error", "error": err}
    return {"status": "ok", "tag": validated_tag}


def _webhook_opener(proxies: dict[str, str]) -> Any:
    """Build an opener that never follows redirects and never honors proxy_bypass."""
    # Imported here because every CLI command loads this module, and the HTTP
    # client is most of its start-up cost.
    import base64
    import urllib.error
    import urllib.parse as _urlparse
    import urllib.request

    class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
        def redirect_request(  # type: ignore[override]
            self, req, fp, code, _msg, headers, _newurl
        ):
            raise urllib.error.HTTPError(
                req.full_url,
                code,
                "redirects are disallowed for completion webhooks",
                headers,
                fp,
            )

    class AlwaysProxyHandler(urllib.request.ProxyHandler):
        """Force configured proxies without consulting NO_PROXY or macOS bypass."""

        def proxy_open(  # type: ignore[override]
            self, req, proxy, _type
        ):
            orig_type = req.type
            parsed = _urlparse.urlsplit(proxy)
            proxy_type = parsed.scheme or orig_type
            host = parsed.hostname or ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            hostport = f"{host}:{parsed.port}" if parsed.port is not None else host
            if parsed.username is not None or parsed.password is not None:
                user_pass = (
                    f"{_urlparse.unquote(parsed.username or '')}:"
                    f"{_urlparse.unquote(parsed.password or '')}"
                )
                creds = base64.b64encode(user_pass.encode("utf-8")).decode("ascii")
                req.add_header("Proxy-authorization", f"Basic {creds}")
            req.set_proxy(hostport, proxy_type)
            if orig_type in (proxy_type, "https"):
                return None
            return self.parent.open(req, timeout=req.timeout)

    proxy_handler = (
        AlwaysProxyHandler(proxies) if proxies else urllib.request.ProxyHandler({})
    )
    return urllib.request.build_opener(proxy_handler, NoRedirectHandler())


def build_webhook_request(
    url: str, fmt: str, event: dict[str, Any]
) -> tuple[str, bytes, dict[str, str]]:
    """Build a redacted webhook payload (never includes trackers, IPs, or paths)."""
    event_type = sanitize_single_line(
        str(event.get("event", "torrent.completed")), max_len=40
    )
    name = sanitize_single_line(str(event.get("name", "")), max_len=256) or "Torrent"
    torrent_hash = sanitize_single_line(str(event.get("hash", "")), max_len=64).lower()
    category = sanitize_single_line(str(event.get("category", "")), max_len=64)
    size_bytes = int(event.get("size_bytes", 0) or 0)
    completed_at = sanitize_single_line(
        str(
            event.get("completed_at")
            or _dt.datetime.now(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        ),
        max_len=40,
    )
    human_size = format_human_size(size_bytes)
    title = (
        "Gluetun Stack Hook Test"
        if event_type == "torrent.test"
        else "Download Complete"
    )
    summary = f"{name} ({human_size})" if size_bytes > 0 else name
    if category:
        summary = f"{summary} [{category}]"

    if fmt == "ntfy":
        return (
            url,
            summary.encode("utf-8"),
            {
                "Content-Type": "text/plain; charset=utf-8",
                "Title": title,
                "Tags": "white_check_mark",
                "User-Agent": "gluetun-stack-hooks/1",
            },
        )
    if fmt == "discord":
        body = json.dumps({"content": f"**{title}:** {summary}"}).encode("utf-8")
        return (
            url,
            body,
            {
                "Content-Type": "application/json",
                "User-Agent": "gluetun-stack-hooks/1",
            },
        )
    if fmt == "pushover":
        parsed = urllib.parse.urlsplit(url)
        query_params = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
        payload: dict[str, Any] = {"title": title, "message": summary}
        for key in ("token", "user", "device", "priority"):
            values = query_params.get(key)
            if values:
                payload[key] = values[0]
        target_url = urllib.parse.urlunsplit(
            (parsed.scheme, parsed.netloc, parsed.path, "", "")
        )
        return (
            target_url,
            json.dumps(payload).encode("utf-8"),
            {
                "Content-Type": "application/json",
                "User-Agent": "gluetun-stack-hooks/1",
            },
        )
    # generic JSON
    payload = {
        "event": event_type,
        "hash": torrent_hash,
        "name": name,
        "category": category,
        "size_bytes": size_bytes,
        "completed_at": completed_at,
    }
    return (
        url,
        json.dumps(payload, sort_keys=True).encode("utf-8"),
        {
            "Content-Type": "application/json",
            "User-Agent": "gluetun-stack-hooks/1",
        },
    )


def resolve_proxy_url_for_webhook(state_dir: Path) -> str | None:
    """Build authenticated loopback HTTP proxy URL when VPN_PROXY_ENABLED=1."""
    from gluetun_stack.compose import resolve_stack_topology
    from gluetun_stack.vpn_proxy import read_proxy_client_credentials

    env_path = state_dir / ".env"
    if not env_path.is_file():
        return None
    try:
        _, proxy_enabled, proxy_port = resolve_stack_topology(env_path, environ={})
    except (OSError, ValueError):
        return None
    if not proxy_enabled:
        return None
    try:
        user, password = read_proxy_client_credentials(state_dir)
    except (OSError, ValueError):
        return None
    enc_user = urllib.parse.quote(user, safe="")
    enc_pass = urllib.parse.quote(password, safe="")
    return f"http://{enc_user}:{enc_pass}@127.0.0.1:{proxy_port}"


def send_webhook_notification(
    url: str,
    fmt: str,
    event: dict[str, Any],
    *,
    timeout: float = 10.0,
    proxy_url: str | None = None,
) -> dict[str, Any]:
    """Send a redacted webhook notification from the host (optionally via vpn-proxy)."""
    validated_fmt = parse_webhook_format(fmt)
    target_url, body, headers = build_webhook_request(
        validate_webhook_url(url), validated_fmt, event
    )
    return post_webhook(
        target_url,
        body,
        headers,
        fmt=validated_fmt,
        timeout=timeout,
        proxy_url=proxy_url,
    )


def post_webhook(
    target_url: str,
    body: bytes,
    headers: dict[str, str],
    *,
    fmt: str,
    timeout: float,
    proxy_url: str | None = None,
) -> dict[str, Any]:
    """Post one prepared request without following redirects, and report the result."""
    import http.client
    from urllib import error as urllib_error
    from urllib import request as urllib_request

    try:
        validated_url = validate_webhook_url(target_url)
    except ValueError as exc:
        return {
            "status": "error",
            "format": fmt,
            "error": sanitize_single_line(str(exc), max_len=160),
        }
    req = urllib_request.Request(  # noqa: S310
        validated_url, data=body, headers=headers, method="POST"
    )
    parsed_target = urllib.parse.urlsplit(validated_url)
    is_loopback = (parsed_target.hostname or "").lower() in (
        "127.0.0.1",
        "localhost",
        "::1",
    )
    proxies = (
        {"http": proxy_url, "https": proxy_url}
        if proxy_url and not is_loopback
        else {}
    )
    opener = _webhook_opener(proxies)
    try:
        with opener.open(req, timeout=timeout) as resp:
            resp.read(MAX_WEBHOOK_RESPONSE_BYTES)
            status_code = getattr(resp, "status", None) or resp.getcode()
            return {
                "status": "ok",
                "format": fmt,
                "http_status": int(status_code),
            }
    except urllib_error.HTTPError as exc:
        with suppress(OSError):
            exc.read(MAX_WEBHOOK_RESPONSE_BYTES)
        with suppress(OSError):
            exc.close()
        return {
            "status": "error",
            "format": fmt,
            "http_status": int(exc.code),
            "error": f"webhook returned HTTP {exc.code}",
        }
    except (
        urllib_error.URLError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
    ) as exc:
        if isinstance(exc, http.client.InvalidURL):
            detail = "invalid webhook URL"
        else:
            reason = getattr(exc, "reason", exc)
            detail = type(exc).__name__ if not str(reason) else str(reason)
        return {
            "status": "error",
            "format": fmt,
            "error": sanitize_single_line(
                f"webhook request failed: {detail}", max_len=160
            ),
        }


def _sanitized_command_env(
    event: dict[str, Any], *, host_path: Path | None, downloads_path: str
) -> dict[str, str]:
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        if key in _STRIPPED_ENV_KEYS or key.startswith(_STRIPPED_ENV_PREFIXES):
            continue
        env[key] = value
    env["GLUETUN_TORRENT_EVENT"] = sanitize_single_line(
        str(event.get("event", "completed")), max_len=40
    )
    env["GLUETUN_TORRENT_HASH"] = sanitize_single_line(
        str(event.get("hash", "")), max_len=64
    ).lower()
    env["GLUETUN_TORRENT_NAME"] = sanitize_single_line(
        str(event.get("name", "")), max_len=256
    )
    env["GLUETUN_TORRENT_CATEGORY"] = sanitize_single_line(
        str(event.get("category", "")), max_len=64
    )
    env["GLUETUN_TORRENT_SIZE_BYTES"] = str(int(event.get("size_bytes", 0) or 0))
    env["GLUETUN_TORRENT_HOST_PATH"] = str(host_path) if host_path is not None else ""
    env["GLUETUN_TORRENT_DOWNLOADS_PATH"] = downloads_path
    return env


def _drain_pipes_bounded(
    proc: subprocess.Popen[bytes],
    *,
    timeout: float,
    max_bytes: int,
) -> tuple[bytes, bytes, bool]:
    """Read stdout/stderr up to max_bytes each while draining excess without OOM."""
    out_buf = bytearray()
    err_buf = bytearray()
    streams: dict[int, bytearray] = {}
    selector = selectors.DefaultSelector()
    if proc.stdout is not None:
        os.set_blocking(proc.stdout.fileno(), False)
        selector.register(proc.stdout, selectors.EVENT_READ)
        streams[proc.stdout.fileno()] = out_buf
    if proc.stderr is not None:
        os.set_blocking(proc.stderr.fileno(), False)
        selector.register(proc.stderr, selectors.EVENT_READ)
        streams[proc.stderr.fileno()] = err_buf

    deadline = time.monotonic() + timeout
    timed_out = False
    try:
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            events = selector.select(timeout=remaining)
            if not events:
                timed_out = True
                break
            for key, _ in events:
                fd = key.fileobj.fileno()  # type: ignore[union-attr]
                try:
                    chunk = os.read(fd, 8192)
                except BlockingIOError:
                    continue
                except OSError:
                    chunk = b""
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                buf = streams[fd]
                if len(buf) < max_bytes:
                    buf.extend(chunk[: max_bytes - len(buf)])
        if not timed_out:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                timed_out = True
    finally:
        selector.close()
        if proc.stdout is not None:
            with suppress(OSError):
                proc.stdout.close()
        if proc.stderr is not None:
            with suppress(OSError):
                proc.stderr.close()
    return bytes(out_buf), bytes(err_buf), timed_out


def run_completion_command(
    command: str,
    event: dict[str, Any],
    *,
    host_path: Path | None,
    downloads_path: str,
    timeout: int = DEFAULT_COMPLETION_TIMEOUT,
) -> dict[str, Any]:
    """Execute host-owned TORRENT_COMPLETE_COMMAND with env-only metadata."""
    cmd = command.strip()
    if not cmd:
        return {"status": "skipped", "reason": "no command configured"}
    env = _sanitized_command_env(
        event, host_path=host_path, downloads_path=downloads_path
    )
    proc = subprocess.Popen(  # noqa: S603
        ["/bin/sh", "-c", cmd],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        close_fds=True,
        start_new_session=True,
    )
    stdout_bytes, stderr_bytes, timed_out = _drain_pipes_bounded(
        proc, timeout=float(timeout), max_bytes=MAX_COMMAND_OUTPUT_BYTES
    )
    if timed_out:
        with suppress(ProcessLookupError, OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        with suppress(Exception):
            proc.wait(timeout=2)
        return {
            "status": "timeout",
            "timeout_seconds": timeout,
            "error": f"command exceeded {timeout}s timeout",
        }

    out = stdout_bytes.decode("utf-8", errors="replace").strip()
    err = stderr_bytes.decode("utf-8", errors="replace").strip()
    result: dict[str, Any] = {
        "status": "ok" if proc.returncode == 0 else "error",
        "exit_code": int(proc.returncode),
    }
    if out:
        result["stdout"] = out
    if err:
        result["stderr"] = err
    return result


def dispatch_completion(
    state_dir: Path,
    event: dict[str, Any],
    *,
    force: bool = False,
    dry_run: bool = False,
    xattr_bin: str = "/usr/bin/xattr",
    hook_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run all configured host-side completion channels for one torrent event."""
    cfg = load_hook_config(state_dir) if hook_config is None else hook_config
    torrent_hash = sanitize_single_line(str(event.get("hash", "")), max_len=64).lower()
    name = sanitize_single_line(str(event.get("name", "")), max_len=256)
    is_test = str(event.get("event", "")) == "torrent.test"

    if not cfg["any_enabled"]:
        return {
            "dispatched": False,
            "reason": "no completion hooks configured",
            "hash": torrent_hash,
            "name": name,
            "channels": {},
        }

    if not is_test and not force and not dry_run and torrent_hash:
        dedup = CompletionDedupStore(state_dir)
        if not dedup.claim(torrent_hash):
            return {
                "dispatched": False,
                "deduplicated": True,
                "hash": torrent_hash,
                "name": name,
                "channels": {},
            }

    host_path = resolve_safe_host_download_path(
        container_content_path=event.get("content_path"),
        container_save_path=event.get("save_path"),
        host_downloads_path=cfg["downloads_path"],
    )

    channels: dict[str, Any] = {}
    tasks: dict[str, Any] = {}

    if cfg["finder_tag"]:
        if dry_run or is_test:
            channels["finder_tag"] = {
                "status": "dry_run",
                "tag": cfg["finder_tag"],
                "host_path_resolved": host_path is not None,
            }
        elif host_path is None:
            channels["finder_tag"] = {
                "status": "skipped",
                "reason": "host download path outside DOWNLOADS_PATH or missing",
            }
        else:
            tasks["finder_tag"] = lambda: apply_finder_tag(
                host_path, cfg["finder_tag"], xattr_bin=xattr_bin
            )

    if cfg["webhook_enabled"]:
        if dry_run:
            channels["webhook"] = {
                "status": "dry_run",
                "format": cfg["webhook_format"],
                "url_configured": cfg["webhook_url_configured"],
            }
        else:
            def _run_webhook() -> dict[str, Any]:
                try:
                    webhook_url = read_webhook_url_secret(state_dir)
                except ValueError as exc:
                    return {"status": "error", "error": str(exc)}
                if not webhook_url:
                    return {
                        "status": "error",
                        "error": f"secrets/{WEBHOOK_SECRET_FILENAME} is missing",
                    }
                proxy_url: str | None = None
                if cfg.get("webhook_via_proxy"):
                    proxy_url = resolve_proxy_url_for_webhook(state_dir)
                    if proxy_url is None:
                        return {
                            "status": "error",
                            "error": (
                                "TORRENT_COMPLETE_WEBHOOK_VIA_PROXY=1 requires "
                                "VPN_PROXY_ENABLED=1 with valid proxy credentials"
                            ),
                        }
                return send_webhook_notification(
                    webhook_url,
                    cfg["webhook_format"],
                    event,
                    timeout=min(10.0, float(cfg["timeout_seconds"])),
                    proxy_url=proxy_url,
                )

            tasks["webhook"] = _run_webhook

    if cfg["command"]:
        if dry_run:
            channels["command"] = {
                "status": "dry_run",
                "timeout_seconds": cfg["timeout_seconds"],
                "host_path_resolved": host_path is not None,
            }
        else:
            tasks["command"] = lambda: run_completion_command(
                cfg["command"],
                event,
                host_path=host_path,
                downloads_path=cfg["downloads_path"],
                timeout=cfg["timeout_seconds"],
            )

    if len(tasks) == 1:
        key, fn = next(iter(tasks.items()))
        channels[key] = fn()
    elif len(tasks) > 1:
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=len(tasks)
        ) as pool:
            futures = {key: pool.submit(fn) for key, fn in tasks.items()}
            for key, fut in futures.items():
                channels[key] = fut.result()

    ok = all(
        ch.get("status") in ("ok", "skipped", "dry_run") for ch in channels.values()
    )
    return {
        "dispatched": True,
        "ok": ok,
        "deduplicated": False,
        "dry_run": dry_run,
        "hash": torrent_hash,
        "name": name,
        "host_path_resolved": host_path is not None,
        "channels": channels,
    }
