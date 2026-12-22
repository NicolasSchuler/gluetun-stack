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
import ipaddress
import json
import socket
import struct
import sys
import urllib.request

TUNNEL = "tun0"
BYPASS_IPV4 = "198.51.100.77"
BYPASS_IPV6 = "2001:db8::77"
# Web, DNS, QUIC-style and WireGuard ports: a hole is usually opened per port.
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


def send_around_tunnel(interface: str, family: int, address: str) -> str:
    """Send UDP out of `interface`, bypassing the routing rules into the tunnel.

    Netfilter refuses a dropped outgoing UDP packet with EPERM, so unlike a TCP
    timeout the answer is immediate and cannot be confused with a slow network.
    """
    outcome = "no-route"
    for port in BYPASS_PORTS:
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as probe:
                probe.setsockopt(
                    socket.SOL_SOCKET,
                    SO_BINDTODEVICE,
                    interface.encode() + b"\0",
                )
                probe.sendto(b"\0", (address, port))
        except OSError as exc:
            if exc.errno == errno.EPERM:
                outcome = "blocked"
            elif exc.errno not in NO_ROUTE:
                return f"error:{errno.errorcode.get(exc.errno or 0, 'UNKNOWN')}"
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
    """Ask the echo service which public address this namespace has."""
    if not url.startswith("https://"):
        return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=15) as answer:
            text = answer.read(MAX_ANSWER_BYTES).decode("ascii").strip()
        return str(ipaddress.IPv4Address(text))
    except (OSError, ValueError):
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
