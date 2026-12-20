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

import json
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

_LIB_DIR = str(Path(__file__).resolve().parent)
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import date
    from typing import Any


def check_python_version(
    version_info: tuple[int, ...] | None = None, *, exit_code: int = 2
) -> None:
    current = sys.version_info if version_info is None else version_info
    if current < (3, 11):
        sys.stderr.write(
            "FAIL: Python 3.11 or newer is required "
            f"(found {current[0]}.{current[1]}); "
            "install a current Python (for example, brew install python)\n"
        )
        raise SystemExit(exit_code)


check_python_version()

from gluetun_stack.compose import (  # noqa: E402, F401
    ALLOWED_DOT_RESOLVERS,
    DEFAULT_DNS_UPSTREAM_RESOLVERS,
    DOT_RESOLVER_PRESETS,
    MAX_WIREGUARD_MTU,
    MIN_WIREGUARD_MTU,
    active_stack_services,
    build_compose_invocation,
    compose_file_paths,
    load_dotenv_raw_optional,
    parse_dns_block_toggle,
    parse_dns_resolvers,
    parse_proxy_port,
    parse_socks5_port,
    parse_wireguard_mtu,
    probe_loopback_ports_closed,
    resolve_compose_files_for_env,
    resolve_dns_config,
    resolve_socks5_config,
    resolve_stack_topology,
    resolve_tracker_mode,
    resolve_trackers_sync_enabled,
    resolve_watch_enabled,
    resolve_wireguard_mtu,
    summarize_batched_inspect,
    verify_docker_loopback_version,
)
from gluetun_stack.constants import (  # noqa: E402, F401
    ALL_SECRET_FILES,
    ALL_STACK_SERVICES,
    DEFAULT_TRACKER_MODE,
    DEFAULT_VPN_PROXY_PORT,
    DEFAULT_VPN_SOCKS5_PORT,
    OPTIONAL_SECRET_FILES,
    PROXY_SECRET_FILES,
    RESERVED_INTERNAL_PORTS,
    STACK_PROFILES,
    TRACKER_MODES,
    VPN_MODE_SWITCH_MAP,
)
from gluetun_stack.dotenv import (  # noqa: E402, F401
    DOTENV_ASSIGNMENT,
    ENV_BANNER,
    dotenv_lookup,
    dotenv_value,
    parse_dotenv_raw,
    parse_dotenv_value,
    update_dotenv_atomically,
)
from gluetun_stack.fs_security import (  # noqa: E402, F401
    atomic_write_in_dir,
    atomic_write_private,
    check_private_owner,
    open_parent_directory,
    read_safe_bytes,
    read_safe_code_bytes,
    read_safe_code_text,
    read_safe_text,
)
from gluetun_stack.fs_security import (  # noqa: E402
    ensure_owned_subdir as _ensure_owned_subdir,
)
from gluetun_stack.fs_security import (  # noqa: E402, F401
    open_code_dir_fd as _open_code_dir_fd,
)
from gluetun_stack.fs_security import (  # noqa: E402
    open_dir_fd as _open_dir_fd,
)
from gluetun_stack.fs_security import (  # noqa: E402
    write_secret_atomically as _write_secret_atomically,
)
from gluetun_stack.progress import emit_progress_event  # noqa: E402
from gluetun_stack.text_sanitize import (  # noqa: E402, F401
    format_bytes_human,
    printable,
)

# --------------------------------------------------------------------------
# Country labels and the Gluetun Proton catalog
# --------------------------------------------------------------------------

# Labels end up unquoted in .env and in Gluetun's SERVER_COUNTRIES, so the
# grammar excludes everything dotenv or a comma-separated list would interpret.
COUNTRY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .()'&-]{0,79}\Z")
# Comma-containing ISO country labels (such as Gluetun's "Palestine, State of")
# cannot be represented inside Gluetun's comma-separated SERVER_COUNTRIES list,
# so catalog loading skips them instead of rejecting the entire catalog. Any
# other character outside COUNTRY_NAME still fails closed.
CATALOG_SKIPPABLE_COUNTRY = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .()'&,-]{0,79}\Z")
VPN_MODES = ("port-forwarding", "secure-core", "port-forwarding-off")
HOSTNAME_RE = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+\Z"
)
_CITY_SAFE_PUNCT = frozenset(" .()'&-")
_LINK_MTU_RE = re.compile(r"\bmtu\s+(\d+)\b")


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


def is_safe_city_name(value: str) -> bool:
    """Accepts Proton city labels (including Latin accents) safe for dotenv CSV."""
    if not value or value != value.strip() or len(value) > 80:
        return False
    if not value[0].isalnum():
        return False
    return all(
        (ch.isalnum() or ch in _CITY_SAFE_PUNCT) and ord(ch) >= 32 and ord(ch) != 127
        for ch in value
    )


def split_cities(value: str) -> list[str]:
    """Splits a SERVER_CITIES CSV value, deduplicating in order."""
    return list(
        dict.fromkeys(city.strip() for city in value.split(",") if city.strip())
    )


def is_safe_hostname(value: str) -> bool:
    """Accepts lowercase RFC hostnames safe for SERVER_HOSTNAMES."""
    return (
        bool(value)
        and value == value.strip()
        and len(value) <= 128
        and HOSTNAME_RE.fullmatch(value) is not None
    )


def split_hostnames(value: str) -> list[str]:
    """Splits a SERVER_HOSTNAMES CSV value, normalizing to lowercase."""
    return list(
        dict.fromkeys(
            host.strip().lower() for host in value.split(",") if host.strip()
        )
    )


def parse_wireguard_conf_metadata(text: str) -> dict[str, Any]:
    """Parse non-secret Proton comment headers from a WireGuard .conf file."""
    in_interface = False
    nat_pmp: bool | None = None
    moderate_nat: bool | None = None
    netshield: int | None = None
    vpn_accelerator: bool | None = None
    bouncing: int | None = None
    found_proton = False

    def _parse_on_off(raw_val: str) -> bool | None:
        low = raw_val.strip().lower()
        if low in ("on", "true", "yes", "1"):
            return True
        if low in ("off", "false", "no", "0"):
            return False
        return None

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_interface = stripped.lower() == "[interface]"
            continue
        if not in_interface or not stripped.startswith("#"):
            continue
        comment = stripped.lstrip("#").strip()
        if "=" not in comment:
            continue
        key_raw, _, val_raw = comment.partition("=")
        key = " ".join(key_raw.strip().lower().split())
        val = val_raw.strip()
        if key in ("nat-pmp (port forwarding)", "nat-pmp", "port forwarding"):
            parsed = _parse_on_off(val)
            if parsed is not None:
                nat_pmp = parsed
                found_proton = True
        elif key == "moderate nat":
            parsed = _parse_on_off(val)
            if parsed is not None:
                moderate_nat = parsed
                found_proton = True
        elif key == "vpn accelerator":
            parsed = _parse_on_off(val)
            if parsed is not None:
                vpn_accelerator = parsed
                found_proton = True
        elif key == "netshield":
            if val.isascii() and val.isdigit() and int(val) in (0, 1, 2):
                netshield = int(val)
                found_proton = True
        elif key == "bouncing" and val.isascii() and val.isdigit():
            bouncing = int(val)
            found_proton = True

    return {
        "is_proton_conf": found_proton,
        "nat_pmp": nat_pmp,
        "moderate_nat": moderate_nat,
        "netshield": netshield,
        "vpn_accelerator": vpn_accelerator,
        "bouncing": bouncing,
    }


def preflight_wireguard_warnings(
    metadata: Mapping[str, Any], vpn_mode: str
) -> list[dict[str, str]]:
    """Return preflight warnings/notes for Proton .conf metadata vs VPN_MODE."""
    warnings: list[dict[str, str]] = []
    nat_pmp = metadata.get("nat_pmp")
    moderate_nat = metadata.get("moderate_nat")
    if vpn_mode == "port-forwarding":
        if nat_pmp is False:
            warnings.append(
                {
                    "severity": "warn",
                    "code": "nat_pmp_disabled",
                    "message": (
                        "This Proton WireGuard .conf was generated with "
                        "NAT-PMP (Port Forwarding) = off, which will time out in "
                        "port-forwarding mode. Regenerate the key in Proton VPN with "
                        "NAT-PMP enabled, or switch VPN_MODE to port-forwarding-off."
                    ),
                }
            )
        elif nat_pmp is None:
            warnings.append(
                {
                    "severity": "note",
                    "code": "nat_pmp_unknown",
                    "message": (
                        "Proton NAT-PMP comment headers were not found in this .conf, "
                        "so port-forwarding compatibility could not be pre-checked."
                    ),
                }
            )
        if moderate_nat is True:
            warnings.append(
                {
                    "severity": "warn",
                    "code": "moderate_nat_conflict",
                    "message": (
                        "This .conf has Moderate NAT = on, which Proton VPN does not "
                        "support alongside NAT-PMP port forwarding."
                    ),
                }
            )
    return warnings


def parse_link_mtu(link_output: str, interface: str = "tun0") -> int | None:
    """Extract the integer MTU for interface from `ip -o link show` output."""
    target = f"{interface}:"
    for line in link_output.splitlines():
        if target not in line:
            continue
        match = _LINK_MTU_RE.search(line)
        if match:
            return int(match.group(1))
    return None


def is_compatible(server: dict[str, Any], mode: str) -> bool:
    if server.get("vpn") != "wireguard":
        return False
    if mode == "port-forwarding":
        return server.get("port_forward") is True
    if mode == "secure-core":
        return server.get("secure_core") is True
    return True


MAX_QBT_CONFIG_BYTES = 1024 * 1024
MAX_CATALOG_BYTES = 32 * 1024 * 1024


def _reject_unsafe_path_chars(raw: str, label: str) -> None:
    if not raw or any(ch in raw for ch in (":", "\n", "\r", "\x00")):
        raise ValueError(f"{label} must not be empty or contain ':', NUL, or newlines")


def resolve_state_dir(raw: str, *, create: bool = False) -> Path:
    """Validate and canonicalize a GLUETUN_STACK_HOME directory path."""
    import stat
    from pathlib import Path as _Path

    _reject_unsafe_path_chars(raw, "GLUETUN_STACK_HOME")
    candidate = _Path(raw)
    if not candidate.is_absolute():
        raise ValueError("GLUETUN_STACK_HOME must be an absolute path")
    if ".." in candidate.parts:
        raise ValueError("GLUETUN_STACK_HOME must not contain parent traversal")
    if candidate.is_symlink():
        raise ValueError("GLUETUN_STACK_HOME must not be a symbolic link")
    home_resolved = _Path.home().resolve(strict=False)
    resolved = candidate.resolve(strict=False)
    if resolved == _Path("/") or resolved == home_resolved:
        raise ValueError("GLUETUN_STACK_HOME must be a dedicated subdirectory")
    if candidate.exists():
        info = os.lstat(candidate)
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("GLUETUN_STACK_HOME must be a directory")
        check_private_owner(info)
        return candidate.resolve(strict=True)
    if create:
        candidate.mkdir(mode=0o755, parents=True, exist_ok=True)
        descriptor = _open_dir_fd(candidate)
        os.close(descriptor)
        return candidate.resolve(strict=True)
    return resolved


STAGE_ASSET_FILES: tuple[tuple[str, str], ...] = (
    ("gluetun", "control-server-auth.toml"),
    ("gluetun", "post-rules.txt"),
    ("gluetun", "proxy-guard.py"),
    ("qbittorrent", "sync-trackers.sh"),
)
MAX_STAGED_ASSET_BYTES = 262144
DENY_ALL_POLICY = {"roles": [{"name": "deny-all", "auth": "none", "routes": []}]}
ADDITIONAL_TRACKERS_URL_CACHE_REL = "qBittorrent/data/additional_trackers_from_url.txt"


def ensure_proxy_secrets(state_dir: Path, *, rotate: bool = False) -> bool:
    """Create or rotate the four mode-600 proxy secret files under state_dir/secrets.

    Returns True if files were created/rotated, False if all four already existed
    and passed validation.
    """
    import secrets
    import stat

    state_root = state_dir.resolve(strict=False)
    state_fd = _open_dir_fd(state_root)
    try:
        secrets_fd = _ensure_owned_subdir(state_fd, "secrets", 0o700)
    finally:
        os.close(state_fd)

    try:
        existing: list[str] = []
        missing: list[str] = []
        for name in PROXY_SECRET_FILES:
            try:
                info = os.lstat(name, dir_fd=secrets_fd)
            except FileNotFoundError:
                missing.append(name)
            else:
                if stat.S_ISLNK(info.st_mode):
                    raise ValueError(
                        f"secrets/{name} must not be a symbolic link"
                    )
                check_private_owner(info, regular=True)
                if not rotate and stat.S_IMODE(info.st_mode) != 0o600:
                    raise ValueError(f"secrets/{name} must have mode 600")
                existing.append(name)

        if not rotate:
            if not missing:
                for name in PROXY_SECRET_FILES:
                    fd = os.open(
                        name,
                        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                        dir_fd=secrets_fd,
                    )
                    with os.fdopen(fd, "rb") as handle:
                        if not handle.read(4096).strip():
                            raise ValueError(f"secrets/{name} is missing or empty")
                return False
            if existing:
                raise ValueError(
                    "proxy secret files are incomplete; run "
                    "`gluetun-stack proxy rotate-credentials` to regenerate them"
                )

        generated = {
            "proxy_client_user": f"proxy-{secrets.token_hex(6)}",
            "proxy_client_password": secrets.token_urlsafe(32),
            "proxy_upstream_user": f"gluetun-{secrets.token_hex(6)}",
            "proxy_upstream_password": secrets.token_urlsafe(32),
        }
        for name, value in generated.items():
            _write_secret_atomically(secrets_fd, name, value)
        return True
    finally:
        os.close(secrets_fd)


def read_proxy_client_credentials(state_dir: Path) -> tuple[str, str]:
    """Read and validate secrets/proxy_client_{user,password} strictly."""
    import stat

    secrets_dir = state_dir / "secrets"
    secrets_fd = _open_dir_fd(secrets_dir)
    try:
        dir_info = os.fstat(secrets_fd)
        if stat.S_IMODE(dir_info.st_mode) != 0o700:
            raise ValueError("secrets must have mode 700")
        values: list[str] = []
        for name in ("proxy_client_user", "proxy_client_password"):
            fd = os.open(
                name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=secrets_fd,
            )
            with os.fdopen(fd, "rb") as handle:
                info = os.fstat(handle.fileno())
                check_private_owner(info, regular=True)
                if stat.S_IMODE(info.st_mode) != 0o600:
                    raise ValueError(f"secrets/{name} must have mode 600")
                raw = handle.read(4097)
            if len(raw) > 4096:
                raise ValueError(f"secrets/{name} exceeds maximum size")
            val = raw.decode("utf-8").rstrip("\r\n")
            if not val or any(ch in val for ch in ("\r", "\n", "\x00")):
                raise ValueError(f"secrets/{name} is empty or invalid")
            if name == "proxy_client_user" and ":" in val:
                raise ValueError("secrets/proxy_client_user must not contain ':'")
            values.append(val)
        return values[0], values[1]
    finally:
        os.close(secrets_fd)


def curl_proxy_config(state_dir: Path, port: int, *, scheme: str = "http") -> str:
    """Render a curl --config stdin payload so credentials never appear in argv."""
    if scheme not in ("http", "socks5h"):
        raise ValueError("scheme must be 'http' or 'socks5h'")
    user, password = read_proxy_client_credentials(state_dir)
    escaped_cred = f"{user}:{password}".replace("\\", "\\\\").replace('"', '\\"')
    return (
        f'proxy = "{scheme}://127.0.0.1:{port}"\n'
        f'proxy-user = "{escaped_cred}"\n'
    )


def _socks5_recv_exact(sock: object, count: int) -> bytes:
    buf = bytearray()
    while len(buf) < count:
        chunk = sock.recv(count - len(buf))  # type: ignore[attr-defined]
        if not chunk:
            raise OSError("unexpected EOF from SOCKS5 server")
        buf.extend(chunk)
    return bytes(buf)


def _socks5_auth_connect(
    host: str, port: int, username: str, password: str, timeout: float
) -> object:
    import socket

    sock = socket.create_connection((host, port), timeout=timeout)
    sock.settimeout(timeout)
    sock.sendall(b"\x05\x01\x02")
    choice = _socks5_recv_exact(sock, 2)
    if choice != b"\x05\x02":
        sock.close()
        raise ValueError(f"unexpected SOCKS5 method choice {choice!r}")
    u_bytes = username.encode("utf-8")
    p_bytes = password.encode("utf-8")
    sock.sendall(
        bytes([0x01, len(u_bytes)]) + u_bytes + bytes([len(p_bytes)]) + p_bytes
    )
    auth_resp = _socks5_recv_exact(sock, 2)
    if auth_resp != b"\x01\x00":
        sock.close()
        raise ValueError(f"SOCKS5 authentication failed with {auth_resp!r}")
    return sock


def probe_socks5_guard(
    state_dir: Path,
    port: int,
    *,
    host: str = "127.0.0.1",
    timeout: float = 5.0,
) -> tuple[int, list[str]]:
    """Verify SOCKS5h auth, SSRF rejection, and UDP-associate blocking.

    Returns (exit_code, messages):
      0 = all checks passed
      1 = observed security failure
      2 = probe could not be completed (unreachable / unreadable credentials)
    """
    import ipaddress
    import socket
    import struct

    try:
        user, password = read_proxy_client_credentials(state_dir)
    except (OSError, ValueError) as exc:
        return 2, [f"UNKNOWN: could not load SOCKS5h proxy credentials ({exc})"]

    messages: list[str] = []
    failed = False
    unknown = False

    # 1. Unauthenticated greeting (only method 0x00 No-Auth) must be rejected (0xFF).
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(b"\x05\x01\x00")
            reply = _socks5_recv_exact(sock, 2)
            if reply == b"\x05\xff":
                messages.append(
                    "PASS: the SOCKS5h listener refuses unauthenticated "
                    "connections (0xFF)"
                )
            else:
                messages.append(
                    "FAIL: SOCKS5h accepted or mishandled no-auth greeting "
                    f"({reply.hex()})"
                )
                failed = True
    except OSError as exc:
        messages.append(
            f"UNKNOWN: could not reach SOCKS5h listener for auth probe ({exc})"
        )
        unknown = True

    # 2. Wrong RFC 1929 password must be rejected (0x01 0x01).
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(b"\x05\x01\x02")
            choice = _socks5_recv_exact(sock, 2)
            if choice != b"\x05\x02":
                messages.append(
                    f"FAIL: SOCKS5h did not select RFC 1929 auth ({choice.hex()})"
                )
                failed = True
            else:
                u_b = user.encode("utf-8")
                bad_p = (password + "-wrong")[:255].encode("utf-8")
                sock.sendall(
                    bytes([0x01, len(u_b)]) + u_b + bytes([len(bad_p)]) + bad_p
                )
                auth_reply = _socks5_recv_exact(sock, 2)
                if (
                    len(auth_reply) == 2
                    and auth_reply[0] == 0x01
                    and auth_reply[1] != 0x00
                ):
                    messages.append(
                        "PASS: the SOCKS5h listener rejects invalid "
                        "RFC 1929 credentials"
                    )
                else:
                    messages.append(
                        "FAIL: SOCKS5h accepted invalid credentials "
                        f"({auth_reply.hex()})"
                    )
                    failed = True
    except OSError as exc:
        messages.append(
            f"UNKNOWN: could not complete SOCKS5h bad-password probe ({exc})"
        )
        unknown = True

    # 3. Authenticated SSRF probes must return 0x02 (Connection not allowed by ruleset).
    ssrf_targets: tuple[tuple[str, bytes], ...] = (
        (
            "127.0.0.1:8080",
            b"\x05\x01\x00\x01"
            + ipaddress.IPv4Address("127.0.0.1").packed
            + struct.pack("!H", 8080),
        ),
        (
            "127.0.0.1:8000",
            b"\x05\x01\x00\x01"
            + ipaddress.IPv4Address("127.0.0.1").packed
            + struct.pack("!H", 8000),
        ),
        (
            "gluetun:8889",
            b"\x05\x01\x00\x03\x07gluetun" + struct.pack("!H", 8889),
        ),
        (
            "localhost:80",
            b"\x05\x01\x00\x03\x09localhost" + struct.pack("!H", 80),
        ),
        (
            "[::1]:8080",
            b"\x05\x01\x00\x04"
            + ipaddress.IPv6Address("::1").packed
            + struct.pack("!H", 8080),
        ),
    )
    ssrf_all_ok = True
    for label, packet in ssrf_targets:
        try:
            sock = _socks5_auth_connect(host, port, user, password, timeout)
            try:
                sock.sendall(packet)  # type: ignore[attr-defined]
                resp = _socks5_recv_exact(sock, 4)
                if resp[0] == 0x05 and resp[1] == 0x02:
                    continue
                ssrf_all_ok = False
                messages.append(
                    f"FAIL: SOCKS5h returned reply 0x{resp[1]:02x} for "
                    f"forbidden target {label}, expected 0x02"
                )
                failed = True
            finally:
                sock.close()  # type: ignore[attr-defined]
        except ValueError as exc:
            ssrf_all_ok = False
            messages.append(
                f"FAIL: SOCKS5h auth failed during SSRF probe {label}: {exc}"
            )
            failed = True
        except OSError as exc:
            ssrf_all_ok = False
            messages.append(f"UNKNOWN: SOCKS5h SSRF probe {label} failed ({exc})")
            unknown = True
    if ssrf_all_ok:
        messages.append(
            "PASS: the SOCKS5h listener blocks loopback and internal "
            "targets (reply 0x02)"
        )

    # 4. Authenticated UDP ASSOCIATE (0x03) must be rejected with 0x07.
    try:
        sock = _socks5_auth_connect(host, port, user, password, timeout)
        try:
            sock.sendall(b"\x05\x03\x00\x01\x00\x00\x00\x00\x00\x00")  # type: ignore[attr-defined]
            resp = _socks5_recv_exact(sock, 4)
            if resp[0] == 0x05 and resp[1] == 0x07:
                messages.append(
                    "PASS: the SOCKS5h listener rejects UDP ASSOCIATE (reply 0x07)"
                )
            else:
                messages.append(
                    f"FAIL: SOCKS5h returned reply 0x{resp[1]:02x} for "
                    "UDP ASSOCIATE, expected 0x07"
                )
                failed = True
        finally:
            sock.close()  # type: ignore[attr-defined]
    except ValueError as exc:
        messages.append(f"FAIL: SOCKS5h auth failed during UDP probe: {exc}")
        failed = True
    except OSError as exc:
        messages.append(f"UNKNOWN: SOCKS5h UDP ASSOCIATE probe failed ({exc})")
        unknown = True

    if failed:
        return 1, messages
    if unknown:
        return 2, messages
    return 0, messages


