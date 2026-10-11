"""Parsers and rule tables shared by the stack's shell entry points.

Everything here was previously embedded in the shell scripts as heredocs, out
of reach of the linter and testable only end to end. Each subcommand keeps the
exit-status contract its caller relies on; the shell decides what a status
means for the stack. Run as ``python3 lib/stack_helpers.py <subcommand>``.

This module is also the single source for rules that more than one script
enforces: the country-label grammar, Gluetun catalog compatibility, and the
qBittorrent settings checked both at startup and on the running stack.
"""

from __future__ import annotations

import argparse
import fcntl
import gzip
import ipaddress
import json
import os
import re
import secrets
import socket
import stat
import sys
import time
import unicodedata
from contextlib import suppress
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# --------------------------------------------------------------------------
# Country labels and the Gluetun Proton catalog
# --------------------------------------------------------------------------

# Labels end up unquoted in .env and in Gluetun's SERVER_COUNTRIES, so the
# grammar excludes everything dotenv or a comma-separated list would interpret.
COUNTRY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .()'&-]{0,79}\Z")
VPN_MODES = ("port-forwarding", "secure-core", "port-forwarding-off")


class CatalogError(Exception):
    """The Gluetun server catalog is missing or unusable."""


def is_safe_country_name(value: str) -> bool:
    """Accepts country labels that are safe in the comma-separated dotenv value."""
    return value == value.strip() and COUNTRY_NAME.fullmatch(value) is not None


def split_countries(value: str) -> list[str]:
    """Splits a SERVER_COUNTRIES value, tolerating spaces around each label."""
    return list(
        dict.fromkeys(
            country.strip() for country in value.split(",") if country.strip()
        )
    )


def is_compatible(server: dict[str, Any], mode: str) -> bool:
    if server.get("vpn") != "wireguard":
        return False
    if mode == "port-forwarding":
        return server.get("port_forward") is True
    if mode == "secure-core":
        return server.get("secure_core") is True
    return True


def load_servers(catalog_path: Path) -> list[Any]:
    try:
        raw = catalog_path.read_text()
    except FileNotFoundError:
        raise CatalogError(
            f"{catalog_path} does not exist yet. Gluetun writes it on startup; "
            "run ./start-stack.sh once without --interactive, then retry."
        ) from None
    except OSError as exc:
        raise CatalogError(f"{catalog_path} could not be read: {exc}") from None
    try:
        servers = json.loads(raw)["servers"]
    except (KeyError, TypeError, ValueError) as exc:
        raise CatalogError(
            f"{catalog_path} is not a Gluetun server catalog: {exc}"
        ) from None
    if not isinstance(servers, list):
        raise CatalogError(f"{catalog_path} contains no server list")
    return servers


def countries_from_catalog(catalog_path: Path, mode: str) -> list[str]:
    """Reads the countries Gluetun can currently reach in the requested mode.

    The catalog is the only source of truth here on purpose: a hardcoded copy
    silently goes stale as Proton's fleet changes, and offering a country that
    Gluetun cannot match produces a stack that never connects.
    """
    countries = set()
    for server in load_servers(catalog_path):
        if not isinstance(server, dict) or not is_compatible(server, mode):
            continue
        country = server.get("country")
        if not isinstance(country, str) or not country:
            continue
        if not is_safe_country_name(country):
            raise CatalogError(f"{catalog_path} contains an invalid country name")
        countries.add(country)
    if not countries:
        raise CatalogError(
            f"{catalog_path} lists no WireGuard server compatible with {mode} mode"
        )
    return sorted(countries)


def printable(value: object) -> str:
    """Strips control characters from text that originates outside the host.

    Catalog and GeoIP strings are written by a container or downloaded, and are
    printed to the operator's terminal; an escape sequence there must not be
    able to rewrite what the terminal shows.
    """
    text = value if isinstance(value, str) else str(value)
    return "".join(
        character
        for character in text
        if not unicodedata.category(character).startswith("C")
    )


def proton_server(catalog_path: Path, address: str) -> tuple[str, str] | None:
    """Country and server name for an address in the catalog, if listed."""
    for server in load_servers(catalog_path):
        if not isinstance(server, dict):
            continue
        addresses = server.get("ips")
        if isinstance(addresses, list) and address in addresses:
            return printable(server.get("country", "")), printable(
                server.get("server_name", "")
            )
    return None


