"""qBittorrent settings: one table for startup and the running stack."""

from __future__ import annotations

import json
import os
import re
import sys
from contextlib import suppress
from pathlib import Path

from gluetun_stack.constants import (
    DEFAULT_TRACKER_MODE,
    RESERVED_INTERNAL_PORTS,
    TRACKER_MODES,
)
from gluetun_stack.fs_security import (
    atomic_write_in_dir,
    check_private_owner,
    open_dir_fd,
    open_runtime_directory,
    read_safe_bytes,
    read_safe_code_bytes,
    read_safe_text,
)
from gluetun_stack.text_sanitize import printable
from gluetun_stack.verb_args import expect_args, fail

MAX_QBT_CONFIG_BYTES = 1024 * 1024


ADDITIONAL_TRACKERS_URL_CACHE_REL = "qBittorrent/data/additional_trackers_from_url.txt"


# (qBittorrent.conf line required before startup, Web API preference, value
# required on the running stack). Either side may be None where it does not
# apply: `LocalHostAuth=false` is the bypass the port-forward hook needs, which
# is integration rather than a safety property, and the runtime-only keys are
# absent from the seed because their defaults are already safe.
QBT_SETTINGS: tuple[tuple[str | None, str | None, object], ...] = (
    ("Session\\AnonymousModeEnabled=true", "anonymous_mode", True),
    ("Session\\LSDEnabled=false", "lsd", False),
    # 1 is "require encryption": unencrypted peers are neither offered nor
    # accepted.
    ("Session\\Encryption=1", "encryption", 1),
    ("Connection\\NAT-PMP=false", None, None),
    ("Connection\\UPnP=false", "upnp", False),
    ("WebUI\\CSRFProtection=true", "web_ui_csrf_protection_enabled", True),
    (
        "WebUI\\ClickjackingProtection=true",
        "web_ui_clickjacking_protection_enabled",
        True,
    ),
    (
        "WebUI\\HostHeaderValidation=true",
        "web_ui_host_header_validation_enabled",
        True,
    ),
    ("WebUI\\LocalHostAuth=false", None, None),
    # The namespace-local bypass is deliberate; a subnet whitelist would extend
    # the same unauthenticated access to whatever that subnet covers.
    (
        "WebUI\\AuthSubnetWhitelistEnabled=false",
        "bypass_auth_subnet_whitelist_enabled",
        False,
    ),
    (None, "random_port", False),
    (None, "web_ui_upnp", False),
    (None, "web_ui_reverse_proxy_enabled", False),
    # "Run external program" turns Web API access into code execution in the
    # qBittorrent container, so neither trigger may be armed.
    (None, "autorun_enabled", False),
    (None, "autorun_on_torrent_added_enabled", False),
    # Protocol-level and proxy egress leak vectors: self-reported tracker IPs,
    # wildcard interface addresses that drop outgoing_interfaces across
    # reconnects, and external proxies that bypass VPN exit verification.
    (None, "announce_ip", ""),
    (None, "current_interface_address", ""),
    (None, "proxy_type", "None"),
)


QBT_LEGACY_UPNP_REMOVED_VERSION = 9


QBT_WEBUI_SECTION_MIGRATION_VERSION = 11


# Settings whose upstream qBittorrent compiled-in defaults fail live
# verification when omitted from an older profile. Startup backfills them
# only when completely absent; explicit unsafe values are always rejected.
QBT_UPGRADE_SAFE_DEFAULTS: tuple[tuple[str, str, str], ...] = (
    ("BitTorrent", "Session\\BlockPeersOnPrivilegedPorts", "true"),
    ("BitTorrent", "Session\\WebTorrentSTUNServer", ""),
)


# The names the Web UI answers to. qBittorrent's own default is "*", which would
# leave the Host check without effect: a website could point its own name at
# 127.0.0.1 and have the browser talk to qBittorrent. Quoted, because Qt ends an
# unquoted value at the semicolon.
QBT_WEBUI_NAMES = '"127.0.0.1;localhost"'


def _qt_unescape_ini_key(raw: str) -> str:
    if "%" in raw:
        if re.search(r"%(?![0-9A-Fa-f]{2})", raw):
            raise ValueError("malformed Qt escape")
        raw = re.sub(
            r"(?:%[0-9A-Fa-f]{2})+",
            lambda m: bytes.fromhex(m.group(0).replace("%", "")).decode("utf-8"),
            raw,
        )
    return re.sub(r"[\\/]+", r"\\", raw).strip("\\")


def _parse_qbt_config(
    config_text: str,
) -> tuple[dict[tuple[str, str], tuple[str, str]] | None, str | None]:
    import configparser

    for raw_line in config_text.splitlines():
        if (
            raw_line[:1] in (" ", "\t")
            and raw_line.strip()
            and not raw_line.lstrip().startswith((";", "#"))
        ):
            return (
                None,
                "qBittorrent configuration contains malformed or duplicate settings",
            )

    config = configparser.ConfigParser(
        interpolation=None,
        delimiters=("=",),
        default_section="",
        empty_lines_in_values=False,
    )
    config.optionxform = lambda optionstr: optionstr
    try:
        config.read_string(config_text)
    except configparser.Error:
        return (
            None,
            "qBittorrent configuration contains malformed or duplicate settings",
        )

    protected_sections = {
        name.lower(): name
        for name in (
            "BitTorrent",
            "Preferences",
            "Network",
            "AutoRun",
            "WebUI",
            "Meta",
        )
    }
    normalized: dict[tuple[str, str], tuple[str, str]] = {}
    for section in config.sections():
        try:
            sec_unescaped = _qt_unescape_ini_key(section).strip()
        except ValueError:
            return (
                None,
                "qBittorrent configuration contains malformed or duplicate settings",
            )
        sec_norm = sec_unescaped.lower()
        if not sec_norm:
            return (
                None,
                "qBittorrent configuration contains malformed or duplicate settings",
            )
        sec_root = sec_norm.split("\\", 1)[0]
        if sec_root in protected_sections and section != protected_sections[sec_root]:
            expected_sec = protected_sections[sec_root]
            return None, f"expected qBittorrent section [{expected_sec}]"
        for option, value in config.items(section):
            try:
                opt_norm = _qt_unescape_ini_key(option).strip().lower()
            except ValueError:
                if sec_norm in protected_sections or sec_norm == "general":
                    return (
                        None,
                        "qBittorrent configuration contains "
                        "malformed or duplicate settings",
                    )
                continue
            if not opt_norm:
                return (
                    None,
                    "qBittorrent configuration contains "
                    "malformed or duplicate settings",
                )
            if sec_norm == "general":
                opt_root = opt_norm.split("\\", 1)[0]
                if opt_root in protected_sections:
                    expected_sec = protected_sections[opt_root]
                    return None, f"expected qBittorrent section [{expected_sec}]"
            key_pair = (sec_norm, opt_norm)
            if key_pair in normalized:
                return (
                    None,
                    "qBittorrent configuration contains "
                    "malformed or duplicate settings",
                )
            normalized[key_pair] = (option, value)
    return normalized, None


