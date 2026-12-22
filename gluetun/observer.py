#!/usr/bin/env python3

"""Try to get around the VPN from inside Gluetun's network, and report the result.

`gluetun-stack self-test` runs this in a throwaway container that shares Gluetun's
network namespace but uses a different image and holds no capabilities. The
regular check asks Gluetun's own tools about Gluetun's firewall; this one ignores
what the firewall claims and observes what the kernel does with a real packet.

Every bypass attempt goes to an address reserved for documentation (RFC 5737,
RFC 3849), so nothing reaches a real host even if the firewall is open. The
result is one JSON object on stdout:

    interfaces       {name: {"ipv4": outcome, "ipv6": outcome}} without lo and tun0
    tunnel_address   tun0's IPv4 address, or null
    route_address    source address the kernel picks for ordinary traffic, or null
    exit_ip          public address seen by the echo service, or null

Outcomes: "blocked" (the firewall refused the packet), "no-route" (the interface
cannot reach the internet at all), "sent" (the packet left: the kill switch is
open), or "error:NAME" (nothing was learned).
"""

from __future__ import annotations

import errno
import fcntl
import http.client
import ipaddress
import json
import socket
import ssl
import struct
import sys
import urllib.request

TUNNEL = "tun0"
BYPASS_IPV4 = "198.51.100.77"
BYPASS_IPV6 = "2001:db8::77"
# Web, DNS, QUIC-style, WireGuard and BitTorrent ports: a hole is usually opened
# per port. Probes use UDP because Linux `udp_sendmsg()` surfaces Netfilter
# OUTPUT DROP synchronously as EPERM, whereas `tcp_connect()` swallows NF_DROP
# as EINPROGRESS; TCP OUTPUT rules are enforced by the companion firewall check.
BYPASS_PORTS = (443, 53, 80, 51820, 6881)
NO_ROUTE = frozenset(
    {
        errno.ENETUNREACH,
        errno.EHOSTUNREACH,
        errno.EADDRNOTAVAIL,
        errno.EAFNOSUPPORT,
        errno.ENETDOWN,
    }
)
# Linux values: the module is linted and type-checked on macOS, which lacks them.
SIOCGIFADDR = 0x8915
SO_BINDTODEVICE = 25
MAX_ANSWER_BYTES = 256
_NON_PUBLIC_IPV4_NETS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("100.64.0.0/10"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("198.18.0.0/15"),
)


def _error_label(errnum: int | None) -> str:
    return f"error:{errno.errorcode.get(errnum or 0, 'UNKNOWN')}"


def _is_public_ipv4(address: ipaddress.IPv4Address) -> bool:
    if (
        address.is_loopback
        or address.is_unspecified
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.packed[0] == 0
    ):
        return False
    return not any(address in net for net in _NON_PUBLIC_IPV4_NETS)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so an echo host cannot reach loopback or downgrade."""

    def redirect_request(  # type: ignore[override]
        self, _req, _fp, _code, _msg, _headers, _newurl
    ):
        raise ValueError("redirects are disallowed")


class _IPv4HTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection pinned strictly to AF_INET."""

    def __init__(
        self,
        host: str,
        port: int | None = None,
        *,
        timeout: float | None = None,
        context: ssl.SSLContext | None = None,
        **kwargs: object,
    ) -> None:
        self._ssl_context = context or ssl.create_default_context()
        super().__init__(
            host,
            port=port,
            timeout=timeout,
            context=self._ssl_context,
            **kwargs,  # type: ignore[arg-type]
        )

    def connect(self) -> None:
        last_error: OSError | None = None
        for family, socktype, proto, _, addr in socket.getaddrinfo(
            self.host, self.port, socket.AF_INET, socket.SOCK_STREAM
        ):
            raw = socket.socket(family, socktype, proto)
            try:
                raw.settimeout(self.timeout)
                raw.connect(addr)
                self.sock = self._ssl_context.wrap_socket(
                    raw, server_hostname=self.host
                )
            except OSError as exc:
                last_error = exc
                raw.close()
            else:
                return
        raise last_error or OSError("no IPv4 address available")


