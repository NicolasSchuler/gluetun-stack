"""Hardened HTTP/HTTPS CONNECT proxy guard for gluetun-stack.

Runs in an isolated, read-only container outside Gluetun's network namespace.
Authenticates clients with constant-time credential verification, rejects any
non-public target host or IP literal (blocking loopback, RFC1918, link-local,
single-label container names, and local suffixes before they can reach
Gluetun's namespace), and forwards only allowed requests to Gluetun's internal
unpublished HTTP proxy using separate upstream credentials.
"""

from __future__ import annotations

import base64
import contextlib
import hmac
import ipaddress
import json
import os
import re
import selectors
import signal
import socket
import socketserver
import struct
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

MAX_HEADER_BYTES = 65536
MAX_HEADERS = 100
MAX_UPSTREAM_HEADER_BYTES = 16384
HEADER_TIMEOUT_SECONDS = 15.0
UPSTREAM_CONNECT_TIMEOUT_SECONDS = 15.0
RELAY_IDLE_TIMEOUT_SECONDS = 300.0
RELAY_CHUNK_BYTES = 65536
RELAY_WRITE_BUFFER_LIMIT = 262144
TELEMETRY_BATCH_BYTES = 262144
TELEMETRY_BATCH_SECONDS = 0.5
MAX_ACTIVE_CONNECTIONS = 128
# Connections that have not signed in yet. The rest of the slots stay free for
# signed-in clients, however many idle sockets something on this Mac opens.
MAX_PENDING_CONNECTIONS = 32
LISTEN_BACKLOG = 128

ALLOWED_HTTP_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"}
)

BLOCKED_SUFFIXES = (
    "localhost", "local", "localdomain", "internal", "arpa",
    "lan", "intranet", "corp", "home", "podman",
)

HOP_BY_HOP_HEADERS = frozenset({
    "connection", "proxy-connection", "keep-alive", "proxy-authenticate",
    "proxy-authorization", "te", "trailers", "upgrade",
    "x-forwarded-for", "forwarded", "via",
})

DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
TLD_LABEL_RE = re.compile(r"^(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})\Z")
NUMERIC_IPV4_LABEL_RE = re.compile(r"^(?:0[xX][0-9A-Fa-f]+|[0-9]+)\Z")

NON_PUBLIC_IPV4_NETS = tuple(
    ipaddress.IPv4Network(cidr)
    for cidr in (
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
        "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
        "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24",
        "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
    )
)

IPV6_GLOBAL_UNICAST = ipaddress.IPv6Network("2000::/3")
NON_PUBLIC_IPV6_NETS = (
    ipaddress.IPv6Network("2001:db8::/32"),
    ipaddress.IPv6Network("2001::/32"),
    ipaddress.IPv6Network("2002::/16"),
)