def _extract_migration_version(
    normalized: dict[tuple[str, str], tuple[str, str]],
) -> int | None:
    meta_entry = normalized.get(("meta", "migrationversion"))
    if meta_entry is None:
        return 0
    raw_version = meta_entry[1].strip()
    if meta_entry[0] != "MigrationVersion" or not re.fullmatch(r"[0-9]+", raw_version):
        return None
    return int(raw_version)


def qbt_migration_version(config_text: str) -> int | None:
    """Return [Meta] MigrationVersion (0 when absent), or None if malformed."""
    normalized, error = _parse_qbt_config(config_text)
    if error is not None or normalized is None:
        return None
    return _extract_migration_version(normalized)


def qbt_password_configured(config_text: str) -> bool:
    """Return True when the effective WebUI PBKDF2 password hash is configured."""
    normalized, error = _parse_qbt_config(config_text)
    if error is not None or normalized is None:
        return False
    migration_version = _extract_migration_version(normalized)
    if migration_version is None:
        return False
    if migration_version >= QBT_WEBUI_SECTION_MIGRATION_VERSION:
        entry = normalized.get(("webui", "password_pbkdf2"))
        expected_key = "Password_PBKDF2"
    else:
        entry = normalized.get(("preferences", "webui\\password_pbkdf2"))
        expected_key = "WebUI\\Password_PBKDF2"
    if entry is None or entry[0] != expected_key:
        return False
    value = entry[1].strip().strip('"')
    return value.startswith("@ByteArray(") and value.endswith(")")


def _is_empty_qbt_string(raw: str) -> bool:
    stripped = raw.strip()
    return stripped in ("", '""')


