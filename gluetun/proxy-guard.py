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
import os
import re
import selectors
import signal
import socket
import socketserver
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

MAX_HEADER_BYTES = 65536
MAX_HEADERS = 100
MAX_UPSTREAM_HEADER_BYTES = 16384
HEADER_TIMEOUT_SECONDS = 15.0
UPSTREAM_CONNECT_TIMEOUT_SECONDS = 15.0
RELAY_IDLE_TIMEOUT_SECONDS = 300.0
MAX_ACTIVE_CONNECTIONS = 128

ALLOWED_HTTP_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"}
)

BLOCKED_SUFFIXES = (
    "localhost",
    "local",
    "localdomain",
    "internal",
    "arpa",
    "lan",
    "intranet",
    "corp",
    "home",
)

HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "proxy-connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "upgrade",
        "x-forwarded-for",
        "forwarded",
        "via",
    }
)

DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
TLD_LABEL_RE = re.compile(r"^(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})\Z")
NUMERIC_IPV4_LABEL_RE = re.compile(r"^(?:0[xX][0-9A-Fa-f]+|[0-9]+)\Z")

NON_PUBLIC_IPV4_NETS = (
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("100.64.0.0/10"),
    ipaddress.IPv4Network("127.0.0.0/8"),
    ipaddress.IPv4Network("169.254.0.0/16"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.0.0.0/24"),
    ipaddress.IPv4Network("192.0.2.0/24"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("198.18.0.0/15"),
    ipaddress.IPv4Network("198.51.100.0/24"),
    ipaddress.IPv4Network("203.0.113.0/24"),
    ipaddress.IPv4Network("224.0.0.0/4"),
    ipaddress.IPv4Network("240.0.0.0/4"),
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


def _read_header_block(
    sock: socket.socket, *, max_bytes: int, timeout: float
) -> tuple[bytes, bytes]:
    """Read until CRLFCRLF; return (header_bytes_without_terminator, leftover)."""
    sock.settimeout(timeout)
    buf = bytearray()
    while True:
        marker = buf.find(b"\r\n\r\n")
        if marker != -1:
            return bytes(buf[:marker]), bytes(buf[marker + 4 :])
        if len(buf) >= max_bytes:
            raise ProxyTargetError(431, "request headers too large")
        chunk = sock.recv(min(4096, max_bytes - len(buf)))
        if not chunk:
            if not buf:
                return b"", b""
            raise ProxyTargetError(400, "incomplete HTTP headers")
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


def _relay_bidirectional(
    client_sock: socket.socket,
    upstream_sock: socket.socket,
    initial_to_upstream: bytes,
    initial_to_client: bytes,
    *,
    idle_timeout: float = RELAY_IDLE_TIMEOUT_SECONDS,
) -> None:
    if initial_to_upstream:
        upstream_sock.settimeout(HEADER_TIMEOUT_SECONDS)
        upstream_sock.sendall(initial_to_upstream)
    if initial_to_client:
        client_sock.settimeout(HEADER_TIMEOUT_SECONDS)
        client_sock.sendall(initial_to_client)

    client_sock.setblocking(False)
    upstream_sock.setblocking(False)
    selector = selectors.DefaultSelector()
    peers = {client_sock: upstream_sock, upstream_sock: client_sock}
    open_readers = {client_sock, upstream_sock}
    try:
        selector.register(client_sock, selectors.EVENT_READ)
        selector.register(upstream_sock, selectors.EVENT_READ)
        while open_readers:
            events = selector.select(timeout=idle_timeout)
            if not events:
                break
            for key, _ in events:
                src: socket.socket = key.fileobj  # type: ignore[assignment]
                dst = peers[src]
                try:
                    data = src.recv(32768)
                except BlockingIOError:
                    continue
                except OSError:
                    data = b""
                if not data:
                    selector.unregister(src)
                    open_readers.discard(src)
                    with contextlib.suppress(OSError):
                        dst.shutdown(socket.SHUT_WR)
                    continue
                dst.setblocking(True)
                dst.settimeout(idle_timeout)
                try:
                    dst.sendall(data)
                except OSError:
                    return
                finally:
                    dst.setblocking(False)
    finally:
        selector.close()


class ProxyGuardServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        client_auth_header: str,
        upstream_auth_header: str,
        upstream_host: str,
        upstream_port: int,
        max_connections: int = MAX_ACTIVE_CONNECTIONS,
    ) -> None:
        self.client_auth_header = client_auth_header
        self.upstream_auth_header = upstream_auth_header
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        self.connection_slots = threading.BoundedSemaphore(max_connections)
        super().__init__(server_address, ProxyGuardHandler)


class ProxyGuardHandler(socketserver.BaseRequestHandler):
    server: ProxyGuardServer

    def handle(self) -> None:
        if not self.server.connection_slots.acquire(blocking=False):
            _send_error(self.request, 503, "Service Unavailable")
            return
        try:
            self._handle_connection()
        except ProxyTargetError as exc:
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
            self.server.connection_slots.release()

    def _connect_upstream(self) -> socket.socket:
        return socket.create_connection(
            (self.server.upstream_host, self.server.upstream_port),
            timeout=UPSTREAM_CONNECT_TIMEOUT_SECONDS,
        )

    def _handle_connection(self) -> None:
        header_block, leftover = _read_header_block(
            self.request,
            max_bytes=MAX_HEADER_BYTES,
            timeout=HEADER_TIMEOUT_SECONDS,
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
            _send_error(
                self.request,
                407,
                "Proxy Authentication Required",
                extra_headers=(
                    ("Proxy-Authenticate", 'Basic realm="gluetun-stack"'),
                ),
            )
            return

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
                self.request, upstream, leftover, upstream_leftover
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
            _send_error(self.request, 502, "Bad Gateway")
            return

        try:
            upstream.settimeout(HEADER_TIMEOUT_SECONDS)
            upstream.sendall(forwarded_head)
            if content_length is not None:
                self._forward_fixed_body(upstream, leftover, content_length)
            elif te_headers:
                self._forward_chunked_body(upstream, leftover)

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
            self.request.sendall(b"\r\n".join(filtered_resp) + b"\r\n\r\n")
            if upstream_leftover:
                self.request.sendall(upstream_leftover)
            upstream.settimeout(RELAY_IDLE_TIMEOUT_SECONDS)
            while True:
                chunk = upstream.recv(32768)
                if not chunk:
                    break
                self.request.sendall(chunk)
        except OSError:
            pass
        finally:
            upstream.close()

    def _forward_fixed_body(
        self, upstream: socket.socket, initial: bytes, length: int
    ) -> None:
        if len(initial) > length:
            raise ProxyTargetError(400, "request body exceeds Content-Length")
        remaining = length
        if initial:
            upstream.sendall(initial)
            remaining -= len(initial)
        self.request.settimeout(RELAY_IDLE_TIMEOUT_SECONDS)
        while remaining > 0:
            chunk = self.request.recv(min(32768, remaining))
            if not chunk:
                raise ProxyTargetError(400, "truncated request body")
            upstream.sendall(chunk)
            remaining -= len(chunk)

    def _forward_chunked_body(
        self, upstream: socket.socket, initial: bytes
    ) -> None:
        buf = bytearray(initial)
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
            remaining = count
            if buf:
                take = min(len(buf), remaining)
                upstream.sendall(bytes(buf[:take]))
                del buf[:take]
                remaining -= take
            while remaining > 0:
                data = self.request.recv(min(32768, remaining))
                if not data:
                    raise ProxyTargetError(400, "truncated chunk payload")
                upstream.sendall(data)
                remaining -= len(data)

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
            if chunk_size == 0:
                trailer_count = 0
                while True:
                    trailer = read_line()
                    upstream.sendall(trailer)
                    if trailer == b"\r\n":
                        return
                    trailer_count += 1
                    if trailer_count > MAX_HEADERS:
                        raise ProxyTargetError(431, "too many chunk trailers")
            forward_exact(chunk_size)
            terminator = read_exact(2)
            if terminator != b"\r\n":
                raise ProxyTargetError(400, "malformed chunk terminator")
            upstream.sendall(terminator)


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
    upstream_host = os.environ.get("PROXY_UPSTREAM_HOST", "gluetun").strip()
    upstream_port = _parse_port(os.environ.get("PROXY_UPSTREAM_PORT", "8889"))
    if not upstream_host:
        raise ValueError("PROXY_UPSTREAM_HOST must not be empty")

    server = ProxyGuardServer(
        (listen_host, listen_port),
        client_auth_header=_make_basic_auth_header(client_user, client_pass),
        upstream_auth_header=_make_basic_auth_header(upstream_user, upstream_pass),
        upstream_host=upstream_host,
        upstream_port=upstream_port,
    )

    def _handle_shutdown(_signum: int, _frame: object) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_shutdown)
    signal.signal(signal.SIGINT, _handle_shutdown)

    sys.stdout.write(
        f"vpn-proxy: listening on {listen_host}:{listen_port} "
        f"(upstream {upstream_host}:{upstream_port}, uid={os.geteuid()})\n"
    )
    sys.stdout.flush()
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