class ProxyTargetError(ValueError):
    """Raised when a requested proxy target is malformed or forbidden."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _is_public_unicast_ipv4(address: ipaddress.IPv4Address) -> bool:
    if (
        address.is_loopback
        or address.is_unspecified
        or address.is_link_local
        or address.is_multicast
        or address.is_private
        or address.is_reserved
    ):
        return False
    return not any(address in network for network in NON_PUBLIC_IPV4_NETS)


def _is_public_unicast_ipv6(address: ipaddress.IPv6Address) -> bool:
    if (
        address.scope_id is not None
        or address.is_loopback
        or address.is_unspecified
        or address.is_link_local
        or address.is_site_local
        or address.is_multicast
        or address.is_private
        or address.is_reserved
        or address.ipv4_mapped is not None
        or address.sixtofour is not None
        or address.teredo is not None
    ):
        return False
    if address not in IPV6_GLOBAL_UNICAST:
        return False
    return not any(address in network for network in NON_PUBLIC_IPV6_NETS)


def _parse_port(raw_port: str | int) -> int:
    if isinstance(raw_port, int) and not isinstance(raw_port, bool):
        if 1 <= raw_port <= 65535:
            return raw_port
        raise ProxyTargetError(400, "invalid port")
    if (
        not isinstance(raw_port, str)
        or not raw_port
        or not raw_port.isascii()
        or not raw_port.isdigit()
        or (len(raw_port) > 1 and raw_port.startswith("0"))
    ):
        raise ProxyTargetError(400, "invalid port")
    port = int(raw_port)
    if not 1 <= port <= 65535:
        raise ProxyTargetError(400, "invalid port")
    return port


def validate_proxy_target(raw_host: str, raw_port: str | int) -> tuple[str, int]:
    """Validate and canonicalize a proxy target, returning (host_for_wire, port).

    Raises ProxyTargetError(400, ...) for malformed syntax and
    ProxyTargetError(403, ...) for loopback, private, link-local, single-label,
    or local-domain targets.
    """
    port = _parse_port(raw_port)
    if not raw_host or not raw_host.isascii():
        raise ProxyTargetError(400, "invalid host")
    if any(
        ord(ch) <= 32 or ord(ch) >= 127 or ch in "@/?#%\\"
        for ch in raw_host
    ):
        raise ProxyTargetError(400, "invalid host")

    # Bracketed IPv6 literal
    if raw_host.startswith("[") or raw_host.endswith("]"):
        if not (raw_host.startswith("[") and raw_host.endswith("]")):
            raise ProxyTargetError(400, "malformed bracketed host")
        inner = raw_host[1:-1]
        try:
            v6 = ipaddress.IPv6Address(inner)
        except ipaddress.AddressValueError as exc:
            raise ProxyTargetError(400, "invalid IPv6 address") from exc
        if not _is_public_unicast_ipv6(v6):
            raise ProxyTargetError(403, "non-public IPv6 target is forbidden")
        return f"[{v6.compressed}]", port

    # Bare IPv6 literal (possible from urlsplit.hostname)
    if ":" in raw_host:
        try:
            v6 = ipaddress.IPv6Address(raw_host)
        except ipaddress.AddressValueError as exc:
            raise ProxyTargetError(400, "invalid IPv6 address") from exc
        if not _is_public_unicast_ipv6(v6):
            raise ProxyTargetError(403, "non-public IPv6 target is forbidden")
        return f"[{v6.compressed}]", port

    # Standard IPv4 literal
    try:
        v4 = ipaddress.IPv4Address(raw_host)
    except ipaddress.AddressValueError:
        v4 = None
    if v4 is not None:
        if not _is_public_unicast_ipv4(v4):
            raise ProxyTargetError(403, "non-public IPv4 target is forbidden")
        return str(v4), port

    # Non-canonical numeric/octal/hex/short IPv4 encodings (e.g. 0177.0.0.1,
    # 0x7f000001, 2130706433, 127.1) must be forbidden explicitly.
    stripped = raw_host[:-1] if raw_host.endswith(".") else raw_host
    if not stripped or ".." in stripped:
        raise ProxyTargetError(400, "invalid hostname")
    labels = stripped.lower().split(".")
    if all(NUMERIC_IPV4_LABEL_RE.fullmatch(label) for label in labels):
        raise ProxyTargetError(403, "non-canonical numeric IP target is forbidden")

    if len(stripped) > 253:
        raise ProxyTargetError(400, "hostname too long")
    for label in labels:
        if not DNS_LABEL_RE.fullmatch(label):
            raise ProxyTargetError(400, "invalid hostname label")

    if len(labels) < 2:
        raise ProxyTargetError(403, "single-label hostname is forbidden")
    if labels[-1] in BLOCKED_SUFFIXES:
        raise ProxyTargetError(403, "local or reserved domain is forbidden")
    if not TLD_LABEL_RE.fullmatch(labels[-1]):
        raise ProxyTargetError(403, "non-public or invalid TLD is forbidden")

    return ".".join(labels), port


def parse_host_port_authority(
    authority: str, *, default_port: int | None
) -> tuple[str, int]:
    """Parse authority `host:port` (or `host` when default_port is set)."""
    if not authority or not authority.isascii():
        raise ProxyTargetError(400, "missing authority")
    if any(ord(ch) <= 32 or ord(ch) >= 127 or ch in "@/?#\\" for ch in authority):
        raise ProxyTargetError(400, "invalid authority")
    if authority.startswith("["):
        end = authority.find("]")
        if end < 0:
            raise ProxyTargetError(400, "malformed IPv6 authority")
        host_part = authority[: end + 1]
        rest = authority[end + 1 :]
        if not rest:
            if default_port is None:
                raise ProxyTargetError(400, "missing port")
            return validate_proxy_target(host_part, default_port)
        if not rest.startswith(":"):
            raise ProxyTargetError(400, "malformed IPv6 port")
        return validate_proxy_target(host_part, rest[1:])
    if authority.count(":") > 1:
        raise ProxyTargetError(400, "unbracketed IPv6 authority")
    if ":" in authority:
        host_part, _, port_part = authority.partition(":")
        return validate_proxy_target(host_part, port_part)
    if default_port is None:
        raise ProxyTargetError(400, "missing port")
    return validate_proxy_target(authority, default_port)


def _verify_host_header(
    headers: list[tuple[str, str]],
    expected_host: str,
    expected_port: int,
    *,
    default_port: int,
) -> None:
    host_headers = [v for k, v in headers if k.lower() == "host"]
    if len(host_headers) > 1:
        raise ProxyTargetError(400, "multiple Host headers")
    if not host_headers:
        return
    try:
        hdr_host, hdr_port = parse_host_port_authority(
            host_headers[0], default_port=default_port
        )
    except ProxyTargetError as exc:
        raise ProxyTargetError(400, "Host header mismatch") from exc
    if hdr_host != expected_host or hdr_port != expected_port:
        raise ProxyTargetError(400, "Host header mismatch")


def _read_secret_file(path_str: str, label: str, *, forbid_colon: bool = False) -> str:
    path = Path(path_str)
    raw = path.read_bytes()
    if len(raw) > 4096:
        raise ValueError(f"{label} exceeds maximum secret size")
    value = raw.decode("utf-8").rstrip("\r\n")
    if not value:
        raise ValueError(f"{label} must not be empty")
    if any(ch in value for ch in ("\r", "\n", "\x00")):
        raise ValueError(f"{label} contains forbidden control characters")
    if forbid_colon and ":" in value:
        raise ValueError(f"{label} must not contain ':'")
    return value


def _make_basic_auth_header(username: str, password: str) -> str:
    token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    return f"Basic {token}"


def _recv_before(sock: socket.socket, count: int, deadline: float) -> bytes:
    """recv() that shares one deadline across calls.

    A plain socket timeout restarts on every byte, so a client trickling one byte
    at a time could hold a connection slot forever without authenticating.
    """
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("header deadline exceeded")
    sock.settimeout(remaining)
    return sock.recv(count)


def _read_header_block(
    sock: socket.socket,
    *,
    max_bytes: int,
    timeout: float,
    on_first_byte: Callable[[], None] | None = None,
) -> tuple[bytes, bytes]:
    """Read until CRLFCRLF; return (header_bytes_without_terminator, leftover).

    `timeout` bounds the whole block; the socket is left with that timeout set.
    """
    deadline = time.monotonic() + timeout
    buf = bytearray()
    saw_bytes = False
    while True:
        marker = buf.find(b"\r\n\r\n")
        if marker != -1:
            sock.settimeout(timeout)
            return bytes(buf[:marker]), bytes(buf[marker + 4 :])
        if len(buf) >= max_bytes:
            raise ProxyTargetError(431, "request headers too large")
        chunk = _recv_before(sock, min(4096, max_bytes - len(buf)), deadline)
        if not chunk:
            if not buf:
                return b"", b""
            raise ProxyTargetError(400, "incomplete HTTP headers")
        if not saw_bytes:
            saw_bytes = True
            if on_first_byte is not None:
                on_first_byte()
        buf.extend(chunk)


def _parse_headers(
    lines: list[bytes],
) -> list[tuple[str, str]]:
    if len(lines) > MAX_HEADERS:
        raise ProxyTargetError(431, "too many headers")
    parsed: list[tuple[str, str]] = []
    for raw_line in lines:
        if not raw_line:
            continue
        if raw_line[:1] in (b" ", b"\t"):
            raise ProxyTargetError(400, "obsolete header folding is forbidden")
        colon = raw_line.find(b":")
        if colon <= 0:
            raise ProxyTargetError(400, "malformed header")
        try:
            name = raw_line[:colon].decode("ascii")
            value = raw_line[colon + 1 :].decode("latin-1").strip()
        except UnicodeDecodeError as exc:
            raise ProxyTargetError(400, "invalid header encoding") from exc
        if any(ord(ch) <= 32 or ord(ch) >= 127 for ch in name):
            raise ProxyTargetError(400, "invalid header name")
        if "\r" in value or "\n" in value or "\x00" in value:
            raise ProxyTargetError(400, "invalid header value")
        parsed.append((name, value))
    return parsed


def _send_error(
    sock: socket.socket,
    status: int,
    reason: str,
    *,
    extra_headers: tuple[tuple[str, str], ...] = (),
) -> None:
    body = f"{status} {reason}\n".encode("ascii")
    lines = [
        f"HTTP/1.1 {status} {reason}",
        "Content-Type: text/plain; charset=utf-8",
        f"Content-Length: {len(body)}",
        "Connection: close",
    ]
    for name, value in extra_headers:
        lines.append(f"{name}: {value}")
    payload = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body
    with contextlib.suppress(OSError):
        sock.sendall(payload)


DEFAULT_STATS_FILE = "/tmp/proxy-stats.json"  # noqa: S108 (container tmpfs)
STATS_FLUSH_INTERVAL_SECONDS = 1.0


class ProxyTelemetry:
    """Thread-safe aggregate zero-URL traffic counters.

    Never records destination hostnames, IP addresses, URLs, or credentials.
    """

    def __init__(
        self,
        *,
        stats_path: Path | None = None,
        socks5_enabled: bool = False,
    ) -> None:
        self._lock = threading.Lock()
        self._stats_path = stats_path
        self._socks5_enabled = socks5_enabled
        self._started_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._started_monotonic = time.monotonic()
        self._active_http = 0
        self._active_socks5 = 0
        self._total_http = 0
        self._total_socks5 = 0
        self._bytes_sent = 0
        self._bytes_received = 0
        self._ssrf_blocked = 0
        self._auth_failures = 0
        self._upstream_errors = 0
        self._dirty = True
        self._stop_event = threading.Event()
        self._flusher: threading.Thread | None = None

    def start_flusher(self) -> None:
        if self._stats_path is None:
            return
        self.flush(force=True)
        self._flusher = threading.Thread(
            target=self._flush_loop, name="proxy-stats-flusher", daemon=True
        )
        self._flusher.start()

    def stop_flusher(self) -> None:
        self._stop_event.set()
        if self._flusher is not None:
            self._flusher.join(timeout=2.0)
        self.flush(force=True)

    def _flush_loop(self) -> None:
        while not self._stop_event.wait(STATS_FLUSH_INTERVAL_SECONDS):
            self.flush(force=False)

    def connection_opened(self, protocol: str) -> None:
        with self._lock:
            if protocol == "socks5":
                self._active_socks5 += 1
                self._total_socks5 += 1
            else:
                self._active_http += 1
                self._total_http += 1
            self._dirty = True

    def connection_closed(self, protocol: str) -> None:
        with self._lock:
            if protocol == "socks5":
                self._active_socks5 = max(0, self._active_socks5 - 1)
            else:
                self._active_http = max(0, self._active_http - 1)
            self._dirty = True

    def record_bytes(self, sent: int, received: int) -> None:
        if sent <= 0 and received <= 0:
            return
        with self._lock:
            if sent > 0:
                self._bytes_sent += sent
            if received > 0:
                self._bytes_received += received
            self._dirty = True

    def record_ssrf_blocked(self) -> None:
        with self._lock:
            self._ssrf_blocked += 1
            self._dirty = True

    def record_auth_failure(self) -> None:
        with self._lock:
            self._auth_failures += 1
            self._dirty = True

    def record_upstream_error(self) -> None:
        with self._lock:
            self._upstream_errors += 1
            self._dirty = True

    def _build_payload_locked(self) -> dict[str, object]:
        uptime = max(0, int(time.monotonic() - self._started_monotonic))
        return {
            "schema_version": 1,
            "started_at": self._started_at,
            "uptime_seconds": uptime,
            "active_connections": self._active_http + self._active_socks5,
            "active_http_connections": self._active_http,
            "active_socks5_connections": self._active_socks5,
            "total_connections": self._total_http + self._total_socks5,
            "total_http_connections": self._total_http,
            "total_socks5_connections": self._total_socks5,
            "bytes_sent": self._bytes_sent,
            "bytes_received": self._bytes_received,
            "ssrf_blocked": self._ssrf_blocked,
            "auth_failures": self._auth_failures,
            "upstream_errors": self._upstream_errors,
            "socks5_enabled": self._socks5_enabled,
        }

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return self._build_payload_locked()

    def flush(self, *, force: bool = False) -> None:
        if self._stats_path is None:
            return
        with self._lock:
            if not force and not self._dirty:
                return
            self._dirty = False
            payload = self._build_payload_locked()
        data = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
        tmp_path = self._stats_path.with_name(f".{self._stats_path.name}.tmp")
        with contextlib.suppress(OSError):
            fd = os.open(
                tmp_path,
                os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW,
                0o644,
            )
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
            tmp_path.replace(self._stats_path)


def _on_link_networks(route_table: str) -> list[ipaddress.IPv4Network]:
    """On-link IPv4 networks on interfaces without a default gateway route.

    Excludes any interface carrying a 0.0.0.0/0 default route (such as the
    internet-routed `default` bridge used to publish the loopback host port)
    so upstream pinning can never select the VM gateway or a peer on `default`.
    """
    default_ifaces: set[str] = set()
    on_link_entries: list[tuple[str, ipaddress.IPv4Network]] = []
    for line in route_table.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 8:
            continue
        iface = fields[0]
        try:
            flags = int(fields[3], 16)
            if not (flags & 1):  # RTF_UP
                continue
            destination, gateway, mask = (
                socket.ntohl(int(fields[at], 16)) for at in (1, 2, 7)
            )
            if destination == 0 and mask == 0:
                default_ifaces.add(iface)
            elif gateway == 0 and mask != 0:
                net = ipaddress.IPv4Network(
                    f"{ipaddress.IPv4Address(destination)}/{ipaddress.IPv4Address(mask)}",
                    strict=False,
                )
                on_link_entries.append((iface, net))
        except ValueError:
            continue
    return [net for iface, net in on_link_entries if iface not in default_ifaces]


def _local_bindable_ipv4(address: ipaddress.IPv4Address) -> bool:
    """Return True only when this container's own network namespace owns address."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.bind((str(address), 0))
        except OSError:
            return False
        return True


