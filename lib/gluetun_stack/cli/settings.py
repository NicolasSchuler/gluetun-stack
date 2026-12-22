"""Validation and snapshot of the allowlisted `.env` settings."""

from __future__ import annotations

import os
import re
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack import completion_hooks as hooks
from gluetun_stack.catalog import (
    is_safe_city_name,
    is_safe_country_name,
    is_safe_hostname,
)
from gluetun_stack.compose import (
    parse_dns_resolvers,
    parse_proxy_port,
    parse_socks5_port,
    parse_wireguard_mtu,
)
from gluetun_stack.config_schema import CONFIG_SPECS
from gluetun_stack.constants import (
    RESERVED_INTERNAL_PORTS,
    RESERVED_INTERNAL_PORTS_TEXT,
    SCHEMA_VERSION,
    STACK_PROFILES,
    TRACKER_MODES,
    VPN_MODE_SWITCH_MAP,
)
from gluetun_stack.dotenv import (
    dotenv_lookup,
    format_dotenv_assignment,
    parse_dotenv_raw,
    update_dotenv_atomically,
)
from gluetun_stack.geoip import geoip_is_fresh
from gluetun_stack.host_paths import stage_assets, validate_host_paths
from gluetun_stack.netns import is_safe_https_echo_url

if TYPE_CHECKING:
    from typing import Any


def detect_local_timezone() -> str:
    """IANA zone from the /etc/localtime link; Europe/Berlin when undetectable."""
    localtime = Path("/etc/localtime")
    with suppress(OSError):
        resolved = str(localtime.resolve())
        marker = "zoneinfo/"
        if marker in resolved:
            tz = resolved.split(marker, 1)[1]
            if tz and re.fullmatch(r"[A-Za-z0-9_+./-]+", tz):
                return tz
    return "Europe/Berlin"