# --------------------------------------------------------------------------
# Compose configuration and the managed .env block
# --------------------------------------------------------------------------

MODE_SWITCHES = ("VPN_PORT_FORWARDING", "PORT_FORWARD_ONLY", "SECURE_CORE_ONLY")
ENV_BANNER = (
    "# Written by start-stack.sh. VPN_MODE and SERVER_COUNTRIES are the",
    "# selection; the three Gluetun switches are derived from VPN_MODE.",
)


def compose_settings(config: dict[str, Any]) -> list[str]:
    """The Gluetun selection and the downloads bind source, one per line."""
    services = config["services"]
    environment = services["gluetun"]["environment"]
    lines = [str(environment.get(key, "")) for key in MODE_SWITCHES]
    lines.append(str(environment.get("SERVER_COUNTRIES", "")))
    downloads = [
        volume["source"]
        for volume in services["qbittorrent"]["volumes"]
        if volume.get("type") == "bind" and volume.get("target") == "/downloads"
    ]
    if len(downloads) != 1 or "\n" in downloads[0]:
        raise ValueError("expected one line-oriented downloads bind mount")
    lines.append(downloads[0])
    if any("\n" in line for line in lines):
        raise ValueError("a resolved Gluetun setting spans several lines")
    return lines


def write_managed_env(env_path: Path, managed: dict[str, str]) -> None:
    """Replaces the managed block in .env, keeping every other line.

    Written through a fresh restricted temporary file so .env is replaced
    atomically and is never briefly readable by anyone else.
    """
    kept = []
    for raw_line in env_path.read_text().splitlines():
        stripped = raw_line.strip()
        assignment = DOTENV_ASSIGNMENT.fullmatch(stripped)
        if (assignment and assignment.group(1) in managed) or stripped in ENV_BANNER:
            continue
        kept.append(raw_line)
    while kept and not kept[-1].strip():
        kept.pop()
    block = [*ENV_BANNER, *(f"{key}={value}" for key, value in managed.items())]
    content = "\n".join([*kept, "", *block]) + "\n"

    tmp_path = env_path.with_name(env_path.name + ".tmp")
    tmp_path.unlink(missing_ok=True)
    descriptor = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    tmp_path.replace(env_path)


# --------------------------------------------------------------------------
# Script-only dotenv settings
# --------------------------------------------------------------------------

DOTENV_ASSIGNMENT = re.compile(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)")


def parse_dotenv_value(name: str, value: str) -> str:
    """One literal dotenv value: comments, quotes, no interpolation.

    Compose interpolates `${…}`; this reader deliberately does not. A value that
    needs it is refused rather than guessed at, which the checker reports as an
    unmade check instead of probing the wrong URL.
    """
    if value.startswith("#"):
        return ""
    if value[:1] in ("'", '"'):
        quote = value[0]
        end = value.find(quote, 1)
        if end < 0:
            raise ValueError(
                f"{name}: unterminated quote; multiline values are unsupported"
            )
        remainder = value[end + 1 :].strip()
        if remainder and not remainder.startswith("#"):
            raise ValueError(f"{name}: unexpected text after the quoted value")
        parsed = value[1:end]
        if quote == '"' and ("$" in parsed or "\\" in parsed):
            raise ValueError(
                f"{name}: interpolation and escapes are unsupported; "
                "write the value literally or single-quote it"
            )
        return parsed
    parsed = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
    if "$" in parsed:
        raise ValueError(
            f"{name}: interpolation is unsupported; write the value literally"
        )
    return parsed


def dotenv_value(path: Path, key: str) -> str | None:
    """The last definition of KEY in a dotenv file, or None when absent.

    Other keys are only checked for being assignments, so Compose-only features
    such as interpolation in DOWNLOADS_PATH stay usable.
    """
    found: str | None = None
    for number, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = DOTENV_ASSIGNMENT.fullmatch(line)
        if not match:
            raise ValueError(f"invalid dotenv assignment on line {number}")
        if match.group(1) == key:
            found = match.group(2)
    return None if found is None else parse_dotenv_value(key, found)