def qbt_config_problems(
    config_text: str, *, tracker_mode: str = DEFAULT_TRACKER_MODE
) -> list[str]:
    """Violations of the required qBittorrent settings; empty means safe to start.

    Private mode additionally requires DHT, PeX, and added trackers off.
    Raises ValueError for an unknown tracker_mode.
    """
    if tracker_mode not in TRACKER_MODES:
        raise ValueError("TRACKER_MODE must be 'public' or 'private'")
    is_private = tracker_mode == "private"

    normalized, error = _parse_qbt_config(config_text)
    if error is not None or normalized is None:
        return [error or "qBittorrent configuration contains malformed settings"]

    migration_version = _extract_migration_version(normalized)
    if migration_version is None:
        return ["qBittorrent configuration contains malformed or duplicate settings"]
    legacy_upnp_removed = migration_version >= QBT_LEGACY_UPNP_REMOVED_VERSION
    webui_section_migrated = migration_version >= QBT_WEBUI_SECTION_MIGRATION_VERSION

    problems = []
    for line, _, _ in QBT_SETTINGS:
        if line is None:
            continue
        key, expected = line.split("=", 1)
        if key == "Connection\\UPnP" and legacy_upnp_removed:
            # qBittorrent 5.3+ (MigrationVersion >= 9) deletes the legacy
            # Preferences/Connection/UPnP key and relies on
            # [Network] PortForwardingEnabled=false, checked below.
            continue
        if is_private and key == "Session\\AnonymousModeEnabled":
            expected = "false"
        if is_private and key == "Session\\Encryption":
            entry = normalized.get(("bittorrent", key.lower()))
            if (
                entry is None
                or entry[0] != key
                or entry[1].strip() not in ("0", "1")
            ):
                problems.append(
                    "required qBittorrent setting must be 0 or 1 in private mode: "
                    "[BitTorrent] Session\\Encryption"
                )
            continue
        if key.startswith("Session\\"):
            section, expected_key = "BitTorrent", key
        elif key.startswith("WebUI\\") and webui_section_migrated:
            # qBittorrent 5.3+ (MigrationVersion >= 11) moves WebUI/* keys out
            # of [Preferences] into a top-level [WebUI] section.
            section, expected_key = "WebUI", key.split("\\", 1)[1]
        else:
            section, expected_key = "Preferences", key
        entry = normalized.get((section.lower(), expected_key.lower()))
        if entry is None or entry[0] != expected_key or entry[1] != expected:
            problems.append(
                f"required qBittorrent setting is missing: "
                f"[{section}] {expected_key}={expected}"
            )
        if key.startswith("WebUI\\"):
            alt_section, alt_key = (
                ("Preferences", key)
                if webui_section_migrated
                else ("WebUI", key.split("\\", 1)[1])
            )
            alt_entry = normalized.get((alt_section.lower(), alt_key.lower()))
            if alt_entry is not None and (
                alt_entry[0] != alt_key or alt_entry[1] != expected
            ):
                problems.append(
                    f"unsafe qBittorrent setting must be {expected}: "
                    f"[{alt_section}] {alt_key}"
                )
    if is_private:
        for req_key in (
            "Session\\DHTEnabled",
            "Session\\PeXEnabled",
            "Session\\AddTrackersEnabled",
        ):
            entry = normalized.get(("bittorrent", req_key.lower()))
            if entry is None or entry[0] != req_key or entry[1] != "false":
                problems.append(
                    f"required qBittorrent setting is missing: "
                    f"[BitTorrent] {req_key}=false"
                )
        for empty_key in (
            "Session\\AdditionalTrackers",
            "Session\\AdditionalTrackersURL",
        ):
            entry = normalized.get(("bittorrent", empty_key.lower()))
            if entry is not None and (
                entry[0] != empty_key or not _is_empty_qbt_string(entry[1])
            ):
                problems.append(
                    f"unsafe qBittorrent setting must be empty in private mode: "
                    f"[BitTorrent] {empty_key}"
                )
        legacy_trackers = normalized.get(("preferences", "bittorrent\\trackerslist"))
        if legacy_trackers is not None and (
            legacy_trackers[0] != "Bittorrent\\TrackersList"
            or not _is_empty_qbt_string(legacy_trackers[1])
        ):
            problems.append(
                "unsafe qBittorrent setting must be empty in private mode: "
                "[Preferences] Bittorrent\\TrackersList"
            )
    pf_entry = normalized.get(("network", "portforwardingenabled"))
    if (
        pf_entry is None
        or pf_entry[0] != "PortForwardingEnabled"
        or pf_entry[1] != "false"
    ):
        problems.append(
            "required qBittorrent setting is missing: "
            "[Network] PortForwardingEnabled=false"
        )
    iface_entry = normalized.get(("bittorrent", "session\\interface"))
    interface = (
        iface_entry[1]
        if iface_entry and iface_entry[0] == "Session\\Interface"
        else None
    )
    if interface not in ("lo", "tun0"):
        problems.append("qBittorrent must be bound to lo or tun0 before startup")
    for alt_sec, alt_iface_key, allowed_ifaces in (
        ("BitTorrent", "Session\\InterfaceName", ("", "lo", "tun0")),
        ("Preferences", "Connection\\Interface", ("lo", "tun0")),
    ):
        alt_iface = normalized.get((alt_sec.lower(), alt_iface_key.lower()))
        if alt_iface is not None and (
            alt_iface[0] != alt_iface_key or alt_iface[1] not in allowed_ifaces
        ):
            problems.append(
                f"unsafe qBittorrent interface setting: [{alt_sec}] {alt_iface_key}"
            )
    port_entry = normalized.get(("bittorrent", "session\\port"))
    if port_entry is not None:
        raw_port_val = port_entry[1].strip()
        if (
            port_entry[0] != "Session\\Port"
            or not re.fullmatch(r"0|[1-9][0-9]{0,4}", raw_port_val)
            or int(raw_port_val) > 65535
            or int(raw_port_val) in RESERVED_INTERNAL_PORTS
        ):
            problems.append(
                "unsafe qBittorrent listen port setting: [BitTorrent] Session\\Port"
            )
    legacy_enc = normalized.get(("preferences", "bittorrent\\encryption"))
    if legacy_enc is not None:
        allowed_legacy_enc = ("0", "1") if is_private else ("1",)
        if legacy_enc[0] != "Bittorrent\\Encryption" or (
            legacy_enc[1].strip() not in allowed_legacy_enc
        ):
            expected_desc = "0 or 1" if is_private else "1"
            problems.append(
                f"unsafe qBittorrent setting must be {expected_desc}: "
                "[Preferences] Bittorrent\\Encryption"
            )
    unsafe_false_keys: list[tuple[str, str]] = [
        ("WebUI", "UseUPnP"),
        ("WebUI", "ReverseProxySupportEnabled"),
        ("Preferences", "WebUI\\UseUPnP"),
        ("Preferences", "WebUI\\ReverseProxySupportEnabled"),
        ("Preferences", "AutoRun\\enabled"),
        ("Preferences", "AutoRun\\OnTorrentAdded\\Enabled"),
        ("Preferences", "AutoRun\\OnTorrentFinished\\Enabled"),
        ("AutoRun", "enabled"),
        ("AutoRun", "OnTorrentAdded\\Enabled"),
        ("AutoRun", "OnTorrentFinished\\Enabled"),
        ("Preferences", "Connection\\ResolvePeerHostNames"),
        ("Preferences", "Bittorrent\\LSD"),
        ("BitTorrent", "Session\\AddTrackersFromURLEnabled"),
    ]
    if is_private:
        unsafe_false_keys.extend(
            [
                ("Preferences", "Bittorrent\\DHT"),
                ("Preferences", "Bittorrent\\PeX"),
                ("Preferences", "Bittorrent\\AddTrackers"),
                ("Preferences", "Advanced\\AnonymousMode"),
            ]
        )
    if legacy_upnp_removed:
        unsafe_false_keys.append(("Preferences", "Connection\\UPnP"))
    for section, key in unsafe_false_keys:
        entry = normalized.get((section.lower(), key.lower()))
        if entry is not None and (
            entry[0] != key or entry[1].strip().lower() != "false"
        ):
            problems.append(
                f"unsafe qBittorrent setting must be false: [{section}] {key}"
            )
    for section, key in (
        ("BitTorrent", "Session\\AnnounceIP"),
        ("BitTorrent", "Session\\InterfaceAddress"),
        ("BitTorrent", "Session\\WebTorrentSTUNServer"),
        ("Preferences", "Connection\\InterfaceAddress"),
    ):
        entry = normalized.get((section.lower(), key.lower()))
        if entry is not None and (entry[0] != key or entry[1].strip() != ""):
            problems.append(
                f"unsafe qBittorrent setting must be empty: [{section}] {key}"
            )
    unsafe_true_keys: list[tuple[str, str]] = [
        ("BitTorrent", "Session\\SSRFMitigation"),
        ("BitTorrent", "Session\\ValidateHTTPSTrackerCertificate"),
        ("BitTorrent", "Session\\BlockPeersOnPrivilegedPorts"),
    ]
    if not is_private:
        unsafe_true_keys.append(("Preferences", "Advanced\\AnonymousMode"))
    for section, key in unsafe_true_keys:
        entry = normalized.get((section.lower(), key.lower()))
        if entry is not None and (
            entry[0] != key or entry[1].strip().lower() != "true"
        ):
            problems.append(
                f"unsafe qBittorrent setting must be true: [{section}] {key}"
            )
    for section, key in (
        ("Network", "Proxy\\Type"),
        ("Preferences", "Proxy\\Type"),
        ("Preferences", "Connection\\ProxyType"),
    ):
        entry = normalized.get((section.lower(), key.lower()))
        if entry is not None and (
            entry[0] != key
            or entry[1].strip().lower() not in ("", "none", "0", "-1")
        ):
            problems.append(
                f"unsafe qBittorrent setting must be None: [{section}] {key}"
            )
    for section, key in (
        ("WebUI", "ServerDomains"),
        ("Preferences", "WebUI\\ServerDomains"),
    ):
        entry = normalized.get((section.lower(), key.lower()))
        if entry is not None and (
            entry[0] != key or _has_wildcard_or_empty_domains(entry[1])
        ):
            problems.append(
                f"unsafe qBittorrent setting must name explicit hosts without "
                f"wildcards: [{section}] {key}"
            )
    return problems


def _has_wildcard_or_empty_domains(raw: str) -> bool:
    """True when ServerDomains / web_ui_domain_list is empty or wildcarded."""
    cleaned = raw.strip().strip('"').strip("'").strip()
    if not cleaned:
        return True
    return any(ch in cleaned for ch in ("*", "?", "[", "]"))


def _recover_interrupted_seed_link(directory: int, leaf: str, descriptor: int) -> None:
    """Clean up an orphaned temp link left if a prior seed install crashed."""
    import stat
    from contextlib import suppress

    info = os.fstat(descriptor)
    if info.st_nlink != 2:
        return
    pattern = re.compile(rf"\.{re.escape(leaf)}\.tmp-[0-9a-f]{{32}}\Z")
    for candidate in os.listdir(directory):
        if pattern.fullmatch(candidate) is None:
            continue
        try:
            cand_info = os.lstat(candidate, dir_fd=directory)
        except OSError:
            continue
        if (
            cand_info.st_dev == info.st_dev
            and cand_info.st_ino == info.st_ino
            and cand_info.st_uid == os.getuid()
            and stat.S_ISREG(cand_info.st_mode)
        ):
            with suppress(FileNotFoundError):
                os.unlink(candidate, dir_fd=directory)
            os.fsync(directory)
            break


