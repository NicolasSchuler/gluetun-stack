"""Fail-closed loopback HTTP/1.1 client for qBittorrent Web API v2."""

from __future__ import annotations

import base64
import errno
import http.client
import json
import os
import secrets
import stat
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlencode

from gluetun_stack.constants import QBT_PASSWORD_SECRET_NAME
from gluetun_stack.fs_security import check_private_owner, open_dir_fd
from gluetun_stack.text_sanitize import printable

TORRENT_WEBUI_PORT = 8080
TORRENT_MAX_MAGNET_BYTES = 16 * 1024
TORRENT_MAX_FILE_BYTES = 20 * 1024 * 1024
TORRENT_MAX_SUBFOLDER_BYTES = 240
TORRENT_MAX_STDIN_BYTES = 64 * 1024
TORRENT_MAX_STDIN_ITEMS = 50
TORRENT_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
TORRENT_REQUEST_TIMEOUT_SECONDS = 10.0
TORRENT_MIN_HASH_PREFIX = 4

TORRENT_ISSUE_STATES = frozenset({"error", "missingFiles"})
TORRENT_COMPLETED_STATES = frozenset(
    {"uploading", "stalledUP", "forcedUP", "queuedUP", "pausedUP", "stoppedUP"}
)

ALLOWED_QBT_PREF_KEYS = frozenset(
    {
        "dl_limit",
        "up_limit",
        "alt_dl_limit",
        "alt_up_limit",
        "scheduler_enabled",
        "schedule_from_hour",
        "schedule_from_min",
        "schedule_to_hour",
        "schedule_to_min",
        "scheduler_days",
        "max_ratio_enabled",
        "max_ratio",
        "max_seeding_time_enabled",
        "max_seeding_time",
        "max_inactive_seeding_time_enabled",
        "max_inactive_seeding_time",
        "max_ratio_act",
        "share_limits_mode",
        "queueing_enabled",
        "max_active_downloads",
        "max_active_uploads",
        "max_active_torrents",
        "preallocate_all",
    }
)


class QbtClientError(ValueError):
    """Fail-closed error interacting with the loopback qBittorrent Web API."""


def validate_magnet_uri(raw: str) -> tuple[str, str]:
    """Validate a magnet URI and return (normalized_uri, info_hash)."""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ValueError("magnet URI must not contain control characters or newlines")
    trimmed = raw.strip(" \t")
    if not trimmed:
        raise ValueError("magnet URI must not be empty")
    if len(trimmed.encode("utf-8")) > TORRENT_MAX_MAGNET_BYTES:
        raise ValueError("magnet URI exceeds the 16 KiB safety limit")
    if not trimmed.lower().startswith("magnet:?"):
        raise ValueError("not a valid magnet URI (must start with magnet:?)")

    query_part = trimmed[len("magnet:?") :]
    info_hash: str | None = None
    for pair in query_part.split("&"):
        if "=" not in pair:
            continue
        key, raw_val = pair.split("=", 1)
        if key.lower() != "xt":
            continue
        decoded = unquote(raw_val).lower()
        if decoded.startswith("urn:btih:"):
            candidate = decoded[len("urn:btih:") :]
            if len(candidate) == 40 and all(
                ch in "0123456789abcdef" for ch in candidate
            ):
                info_hash = candidate
                break
            if len(candidate) == 32:
                with suppress(ValueError):
                    raw_bytes = base64.b32decode(candidate.upper(), casefold=True)
                    if len(raw_bytes) == 20:
                        info_hash = raw_bytes.hex()
                        break
        elif decoded.startswith("urn:btmh:1220"):
            candidate = decoded[len("urn:btmh:1220") :]
            if len(candidate) == 64 and all(
                ch in "0123456789abcdef" for ch in candidate
            ):
                info_hash = candidate
                break

    if info_hash is None:
        raise ValueError("magnet URI is missing a valid BitTorrent infohash")
    return trimmed, info_hash