class _IPv4HTTPSHandler(urllib.request.HTTPSHandler):
    """HTTPSHandler that only connects over IPv4."""

    def __init__(self, context: ssl.SSLContext | None = None) -> None:
        self._ssl_context = context or ssl.create_default_context()
        super().__init__(context=self._ssl_context)

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_IPv4HTTPSConnection, req, context=self._ssl_context)


def send_around_tunnel(interface: str, family: int, address: str) -> str:
    """Send UDP out of `interface`, bypassing the routing rules into the tunnel.

    Netfilter refuses a dropped outgoing UDP packet with EPERM immediately, so
    unlike TCP (where Linux `tcp_connect()` swallows NF_DROP as EINPROGRESS)
    the answer is immediate and cannot be confused with a blackhole address.
    Socket creation and SO_BINDTODEVICE errors are never treated as a firewall
    block so seccomp/SELinux denials fail closed as `error:*`.
    """
    outcome = "no-route"
    iface_bytes = interface.encode() + b"\0"
    for port in BYPASS_PORTS:
        try:
            probe = socket.socket(family, socket.SOCK_DGRAM)
        except OSError as exc:
            if exc.errno in NO_ROUTE:
                continue
            return _error_label(exc.errno)
        with probe:
            try:
                probe.setsockopt(socket.SOL_SOCKET, SO_BINDTODEVICE, iface_bytes)
            except OSError as exc:
                if exc.errno in NO_ROUTE:
                    continue
                return _error_label(exc.errno)
            try:
                probe.sendto(b"\0", (address, port))
            except OSError as exc:
                if exc.errno == errno.EPERM:
                    outcome = "blocked"
                elif exc.errno not in NO_ROUTE:
                    return _error_label(exc.errno)
            else:
                return "sent"
    return outcome


def interface_ipv4(interface: str) -> str | None:
    """Return the interface's IPv4 address, if it has one."""
    request = struct.pack("256s", interface.encode()[:15])
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            answer = fcntl.ioctl(sock.fileno(), SIOCGIFADDR, request)
        except OSError:
            return None
    return socket.inet_ntoa(answer[20:24])


def ordinary_source_address() -> str | None:
    """Return the source address of ordinary traffic, without sending any."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect((BYPASS_IPV4, 443))
        except OSError:
            return None
        return str(sock.getsockname()[0])


def public_ipv4(url: str) -> str | None:
    """Ask the echo service over IPv4 HTTPS without redirects for our public IP."""
    if not url.startswith("https://"):
        return None
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler(),
        _IPv4HTTPSHandler(context=ssl.create_default_context()),
    )
    try:
        with opener.open(url, timeout=15) as answer:
            text = answer.read(MAX_ANSWER_BYTES).decode("ascii").strip()
        parsed = ipaddress.IPv4Address(text)
        return str(parsed) if _is_public_ipv4(parsed) else None
    except (OSError, ValueError, http.client.HTTPException):
        return None


def observe(url: str) -> dict[str, object]:
    """Collect every observation described in the module docstring."""
    names = [name for _, name in socket.if_nameindex()]
    return {
        "interfaces": {
            name: {
                "ipv4": send_around_tunnel(name, socket.AF_INET, BYPASS_IPV4),
                "ipv6": send_around_tunnel(name, socket.AF_INET6, BYPASS_IPV6),
            }
            for name in names
            if name not in ("lo", TUNNEL)
        },
        "tunnel_address": interface_ipv4(TUNNEL),
        "route_address": ordinary_source_address(),
        "exit_ip": public_ipv4(url) if url else None,
    }


if __name__ == "__main__":
    print(json.dumps(observe(sys.argv[1] if len(sys.argv) > 1 else "")))