def _read_qbt_config_fd(
    directory: int, name: str, descriptor: int
) -> bytes:
    with os.fdopen(descriptor, "rb") as handle:
        _recover_interrupted_seed_link(directory, name, handle.fileno())
        check_private_owner(os.fstat(handle.fileno()), regular=True)
        os.fchmod(handle.fileno(), 0o600)
        raw = handle.read(MAX_QBT_CONFIG_BYTES + 1)
        if len(raw) > MAX_QBT_CONFIG_BYTES:
            raise ValueError(
                f"qBittorrent configuration exceeds {MAX_QBT_CONFIG_BYTES} bytes"
            )
        return raw


def qbt_backfill_missing_defaults(
    config_text: str, *, tracker_mode: str = DEFAULT_TRACKER_MODE
) -> tuple[str, list[str]]:
    """Insert missing upgrade-required safety defaults without overwriting keys.

    The one value replaced is a Web UI name list with a wildcard, which is what
    qBittorrent itself writes when nobody has chosen one.
    """
    normalized, error = _parse_qbt_config(config_text)
    if error is not None or normalized is None:
        return config_text, []

    migrated = (
        _extract_migration_version(normalized) or 0
    ) >= QBT_WEBUI_SECTION_MIGRATION_VERSION
    names = (
        ("WebUI", "ServerDomains")
        if migrated
        else ("Preferences", "WebUI\\ServerDomains")
    )
    current = normalized.get((names[0].lower(), names[1].lower()))
    if current is not None and _has_wildcard_or_empty_domains(current[1]):
        # Strip only the active section's ServerDomains key.
        filtered: list[str] = []
        active_sec = ""
        target_sec = f"[{names[0]}]"
        target_key_lower = names[1].lower()
        for raw_line in config_text.splitlines():
            stripped = raw_line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                active_sec = stripped
                filtered.append(raw_line)
                continue
            if (
                active_sec.lower() == target_sec.lower()
                and "=" in raw_line
                and raw_line.split("=", 1)[0].strip().lower() == target_key_lower
            ):
                continue
            filtered.append(raw_line)
        config_text = "\n".join(filtered) + ("\n" if config_text.endswith("\n") else "")
        del normalized[(names[0].lower(), names[1].lower())]

    missing_by_section: dict[str, list[tuple[str, str]]] = {}
    added: list[str] = []
    for section, key, value in (*QBT_UPGRADE_SAFE_DEFAULTS, (*names, QBT_WEBUI_NAMES)):
        if (section.lower(), key.lower()) not in normalized:
            missing_by_section.setdefault(section, []).append((key, value))
            added.append(f"[{section}] {key}={value}")
    if not missing_by_section:
        return config_text, []

    lines = config_text.splitlines()
    output: list[str] = []
    pending_blanks: list[str] = []
    current_section: str | None = None
    inserted_sections: set[str] = set()

    def _flush_section_additions(section_name: str | None) -> None:
        if (
            section_name is not None
            and section_name in missing_by_section
            and section_name not in inserted_sections
        ):
            for key, value in missing_by_section[section_name]:
                output.append(f"{key}={value}")
            inserted_sections.add(section_name)

    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            _flush_section_additions(current_section)
            output.extend(pending_blanks)
            pending_blanks.clear()
            current_section = stripped[1:-1]
            output.append(raw)
            continue
        if not stripped:
            pending_blanks.append(raw)
            continue
        output.extend(pending_blanks)
        pending_blanks.clear()
        output.append(raw)

    _flush_section_additions(current_section)
    output.extend(pending_blanks)
    pending_blanks.clear()

    for section, items in missing_by_section.items():
        if section in inserted_sections:
            continue
        if output and output[-1] != "":
            output.append("")
        output.append(f"[{section}]")
        for key, value in items:
            output.append(f"{key}={value}")

    updated = "\n".join(output) + "\n"
    post_problems = qbt_config_problems(updated, tracker_mode=tracker_mode)
    if post_problems:
        raise ValueError(
            "backfilling hardened qBittorrent defaults failed validation: "
            + "; ".join(post_problems)
        )
    return updated, added


QBT_TRACKER_MODE_LEGACY_KEYS: frozenset[tuple[str, str]] = frozenset(
    {
        ("preferences", "bittorrent\\dht"),
        ("preferences", "bittorrent\\pex"),
        ("preferences", "bittorrent\\addtrackers"),
        ("preferences", "bittorrent\\trackerslist"),
        ("preferences", "advanced\\anonymousmode"),
        ("preferences", "bittorrent\\encryption"),
    }
)


def qbt_tracker_mode_settings(tracker_mode: str) -> list[tuple[str, str]]:
    """Return ordered [BitTorrent] key/value pairs owned by tracker_mode."""
    if tracker_mode not in TRACKER_MODES:
        raise ValueError("TRACKER_MODE must be 'public' or 'private'")
    if tracker_mode == "private":
        return [
            ("Session\\AddTrackersEnabled", "false"),
            ("Session\\AddTrackersFromURLEnabled", "false"),
            ("Session\\AdditionalTrackers", ""),
            ("Session\\AdditionalTrackersURL", ""),
            ("Session\\AnonymousModeEnabled", "false"),
            ("Session\\DHTEnabled", "false"),
            ("Session\\Encryption", "0"),
            ("Session\\LSDEnabled", "false"),
            ("Session\\PeXEnabled", "false"),
        ]
    return [
        ("Session\\AddTrackersEnabled", "false"),
        ("Session\\AddTrackersFromURLEnabled", "false"),
        ("Session\\AdditionalTrackers", ""),
        ("Session\\AdditionalTrackersURL", ""),
        ("Session\\AnonymousModeEnabled", "true"),
        ("Session\\DHTEnabled", "true"),
        ("Session\\Encryption", "1"),
        ("Session\\LSDEnabled", "false"),
        ("Session\\PeXEnabled", "true"),
    ]