def audit_proxy_clients(
    network_internal: bool,
    containers: list[dict[str, object]],
    *,
    extra_network_internal: Mapping[str, bool],
    gluetun_id: str = "",
    clients_network: str = "gluetun-vpn-clients",
) -> dict[str, object]:
    """Audit containers attached to gluetun-vpn-clients for leak paths."""
    findings: list[dict[str, object]] = []
    network_issues: list[str] = []
    if not network_internal:
        network_issues.append(
            f"{clients_network} is NOT configured with internal: true "
            "(direct internet route possible)"
        )

    gluetun_attached = False
    seen_ids: set[str] = set()
    for item in containers:
        cid = str(item.get("Id") or "")
        if cid:
            if cid in seen_ids:
                continue
            seen_ids.add(cid)
        short_id = cid[:12] if cid else ""
        raw_name = str(item.get("Name") or "").lstrip("/")
        config = item.get("Config") if isinstance(item.get("Config"), dict) else {}
        labels = config.get("Labels") if isinstance(config.get("Labels"), dict) else {}
        project = str(
            labels.get("com.docker.compose.project")
            or labels.get("io.podman.compose.project")
            or ""
        )
        service = str(
            labels.get("com.docker.compose.service")
            or labels.get("io.podman.compose.service")
            or ""
        )
        if project == "gluetun-stack" and service == "vpn-proxy":
            continue
        if (project == "gluetun-stack" and service == "gluetun") or (
            gluetun_id and cid and (cid == gluetun_id or cid.startswith(gluetun_id))
        ):
            gluetun_attached = True
            network_issues.append(
                f"gluetun ({short_id or raw_name}) is attached directly "
                f"to {clients_network}"
            )
            continue

        state_obj = item.get("State") if isinstance(item.get("State"), dict) else {}
        running = bool(state_obj.get("Running", False))
        status_str = str(
            state_obj.get("Status") or ("running" if running else "exited")
        )
        image = str(config.get("Image") or "")
        host_cfg = (
            item.get("HostConfig") if isinstance(item.get("HostConfig"), dict) else {}
        )
        net_mode = str(host_cfg.get("NetworkMode") or "")
        net_settings = (
            item.get("NetworkSettings")
            if isinstance(item.get("NetworkSettings"), dict)
            else {}
        )
        nets_map = (
            net_settings.get("Networks")
            if isinstance(net_settings.get("Networks"), dict)
            else {}
        )
        attached_nets = sorted(str(k) for k in nets_map)

        issues: list[str] = []
        severity = "ok"

        # Check Gluetun namespace sharing
        if net_mode in ("service:gluetun", "container:gluetun") or (
            gluetun_id
            and net_mode.startswith("container:")
            and (
                net_mode.split(":", 1)[1] == gluetun_id
                or gluetun_id.startswith(net_mode.split(":", 1)[1])
            )
        ):
            severity = "critical"
            issues.append("shares Gluetun's network namespace (violates isolation)")
        if net_mode == "host":
            severity = "critical"
            issues.append("uses host network mode (bypasses vpn-proxy kill switch)")

        # Check every additional network attached to this container
        for net_name in attached_nets:
            if net_name == clients_network:
                continue
            is_internal = extra_network_internal.get(net_name)
            if is_internal is False:
                if severity != "critical":
                    severity = "leak_risk"
                issues.append(
                    f"also attached to non-internal network '{net_name}' "
                    "(direct internet leak path)"
                )
            elif is_internal is None:
                if severity != "critical":
                    severity = "leak_risk"
                issues.append(
                    f"also attached to network '{net_name}' "
                    "with unknown internal status"
                )

        # Redacted check for proxy env vars (never expose credentials)
        env_list = config.get("Env") if isinstance(config.get("Env"), list) else []
        proxy_env_keys: list[str] = []
        for entry in env_list:
            if not isinstance(entry, str) or "=" not in entry:
                continue
            k, _, v = entry.partition("=")
            if (
                k.upper() in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
                and "vpn-proxy" in v
            ):
                proxy_env_keys.append(k)

        findings.append(
            {
                "id": short_id,
                "name": raw_name or short_id,
                "image": image,
                "running": running,
                "status": status_str,
                "networks": attached_nets,
                "proxy_env_keys": sorted(set(proxy_env_keys)),
                "severity": severity,
                "issues": issues,
            }
        )

    issues_found = bool(network_issues) or any(
        c["severity"] != "ok" for c in findings
    )
    return {
        "clients_network": clients_network,
        "network_internal": network_internal,
        "gluetun_attached": gluetun_attached,
        "network_issues": network_issues,
        "client_count": len(findings),
        "clients": findings,
        "issues_found": issues_found,
    }


def validate_network_internal(raw_json: str) -> bool:
    """Return True when a docker/podman network inspect payload has Internal=true."""
    parsed = json.loads(raw_json)
    if isinstance(parsed, list):
        if len(parsed) != 1 or not isinstance(parsed[0], dict):
            return False
        obj = parsed[0]
    elif isinstance(parsed, dict):
        obj = parsed
    else:
        return False
    for key in ("Internal", "internal"):
        if key in obj:
            return obj[key] is True
    return False


def _prune_unexpected_entries(dir_fd: int, allowed: set[str]) -> None:
    import stat

    with os.scandir(dir_fd) as entries:
        for entry in entries:
            if entry.name in allowed:
                continue
            info = os.lstat(entry.name, dir_fd=dir_fd)
            if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
                raise ValueError(
                    f"unexpected directory in staged assets: {entry.name}"
                )
            os.unlink(entry.name, dir_fd=dir_fd)


def _existing_staged_asset_matches(
    sub_fd: int, filename: str, expected_size: int, expected_digest: bytes
) -> bool:
    import hashlib
    import stat

    try:
        fd = os.open(
            filename,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=sub_fd,
        )
    except OSError:
        return False
    try:
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if (
                info.st_uid != os.getuid()
                or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o444
                or info.st_size != expected_size
            ):
                return False
            existing = handle.read(MAX_STAGED_ASSET_BYTES + 1)
    except OSError:
        return False
    return hashlib.sha256(existing).digest() == expected_digest


def stage_assets(code_dir: Path, state_dir: Path) -> Path:
    """Atomically stage read-only container assets under state_dir/assets.

    In git-checkout mode (code_dir == state_dir), returns code_dir without
    copying. In split mode, copies the fixed asset set into state_dir/assets
    with 0755 dirs and 0444 files so non-owner container UIDs (65534) can read
    them over macOS VM mounts, prunes unexpected entries, skips unchanged
    verified assets, and verifies SHA-256 equality plus the deny-all Gluetun
    control policy.
    """
    import hashlib
    import secrets
    import tomllib
    from contextlib import suppress

    code_root = code_dir.resolve(strict=True)
    state_root = state_dir.resolve(strict=True)
    if code_root == state_root:
        return code_root

    state_fd = _open_dir_fd(state_root)
    try:
        assets_fd = _ensure_owned_subdir(state_fd, "assets", 0o755)
    finally:
        os.close(state_fd)

    expected_by_subdir: dict[str, set[str]] = {}
    for subdir, filename in STAGE_ASSET_FILES:
        expected_by_subdir.setdefault(subdir, set()).add(filename)

    try:
        _prune_unexpected_entries(assets_fd, set(expected_by_subdir))
        for subdir, filenames in expected_by_subdir.items():
            sub_fd = _ensure_owned_subdir(assets_fd, subdir, 0o755)
            try:
                _prune_unexpected_entries(sub_fd, filenames)
                for filename in sorted(filenames):
                    src = code_root / subdir / filename
                    payload = read_safe_code_bytes(
                        src, max_bytes=MAX_STAGED_ASSET_BYTES, base_dir=code_root
                    )
                    expected_digest = hashlib.sha256(payload).digest()
                    if (subdir, filename) == ("gluetun", "control-server-auth.toml"):
                        policy = tomllib.loads(payload.decode("utf-8"))
                        if policy != DENY_ALL_POLICY:
                            raise ValueError(
                                f"restore the deny-all policy in {src}"
                            )
                    if _existing_staged_asset_matches(
                        sub_fd, filename, len(payload), expected_digest
                    ):
                        continue
                    tmp_name = f".{filename}.tmp-{secrets.token_hex(12)}"
                    tmp_fd = os.open(
                        tmp_name,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o644,
                        dir_fd=sub_fd,
                    )
                    try:
                        with os.fdopen(tmp_fd, "wb") as handle:
                            handle.write(payload)
                            handle.flush()
                            os.fsync(handle.fileno())
                            os.fchmod(handle.fileno(), 0o444)
                        os.replace(
                            tmp_name,
                            filename,
                            src_dir_fd=sub_fd,
                            dst_dir_fd=sub_fd,
                        )
                        os.fsync(sub_fd)
                    finally:
                        with suppress(FileNotFoundError):
                            os.unlink(tmp_name, dir_fd=sub_fd)

                    verify_fd = os.open(
                        filename,
                        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                        dir_fd=sub_fd,
                    )
                    with os.fdopen(verify_fd, "rb") as handle:
                        check_private_owner(os.fstat(handle.fileno()), regular=True)
                        staged = handle.read(MAX_STAGED_ASSET_BYTES + 1)
                    if hashlib.sha256(staged).digest() != expected_digest:
                        raise ValueError(
                            f"staged asset verification failed for {subdir}/{filename}"
                        )
            finally:
                os.close(sub_fd)
    finally:
        os.close(assets_fd)
    return state_root / "assets"


def resolve_proton_catalog_path(catalog_path: Path) -> Path:
    """Resolve the active Proton server catalog, supporting Gluetun's split layout.

    Gluetun v3.41+ writes per-provider files under ``state/servers/protonvpn.json``
    instead of the legacy combined ``state/servers.json``. When callers pass the
    default ``.../servers.json`` path, transparently select the sibling split file
    if ``servers.json`` is absent or older than ``servers/protonvpn.json``.
    """
    if catalog_path.name != "servers.json":
        return catalog_path
    split_path = catalog_path.parent / "servers" / "protonvpn.json"
    if not split_path.is_file() or split_path.is_symlink():
        return catalog_path
    if not catalog_path.exists():
        return split_path
    try:
        if split_path.stat().st_mtime > catalog_path.stat().st_mtime:
            return split_path
    except OSError:
        return catalog_path
    return catalog_path


def _load_proton_catalog_object(catalog_path: Path) -> dict[str, Any]:
    resolved = resolve_proton_catalog_path(catalog_path)
    try:
        raw = read_safe_text(resolved, max_bytes=MAX_CATALOG_BYTES)
    except FileNotFoundError:
        raise CatalogError(
            f"{catalog_path} does not exist yet. Gluetun writes it on startup; "
            "run ./start-stack.sh once without --interactive, then retry."
        ) from None
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise CatalogError(f"{resolved} could not be read: {exc}") from None
    try:
        catalog = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise CatalogError(
            f"{resolved} is not a Gluetun server catalog: {exc}"
        ) from None
    if not isinstance(catalog, dict):
        raise CatalogError(f"{resolved} is not a Gluetun server catalog")
    if resolved.name == "protonvpn.json" and isinstance(catalog.get("servers"), list):
        return catalog
    provider = catalog.get("protonvpn")
    if isinstance(provider, dict) and isinstance(provider.get("servers"), list):
        return provider
    raise CatalogError(f"{resolved} contains no Proton VPN server catalog")


def catalog_timestamp(catalog_path: Path) -> int | None:
    """Return the integer catalog timestamp from split or legacy Gluetun storage."""
    provider = _load_proton_catalog_object(catalog_path)
    return catalog_timestamp_from_provider(provider)


def catalog_timestamp_from_provider(provider: Mapping[str, Any]) -> int | None:
    ts = provider.get("timestamp")
    return ts if isinstance(ts, int) and not isinstance(ts, bool) else None


def load_proton_catalog(catalog_path: Path) -> tuple[int | None, list[Any]]:
    """Parse the Proton catalog once and return (timestamp, servers)."""
    provider = _load_proton_catalog_object(catalog_path)
    servers = provider.get("servers")
    if not isinstance(servers, list):
        raise CatalogError(f"{catalog_path} contains no server list")
    return catalog_timestamp_from_provider(provider), servers


def load_servers(catalog_path: Path) -> list[Any]:
    _, servers = load_proton_catalog(catalog_path)
    return servers


def countries_from_servers(
    servers: list[Any], mode: str, *, catalog_label: str = "catalog"
) -> list[str]:
    countries = set()
    for server in servers:
        if not isinstance(server, dict) or not is_compatible(server, mode):
            continue
        country = server.get("country")
        if not isinstance(country, str) or not country:
            continue
        if not is_safe_country_name(country):
            if (
                country == country.strip()
                and "," in country
                and CATALOG_SKIPPABLE_COUNTRY.fullmatch(country) is not None
            ):
                continue
            raise CatalogError(f"{catalog_label} contains an invalid country name")
        countries.add(country)
    if not countries:
        raise CatalogError(
            f"{catalog_label} lists no WireGuard server compatible with {mode} mode"
        )
    return sorted(countries)


def countries_from_catalog(catalog_path: Path, mode: str) -> list[str]:
    """Reads the countries Gluetun can currently reach in the requested mode."""
    return countries_from_servers(
        load_servers(catalog_path), mode, catalog_label=str(catalog_path)
    )


def cities_by_country_from_servers(
    servers: list[Any], mode: str
) -> dict[str, list[dict[str, Any]]]:
    by_country: dict[str, dict[str, set[str]]] = {}
    for server in servers:
        if not isinstance(server, dict) or not is_compatible(server, mode):
            continue
        country = server.get("country")
        city = server.get("city")
        hostname = server.get("hostname")
        if not isinstance(country, str) or not is_safe_country_name(country):
            continue
        if not isinstance(city, str) or not is_safe_city_name(city):
            continue
        city_hosts = by_country.setdefault(country, {}).setdefault(city, set())
        if isinstance(hostname, str) and is_safe_hostname(hostname.lower()):
            city_hosts.add(hostname.lower())
    result: dict[str, list[dict[str, Any]]] = {}
    for country, cities_map in by_country.items():
        result[country] = [
            {
                "name": city_name,
                "server_count": len(hosts),
                "hostnames": sorted(hosts),
            }
            for city_name, hosts in sorted(cities_map.items())
        ]
    return result


def cities_by_country_from_catalog(
    catalog_path: Path, mode: str
) -> dict[str, list[dict[str, Any]]]:
    """Return compatible cities (with server counts and hostnames) per country."""
    return cities_by_country_from_servers(load_servers(catalog_path), mode)


def servers_for_selection_from_servers(
    servers: list[Any],
    mode: str,
    countries: list[str],
    cities: list[str] | None = None,
    hostnames: list[str] | None = None,
) -> dict[str, Any]:
    country_set = set(countries)
    city_set = {c.lower() for c in (cities or [])}
    host_set = {h.lower() for h in (hostnames or [])}
    matched_servers: list[dict[str, Any]] = []
    seen_countries: set[str] = set()
    seen_cities: set[str] = set()
    seen_hosts: set[str] = set()

    for server in servers:
        if not isinstance(server, dict) or not is_compatible(server, mode):
            continue
        country = server.get("country")
        if not isinstance(country, str) or country not in country_set:
            continue
        city = str(server.get("city") or "")
        host = str(server.get("hostname") or "").lower()
        if city_set and city.lower() not in city_set:
            continue
        if host_set and host not in host_set:
            continue
        matched_servers.append(server)
        seen_countries.add(country)
        if city:
            seen_cities.add(city.lower())
        if host:
            seen_hosts.add(host)

    return {
        "matched_count": len(matched_servers),
        "matched_hostnames": sorted(
            {
                str(s.get("hostname") or "").lower()
                for s in matched_servers
                if isinstance(s.get("hostname"), str) and s.get("hostname")
            }
        ),
        "missing_countries": [c for c in countries if c not in seen_countries],
        "missing_cities": [c for c in (cities or []) if c.lower() not in seen_cities],
        "missing_hostnames": [
            h for h in (hostnames or []) if h.lower() not in seen_hosts
        ],
    }


def servers_for_selection(
    catalog_path: Path,
    mode: str,
    countries: list[str],
    cities: list[str] | None = None,
    hostnames: list[str] | None = None,
) -> dict[str, Any]:
    """Check how many catalog servers match (mode, countries, cities, hostnames)."""
    return servers_for_selection_from_servers(
        load_servers(catalog_path), mode, countries, cities, hostnames
    )


def proton_server_from_servers(
    servers: list[Any], address: str
) -> tuple[str, str] | None:
    for server in servers:
        if not isinstance(server, dict):
            continue
        addresses = server.get("ips")
        if isinstance(addresses, list) and address in addresses:
            country = server.get("country")
            server_name = server.get("server_name")
            return (
                printable("" if country is None else country),
                printable("" if server_name is None else server_name),
            )
    return None


def proton_server(catalog_path: Path, address: str) -> tuple[str, str] | None:
    """Country and server name for an address in the catalog, if listed."""
    return proton_server_from_servers(load_servers(catalog_path), address)


# --------------------------------------------------------------------------
# Compose configuration and the managed .env block
# --------------------------------------------------------------------------

MODE_SWITCHES = ("VPN_PORT_FORWARDING", "PORT_FORWARD_ONLY", "SECURE_CORE_ONLY")


def compose_settings(
    config: dict[str, Any],
    *,
    profile: str = "full",
    watch_enabled: bool | None = None,
    include_extra_vpn: bool = False,
) -> list[str]:
    """The Gluetun selection and the downloads (and optional watch) bind source."""
    services = config["services"]
    environment = services["gluetun"]["environment"]
    lines = [
        str("" if environment.get(key) is None else environment.get(key))
        for key in MODE_SWITCHES
    ]
    countries = environment.get("SERVER_COUNTRIES")
    lines.append(str("" if countries is None else countries))
    if profile == "vpn-only":
        lines.append("")
    else:
        downloads = [
            volume["source"]
            for volume in services["qbittorrent"]["volumes"]
            if volume.get("type") == "bind" and volume.get("target") == "/downloads"
        ]
        if len(downloads) != 1 or "\n" in downloads[0]:
            raise ValueError("expected one line-oriented downloads bind mount")
        lines.append(downloads[0])
    if watch_enabled is not None:
        if profile == "vpn-only" or not watch_enabled:
            lines.append("")
        else:
            watches = [
                volume["source"]
                for volume in services["qbittorrent"]["volumes"]
                if volume.get("type") == "bind" and volume.get("target") == "/watch"
            ]
            if len(watches) != 1 or "\n" in watches[0]:
                raise ValueError("expected one line-oriented watch bind mount")
            lines.append(watches[0])
    if include_extra_vpn:
        for extra_key in ("SERVER_CITIES", "SERVER_HOSTNAMES", "WIREGUARD_MTU"):
            val = environment.get(extra_key)
            lines.append(str("" if val is None else val))
    if any("\n" in line for line in lines):
        raise ValueError("a resolved Gluetun setting spans several lines")
    return lines