def validate_torrent_subfolder(raw: str) -> str:
    """Validate a relative subfolder under /downloads matching TorrentInputParser."""
    trimmed = raw.strip()
    if not trimmed:
        return ""
    if len(trimmed.encode("utf-8")) > TORRENT_MAX_SUBFOLDER_BYTES:
        raise ValueError("subfolder must be 240 bytes or shorter")
    if trimmed.startswith("/") or "\\" in trimmed:
        raise ValueError("subfolder must be a relative path under /downloads")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in trimmed):
        raise ValueError("subfolder must not contain control characters")
    segments = trimmed.split("/")
    for seg in segments:
        if not seg or seg in (".", ".."):
            raise ValueError(
                "subfolder must not contain '.', '..', or empty path segments"
            )
    return "/".join(segments)


def torrent_is_private(payload: bytes) -> bool | None:
    """Return True if bencoded info.private == 1, False if not, None if unparsed."""
    max_depth = 32
    max_nodes = 100_000
    nodes = 0
    length = len(payload)

    def _decode(pos: int, depth: int) -> tuple[Any, int]:
        nonlocal nodes
        if depth > max_depth or pos >= length:
            raise ValueError("bencode limit")
        nodes += 1
        if nodes > max_nodes:
            raise ValueError("bencode limit")
        ch = payload[pos : pos + 1]
        if ch == b"i":
            end = payload.find(b"e", pos + 1)
            if end == -1:
                raise ValueError("bad int")
            return int(payload[pos + 1 : end]), end + 1
        if ch == b"l":
            pos += 1
            items: list[Any] = []
            while pos < length and payload[pos : pos + 1] != b"e":
                val, pos = _decode(pos, depth + 1)
                items.append(val)
            if pos >= length:
                raise ValueError("unterminated list")
            return items, pos + 1
        if ch == b"d":
            pos += 1
            mapping: dict[bytes, Any] = {}
            while pos < length and payload[pos : pos + 1] != b"e":
                key, pos = _decode(pos, depth + 1)
                if not isinstance(key, bytes):
                    raise TypeError("non-bytes dict key")
                val, pos = _decode(pos, depth + 1)
                mapping[key] = val
            if pos >= length:
                raise ValueError("unterminated dict")
            return mapping, pos + 1
        if ch.isdigit():
            colon = payload.find(b":", pos)
            if colon == -1:
                raise ValueError("bad bytes")
            size = int(payload[pos:colon])
            start = colon + 1
            end = start + size
            if size < 0 or end > length:
                raise ValueError("truncated bytes")
            return payload[start:end], end
        raise ValueError("unexpected token")

    try:
        top, _ = _decode(0, 0)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(top, dict):
        return None
    info = top.get(b"info")
    if not isinstance(info, dict):
        return None
    raw_priv = info.get(b"private")
    return type(raw_priv) is int and raw_priv == 1


def read_torrent_file_safe(path: Path) -> tuple[str, bytes]:
    """Read a regular non-symlink .torrent file within safety bounds."""
    if not path.name or path.name in (".", ".."):
        raise ValueError("expected a regular .torrent file path")
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(
                f"symbolic links are not accepted for .torrent files: {path}"
            ) from None
        raise ValueError(f"could not read .torrent file {path}: {exc}") from None

    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f".torrent path must be a regular file: {path}")
        if info.st_size > TORRENT_MAX_FILE_BYTES:
            raise ValueError(f".torrent file exceeds 20 MiB safety limit: {path}")
        data = handle.read(TORRENT_MAX_FILE_BYTES + 1)
        if len(data) > TORRENT_MAX_FILE_BYTES:
            raise ValueError(f".torrent file exceeds 20 MiB safety limit: {path}")

    if not data.startswith(b"d") or b"4:info" not in data:
        raise ValueError(f"invalid .torrent file (missing bencoded info dict): {path}")
    return path.name, data


