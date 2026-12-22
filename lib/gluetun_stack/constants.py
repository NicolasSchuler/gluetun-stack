"""Canonical shared constants and allowlists for gluetun-stack."""

from __future__ import annotations

SCHEMA_VERSION = 1
PROJECT_NAME = "gluetun-stack"
VPN_CLIENTS_NETWORK = "gluetun-vpn-clients"
LAUNCHD_LABEL = "local.gluetun-stack.monitor"

STACK_PROFILES: tuple[str, ...] = ("full", "vpn-only")
TRACKER_MODES: tuple[str, ...] = ("public", "private")
DEFAULT_TRACKER_MODE = "public"

DEFAULT_VPN_PROXY_PORT = 8888
DEFAULT_VPN_SOCKS5_PORT = 1080
RESERVED_INTERNAL_PORTS: tuple[int, ...] = (8000, 8080, 8889)
# As error messages print them; the shell scripts repeat the list, and
# tests/test_dead_code.py keeps them in step with this tuple.
RESERVED_INTERNAL_PORTS_TEXT = ", ".join(map(str, RESERVED_INTERNAL_PORTS))
# The address Proton assigns to every WireGuard client. gluetun/post-rules.txt
# drops packets that carry it on any interface other than tun0.
TUNNEL_CLIENT_ADDRESS = "10.2.0.2"

VPN_MODE_SWITCH_MAP: dict[str, tuple[str, str, str]] = {
    "port-forwarding": ("on", "on", "off"),
    "port-forwarding-off": ("off", "off", "off"),
    "secure-core": ("off", "off", "on"),
}

PROXY_SECRET_FILES: tuple[str, ...] = (
    "proxy_client_user",
    "proxy_client_password",
    "proxy_upstream_user",
    "proxy_upstream_password",
)
QBT_PASSWORD_SECRET_NAME = "qbt_webui_password"  # noqa: S105
WEBHOOK_SECRET_FILENAME = "completion_webhook_url"  # noqa: S105
OPTIONAL_SECRET_FILES: tuple[str, ...] = (
    QBT_PASSWORD_SECRET_NAME,
    WEBHOOK_SECRET_FILENAME,
)
ALL_SECRET_FILES: tuple[str, ...] = (
    "wireguard_private_key",
    *OPTIONAL_SECRET_FILES,
    *PROXY_SECRET_FILES,
)

ALL_STACK_SERVICES: tuple[str, ...] = (
    "gluetun",
    "qbittorrent",
    "trackers-sync",
    "vpn-proxy",
)

STACK_CHECKER_ENV_PREFIX = "STACK_CHECKER_"
STACK_PROGRESS_EVENTS_ENV = "GLUETUN_PROGRESS_EVENTS"