STACK_SERVICES = ("gluetun", "qbittorrent", "trackers-sync")


def validate_compose_mounts(
    config: dict[str, Any],
    *,
    state_dir: Path,
    assets_dir: Path,
    profile: str = "full",
    proxy_enabled: bool = False,
    watch_enabled: bool = False,
    trackers_sync_enabled: bool = True,
) -> None:
    """Verify resolved Compose bind mounts and secret paths against expected roots."""
    from pathlib import Path as _Path

    state_root = state_dir.resolve(strict=False)
    assets_root = assets_dir.resolve(strict=False)
    services = config.get("services")
    if not isinstance(services, dict):
        raise TypeError("Compose configuration is missing services")

    def _resolve_src(raw_src: str) -> Path:
        candidate = _Path(raw_src)
        if not candidate.is_absolute():
            candidate = state_root / candidate
        return candidate.resolve(strict=False)

    expected_mounts: list[tuple[str, str, Path, bool]] = [
        ("gluetun", "/gluetun", (state_root / "state").resolve(strict=False), False),
        (
            "gluetun",
            "/gluetun-control",
            (assets_root / "gluetun").resolve(strict=False),
            True,
        ),
        (
            "gluetun",
            "/iptables/post-rules.txt",
            (assets_root / "gluetun/post-rules.txt").resolve(strict=False),
            True,
        ),
    ]
    if profile == "full":
        expected_mounts.append(
            (
                "qbittorrent",
                "/config",
                (state_root / "qbittorrent/config").resolve(strict=False),
                False,
            )
        )
        if trackers_sync_enabled:
            expected_mounts.append(
                (
                    "trackers-sync",
                    "/usr/local/bin/sync-qbittorrent-trackers.sh",
                    (assets_root / "qbittorrent/sync-trackers.sh").resolve(
                        strict=False
                    ),
                    True,
                )
            )
        elif "trackers-sync" in services:
            raise ValueError(
                "service trackers-sync must be omitted when TRACKER_MODE=private"
            )
    elif profile == "vpn-only":
        for forbidden_svc in ("qbittorrent", "trackers-sync"):
            if forbidden_svc in services:
                raise ValueError(
                    f"service {forbidden_svc} must be omitted when "
                    "STACK_PROFILE=vpn-only"
                )
    if proxy_enabled:
        expected_mounts.append(
            (
                "vpn-proxy",
                "/usr/local/bin/proxy-guard.py",
                (assets_root / "gluetun/proxy-guard.py").resolve(strict=False),
                True,
            )
        )

    for service_name, target, expected_source, require_ro in expected_mounts:
        service = services.get(service_name)
        if not isinstance(service, dict):
            raise TypeError(f"Compose configuration is missing service {service_name}")
        volumes = service.get("volumes")
        if not isinstance(volumes, list):
            raise TypeError(f"service {service_name} has no resolved volume mounts")
        matches = [
            vol
            for vol in volumes
            if isinstance(vol, dict)
            and vol.get("type") == "bind"
            and vol.get("target") == target
        ]
        if len(matches) != 1:
            raise ValueError(
                f"service {service_name} must define one bind mount for {target}"
            )
        mount = matches[0]
        source = mount.get("source")
        if not isinstance(source, str) or _resolve_src(source) != expected_source:
            raise ValueError(
                f"service {service_name} mount {target} uses an unexpected host path"
            )
        if require_ro and mount.get("read_only") is not True:
            raise ValueError(f"service {service_name} mount {target} must be read-only")

    if profile == "full":
        qbt_service = services.get("qbittorrent")
        if isinstance(qbt_service, dict) and isinstance(
            qbt_service.get("volumes"), list
        ):
            watch_matches = [
                vol
                for vol in qbt_service["volumes"]
                if isinstance(vol, dict)
                and vol.get("type") == "bind"
                and vol.get("target") == "/watch"
            ]
            if watch_enabled:
                if len(watch_matches) != 1:
                    raise ValueError(
                        "service qbittorrent must define one bind mount for /watch"
                    )
                watch_mount = watch_matches[0]
                watch_src = watch_mount.get("source")
                if not isinstance(watch_src, str) or not watch_src.strip():
                    raise ValueError(
                        "service qbittorrent mount /watch must use a host directory"
                    )
                if watch_mount.get("read_only") is True:
                    raise ValueError(
                        "service qbittorrent mount /watch must be read-write"
                    )
            elif watch_matches:
                raise ValueError(
                    "service qbittorrent must not mount /watch when "
                    "TORRENT_WATCH_PATH is unset"
                )

    secrets_cfg = config.get("secrets")
    if not isinstance(secrets_cfg, dict):
        raise TypeError("Compose configuration is missing secrets")
    required_secrets = ["wireguard_private_key"]
    if proxy_enabled:
        required_secrets.extend(PROXY_SECRET_FILES)
    for secret_name in required_secrets:
        secret_obj = secrets_cfg.get(secret_name)
        if not isinstance(secret_obj, dict) or not isinstance(
            secret_obj.get("file"), str
        ):
            raise TypeError(f"Compose secret {secret_name} must use a host file")
        expected_secret = (state_root / "secrets" / secret_name).resolve(strict=False)
        if _resolve_src(secret_obj["file"]) != expected_secret:
            raise ValueError(f"Compose secret {secret_name} escapes state_dir")

    if proxy_enabled:
        networks_cfg = config.get("networks")
        if not isinstance(networks_cfg, dict):
            raise TypeError("Compose configuration is missing proxy networks")
        for net_name in ("proxy-upstream", "vpn-clients"):
            net_obj = networks_cfg.get(net_name)
            if not isinstance(net_obj, dict) or net_obj.get("internal") is not True:
                raise ValueError(
                    f"Compose network {net_name} must set internal: true"
                )


def _validate_bind_directory(
    target: Path,
    label: str,
    *,
    roots: list[Path],
) -> Path:
    _reject_unsafe_path_chars(str(target), label)
    resolved = target.resolve(strict=True)
    if not resolved.is_dir():
        raise ValueError(f"{label} must be a directory")
    for root in roots:
        if any(resolved.samefile(path) for path in (root, *root.parents)):
            raise ValueError(f"{label} must not contain stack code or state")

    # Compare identities as well as resolving symlinks. APFS can present the
    # same directory under differently capitalized names.
    protected_names = (
        ".devcontainer",
        ".git",
        ".github",
        ".monitor",
        "assets",
        "contrib",
        "dist",
        "docs",
        "geoip",
        "gluetun",
        "lib",
        "macos-app",
        "packaging",
        "qbittorrent",
        "secrets",
        "state",
        "tests",
    )
    for root in roots:
        for name in protected_names:
            protected = root / name
            is_symlink = protected.is_symlink()
            exists = protected.exists()
            if not exists and not is_symlink:
                continue
            overlaps = exists and any(
                protected.samefile(path) for path in (resolved, *resolved.parents)
            )
            if not overlaps and is_symlink:
                link_target = protected.resolve(strict=False)
                overlaps = any(
                    path.exists() and resolved.samefile(path)
                    for path in (link_target, *link_target.parents)
                )
            if overlaps:
                raise ValueError(f"{label} overlaps protected directory {name}")
    return resolved


def validate_host_paths(
    downloads: Path | None,
    *,
    watch: Path | None = None,
    code_dir: Path | None = None,
    state_dir: Path | None = None,
    auth_file: Path | None = None,
    require_downloads: bool = True,
) -> None:
    """Keep host bind mounts separate from code, credentials, state, and each other."""
    import tomllib
    from pathlib import Path as _Path

    state_root = (_Path.cwd() if state_dir is None else state_dir).resolve(strict=True)
    code_root = (state_root if code_dir is None else code_dir).resolve(strict=True)
    _reject_unsafe_path_chars(str(state_root), "GLUETUN_STACK_HOME")
    roots = [state_root] if code_root == state_root else [state_root, code_root]

    downloads_resolved: Path | None = None
    if require_downloads:
        if downloads is None:
            raise ValueError("DOWNLOADS_PATH must be a directory")
        downloads_resolved = _validate_bind_directory(
            downloads, "DOWNLOADS_PATH", roots=roots
        )

    watch_resolved: Path | None = None
    if watch is not None:
        watch_resolved = _validate_bind_directory(
            watch, "TORRENT_WATCH_PATH", roots=roots
        )

    if downloads_resolved is not None and watch_resolved is not None:
        dl_overlaps = any(
            watch_resolved.samefile(path)
            for path in (downloads_resolved, *downloads_resolved.parents)
        )
        watch_overlaps = any(
            downloads_resolved.samefile(path)
            for path in (watch_resolved, *watch_resolved.parents)
        )
        if dl_overlaps or watch_overlaps:
            raise ValueError("TORRENT_WATCH_PATH must not overlap DOWNLOADS_PATH")

    if auth_file is None:
        auth_path = (
            state_root / "gluetun/control-server-auth.toml"
            if code_root == state_root
            else state_root / "assets/gluetun/control-server-auth.toml"
        )
    else:
        auth_path = auth_file
    try:
        policy = tomllib.loads(read_safe_text(auth_path, max_bytes=16384))
    except (OSError, ValueError) as exc:
        raise ValueError(f"restore a regular, readable {auth_path}") from exc
    if policy != DENY_ALL_POLICY:
        raise ValueError(f"restore the deny-all policy in {auth_path}")


def _parse_compose_rows(text: str) -> list[dict[str, Any]]:
    try:
        rows = json.loads(text)
    except json.JSONDecodeError:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        raise TypeError("expected a Compose container listing")
    for row in rows:
        if not isinstance(row, dict):
            raise TypeError("expected a Compose container object")
    return rows


def _oneoff_label(row: dict[str, Any]) -> bool | None:
    if "Labels" not in row or row["Labels"] is None:
        return None
    labels = row["Labels"]
    if isinstance(labels, str):
        for item in labels.split(","):
            key, sep, value = item.partition("=")
            if (
                sep
                and key.strip() == "com.docker.compose.oneoff"
                and value.strip().lower() == "true"
            ):
                return True
        return False
    if isinstance(labels, dict):
        return (
            str(labels.get("com.docker.compose.oneoff", "")).strip().lower() == "true"
        )
    return False


def compose_needs_label_ids(text: str) -> list[str]:
    """Return IDs from Compose 2.20-style rows that carry State but no Labels."""
    rows = _parse_compose_rows(text)
    missing: list[str] = []
    for row in rows:
        if _oneoff_label(row) is not None or not row.get("State"):
            continue
        identifier = row.get("ID")
        if (
            isinstance(identifier, str)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", identifier)
            and identifier not in missing
        ):
            missing.append(identifier)
    return missing


def _lookup_oneoff(
    identifier: str, extra_oneoff: dict[str, bool] | None
) -> bool | None:
    if not extra_oneoff:
        return None
    if identifier in extra_oneoff:
        return extra_oneoff[identifier]
    for full_id, is_oneoff in extra_oneoff.items():
        if full_id.startswith(identifier) or identifier.startswith(full_id):
            return is_oneoff
    return None


def compose_inventory(
    text: str,
    extra_oneoff: dict[str, bool] | None = None,
    *,
    include_proxy: bool = False,
) -> list[str]:
    """Extract one container ID per service from Compose JSON or JSON Lines."""
    expected_services = ALL_STACK_SERVICES if include_proxy else STACK_SERVICES
    rows = _parse_compose_rows(text)
    ids: dict[str, str] = {}
    for row in rows:
        service = row["Service"]
        identifier = row["ID"]
        if (
            service not in expected_services
            or not isinstance(identifier, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", identifier)
        ):
            raise ValueError("unexpected container inventory; expected one per service")
        oneoff = _oneoff_label(row)
        if oneoff is None:
            oneoff = _lookup_oneoff(identifier, extra_oneoff)
        if oneoff is True:
            state = str(row.get("State", "")).strip().lower()
            if state in ("exited", "dead", "created"):
                continue
            raise ValueError("unexpected running one-off container in inventory")
        if service in ids:
            raise ValueError("unexpected container inventory; expected one per service")
        ids[service] = identifier
    return [ids.get(service, "-") for service in expected_services]


def write_managed_env(env_path: Path, managed: dict[str, str]) -> None:
    """Replaces the managed block in .env atomically via unified dotenv writer."""
    update_dotenv_atomically(env_path, managed=managed)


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
    return problems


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


def qbt_backfill_missing_defaults(config_text: str) -> tuple[str, list[str]]:
    """Insert missing upgrade-required safety defaults without overwriting keys."""
    normalized, error = _parse_qbt_config(config_text)
    if error is not None or normalized is None:
        return config_text, []

    missing_by_section: dict[str, list[tuple[str, str]]] = {}
    added: list[str] = []
    for section, key, value in QBT_UPGRADE_SAFE_DEFAULTS:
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
    post_problems = qbt_config_problems(updated)
    if post_problems:
        raise ValueError(
            "backfilling hardened qBittorrent defaults failed validation: "
            + "; ".join(post_problems)
        )
    return updated, added


def _atomic_replace_qbt_config(directory: int, leaf: str, payload: bytes) -> None:
    import secrets
    from contextlib import suppress

    temp_name = f".{leaf}.tmp-{secrets.token_hex(16)}"
    write_fd = os.open(
        temp_name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
        dir_fd=directory,
    )
    try:
        with os.fdopen(write_fd, "wb") as out:
            os.fchmod(out.fileno(), 0o600)
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp_name, leaf, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temp_name, dir_fd=directory)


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
        current = _open_dir_fd(config_root)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"could not inspect {ADDITIONAL_TRACKERS_URL_CACHE_REL}: {exc}"
    try:
        for part in parent_parts:
            try:
                nxt = _open_dir_fd(part, parent=current)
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
        current = _open_dir_fd(config_root)
    except FileNotFoundError:
        return False
    try:
        for part in parent_parts:
            try:
                nxt = _open_dir_fd(part, parent=current)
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
        current = _open_dir_fd(config_root)
    except FileNotFoundError:
        if tracker_mode == "private":
            _remove_url_trackers_cache(config_root)
        return "missing"
    try:
        for part in rel_dir.parts:
            try:
                nxt = _open_dir_fd(part, parent=current)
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
                _atomic_replace_qbt_config(
                    current, leaf, updated_text.encode("utf-8")
                )
                updated_any = True
    finally:
        os.close(current)

    if tracker_mode == "private" and _remove_url_trackers_cache(config_root):
        updated_any = True

    if not found_any:
        return "updated" if updated_any else "missing"
    return "updated" if updated_any else "unchanged"


def _qbt_prepare_config_impl(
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
        current = _open_dir_fd(".")
        try:
            for part in rel_root:
                if part == ".":
                    continue
                with suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=current)
                nxt = _open_dir_fd(part, parent=current)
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
            nxt = _open_dir_fd(part, parent=current)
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
        if backfill_missing and not problems and not installed:
            updated_text, added = qbt_backfill_missing_defaults(config_text)
            if added:
                _atomic_replace_qbt_config(current, leaf, updated_text.encode("utf-8"))
                migrated = True
            if new_text is not None:
                updated_new, new_added = qbt_backfill_missing_defaults(new_text)
                if new_added:
                    _atomic_replace_qbt_config(
                        current, new_leaf, updated_new.encode("utf-8")
                    )
                    migrated = True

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
    action, problems = _qbt_prepare_config_impl(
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

    current = _open_dir_fd(config_root)
    try:
        for part in parent_parts:
            try:
                nxt = _open_dir_fd(part, parent=current)
            except FileNotFoundError:
                if not enabled:
                    return "unchanged"
                os.mkdir(part, 0o700, dir_fd=current)
                nxt = _open_dir_fd(part, parent=current)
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
            _atomic_replace_qbt_config(current, leaf, payload)
            return "updated"

        if WATCHED_FOLDERS_KEY not in data:
            return "unchanged"
        data.pop(WATCHED_FOLDERS_KEY, None)
        payload = (json.dumps(data, indent=4, sort_keys=True) + "\n").encode("utf-8")
        _atomic_replace_qbt_config(current, leaf, payload)
        return "removed"
    finally:
        os.close(current)


def same_value(actual: object, expected: object) -> bool:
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


# --------------------------------------------------------------------------
# Addresses, routes, and sockets observed in the namespace
# --------------------------------------------------------------------------

def _is_public_echo_ipv4(address: Any) -> bool:
    import ipaddress

    if (
        address.is_loopback
        or address.is_unspecified
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.packed[0] == 0
    ):
        return False
    blocked = (
        ipaddress.IPv4Network("10.0.0.0/8"),
        ipaddress.IPv4Network("100.64.0.0/10"),
        ipaddress.IPv4Network("172.16.0.0/12"),
        ipaddress.IPv4Network("192.168.0.0/16"),
        ipaddress.IPv4Network("198.18.0.0/15"),
    )
    return not any(address in net for net in blocked)


def _is_public_echo_ipv6(address: Any) -> bool:
    import ipaddress

    if (
        address.scope_id is not None
        or address.is_loopback
        or address.is_unspecified
        or address.is_link_local
        or address.is_site_local
        or address.is_multicast
        or address.ipv4_mapped is not None
        or (address.packed[0] & 0xFE) == 0xFC
    ):
        return False
    allowed = (
        ipaddress.IPv6Network("2000::/3"),
        ipaddress.IPv6Network("64:ff9b::/96"),
        ipaddress.IPv6Network("64:ff9b:1::/48"),
    )
    return any(address in net for net in allowed)


def canonical_ipv4(text: str) -> str | None:
    """Return canonical public IPv4 string, rejecting non-public and octal forms."""
    import ipaddress

    try:
        address = ipaddress.IPv4Address(text.strip())
    except ipaddress.AddressValueError:
        return None
    return str(address) if _is_public_echo_ipv4(address) else None


def canonical_ipv6(text: str) -> str | None:
    """Return canonical global/NAT64 IPv6 string, rejecting local/mapped forms."""
    import ipaddress

    try:
        address = ipaddress.IPv6Address(text.strip())
    except ipaddress.AddressValueError:
        return None
    return str(address) if _is_public_echo_ipv6(address) else None


def is_safe_https_echo_url(value: str) -> bool:
    """Validate an HTTPS echo URL against userinfo, non-public IPs, and local names."""
    import unicodedata
    from urllib.parse import urlsplit

    if not value or any(
        ch.isspace()
        or ch in ("$", "'", '"', "\\")
        or unicodedata.category(ch).startswith("C")
        for ch in value
    ):
        return False
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return False
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.hostname
        or (port is not None and not 1 <= port <= 65535)
    ):
        return False
    host = parsed.hostname.rstrip(".").lower()
    if not host or host == "localhost" or host.endswith(
        (".localhost", ".local", ".localdomain", ".internal", ".home.arpa")
    ):
        return False
    if ":" in host:
        return canonical_ipv6(host) is not None
    if re.fullmatch(
        r"(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+)){0,3}", host
    ):
        return canonical_ipv4(host) is not None
    if len(host) > 253:
        return False
    labels = host.split(".")
    if len(labels) < 2 or labels[-1].isdigit():
        return False
    return all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in labels
    )


def ipv6_global_routes(table: str) -> list[str]:
    """Routes whose destination overlaps global unicast or NAT64 space.

    Every route is examined, not only the default one: a more specific route
    carries traffic off the machine with no default present. A destination this
    parser cannot read raises, because skipping it would produce the same empty
    result as the normal passing state.
    """
    import ipaddress

    off_link_prefixes = (
        ipaddress.IPv6Network("2000::/3"),
        ipaddress.IPv6Network("64:ff9b::/96"),
        ipaddress.IPv6Network("64:ff9b:1::/48"),
    )
    found = []
    saw_throw = False
    for line in table.splitlines():
        # A multipath route continues on indented "nexthop ..." lines.
        if not line.strip() or line[:1].isspace():
            continue
        fields = line.split()
        destination = fields[0]
        # These answer with an error or stay host/link-local instead of
        # forwarding off-host, so they carry nothing out of the namespace.
        if destination in (
            "unreachable",
            "blackhole",
            "prohibit",
            "local",
            "broadcast",
            "multicast",
            "anycast",
        ):
            continue
        # `throw` ends lookup in its own policy table; preserve forwarding matches
        # from other tables and only fail closed if no forwarding route is found.
        if destination == "throw":
            saw_throw = True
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
        if any(network.overlaps(prefix) for prefix in off_link_prefixes):
            found.append(line)
    if found:
        return found
    if saw_throw:
        raise ValueError("unreadable IPv6 route destination: 'throw'")
    return found


def _decode_proc_socket_address(
    hex_local: str,
) -> Any:
    import ipaddress

    raw = bytes.fromhex(hex_local)
    # The kernel writes each 32-bit word in host byte order, so every
    # four-byte group reads back reversed on little-endian machines.
    address = ipaddress.ip_address(
        b"".join(raw[at : at + 4][::-1] for at in range(0, len(raw), 4))
    )
    # A dual-stack wildcard bind appears as ::ffff:0.0.0.0, which has to
    # compare against tun0 as the IPv4 address it really is.
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def _has_proc_socket_header(lines: list[str]) -> bool:
    return any(
        "local_address" in line and ("rem_address" in line or "remote_address" in line)
        for line in lines
    )