class _UpstreamConnector:
    """Pin Gluetun once to a unique private address on a non-default internal net."""

    def __init__(
        self,
        host: str,
        port: int,
        *,
        route_table: Path = Path("/proc/net/route"),
        exclude_self_host: str = "",
        local_bind_check: Callable[
            [ipaddress.IPv4Address], bool
        ] = _local_bindable_ipv4,
    ) -> None:
        self._host = host
        self._port = port
        self._route_table = route_table
        self._exclude_self_host = exclude_self_host.strip()
        self._local_bind_check = local_bind_check
        self._lock = threading.Lock()
        self._address: str | None = None
        with contextlib.suppress(ValueError):
            self._address = str(ipaddress.IPv4Address(host))

    def pin(self) -> str:
        """Return the pinned address, resolving it only if none is pinned yet."""
        with self._lock:
            if self._address is None:
                self._address = self._resolve()
            return self._address

    def _excluded_networks(
        self, networks: list[ipaddress.IPv4Network]
    ) -> set[ipaddress.IPv4Network]:
        if not self._exclude_self_host:
            return set()
        infos = socket.getaddrinfo(
            self._exclude_self_host, None, socket.AF_INET, socket.SOCK_STREAM
        )
        excluded = {
            net
            for info in infos
            if self._local_bind_check(addr := ipaddress.IPv4Address(info[4][0]))
            for net in networks
            if addr in net
        }
        if not excluded:
            raise OSError("could not identify excluded client network")
        return excluded

    def _resolve(self) -> str:
        infos = socket.getaddrinfo(
            self._host, self._port, socket.AF_INET, socket.SOCK_STREAM
        )
        networks = _on_link_networks(self._route_table.read_text(encoding="ascii"))
        excluded = self._excluded_networks(networks)
        allowed = [net for net in networks if net not in excluded]
        candidates = {
            str(addr)
            for info in infos
            if (addr := ipaddress.IPv4Address(info[4][0])).is_private
            and not addr.is_loopback
            and not addr.is_link_local
            and any(addr in net for net in allowed)
        }
        if len(candidates) > 1:
            raise OSError("upstream resolved ambiguously to multiple on-link addresses")
        if len(candidates) == 1:
            return next(iter(candidates))
        raise OSError("upstream does not resolve to a directly attached network")

    def connect(
        self, timeout: float = UPSTREAM_CONNECT_TIMEOUT_SECONDS
    ) -> socket.socket:
        """Open a connection to the pinned address, or raise OSError."""
        address = self.pin()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.settimeout(timeout)
            _enable_tcp_nodelay(sock)
            sock.connect((address, self._port))
        except BaseException:
            sock.close()
            raise
        return sock


