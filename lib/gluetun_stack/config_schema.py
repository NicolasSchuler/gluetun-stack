"""Declarative schema for allowlisted .env settings across CLI, status & diagnose."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gluetun_stack import country_ranking as ranking
from gluetun_stack.constants import (
    DEFAULT_TRACKER_MODE,
    DEFAULT_VPN_PROXY_PORT,
    DEFAULT_VPN_SOCKS5_PORT,
)
from gluetun_stack.dotenv import dotenv_lookup, parse_dotenv_raw
from gluetun_stack.verb_args import expect_args

DEFAULT_COUNTRIES_CSV = ",".join(ranking.DEFAULT_COUNTRIES)
DEFAULT_DNS_UPSTREAM_RESOLVERS = "cloudflare,quad9"
DEFAULT_VM_START_TIMEOUT_SECONDS = 120
DEFAULT_WEBHOOK_FORMAT = "generic"
DEFAULT_COMPLETION_TIMEOUT = 30


@dataclass(frozen=True, slots=True)
class SettingSpec:
    """Declarative metadata for one managed `.env` setting."""

    key: str
    cli_flag: str
    kind: str
    default: str
    requires_stop: bool = False
    requires_restart: bool = False
    status_field: str | None = None
    diagnose_policy: str = "allow"  # "allow" | "redact" | "omit"
    cli_placeholder: str = "VALUE"
    help_summary: str = ""


SETTING_SPECS: tuple[SettingSpec, ...] = (
    SettingSpec(
        key="DOWNLOADS_PATH",
        cli_flag="--downloads",
        kind="downloads_path",
        default="",
        requires_stop=True,
        status_field="downloads_path",
        diagnose_policy="omit",
        cli_placeholder="PATH",
        help_summary="Host downloads directory mounted at /downloads",
    ),
    SettingSpec(
        key="TORRENT_WATCH_PATH",
        cli_flag="--watch-path",
        kind="watch_path",
        default="",
        requires_stop=True,
        status_field="torrent_watch_path",
        diagnose_policy="omit",
        cli_placeholder="PATH",
        help_summary="Opt-in host watch folder for .torrent auto-import",
    ),
    SettingSpec(
        key="TZ",
        cli_flag="--tz",
        kind="tz",
        default="Europe/Berlin",
        requires_restart=True,
        status_field="tz",
        cli_placeholder="IANA_TZ",
        help_summary="Container timezone (IANA name)",
    ),
    SettingSpec(
        key="VPN_MODE",
        cli_flag="--vpn-mode",
        kind="vpn_mode",
        default="port-forwarding",
        requires_restart=True,
        status_field="vpn_mode",
        cli_placeholder="MODE",
        help_summary="port-forwarding | port-forwarding-off | secure-core",
    ),
    SettingSpec(
        key="SERVER_COUNTRIES",
        cli_flag="--countries",
        kind="countries",
        default=DEFAULT_COUNTRIES_CSV,
        requires_restart=True,
        status_field="server_countries",
        cli_placeholder="LIST",
        help_summary="Comma-separated Proton exit countries",
    ),
    SettingSpec(
        key="SERVER_CITIES",
        cli_flag="--cities",
        kind="cities",
        default="",
        requires_restart=True,
        status_field="server_cities",
        cli_placeholder="LIST",
        help_summary="Optional comma-separated Proton exit cities",
    ),
    SettingSpec(
        key="SERVER_HOSTNAMES",
        cli_flag="--hostnames",
        kind="hostnames",
        default="",
        requires_restart=True,
        status_field="server_hostnames",
        cli_placeholder="LIST",
        help_summary="Optional comma-separated Proton server hostnames",
    ),
    SettingSpec(
        key="WIREGUARD_MTU",
        cli_flag="--wireguard-mtu",
        kind="wireguard_mtu",
        default="",
        requires_restart=True,
        status_field="wireguard_mtu",
        cli_placeholder="1280..1420",
        help_summary="Optional WireGuard tunnel MTU (1280-1420)",
    ),
    SettingSpec(
        key="IP_CHECK_URL",
        cli_flag="--ip-check-url",
        kind="https_url",
        default="https://api.ipify.org",
        diagnose_policy="omit",
        cli_placeholder="URL",
        help_summary="HTTPS IPv4 echo endpoint for VPN exit checks",
    ),
    SettingSpec(
        key="HOST_IP_CHECK_URL",
        cli_flag="--host-ip-check-url",
        kind="https_url",
        default="",
        diagnose_policy="omit",
        cli_placeholder="URL",
        help_summary="Optional separate HTTPS echo endpoint for Mac/VM baseline",
    ),
    SettingSpec(
        key="QBT_UNFORWARDED_PORT",
        cli_flag="--qbt-unforwarded-port",
        kind="port",
        default="6881",
        requires_restart=True,
        status_field="qbt_unforwarded_port",
        cli_placeholder="PORT",
        help_summary="qBittorrent peer port when port forwarding is off",
    ),
    SettingSpec(
        key="STARTUP_TIMEOUT_SECONDS",
        cli_flag="--startup-timeout",
        kind="pos_int",
        default="180",
        cli_placeholder="SECONDS",
        help_summary="Startup verification deadline",
    ),
    SettingSpec(
        key="LISTEN_RECHECK_SECONDS",
        cli_flag="--listen-recheck",
        kind="non_neg_int",
        default="2",
        cli_placeholder="SECONDS",
        help_summary="Pause between transient peer-socket rechecks",
    ),
    SettingSpec(
        key="GEOIP_DB_MAX_AGE_DAYS",
        cli_flag="--geoip-max-age",
        kind="non_neg_int",
        default="35",
        cli_placeholder="DAYS",
        help_summary="DB-IP City Lite refresh interval in days",
    ),
    SettingSpec(
        key="MONITOR_TICK_SECONDS",
        cli_flag="--monitor-tick",
        kind="pos_int",
        default="20",
        requires_restart=True,
        cli_placeholder="SECONDS",
        help_summary="Host monitor polling interval",
    ),
    SettingSpec(
        key="MONITOR_MIN_CHECK_INTERVAL_SECONDS",
        cli_flag="--monitor-min-check-interval",
        kind="non_neg_int",
        default="60",
        requires_restart=True,
        cli_placeholder="SECONDS",
        help_summary="Minimum interval between triggered monitor checks",
    ),
    SettingSpec(
        key="MONITOR_BACKSTOP_SECONDS",
        cli_flag="--monitor-backstop",
        kind="non_neg_int",
        default="86400",
        requires_restart=True,
        cli_placeholder="SECONDS",
        help_summary="Periodic full monitor backstop interval",
    ),
    SettingSpec(
        key="MONITOR_BACKSTOP_JITTER_SECONDS",
        cli_flag="--monitor-backstop-jitter",
        kind="non_neg_int",
        default="1800",
        requires_restart=True,
        cli_placeholder="SECONDS",
        help_summary="Random jitter added to monitor backstop interval",
    ),
    SettingSpec(
        key="MONITOR_UNHEALTHY_GRACE_SECONDS",
        cli_flag="--monitor-unhealthy-grace",
        kind="pos_int",
        default="180",
        requires_restart=True,
        cli_placeholder="SECONDS",
        help_summary="Grace window before degraded/not-ready teardown",
    ),
    SettingSpec(
        key="MONITOR_MAX_CONSECUTIVE_UNKNOWN",
        cli_flag="--monitor-max-consecutive-unknown",
        kind="pos_int",
        default="4",
        requires_restart=True,
        cli_placeholder="COUNT",
        help_summary="Consecutive unreadable/unknown ticks before alert",
    ),
    SettingSpec(
        key="MONITOR_ALERT_COMMAND",
        cli_flag="--monitor-alert-command",
        kind="literal",
        default="",
        requires_restart=True,
        diagnose_policy="redact",
        cli_placeholder="CMD",
        help_summary="Host shell command invoked on monitor alerts",
    ),
    SettingSpec(
        key="PODMAN_COMPOSE_PROVIDER",
        cli_flag="--podman-compose-provider",
        kind="exec_path",
        default="",
        requires_stop=True,
        diagnose_policy="omit",
        cli_placeholder="PATH",
        help_summary="Explicit external Compose binary for Podman",
    ),
    SettingSpec(
        key="STACK_PROFILE",
        cli_flag="--profile",
        kind="stack_profile",
        default="full",
        requires_stop=True,
        status_field="stack_profile",
        cli_placeholder="full|vpn-only",
        help_summary="Stack profile (full or vpn-only)",
    ),
    SettingSpec(
        key="TRACKER_MODE",
        cli_flag="--tracker-mode",
        kind="tracker_mode",
        default=DEFAULT_TRACKER_MODE,
        requires_stop=True,
        status_field="tracker_mode",
        cli_placeholder="public|private",
        help_summary="Tracker privacy mode (public or private)",
    ),
    SettingSpec(
        key="VPN_PROXY_ENABLED",
        cli_flag="--proxy",
        kind="bool_flag",
        default="0",
        requires_stop=True,
        status_field="vpn_proxy_enabled",
        cli_placeholder="on|off",
        help_summary="Enable isolated loopback HTTP/HTTPS CONNECT proxy",
    ),
    SettingSpec(
        key="VPN_PROXY_PORT",
        cli_flag="--proxy-port",
        kind="proxy_port",
        default=str(DEFAULT_VPN_PROXY_PORT),
        requires_stop=True,
        status_field="vpn_proxy_port",
        cli_placeholder="PORT",
        help_summary="Loopback port for shared HTTP/CONNECT proxy",
    ),
    SettingSpec(
        key="VPN_SOCKS5_ENABLED",
        cli_flag="--socks5",
        kind="bool_flag",
        default="0",
        requires_stop=True,
        status_field="vpn_socks5_enabled",
        cli_placeholder="on|off",
        help_summary="Enable isolated RFC 1929 SOCKS5h listener",
    ),
    SettingSpec(
        key="VPN_SOCKS5_PORT",
        cli_flag="--socks5-port",
        kind="socks5_port",
        default=str(DEFAULT_VPN_SOCKS5_PORT),
        requires_stop=True,
        status_field="vpn_socks5_port",
        cli_placeholder="PORT",
        help_summary="Loopback port for guarded SOCKS5h listener",
    ),
    SettingSpec(
        key="DNS_UPSTREAM_RESOLVERS",
        cli_flag="--dns-resolvers",
        kind="dns_resolvers",
        default=DEFAULT_DNS_UPSTREAM_RESOLVERS,
        requires_stop=True,
        status_field="dns_upstream_resolvers",
        cli_placeholder="PRESET|LIST",
        help_summary="DoT preset or allowlisted provider CSV",
    ),
    SettingSpec(
        key="DNS_BLOCK_ADS",
        cli_flag="--dns-block-ads",
        kind="dns_block_toggle",
        default="off",
        requires_stop=True,
        status_field="dns_block_ads",
        cli_placeholder="on|off",
        help_summary="Opt-in Gluetun DNS ad blocking",
    ),
    SettingSpec(
        key="DNS_BLOCK_SURVEILLANCE",
        cli_flag="--dns-block-surveillance",
        kind="dns_block_toggle",
        default="off",
        requires_stop=True,
        status_field="dns_block_surveillance",
        cli_placeholder="on|off",
        help_summary="Legacy Gluetun DNS surveillance toggle (obsolete upstream)",
    ),
    SettingSpec(
        key="AUTO_START_VM",
        cli_flag="--auto-start-vm",
        kind="bool_flag",
        default="0",
        status_field="auto_start_vm",
        cli_placeholder="on|off",
        help_summary="Automatically wake stopped Colima/Docker/Podman VM on start",
    ),
    SettingSpec(
        key="VM_START_TIMEOUT_SECONDS",
        cli_flag="--vm-start-timeout",
        kind="pos_int",
        default=str(DEFAULT_VM_START_TIMEOUT_SECONDS),
        cli_placeholder="SECONDS",
        help_summary="VM auto-wake timeout in seconds",
    ),
    SettingSpec(
        key="TORRENT_COMPLETE_FINDER_TAG",
        cli_flag="--complete-finder-tag",
        kind="finder_tag",
        default="",
        cli_placeholder="TAG",
        help_summary="Host macOS Finder tag applied on torrent completion",
    ),
    SettingSpec(
        key="TORRENT_COMPLETE_WEBHOOK_ENABLED",
        cli_flag="--complete-webhook",
        kind="bool_flag",
        default="0",
        cli_placeholder="on|off",
        help_summary="Enable host completion webhook delivery",
    ),
    SettingSpec(
        key="TORRENT_COMPLETE_WEBHOOK_FORMAT",
        cli_flag="--complete-webhook-format",
        kind="webhook_format",
        default=DEFAULT_WEBHOOK_FORMAT,
        cli_placeholder="FMT",
        help_summary="generic | ntfy | discord | pushover",
    ),
    SettingSpec(
        key="TORRENT_COMPLETE_WEBHOOK_VIA_PROXY",
        cli_flag="--complete-webhook-via-proxy",
        kind="bool_flag",
        default="0",
        cli_placeholder="on|off",
        help_summary="Route completion webhooks via verified vpn-proxy when enabled",
    ),
    SettingSpec(
        key="SAFETY_ALERT_WEBHOOK_ENABLED",
        cli_flag="--safety-alert-webhook",
        kind="bool_flag",
        default="0",
        cli_placeholder="on|off",
        help_summary="Send leak and shutdown alerts to the same webhook",
    ),
    SettingSpec(
        key="TORRENT_COMPLETE_COMMAND",
        cli_flag="--complete-command",
        kind="literal",
        default="",
        diagnose_policy="redact",
        cli_placeholder="CMD",
        help_summary="Host shell command run on torrent completion (env-only)",
    ),
    SettingSpec(
        key="TORRENT_COMPLETE_TIMEOUT_SECONDS",
        cli_flag="--complete-timeout",
        kind="completion_timeout",
        default=str(DEFAULT_COMPLETION_TIMEOUT),
        cli_placeholder="SECONDS",
        help_summary="Host completion hook timeout (1-300s)",
    ),
)

CONFIG_SPECS: dict[str, dict[str, Any]] = {
    spec.key: {
        "kind": spec.kind,
        "default": spec.default,
        "requires_stop": spec.requires_stop,
        "requires_restart": spec.requires_restart,
    }
    for spec in SETTING_SPECS
}

CONFIG_FLAG_MAP: dict[str, str] = {spec.cli_flag: spec.key for spec in SETTING_SPECS}

STATUS_ENV_KEYS: tuple[tuple[str, str], ...] = tuple(
    (spec.status_field, spec.key)
    for spec in SETTING_SPECS
    if spec.status_field is not None
)

DIAGNOSE_ENV_ALLOWLIST: tuple[str, ...] = (
    "STACK_PROFILE",
    "TRACKER_MODE",
    "VPN_MODE",
    "VPN_PORT_FORWARDING",
    "PORT_FORWARD_ONLY",
    "SECURE_CORE_ONLY",
    *(
        spec.key
        for spec in SETTING_SPECS
        if spec.diagnose_policy == "allow"
        and spec.key not in ("STACK_PROFILE", "TRACKER_MODE", "VPN_MODE")
    ),
)

DIAGNOSE_REDACTED_ENV_KEYS: tuple[str, ...] = tuple(
    spec.key for spec in SETTING_SPECS if spec.diagnose_policy == "redact"
)


def format_config_usage() -> str:
    """Generate up-to-date `gluetun-stack config` help directly from SETTING_SPECS."""
    flag_lines = [
        f"  [{spec.cli_flag} {spec.cli_placeholder}]  {spec.help_summary}"
        for spec in SETTING_SPECS
    ]
    flag_lines.extend(
        [
            "  --complete-webhook-url-stdin  Read webhook URL from stdin",
            "  --complete-command-stdin  Read the completion command from stdin",
            (
                "  --monitor-alert-command-stdin  "
                "Read the monitor alert command from stdin"
            ),
            "  --clear-complete-webhook-url  Remove secrets/completion_webhook_url",
        ]
    )
    return "\n".join(
        [
            "Usage: gluetun-stack config <get|set|reset> [OPTIONS]",
            "",
            "Subcommands:",
            "  get [--json]                  Show allowlisted settings and sources",
            "  set [--json] [FLAGS...]       Validate and update allowlisted settings",
            "  reset [--json] KEY [KEY...]   Remove overrides and restore defaults",
            "",
            "Settable flags:",
            *flag_lines,
        ]
    )


# Exported in a shell, these change one start only. VPN_MODE and SERVER_COUNTRIES
# are missing because startup saves them.
OVERRIDABLE_SETTINGS = (
    "STACK_PROFILE",
    "TRACKER_MODE",
    "VPN_PROXY_ENABLED",
    "VPN_PROXY_PORT",
    "VPN_SOCKS5_ENABLED",
    "VPN_SOCKS5_PORT",
    "WIREGUARD_MTU",
    "TORRENT_WATCH_PATH",
)


def exported_overrides(env_file: Path) -> list[str]:
    """Return overridable setting keys whose shell export differs from .env/default."""
    saved = parse_dotenv_raw(env_file) if env_file.is_file() else {}
    overridden: list[str] = []
    for key in OVERRIDABLE_SETTINGS:
        exported = os.environ.get(key)
        stored = dotenv_lookup(saved, key) or CONFIG_SPECS[key]["default"]
        if exported and exported != stored:
            overridden.append(key)
    return overridden


def verb_exported_overrides(raw: list[str]) -> int:
    """`exported-overrides ENV_FILE`: name the saved settings the shell overrides."""
    (env_file,) = expect_args("exported-overrides", raw, 1)
    for key in exported_overrides(Path(env_file)):
        print(key)
    return 0