def qbt_apply_tracker_mode_text(
    config_text: str, tracker_mode: str
) -> tuple[str, bool]:
    """Rewrite mode-owned keys in qBittorrent.conf text and drop legacy conflicts."""
    target_items = qbt_tracker_mode_settings(tracker_mode)
    target_map = {key.lower(): (key, value) for key, value in target_items}

    lines = config_text.splitlines()
    output: list[str] = []
    pending_blanks: list[str] = []
    current_section: str | None = None
    seen_bt_keys: set[str] = set()
    wrote_bt_section = False
    changed = False

    def _flush_missing_bt(section_name: str | None) -> None:
        nonlocal changed, wrote_bt_section
        if section_name is None or section_name.lower() != "bittorrent":
            return
        wrote_bt_section = True
        for key, value in target_items:
            if key.lower() not in seen_bt_keys:
                output.append(f"{key}={value}")
                seen_bt_keys.add(key.lower())
                changed = True

    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            _flush_missing_bt(current_section)
            output.extend(pending_blanks)
            pending_blanks.clear()
            current_section = stripped[1:-1]
            output.append(raw)
            continue
        if not stripped:
            pending_blanks.append(raw)
            continue
        if (
            current_section is not None
            and not stripped.startswith((";", "#"))
            and "=" in raw
        ):
            raw_key, _ = raw.split("=", 1)
            sec_norm = current_section.lower()
            try:
                key_norm = _qt_unescape_ini_key(raw_key).strip().lower()
            except ValueError:
                key_norm = raw_key.strip().lower()
            if (sec_norm, key_norm) in QBT_TRACKER_MODE_LEGACY_KEYS:
                changed = True
                continue
            if sec_norm == "bittorrent" and key_norm in target_map:
                if key_norm in seen_bt_keys:
                    changed = True
                    continue
                canonical_key, target_val = target_map[key_norm]
                seen_bt_keys.add(key_norm)
                new_line = f"{canonical_key}={target_val}"
                if raw != new_line:
                    changed = True
                output.extend(pending_blanks)
                pending_blanks.clear()
                output.append(new_line)
                continue
        output.extend(pending_blanks)
        pending_blanks.clear()
        output.append(raw)

    _flush_missing_bt(current_section)
    output.extend(pending_blanks)
    pending_blanks.clear()

    if not wrote_bt_section:
        if output and output[-1] != "":
            output.append("")
        output.append("[BitTorrent]")
        for key, value in target_items:
            output.append(f"{key}={value}")
        changed = True

    updated = "\n".join(output) + "\n"
    if not changed and config_text == updated:
        return config_text, False
    post_problems = qbt_config_problems(updated, tracker_mode=tracker_mode)
    if post_problems:
        raise ValueError(
            f"updating qBittorrent tracker mode to {tracker_mode} failed validation: "
            + "; ".join(post_problems)
        )
    return updated, changed


def qbt_url_trackers_cache_problem(config_root: Path) -> str | None:
    """Return an error if additional_trackers_from_url.txt is non-empty or unsafe."""
    from pathlib import Path as _Path

    rel = _Path(ADDITIONAL_TRACKERS_URL_CACHE_REL)
    parent_parts = rel.parts[:-1]
    leaf = rel.name
    try:
        current = open_dir_fd(config_root)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"could not inspect {ADDITIONAL_TRACKERS_URL_CACHE_REL}: {exc}"
    try:
        for part in parent_parts:
            try:
                nxt = open_dir_fd(part, parent=current)
            except FileNotFoundError:
                return None
            except OSError as exc:
                return f"could not inspect {ADDITIONAL_TRACKERS_URL_CACHE_REL}: {exc}"
            os.close(current)
            current = nxt
        try:
            descriptor = os.open(
                leaf,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=current,
            )
        except FileNotFoundError:
            return None
        except OSError as exc:
            return f"unsafe {ADDITIONAL_TRACKERS_URL_CACHE_REL}: {exc}"
        with os.fdopen(descriptor, "rb") as handle:
            info = os.fstat(handle.fileno())
            try:
                check_private_owner(info, regular=True)
            except (OSError, ValueError) as exc:
                return f"unsafe {ADDITIONAL_TRACKERS_URL_CACHE_REL}: {exc}"
            content = handle.read(64)
            if content.strip():
                return (
                    f"stale tracker URL cache file must be removed in private mode: "
                    f"{ADDITIONAL_TRACKERS_URL_CACHE_REL}"
                )
        return None
    finally:
        os.close(current)


def _remove_url_trackers_cache(config_root: Path) -> bool:
    """Unlink additional_trackers_from_url.txt if present; return True if removed."""
    from contextlib import suppress
    from pathlib import Path as _Path

    rel = _Path(ADDITIONAL_TRACKERS_URL_CACHE_REL)
    parent_parts = rel.parts[:-1]
    leaf = rel.name
    try:
        current = open_dir_fd(config_root)
    except FileNotFoundError:
        return False
    try:
        for part in parent_parts:
            try:
                nxt = open_dir_fd(part, parent=current)
            except FileNotFoundError:
                return False
            os.close(current)
            current = nxt
        try:
            os.unlink(leaf, dir_fd=current)
        except FileNotFoundError:
            return False
        else:
            with suppress(OSError):
                os.fsync(current)
            return True
    finally:
        os.close(current)


def qbt_sync_tracker_mode(config_root: Path, tracker_mode: str) -> str:
    """Atomically reconcile qBittorrent.conf (and _new.conf) to tracker_mode.

    Must only be called while qBittorrent is stopped.
    """
    from pathlib import Path as _Path

    if tracker_mode not in TRACKER_MODES:
        raise ValueError("TRACKER_MODE must be 'public' or 'private'")

    rel_dir = _Path("qBittorrent/config")
    updated_any = False
    found_any = False
    try:
        current = open_dir_fd(config_root)
    except FileNotFoundError:
        if tracker_mode == "private":
            _remove_url_trackers_cache(config_root)
        return "missing"
    try:
        for part in rel_dir.parts:
            try:
                nxt = open_dir_fd(part, parent=current)
            except FileNotFoundError:
                if tracker_mode == "private":
                    _remove_url_trackers_cache(config_root)
                return "missing"
            os.close(current)
            current = nxt

        for leaf, allow_empty in (
            ("qBittorrent.conf", False),
            ("qBittorrent_new.conf", True),
        ):
            try:
                descriptor = os.open(
                    leaf,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=current,
                )
            except FileNotFoundError:
                continue
            raw = _read_qbt_config_fd(current, leaf, descriptor)
            if allow_empty and not raw.strip():
                continue
            found_any = True
            text = raw.decode("utf-8")
            updated_text, changed = qbt_apply_tracker_mode_text(text, tracker_mode)
            if changed:
                atomic_write_in_dir(
                    current,
                    leaf,
                    updated_text.encode("utf-8"),
                    check_existing_owner=False,
                )
                updated_any = True
    finally:
        os.close(current)

    if tracker_mode == "private" and _remove_url_trackers_cache(config_root):
        updated_any = True

    if not found_any:
        return "updated" if updated_any else "missing"
    return "updated" if updated_any else "unchanged"