def _enable_tcp_nodelay(sock: socket.socket) -> None:
    with contextlib.suppress(OSError):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


def _relay_bidirectional(
    client_sock: socket.socket,
    upstream_sock: socket.socket,
    initial_to_upstream: bytes,
    initial_to_client: bytes,
    *,
    idle_timeout: float = RELAY_IDLE_TIMEOUT_SECONDS,
    on_bytes: Callable[[int, int], None] | None = None,
) -> None:
    pending_sent = 0
    pending_recv = 0
    last_flush = time.monotonic()

    def _flush_bytes(*, force: bool = False) -> None:
        nonlocal pending_sent, pending_recv, last_flush
        if on_bytes is None or (pending_sent == 0 and pending_recv == 0):
            return
        now = time.monotonic()
        if (
            force
            or (pending_sent + pending_recv) >= TELEMETRY_BATCH_BYTES
            or (now - last_flush) >= TELEMETRY_BATCH_SECONDS
        ):
            on_bytes(pending_sent, pending_recv)
            pending_sent = 0
            pending_recv = 0
            last_flush = now

    client_sock.setblocking(False)
    upstream_sock.setblocking(False)
    selector = selectors.DefaultSelector()
    peers = {client_sock: upstream_sock, upstream_sock: client_sock}
    out_bufs = {
        upstream_sock: bytearray(initial_to_upstream),
        client_sock: bytearray(initial_to_client),
    }
    read_eof = {client_sock: False, upstream_sock: False}
    write_shutdown = {client_sock: False, upstream_sock: False}
    registered: dict[socket.socket, int] = {}

    def _update_interest(sock: socket.socket) -> None:
        peer = peers[sock]
        events = 0
        if not read_eof[sock] and len(out_bufs[peer]) < RELAY_WRITE_BUFFER_LIMIT:
            events |= selectors.EVENT_READ
        if out_bufs[sock]:
            events |= selectors.EVENT_WRITE
        prev = registered.get(sock, 0)
        if events == prev:
            return
        if prev == 0 and events != 0:
            selector.register(sock, events)
        elif prev != 0 and events == 0:
            selector.unregister(sock)
        else:
            selector.modify(sock, events)
        registered[sock] = events

    def _drain_write(dst: socket.socket) -> bool:
        nonlocal pending_sent, pending_recv
        buf = out_bufs[dst]
        while buf:
            try:
                sent = dst.send(memoryview(buf)[:RELAY_CHUNK_BYTES])
            except BlockingIOError:
                break
            except OSError:
                return False
            if sent == 0:
                return False
            del buf[:sent]
            if dst is upstream_sock:
                pending_sent += sent
            else:
                pending_recv += sent
        if not buf and read_eof[peers[dst]] and not write_shutdown[dst]:
            write_shutdown[dst] = True
            with contextlib.suppress(OSError):
                dst.shutdown(socket.SHUT_WR)
        return True

    try:
        if out_bufs[upstream_sock] and not _drain_write(upstream_sock):
            return
        if out_bufs[client_sock] and not _drain_write(client_sock):
            return
        while True:
            _update_interest(client_sock)
            _update_interest(upstream_sock)
            if not registered.get(client_sock, 0) and not registered.get(
                upstream_sock, 0
            ):
                break
            events = selector.select(timeout=idle_timeout)
            if not events:
                break
            for key, mask in events:
                sock: socket.socket = key.fileobj  # type: ignore[assignment]
                peer = peers[sock]
                if mask & selectors.EVENT_WRITE and not _drain_write(sock):
                    return
                if mask & selectors.EVENT_READ:
                    try:
                        data = sock.recv(RELAY_CHUNK_BYTES)
                    except BlockingIOError:
                        data = None
                    except OSError:
                        data = b""
                    if data is None:
                        continue
                    if not data:
                        read_eof[sock] = True
                        if not out_bufs[peer] and not write_shutdown[peer]:
                            write_shutdown[peer] = True
                            with contextlib.suppress(OSError):
                                peer.shutdown(socket.SHUT_WR)
                    else:
                        out_bufs[peer].extend(data)
                        if not _drain_write(peer):
                            return
            _flush_bytes(force=False)
    finally:
        _flush_bytes(force=True)
        selector.close()


class _PendingConnections:
    """Connections that have not signed in yet, oldest first and bounded.

    When full, a new connection replaces the oldest one instead of being refused.
    Real clients sign in within milliseconds, so the oldest entry is the one that
    is only holding its place.
    """

    def __init__(self, limit: int = MAX_PENDING_CONNECTIONS) -> None:
        self._limit = limit
        self._lock = threading.Lock()
        self._waiting: dict[int, socket.socket] = {}

    def add(self, connection: socket.socket) -> None:
        with self._lock:
            while len(self._waiting) >= self._limit:
                oldest = self._waiting.pop(next(iter(self._waiting)))
                # Its handler sees end-of-stream and closes the socket itself.
                with contextlib.suppress(OSError):
                    oldest.shutdown(socket.SHUT_RDWR)
            self._waiting[id(connection)] = connection

    def discard(self, connection: socket.socket) -> None:
        with self._lock:
            if self._waiting.get(id(connection)) is connection:
                del self._waiting[id(connection)]


class _SlotLimitedThreadingTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = LISTEN_BACKLOG
    connection_slots: threading.BoundedSemaphore
    pending_connections: _PendingConnections
    upstream_connector: _UpstreamConnector

    def _reject_over_capacity(self, request: socket.socket) -> None:
        pass

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self.connection_slots.acquire(blocking=False):
            self._reject_over_capacity(request)
            self.shutdown_request(request)
            return
        self.pending_connections.add(request)
        try:
            thread = threading.Thread(
                target=self._run_slot_request,
                args=(request, client_address),
                daemon=self.daemon_threads,
            )
            thread.start()
        except Exception:
            self.pending_connections.discard(request)
            self.connection_slots.release()
            self.shutdown_request(request)
            raise

    def _run_slot_request(self, request: Any, client_address: Any) -> None:
        try:
            if isinstance(request, socket.socket):
                _enable_tcp_nodelay(request)
            self.process_request_thread(request, client_address)
        finally:
            self.pending_connections.discard(request)
            self.connection_slots.release()