# --------------------------------------------------------------------------
# qBittorrent settings: one table for startup and for the running stack
# --------------------------------------------------------------------------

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
    # "Run external program" turns Web API access into code execution in the
    # qBittorrent container, so neither trigger may be armed.
    (None, "autorun_enabled", False),
    (None, "autorun_on_torrent_added_enabled", False),
)
QBT_INTERFACE_LINE = re.compile(r"Session\\Interface=(lo|tun0)")


def qbt_config_problems(config_text: str) -> list[str]:
    lines = set(config_text.splitlines())
    problems = [
        f"required qBittorrent setting is missing: {line}"
        for line, _, _ in QBT_SETTINGS
        if line is not None and line not in lines
    ]
    if not any(QBT_INTERFACE_LINE.fullmatch(line) for line in lines):
        problems.append("qBittorrent must be bound to lo or tun0 before startup")
    return problems


def same_value(actual: object, expected: object) -> bool:
    # bool is an int subclass; `True == 1` must not satisfy an encryption check.
    return type(actual) is type(expected) and actual == expected


class PreferencesError(ValueError):
    """The preferences document could not be interpreted."""


def evaluate_preferences(preferences: object) -> tuple[list[str], list[str]]:
    """Returns (fields, violations) for the running qBittorrent.

    fields: interface, listen port, tracker addition enabled, tracker count.
    violations: one line per safety setting that differs from QBT_SETTINGS.
    """
    if not isinstance(preferences, dict):
        raise PreferencesError("preferences are not a JSON object")
    # qBittorrent reports random_port as `port == 0`, so the parked binding the
    # port-forward down command requests (lo, port 0) always reads as random.
    # Only that exact state is exempt; port 0 on any other interface still
    # fails, as does every other setting while parked.
    parked = preferences.get("current_network_interface") == "lo" and same_value(
        preferences.get("listen_port"), 0
    )
    violations = []
    for _, key, expected in QBT_SETTINGS:
        if key is None:
            continue
        if key not in preferences:
            raise PreferencesError(f"preference {key!r} is missing")
        if parked and key == "random_port":
            continue
        if not same_value(preferences[key], expected):
            violations.append(
                f"qBittorrent preference {key} is "
                f"{json.dumps(preferences[key])}, expected {json.dumps(expected)}"
            )
    trackers = preferences.get("add_trackers", "")
    fields = [
        printable(preferences.get("current_network_interface", "")),
        printable(preferences.get("listen_port", "")),
        str(preferences.get("add_trackers_enabled", "")).lower(),
        str(len(trackers.splitlines()) if isinstance(trackers, str) else -1),
    ]
    return fields, violations


# --------------------------------------------------------------------------
# Addresses, routes, and sockets observed in the namespace
# --------------------------------------------------------------------------

GLOBAL_UNICAST = ipaddress.IPv6Network("2000::/3")


def canonical_ipv4(text: str) -> str | None:
    """Python rejects ambiguous leading-zero forms, so equal strings are equal
    addresses rather than two potentially misleading spellings."""
    try:
        return str(ipaddress.IPv4Address(text))
    except ipaddress.AddressValueError:
        return None


def is_ipv6_literal(text: str) -> bool:
    try:
        ipaddress.IPv6Address(text)
    except ipaddress.AddressValueError:
        return False
    return True


def ipv6_global_routes(table: str) -> list[str]:
    """Routes whose destination overlaps global unicast space.

    Every route is examined, not only the default one: a more specific route
    carries traffic off the machine with no default present. A destination this
    parser cannot read raises, because skipping it would produce the same empty
    result as the normal passing state.
    """
    found = []
    for line in table.splitlines():
        # A multipath route continues on indented "nexthop ..." lines.
        if not line.strip() or line[:1].isspace():
            continue
        fields = line.split()
        destination = fields[0]
        # These answer with an error instead of forwarding, so they carry nothing.
        if destination in ("unreachable", "blackhole", "prohibit", "throw"):
            continue
        # The route type can be printed in front of the prefix; the one type
        # that forwards still has to be read.
        if destination == "unicast" and len(fields) > 1:
            destination = fields[1]
        if destination == "default":
            destination = "::/0"
        try:
            network = ipaddress.IPv6Network(destination, strict=False)
        except ValueError:
            raise ValueError(
                f"unreadable IPv6 route destination: {destination!r}"
            ) from None
        if network.overlaps(GLOBAL_UNICAST):
            found.append(line)
    return found