def prepare_qbt_config_action(
    root: Path,
    relative_path: Path,
    seed: Path,
    *,
    backfill_missing: bool = False,
    tracker_mode: str = DEFAULT_TRACKER_MODE,
) -> tuple[str, list[str]]:
    """Safely install seed if missing, enforce 0600, and validate settings."""
    import secrets
    from contextlib import suppress
    from pathlib import Path as _Path

    if tracker_mode not in TRACKER_MODES:
        raise ValueError("TRACKER_MODE must be 'public' or 'private'")

    if (
        relative_path.is_absolute()
        or ".." in relative_path.parts
        or not relative_path.name
        or relative_path.name in (".", "..")
    ):
        raise ValueError("invalid qBittorrent configuration relative path")
    cwd = _Path.cwd()
    rel_root: tuple[str, ...] | None = None
    if not root.is_absolute():
        rel_root = root.parts
    elif root.is_relative_to(cwd):
        rel_root = root.relative_to(cwd).parts
    if rel_root is None:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        current = open_runtime_directory(root)
        os.fchmod(current, 0o700)
    else:
        if ".." in rel_root:
            raise ValueError("parent traversal is not allowed")
        current = open_dir_fd(".")
        try:
            for part in rel_root:
                if part == ".":
                    continue
                with suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=current)
                nxt = open_dir_fd(part, parent=current)
                os.fchmod(nxt, 0o700)
                os.close(current)
                current = nxt
        except BaseException:
            os.close(current)
            raise
    try:
        for part in relative_path.parent.parts:
            if part == ".":
                continue
            with suppress(FileExistsError):
                os.mkdir(part, 0o700, dir_fd=current)
            nxt = open_dir_fd(part, parent=current)
            os.fchmod(nxt, 0o700)
            os.close(current)
            current = nxt
        installed = False
        leaf = relative_path.name
        try:
            descriptor = os.open(
                leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=current
            )
        except FileNotFoundError:
            seed_bytes = read_safe_code_bytes(seed, max_bytes=MAX_QBT_CONFIG_BYTES)
            seed_text = seed_bytes.decode("utf-8")
            if tracker_mode == "private":
                seed_text, _ = qbt_apply_tracker_mode_text(seed_text, "private")
                seed_bytes = seed_text.encode("utf-8")
            seed_problems = qbt_config_problems(
                seed_text, tracker_mode=tracker_mode
            )
            if seed_problems:
                return "", seed_problems
            temp_name = f".{leaf}.tmp-{secrets.token_hex(16)}"
            write_fd = os.open(
                temp_name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=current,
            )
            try:
                with os.fdopen(write_fd, "wb") as out:
                    os.fchmod(out.fileno(), 0o600)
                    out.write(seed_bytes)
                    out.flush()
                    os.fsync(out.fileno())
                try:
                    os.link(temp_name, leaf, src_dir_fd=current, dst_dir_fd=current)
                except FileExistsError:
                    installed = False
                else:
                    installed = True
            finally:
                with suppress(FileNotFoundError):
                    os.unlink(temp_name, dir_fd=current)
                os.fsync(current)
            descriptor = os.open(
                leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=current
            )
        raw = _read_qbt_config_fd(current, leaf, descriptor)
        config_text = raw.decode("utf-8")
        problems = qbt_config_problems(config_text, tracker_mode=tracker_mode)

        new_leaf = f"{_Path(leaf).stem}_new{_Path(leaf).suffix}"
        new_text: str | None = None
        try:
            new_fd = os.open(
                new_leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=current
            )
        except FileNotFoundError:
            new_fd = None
        if new_fd is not None:
            new_raw = _read_qbt_config_fd(current, new_leaf, new_fd)
            if new_raw.strip():
                try:
                    new_text = new_raw.decode("utf-8")
                except UnicodeDecodeError as exc:
                    problems.append(
                        f"{new_leaf}: configuration is not valid UTF-8: {exc}"
                    )
                else:
                    for problem in qbt_config_problems(
                        new_text, tracker_mode=tracker_mode
                    ):
                        problems.append(f"{new_leaf}: {problem}")

        if tracker_mode == "private":
            cache_problem = qbt_url_trackers_cache_problem(root)
            if cache_problem is not None:
                problems.append(cache_problem)

        migrated = False
        if backfill_missing and not installed:
            updated_text, added = qbt_backfill_missing_defaults(
                config_text, tracker_mode=tracker_mode
            )
            post_main_problems = (
                qbt_config_problems(updated_text, tracker_mode=tracker_mode)
                if added
                else problems
            )
            post_new_problems: list[str] = []
            updated_new = new_text
            new_added: list[str] = []
            if new_text is not None:
                updated_new, new_added = qbt_backfill_missing_defaults(
                    new_text, tracker_mode=tracker_mode
                )
                if new_added:
                    post_new_problems = [
                        f"{new_leaf}: {p}"
                        for p in qbt_config_problems(
                            updated_new, tracker_mode=tracker_mode
                        )
                    ]
                else:
                    post_new_problems = [
                        f"{new_leaf}: {p}"
                        for p in qbt_config_problems(
                            new_text, tracker_mode=tracker_mode
                        )
                    ]
            post_all = list(post_main_problems) + post_new_problems
            if tracker_mode == "private":
                cache_problem = qbt_url_trackers_cache_problem(root)
                if cache_problem is not None:
                    post_all.append(cache_problem)
            if not post_all:
                if added:
                    atomic_write_in_dir(
                        current,
                        leaf,
                        updated_text.encode("utf-8"),
                        check_existing_owner=False,
                    )
                    migrated = True
                if new_text is not None and new_added and updated_new is not None:
                    atomic_write_in_dir(
                        current,
                        new_leaf,
                        updated_new.encode("utf-8"),
                        check_existing_owner=False,
                    )
                    migrated = True
                problems = []

        action = "installed" if installed else ("migrated" if migrated else "")
        return action, problems
    finally:
        os.close(current)


def qbt_prepare_config(
    root: Path,
    relative_path: Path,
    seed: Path,
    *,
    backfill_missing: bool = False,
    tracker_mode: str = DEFAULT_TRACKER_MODE,
) -> tuple[bool, list[str]]:
    """Safely install seed if missing, enforce 0600, and validate settings."""
    action, problems = prepare_qbt_config_action(
        root,
        relative_path,
        seed,
        backfill_missing=backfill_missing,
        tracker_mode=tracker_mode,
    )
    return action == "installed", problems


WATCHED_FOLDERS_MAX_BYTES = 262144


WATCHED_FOLDERS_KEY = "/watch"


WATCHED_FOLDERS_ENTRY: dict[str, object] = {
    "add_torrent_params": {
        "save_path": "/downloads",
        "use_auto_tmm": False,
    },
    "recursive": False,
}