class ProxyGuardServer(_SlotLimitedThreadingTCPServer):
    """HTTP/HTTPS CONNECT proxy server enforcing auth and SSRF destination filtering."""

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        client_auth_header: str,
        upstream_auth_header: str,
        upstream_host: str,
        upstream_port: int,
        max_connections: int = MAX_ACTIVE_CONNECTIONS,
        connection_slots: threading.BoundedSemaphore | None = None,
        pending_connections: _PendingConnections | None = None,
        telemetry: ProxyTelemetry | None = None,
        upstream_connector: _UpstreamConnector | None = None,
    ) -> None:
        self.client_auth_header = client_auth_header
        self.upstream_auth_header = upstream_auth_header
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        self.upstream_connector = (
            upstream_connector
            if upstream_connector is not None
            else _UpstreamConnector(upstream_host, upstream_port)
        )
        self.connection_slots = (
            connection_slots
            if connection_slots is not None
            else threading.BoundedSemaphore(max_connections)
        )
        self.pending_connections = pending_connections or _PendingConnections()
        self.telemetry = (
            telemetry if telemetry is not None else ProxyTelemetry()
        )
        super().__init__(server_address, ProxyGuardHandler)

    def _reject_over_capacity(self, request: socket.socket) -> None:
        with contextlib.suppress(OSError):
            request.settimeout(1.0)
        _send_error(request, 503, "Service Unavailable")