def listen_binding(addresses: str, sockets: str, port: int) -> str:
    """Where the namespace listens on PORT, relative to tun0's addresses.

    Returns "no-tunnel-interface", "not-listening", "bound <addrs>" when every
    listener sits on a tun0 address, or "elsewhere <addrs>" otherwise. Both
    families of tun0 count: libtorrent binds the interface's link-local IPv6
    alongside its IPv4.
    """
    tunnel = set()
    for line in addresses.splitlines():
        fields = line.split()
        if len(fields) > 3 and fields[1] == "tun0" and fields[2] in ("inet", "inet6"):
            try:
                tunnel.add(ipaddress.ip_address(fields[3].split("/")[0]))
            except ValueError:
                continue

    bound: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for line in sockets.splitlines():
        fields = line.split()
        # A socket entry starts with "<index>:"; the header line does not.
        # Field 3 is the state, and 0A is TCP_LISTEN.
        if len(fields) < 4 or not fields[0].endswith(":") or fields[3] != "0A":
            continue
        local, _, hex_port = fields[1].rpartition(":")
        if int(hex_port, 16) != port:
            continue
        raw = bytes.fromhex(local)
        # The kernel writes each 32-bit word in host byte order, so every
        # four-byte group reads back reversed on little-endian machines.
        address = ipaddress.ip_address(
            b"".join(raw[at : at + 4][::-1] for at in range(0, len(raw), 4))
        )
        # A dual-stack wildcard bind appears as ::ffff:0.0.0.0, which has to
        # compare against tun0 as the IPv4 address it really is.
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        bound.add(address)

    if not tunnel:
        return "no-tunnel-interface"
    if not bound:
        return "not-listening"
    elsewhere = bound - tunnel
    listed = ", ".join(str(a) for a in sorted(elsewhere or bound, key=str))
    return ("elsewhere " if elsewhere else "bound ") + listed


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """True when something already accepts connections on host:port."""
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


# --------------------------------------------------------------------------
# GeoIP download support
# --------------------------------------------------------------------------


def geoip_is_fresh(path: Path, max_age_days: int) -> bool:
    age_seconds = max(0.0, time.time() - path.stat().st_mtime)
    return age_seconds <= max_age_days * 86400


def geoip_release_candidates(today: date) -> list[str]:
    """DB-IP publishes monthly; the previous release covers the first days."""
    previous = (
        date(today.year - 1, 12, 1)
        if today.month == 1
        else date(today.year, today.month - 1, 1)
    )
    return [f"{today:%Y-%m}", f"{previous:%Y-%m}"]


def gunzip_bounded(source: Path, destination: Path, limit: int) -> None:
    """Streams a gzip archive out, aborting past LIMIT expanded bytes."""
    try:
        copy_bounded(source, destination, limit)
    except (EOFError, OSError, ValueError):
        destination.unlink(missing_ok=True)
        raise


def copy_bounded(source: Path, destination: Path, limit: int) -> None:
    written = 0
    with gzip.open(source, "rb") as compressed, destination.open("xb") as output:
        while chunk := compressed.read(1024 * 1024):
            written += len(chunk)
            if written > limit:
                raise ValueError(f"expanded database exceeds {limit} bytes")
            output.write(chunk)


# --------------------------------------------------------------------------
# Saved runtime targets and lifecycle serialization
# --------------------------------------------------------------------------


RUNTIME_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
LIFECYCLE_DESCRIPTOR = 9
LIFECYCLE_SCRIPTS = {"start-stack.sh", "stop-stack.sh", "stack-compose.sh"}