def qbt_sync_watched_folders(config_root: Path, enabled: bool) -> str:
    """Safely upsert or remove /watch in qBittorrent's watched_folders.json.

    Must only be called while qBittorrent is stopped so shutdown does not
    overwrite the updated file.
    """
    from pathlib import Path as _Path

    rel = _Path("qBittorrent/config/watched_folders.json")
    parent_parts = rel.parts[:-1]
    leaf = rel.name

    current = open_dir_fd(config_root)
    try:
        for part in parent_parts:
            try:
                nxt = open_dir_fd(part, parent=current)
            except FileNotFoundError:
                if not enabled:
                    return "unchanged"
                os.mkdir(part, 0o700, dir_fd=current)
                nxt = open_dir_fd(part, parent=current)
            os.close(current)
            current = nxt

        try:
            descriptor = os.open(
                leaf,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=current,
            )
        except FileNotFoundError:
            if not enabled:
                return "unchanged"
            data: dict[str, object] = {}
        else:
            with os.fdopen(descriptor, "rb") as handle:
                check_private_owner(os.fstat(handle.fileno()), regular=True)
                raw = handle.read(WATCHED_FOLDERS_MAX_BYTES + 1)
            if len(raw) > WATCHED_FOLDERS_MAX_BYTES:
                raise ValueError("watched_folders.json exceeds size limit")
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise ValueError(
                    f"watched_folders.json is not valid JSON: {exc}"
                ) from exc
            if not isinstance(parsed, dict):
                raise TypeError("watched_folders.json must be a JSON object")
            data = parsed

        if enabled:
            existing = data.get(WATCHED_FOLDERS_KEY)
            if existing == WATCHED_FOLDERS_ENTRY:
                return "unchanged"
            data[WATCHED_FOLDERS_KEY] = WATCHED_FOLDERS_ENTRY
            payload = (json.dumps(data, indent=4, sort_keys=True) + "\n").encode(
                "utf-8"
            )
            atomic_write_in_dir(current, leaf, payload, check_existing_owner=False)
            return "updated"

        if WATCHED_FOLDERS_KEY not in data:
            return "unchanged"
        data.pop(WATCHED_FOLDERS_KEY, None)
        payload = (json.dumps(data, indent=4, sort_keys=True) + "\n").encode("utf-8")
        atomic_write_in_dir(current, leaf, payload, check_existing_owner=False)
        return "removed"
    finally:
        os.close(current)


def same_value(actual: object, expected: object) -> bool:
    """Equality that also requires identical types, so True never matches 1."""
    # bool is an int subclass; `True == 1` must not satisfy an encryption check.
    return type(actual) is type(expected) and actual == expected


class PreferencesError(ValueError):
    """The preferences document could not be interpreted."""


def evaluate_preferences(
    preferences: object, *, tracker_mode: str = DEFAULT_TRACKER_MODE
) -> tuple[list[str], list[str]]:
    """Returns (fields, violations) for the running qBittorrent.

    fields: interface, listen port, tracker addition enabled, tracker count.
    violations: one line per safety setting that differs from QBT_SETTINGS
    and tracker_mode policy.
    """
    if tracker_mode not in TRACKER_MODES:
        raise ValueError("TRACKER_MODE must be 'public' or 'private'")
    is_private = tracker_mode == "private"
    if not isinstance(preferences, dict):
        raise PreferencesError("preferences are not a JSON object")
    violations: list[str] = []
    missing: list[str] = []
    for required_key in ("current_network_interface", "listen_port"):
        if required_key not in preferences:
            missing.append(required_key)
    raw_iface = preferences.get("current_network_interface")
    raw_port = preferences.get("listen_port")
    has_iface = "current_network_interface" in preferences
    has_port = "listen_port" in preferences
    # qBittorrent reports random_port as `port == 0`, so the parked binding the
    # port-forward down command requests (lo, port 0) always reads as random.
    # When either field is absent and the present field does not rule out
    # parking, random_port=true remains indeterminate rather than a violation.
    definitely_parked = raw_iface == "lo" and same_value(raw_port, 0)
    possibly_parked = (not has_iface or raw_iface == "lo") and (
        not has_port or same_value(raw_port, 0)
    )
    for _, key, expected in QBT_SETTINGS:
        if key is None:
            continue
        if key not in preferences:
            missing.append(key)
            continue
        if is_private and key == "anonymous_mode":
            expected = False
        if is_private and key == "encryption":
            actual_enc = preferences[key]
            if not (same_value(actual_enc, 0) or same_value(actual_enc, 1)):
                violations.append(
                    "qBittorrent preference encryption has an unsafe value in "
                    "private mode, expected 0 or 1"
                )
            continue
        if key == "random_port":
            if definitely_parked:
                continue
            if possibly_parked and same_value(preferences[key], True):
                continue
        if key == "proxy_type" and (
            same_value(preferences[key], "None") or same_value(preferences[key], 0)
        ):
            continue
        if not same_value(preferences[key], expected):
            violations.append(
                f"qBittorrent preference {key} has an unsafe value, "
                f"expected {json.dumps(expected)}"
            )
    if "web_ui_domain_list" not in preferences:
        missing.append("web_ui_domain_list")
    elif _has_wildcard_or_empty_domains(str(preferences["web_ui_domain_list"])):
        violations.append(
            "qBittorrent preference web_ui_domain_list must name explicit hosts "
            'without wildcards, expected "127.0.0.1;localhost"'
        )
    if is_private:
        for priv_false_key in ("dht", "pex", "add_trackers_enabled"):
            if priv_false_key not in preferences:
                missing.append(priv_false_key)
                continue
            if not same_value(preferences[priv_false_key], False):
                violations.append(
                    f"qBittorrent preference {priv_false_key} has an unsafe value "
                    "in private mode, expected false"
                )
        if "add_trackers" not in preferences:
            missing.append("add_trackers")
        elif (
            not isinstance(preferences["add_trackers"], str)
            or preferences["add_trackers"].strip() != ""
        ):
            violations.append(
                "qBittorrent preference add_trackers must be empty in private mode"
            )
        for priv_empty_opt_key in ("add_trackers_url", "add_trackers_url_list"):
            if priv_empty_opt_key in preferences and (
                not isinstance(preferences[priv_empty_opt_key], str)
                or preferences[priv_empty_opt_key].strip() != ""
            ):
                violations.append(
                    f"qBittorrent preference {priv_empty_opt_key} must be empty "
                    "in private mode"
                )
    for optional_true_key in (
        "ssrf_mitigation",
        "validate_https_tracker_certificate",
        "block_peers_on_privileged_ports",
    ):
        if optional_true_key in preferences and not same_value(
            preferences[optional_true_key], True
        ):
            violations.append(
                f"qBittorrent preference {optional_true_key} has an unsafe value, "
                "expected true"
            )
    for optional_false_key in (
        "resolve_peer_hostnames",
        "autorun_on_torrent_finished_enabled",
        "add_trackers_from_url_enabled",
    ):
        if optional_false_key in preferences and not same_value(
            preferences[optional_false_key], False
        ):
            violations.append(
                f"qBittorrent preference {optional_false_key} has an unsafe value, "
                "expected false"
            )
    if "webtorrent_stun_server" in preferences and not same_value(
        preferences["webtorrent_stun_server"], ""
    ):
        violations.append(
            "qBittorrent preference webtorrent_stun_server has an unsafe value, "
            'expected ""'
        )
    if has_iface and raw_iface not in ("tun0", "lo"):
        violations.append(
            "qBittorrent preference current_network_interface has an unsafe value, "
            "expected 'tun0' or 'lo'"
        )
    if (
        has_port
        and not (definitely_parked or (not has_iface and same_value(raw_port, 0)))
        and (
            type(raw_port) is not int
            or not 1 <= raw_port <= 65535
            or raw_port in RESERVED_INTERNAL_PORTS
        )
    ):
        violations.append(
            "qBittorrent preference listen_port has an invalid port, "
            "expected non-reserved integer 1..65535 or 0 while parked"
        )
    if missing and not violations:
        raise PreferencesError(f"preference {missing[0]!r} is missing")
    trackers = preferences.get("add_trackers", "")
    fields = [
        printable(preferences.get("current_network_interface", "")),
        printable(preferences.get("listen_port", "")),
        printable(str(preferences.get("add_trackers_enabled", "")).lower()),
        str(len(trackers.splitlines()) if isinstance(trackers, str) else -1),
    ]
    return fields, violations