class ProxyGuardHandler(socketserver.BaseRequestHandler):
    """Per-connection HTTP/CONNECT request handler backed by non-blocking relay."""

    server: ProxyGuardServer  # type: ignore[assignment]

    def handle(self) -> None:
        counted = False

        def mark_opened() -> None:
            nonlocal counted
            if not counted:
                counted = True
                self.server.telemetry.connection_opened("http")

        try:
            self._handle_connection(mark_opened)
        except ProxyTargetError as exc:
            if exc.status == 403:
                self.server.telemetry.record_ssrf_blocked()
            reason = {
                400: "Bad Request",
                403: "Forbidden",
                431: "Request Header Fields Too Large",
            }.get(exc.status, "Bad Request")
            _send_error(self.request, exc.status, reason)
        except TimeoutError:
            _send_error(self.request, 408, "Request Timeout")
        except OSError:
            pass
        finally:
            if counted:
                self.server.telemetry.connection_closed("http")

    def _connect_upstream(self) -> socket.socket:
        return self.server.upstream_connector.connect(
            timeout=UPSTREAM_CONNECT_TIMEOUT_SECONDS
        )

    def _handle_connection(self, on_first_byte: Callable[[], None]) -> None:
        header_block, leftover = _read_header_block(
            self.request,
            max_bytes=MAX_HEADER_BYTES,
            timeout=HEADER_TIMEOUT_SECONDS,
            on_first_byte=on_first_byte,
        )
        if not header_block:
            return
        raw_lines = header_block.split(b"\r\n")
        try:
            request_line = raw_lines[0].decode("ascii")
        except UnicodeDecodeError as exc:
            raise ProxyTargetError(400, "non-ASCII request line") from exc
        parts = request_line.split(" ")
        if len(parts) != 3:
            raise ProxyTargetError(400, "malformed request line")
        method, target, version = parts
        if version not in ("HTTP/1.0", "HTTP/1.1"):
            raise ProxyTargetError(400, "unsupported HTTP version")
        headers = _parse_headers(raw_lines[1:])

        auth_values = [
            value for name, value in headers if name.lower() == "proxy-authorization"
        ]
        if len(auth_values) != 1 or not hmac.compare_digest(
            auth_values[0], self.server.client_auth_header
        ):
            self.server.telemetry.record_auth_failure()
            _send_error(
                self.request,
                407,
                "Proxy Authentication Required",
                extra_headers=(
                    ("Proxy-Authenticate", 'Basic realm="gluetun-stack"'),
                ),
            )
            return
        self.server.pending_connections.discard(self.request)

        if method == "CONNECT":
            self._handle_connect(target, headers, leftover)
        elif method in ALLOWED_HTTP_METHODS:
            self._handle_http(method, target, version, headers, leftover)
        else:
            _send_error(self.request, 405, "Method Not Allowed")

    def _handle_connect(
        self,
        target: str,
        headers: list[tuple[str, str]],
        leftover: bytes,
    ) -> None:
        host, port = parse_host_port_authority(target, default_port=None)
        _verify_host_header(headers, host, port, default_port=port)

        authority = f"{host}:{port}"
        try:
            upstream = self._connect_upstream()
        except OSError:
            self.server.telemetry.record_upstream_error()
            _send_error(self.request, 502, "Bad Gateway")
            return

        try:
            connect_req = (
                f"CONNECT {authority} HTTP/1.1\r\n"
                f"Host: {authority}\r\n"
                f"Proxy-Authorization: {self.server.upstream_auth_header}\r\n"
                "\r\n"
            ).encode("ascii")
            upstream.settimeout(HEADER_TIMEOUT_SECONDS)
            upstream.sendall(connect_req)
            try:
                resp_headers_raw, upstream_leftover = _read_header_block(
                    upstream,
                    max_bytes=MAX_UPSTREAM_HEADER_BYTES,
                    timeout=HEADER_TIMEOUT_SECONDS,
                )
            except ProxyTargetError:
                _send_error(self.request, 502, "Bad Gateway")
                return
            if not resp_headers_raw:
                _send_error(self.request, 502, "Bad Gateway")
                return
            resp_lines = resp_headers_raw.split(b"\r\n")
            status_line = resp_lines[0].decode("latin-1")
            status_parts = status_line.split(" ", 2)
            if len(status_parts) < 2 or not status_parts[1].isdigit():
                _send_error(self.request, 502, "Bad Gateway")
                return
            upstream_code = int(status_parts[1])
            if upstream_code != 200:
                _send_error(self.request, 502, "Bad Gateway")
                return
            self.request.settimeout(HEADER_TIMEOUT_SECONDS)
            self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            _relay_bidirectional(
                self.request,
                upstream,
                leftover,
                upstream_leftover,
                on_bytes=self.server.telemetry.record_bytes,
            )
        except OSError:
            pass
        finally:
            upstream.close()

    def _handle_http(
        self,
        method: str,
        target: str,
        version: str,
        headers: list[tuple[str, str]],
        leftover: bytes,
    ) -> None:
        if any(ord(ch) <= 32 or ord(ch) >= 127 for ch in target):
            raise ProxyTargetError(400, "invalid request target")
        parsed = urlsplit(target)
        if parsed.scheme.lower() != "http":
            raise ProxyTargetError(400, "only absolute http:// targets are allowed")
        if (
            not parsed.netloc
            or "@" in parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ProxyTargetError(400, "userinfo in proxy URI is forbidden")
        host, port = parse_host_port_authority(parsed.netloc, default_port=80)
        _verify_host_header(headers, host, port, default_port=80)

        cl_headers = [v for k, v in headers if k.lower() == "content-length"]
        te_headers = [v for k, v in headers if k.lower() == "transfer-encoding"]
        if len(cl_headers) > 1 or len(te_headers) > 1 or (cl_headers and te_headers):
            raise ProxyTargetError(400, "ambiguous message framing")
        if te_headers and te_headers[0].strip().lower() != "chunked":
            raise ProxyTargetError(400, "unsupported Transfer-Encoding")
        content_length: int | None = None
        if cl_headers:
            if not (cl_headers[0].isascii() and cl_headers[0].isdigit()):
                raise ProxyTargetError(400, "invalid Content-Length")
            content_length = int(cl_headers[0])
            if len(leftover) > content_length:
                raise ProxyTargetError(400, "pipelined bytes exceed Content-Length")
        elif not te_headers and leftover:
            raise ProxyTargetError(400, "unexpected pipelined bytes")

        connection_tokens: set[str] = set()
        for name, value in headers:
            if name.lower() == "connection":
                for token in value.split(","):
                    cleaned = token.strip().lower()
                    if cleaned:
                        connection_tokens.add(cleaned)
        if connection_tokens & {"content-length", "transfer-encoding", "host"}:
            raise ProxyTargetError(400, "invalid Connection header token")

        authority = host if port == 80 else f"{host}:{port}"
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        canonical_uri = f"http://{authority}{path}"

        out_lines = [f"{method} {canonical_uri} {version}", f"Host: {authority}"]
        for name, value in headers:
            lower = name.lower()
            if (
                lower == "host"
                or lower in HOP_BY_HOP_HEADERS
                or lower in connection_tokens
            ):
                continue
            out_lines.append(f"{name}: {value}")
        out_lines.append(f"Proxy-Authorization: {self.server.upstream_auth_header}")
        out_lines.append("Connection: close")
        forwarded_head = ("\r\n".join(out_lines) + "\r\n\r\n").encode("latin-1")

        try:
            upstream = self._connect_upstream()
        except OSError:
            self.server.telemetry.record_upstream_error()
            _send_error(self.request, 502, "Bad Gateway")
            return

        try:
            upstream.settimeout(HEADER_TIMEOUT_SECONDS)
            upstream.sendall(forwarded_head)
            body_sent = 0
            if content_length is not None:
                body_sent = self._forward_fixed_body(
                    upstream, leftover, content_length
                )
            elif te_headers:
                body_sent = self._forward_chunked_body(upstream, leftover)

            try:
                resp_headers_raw, upstream_leftover = _read_header_block(
                    upstream,
                    max_bytes=MAX_UPSTREAM_HEADER_BYTES,
                    timeout=RELAY_IDLE_TIMEOUT_SECONDS,
                )
            except ProxyTargetError:
                _send_error(self.request, 502, "Bad Gateway")
                return
            if not resp_headers_raw:
                _send_error(self.request, 502, "Bad Gateway")
                return
            resp_lines = resp_headers_raw.split(b"\r\n")
            filtered_resp = [resp_lines[0]]
            for raw_hdr in resp_lines[1:]:
                lower_hdr = raw_hdr.partition(b":")[0].strip().lower()
                if lower_hdr in (
                    b"proxy-authenticate",
                    b"proxy-connection",
                    b"connection",
                    b"keep-alive",
                ):
                    continue
                filtered_resp.append(raw_hdr)
            filtered_resp.append(b"Connection: close")
            self.request.settimeout(RELAY_IDLE_TIMEOUT_SECONDS)
            resp_head_bytes = b"\r\n".join(filtered_resp) + b"\r\n\r\n"
            self.request.sendall(resp_head_bytes)
            pending_recv = len(resp_head_bytes)
            self.server.telemetry.record_bytes(
                len(forwarded_head) + body_sent, 0
            )
            if upstream_leftover:
                self.request.sendall(upstream_leftover)
                pending_recv += len(upstream_leftover)
            upstream.settimeout(RELAY_IDLE_TIMEOUT_SECONDS)
            try:
                while True:
                    chunk = upstream.recv(RELAY_CHUNK_BYTES)
                    if not chunk:
                        break
                    self.request.sendall(chunk)
                    pending_recv += len(chunk)
                    if pending_recv >= TELEMETRY_BATCH_BYTES:
                        self.server.telemetry.record_bytes(0, pending_recv)
                        pending_recv = 0
            finally:
                if pending_recv > 0:
                    self.server.telemetry.record_bytes(0, pending_recv)
        except OSError:
            pass
        finally:
            upstream.close()

    def _forward_fixed_body(
        self, upstream: socket.socket, initial: bytes, length: int
    ) -> int:
        if len(initial) > length:
            raise ProxyTargetError(400, "request body exceeds Content-Length")
        remaining = length
        sent_total = 0
        if initial:
            upstream.sendall(initial)
            remaining -= len(initial)
            sent_total += len(initial)
        self.request.settimeout(RELAY_IDLE_TIMEOUT_SECONDS)
        while remaining > 0:
            chunk = self.request.recv(min(RELAY_CHUNK_BYTES, remaining))
            if not chunk:
                raise ProxyTargetError(400, "truncated request body")
            upstream.sendall(chunk)
            remaining -= len(chunk)
            sent_total += len(chunk)
        return sent_total

    def _forward_chunked_body(
        self, upstream: socket.socket, initial: bytes
    ) -> int:
        buf = bytearray(initial)
        sent_total = 0
        self.request.settimeout(RELAY_IDLE_TIMEOUT_SECONDS)

        def read_line() -> bytes:
            while True:
                idx = buf.find(b"\r\n")
                if idx != -1:
                    line = bytes(buf[: idx + 2])
                    del buf[: idx + 2]
                    return line
                if len(buf) > 4096:
                    raise ProxyTargetError(400, "chunk header too long")
                data = self.request.recv(4096)
                if not data:
                    raise ProxyTargetError(400, "truncated chunked body")
                buf.extend(data)

        def forward_exact(count: int) -> None:
            nonlocal sent_total
            remaining = count
            if buf:
                take = min(len(buf), remaining)
                upstream.sendall(bytes(buf[:take]))
                del buf[:take]
                remaining -= take
                sent_total += take
            while remaining > 0:
                data = self.request.recv(min(RELAY_CHUNK_BYTES, remaining))
                if not data:
                    raise ProxyTargetError(400, "truncated chunk payload")
                upstream.sendall(data)
                remaining -= len(data)
                sent_total += len(data)

        def read_exact(count: int) -> bytes:
            while len(buf) < count:
                data = self.request.recv(min(4096, count - len(buf)))
                if not data:
                    raise ProxyTargetError(400, "truncated chunk payload")
                buf.extend(data)
            out = bytes(buf[:count])
            del buf[:count]
            return out

        while True:
            size_line = read_line()
            size_token = size_line[:-2].split(b";", 1)[0].strip()
            if not re.fullmatch(rb"[0-9A-Fa-f]{1,16}", size_token):
                raise ProxyTargetError(400, "invalid chunk size")
            chunk_size = int(size_token, 16)
            upstream.sendall(size_line)
            sent_total += len(size_line)
            if chunk_size == 0:
                trailer_count = 0
                while True:
                    trailer = read_line()
                    upstream.sendall(trailer)
                    sent_total += len(trailer)
                    if trailer == b"\r\n":
                        return sent_total
                    trailer_count += 1
                    if trailer_count > MAX_HEADERS:
                        raise ProxyTargetError(431, "too many chunk trailers")
            forward_exact(chunk_size)
            terminator = read_exact(2)
            if terminator != b"\r\n":
                raise ProxyTargetError(400, "malformed chunk terminator")
            upstream.sendall(terminator)
            sent_total += len(terminator)


class _BufferedSocketReader:
    """Coalesces SOCKS5 handshake reads under one deadline; signals on first byte."""

    def __init__(
        self,
        sock: socket.socket,
        *,
        timeout: float,
        on_first_byte: Callable[[], None] | None = None,
    ) -> None:
        self._sock = sock
        self._deadline = time.monotonic() + timeout
        self._buf = bytearray()
        self._on_first_byte = on_first_byte
        self._saw_bytes = False

    def read_exact(self, count: int) -> bytes:
        while len(self._buf) < count:
            chunk = _recv_before(
                self._sock, max(512, count - len(self._buf)), self._deadline
            )
            if not chunk:
                raise EOFError("unexpected EOF")
            if not self._saw_bytes:
                self._saw_bytes = True
                if self._on_first_byte is not None:
                    self._on_first_byte()
            self._buf.extend(chunk)
        out = bytes(self._buf[:count])
        del self._buf[:count]
        return out

    def drain_remaining(self) -> bytes:
        if not self._buf:
            return b""
        out = bytes(self._buf)
        self._buf.clear()
        return out


def _send_socks5_reply(sock: socket.socket, rep: int) -> None:
    payload = bytes([0x05, rep, 0x00, 0x01, 0, 0, 0, 0, 0, 0])
    with contextlib.suppress(OSError):
        sock.sendall(payload)


class Socks5GuardServer(_SlotLimitedThreadingTCPServer):
    """RFC 1928/1929 SOCKS5h CONNECT-only server forwarding via Gluetun's proxy."""

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        client_user: str,
        client_password: str,
        upstream_auth_header: str,
        upstream_host: str,
        upstream_port: int,
        max_connections: int = MAX_ACTIVE_CONNECTIONS,
        connection_slots: threading.BoundedSemaphore | None = None,
        pending_connections: _PendingConnections | None = None,
        telemetry: ProxyTelemetry | None = None,
        upstream_connector: _UpstreamConnector | None = None,
    ) -> None:
        user_bytes = client_user.encode("utf-8")
        pass_bytes = client_password.encode("utf-8")
        if not (1 <= len(user_bytes) <= 255 and 1 <= len(pass_bytes) <= 255):
            raise ValueError(
                "SOCKS5 RFC 1929 credentials must be 1 to 255 UTF-8 bytes"
            )
        self.client_user_bytes = user_bytes
        self.client_pass_bytes = pass_bytes
        self.upstream_auth_header = upstream_auth_header
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        self.upstream_connector = (
            upstream_connector
            if upstream_connector is not None
            else _UpstreamConnector(upstream_host, upstream_port)
        )
        self.connection_slots = (
            connection_slots
            if connection_slots is not None
            else threading.BoundedSemaphore(max_connections)
        )
        self.pending_connections = pending_connections or _PendingConnections()
        self.telemetry = (
            telemetry
            if telemetry is not None
            else ProxyTelemetry(socks5_enabled=True)
        )
        super().__init__(server_address, Socks5GuardHandler)