def runtime_record(engine: object, name: object, endpoint: object) -> dict[str, str]:
    """Validate a CLI target without printing untrusted endpoint contents."""
    if engine not in ("podman", "docker"):
        raise ValueError("unsupported runtime engine")
    if not isinstance(name, str) or RUNTIME_NAME.fullmatch(name) is None:
        raise ValueError("invalid runtime target name")
    if (
        not isinstance(endpoint, str)
        or not endpoint
        or any(character.isspace() or ord(character) < 32 for character in endpoint)
        or any(
            unicodedata.category(character).startswith("C") for character in endpoint
        )
    ):
        raise ValueError("invalid runtime endpoint")
    try:
        parsed = urlsplit(endpoint)
        port = parsed.port
    except ValueError:
        raise ValueError("invalid runtime endpoint") from None
    if parsed.query or parsed.fragment or not parsed.path.startswith("/"):
        raise ValueError("runtime endpoint must use an absolute socket path")
    if parsed.scheme == "unix" and not parsed.netloc:
        endpoint = "unix://" + parsed.path
    elif engine == "podman" and parsed.scheme == "ssh" and sys.platform == "darwin":
        if (
            parsed.hostname not in ("localhost", "127.0.0.1", "::1")
            or parsed.password is not None
            or (port is not None and port < 1)
        ):
            raise ValueError("Podman endpoint must be a local machine connection")
    else:
        raise ValueError("runtime endpoint must be a local socket")
    return {"engine": engine, "name": name, "endpoint": endpoint}


def validate_runtime_record(record: object) -> dict[str, str]:
    if not isinstance(record, dict) or set(record) != {"engine", "name", "endpoint"}:
        raise ValueError("invalid runtime record")
    return runtime_record(record["engine"], record["name"], record["endpoint"])


def read_runtime_input() -> dict[str, str]:
    try:
        return validate_runtime_record(json.load(sys.stdin))
    except (ValueError, TypeError):
        raise ValueError("invalid runtime record") from None


def check_private_owner(info: os.stat_result, *, regular: bool = False) -> None:
    if info.st_uid != os.getuid():
        raise ValueError("runtime state must belong to the current user")
    if regular and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise ValueError("runtime state must be a regular, unshared file")


def open_runtime_directory(path: Path) -> int:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        check_private_owner(os.fstat(descriptor))
    except (OSError, ValueError):
        os.close(descriptor)
        raise
    return descriptor


def open_runtime_file(directory: int, name: str, *, create: bool = False) -> int:
    # NONBLOCK prevents a planted FIFO from hanging a lifecycle operation.
    flags = (os.O_RDWR if create else os.O_RDONLY) | os.O_NOFOLLOW | os.O_NONBLOCK
    if create:
        flags |= os.O_CREAT
    descriptor = os.open(name, flags, 0o600, dir_fd=directory)
    try:
        check_private_owner(os.fstat(descriptor), regular=True)
    except (OSError, ValueError):
        os.close(descriptor)
        raise
    return descriptor


def runtime_load(path: Path) -> dict[str, str] | None:
    try:
        directory = open_runtime_directory(path.parent)
    except FileNotFoundError:
        return None
    try:
        try:
            descriptor = open_runtime_file(directory, path.name)
        except FileNotFoundError:
            return None
        with os.fdopen(descriptor) as handle:
            try:
                return validate_runtime_record(json.load(handle))
            except (ValueError, TypeError):
                raise ValueError("invalid saved runtime record") from None
    finally:
        os.close(directory)