def validate_config_value(
    key: str, raw: str, *, code_dir: Path, state_dir: Path
) -> str:
    """Validate and normalise one allowlisted setting; an empty result clears it.

    Raises ValueError on unsafe input; path settings are resolved and checked
    against the host-path rules, which stages assets into state_dir.
    """
    import zoneinfo

    spec = CONFIG_SPECS[key]
    kind = spec["kind"]
    if any(ch in raw for ch in ("\n", "\r", "\x00")):
        raise ValueError(f"{key} must not contain NUL or newline characters")
    if kind == "downloads_path":
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            raise ValueError("DOWNLOADS_PATH must be an absolute path")
        if not candidate.is_dir():
            raise ValueError(f"DOWNLOADS_PATH does not exist: {candidate}")
        resolved = candidate.resolve(strict=True)
        assets_dir = stage_assets(code_dir, state_dir)
        validate_host_paths(
            resolved,
            code_dir=code_dir,
            state_dir=state_dir,
            auth_file=assets_dir / "gluetun/control-server-auth.toml",
        )
        return str(resolved)
    if kind == "watch_path":
        val = raw.strip()
        if not val:
            return ""
        candidate = Path(val).expanduser()
        if not candidate.is_absolute():
            raise ValueError("TORRENT_WATCH_PATH must be an absolute path")
        if not candidate.is_dir():
            raise ValueError(f"TORRENT_WATCH_PATH does not exist: {candidate}")
        if not os.access(candidate, os.W_OK):
            raise ValueError(f"TORRENT_WATCH_PATH is not writable: {candidate}")
        resolved = candidate.resolve(strict=True)
        assets_dir = stage_assets(code_dir, state_dir)
        validate_host_paths(
            None,
            watch=resolved,
            code_dir=code_dir,
            state_dir=state_dir,
            auth_file=assets_dir / "gluetun/control-server-auth.toml",
            require_downloads=False,
        )
        return str(resolved)
    if kind == "tz":
        tz = raw.strip()
        if not tz or not re.fullmatch(r"[A-Za-z0-9_+./-]+", tz):
            raise ValueError(f"invalid timezone: {raw}")
        available = zoneinfo.available_timezones()
        if available and tz not in available:
            raise ValueError(f"unknown IANA timezone: {tz}")
        return tz
    if kind == "vpn_mode":
        if raw not in VPN_MODE_SWITCH_MAP:
            raise ValueError(f"unsupported VPN_MODE: {raw}")
        return raw
    if kind == "countries":
        parts = [c.strip(" \t") for c in raw.split(",")]
        if not parts or any(
            not c or not is_safe_country_name(c) for c in parts
        ):
            raise ValueError(
                "SERVER_COUNTRIES must be a comma-separated list of country names"
            )
        return ",".join(dict.fromkeys(parts))
    if kind == "cities":
        val = raw.strip()
        if not val or val.lower() in ("none", "all", "default"):
            return ""
        parts = [c.strip(" \t") for c in val.split(",")]
        if any(not c or not is_safe_city_name(c) for c in parts):
            raise ValueError(
                "SERVER_CITIES must be a comma-separated list of city names"
            )
        return ",".join(dict.fromkeys(parts))
    if kind == "hostnames":
        val = raw.strip()
        if not val or val.lower() in ("none", "all", "default"):
            return ""
        parts = [h.strip(" \t").lower() for h in val.split(",")]
        if any(not h or not is_safe_hostname(h) for h in parts):
            raise ValueError(
                "SERVER_HOSTNAMES must be a comma-separated list of valid hostnames"
            )
        return ",".join(dict.fromkeys(parts))
    if kind == "wireguard_mtu":
        val = raw.strip()
        if not val or val.lower() in ("none", "default", "auto"):
            return ""
        return str(parse_wireguard_mtu(val))
    if kind == "finder_tag":
        val = raw.strip()
        if not val or val.lower() == "none":
            return ""
        return hooks.parse_finder_tag(val)
    if kind == "webhook_format":
        return hooks.parse_webhook_format(raw)
    if kind == "completion_timeout":
        return str(hooks.parse_completion_timeout(raw))
    if kind == "https_url":
        val = raw.strip()
        if not val:
            return ""
        if not val.startswith("https://") or len(val) <= len("https://"):
            raise ValueError(f"{key} must start with https://")
        if any(ch.isspace() or ch in ("$", "'", '"', "\\") for ch in val):
            raise ValueError(f"{key} contains unsupported characters")
        if not is_safe_https_echo_url(val):
            raise ValueError(
                f"{key} must be an https:// URL pointing to a public host"
            )
        return val
    if kind == "port":
        if not re.fullmatch(r"[1-9][0-9]{0,4}", raw) or int(raw) > 65535:
            raise ValueError(f"{key} must be an integer from 1 to 65535")
        if int(raw) in RESERVED_INTERNAL_PORTS:
            raise ValueError(
                f"{key} must not use reserved internal ports "
                f"({RESERVED_INTERNAL_PORTS_TEXT})"
            )
        return raw
    if kind == "proxy_port":
        return str(parse_proxy_port(raw.strip()))
    if kind == "stack_profile":
        val = raw.strip()
        if val not in STACK_PROFILES:
            raise ValueError("STACK_PROFILE must be 'full' or 'vpn-only'")
        return val
    if kind == "tracker_mode":
        val = raw.strip()
        if val not in TRACKER_MODES:
            raise ValueError("TRACKER_MODE must be 'public' or 'private'")
        return val
    if kind == "bool_flag":
        val = raw.strip().lower()
        if val in ("1", "on", "true", "yes"):
            return "1"
        if val in ("0", "off", "false", "no"):
            return "0"
        raise ValueError(f"{key} must be 0/off or 1/on")
    if kind == "pos_int":
        if not re.fullmatch(r"[1-9][0-9]*", raw):
            raise ValueError(f"{key} must be a positive integer")
        return raw
    if kind == "non_neg_int":
        if not re.fullmatch(r"0|[1-9][0-9]*", raw):
            raise ValueError(f"{key} must be a non-negative integer")
        return raw
    if kind == "exec_path":
        val = raw.strip()
        if not val:
            return ""
        p = Path(val).expanduser()
        if not p.is_absolute() or not p.is_file() or not os.access(p, os.X_OK):
            raise ValueError(f"{key} must be an absolute path to an executable")
        return str(p)
    if kind == "literal":
        val = raw.strip()
        if "'" in val:
            raise ValueError(f"{key} must not contain single quotes")
        return val
    if kind == "socks5_port":
        return str(parse_socks5_port(raw.strip()))
    if kind == "dns_resolvers":
        return parse_dns_resolvers(raw)
    if kind == "dns_block_toggle":
        low = raw.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return "on"
        if low in ("0", "false", "no", "off"):
            return "off"
        raise ValueError(f"{key} must be on or off")
    raise ValueError(f"unsupported config kind: {kind}")