class Socks5GuardHandler(socketserver.BaseRequestHandler):
    """Per-connection SOCKS5h handler enforcing auth and SSRF rules."""

    server: Socks5GuardServer  # type: ignore[assignment]

    def handle(self) -> None:
        counted = False

        def mark_opened() -> None:
            nonlocal counted
            if not counted:
                counted = True
                self.server.telemetry.connection_opened("socks5")

        try:
            self._handle_socks5(mark_opened)
        except (EOFError, TimeoutError, OSError):
            pass
        finally:
            if counted:
                self.server.telemetry.connection_closed("socks5")

    def _handle_socks5(self, on_first_byte: Callable[[], None]) -> None:
        sock = self.request
        reader = _BufferedSocketReader(
            sock, timeout=HEADER_TIMEOUT_SECONDS, on_first_byte=on_first_byte
        )

        # 1. RFC 1928 greeting: VER(1) NMETHODS(1) METHODS(1..255)
        ver, nmethods = reader.read_exact(2)
        if ver != 0x05 or nmethods == 0:
            return
        methods = reader.read_exact(nmethods)
        if 0x02 not in methods:
            sock.sendall(b"\x05\xff")
            return
        sock.sendall(b"\x05\x02")

        # 2. RFC 1929 username/password subnegotiation
        auth_ver, ulen = reader.read_exact(2)
        if auth_ver != 0x01 or ulen == 0:
            self.server.telemetry.record_auth_failure()
            sock.sendall(b"\x01\x01")
            return
        raw_user = reader.read_exact(ulen)
        (plen,) = reader.read_exact(1)
        if plen == 0:
            self.server.telemetry.record_auth_failure()
            sock.sendall(b"\x01\x01")
            return
        raw_pass = reader.read_exact(plen)
        user_ok = hmac.compare_digest(raw_user, self.server.client_user_bytes)
        pass_ok = hmac.compare_digest(raw_pass, self.server.client_pass_bytes)
        if not (user_ok and pass_ok):
            self.server.telemetry.record_auth_failure()
            sock.sendall(b"\x01\x01")
            return
        self.server.pending_connections.discard(sock)
        sock.sendall(b"\x01\x00")

        # 3. RFC 1928 request: VER(1) CMD(1) RSV(1) ATYP(1) DST.ADDR DST.PORT(2)
        req_ver, cmd, rsv, atyp = reader.read_exact(4)
        if req_ver != 0x05 or rsv != 0x00:
            _send_socks5_reply(sock, 0x01)
            return
        if cmd != 0x01:
            # Reject BIND (0x02), UDP ASSOCIATE (0x03), and unknown commands.
            _send_socks5_reply(sock, 0x07)
            return

        if atyp == 0x01:
            addr_bytes = reader.read_exact(4)
            raw_host = str(ipaddress.IPv4Address(addr_bytes))
        elif atyp == 0x03:
            (dlen,) = reader.read_exact(1)
            if dlen == 0:
                _send_socks5_reply(sock, 0x02)
                return
            raw_domain = reader.read_exact(dlen)
            try:
                raw_host = raw_domain.decode("ascii")
            except UnicodeDecodeError:
                _send_socks5_reply(sock, 0x02)
                return
        elif atyp == 0x04:
            addr_bytes = reader.read_exact(16)
            raw_host = f"[{ipaddress.IPv6Address(addr_bytes).compressed}]"
        else:
            _send_socks5_reply(sock, 0x08)
            return

        (port,) = struct.unpack("!H", reader.read_exact(2))
        try:
            host, canonical_port = validate_proxy_target(raw_host, port)
        except ProxyTargetError as exc:
            if exc.status == 403:
                self.server.telemetry.record_ssrf_blocked()
            _send_socks5_reply(sock, 0x02)
            return

        # The handshake is done, so replies get a fresh budget.
        sock.settimeout(HEADER_TIMEOUT_SECONDS)
        authority = f"{host}:{canonical_port}"
        try:
            upstream = self.server.upstream_connector.connect(
                timeout=UPSTREAM_CONNECT_TIMEOUT_SECONDS
            )
        except OSError:
            self.server.telemetry.record_upstream_error()
            _send_socks5_reply(sock, 0x05)
            return

        try:
            connect_req = (
                f"CONNECT {authority} HTTP/1.1\r\n"
                f"Host: {authority}\r\n"
                f"Proxy-Authorization: {self.server.upstream_auth_header}\r\n"
                "\r\n"
            ).encode("ascii")
            upstream.settimeout(HEADER_TIMEOUT_SECONDS)
            upstream.sendall(connect_req)
            try:
                resp_headers_raw, upstream_leftover = _read_header_block(
                    upstream,
                    max_bytes=MAX_UPSTREAM_HEADER_BYTES,
                    timeout=HEADER_TIMEOUT_SECONDS,
                )
            except ProxyTargetError:
                self.server.telemetry.record_upstream_error()
                _send_socks5_reply(sock, 0x04)
                return
            if not resp_headers_raw:
                self.server.telemetry.record_upstream_error()
                _send_socks5_reply(sock, 0x04)
                return
            status_parts = (
                resp_headers_raw.split(b"\r\n", 1)[0].decode("latin-1").split(" ", 2)
            )
            if (
                len(status_parts) < 2
                or not status_parts[1].isdigit()
                or int(status_parts[1]) != 200
            ):
                self.server.telemetry.record_upstream_error()
                _send_socks5_reply(sock, 0x04)
                return

            _send_socks5_reply(sock, 0x00)
            _relay_bidirectional(
                sock,
                upstream,
                reader.drain_remaining(),
                upstream_leftover,
                on_bytes=self.server.telemetry.record_bytes,
            )
        except OSError:
            pass
        finally:
            upstream.close()