def listen_binding(
    addresses: str,
    sockets: str,
    port: int,
    udp_sockets: str | None = None,
) -> str:
    """Where the namespace listens on PORT, relative to tun0's addresses.

    Returns "no-tunnel-interface", "not-listening", "bound <addrs>" when every
    listener sits on a tun0 address, or "elsewhere <addrs>" otherwise. Both
    families of tun0 count: libtorrent binds the interface's link-local IPv6
    alongside its IPv4, and uTP/DHT bind UDP sockets alongside TCP.
    """
    import ipaddress

    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("listen port must be between 1 and 65535")
    socket_lines = sockets.splitlines()
    if not _has_proc_socket_header(socket_lines):
        raise ValueError("missing /proc/net/tcp* header")
    udp_lines: list[str] = []
    if udp_sockets is not None:
        udp_lines = udp_sockets.splitlines()
        if not _has_proc_socket_header(udp_lines):
            raise ValueError("missing /proc/net/udp* header")

    tunnel: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    other_interfaces: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for line in addresses.splitlines():
        fields = line.split()
        if len(fields) > 3 and fields[2] in ("inet", "inet6"):
            try:
                address = ipaddress.ip_address(fields[3].split("/")[0])
            except ValueError:
                continue
            if fields[1] == "tun0":
                tunnel.add(address)
            else:
                other_interfaces.add(address)

    bound: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for line in socket_lines:
        fields = line.split()
        # A socket entry starts with "<index>:"; the header line does not.
        # Field 3 is the state, and 0A is TCP_LISTEN.
        if len(fields) < 4 or not fields[0].endswith(":") or fields[3] != "0A":
            continue
        local, _, hex_port = fields[1].rpartition(":")
        if int(hex_port, 16) != port:
            continue
        bound.add(_decode_proc_socket_address(local))

    for line in udp_lines:
        fields = line.split()
        # Unconnected bound UDP sockets (uTP, DHT) report state 07 (TCP_CLOSE)
        # with remote port 0000 in /proc/net/udp and /proc/net/udp6.
        if len(fields) < 4 or not fields[0].endswith(":") or fields[3] != "07":
            continue
        local, _, hex_port = fields[1].rpartition(":")
        _, _, rem_port = fields[2].rpartition(":")
        if int(hex_port, 16) != port or int(rem_port, 16) != 0:
            continue
        bound.add(_decode_proc_socket_address(local))

    if not bound:
        return "not-listening" if tunnel else "no-tunnel-interface"
    elsewhere = bound - tunnel
    overlap = bound & tunnel & other_interfaces
    listed = ", ".join(str(a) for a in sorted(elsewhere or bound, key=str))
    if not elsewhere:
        if overlap:
            ambiguous = ", ".join(str(a) for a in sorted(overlap, key=str))
            return "ambiguous " + ambiguous
        return "bound " + listed
    has_interfaces = bool(tunnel or other_interfaces)
    if not has_interfaces or any(
        item.is_unspecified or item in other_interfaces for item in elsewhere
    ):
        return "elsewhere " + listed
    return "unassigned " + listed


def gluetun_env_settings(
    env_text: str,
    *,
    proxy_enabled: bool = False,
    expected_dns_resolvers: str | None = None,
    expected_block_ads: str | None = None,
    expected_block_surveillance: str | None = None,
) -> tuple[list[str], list[str]]:
    """Extract Gluetun VPN mode/country env vars and check containment settings."""
    env: dict[str, str] = {}
    for line in env_text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            env[key] = value

    violations: list[str] = []
    firewall_key = "FIREWALL_ENABLED_DISABLING_IT_SHOOTS_YOU_IN_YOUR_FOOT"
    if env.get(firewall_key) != "on":
        violations.append(f"Gluetun {firewall_key} must be 'on'")
    if env.get("FIREWALL", "on") != "on":
        violations.append("Gluetun FIREWALL must be 'on'")
    if env.get("VPN_SERVICE_PROVIDER", "protonvpn") != "protonvpn":
        violations.append("Gluetun VPN_SERVICE_PROVIDER must be 'protonvpn'")
    if env.get("VPN_TYPE", "wireguard") != "wireguard":
        violations.append("Gluetun VPN_TYPE must be 'wireguard'")
    if env.get("VPN_INTERFACE", "tun0") != "tun0":
        violations.append("Gluetun VPN_INTERFACE must be 'tun0'")
    if env.get("HTTP_CONTROL_SERVER_ADDRESS") != "127.0.0.1:8000":
        violations.append("Gluetun control server must bind to 127.0.0.1:8000")
    if (
        env.get("HTTP_CONTROL_SERVER_AUTH_CONFIG_FILEPATH")
        != "/gluetun-control/control-server-auth.toml"
        or env.get("HTTP_CONTROL_SERVER_AUTH_DEFAULT_ROLE", "{}") != "{}"
    ):
        violations.append("Gluetun must use only the mounted deny-all control policy")
    for empty_key in (
        "FIREWALL_OUTBOUND_SUBNETS",
        "FIREWALL_INPUT_PORTS",
        "FIREWALL_VPN_INPUT_PORTS",
        "EXTRA_SUBNETS",
        "DNS_UPSTREAM_PLAIN_ADDRESSES",
        "DNS_REBINDING_PROTECTION_EXEMPT_HOSTNAMES",
        "DNS_PUBLIC_NAMES_AS_LOCAL",
    ):
        if env.get(empty_key, "").strip():
            violations.append(f"Gluetun {empty_key} must be empty")
    if env.get("DNS_KEEP_NAMESERVER", "off") != "off":
        violations.append("Gluetun DNS_KEEP_NAMESERVER must be 'off'")
    for server_key in ("DNS_SERVER", "DOT"):
        if server_key in env and env[server_key] != "on":
            violations.append(f"Gluetun {server_key} must be 'on'")
    for addr_key in ("DNS_ADDRESS", "DNS_PLAINTEXT_ADDRESS"):
        if env.get(addr_key, "127.0.0.1") not in ("", "127.0.0.1"):
            violations.append(f"Gluetun {addr_key} must be '127.0.0.1'")
    if env.get("DNS_UPSTREAM_RESOLVER_TYPE", "dot") != "dot":
        violations.append("Gluetun DNS_UPSTREAM_RESOLVER_TYPE must be 'dot'")
    if "DNS_UPSTREAM_RESOLVERS" in env:
        try:
            actual_resolvers = parse_dns_resolvers(env["DNS_UPSTREAM_RESOLVERS"])
        except ValueError:
            actual_resolvers = None
            violations.append(
                "Gluetun DNS_UPSTREAM_RESOLVERS must use only allowlisted DoT providers"
            )
        if (
            actual_resolvers is not None
            and expected_dns_resolvers is not None
            and actual_resolvers != expected_dns_resolvers
        ):
            violations.append(
                f"Gluetun DNS_UPSTREAM_RESOLVERS is '{actual_resolvers}', "
                f"expected '{expected_dns_resolvers}'"
            )
    for ipv6_key in ("DNS_UPSTREAM_IPV6", "DOT_IPV6"):
        if env.get(ipv6_key, "off") != "off":
            violations.append(f"Gluetun {ipv6_key} must be 'off'")
    for malicious_key in ("BLOCK_MALICIOUS", "DOT_BLOCK_MALICIOUS"):
        if malicious_key in env and env[malicious_key] != "on":
            violations.append(f"Gluetun {malicious_key} must be 'on'")
    for block_key, expected_val in (
        ("BLOCK_ADS", expected_block_ads),
        ("BLOCK_SURVEILLANCE", expected_block_surveillance),
    ):
        actual_val = env.get(block_key, "off")
        if actual_val not in ("on", "off"):
            violations.append(f"Gluetun {block_key} must be 'on' or 'off'")
        elif expected_val is not None and actual_val != expected_val:
            violations.append(
                f"Gluetun {block_key} is '{actual_val}', expected '{expected_val}'"
            )
    if proxy_enabled:
        if env.get("HTTPPROXY") != "on":
            violations.append(
                "Gluetun HTTPPROXY must be 'on' when VPN_PROXY_ENABLED=1"
            )
        for retro_key in ("PROXY", "TINYPROXY"):
            if (env.get(retro_key) or "off") != "off":
                violations.append(f"Gluetun {retro_key} must be 'off'")
        if env.get("HTTPPROXY_LISTENING_ADDRESS") != ":8889":
            violations.append("Gluetun HTTPPROXY_LISTENING_ADDRESS must be ':8889'")
        if env.get("HTTPPROXY_STEALTH") != "on":
            violations.append("Gluetun HTTPPROXY_STEALTH must be 'on'")
        if env.get("HTTPPROXY_LOG", "off") != "off":
            violations.append("Gluetun HTTPPROXY_LOG must be 'off'")
        for inline_cred in ("HTTPPROXY_USER", "HTTPPROXY_PASSWORD"):
            if env.get(inline_cred, ""):
                violations.append(
                    f"Gluetun {inline_cred} must be empty (use secret files)"
                )
        if (
            env.get("HTTPPROXY_USER_SECRETFILE")
            != "/run/secrets/proxy_upstream_user"
        ):
            violations.append(
                "Gluetun HTTPPROXY_USER_SECRETFILE must point to "
                "/run/secrets/proxy_upstream_user"
            )
        if (
            env.get("HTTPPROXY_PASSWORD_SECRETFILE")
            != "/run/secrets/proxy_upstream_password"
        ):
            violations.append(
                "Gluetun HTTPPROXY_PASSWORD_SECRETFILE must point to "
                "/run/secrets/proxy_upstream_password"
            )
    else:
        # The image leaves HTTPPROXY empty when disabled; check every alias
        # independently so HTTPPROXY=off cannot mask PROXY=on or TINYPROXY=on.
        for proxy_key in ("HTTPPROXY", "PROXY", "TINYPROXY"):
            if (env.get(proxy_key) or "off") != "off":
                violations.append(f"Gluetun {proxy_key} must be 'off'")
    if env.get("SHADOWSOCKS", "off") != "off":
        violations.append("Gluetun SHADOWSOCKS must be 'off'")
    if env.get("SOCKS5_ENABLED", "off") != "off":
        violations.append("Gluetun SOCKS5_ENABLED must be 'off'")
    if env.get("VERSION_INFORMATION", "off") != "off":
        violations.append("Gluetun VERSION_INFORMATION must be 'off'")
    if env.get("UPDATER_PERIOD", "0") not in ("", "0", "0s"):
        violations.append("Gluetun UPDATER_PERIOD must be '0'")

    fields = [
        printable(env.get("VPN_PORT_FORWARDING", "")),
        printable(env.get("PORT_FORWARD_ONLY", "")),
        printable(env.get("SECURE_CORE_ONLY", "")),
        printable(env.get("SERVER_COUNTRIES", "")),
    ]
    return fields, violations


def _has_dns_drop_rules(lines: list[str]) -> bool:
    """Check the exact OUTPUT prefix installed by gluetun/post-rules.txt."""
    rules = (line.split() for line in lines)
    output = [rule for rule in rules if rule[:2] == ["-A", "OUTPUT"]]
    if not output or output[0] != ["-A", "OUTPUT", "-o", "lo", "-j", "ACCEPT"]:
        return False

    # iptables -S may include the explicit match module. Match whole rules
    # so a second negation, extra constraint or earlier jump cannot pass.
    for proto in ("tcp", "udp"):
        prefix = ["-A", "OUTPUT", "!", "-o", "tun0", "-p", proto]
        suffix = ["--dport", "53", "-j", "DROP"]
        supported = (prefix + suffix, [*prefix, "-m", proto, *suffix])
        if not any(rule in supported for rule in output[1:3]):
            return False
    return True


def _rule_flag_value(tokens: list[str], flag: str) -> tuple[bool, bool, str | None]:
    for idx in range(2, len(tokens) - 1):
        if tokens[idx] == flag:
            negated = idx > 2 and tokens[idx - 1] == "!"
            return True, negated, tokens[idx + 1]
    return False, False, None


def _is_established_conntrack(tokens: list[str]) -> bool:
    for flag in ("--ctstate", "--state"):
        present, negated, raw_states = _rule_flag_value(tokens, flag)
        if present:
            if negated or not raw_states:
                return False
            states = {
                item.strip().upper()
                for item in raw_states.split(",")
                if item.strip()
            }
            return bool(states) and states <= {"ESTABLISHED", "RELATED"}
    return False


def _is_local_subnet(cidr: str, *, ipv6: bool) -> bool:
    import ipaddress

    try:
        if ipv6:
            v6_net = ipaddress.IPv6Network(cidr, strict=False)
            if v6_net.prefixlen == 0:
                return False
            local_v6 = (
                ipaddress.IPv6Network("::1/128"),
                ipaddress.IPv6Network("fc00::/7"),
                ipaddress.IPv6Network("fe80::/10"),
            )
            return any(v6_net.subnet_of(prefix) for prefix in local_v6)
        v4_net = ipaddress.IPv4Network(cidr, strict=False)
    except ValueError:
        return False
    if v4_net.prefixlen == 0:
        return False
    local_v4 = (
        ipaddress.IPv4Network("10.0.0.0/8"),
        ipaddress.IPv4Network("100.64.0.0/10"),
        ipaddress.IPv4Network("127.0.0.0/8"),
        ipaddress.IPv4Network("169.254.0.0/16"),
        ipaddress.IPv4Network("172.16.0.0/12"),
        ipaddress.IPv4Network("192.168.0.0/16"),
    )
    return any(v4_net.subnet_of(prefix) for prefix in local_v4)


def _is_ipv6_link_local_multicast(cidr: str) -> bool:
    import ipaddress

    try:
        v6_net = ipaddress.IPv6Network(cidr, strict=False)
    except ValueError:
        return False
    return v6_net.prefixlen > 0 and v6_net.subnet_of(
        ipaddress.IPv6Network("ff02::/16")
    )


def _is_valid_port_spec(dport: str, *, forbidden: tuple[int, ...]) -> bool:
    lo_str, sep, hi_str = dport.partition(":")
    if not lo_str.isdigit() or (sep and not hi_str.isdigit()):
        return False
    lo_port = int(lo_str)
    hi_port = int(hi_str) if sep else lo_port
    if not (1 <= lo_port <= hi_port <= 65535):
        return False
    return not any(lo_port <= reserved <= hi_port for reserved in forbidden)


def _is_safe_output_accept(tokens: list[str], *, ipv6: bool) -> bool:
    import ipaddress

    has_o, neg_o, out_iface = _rule_flag_value(tokens, "-o")
    if has_o and not neg_o and out_iface in ("lo", "tun0"):
        return True
    if _is_established_conntrack(tokens):
        return True
    has_d, neg_d, raw_dst = _rule_flag_value(tokens, "-d")
    if not has_d or neg_d or not raw_dst:
        return False
    if _is_local_subnet(raw_dst, ipv6=ipv6):
        return True
    if ipv6:
        return _is_ipv6_link_local_multicast(raw_dst)
    try:
        v4_net = ipaddress.IPv4Network(raw_dst, strict=False)
    except ValueError:
        return False
    if v4_net.prefixlen != 32:
        return False
    has_p, neg_p, proto = _rule_flag_value(tokens, "-p")
    has_dp, neg_dp, dport = _rule_flag_value(tokens, "--dport")
    if (
        not has_p
        or neg_p
        or proto not in ("tcp", "udp")
        or not has_dp
        or neg_dp
        or not dport
    ):
        return False
    return _is_valid_port_spec(dport, forbidden=(53,))


def _is_safe_input_accept(tokens: list[str], *, ipv6: bool) -> bool:
    has_i, neg_i, in_iface = _rule_flag_value(tokens, "-i")
    if has_i and not neg_i and in_iface == "lo":
        return True
    if _is_established_conntrack(tokens):
        return True
    if not has_i or neg_i or not in_iface:
        return False
    if in_iface == "tun0":
        has_p, neg_p, proto = _rule_flag_value(tokens, "-p")
        has_dp, neg_dp, dport = _rule_flag_value(tokens, "--dport")
        if (
            not has_p
            or neg_p
            or proto not in ("tcp", "udp")
            or not has_dp
            or neg_dp
            or not dport
        ):
            return False
        return _is_valid_port_spec(dport, forbidden=(53, 8000, 8080))
    has_d, neg_d, raw_dst = _rule_flag_value(tokens, "-d")
    if has_d and not neg_d and raw_dst:
        if _is_local_subnet(raw_dst, ipv6=ipv6):
            return True
        if ipv6 and _is_ipv6_link_local_multicast(raw_dst):
            return True
    has_s, neg_s, raw_src = _rule_flag_value(tokens, "-s")
    if has_s and not neg_s and raw_src and _is_local_subnet(raw_src, ipv6=ipv6):
        return True
    if ipv6:
        has_p, neg_p, proto = _rule_flag_value(tokens, "-p")
        if has_p and not neg_p and proto in ("ipv6-icmp", "icmpv6"):
            return True
    return False


def _firewall_rule_problem(rules_text: str, *, ipv6: bool) -> str | None:
    family = "IPv6" if ipv6 else "IPv4"
    lines = [line.strip() for line in rules_text.splitlines() if line.strip()]
    if not lines:
        raise ValueError(f"empty {family} firewall rule table")
    for chain in ("INPUT", "OUTPUT", "FORWARD"):
        if f"-P {chain} DROP" not in lines:
            return f"Gluetun's {family} firewall policy for {chain} is not DROP"
    if not _has_dns_drop_rules(lines):
        return (
            f"Gluetun's {family} firewall must start OUTPUT with loopback ACCEPT "
            "and the non-tunnel TCP and UDP port-53 drop rules"
        )
    parsed_rules = [line.split() for line in lines]
    output_rules = [rule for rule in parsed_rules if rule[:2] == ["-A", "OUTPUT"]]
    for rule in output_rules[3:]:
        if "-g" in rule[2:]:
            return f"Gluetun's {family} OUTPUT chain contains an unexpected goto rule"
        has_j, neg_j, target = _rule_flag_value(rule, "-j")
        if not has_j or neg_j or target not in ("ACCEPT", "DROP", "REJECT", "RETURN"):
            return (
                f"Gluetun's {family} OUTPUT chain contains an unverified jump target"
            )
        if target == "ACCEPT" and not _is_safe_output_accept(rule, ipv6=ipv6):
            return (
                f"Gluetun's {family} OUTPUT chain permits non-tunnel egress outside "
                "loopback, local subnets, and VPN endpoints"
            )
    for rule in parsed_rules:
        if len(rule) < 2 or rule[0] != "-A" or rule[1] not in ("INPUT", "FORWARD"):
            continue
        chain = rule[1]
        if "-g" in rule[2:]:
            return (
                f"Gluetun's {family} {chain} chain contains an unexpected goto rule"
            )
        has_j, neg_j, target = _rule_flag_value(rule, "-j")
        if not has_j or neg_j or target not in ("ACCEPT", "DROP", "REJECT", "RETURN"):
            return (
                f"Gluetun's {family} {chain} chain contains an unverified jump target"
            )
        if target == "ACCEPT":
            if chain == "FORWARD":
                return f"Gluetun's {family} FORWARD chain must not accept traffic"
            if not _is_safe_input_accept(rule, ipv6=ipv6):
                return (
                    f"Gluetun's {family} INPUT chain contains an overly broad or "
                    "reserved-port ACCEPT rule"
                )
    return None


def _dns_listener(sockets: str, *, udp: bool) -> str:
    """An IPv6 wildcard may accept IPv4, but /proc does not show IPV6_V6ONLY."""
    lines = sockets.splitlines()
    if not _has_proc_socket_header(lines):
        raise ValueError("missing /proc/net socket header")
    state = "07" if udp else "0A"
    result = "absent"
    for line in lines:
        fields = line.split()
        if len(fields) < 4 or not fields[0].endswith(":") or fields[3] != state:
            continue
        local, _, hex_port = fields[1].rpartition(":")
        _, _, remote_port = fields[2].rpartition(":")
        if int(hex_port, 16) != 53 or int(remote_port, 16) != 0:
            continue
        address = _decode_proc_socket_address(local)
        if str(address) == "127.0.0.1" or (
            address.version == 4 and address.is_unspecified
        ):
            return "ipv4"
        if address.is_unspecified:
            result = "wildcard"
    return result


def _control_listener_problem(tcp_sockets: str) -> str | None:
    lines = tcp_sockets.splitlines()
    if not _has_proc_socket_header(lines):
        raise ValueError("missing /proc/net socket header")
    for line in lines:
        fields = line.split()
        if len(fields) < 4 or not fields[0].endswith(":") or fields[3] != "0A":
            continue
        local, _, hex_port = fields[1].rpartition(":")
        _, _, remote_port = fields[2].rpartition(":")
        if int(hex_port, 16) != 8000 or int(remote_port, 16) != 0:
            continue
        address = _decode_proc_socket_address(local)
        if not address.is_loopback:
            return (
                "Gluetun control server is listening outside loopback on port 8000"
            )
    return None