def read_qbt_password_secret(state_dir: Path) -> str:
    """Read mode-0600 secrets/qbt_webui_password safely via openat."""
    secrets_dir = state_dir / "secrets"
    try:
        dir_fd = open_dir_fd(secrets_dir)
    except FileNotFoundError:
        raise ValueError(
            "qBittorrent Web UI password secret is not saved at "
            "secrets/qbt_webui_password; run 'gluetun-stack qbt-password' "
            "or sign in via Gluetun Stack.app first"
        ) from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError("secrets directory must not be a symbolic link") from None
        raise ValueError(f"could not open secrets directory: {exc}") from None

    try:
        try:
            fd = os.open(
                QBT_PASSWORD_SECRET_NAME,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=dir_fd,
            )
        except FileNotFoundError:
            raise ValueError(
                "qBittorrent Web UI password secret is not saved at "
                "secrets/qbt_webui_password; run 'gluetun-stack qbt-password' "
                "or sign in via Gluetun Stack.app first"
            ) from None
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError(
                    "secrets/qbt_webui_password must not be a symbolic link"
                ) from None
            raise ValueError(
                f"could not read secrets/qbt_webui_password: {exc}"
            ) from None

        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            check_private_owner(info, regular=True)
            if stat.S_IMODE(info.st_mode) != 0o600:
                raise ValueError("secrets/qbt_webui_password must have mode 0600")
            raw = handle.read(4097)
            if len(raw) > 4096:
                raise ValueError("secrets/qbt_webui_password is unexpectedly large")
    finally:
        os.close(dir_fd)

    try:
        password = raw.decode("utf-8").rstrip("\r\n")
    except UnicodeDecodeError as exc:
        raise ValueError("secrets/qbt_webui_password is not valid UTF-8") from exc
    if not password or any(ch in password for ch in ("\0", "\n", "\r")):
        raise ValueError(
            "secrets/qbt_webui_password is empty or contains invalid characters"
        )
    return password