QBT_CONFIG_ROOT = Path("qbittorrent/config")


QBT_CONFIG_REL = Path("qBittorrent/config/qBittorrent.conf")


QBT_CONFIG_FULL = QBT_CONFIG_ROOT / QBT_CONFIG_REL


def snapshot_qbt_config_files(state_dir: Path) -> dict[str, bytes | None]:
    """Bytes of qBittorrent.conf and qBittorrent_new.conf; None marks an absent file."""
    config_dir = state_dir / QBT_CONFIG_ROOT / "qBittorrent/config"
    snapshot: dict[str, bytes | None] = {}
    for name in ("qBittorrent.conf", "qBittorrent_new.conf"):
        path = config_dir / name
        if not path.exists() and not path.is_symlink():
            snapshot[name] = None
            continue
        snapshot[name] = read_safe_bytes(
            path, max_bytes=MAX_QBT_CONFIG_BYTES
        )
    return snapshot


def restore_qbt_config_files(
    state_dir: Path, snapshot: dict[str, bytes | None]
) -> bool:
    """Atomically restore a snapshot, deleting files it lacked; False on failure."""
    config_dir = state_dir / QBT_CONFIG_ROOT / "qBittorrent/config"
    if not config_dir.is_dir() or config_dir.is_symlink():
        return False
    try:
        dir_fd = open_dir_fd(config_dir)
    except (OSError, ValueError):
        return False
    try:
        for name, data in snapshot.items():
            if data is None:
                with suppress(FileNotFoundError):
                    os.unlink(name, dir_fd=dir_fd)
            else:
                atomic_write_in_dir(
                    dir_fd, name, data, check_existing_owner=False
                )
    except (OSError, ValueError):
        return False
    else:
        return True
    finally:
        os.close(dir_fd)


def verb_qbt_config(raw: list[str]) -> int:
    """`qbt-config [OPTIONS] FILE`: print qBittorrent.conf problems."""
    import errno

    clean = list(raw)
    optional = False
    allow_empty = False
    tracker_mode = DEFAULT_TRACKER_MODE
    config_root: Path | None = None
    while clean and clean[0] in (
        "--optional",
        "--allow-empty",
        "--tracker-mode",
        "--config-root",
    ):
        opt = clean.pop(0)
        if opt == "--optional":
            optional = True
        elif opt == "--allow-empty":
            allow_empty = True
        elif opt == "--tracker-mode":
            if not clean:
                raise ValueError("--tracker-mode requires a value")
            tracker_mode = clean.pop(0)
        else:
            if not clean:
                raise ValueError("--config-root requires a path")
            config_root = Path(clean.pop(0))
    (file_arg,) = expect_args("qbt-config", clean, 1)
    try:
        config_text = read_safe_text(
            Path(file_arg), max_bytes=MAX_QBT_CONFIG_BYTES
        )
    except FileNotFoundError:
        if optional:
            if tracker_mode == "private" and config_root is not None:
                cache_problem = qbt_url_trackers_cache_problem(config_root)
                if cache_problem is not None:
                    print(cache_problem, file=sys.stderr)
                    return 1
            return 0
        raise
    except UnicodeDecodeError as exc:
        return fail(f"qBittorrent configuration is not valid UTF-8: {exc}")
    except OSError as exc:
        if optional and exc.errno not in (errno.ELOOP, errno.ENOTDIR):
            return fail(f"could not read qBittorrent configuration: {exc}", 2)
        raise
    if allow_empty and not config_text.strip():
        return 0
    problems = qbt_config_problems(config_text, tracker_mode=tracker_mode)
    if tracker_mode == "private" and config_root is not None:
        cache_problem = qbt_url_trackers_cache_problem(config_root)
        if cache_problem is not None:
            problems.append(cache_problem)
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


def verb_qbt_prepare_config(raw: list[str]) -> int:
    """`qbt-prepare-config [OPTIONS] ROOT REL SEED`: seed or repair the config."""
    clean = list(raw)
    backfill_missing = False
    tracker_mode = DEFAULT_TRACKER_MODE
    while clean and clean[0] in ("--backfill-missing", "--tracker-mode"):
        opt = clean.pop(0)
        if opt == "--backfill-missing":
            backfill_missing = True
        else:
            if not clean:
                raise ValueError("--tracker-mode requires a value")
            tracker_mode = clean.pop(0)
    root_arg, rel_arg, seed_arg = expect_args("qbt-prepare-config", clean, 3)
    try:
        action, problems = prepare_qbt_config_action(
            Path(root_arg),
            Path(rel_arg),
            Path(seed_arg),
            backfill_missing=backfill_missing,
            tracker_mode=tracker_mode,
        )
    except UnicodeDecodeError as exc:
        return fail(f"qBittorrent configuration is not valid UTF-8: {exc}")
    if action:
        print(action)
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


def verb_qbt_sync_watched_folders(raw: list[str]) -> int:
    """`qbt-sync-watched-folders --enabled|--disabled ROOT`: sync /watch."""
    clean = list(raw)
    watch_flag: bool | None = None
    while clean and clean[0] in ("--enabled", "--disabled"):
        opt = clean.pop(0)
        watch_flag = opt == "--enabled"
    if watch_flag is None:
        raise ValueError(
            "qbt-sync-watched-folders requires --enabled or --disabled"
        )
    (root_arg,) = expect_args("qbt-sync-watched-folders", clean, 1)
    print(qbt_sync_watched_folders(Path(root_arg), watch_flag))
    return 0


def verb_qbt_preferences(raw: list[str]) -> int:
    """`qbt-preferences [--tracker-mode M]`: check stdin's preferences."""
    clean = list(raw)
    tracker_mode = DEFAULT_TRACKER_MODE
    while clean and clean[0] == "--tracker-mode":
        clean.pop(0)
        if not clean:
            raise ValueError("--tracker-mode requires a value")
        tracker_mode = clean.pop(0)
    expect_args("qbt-preferences", clean, 0)
    try:
        fields, violations = evaluate_preferences(
            json.load(sys.stdin), tracker_mode=tracker_mode
        )
    except (PreferencesError, ValueError, RecursionError) as exc:
        return fail(str(exc), 2)
    print("\n".join(fields + violations))
    return 0