def namespace_containment(
    resolv_conf: str,
    tcp_sockets: str,
    udp_sockets: str,
    iptables_rules: str,
    ip6tables_rules: str | None = None,
) -> str:
    """Validate live kill-switch firewall rules and /etc/resolv.conf DoT ownership.

    Returns ok, probe-ipv4, not-ready with a reason, or fail with a reason.
    Firewall checks precede DoT readiness so a disabled kill switch fails even
    while DNS is still bootstrapping.
    """
    v4_problem = _firewall_rule_problem(iptables_rules, ipv6=False)
    if v4_problem is not None:
        return f"fail {v4_problem}"
    if ip6tables_rules is not None:
        v6_problem = _firewall_rule_problem(ip6tables_rules, ipv6=True)
        if v6_problem is not None:
            return f"fail {v6_problem}"
    ctrl_problem = _control_listener_problem(tcp_sockets)
    if ctrl_problem is not None:
        return f"fail {ctrl_problem}"

    nameservers: list[str] = []
    for raw_line in resolv_conf.splitlines():
        line = raw_line.split("#", 1)[0].split(";", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        directive = parts[0].lower()
        if directive == "options":
            continue
        if directive in ("search", "domain"):
            if any(item != "." for item in parts[1:]):
                return (
                    "fail namespace /etc/resolv.conf contains a DNS search "
                    "domain that can trigger local forwarding"
                )
            continue
        if directive == "nameserver" and len(parts) == 2:
            nameservers.append(parts[1])
            continue
        return "fail namespace /etc/resolv.conf contains an unexpected directive"

    if nameservers == ["127.0.0.1"]:
        listeners = (
            _dns_listener(tcp_sockets, udp=False),
            _dns_listener(udp_sockets, udp=True),
        )
        if "absent" in listeners:
            return (
                "not-ready Gluetun's local DNS-over-TLS server is not "
                "listening on 127.0.0.1:53 yet"
            )
        return "probe-ipv4" if "wildcard" in listeners else "ok"
    if nameservers == ["1.1.1.1"]:
        return (
            "not-ready Gluetun's DNS-over-TLS server is not active yet "
            "(/etc/resolv.conf still uses bootstrap plaintext DNS)"
        )
    return "fail namespace /etc/resolv.conf does not point exclusively to 127.0.0.1"

def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """True when something already accepts connections on host:port."""
    import socket

    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


# --------------------------------------------------------------------------
# GeoIP download support
# --------------------------------------------------------------------------


def geoip_is_fresh(path: Path, max_age_days: int) -> bool:
    import time

    if max_age_days <= 0:
        return False
    age_seconds = max(0.0, time.time() - path.stat().st_mtime)
    return age_seconds <= max_age_days * 86400


def geoip_release_candidates(today: date) -> list[str]:
    """DB-IP publishes monthly; the previous release covers the first days."""
    from datetime import date as _date

    previous = (
        _date(today.year - 1, 12, 1)
        if today.month == 1
        else _date(today.year, today.month - 1, 1)
    )
    return [f"{today:%Y-%m}", f"{previous:%Y-%m}"]


def _copy_compressed(compressed: Any, output: Any, limit: int) -> None:
    written = 0
    while chunk := compressed.read(1024 * 1024):
        written += len(chunk)
        if written > limit:
            raise ValueError(f"expanded database exceeds {limit} bytes")
        output.write(chunk)


def gunzip_bounded(source: Path, destination: Path, limit: int) -> None:
    """Streams a gzip archive out, aborting past LIMIT expanded bytes."""
    import gzip
    import zlib

    created = False
    try:
        with gzip.open(source, "rb") as compressed, destination.open("xb") as output:
            created = True
            _copy_compressed(compressed, output, limit)
    except FileExistsError:
        raise
    except (EOFError, OSError, ValueError, zlib.error):
        if created:
            destination.unlink(missing_ok=True)
        raise


def copy_bounded(source: Path, destination: Path, limit: int) -> None:
    gunzip_bounded(source, destination, limit)


def geoip_install(source: Path, destination: Path) -> None:
    """Atomically install a validated database to exact non-dir/non-symlink path."""
    import secrets
    import stat
    from contextlib import suppress

    data = read_safe_bytes(source, max_bytes=1024 * 1024 * 1024)
    directory = open_runtime_directory(destination.parent)
    leaf = destination.name
    if not leaf or leaf in (".", ".."):
        os.close(directory)
        raise ValueError("expected a regular destination file")
    temp_name = f".{leaf}.tmp-{secrets.token_hex(16)}"
    try:
        try:
            info = os.lstat(leaf, dir_fd=directory)
        except FileNotFoundError:
            pass
        else:
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise ValueError(f"{destination} must be a regular file")
        descriptor = os.open(
            temp_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o644,
            dir_fd=directory,
        )
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(handle.fileno(), 0o644)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, leaf, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temp_name, dir_fd=directory)
        os.close(directory)


# --------------------------------------------------------------------------
# Saved runtime targets and lifecycle serialization
# --------------------------------------------------------------------------


RUNTIME_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
DEFAULT_VM_START_TIMEOUT_SECONDS = 120
LIFECYCLE_DESCRIPTOR = 9
LIFECYCLE_SCRIPTS = {"start-stack.sh", "stop-stack.sh", "stack-compose.sh"}


def runtime_record(engine: object, name: object, endpoint: object) -> dict[str, str]:
    """Validate a CLI target without printing untrusted endpoint contents."""
    import unicodedata
    from urllib.parse import urlsplit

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
        endpoint = "ssh://" + endpoint.split("://", 1)[1]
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
    import secrets
    from contextlib import suppress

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
    if any(not isinstance(row.get("Name"), str) for row in records):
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
    from urllib.parse import urlsplit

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
            or not name
            or name in names
            or type(port) is not int
            or not 0 <= port <= 65535
        ):
            raise ValueError("invalid Podman machine metadata")
        names.add(name)
        if port == parsed.port:
            if RUNTIME_NAME.fullmatch(name) is None or port < 1:
                raise ValueError("invalid Podman machine metadata")
            matches.append(name)
    if len(matches) != 1:
        raise ValueError(
            "could not identify one Podman machine for the selected endpoint"
        )
    return matches[0]


def _parse_compose_version(value: str) -> tuple[int, int, int] | None:
    match = re.fullmatch(
        r"(?:Docker Compose version\s+)?v?(\d+)\.(\d+)\.(\d+)"
        r"(?:[-+][A-Za-z0-9_.-]+)?",
        value.strip(),
    )
    if not match:
        return None
    major, minor, patch = map(int, match.groups())
    return (major, minor, patch)


def modern_compose_version(value: str) -> bool:
    parsed = _parse_compose_version(value)
    return bool(parsed and parsed >= (2, 20, 0))


def compose_supports_no_trunc(value: str) -> bool:
    parsed = _parse_compose_version(value)
    return bool(parsed and parsed >= (2, 23, 0))


class _BoundedSignal(BaseException):
    def __init__(self, signum: int) -> None:
        self.signum = signum


class _CommandTimeout(Exception):
    def __init__(self, timeout: float) -> None:
        self.timeout = timeout
        super().__init__(f"command exceeded its {timeout:g}s deadline")


ROUTING_ENV_VARS = (
    "CONTAINER_HOST",
    "CONTAINER_CONNECTION",
    "CONTAINER_SSHKEY",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
)
COMPOSE_SCRUB_VARS = (
    "COMPOSE_FILE",
    "COMPOSE_PROFILES",
    "COMPOSE_ENV_FILES",
    "COMPOSE_DISABLE_ENV_FILE",
    "COMPOSE_PATH_SEPARATOR",
    "COMPOSE_STATUS_STDOUT",
)


def _clean_routing_env() -> dict[str, str]:
    env = os.environ.copy()
    for name in ROUTING_ENV_VARS:
        env.pop(name, None)
    return env


def _run_bounded(
    command: list[str],
    seconds: float,
    byte_limit: int,
    *,
    env: dict[str, str] | None = None,
    stderr: int | None = None,
) -> tuple[int, bytes]:
    """Capture a subprocess's complete stdout within time and size limits."""
    import math
    import select
    import signal
    import subprocess
    import threading
    import time
    from contextlib import suppress

    if (
        not command
        or not math.isfinite(seconds)
        or seconds <= 0
        or byte_limit < 1
    ):
        raise ValueError("expected positive limits and a command")
    deadline = time.monotonic() + seconds
    parent_pid = os.getppid()

    def handle_signal(signum: int, _frame: object) -> None:
        raise _BoundedSignal(signum)

    on_main_thread = threading.current_thread() is threading.main_thread()
    previous_term = None
    previous_int = None
    if on_main_thread:
        previous_term = signal.signal(signal.SIGTERM, handle_signal)
        previous_int = signal.signal(signal.SIGINT, handle_signal)
    try:
        with subprocess.Popen(  # noqa: S603
            command,
            stdout=subprocess.PIPE,
            stderr=stderr,
            env=env,
            start_new_session=True,
        ) as process:
            if process.stdout is None:
                raise OSError("could not capture command output")
            descriptor = process.stdout.fileno()
            output = bytearray()
            completed = False
            try:
                while True:
                    if parent_pid > 1 and os.getppid() != parent_pid:
                        raise _BoundedSignal(signal.SIGTERM)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise _CommandTimeout(seconds)
                    wait_slice = min(remaining, 0.25) if parent_pid > 1 else remaining
                    readable, _, _ = select.select([descriptor], [], [], wait_slice)
                    if not readable:
                        if time.monotonic() >= deadline:
                            raise _CommandTimeout(seconds)
                        continue
                    chunk = os.read(
                        descriptor, min(65536, byte_limit + 1 - len(output))
                    )
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > byte_limit:
                        raise ValueError(f"command output exceeds {byte_limit} bytes")
                while True:
                    if parent_pid > 1 and os.getppid() != parent_pid:
                        raise _BoundedSignal(signal.SIGTERM)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise _CommandTimeout(seconds)
                    wait_slice = min(remaining, 0.25) if parent_pid > 1 else remaining
                    try:
                        status = process.wait(timeout=wait_slice)
                        break
                    except subprocess.TimeoutExpired:
                        continue
                completed = True
            finally:
                if not completed:
                    with suppress(ProcessLookupError, PermissionError):
                        os.killpg(process.pid, signal.SIGKILL)
                    with suppress(OSError):
                        process.wait(timeout=5)
            if status == 0 and b"\0" in output:
                raise ValueError("command output contains a NUL byte")
            return (128 + abs(status) if status < 0 else status), bytes(output)
    except _BoundedSignal as exc:
        return 128 + exc.signum, b""
    finally:
        if on_main_thread:
            signal.signal(signal.SIGTERM, previous_term)
            signal.signal(signal.SIGINT, previous_int)


def bounded_output(
    command: list[str],
    seconds: float,
    byte_limit: int,
    *,
    env: dict[str, str] | None = None,
    always_output: bool = False,
) -> int:
    """Capture a subprocess's complete stdout within time and size limits."""
    status, output = _run_bounded(command, seconds, byte_limit, env=env)
    if status == 0 or always_output:
        sys.stdout.buffer.write(output)
    return status


def _runtime_error(message: str) -> int:
    print(f"Runtime: {message}", file=sys.stderr)
    return 2


def _resolve_live_endpoint(
    engine: str, name: str, *, stderr: int | None = None
) -> tuple[int, str, str]:
    if engine not in ("podman", "docker"):
        return _runtime_error("runtime must be podman or docker"), "", ""
    if RUNTIME_NAME.fullmatch(name) is None:
        return _runtime_error("invalid runtime target name"), "", ""
    cmd = (
        ["podman", "system", "connection", "list", "--format", "json"]
        if engine == "podman"
        else ["docker", "context", "inspect", "--", name]
    )
    try:
        status, raw = _run_bounded(
            cmd, 10.0, 262144, env=_clean_routing_env(), stderr=stderr
        )
    except _CommandTimeout as exc:
        fail(str(exc), 2)
        return 2, "", ""
    except (OSError, ValueError) as exc:
        fail(f"bounded-output: {exc}", 2)
        return 2, "", ""
    if status != 0:
        return 2, "", ""
    try:
        records = json.loads(raw.decode("utf-8"))
        endpoint = runtime_endpoint(engine, name, records)
    except (UnicodeDecodeError, ValueError, TypeError) as exc:
        detail = (
            "invalid runtime metadata"
            if isinstance(exc, (UnicodeDecodeError, json.JSONDecodeError))
            else str(exc)
        )
        fail(f"runtime-endpoint: {detail}", 2)
        return 2, "", ""
    if endpoint is None:
        return 3, "", ""
    # Keep only the identity *path* from this verified metadata snapshot.
    # An emergency Podman call can then use the exact SSH URL and identity
    # without resolving a mutable connection name again.
    identity = ""
    if engine == "podman" and endpoint.startswith("ssh://"):
        row = next(item for item in records if item["Name"] == name)
        candidate = row.get("Identity")
        if (
            isinstance(candidate, str)
            and candidate.startswith("/")
            and candidate.isprintable()
        ):
            identity = candidate
    return 0, endpoint, identity


def _endpoint_changed() -> int:
    # The Compose wrapper distinguishes a mismatch from unavailable metadata.
    print(
        "Runtime: the selected context/connection now points to another "
        "endpoint; restore the saved target",
        file=sys.stderr,
    )
    return 3


def _verify_live_endpoint(engine: str, name: str, expected: str) -> int:
    status, current, _ = _resolve_live_endpoint(engine, name)
    if status != 0:
        return _runtime_error(f"could not resolve {engine} target {name}")
    if current != expected:
        return _endpoint_changed()
    return 0


def _verify_podman_machine_rootless(machine: str) -> int:
    if not machine:
        return 0
    try:
        status, raw = _run_bounded(
            ["podman", "machine", "inspect", "--format", "{{.Rootful}}", "--", machine],
            10.0,
            262144,
            env=_clean_routing_env(),
        )
    except _CommandTimeout as exc:
        return fail(str(exc), 2)
    except (OSError, ValueError) as exc:
        return fail(f"bounded-output: {exc}", 2)
    if status != 0:
        return 2
    if raw.decode("utf-8", errors="replace").strip() != "false":
        return _runtime_error(
            "Podman Compose requires the selected machine to forward its rootless "
            "socket; verify the machine Rootful setting before using Compose"
        )
    return 0


def _colima_profile_for_context(name: str) -> str | None:
    if name == "colima":
        return "default"
    if name.startswith("colima-"):
        profile = name[len("colima-") :]
        if profile and RUNTIME_NAME.fullmatch(profile) is not None:
            return profile
    return None


def _parse_colima_profiles(raw_text: str) -> list[dict[str, Any]]:
    stripped = raw_text.strip()
    if not stripped:
        return []
    try:
        if stripped.startswith("["):
            parsed = json.loads(stripped)
        else:
            parsed = [
                json.loads(line) for line in stripped.splitlines() if line.strip()
            ]
    except ValueError:
        raise ValueError("invalid Colima profile metadata") from None
    if not isinstance(parsed, list) or any(
        not isinstance(row, dict) for row in parsed
    ):
        raise ValueError("invalid Colima profile metadata")
    return parsed


def _cmd_runtime_wake_vm(
    engine: str,
    name: str,
    expected_endpoint: str,
    timeout_seconds: float,
) -> int:
    import math
    import shutil
    import subprocess
    import time

    if engine not in ("docker", "podman"):
        return _runtime_error("runtime must be podman or docker")
    if RUNTIME_NAME.fullmatch(name) is None:
        return _runtime_error("invalid runtime target name")
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        return _runtime_error("VM_START_TIMEOUT_SECONDS must be a positive integer")

    colima_profile = _colima_profile_for_context(name) if engine == "docker" else None
    if colima_profile is not None:
        # `colima stop` removes its Docker context metadata file while stopped;
        # allow waking an existing profile as long as no drifted context exists.
        ep_status, ep_current, _ = _resolve_live_endpoint(
            engine, name, stderr=subprocess.DEVNULL
        )
        if ep_status == 0 and ep_current != expected_endpoint:
            return _endpoint_changed()
    else:
        verify_status = _verify_live_endpoint(engine, name, expected_endpoint)
        if verify_status != 0:
            return verify_status

    deadline = time.monotonic() + timeout_seconds
    clean_env = _clean_routing_env()
    podman_machine = ""

    def _remaining() -> float:
        return max(0.0, deadline - time.monotonic())

    if engine == "docker":
        if colima_profile is not None:
            if not shutil.which("colima"):
                return _runtime_error("colima CLI is not installed or not on PATH")
            remaining = _remaining()
            if remaining <= 0:
                return _runtime_error(
                    f"timed out after {int(timeout_seconds)}s waiting for "
                    f"docker runtime {name} to become ready"
                )
            try:
                status, raw = _run_bounded(
                    ["colima", "list", "--json"],
                    min(10.0, remaining),
                    262144,
                    env=clean_env,
                )
            except _CommandTimeout as exc:
                return fail(str(exc), 2)
            except (OSError, ValueError) as exc:
                return _runtime_error(f"could not list Colima profiles: {exc}")
            if status != 0:
                return _runtime_error("could not list Colima profiles")
            try:
                profiles = _parse_colima_profiles(
                    raw.decode("utf-8", errors="replace")
                )
            except ValueError as exc:
                return _runtime_error(str(exc))
            matches = [row for row in profiles if row.get("name") == colima_profile]
            if len(matches) != 1:
                return _runtime_error(
                    f"Colima profile '{colima_profile}' does not exist; "
                    "create it manually before using AUTO_START_VM"
                )
            runtime_val = matches[0].get("runtime")
            if (
                isinstance(runtime_val, str)
                and runtime_val
                and runtime_val != "docker"
            ):
                return _runtime_error(
                    f"Colima profile '{colima_profile}' does not use the docker runtime"
                )
            start_cmd = (
                ["colima", "start", "--activate=false"]
                if colima_profile == "default"
                else [
                    "colima",
                    "start",
                    "--profile",
                    colima_profile,
                    "--activate=false",
                ]
            )
            remaining = _remaining()
            if remaining <= 0:
                return _runtime_error(
                    f"timed out after {int(timeout_seconds)}s waiting for "
                    f"docker runtime {name} to become ready"
                )
            try:
                start_rc, _ = _run_bounded(
                    start_cmd, remaining, 262144, env=clean_env
                )
            except _CommandTimeout as exc:
                return fail(str(exc), 2)
            except (OSError, ValueError) as exc:
                return _runtime_error(
                    f"could not start Colima profile '{colima_profile}': {exc}"
                )
            if start_rc != 0:
                return _runtime_error(
                    f"could not start Colima profile '{colima_profile}'"
                )
        elif name == "desktop-linux":
            remaining = _remaining()
            if remaining <= 0:
                return _runtime_error(
                    f"timed out after {int(timeout_seconds)}s waiting for "
                    f"docker runtime {name} to become ready"
                )
            try:
                open_rc, _ = _run_bounded(
                    ["open", "-g", "-a", "/Applications/Docker.app"],
                    min(15.0, remaining),
                    65536,
                    env=clean_env,
                )
            except (_CommandTimeout, OSError, ValueError):
                return _runtime_error(
                    "could not launch Docker Desktop (/Applications/Docker.app)"
                )
            if open_rc != 0:
                return _runtime_error(
                    "could not launch Docker Desktop (/Applications/Docker.app)"
                )
        else:
            return _runtime_error(
                f"automatic VM wake-up is not supported for docker target {name}; "
                "start it manually"
            )
    else:
        if not expected_endpoint.startswith("ssh://"):
            return _runtime_error(
                "cannot automatically start Podman endpoint without a "
                "local machine SSH target"
            )
        remaining = _remaining()
        if remaining <= 0:
            return _runtime_error(
                f"timed out after {int(timeout_seconds)}s waiting for "
                f"podman runtime {name} to become ready"
            )
        try:
            list_rc, list_raw = _run_bounded(
                ["podman", "machine", "list", "--format", "json"],
                min(10.0, remaining),
                262144,
                env=clean_env,
            )
        except _CommandTimeout as exc:
            return fail(str(exc), 2)
        except (OSError, ValueError):
            return _runtime_error("could not list Podman machines")
        if list_rc != 0:
            return _runtime_error("could not list Podman machines")
        try:
            machines = json.loads(list_raw.decode("utf-8"))
            podman_machine = podman_machine_name(expected_endpoint, machines)
        except (UnicodeDecodeError, ValueError, TypeError) as exc:
            detail = (
                "invalid Podman machine metadata"
                if isinstance(exc, (UnicodeDecodeError, json.JSONDecodeError))
                else str(exc)
            )
            return _runtime_error(detail)
        if _verify_podman_machine_rootless(podman_machine) != 0:
            return 2
        remaining = _remaining()
        if remaining <= 0:
            return _runtime_error(
                f"timed out after {int(timeout_seconds)}s waiting for "
                f"podman runtime {name} to become ready"
            )
        try:
            start_rc, _ = _run_bounded(
                ["podman", "machine", "start", podman_machine],
                remaining,
                262144,
                env=clean_env,
            )
        except _CommandTimeout as exc:
            return fail(str(exc), 2)
        except (OSError, ValueError) as exc:
            return _runtime_error(
                f"could not start Podman machine '{podman_machine}': {exc}"
            )
        if start_rc != 0:
            return _runtime_error(
                f"could not start Podman machine '{podman_machine}'"
            )

    while True:
        verify_status = _verify_live_endpoint(engine, name, expected_endpoint)
        if verify_status != 0:
            return verify_status
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _runtime_error(
                f"timed out after {int(timeout_seconds)}s waiting for "
                f"{engine} runtime {name} to become ready"
            )
        probe_timeout = min(10.0, max(1.0, remaining))
        try:
            if engine == "docker":
                rc, raw = _run_bounded(
                    ["docker", "--context", name, "info", "--format", "{{.OSType}}"],
                    probe_timeout,
                    65536,
                    env=clean_env,
                    stderr=subprocess.DEVNULL,
                )
            else:
                rc, raw = _run_bounded(
                    [
                        "podman",
                        "--connection",
                        name,
                        "info",
                        "--format",
                        "{{.Host.Security.Rootless}}",
                    ],
                    probe_timeout,
                    65536,
                    env=clean_env,
                    stderr=subprocess.DEVNULL,
                )
        except (_CommandTimeout, OSError, ValueError):
            rc, raw = 1, b""
        if rc == 0:
            val = raw.decode("utf-8", errors="replace").strip()
            if engine == "docker":
                if val == "linux":
                    print(f"PASS: woke docker runtime VM ({name})")
                    return 0
                if val:
                    print(
                        "FAIL: Docker must run Linux containers", file=sys.stderr
                    )
                    return 1
            else:
                if val == "false":
                    print(
                        "FAIL: selected Podman connection is rootful", file=sys.stderr
                    )
                    return 1
                if val == "true":
                    if _verify_podman_machine_rootless(podman_machine) != 0:
                        return 2
                    print(f"PASS: woke podman runtime VM ({name})")
                    return 0
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _runtime_error(
                f"timed out after {int(timeout_seconds)}s waiting for "
                f"{engine} runtime {name} to become ready"
            )
        time.sleep(min(1.0, remaining))