class QbtLoopbackClient:
    """Keep-alive stdlib HTTP client pinned to 127.0.0.1 without proxies/redirects."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = TORRENT_WEBUI_PORT,
        timeout: float = TORRENT_REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        if host != "127.0.0.1":
            raise QbtClientError(
                "refusing to connect to a non-loopback qBittorrent Web UI address"
            )
        if not (1 <= port <= 65535):
            raise QbtClientError(f"invalid qBittorrent Web UI port: {port}")
        self.host = host
        self.port = port
        self.timeout = timeout
        self.origin = f"http://{host}:{port}"
        self.referer = f"{self.origin}/"
        self._session_cookie: str | None = None
        self._uses_v5: bool | None = None
        self._conn: http.client.HTTPConnection | None = None

    def logout(self) -> None:
        """End this session. qBittorrent keeps only 15 and drops the oldest, so a
        script that leaves its sessions behind would sign out the app.
        """
        if self._session_cookie is not None:
            with suppress(QbtClientError):
                self._request("POST", "/api/v2/auth/logout", body=b"")
            self._session_cookie = None

    def close(self) -> None:
        """Log out and close the connection."""
        self.logout()
        self._disconnect()

    def _disconnect(self) -> None:
        if self._conn is not None:
            with suppress(OSError):
                self._conn.close()
            self._conn = None

    def __enter__(self) -> QbtLoopbackClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _get_connection(self) -> http.client.HTTPConnection:
        if self._conn is None:
            self._conn = http.client.HTTPConnection(
                self.host, self.port, timeout=self.timeout
            )
        return self._conn

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        content_type: str | None = None,
        max_bytes: int = TORRENT_MAX_RESPONSE_BYTES,
    ) -> tuple[int, dict[str, list[str]], bytes]:
        headers: dict[str, str] = {
            "Host": f"{self.host}:{self.port}",
            "Origin": self.origin,
            "Referer": self.referer,
            "Connection": "keep-alive",
        }
        if content_type:
            headers["Content-Type"] = content_type
        if self._session_cookie:
            headers["Cookie"] = self._session_cookie

        reused = self._conn is not None
        for attempt in range(2):
            conn = self._get_connection()
            try:
                conn.request(method, path, body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read(max_bytes + 1)
                header_map: dict[str, list[str]] = {}
                for key, value in resp.getheaders():
                    header_map.setdefault(key.lower(), []).append(value)
                conn_hdr = " ".join(header_map.get("connection", [])).lower()
                if resp.will_close or "close" in conn_hdr:
                    self._disconnect()
            except (
                http.client.RemoteDisconnected,
                http.client.BadStatusLine,
                BrokenPipeError,
                ConnectionResetError,
            ) as exc:
                self._disconnect()
                if attempt == 0 and reused and method == "GET":
                    reused = False
                    continue
                raise QbtClientError(
                    f"could not reach qBittorrent on 127.0.0.1:{self.port}: {exc}"
                ) from None
            except (OSError, http.client.HTTPException) as exc:
                self._disconnect()
                raise QbtClientError(
                    f"could not reach qBittorrent on 127.0.0.1:{self.port}: {exc}"
                ) from None
            else:
                if len(raw) > max_bytes:
                    self._disconnect()
                    raise QbtClientError("qBittorrent response exceeded safety limit")
                return resp.status, header_map, raw
        raise QbtClientError(f"could not reach qBittorrent on 127.0.0.1:{self.port}")

    def _ensure_authorized(self, status: int) -> None:
        if status in (401, 403):
            self._session_cookie = None
            raise QbtClientError(
                "qBittorrent rejected authentication (HTTP "
                f"{status}); verify secrets/qbt_webui_password with "
                "'gluetun-stack qbt-password'"
            )

    def _post_form(self, path: str, fields: list[tuple[str, str]]) -> bytes:
        encoded = urlencode(fields).encode("utf-8")
        status, _, raw = self._request(
            "POST",
            path,
            body=encoded,
            content_type="application/x-www-form-urlencoded; charset=utf-8",
        )
        self._ensure_authorized(status)
        if not (200 <= status < 300):
            text = raw.decode("utf-8", errors="replace").strip()
            raise QbtClientError(
                f"qBittorrent error ({status}): {printable(text)}"
            )
        return raw

    def login(self, password: str, *, username: str = "admin") -> None:
        """Authenticate once; never retry a failed login to avoid IP bans."""
        self._session_cookie = None
        self._uses_v5 = None
        encoded = urlencode([("username", username), ("password", password)]).encode(
            "utf-8"
        )
        status, headers, raw = self._request(
            "POST",
            "/api/v2/auth/login",
            body=encoded,
            content_type="application/x-www-form-urlencoded; charset=utf-8",
        )
        text = raw.decode("utf-8", errors="replace").strip()
        if status == 401:
            raise QbtClientError(
                "invalid qBittorrent password for user admin "
                "(update with 'gluetun-stack qbt-password')"
            )
        if status == 403:
            if "banned" in text.lower():
                raise QbtClientError(
                    "qBittorrent temporarily blocked login attempts (IP banned)"
                )
            raise QbtClientError(
                "invalid qBittorrent password for user admin "
                "(update with 'gluetun-stack qbt-password')"
            )
        if status == 204:
            pass
        elif status == 200:
            if text != "Ok.":
                raise QbtClientError(
                    "invalid qBittorrent password for user admin "
                    "(update with 'gluetun-stack qbt-password')"
                )
        else:
            raise QbtClientError(
                f"qBittorrent login failed ({status}): {printable(text)}"
            )
        for cookie_hdr in headers.get("set-cookie", []):
            first_part = cookie_hdr.split(";", 1)[0].strip()
            cookie_name, sep, _ = first_part.partition("=")
            if sep and (cookie_name == "SID" or cookie_name.startswith("QBT_SID_")):
                self._session_cookie = first_part
                break

    @staticmethod
    def is_webapi_v5(version_str: str) -> bool:
        parts = version_str.strip().split(".")
        if len(parts) < 2 or not (
            parts[0].isascii()
            and parts[0].isdigit()
            and parts[1].isascii()
            and parts[1].isdigit()
        ):
            return False
        major, minor = int(parts[0]), int(parts[1])
        if major != 2:
            return major > 2
        return minor >= 11

    def uses_v5(self) -> bool:
        if self._uses_v5 is not None:
            return self._uses_v5
        status, _, raw = self._request("GET", "/api/v2/app/webapiVersion")
        self._ensure_authorized(status)
        if status != 200:
            text = raw.decode("utf-8", errors="replace").strip()
            raise QbtClientError(
                f"qBittorrent webapiVersion error ({status}): {printable(text)}"
            )
        self._uses_v5 = self.is_webapi_v5(raw.decode("utf-8", errors="replace"))
        return self._uses_v5

    def fetch_torrents(self) -> list[dict[str, Any]]:
        """Fetch only torrents/info without paying an unused transfer/info RTT."""
        tor_status, _, tor_raw = self._request(
            "GET", "/api/v2/torrents/info?sort=added_on&reverse=true"
        )
        self._ensure_authorized(tor_status)
        if tor_status != 200:
            raise QbtClientError(f"qBittorrent torrents/info error ({tor_status})")
        try:
            torrents = json.loads(tor_raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise QbtClientError(f"unexpected JSON from qBittorrent: {exc}") from exc
        if not isinstance(torrents, list):
            raise QbtClientError("unexpected response shape from qBittorrent")
        return torrents

    def external_ipv4(self) -> str:
        """Return the public IPv4 address that peers reported, or an empty string."""
        status, _, raw = self._request("GET", "/api/v2/sync/maindata?rid=0")
        self._ensure_authorized(status)
        if status != 200:
            raise QbtClientError(f"qBittorrent sync/maindata error ({status})")
        parsed = json.loads(raw.decode("utf-8"))
        state = parsed.get("server_state") if isinstance(parsed, dict) else None
        if not isinstance(state, dict):
            return ""
        return str(state.get("last_external_address_v4") or "")

    def fetch_snapshot(self) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        info_status, _, info_raw = self._request("GET", "/api/v2/transfer/info")
        self._ensure_authorized(info_status)
        if info_status != 200:
            raise QbtClientError(f"qBittorrent transfer/info error ({info_status})")
        try:
            transfer = json.loads(info_raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise QbtClientError(f"unexpected JSON from qBittorrent: {exc}") from exc
        if not isinstance(transfer, dict):
            raise QbtClientError("unexpected response shape from qBittorrent")
        return transfer, self.fetch_torrents()

    def _build_multipart(
        self,
        fields: list[tuple[str, str]],
        file_part: tuple[str, str, bytes] | None = None,
    ) -> tuple[str, bytes]:
        boundary = f"GluetunStackCLI-{secrets.token_hex(12)}"
        chunks: list[bytes] = []
        for name, value in fields:
            chunks.append(f"--{boundary}\r\n".encode("ascii"))
            chunks.append(
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
            )
            chunks.append(f"{value}\r\n".encode())
        if file_part is not None:
            field_name, filename, payload = file_part
            safe_name = (
                filename.replace('"', "_").replace("\r", "").replace("\n", "")
            )
            chunks.append(f"--{boundary}\r\n".encode("ascii"))
            chunks.append(
                (
                    f'Content-Disposition: form-data; name="{field_name}"; '
                    f'filename="{safe_name}"\r\n'
                    "Content-Type: application/x-bittorrent\r\n\r\n"
                ).encode()
            )
            chunks.append(payload)
            chunks.append(b"\r\n")
        chunks.append(f"--{boundary}--\r\n".encode("ascii"))
        return f"multipart/form-data; boundary={boundary}", b"".join(chunks)

    def add_magnet(
        self,
        uri: str,
        *,
        save_path: str = "/downloads",
        paused: bool = False,
        category: str = "",
        tags: Sequence[str] = (),
    ) -> None:
        is_v5 = self.uses_v5()
        fields = [
            ("savepath", save_path),
            ("stopped" if is_v5 else "paused", "true" if paused else "false"),
        ]
        if is_v5:
            fields.append(("paused", "true" if paused else "false"))
        # qBittorrent creates a category or tag that does not exist yet.
        if category:
            fields.append(("category", category))
        if tags:
            fields.append(("tags", ",".join(tags)))
        fields.append(("urls", uri))
        ctype, body = self._build_multipart(fields)
        status, _, raw = self._request(
            "POST", "/api/v2/torrents/add", body=body, content_type=ctype
        )
        self._ensure_authorized(status)
        text = raw.decode("utf-8", errors="replace").strip()
        if not (200 <= status < 300) or "fails" in text.lower():
            raise QbtClientError(
                f"qBittorrent rejected magnet ({status}): {printable(text)}"
            )

    def add_torrent_file(
        self,
        filename: str,
        payload: bytes,
        *,
        save_path: str = "/downloads",
        paused: bool = False,
        category: str = "",
        tags: Sequence[str] = (),
    ) -> None:
        is_v5 = self.uses_v5()
        fields = [
            ("savepath", save_path),
            ("stopped" if is_v5 else "paused", "true" if paused else "false"),
        ]
        if is_v5:
            fields.append(("paused", "true" if paused else "false"))
        # qBittorrent creates a category or tag that does not exist yet.
        if category:
            fields.append(("category", category))
        if tags:
            fields.append(("tags", ",".join(tags)))
        ctype, body = self._build_multipart(
            fields, file_part=("torrents", filename, payload)
        )
        status, _, raw = self._request(
            "POST", "/api/v2/torrents/add", body=body, content_type=ctype
        )
        self._ensure_authorized(status)
        text = raw.decode("utf-8", errors="replace").strip()
        if not (200 <= status < 300) or "fails" in text.lower():
            raise QbtClientError(
                f"qBittorrent rejected .torrent ({status}): {printable(text)}"
            )

    def pause(self, hashes: Sequence[str]) -> None:
        if not hashes:
            return
        path = "/api/v2/torrents/stop" if self.uses_v5() else "/api/v2/torrents/pause"
        self._post_form(path, [("hashes", "|".join(h.lower() for h in hashes))])

    def resume(self, hashes: Sequence[str]) -> None:
        if not hashes:
            return
        path = "/api/v2/torrents/start" if self.uses_v5() else "/api/v2/torrents/resume"
        self._post_form(path, [("hashes", "|".join(h.lower() for h in hashes))])

    def remove(self, hashes: Sequence[str], *, delete_files: bool = False) -> None:
        if not hashes:
            return
        self._post_form(
            "/api/v2/torrents/delete",
            [
                ("hashes", "|".join(h.lower() for h in hashes)),
                ("deleteFiles", "true" if delete_files else "false"),
            ],
        )

    def fetch_preferences(self) -> dict[str, Any]:
        status, _, raw = self._request("GET", "/api/v2/app/preferences")
        self._ensure_authorized(status)
        if status != 200:
            raise QbtClientError(f"qBittorrent app/preferences error ({status})")
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise QbtClientError(f"unexpected preferences JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise QbtClientError("unexpected preferences response shape")
        return parsed

    def set_preferences(self, patch: dict[str, Any]) -> None:
        if not patch:
            return
        disallowed = sorted(set(patch) - ALLOWED_QBT_PREF_KEYS)
        if disallowed:
            raise QbtClientError(
                f"refusing to modify protected qBittorrent preference(s): "
                f"{', '.join(disallowed)}"
            )
        payload = json.dumps(patch, separators=(",", ":"), sort_keys=True)
        self._post_form("/api/v2/app/setPreferences", [("json", payload)])

    def speed_limits_mode(self) -> bool:
        status, _, raw = self._request("GET", "/api/v2/transfer/speedLimitsMode")
        self._ensure_authorized(status)
        if status != 200:
            raise QbtClientError(
                f"qBittorrent speedLimitsMode error ({status})"
            )
        return raw.decode("utf-8", errors="replace").strip() == "1"

    def toggle_speed_limits_mode(self) -> None:
        self._post_form("/api/v2/transfer/toggleSpeedLimitsMode", [])

    def set_torrent_limits(
        self,
        hashes: Sequence[str],
        *,
        dl_bytes: int | None = None,
        ul_bytes: int | None = None,
    ) -> None:
        if not hashes:
            return
        joined = "|".join(h.lower() for h in hashes)
        if dl_bytes is not None:
            self._post_form(
                "/api/v2/torrents/setDownloadLimit",
                [("hashes", joined), ("limit", str(max(dl_bytes, 0)))],
            )
        if ul_bytes is not None:
            self._post_form(
                "/api/v2/torrents/setUploadLimit",
                [("hashes", joined), ("limit", str(max(ul_bytes, 0)))],
            )

    def set_share_limits(
        self,
        hashes: Sequence[str],
        *,
        ratio_limit: float,
        seeding_time_limit: int,
        inactive_seeding_time_limit: int,
        share_limit_action: str = "Default",
        share_limits_mode: str = "Default",
    ) -> None:
        """Send all 6 params so both qBittorrent v4/v5.0-5.1 and v5.2+ accept it."""
        if not hashes:
            return
        formatted_ratio = (
            str(int(ratio_limit)) if ratio_limit < 0 else f"{ratio_limit:.2f}"
        )
        self._post_form(
            "/api/v2/torrents/setShareLimits",
            [
                ("hashes", "|".join(h.lower() for h in hashes)),
                ("ratioLimit", formatted_ratio),
                ("seedingTimeLimit", str(int(seeding_time_limit))),
                ("inactiveSeedingTimeLimit", str(int(inactive_seeding_time_limit))),
                ("shareLimitAction", share_limit_action),
                ("shareLimitsMode", share_limits_mode),
            ],
        )

    def reannounce(self, hashes: Sequence[str]) -> None:
        if not hashes:
            return
        self._post_form(
            "/api/v2/torrents/reannounce",
            [("hashes", "|".join(h.lower() for h in hashes))],
        )

    def set_category(self, hashes: Sequence[str], category: str) -> None:
        """Move torrents into a category, or out of any when it is empty."""
        if not hashes:
            return
        if category:
            encoded = urlencode([("category", category), ("savePath", "")])
            status, _, _ = self._request(
                "POST",
                "/api/v2/torrents/createCategory",
                body=encoded.encode("utf-8"),
                content_type="application/x-www-form-urlencoded; charset=utf-8",
            )
            self._ensure_authorized(status)
            # 409 says that it already exists. Any other problem shows up below.
        self._post_form(
            "/api/v2/torrents/setCategory",
            [("hashes", "|".join(h.lower() for h in hashes)), ("category", category)],
        )

    def change_tags(
        self, hashes: Sequence[str], *, add: Sequence[str], remove: Sequence[str]
    ) -> None:
        """Remove some tags from torrents, then add others."""
        for verb, tags in (("removeTags", remove), ("addTags", add)):
            if hashes and tags:
                self._post_form(
                    f"/api/v2/torrents/{verb}",
                    [
                        ("hashes", "|".join(h.lower() for h in hashes)),
                        ("tags", ",".join(tags)),
                    ],
                )

    def recheck(self, hashes: Sequence[str]) -> None:
        if not hashes:
            return
        self._post_form(
            "/api/v2/torrents/recheck",
            [("hashes", "|".join(h.lower() for h in hashes))],
        )

    def export_torrent(self, torrent_hash: str) -> bytes:
        clean_hash = torrent_hash.strip().lower()
        status, _, raw = self._request(
            "GET",
            f"/api/v2/torrents/export?hash={clean_hash}",
            max_bytes=TORRENT_MAX_FILE_BYTES,
        )
        self._ensure_authorized(status)
        if status == 409:
            raise QbtClientError(
                "metadata is not available yet for this torrent; "
                "wait until metadata finishes downloading"
            )
        if status != 200:
            text = raw.decode("utf-8", errors="replace").strip()
            raise QbtClientError(
                f"qBittorrent export error ({status}): {printable(text)}"
            )
        if not raw or len(raw) > TORRENT_MAX_FILE_BYTES:
            raise QbtClientError(
                "exported .torrent payload is empty or exceeds 20 MiB limit"
            )
        return raw