def format_dotenv_line(key: str, value: str) -> str:
    """Single-line KEY=value assignment, quoted when the value needs it."""
    return format_dotenv_assignment(key, value)


def update_dotenv_keys(
    env_path: Path, updates: dict[str, str], removals: set[str]
) -> None:
    """Atomically set and remove .env keys, preserving all other lines."""
    update_dotenv_atomically(env_path, updates=updates, removals=removals)


def geoip_status(state_dir: Path, max_age_days: int) -> dict[str, Any]:
    """Presence, age in whole days, and freshness of the GeoIP database."""
    db_path = state_dir / "geoip/dbip-city-lite.mmdb"
    if not db_path.is_file():
        return {"exists": False, "age_days": None, "fresh": False}
    try:
        age_seconds = max(0.0, datetime.now(UTC).timestamp() - db_path.stat().st_mtime)
        age_days = int(age_seconds // 86400)
        fresh = geoip_is_fresh(db_path, max_age_days)
    except (OSError, ValueError):
        return {"exists": True, "age_days": None, "fresh": False}
    return {"exists": True, "age_days": age_days, "fresh": fresh}


def get_config_snapshot(state_dir: Path) -> dict[str, Any]:
    """Effective value and source (env or default) of every allowlisted setting.

    An unreadable .env falls back to defaults; also reports GeoIP database state.
    """
    env_path = state_dir / ".env"
    dotenv_raw: dict[str, str] = {}
    if env_path.is_file():
        with suppress(OSError, ValueError):
            dotenv_raw = parse_dotenv_raw(env_path)
    settings: dict[str, dict[str, Any]] = {}
    for key, spec in CONFIG_SPECS.items():
        raw_val: str | None = None
        if dotenv_raw:
            with suppress(ValueError):
                raw_val = dotenv_lookup(dotenv_raw, key)
        if raw_val is not None and raw_val != "":
            effective = raw_val
            source = "env"
        else:
            effective = spec["default"]
            source = "default"
        settings[key] = {
            "value": effective,
            "default": spec["default"],
            "source": source,
            "requires_stop": spec["requires_stop"],
            "requires_restart": spec["requires_restart"],
        }
    max_age_str = settings["GEOIP_DB_MAX_AGE_DAYS"]["value"]
    max_age = int(max_age_str) if max_age_str.isdigit() else 35
    return {
        "schema_version": SCHEMA_VERSION,
        "state_dir": str(state_dir),
        "local_tz": detect_local_timezone(),
        "geoip": geoip_status(state_dir, max_age),
        "settings": settings,
    }


def tracker_mode_transition_warnings(
    previous_mode: str,
    target_mode: str,
    *,
    loaded_torrents_count: int | None = None,
) -> list[str]:
    """Warnings explaining a tracker-mode switch and its effect on loaded torrents."""
    warnings: list[str] = []
    if target_mode == "private":
        warnings.append(
            "Switched qBittorrent to private-tracker mode: disabled trackers-sync, "
            "DHT, PeX, LSD, auto-trackers, and Anonymous Mode; cleared saved "
            "additional trackers; allowed encrypted or plaintext peers (0 or 1)."
        )
    else:
        warnings.append(
            "Switched qBittorrent to public-tracker mode: re-enabled trackers-sync, "
            "DHT, PeX, Anonymous Mode, and required peer encryption (1)."
        )
    if loaded_torrents_count is not None and loaded_torrents_count > 0:
        if target_mode == "public" and previous_mode == "private":
            warnings.append(
                f"{loaded_torrents_count} torrent(s) are currently loaded. "
                "Global DHT, PeX, and public tracker sync will turn back on while "
                "existing private torrents may remain loaded."
            )
        else:
            warnings.append(
                f"{loaded_torrents_count} torrent(s) are currently loaded. "
                "Existing torrents keep their saved trackers in .fastresume; "
                "newly added torrents will not receive public trackers."
            )
    elif target_mode == "public" and previous_mode == "private":
        warnings.append(
            "Existing torrents keep their saved trackers; global DHT, PeX, "
            "and public tracker sync will turn back on on next start."
        )
    else:
        warnings.append(
            "Existing torrents keep their saved trackers in .fastresume; "
            "only newly added torrents are guaranteed free of injected trackers."
        )
    return warnings