def runtime_save(path: Path, record: dict[str, str]) -> None:
    directory = open_runtime_directory(path.parent)
    temporary = ".runtime-" + secrets.token_hex(16)
    try:
        try:
            existing = open_runtime_file(directory, path.name)
        except FileNotFoundError:
            existing = None
        if existing is not None:
            os.close(existing)
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory,
        )
        with os.fdopen(descriptor, "w") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(
                json.dumps(validate_runtime_record(record), separators=(",", ":"))
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.rename(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=directory)
        os.close(directory)


def runtime_endpoint(engine: str, name: str, records: object) -> str | None:
    if engine not in ("docker", "podman") or RUNTIME_NAME.fullmatch(name) is None:
        raise ValueError("invalid runtime target")
    if not isinstance(records, list) or any(
        not isinstance(row, dict) for row in records
    ):
        raise ValueError("invalid runtime metadata")
    if any(
        not isinstance(row.get("Name"), str)
        or RUNTIME_NAME.fullmatch(row["Name"]) is None
        for row in records
    ):
        raise ValueError("invalid runtime target metadata")
    matches = [row for row in records if row.get("Name") == name]
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("ambiguous runtime target metadata")
    try:
        endpoint = (
            matches[0]["Endpoints"]["docker"]["Host"]
            if engine == "docker"
            else matches[0]["URI"]
        )
    except (KeyError, TypeError):
        raise ValueError("invalid runtime endpoint metadata") from None
    return runtime_record(engine, name, endpoint)["endpoint"]


def podman_machine_name(endpoint: str, machines: object) -> str:
    """Match the explicit local SSH connection to its machine API preference."""
    endpoint = runtime_record("podman", "machine", endpoint)["endpoint"]
    parsed = urlsplit(endpoint)
    if parsed.scheme != "ssh" or parsed.port is None:
        raise ValueError("Podman machine requires a local SSH endpoint with a port")
    if not isinstance(machines, list):
        raise TypeError("invalid Podman machine metadata")
    names = set()
    matches = []
    for machine in machines:
        if not isinstance(machine, dict):
            raise TypeError("invalid Podman machine metadata")
        name, port = machine.get("Name"), machine.get("Port")
        if (
            not isinstance(name, str)
            or RUNTIME_NAME.fullmatch(name) is None
            or name in names
            or type(port) is not int
            or not 1 <= port <= 65535
        ):
            raise ValueError("invalid Podman machine metadata")
        names.add(name)
        if port == parsed.port:
            matches.append(name)
    if len(matches) != 1:
        raise ValueError(
            "could not identify one Podman machine for the selected endpoint"
        )
    return matches[0]


def modern_compose_version(value: str) -> bool:
    match = re.fullmatch(
        r"(?:Docker Compose version\s+)?v?(\d+)\.(\d+)\.(\d+)"
        r"(?:[-+][A-Za-z0-9_.-]+)?",
        value.strip(),
    )
    return bool(match and tuple(map(int, match.groups())) >= (2, 20, 0))


def lifecycle_guard(project: Path, *, create: bool) -> int:
    directory_path = project / ".monitor"
    if create:
        directory_path.mkdir(mode=0o700, exist_ok=True)
    directory = open_runtime_directory(directory_path)
    try:
        if create:
            os.fchmod(directory, 0o700)
        guard = open_runtime_file(directory, "lifecycle.guard", create=create)
        if create:
            os.fchmod(guard, 0o600)
        return guard
    finally:
        os.close(directory)


def inherited_lifecycle_guard(guard: int) -> bool:
    """Prove FD9 is the named guard and owns or can acquire its flock."""
    try:
        inherited = os.fstat(LIFECYCLE_DESCRIPTOR)
        check_private_owner(inherited, regular=True)
        actual = os.fstat(guard)
        if (inherited.st_dev, inherited.st_ino) != (actual.st_dev, actual.st_ino):
            return False
        fcntl.flock(LIFECYCLE_DESCRIPTOR, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, ValueError):
        return False
    else:
        return True


def lifecycle_check(project: Path) -> bool:
    # Check FD9 first: opening the guard must never manufacture the inherited FD.
    try:
        os.fstat(LIFECYCLE_DESCRIPTOR)
        guard = lifecycle_guard(project, create=False)
    except (OSError, ValueError):
        return False
    try:
        return inherited_lifecycle_guard(guard)
    finally:
        os.close(guard)


def lifecycle_exec(project: Path, script: str, arguments: list[str]) -> None:
    project = project.resolve()
    script_path = Path(script)
    in_project = script_path == Path(script_path.name) or (
        script_path.is_absolute() and script_path.parent.resolve() == project
    )
    if script_path.name not in LIFECYCLE_SCRIPTS or not in_project:
        raise ValueError("invalid lifecycle entry point")
    # Capture inherited identity before new opens could occupy a previously closed 9.
    inherited_valid = lifecycle_check(project)
    guard = lifecycle_guard(project, create=True)
    if inherited_valid and inherited_lifecycle_guard(guard):
        os.close(guard)
    else:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(guard)
            raise ValueError("another stack lifecycle operation is running") from None
        if guard != LIFECYCLE_DESCRIPTOR:
            os.dup2(guard, LIFECYCLE_DESCRIPTOR)
            os.close(guard)
    os.set_inheritable(LIFECYCLE_DESCRIPTOR, True)
    environment = os.environ.copy()
    environment["STACK_LIFECYCLE_PID"] = str(os.getpid())
    os.execve(  # noqa: S606
        "/bin/sh",
        ["sh", str(project / script_path.name), *arguments],
        environment,
    )


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------


def fail(message: str, status: int = 1) -> int:
    print(f"stack-helpers: {message}", file=sys.stderr)
    return status


def run(args: argparse.Namespace) -> int:
    command = args.command
    if command == "runtime-load":
        record = runtime_load(args.file)
        if record is not None:
            print(json.dumps(record, separators=(",", ":")))
    elif command == "runtime-record":
        record = runtime_record(args.engine, args.name, args.endpoint)
        print(json.dumps(record, separators=(",", ":")))
    elif command == "runtime-fields":
        record = read_runtime_input()
        print("\n".join(record[key] for key in ("engine", "name", "endpoint")))
    elif command == "runtime-save":
        runtime_save(args.file, read_runtime_input())
    elif command == "runtime-endpoint":
        try:
            records = json.load(sys.stdin)
        except ValueError:
            raise ValueError("invalid runtime metadata") from None
        endpoint = runtime_endpoint(args.engine, args.name, records)
        if endpoint is None:
            return 3
        print(endpoint)
    elif command == "podman-machine-name":
        try:
            machines = json.load(sys.stdin)
        except ValueError:
            raise ValueError("invalid Podman machine metadata") from None
        print(podman_machine_name(args.endpoint, machines))
    elif command == "compose-version":
        return 0 if modern_compose_version(sys.stdin.read()) else 1
    elif command == "lifecycle-check":
        return 0 if lifecycle_check(args.project) else 1
    elif command == "lifecycle-exec":
        lifecycle_exec(args.project, args.script, args.arguments)
    elif command == "compose-settings":
        print("\n".join(compose_settings(json.load(sys.stdin))))
    elif command == "compose-countries":
        environment = json.load(sys.stdin)["services"]["gluetun"]["environment"]
        print(environment.get("SERVER_COUNTRIES", ""))
    elif command == "validate-countries":
        countries = args.value.split(",")
        if not (countries and all(map(is_safe_country_name, countries))):
            return 1
    elif command == "countries-for-mode":
        # 3 means "no answer": the preflight is advisory until Gluetun has
        # written a usable catalog, so a missing or unusable one is skipped.
        try:
            offered = set(countries_from_catalog(args.catalog, args.mode))
        except CatalogError as exc:
            return fail(str(exc), 3)
        selected = split_countries(args.selected)
        missing = [country for country in selected if country not in offered]
        if len(missing) == len(selected):
            return fail(
                f"none of the selected countries offers a {args.mode} server: "
                f"{', '.join(selected)}"
            )
        if missing:
            print(", ".join(missing))
    elif command == "write-env":
        managed = dict(item.split("=", 1) for item in args.assignments)
        write_managed_env(args.file, managed)
    elif command == "env-value":
        value = dotenv_value(args.file, args.key)
        if value is None:
            return 1
        print(value)
    elif command == "qbt-config":
        problems = qbt_config_problems(args.file.read_text())
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1 if problems else 0
    elif command == "qbt-preferences":
        try:
            fields, violations = evaluate_preferences(json.load(sys.stdin))
        except (PreferencesError, ValueError) as exc:
            return fail(str(exc), 2)
        print("\n".join(fields + violations))
    elif command == "canonical-ipv4":
        address = canonical_ipv4(args.value)
        if address is None:
            return 1
        print(address)
    elif command == "is-ipv6":
        return 0 if is_ipv6_literal(args.value) else 1
    elif command == "ipv6-global-routes":
        routes = ipv6_global_routes(sys.stdin.read())
        sys.stdout.writelines(f"{line}\n" for line in routes)
    elif command == "listen-binding":
        addresses, _, sockets = sys.stdin.read().partition("\n#SOCKETS\n")
        print(listen_binding(addresses, sockets, args.port))
    elif command == "proton-server":
        match = proton_server(args.catalog, args.address)
        if match is None:
            return 2
        print("\n".join(match))
    elif command == "port-in-use":
        return 0 if port_in_use(args.port) else 1
    elif command == "geoip-fresh":
        return 0 if geoip_is_fresh(args.database, args.max_age_days) else 1
    elif command == "geoip-releases":
        print("\n".join(geoip_release_candidates(date.today())))
    elif command == "gunzip-bounded":
        gunzip_bounded(args.source, args.destination, args.limit)
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("runtime-load", "runtime-save"):
        commands.add_parser(name).add_argument("file", type=Path)
    record = commands.add_parser("runtime-record")
    record.add_argument("engine")
    record.add_argument("name")
    record.add_argument("endpoint")
    commands.add_parser("runtime-fields")
    endpoint = commands.add_parser("runtime-endpoint")
    endpoint.add_argument("engine")
    endpoint.add_argument("name")
    commands.add_parser("podman-machine-name").add_argument("endpoint")
    commands.add_parser("compose-version")
    commands.add_parser("lifecycle-check").add_argument("project", type=Path)
    lifecycle = commands.add_parser("lifecycle-exec")
    lifecycle.add_argument("project", type=Path)
    lifecycle.add_argument("script")
    lifecycle.add_argument("arguments", nargs=argparse.REMAINDER)
    commands.add_parser("compose-settings", help="stdin: compose config JSON")
    commands.add_parser("compose-countries", help="stdin: compose config JSON")
    countries = commands.add_parser("validate-countries")
    countries.add_argument("value")
    for_mode = commands.add_parser("countries-for-mode")
    for_mode.add_argument("--catalog", type=Path, required=True)
    for_mode.add_argument("--mode", choices=VPN_MODES, required=True)
    for_mode.add_argument("--selected", required=True)
    write_env = commands.add_parser("write-env")
    write_env.add_argument("file", type=Path)
    write_env.add_argument("assignments", nargs="+", metavar="KEY=VALUE")
    env_value = commands.add_parser("env-value")
    env_value.add_argument("file", type=Path)
    env_value.add_argument("key")
    qbt_config = commands.add_parser("qbt-config")
    qbt_config.add_argument("file", type=Path)
    commands.add_parser("qbt-preferences", help="stdin: preferences JSON")
    for name in ("canonical-ipv4", "is-ipv6"):
        commands.add_parser(name).add_argument("value")
    commands.add_parser("ipv6-global-routes", help="stdin: ip -6 route show")
    binding = commands.add_parser(
        "listen-binding", help="stdin: ip -o addr, #SOCKETS, /proc/net/tcp*"
    )
    binding.add_argument("port", type=int)
    server = commands.add_parser("proton-server")
    server.add_argument("catalog", type=Path)
    server.add_argument("address")
    commands.add_parser("port-in-use").add_argument("port", type=int)
    fresh = commands.add_parser("geoip-fresh")
    fresh.add_argument("database", type=Path)
    fresh.add_argument("max_age_days", type=int)
    commands.add_parser("geoip-releases")
    gunzip = commands.add_parser("gunzip-bounded")
    gunzip.add_argument("source", type=Path)
    gunzip.add_argument("destination", type=Path)
    gunzip.add_argument("limit", type=int)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return run(args)
    except CatalogError as exc:
        return fail(str(exc))
    except (EOFError, OSError, ValueError, KeyError, TypeError) as exc:
        # Messages name the problem without echoing input values back. The
        # dotenv reader keeps its old contract: 1 is an absent key, 2 is input
        # that could not be read.
        runtime_command = (
            args.command.startswith("runtime-") or args.command == "podman-machine-name"
        )
        # OSError contains paths and JSON errors contain input offsets; runtime
        # errors stay bounded and never echo an invalid target or record body.
        detail = (
            "could not access safe runtime state"
            if runtime_command and isinstance(exc, OSError)
            else str(exc)
        )
        status = 2 if args.command == "env-value" or runtime_command else 1
        return fail(f"{args.command}: {detail}", status)


if __name__ == "__main__":
    raise SystemExit(main())