def _cmd_runtime_wake_saved_colima(
    project_dir: str,
    requested_engine: str,
    requested_name: str,
    timeout_seconds: float,
) -> int:
    import subprocess
    from pathlib import Path as _Path

    saved = runtime_load(_Path(project_dir) / ".runtime.json")
    if (
        saved is None
        or saved["engine"] != "docker"
        or _colima_profile_for_context(saved["name"]) is None
    ):
        return 1
    if requested_engine and (
        requested_engine != "docker" or requested_name != saved["name"]
    ):
        return 1
    ep_status, ep_current, _ = _resolve_live_endpoint(
        "docker", saved["name"], stderr=subprocess.DEVNULL
    )
    if ep_status == 0 and ep_current != saved["endpoint"]:
        return _endpoint_changed()
    print(
        f"Container runtime docker ({saved['name']}) context is absent; "
        "attempting automatic Colima VM wake-up..."
    )
    return _cmd_runtime_wake_vm(
        "docker", saved["name"], saved["endpoint"], timeout_seconds
    )


def _cmd_runtime_init(
    project_dir: str, requested_engine: str, requested_name: str
) -> int:
    from pathlib import Path as _Path

    previous = runtime_load(_Path(project_dir) / ".runtime.json")
    previous_json = (
        json.dumps(previous, separators=(",", ":")) if previous is not None else ""
    )
    if requested_engine:
        if requested_engine not in ("docker", "podman"):
            return _runtime_error("runtime must be podman or docker")
        if not requested_name:
            return _runtime_error("an explicit context or connection is required")
        engine, name = requested_engine, requested_name
    elif previous is not None:
        engine, name = previous["engine"], previous["name"]
    else:
        engine, name = "podman", "podman-machine-default"

    status, endpoint, identity = _resolve_live_endpoint(engine, name)
    if status != 0:
        if previous is None and not requested_engine:
            return _runtime_error(
                "no saved runtime; configure podman-machine-default or select Docker "
                "with start-stack.sh --runtime docker --context NAME"
            )
        return _runtime_error(f"could not resolve {engine} target {name}")
    selected = runtime_record(engine, name, endpoint)
    if not requested_engine and previous is not None and selected != previous:
        return _endpoint_changed()
    selected_json = json.dumps(selected, separators=(",", ":"))
    if (
        not requested_engine
        and os.environ.get("STACK_RUNTIME_PROJECT") == project_dir
        and os.environ.get("STACK_RUNTIME_TARGET")
        and os.environ["STACK_RUNTIME_TARGET"] != selected_json
    ):
        return _runtime_error("saved runtime changed while an operation was active")
    print(selected["engine"])
    print(selected["name"])
    print(selected["endpoint"])
    print(selected_json)
    print(previous_json)
    print(identity)
    return 0


def _apply_dotenv_podman_provider(
    env: dict[str, str], env_path: Path | None = None
) -> None:
    from contextlib import suppress
    from pathlib import Path as _Path

    if "PODMAN_COMPOSE_PROVIDER" in os.environ:
        return
    candidate = (
        env_path
        if env_path is not None
        else _Path(os.environ.get("GLUETUN_STACK_HOME") or ".") / ".env"
    )
    with suppress(OSError, ValueError):
        if candidate.exists() and not candidate.is_symlink():
            provider_val = dotenv_value(candidate, "PODMAN_COMPOSE_PROVIDER")
            if provider_val:
                env["PODMAN_COMPOSE_PROVIDER"] = provider_val


def _cmd_compose_ready(engine: str, name: str, expected_endpoint: str) -> int:
    import shutil
    import subprocess

    clean_env = _clean_routing_env()
    if engine == "podman":
        _apply_dotenv_podman_provider(clean_env)
        podman_machine = ""
        if expected_endpoint.startswith("ssh://"):
            try:
                status, raw = _run_bounded(
                    ["podman", "machine", "list", "--format", "json"],
                    10.0,
                    262144,
                    env=clean_env,
                )
            except _CommandTimeout as exc:
                return fail(str(exc), 2)
            except (OSError, ValueError) as exc:
                return fail(f"bounded-output: {exc}", 2)
            if status != 0:
                return 2
            try:
                machines = json.loads(raw.decode("utf-8"))
                podman_machine = podman_machine_name(expected_endpoint, machines)
            except (UnicodeDecodeError, ValueError, TypeError) as exc:
                detail = (
                    "invalid Podman machine metadata"
                    if isinstance(exc, (UnicodeDecodeError, json.JSONDecodeError))
                    else str(exc)
                )
                return fail(f"podman-machine-name: {detail}", 2)
        if _verify_podman_machine_rootless(podman_machine) != 0:
            return 2
        if _verify_live_endpoint(engine, name, expected_endpoint) != 0:
            return 2
        try:
            status, raw = _run_bounded(
                ["podman", "--connection", name, "compose", "version"],
                10.0,
                262144,
                env=clean_env,
            )
        except _CommandTimeout as exc:
            return fail(str(exc), 2)
        except (OSError, ValueError) as exc:
            return fail(f"bounded-output: {exc}", 2)
        version_text = raw.decode("utf-8", errors="replace")
        if status != 0 or not modern_compose_version(version_text):
            return _runtime_error(
                "Podman requires a Docker Compose provider version 2.20 or newer; "
                "set PODMAN_COMPOSE_PROVIDER to the modern docker-compose executable"
            )
        no_trunc = "1" if compose_supports_no_trunc(version_text) else "0"
        print(f"podman\n{no_trunc}\n{podman_machine}")
        return 0

    try:
        status, raw = _run_bounded(
            ["docker", "compose", "version"],
            10.0,
            262144,
            env=clean_env,
            stderr=subprocess.DEVNULL,
        )
    except (_CommandTimeout, OSError, ValueError):
        status, raw = 1, b""
    version_text = raw.decode("utf-8", errors="replace")
    if status == 0 and modern_compose_version(version_text):
        no_trunc = "1" if compose_supports_no_trunc(version_text) else "0"
        print(f"plugin\n{no_trunc}\n")
        return 0

    if shutil.which("docker-compose"):
        try:
            status, raw = _run_bounded(
                ["docker-compose", "version"],
                10.0,
                262144,
                env=clean_env,
                stderr=subprocess.DEVNULL,
            )
        except (_CommandTimeout, OSError, ValueError):
            status, raw = 1, b""
        version_text = raw.decode("utf-8", errors="replace")
        if status == 0 and modern_compose_version(version_text):
            no_trunc = "1" if compose_supports_no_trunc(version_text) else "0"
            print(f"standalone\n{no_trunc}\n")
            return 0

    print(
        "Runtime: install Docker Compose 2.20 or newer (plugin or modern standalone)",
        file=sys.stderr,
    )
    return 1


def _cmd_verified_engine(
    seconds: float,
    byte_limit: int,
    engine: str,
    name: str,
    expected_endpoint: str,
    arguments: list[str],
) -> int:
    verify_status = _verify_live_endpoint(engine, name, expected_endpoint)
    if verify_status != 0:
        return verify_status
    if engine == "podman":
        command = ["podman", "--connection", name, *arguments]
    elif engine == "docker":
        command = ["docker", "--context", name, *arguments]
    else:
        return _runtime_error("no container runtime is selected")
    return bounded_output(command, seconds, byte_limit, env=_clean_routing_env())


def resolve_compose_ready_tuple(
    engine: str,
    name: str,
    expected_endpoint: str,
    env_file: Path | None = None,
) -> tuple[str, bool, str] | None:
    """In-process equivalent of `compose-ready`: (provider, no_trunc, machine)."""
    import shutil
    import subprocess

    clean_env = _clean_routing_env()
    if engine == "podman":
        _apply_dotenv_podman_provider(clean_env, env_file)
        podman_machine = ""
        if expected_endpoint.startswith("ssh://"):
            try:
                status, raw = _run_bounded(
                    ["podman", "machine", "list", "--format", "json"],
                    10.0,
                    262144,
                    env=clean_env,
                )
            except (_CommandTimeout, OSError, ValueError):
                return None
            if status != 0:
                return None
            try:
                machines = json.loads(raw.decode("utf-8"))
                podman_machine = podman_machine_name(expected_endpoint, machines)
            except (UnicodeDecodeError, ValueError, TypeError):
                return None
        if _verify_podman_machine_rootless(podman_machine) != 0:
            return None
        if _verify_live_endpoint(engine, name, expected_endpoint) != 0:
            return None
        try:
            status, raw = _run_bounded(
                ["podman", "--connection", name, "compose", "version"],
                10.0,
                262144,
                env=clean_env,
            )
        except (_CommandTimeout, OSError, ValueError):
            return None
        version_text = raw.decode("utf-8", errors="replace")
        if status != 0 or not modern_compose_version(version_text):
            return None
        return "podman", compose_supports_no_trunc(version_text), podman_machine

    try:
        status, raw = _run_bounded(
            ["docker", "compose", "version"],
            10.0,
            262144,
            env=clean_env,
            stderr=subprocess.DEVNULL,
        )
    except (_CommandTimeout, OSError, ValueError):
        status, raw = 1, b""
    version_text = raw.decode("utf-8", errors="replace")
    if status == 0 and modern_compose_version(version_text):
        return "plugin", compose_supports_no_trunc(version_text), ""

    if shutil.which("docker-compose"):
        try:
            status, raw = _run_bounded(
                ["docker-compose", "version"],
                10.0,
                262144,
                env=clean_env,
                stderr=subprocess.DEVNULL,
            )
        except (_CommandTimeout, OSError, ValueError):
            status, raw = 1, b""
        version_text = raw.decode("utf-8", errors="replace")
        if status == 0 and modern_compose_version(version_text):
            return "standalone", compose_supports_no_trunc(version_text), ""
    return None


def _cmd_verified_compose(
    seconds: float,
    byte_limit: int,
    provider: str,
    engine: str,
    name: str,
    expected_endpoint: str,
    podman_machine: str,
    code_dir: str,
    env_file: str,
    arguments: list[str],
    *,
    state_dir: str | None = None,
    assets_dir: str | None = None,
) -> int:
    from pathlib import Path as _Path

    if _verify_live_endpoint(engine, name, expected_endpoint) != 0:
        return 2
    if provider == "podman" and _verify_podman_machine_rootless(podman_machine) != 0:
        return 2
    effective_state = code_dir if state_dir is None else state_dir
    effective_assets = (
        "."
        if assets_dir is None and effective_state == code_dir
        else (f"{effective_state}/assets" if assets_dir is None else assets_dir)
    )
    base_env = _clean_routing_env()
    if provider == "podman" and env_file:
        _apply_dotenv_podman_provider(base_env, _Path(env_file))
    try:
        command, env = build_compose_invocation(
            provider=provider,
            engine=engine,
            name=name,
            expected_endpoint=expected_endpoint,
            code_dir=_Path(code_dir),
            state_dir=_Path(effective_state),
            assets_dir=effective_assets,
            env_file=env_file,
            arguments=arguments,
            base_env=base_env,
            compose_scrub_vars=COMPOSE_SCRUB_VARS,
        )
    except ValueError as exc:
        if "unsupported Compose provider" in str(exc):
            return _runtime_error("unsupported Compose provider")
        raise
    return bounded_output(command, seconds, byte_limit, env=env)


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
    import fcntl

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


def lifecycle_exec(
    code_dir: Path,
    script: str,
    arguments: list[str],
    *,
    state_dir: Path | None = None,
) -> None:
    import fcntl
    from pathlib import Path as _Path

    code_root = code_dir.resolve()
    state_root = code_root if state_dir is None else state_dir.resolve()
    script_path = _Path(script)
    in_project = script_path == _Path(script_path.name) or (
        script_path.is_absolute() and script_path.parent.resolve() == code_root
    )
    if script_path.name not in LIFECYCLE_SCRIPTS or not in_project:
        raise ValueError("invalid lifecycle entry point")
    # Capture inherited identity before new opens could occupy a previously closed 9.
    inherited_valid = lifecycle_check(state_root)
    guard = lifecycle_guard(state_root, create=True)
    if inherited_valid and inherited_lifecycle_guard(guard):
        os.close(guard)
    else:
        import time

        acquired = False
        for attempt in range(5):
            try:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if attempt < 4:
                    time.sleep(0.01)
        if not acquired:
            os.close(guard)
            raise ValueError("another stack lifecycle operation is running") from None
        if guard != LIFECYCLE_DESCRIPTOR:
            os.dup2(guard, LIFECYCLE_DESCRIPTOR)
            os.close(guard)
    os.set_inheritable(LIFECYCLE_DESCRIPTOR, True)
    environment = os.environ.copy()
    environment["STACK_LIFECYCLE_PID"] = str(os.getpid())
    if state_root != code_root:
        environment["GLUETUN_STACK_HOME"] = str(state_root)
    os.execve(  # noqa: S606
        "/bin/sh",
        ["sh", str(code_root / script_path.name), *arguments],
        environment,
    )


def checker_exec(
    code_dir: Path, script: str, *, state_dir: Path | None = None
) -> None:
    from contextlib import suppress
    from pathlib import Path as _Path

    code_root = code_dir.resolve()
    state_root = code_root if state_dir is None else state_dir.resolve()
    script_path = _Path(script)
    in_project = script_path == _Path(script_path.name) or (
        script_path.is_absolute() and script_path.parent.resolve() == code_root
    )
    if script_path.name != "check-connection.sh" or not in_project:
        raise ValueError("invalid connection checker entry point")
    pgid_owned = False
    with suppress(PermissionError, OSError):
        os.setpgid(0, 0)
        pgid_owned = True
    environment = os.environ.copy()
    pid_str = str(os.getpid())
    environment["STACK_CHECKER_EXEC_PID"] = pid_str
    if state_root != code_root:
        environment["GLUETUN_STACK_HOME"] = str(state_root)
    if pgid_owned:
        environment["STACK_CHECKER_PGID"] = pid_str
    else:
        environment.pop("STACK_CHECKER_PGID", None)
    os.execve(  # noqa: S606
        "/bin/sh",
        ["sh", str(code_root / "check-connection.sh")],
        environment,
    )


def checker_worker(
    code_dir: Path, phase: str, *, state_dir: Path | None = None
) -> None:
    from contextlib import suppress

    if phase not in ("prepare", "qbittorrent", "ipv6", "ipv4"):
        raise ValueError("invalid checker worker phase")
    code_root = code_dir.resolve()
    state_root = code_root if state_dir is None else state_dir.resolve()
    with suppress(PermissionError, OSError):
        os.setpgid(0, 0)
    environment = os.environ.copy()
    pid_str = str(os.getpid())
    environment["STACK_CHECKER_EXEC_PID"] = pid_str
    environment["STACK_CHECKER_PHASE"] = phase
    if state_root != code_root:
        environment["GLUETUN_STACK_HOME"] = str(state_root)
    if os.getpgrp() == os.getpid():
        environment["STACK_CHECKER_PGID"] = pid_str
    else:
        environment.pop("STACK_CHECKER_PGID", None)
    os.execve(  # noqa: S606
        "/bin/sh",
        ["sh", str(code_root / "check-connection.sh")],
        environment,
    )


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------


def fail(message: str, status: int = 1) -> int:
    print(f"stack-helpers: {message}", file=sys.stderr)
    return status


def _strip_separator(args: list[str]) -> list[str]:
    return args[1:] if args and args[0] == "--" else args


def _expect_args(command: str, args: list[str], count: int) -> list[str]:
    clean = _strip_separator(args)
    if len(clean) != count:
        raise ValueError(f"{command} expects {count} argument(s)")
    return clean


def _parse_countries_for_mode(raw: list[str]) -> tuple[str, str, str]:
    values: dict[str, str] = {}
    index = 0
    while index < len(raw):
        item = raw[index]
        if item.startswith("--"):
            key, sep, val = item.partition("=")
            if key not in ("--catalog", "--mode", "--selected"):
                raise ValueError(f"unknown option: {key}")
            if not sep:
                index += 1
                if index >= len(raw):
                    raise ValueError(f"{key} requires a value")
                val = raw[index]
            values[key[2:]] = val
        else:
            raise ValueError(f"unexpected argument: {item}")
        index += 1
    if not all(k in values for k in ("catalog", "mode", "selected")):
        raise ValueError("--catalog, --mode, and --selected are required")
    if values["mode"] not in VPN_MODES:
        raise ValueError(f"unsupported mode: {values['mode']}")
    return values["catalog"], values["mode"], values["selected"]