def _drop_privileges_if_root() -> None:
    if os.geteuid() != 0:
        return
    drop_uid = int(os.environ.get("PROXY_DROP_UID", "65534"))
    drop_gid = int(os.environ.get("PROXY_DROP_GID", "65534"))
    if drop_uid <= 0 or drop_gid <= 0:
        raise ValueError("PROXY_DROP_UID and PROXY_DROP_GID must be positive")
    os.setgroups([])
    os.setgid(drop_gid)
    os.setuid(drop_uid)
    if os.geteuid() != drop_uid or os.getegid() != drop_gid:
        raise RuntimeError("failed to drop root privileges")


def _parse_listen_address(raw: str) -> tuple[str, int]:
    host, sep, port_str = raw.rpartition(":")
    if not sep or not host:
        raise ValueError("PROXY_LISTEN_ADDRESS must be host:port")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    port = _parse_port(port_str)
    return host, port


def main() -> int:
    """Load secrets, bind HTTP/SOCKS5h listeners, drop privileges, and serve."""
    client_user = _read_secret_file(
        os.environ.get("PROXY_CLIENT_USER_FILE", "/run/secrets/proxy_client_user"),
        "proxy_client_user",
        forbid_colon=True,
    )
    client_pass = _read_secret_file(
        os.environ.get(
            "PROXY_CLIENT_PASSWORD_FILE", "/run/secrets/proxy_client_password"
        ),
        "proxy_client_password",
    )
    upstream_user = _read_secret_file(
        os.environ.get(
            "PROXY_UPSTREAM_USER_FILE", "/run/secrets/proxy_upstream_user"
        ),
        "proxy_upstream_user",
        forbid_colon=True,
    )
    upstream_pass = _read_secret_file(
        os.environ.get(
            "PROXY_UPSTREAM_PASSWORD_FILE", "/run/secrets/proxy_upstream_password"
        ),
        "proxy_upstream_password",
    )

    _drop_privileges_if_root()

    listen_host, listen_port = _parse_listen_address(
        os.environ.get("PROXY_LISTEN_ADDRESS", "127.0.0.1:8888")
    )
    socks5_raw = os.environ.get("PROXY_SOCKS5_LISTEN_ADDRESS", "").strip()
    socks5_addr: tuple[str, int] | None = (
        _parse_listen_address(socks5_raw) if socks5_raw else None
    )
    upstream_host = os.environ.get("PROXY_UPSTREAM_HOST", "gluetun").strip()
    upstream_port = _parse_port(os.environ.get("PROXY_UPSTREAM_PORT", "8889"))
    clients_self_host = os.environ.get("PROXY_CLIENTS_SELF_HOST", "").strip()
    if not upstream_host:
        raise ValueError("PROXY_UPSTREAM_HOST must not be empty")

    stats_file_raw = os.environ.get("PROXY_STATS_FILE", DEFAULT_STATS_FILE).strip()
    stats_path = Path(stats_file_raw) if stats_file_raw else None
    telemetry = ProxyTelemetry(
        stats_path=stats_path, socks5_enabled=socks5_addr is not None
    )
    shared_slots = threading.BoundedSemaphore(MAX_ACTIVE_CONNECTIONS)
    shared_pending = _PendingConnections()
    shared_connector = _UpstreamConnector(
        upstream_host, upstream_port, exclude_self_host=clients_self_host
    )
    try:
        shared_connector.pin()
    except OSError as exc:
        # Requests are refused with 502 until a safe address can be pinned.
        sys.stderr.write(f"vpn-proxy: upstream not available yet: {exc}\n")
    upstream_auth = _make_basic_auth_header(upstream_user, upstream_pass)

    server = ProxyGuardServer(
        (listen_host, listen_port),
        client_auth_header=_make_basic_auth_header(client_user, client_pass),
        upstream_auth_header=upstream_auth,
        upstream_host=upstream_host,
        upstream_port=upstream_port,
        connection_slots=shared_slots,
        pending_connections=shared_pending,
        telemetry=telemetry,
        upstream_connector=shared_connector,
    )
    socks5_server: Socks5GuardServer | None = None
    socks5_thread: threading.Thread | None = None
    if socks5_addr is not None:
        socks5_server = Socks5GuardServer(
            socks5_addr,
            client_user=client_user,
            client_password=client_pass,
            upstream_auth_header=upstream_auth,
            upstream_host=upstream_host,
            upstream_port=upstream_port,
            connection_slots=shared_slots,
            pending_connections=shared_pending,
            telemetry=telemetry,
            upstream_connector=shared_connector,
        )

    def _handle_shutdown(_signum: int, _frame: object) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()
        if socks5_server is not None:
            threading.Thread(target=socks5_server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_shutdown)
    signal.signal(signal.SIGINT, _handle_shutdown)

    telemetry.start_flusher()
    if socks5_server is not None and socks5_addr is not None:
        socks5_thread = threading.Thread(
            target=socks5_server.serve_forever,
            name="vpn-proxy-socks5",
            daemon=True,
        )
        socks5_thread.start()
        sys.stdout.write(
            f"vpn-proxy: listening on http {listen_host}:{listen_port} and "
            f"socks5h {socks5_addr[0]}:{socks5_addr[1]} "
            f"(upstream {upstream_host}:{upstream_port}, uid={os.geteuid()})\n"
        )
    else:
        sys.stdout.write(
            f"vpn-proxy: listening on {listen_host}:{listen_port} "
            f"(upstream {upstream_host}:{upstream_port}, uid={os.geteuid()})\n"
        )
    sys.stdout.flush()
    try:
        server.serve_forever()
    finally:
        server.server_close()
        if socks5_server is not None:
            socks5_server.shutdown()
            socks5_server.server_close()
        if socks5_thread is not None:
            socks5_thread.join(timeout=2.0)
        telemetry.stop_flusher()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