def _dispatch(command: str, raw: list[str]) -> int:
    if command == "runtime-load":
        from pathlib import Path as _Path

        (file_arg,) = _expect_args(command, raw, 1)
        record = runtime_load(_Path(file_arg))
        if record is not None:
            print(json.dumps(record, separators=(",", ":")))
    elif command == "runtime-record":
        engine, name, endpoint = _expect_args(command, raw, 3)
        print(json.dumps(runtime_record(engine, name, endpoint), separators=(",", ":")))
    elif command == "runtime-fields":
        _expect_args(command, raw, 0)
        record = read_runtime_input()
        print("\n".join(record[key] for key in ("engine", "name", "endpoint")))
    elif command == "runtime-save":
        from pathlib import Path as _Path

        (file_arg,) = _expect_args(command, raw, 1)
        runtime_save(_Path(file_arg), read_runtime_input())
    elif command == "runtime-endpoint":
        engine, name = _expect_args(command, raw, 2)
        try:
            records = json.load(sys.stdin)
        except ValueError:
            raise ValueError("invalid runtime metadata") from None
        endpoint = runtime_endpoint(engine, name, records)
        if endpoint is None:
            return 3
        print(endpoint)
    elif command == "runtime-resolve-endpoint":
        engine, name = _expect_args(command, raw, 2)
        status, endpoint, _ = _resolve_live_endpoint(engine, name)
        if status == 0:
            print(endpoint)
        return status
    elif command == "runtime-init":
        project_dir, req_engine, req_name = _expect_args(command, raw, 3)
        return _cmd_runtime_init(project_dir, req_engine, req_name)
    elif command == "runtime-wake-vm":
        engine, name, endpoint, timeout_arg = _expect_args(command, raw, 4)
        timeout_val = float(timeout_arg)
        return _cmd_runtime_wake_vm(engine, name, endpoint, timeout_val)
    elif command == "runtime-wake-saved-colima":
        project_dir, req_engine, req_name, timeout_arg = _expect_args(command, raw, 4)
        timeout_val = float(timeout_arg)
        return _cmd_runtime_wake_saved_colima(
            project_dir, req_engine, req_name, timeout_val
        )
    elif command == "compose-ready":
        engine, name, endpoint = _expect_args(command, raw, 3)
        return _cmd_compose_ready(engine, name, endpoint)
    elif command == "verified-engine":
        clean = _strip_separator(raw)
        if len(clean) < 6:
            raise ValueError("verified-engine requires limits, target, and command")
        seconds = float(clean[0])
        byte_limit = int(clean[1])
        engine, name, endpoint = clean[2], clean[3], clean[4]
        cmd_args = _strip_separator(clean[5:])
        return _cmd_verified_engine(
            seconds, byte_limit, engine, name, endpoint, cmd_args
        )
    elif command == "verified-compose":
        clean = list(raw)
        state_dir_arg: str | None = None
        assets_dir_arg: str | None = None
        while clean and clean[0] in ("--state-dir", "--assets-dir"):
            opt = clean.pop(0)
            if not clean:
                raise ValueError(f"{opt} requires a path")
            val = clean.pop(0)
            if opt == "--state-dir":
                state_dir_arg = val
            else:
                assets_dir_arg = val
        clean = _strip_separator(clean)
        if len(clean) < 10:
            raise ValueError("verified-compose requires limits, target, and command")
        seconds = float(clean[0])
        byte_limit = int(clean[1])
        provider, engine, name, endpoint, machine, pdir, efile = clean[2:9]
        cmd_args = _strip_separator(clean[9:])
        return _cmd_verified_compose(
            seconds,
            byte_limit,
            provider,
            engine,
            name,
            endpoint,
            machine,
            pdir,
            efile,
            cmd_args,
            state_dir=state_dir_arg,
            assets_dir=assets_dir_arg,
        )
    elif command == "podman-machine-name":
        (endpoint,) = _expect_args(command, raw, 1)
        try:
            machines = json.load(sys.stdin)
        except ValueError:
            raise ValueError("invalid Podman machine metadata") from None
        print(podman_machine_name(endpoint, machines))
    elif command == "compose-version":
        _expect_args(command, raw, 0)
        return 0 if modern_compose_version(sys.stdin.read()) else 1
    elif command == "compose-files":
        from pathlib import Path as _Path

        code_arg, engine_arg, env_arg = _expect_args(command, raw, 3)
        env_path = _Path(env_arg) if env_arg and env_arg != "/dev/null" else None
        for path_str in resolve_compose_files_for_env(
            _Path(code_arg), engine_arg, env_path
        ):
            print(path_str)
    elif command == "monitor-inspect-batch":
        # Reads batched `docker/podman inspect <ids...>` JSON from stdin and
        # prints one tab-separated summary line per requested ID in order:
        # running \t health \t restart_count \t started_at \t ports_csv
        clean = _strip_separator(raw)
        if not clean:
            raise ValueError("monitor-inspect-batch requires at least one container id")
        by_id = summarize_batched_inspect(sys.stdin.read())
        for cid in clean:
            item = by_id.get(cid) or by_id.get(cid[:12])
            if item is None:
                print("missing\tmissing\t0\t\t")
            else:
                running_str = "true" if item["running"] else "false"
                ports_str = "; ".join(item["ports"])
                print(
                    f"{running_str}\t{item['health']}\t{item['restart_count']}\t"
                    f"{item['started_at']}\t{ports_str}"
                )
    elif command == "probe-ports-closed":
        clean = _strip_separator(raw)
        if len(clean) < 2:
            raise ValueError("probe-ports-closed requires timeout and ports")
        timeout_sec = float(clean[0])
        ports = [int(p) for p in clean[1:]]
        closed, open_ports = probe_loopback_ports_closed(
            ports, timeout_seconds=timeout_sec
        )
        if not closed:
            print(" ".join(str(p) for p in open_ports))
            return 1
    elif command == "emit-progress":
        clean = _strip_separator(raw)
        if len(clean) not in (2, 3):
            raise ValueError("emit-progress expects stage, step[, detail]")
        emit_progress_event(clean[0], clean[1], clean[2] if len(clean) == 3 else "")
    elif command == "checker-state-write":
        from pathlib import Path as _Path

        clean = _strip_separator(raw)
        if len(clean) < 1:
            raise ValueError("checker-state-write requires a state file path")
        target = _Path(clean[0])
        state_obj: dict[str, str] = {}
        for item in clean[1:]:
            key, sep, val = item.partition("=")
            if not sep:
                raise ValueError(f"invalid state entry: {item}")
            state_obj[key] = val
        encoded_state = (
            json.dumps(state_obj, separators=(",", ":"), sort_keys=True) + "\n"
        ).encode("utf-8")
        atomic_write_private(target, encoded_state, mode=0o600)
    elif command == "checker-state-read":
        from pathlib import Path as _Path

        clean = _strip_separator(raw)
        if len(clean) < 2:
            raise ValueError("checker-state-read requires path and keys")
        raw_text = read_safe_text(_Path(clean[0]), max_bytes=65536)
        state_obj = json.loads(raw_text)
        if not isinstance(state_obj, dict):
            raise TypeError("invalid checker state JSON")
        for key in clean[1:]:
            val = str(state_obj.get(key, ""))
            if "\n" in val or "\r" in val:
                raise ValueError(f"checker state field {key} contains newline")
            print(val)
    elif command == "checker-exec":
        from pathlib import Path as _Path

        clean = list(raw)
        state_dir_opt: Path | None = None
        if clean[:1] == ["--state-dir"]:
            if len(clean) < 2:
                raise ValueError("--state-dir requires a path")
            state_dir_opt = _Path(clean[1])
            clean = clean[2:]
        project, script = _expect_args(command, clean, 2)
        checker_exec(_Path(project), script, state_dir=state_dir_opt)
    elif command == "checker-worker":
        from pathlib import Path as _Path

        clean = list(raw)
        state_dir_opt = None
        if clean[:1] == ["--state-dir"]:
            if len(clean) < 2:
                raise ValueError("--state-dir requires a path")
            state_dir_opt = _Path(clean[1])
            clean = clean[2:]
        project, phase = _expect_args(command, clean, 2)
        checker_worker(_Path(project), phase, state_dir=state_dir_opt)
    elif command == "docker-loopback-version":
        (version_arg,) = _expect_args(command, raw, 1)
        ok, err_msg, err_rc = verify_docker_loopback_version(version_arg)
        if not ok:
            return fail(err_msg, err_rc)
    elif command == "bounded-output":
        clean = list(raw)
        always_out = False
        while clean and clean[0] == "--always-output":
            always_out = True
            clean.pop(0)
        clean = _strip_separator(clean)
        if len(clean) < 2:
            raise ValueError("bounded-output requires seconds and byte_limit")
        return bounded_output(
            clean[2:], float(clean[0]), int(clean[1]), always_output=always_out
        )
    elif command == "lifecycle-check":
        from pathlib import Path as _Path

        (project,) = _expect_args(command, raw, 1)
        return 0 if lifecycle_check(_Path(project)) else 1
    elif command == "lifecycle-exec":
        from pathlib import Path as _Path

        clean = list(raw)
        state_dir_opt: Path | None = None
        if clean[:1] == ["--state-dir"]:
            if len(clean) < 2:
                raise ValueError("--state-dir requires a path")
            state_dir_opt = _Path(clean[1])
            clean = clean[2:]
        clean = _strip_separator(clean)
        if len(clean) < 2:
            raise ValueError("lifecycle-exec requires project and script")
        lifecycle_exec(_Path(clean[0]), clean[1], clean[2:], state_dir=state_dir_opt)
    elif command == "resolve-state-dir":
        clean = list(raw)
        create_dir = False
        while clean and clean[0] == "--create":
            create_dir = True
            clean.pop(0)
        (path_arg,) = _expect_args(command, clean, 1)
        print(resolve_state_dir(path_arg, create=create_dir))
    elif command == "stage-assets":
        from pathlib import Path as _Path

        code_arg, state_arg = _expect_args(command, raw, 2)
        print(stage_assets(_Path(code_arg), _Path(state_arg)))
    elif command == "stack-topology":
        from pathlib import Path as _Path

        (env_arg,) = _expect_args(command, raw, 1)
        env_path = _Path(env_arg) if env_arg and env_arg != "/dev/null" else None
        raw_map = load_dotenv_raw_optional(env_path)
        profile, proxy_enabled, proxy_port = resolve_stack_topology(
            env_path, dotenv_raw=raw_map
        )
        socks5_enabled, socks5_port = resolve_socks5_config(
            env_path,
            proxy_enabled=proxy_enabled,
            proxy_port=proxy_port,
            dotenv_raw=raw_map,
        )
        watch_enabled = resolve_watch_enabled(
            env_path, profile=profile, dotenv_raw=raw_map
        )
        tracker_mode = resolve_tracker_mode(env_path, dotenv_raw=raw_map)
        trackers_sync_enabled = profile == "full" and tracker_mode == "public"
        wireguard_mtu = resolve_wireguard_mtu(env_path, dotenv_raw=raw_map)
        print(profile)
        print("1" if proxy_enabled else "0")
        print(proxy_port)
        services = active_stack_services(
            profile=profile,
            proxy_enabled=proxy_enabled,
            trackers_sync_enabled=trackers_sync_enabled,
        )
        print(" ".join(services))
        print("1" if watch_enabled else "0")
        print(tracker_mode)
        print("1" if trackers_sync_enabled else "0")
        print("1" if wireguard_mtu is not None else "0")
        print("" if wireguard_mtu is None else wireguard_mtu)
        print("1" if socks5_enabled else "0")
        print(socks5_port)
    elif command == "stack-dns-config":
        from pathlib import Path as _Path

        (env_arg,) = _expect_args(command, raw, 1)
        env_path = _Path(env_arg) if env_arg and env_arg != "/dev/null" else None
        dns_resolvers, block_ads, block_surveillance = resolve_dns_config(env_path)
        print(dns_resolvers)
        print(block_ads)
        print(block_surveillance)
    elif command == "ensure-proxy-secrets":
        from pathlib import Path as _Path

        clean = list(raw)
        rotate = False
        while clean and clean[0] == "--rotate":
            rotate = True
            clean.pop(0)
        (state_arg,) = _expect_args(command, clean, 1)
        changed = ensure_proxy_secrets(_Path(state_arg), rotate=rotate)
        if changed:
            print("rotated" if rotate else "created")
    elif command == "curl-proxy-config":
        from pathlib import Path as _Path

        clean = list(raw)
        scheme_opt = "http"
        if clean[:1] == ["--scheme"]:
            if len(clean) < 2:
                raise ValueError("--scheme requires http or socks5h")
            scheme_opt = clean[1]
            clean = clean[2:]
        state_arg, port_arg = _expect_args(command, clean, 2)
        parsed_port = (
            parse_socks5_port(port_arg)
            if scheme_opt == "socks5h"
            else parse_proxy_port(port_arg)
        )
        sys.stdout.write(
            curl_proxy_config(_Path(state_arg), parsed_port, scheme=scheme_opt)
        )
    elif command == "socks5-probe":
        from pathlib import Path as _Path

        state_arg, port_arg = _expect_args(command, raw, 2)
        rc, messages = probe_socks5_guard(
            _Path(state_arg), parse_socks5_port(port_arg)
        )
        for line in messages:
            print(line)
        return rc
    elif command == "validate-network-internal":
        _expect_args(command, raw, 0)
        return 0 if validate_network_internal(sys.stdin.read()) else 1
    elif command == "check-python-syntax":
        import ast
        from pathlib import Path as _Path

        clean = list(raw)
        code_opt: Path | None = None
        if clean[:1] == ["--code-dir"]:
            if len(clean) < 2:
                raise ValueError("--code-dir requires a path")
            code_opt = _Path(clean[1])
            clean = clean[2:]
        (file_arg,) = _expect_args(command, clean, 1)
        source = read_safe_code_text(
            _Path(file_arg), max_bytes=MAX_STAGED_ASSET_BYTES, base_dir=code_opt
        )
        try:
            ast.parse(source, filename=file_arg)
        except SyntaxError as exc:
            raise ValueError(f"invalid Python syntax in {file_arg}: {exc}") from None
    elif command == "validate-compose-mounts":
        from pathlib import Path as _Path

        clean = list(raw)
        profile_opt = "full"
        proxy_opt = False
        watch_opt = False
        trackers_sync_opt = True
        while clean and clean[0] in (
            "--profile",
            "--proxy",
            "--watch",
            "--trackers-sync",
        ):
            opt = clean.pop(0)
            if not clean:
                raise ValueError(f"{opt} requires a value")
            val = clean.pop(0)
            if opt == "--profile":
                profile_opt = val
            elif opt == "--proxy":
                proxy_opt = val == "1"
            elif opt == "--watch":
                watch_opt = val == "1"
            else:
                trackers_sync_opt = val == "1"
        state_arg, assets_arg = _expect_args(command, clean, 2)
        validate_compose_mounts(
            json.load(sys.stdin),
            state_dir=_Path(state_arg),
            assets_dir=_Path(assets_arg),
            profile=profile_opt,
            proxy_enabled=proxy_opt,
            watch_enabled=watch_opt,
            trackers_sync_enabled=trackers_sync_opt,
        )
    elif command == "compose-settings":
        clean = list(raw)
        profile_opt = "full"
        watch_opt: bool | None = None
        extra_vpn = False
        while clean and clean[0] in ("--profile", "--watch", "--extra-vpn"):
            opt = clean.pop(0)
            if opt == "--extra-vpn":
                extra_vpn = True
                continue
            if not clean:
                raise ValueError(f"{opt} requires a value")
            val = clean.pop(0)
            if opt == "--profile":
                profile_opt = val
            else:
                watch_opt = val == "1"
        _expect_args(command, clean, 0)
        print(
            "\n".join(
                compose_settings(
                    json.load(sys.stdin),
                    profile=profile_opt,
                    watch_enabled=watch_opt,
                    include_extra_vpn=extra_vpn,
                )
            )
        )
    elif command == "compose-countries":
        _expect_args(command, raw, 0)
        environment = json.load(sys.stdin)["services"]["gluetun"]["environment"]
        countries = environment.get("SERVER_COUNTRIES")
        print("" if countries is None else countries)
    elif command == "compose-inventory":
        labels_file: str | None = None
        check_labels = False
        include_proxy = False
        idx = 0
        while idx < len(raw):
            item = raw[idx]
            if item == "--check-labels":
                check_labels = True
            elif item == "--include-proxy":
                include_proxy = True
            elif item == "--labels-file":
                idx += 1
                if idx >= len(raw):
                    raise ValueError("--labels-file requires a path")
                labels_file = raw[idx]
            elif item.startswith("--labels-file="):
                labels_file = item.split("=", 1)[1]
            else:
                raise ValueError(f"unexpected argument: {item}")
            idx += 1
        raw_text = sys.stdin.read()
        if check_labels:
            needed = compose_needs_label_ids(raw_text)
            if needed:
                print("\n".join(needed))
                return 3
        extra_oneoff: dict[str, bool] = {}
        if labels_file is not None:
            from pathlib import Path as _Path

            for line in _Path(labels_file).read_text().splitlines():
                cid, sep, value = line.partition("=")
                if sep and cid.strip():
                    extra_oneoff[cid.strip()] = value.strip().lower() == "true"
        print(
            " ".join(
                compose_inventory(
                    raw_text, extra_oneoff, include_proxy=include_proxy
                )
            )
        )
    elif command == "validate-countries":
        (value,) = _expect_args(command, raw, 1)
        countries = [item.strip(" \t") for item in value.split(",")]
        if not countries or any(
            not item or not is_safe_country_name(item) for item in countries
        ):
            return 1
    elif command == "validate-cities":
        (value,) = _expect_args(command, raw, 1)
        if not value.strip():
            return 0
        cities = [item.strip(" \t") for item in value.split(",")]
        if any(not item or not is_safe_city_name(item) for item in cities):
            return 1
    elif command == "validate-hostnames":
        (value,) = _expect_args(command, raw, 1)
        if not value.strip():
            return 0
        hosts = [item.strip(" \t").lower() for item in value.split(",")]
        if any(not item or not is_safe_hostname(item) for item in hosts):
            return 1
    elif command == "validate-wireguard-mtu":
        (value,) = _expect_args(command, raw, 1)
        if not value.strip():
            return 0
        try:
            print(parse_wireguard_mtu(value))
        except ValueError as exc:
            return fail(str(exc))
    elif command == "parse-link-mtu":
        iface = "tun0"
        clean = list(raw)
        if clean[:1] == ["--interface"]:
            if len(clean) < 2:
                raise ValueError("--interface requires a name")
            iface = clean[1]
            clean = clean[2:]
        _expect_args(command, clean, 0)
        mtu = parse_link_mtu(sys.stdin.read(), interface=iface)
        if mtu is None:
            return 1
        print(mtu)
    elif command == "servers-for-selection":
        from pathlib import Path as _Path

        catalog_arg = ""
        mode_arg = ""
        countries_arg = ""
        cities_arg = ""
        hostnames_arg = ""
        for item in raw:
            if item.startswith("--catalog="):
                catalog_arg = item.split("=", 1)[1]
            elif item.startswith("--mode="):
                mode_arg = item.split("=", 1)[1]
            elif item.startswith("--countries="):
                countries_arg = item.split("=", 1)[1]
            elif item.startswith("--cities="):
                cities_arg = item.split("=", 1)[1]
            elif item.startswith("--hostnames="):
                hostnames_arg = item.split("=", 1)[1]
            else:
                raise ValueError(f"unexpected argument: {item}")
        if not catalog_arg or not mode_arg or not countries_arg:
            raise ValueError(
                "servers-for-selection requires --catalog, --mode, and --countries"
            )
        try:
            report = servers_for_selection(
                _Path(catalog_arg),
                mode_arg,
                split_countries(countries_arg),
                split_cities(cities_arg),
                split_hostnames(hostnames_arg),
            )
        except CatalogError as exc:
            return fail(str(exc), 3)
        if report["matched_count"] == 0:
            return fail(
                f"no {mode_arg} server matches the selected countries/cities/hostnames"
            )
        warnings_out: list[str] = []
        if report["missing_cities"]:
            missing_cities = ", ".join(report["missing_cities"])
            warnings_out.append(
                f"cities without {mode_arg} servers: {missing_cities}"
            )
        if report["missing_hostnames"]:
            missing_hosts = ", ".join(report["missing_hostnames"])
            warnings_out.append(
                f"hostnames without {mode_arg} servers: {missing_hosts}"
            )
        if warnings_out:
            print("; ".join(warnings_out))
    elif command == "countries-for-mode":
        from pathlib import Path as _Path

        catalog_arg, mode_arg, selected_arg = _parse_countries_for_mode(raw)
        # 3 means "no answer": the preflight is advisory until Gluetun has
        # written a usable catalog, so a missing or unusable one is skipped.
        try:
            offered = set(countries_from_catalog(_Path(catalog_arg), mode_arg))
        except CatalogError as exc:
            return fail(str(exc), 3)
        selected = split_countries(selected_arg)
        missing = [country for country in selected if country not in offered]
        if len(missing) == len(selected):
            return fail(
                f"none of the selected countries offers a {mode_arg} server: "
                f"{', '.join(selected)}"
            )
        if missing:
            print(", ".join(missing))
    elif command == "write-env":
        from pathlib import Path as _Path

        clean = _strip_separator(raw)
        if len(clean) < 2:
            raise ValueError("write-env requires a file and assignments")
        managed = dict(item.split("=", 1) for item in clean[1:])
        write_managed_env(_Path(clean[0]), managed)
    elif command == "env-value":
        from pathlib import Path as _Path

        file_arg, key_arg = _expect_args(command, raw, 2)
        value = dotenv_value(_Path(file_arg), key_arg)
        if value is None:
            return 1
        print(value)
    elif command == "validate-host-paths":
        from pathlib import Path as _Path

        clean = list(raw)
        code_opt: Path | None = None
        state_opt: Path | None = None
        auth_opt: Path | None = None
        watch_path_opt: Path | None = None
        no_downloads = False
        while clean and clean[0] in (
            "--code-dir",
            "--state-dir",
            "--auth-file",
            "--watch-path",
            "--no-downloads",
        ):
            opt = clean.pop(0)
            if opt == "--no-downloads":
                no_downloads = True
                continue
            if not clean:
                raise ValueError(f"{opt} requires a path")
            val = _Path(clean.pop(0))
            if opt == "--code-dir":
                code_opt = val
            elif opt == "--state-dir":
                state_opt = val
            elif opt == "--watch-path":
                watch_path_opt = val
            else:
                auth_opt = val
        if no_downloads:
            _expect_args(command, clean, 0)
            validate_host_paths(
                None,
                watch=watch_path_opt,
                code_dir=code_opt,
                state_dir=state_opt,
                auth_file=auth_opt,
                require_downloads=False,
            )
        else:
            (downloads,) = _expect_args(command, clean, 1)
            validate_host_paths(
                _Path(downloads),
                watch=watch_path_opt,
                code_dir=code_opt,
                state_dir=state_opt,
                auth_file=auth_opt,
            )
    elif command == "qbt-config":
        import errno
        from pathlib import Path as _Path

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
                config_root = _Path(clean.pop(0))
        (file_arg,) = _expect_args(command, clean, 1)
        try:
            config_text = read_safe_text(
                _Path(file_arg), max_bytes=MAX_QBT_CONFIG_BYTES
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
    elif command == "qbt-prepare-config":
        from pathlib import Path as _Path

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
        root_arg, rel_arg, seed_arg = _expect_args(command, clean, 3)
        try:
            action, problems = _qbt_prepare_config_impl(
                _Path(root_arg),
                _Path(rel_arg),
                _Path(seed_arg),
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
    elif command == "qbt-sync-watched-folders":
        from pathlib import Path as _Path

        clean = list(raw)
        watch_flag: bool | None = None
        while clean and clean[0] in ("--enabled", "--disabled"):
            opt = clean.pop(0)
            watch_flag = opt == "--enabled"
        if watch_flag is None:
            raise ValueError(
                "qbt-sync-watched-folders requires --enabled or --disabled"
            )
        (root_arg,) = _expect_args(command, clean, 1)
        print(qbt_sync_watched_folders(_Path(root_arg), watch_flag))
    elif command == "qbt-preferences":
        clean = list(raw)
        tracker_mode = DEFAULT_TRACKER_MODE
        while clean and clean[0] == "--tracker-mode":
            clean.pop(0)
            if not clean:
                raise ValueError("--tracker-mode requires a value")
            tracker_mode = clean.pop(0)
        _expect_args(command, clean, 0)
        try:
            fields, violations = evaluate_preferences(
                json.load(sys.stdin), tracker_mode=tracker_mode
            )
        except (PreferencesError, ValueError, RecursionError) as exc:
            return fail(str(exc), 2)
        print("\n".join(fields + violations))
    elif command == "canonical-ipv4":
        (value,) = _expect_args(command, raw, 1)
        address = canonical_ipv4(value)
        if address is None:
            return 1
        print(address)
    elif command == "canonical-ipv6":
        (value,) = _expect_args(command, raw, 1)
        address = canonical_ipv6(value)
        if address is None:
            return 1
        print(address)
    elif command == "validate-https-url":
        (url_arg,) = _expect_args(command, raw, 1)
        return 0 if is_safe_https_echo_url(url_arg) else 1
    elif command == "validate-secret-file":
        import stat
        from pathlib import Path as _Path

        clean = _strip_separator(raw)
        if not clean:
            raise ValueError("validate-secret-file requires at least one path")
        for file_arg in clean:
            target = _Path(file_arg)
            directory, leaf = open_parent_directory(target)
            try:
                if target.parent.name == "secrets":
                    dir_info = os.fstat(directory)
                    if stat.S_IMODE(dir_info.st_mode) != 0o700:
                        raise ValueError("secrets must have mode 700")
                descriptor = os.open(
                    leaf,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=directory,
                )
                with os.fdopen(descriptor, "rb") as handle:
                    info = os.fstat(handle.fileno())
                    check_private_owner(info, regular=True)
                    if stat.S_IMODE(info.st_mode) != 0o600:
                        raise ValueError(f"{file_arg} must have mode 600")
                    if not handle.read(4096).strip():
                        raise ValueError(f"{file_arg} is missing or empty")
            finally:
                os.close(directory)
    elif command == "sanitize-lines":
        _expect_args(command, raw, 0)
        raw_lines = (
            sys.stdin.buffer.read().decode("utf-8", errors="replace")
            if hasattr(sys.stdin, "buffer")
            else sys.stdin.read()
        )
        for line in raw_lines.splitlines():
            print(printable(line))
    elif command == "ipv6-global-routes":
        _expect_args(command, raw, 0)
        routes = ipv6_global_routes(sys.stdin.read())
        sys.stdout.writelines(f"{line}\n" for line in routes)
    elif command == "control-status":
        _expect_args(command, raw, 0)
        # Discard response headers and never echo their values on errors.
        status = re.match(
            r"[ \t]*HTTP/1\.[01] ([1-5][0-9]{2})(?:\s|$)", sys.stdin.read()
        )
        if not status:
            return 2
        print(status[1])
    elif command == "gluetun-settings":
        clean = list(raw)
        proxy_opt = False
        expected_dns_resolvers: str | None = None
        expected_block_ads: str | None = None
        expected_block_surveillance: str | None = None
        while clean and clean[0] in (
            "--proxy-enabled",
            "--dns-resolvers",
            "--dns-block-ads",
            "--dns-block-surveillance",
        ):
            opt = clean.pop(0)
            if not clean:
                raise ValueError(f"{opt} requires a value")
            val = clean.pop(0)
            if opt == "--proxy-enabled":
                proxy_opt = val == "1"
            elif opt == "--dns-resolvers":
                expected_dns_resolvers = parse_dns_resolvers(val)
            elif opt == "--dns-block-ads":
                expected_block_ads = parse_dns_block_toggle(val, "DNS_BLOCK_ADS")
            elif opt == "--dns-block-surveillance":
                expected_block_surveillance = parse_dns_block_toggle(
                    val, "DNS_BLOCK_SURVEILLANCE"
                )
        _expect_args(command, clean, 0)
        fields, violations = gluetun_env_settings(
            sys.stdin.read(),
            proxy_enabled=proxy_opt,
            expected_dns_resolvers=expected_dns_resolvers,
            expected_block_ads=expected_block_ads,
            expected_block_surveillance=expected_block_surveillance,
        )
        print("\n".join(fields + violations))
    elif command == "listen-binding":
        (port_arg,) = _expect_args(command, raw, 1)
        addresses, sep, rest = sys.stdin.read().partition("\n#SOCKETS\n")
        if sep != "\n#SOCKETS\n":
            raise ValueError("missing #SOCKETS delimiter")
        tcp_part, udp_sep, udp_part = rest.partition("\n#UDP\n")
        udp_arg = udp_part if udp_sep == "\n#UDP\n" else None
        print(listen_binding(addresses, tcp_part, int(port_arg), udp_arg))
    elif command == "namespace-snapshot":
        (port_arg,) = _expect_args(command, raw, 1)
        snapshot = sys.stdin.read()
        addresses, sep, rest = snapshot.partition("\n#SOCKETS\n")
        if sep != "\n#SOCKETS\n":
            raise ValueError("missing #SOCKETS delimiter")
        tcp_part, sep, rest = rest.partition("\n#UDP\n")
        if sep != "\n#UDP\n":
            raise ValueError("missing #UDP delimiter")
        udp_part, sep, rest = rest.partition("\n#RESOLV\n")
        if sep != "\n#RESOLV\n":
            raise ValueError("missing #RESOLV delimiter")
        resolv_part, sep, rest = rest.partition("\n#IPTABLES\n")
        if sep != "\n#IPTABLES\n":
            raise ValueError("missing #IPTABLES delimiter")
        v4_rules, v6_sep, v6_rules = rest.partition("\n#IP6TABLES\n")
        v6_arg = v6_rules if v6_sep == "\n#IP6TABLES\n" else None
        containment = namespace_containment(
            resolv_part, tcp_part, udp_part, v4_rules, v6_arg
        )
        port_num = int(port_arg)
        binding = (
            "parked"
            if port_num == 0
            else listen_binding(addresses, tcp_part, port_num, udp_part)
        )
        print(f"{containment}\n{binding}")
    elif command == "proton-server":
        from pathlib import Path as _Path

        catalog_arg, addr_arg = _expect_args(command, raw, 2)
        match = proton_server(_Path(catalog_arg), addr_arg)
        if match is None:
            return 2
        print("\n".join(match))
    elif command == "port-in-use":
        (port_arg,) = _expect_args(command, raw, 1)
        return 0 if port_in_use(int(port_arg)) else 1
    elif command == "geoip-fresh":
        from pathlib import Path as _Path

        db_arg, days_arg = _expect_args(command, raw, 2)
        return 0 if geoip_is_fresh(_Path(db_arg), int(days_arg)) else 1
    elif command == "geoip-releases":
        from datetime import date as _date

        _expect_args(command, raw, 0)
        print("\n".join(geoip_release_candidates(_date.today())))
    elif command == "geoip-install":
        from pathlib import Path as _Path

        src_arg, dst_arg = _expect_args(command, raw, 2)
        geoip_install(_Path(src_arg), _Path(dst_arg))
    elif command == "gunzip-bounded":
        from pathlib import Path as _Path

        src_arg, dst_arg, limit_arg = _expect_args(command, raw, 3)
        gunzip_bounded(_Path(src_arg), _Path(dst_arg), int(limit_arg))
    elif command == "write-checker-fragment":
        from pathlib import Path as _Path

        clean = _strip_separator(raw)
        if len(clean) < 1:
            raise ValueError("write-checker-fragment requires a path")
        target = _Path(clean[0])
        payload: dict[str, Any] = {}
        for item in clean[1:]:
            key, sep, val = item.partition("=")
            if not sep:
                raise ValueError(f"invalid fragment entry: {item}")
            if key in ("forwarded_port", "listen_port"):
                payload[key] = int(val) if val.isdigit() else None
            elif key == "geoip_json":
                if val:
                    try:
                        geoip_obj = json.loads(val)
                    except ValueError:
                        geoip_obj = {}
                    if isinstance(geoip_obj, dict):
                        payload["geoip_country"] = str(geoip_obj.get("country", ""))
                        payload["geoip_city"] = str(geoip_obj.get("city", ""))
            else:
                payload[key] = val
        atomic_write_private(
            target, (json.dumps(payload) + "\n").encode("utf-8"), mode=0o600
        )
    elif command == "write-checker-report":
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) not in (7, 12, 13, 17):
            raise ValueError(
                "write-checker-report expects 7, 12, 13, or 17 arguments"
            )
        (
            report_arg,
            exit_arg,
            mode_arg,
            qbt_arg,
            ipv4_arg,
            http_failed_arg,
            http_unknown_arg,
        ) = clean[:7]
        extra = clean[7:]
        stack_cli.write_checker_report(
            _Path(report_arg),
            int(exit_arg),
            mode_arg,
            qbt_arg,
            ipv4_arg,
            int(http_failed_arg),
            int(http_unknown_arg),
            stack_profile=extra[0] if extra else "full",
            proxy_enabled=(extra[1] == "1") if extra else False,
            proxy_port=(
                int(extra[2])
                if extra and extra[2].isdigit()
                else DEFAULT_VPN_PROXY_PORT
            ),
            proxy_failed=int(extra[3]) if extra else 0,
            proxy_unknown=int(extra[4]) if extra else 0,
            tracker_mode=(
                extra[5] if len(extra) >= 6 and extra[5] else DEFAULT_TRACKER_MODE
            ),
            socks5_enabled=(extra[6] == "1") if len(extra) >= 10 else False,
            socks5_port=(
                int(extra[7])
                if len(extra) >= 10 and extra[7].isdigit()
                else DEFAULT_VPN_SOCKS5_PORT
            ),
            socks5_failed=int(extra[8]) if len(extra) >= 10 else 0,
            socks5_unknown=int(extra[9]) if len(extra) >= 10 else 0,
        )
    elif command in ("build-monitor-status", "write-monitor-status"):
        from pathlib import Path as _Path

        import stack_cli
        from gluetun_stack import monitor_state

        clean = list(raw)
        opts: dict[str, str] = {}
        while clean and clean[0].startswith("--") and clean[0] != "--":
            key = clean.pop(0)
            if not clean:
                raise ValueError(f"{key} requires a value")
            opts[key[2:]] = clean.pop(0)
        code_arg, state_arg = _expect_args(command, clean, 2)
        pid_val = opts.get("pid", "")
        exit_val = opts.get("exit-code", "")
        proxy_port_val = opts.get("proxy-port", "")
        socks5_port_val = opts.get("socks5-port", "")
        state_path = _Path(state_arg)
        status_obj = stack_cli.build_monitor_status(
            _Path(code_arg),
            state_path,
            state=opts.get("state", "unknown"),
            pid=int(pid_val) if pid_val.isdigit() else None,
            ready=opts.get("ready", "0") == "1",
            last_exit_code=int(exit_val) if exit_val.lstrip("-").isdigit() else None,
            runtime_engine=opts.get("engine", ""),
            runtime_name=opts.get("runtime-name", ""),
            vpn_mode=opts.get("vpn-mode", ""),
            checker_report_path=opts.get("checker-report", ""),
            alert_severity=opts.get("alert-severity", ""),
            alert_message=opts.get("alert-message", ""),
            stack_profile=opts.get("stack-profile", "full"),
            proxy_enabled=opts.get("proxy-enabled", "0") == "1",
            proxy_port=(
                int(proxy_port_val)
                if proxy_port_val.isdigit()
                else DEFAULT_VPN_PROXY_PORT
            ),
            socks5_enabled=opts.get("socks5-enabled", "0") == "1",
            socks5_port=(
                int(socks5_port_val)
                if socks5_port_val.isdigit()
                else DEFAULT_VPN_SOCKS5_PORT
            ),
            tracker_mode=opts.get("tracker-mode", DEFAULT_TRACKER_MODE),
        )
        encoded = (json.dumps(status_obj, indent=2, sort_keys=True) + "\n").encode(
            "utf-8"
        )
        if command == "write-monitor-status":
            mon_fd = monitor_state.ensure_private_monitor_dir(state_path)
            try:
                monitor_state.write_status_json_bytes(mon_fd, encoded)
            finally:
                os.close(mon_fd)
        else:
            sys.stdout.buffer.write(encoded)
    elif command == "stack-status":
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) < 2:
            raise ValueError("stack-status requires code_dir and state_dir")
        code_arg, state_arg = clean[0], clean[1]
        as_json = False
        do_probe = False
        for item in clean[2:]:
            if item == "--json":
                as_json = True
            elif item == "--probe":
                do_probe = True
            elif item in ("-h", "--help"):
                print("Usage: gluetun-stack status [--json] [--probe]")
                return 0
            elif item.startswith("-"):
                raise ValueError(f"unknown status option: {item}")
            else:
                raise ValueError(f"unexpected status argument: {item}")
        status_obj = stack_cli.collect_stack_status(
            _Path(code_arg), _Path(state_arg), probe=do_probe
        )
        if as_json:
            print(json.dumps(status_obj, indent=2, sort_keys=True))
        else:
            print(stack_cli.format_status_human(status_obj))
    elif command == "qbt-password":
        import getpass
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) < 2:
            raise ValueError("qbt-password requires code_dir and state_dir")
        code_arg, state_arg = clean[0], clean[1]
        from_stdin = False
        skip_running_check = False
        for item in clean[2:]:
            if item == "--password-stdin":
                from_stdin = True
            elif item == "--no-running-check":
                skip_running_check = True
            elif item in ("-h", "--help"):
                print("Usage: gluetun-stack qbt-password [--password-stdin]")
                return 0
            elif item.startswith("-"):
                raise ValueError(f"unknown qbt-password option: {item}")
            else:
                raise ValueError(f"unexpected qbt-password argument: {item}")
        if from_stdin:
            password = sys.stdin.readline().rstrip("\r\n")
        else:
            if not sys.stdin.isatty():
                raise ValueError(
                    "pass --password-stdin when stdin is not a terminal"
                )
            password = getpass.getpass("New qBittorrent Web UI password (user admin): ")
            confirm = getpass.getpass("Confirm password: ")
            if password != confirm:
                raise ValueError("passwords do not match")
        stack_cli.set_qbt_password(
            _Path(code_arg),
            _Path(state_arg),
            password,
            check_running=not skip_running_check,
        )
        print("PASS: updated qBittorrent Web UI password (username: admin)")
    elif command == "cli-init":
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) < 3:
            raise ValueError("cli-init requires code_dir, state_dir, and python")
        return stack_cli.run_init(
            _Path(clean[0]), _Path(clean[1]), clean[2], clean[3:]
        )
    elif command == "cli-launchd":
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) < 3:
            raise ValueError("cli-launchd requires code_dir, state_dir, and python")
        return stack_cli.manage_launchd(
            _Path(clean[0]), _Path(clean[1]), clean[2], clean[3:]
        )
    elif command == "cli-migrate":
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) < 2:
            raise ValueError("cli-migrate requires code_dir and state_dir")
        code_arg, state_arg = clean[0], clean[1]
        rest_args = clean[2:]
        force = False
        old_arg = ""
        for item in rest_args:
            if item in ("-h", "--help"):
                print("Usage: gluetun-stack migrate OLD_CHECKOUT_DIR [--force]")
                return 0
            if item == "--force":
                force = True
            elif item.startswith("-"):
                raise ValueError(f"unknown migrate option: {item}")
            elif not old_arg:
                old_arg = item
            else:
                raise ValueError(f"unexpected migrate argument: {item}")
        if not old_arg:
            raise ValueError("migrate requires OLD_CHECKOUT_DIR")
        return stack_cli.migrate_checkout(
            _Path(old_arg), _Path(code_arg), _Path(state_arg), force=force
        )
    elif command == "cli-config":
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) < 2:
            raise ValueError("cli-config requires code_dir and state_dir")
        return stack_cli.manage_config(_Path(clean[0]), _Path(clean[1]), clean[2:])
    elif command == "cli-countries":
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) < 1:
            raise ValueError("cli-countries requires state_dir")
        return stack_cli.manage_countries(_Path(clean[0]), clean[1:])
    elif command == "cli-wireguard-key":
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) < 1:
            raise ValueError("cli-wireguard-key requires state_dir")
        return stack_cli.manage_wireguard_key(_Path(clean[0]), clean[1:])
    elif command == "cli-runtime":
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) < 2:
            raise ValueError("cli-runtime requires code_dir and state_dir")
        return stack_cli.manage_runtime(_Path(clean[0]), _Path(clean[1]), clean[2:])
    elif command == "cli-proxy":
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) < 2:
            raise ValueError("cli-proxy requires code_dir and state_dir")
        return stack_cli.manage_proxy(_Path(clean[0]), _Path(clean[1]), clean[2:])
    elif command == "cli-run":
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) < 2:
            raise ValueError("cli-run requires code_dir and state_dir")
        return stack_cli.run_via_proxy(_Path(clean[0]), _Path(clean[1]), clean[2:])
    elif command == "cli-torrent":
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) < 2:
            raise ValueError("cli-torrent requires code_dir and state_dir")
        return stack_cli.manage_torrent(_Path(clean[0]), _Path(clean[1]), clean[2:])
    elif command == "cli-upgrade-images":
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) < 2:
            raise ValueError("cli-upgrade-images requires code_dir and state_dir")
        return stack_cli.manage_upgrade_images(
            _Path(clean[0]), _Path(clean[1]), clean[2:]
        )
    elif command == "cli-reconnect":
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) < 2:
            raise ValueError("cli-reconnect requires code_dir and state_dir")
        return stack_cli.manage_reconnect(
            _Path(clean[0]), _Path(clean[1]), clean[2:]
        )
    elif command == "cli-diagnose":
        from pathlib import Path as _Path

        import stack_cli

        clean = _strip_separator(raw)
        if len(clean) < 2:
            raise ValueError("cli-diagnose requires code_dir and state_dir")
        return stack_cli.manage_diagnose(
            _Path(clean[0]), _Path(clean[1]), clean[2:]
        )
    else:
        return fail(f"unknown command: {command}", 2)
    return 0


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if not arguments or arguments[0] in ("-h", "--help"):
        print(
            "Usage: stack_helpers.py <command> [args...]",
            file=sys.stdout if arguments else sys.stderr,
        )
        return 0 if arguments else 2
    command, rest = arguments[0], arguments[1:]
    try:
        return _dispatch(command, rest)
    except CatalogError as exc:
        return fail(str(exc))
    except _CommandTimeout as exc:
        return fail(str(exc), 2)
    except Exception as exc:
        if not (
            isinstance(
                exc,
                (EOFError, OSError, ValueError, KeyError, TypeError, RecursionError),
            )
            or (type(exc).__module__ == "zlib" and type(exc).__name__ == "error")
        ):
            raise
        # Messages name the problem without echoing input values back. The
        # dotenv reader keeps its old contract: 1 is an absent key, 2 is input
        # that could not be read.
        runtime_command = (
            command.startswith("runtime-") or command == "podman-machine-name"
        )
        # OSError contains paths and JSON errors contain input offsets; runtime
        # errors stay bounded and never echo an invalid target or record body.
        detail = (
            "could not access safe runtime state"
            if runtime_command and isinstance(exc, OSError)
            else str(exc)
        )
        status = 2 if command == "env-value" or runtime_command else 1
        return fail(f"{command}: {detail}", status)


if __name__ == "__main__":
    sys.modules.setdefault("stack_helpers", sys.modules["__main__"])
    raise SystemExit(main())
