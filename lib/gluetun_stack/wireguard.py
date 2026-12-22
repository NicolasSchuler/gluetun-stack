"""Proton WireGuard configuration parsing, key storage and tunnel MTU."""

from __future__ import annotations

import os
import re
import stat
import sys
import time
from typing import TYPE_CHECKING

from gluetun_stack.compose import parse_wireguard_mtu
from gluetun_stack.fs_security import atomic_write_private, open_dir_fd
from gluetun_stack.verb_args import expect_args, fail

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path
    from typing import Any


_LINK_MTU_RE = re.compile(r"\bmtu\s+(\d+)\b")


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


WIREGUARD_KEY_RE = re.compile(r"^[A-Za-z0-9+/]{43}=$")


MAX_WG_CONF_BYTES = 65536


# Proton's manual WireGuard configurations expire after 365 days.
KEY_AGE_WARNING_DAYS = 335


def wireguard_key_age_days(state_dir: Path) -> int | None:
    """Days since the WireGuard key file was last written, or None without one."""
    try:
        info = (state_dir / "secrets/wireguard_private_key").lstat()
    except OSError:
        return None
    return max(0, int((time.time() - info.st_mtime) // 86400))


def extract_wireguard_conf_info(conf_path: Path) -> tuple[str, dict[str, Any]]:
    """Extract one 44-char base64 PrivateKey and non-secret Proton metadata."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(conf_path, flags)
    except OSError as exc:
        raise ValueError(
            f"WireGuard configuration could not be opened safely: {exc.strerror}"
        ) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("WireGuard configuration must be a regular file")
        if info.st_uid != os.getuid():
            raise ValueError("WireGuard configuration must belong to the current user")
        if info.st_nlink != 1:
            raise ValueError("WireGuard configuration must not be hard-linked")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(MAX_WG_CONF_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > MAX_WG_CONF_BYTES:
        raise ValueError("WireGuard configuration exceeds size limit")
    text = raw.decode("utf-8")
    keys: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"^PrivateKey\s*=", stripped):
            _, _, value = stripped.partition("=")
            keys.append(value.strip())
    if len(keys) != 1 or not WIREGUARD_KEY_RE.fullmatch(keys[0]):
        raise ValueError(
            "WireGuard configuration must contain one valid 44-character PrivateKey"
        )
    metadata = parse_wireguard_conf_metadata(text)
    return keys[0], metadata


def install_wireguard_key(state_dir: Path, wg_key: str, *, force: bool) -> Path:
    """Write the key to secrets/wireguard_private_key (mode 600, dir 700).

    Refuses a symlinked secrets dir and, without force, an existing key.
    """
    secrets_dir = state_dir / "secrets"
    if secrets_dir.is_symlink():
        raise ValueError("secrets must not be a symbolic link")
    secrets_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    dir_fd = open_dir_fd(secrets_dir)
    try:
        os.fchmod(dir_fd, 0o700)
    finally:
        os.close(dir_fd)
    key_path = secrets_dir / "wireguard_private_key"
    if (key_path.exists() or key_path.is_symlink()) and not force:
        raise ValueError(f"{key_path} already exists (pass --force to replace)")
    atomic_write_private(key_path, wg_key.encode("ascii"), mode=0o600)
    return key_path


def verb_validate_wireguard_mtu(raw: list[str]) -> int:
    """`validate-wireguard-mtu VALUE`: print the checked MTU."""
    (value,) = expect_args("validate-wireguard-mtu", raw, 1)
    if not value.strip():
        return 0
    try:
        print(parse_wireguard_mtu(value))
    except ValueError as exc:
        return fail(str(exc))
    return 0


def verb_parse_link_mtu(raw: list[str]) -> int:
    """`parse-link-mtu [--interface NAME]`: print the link MTU."""
    iface = "tun0"
    clean = list(raw)
    if clean[:1] == ["--interface"]:
        if len(clean) < 2:
            raise ValueError("--interface requires a name")
        iface = clean[1]
        clean = clean[2:]
    expect_args("parse-link-mtu", clean, 0)
    mtu = parse_link_mtu(sys.stdin.read(), interface=iface)
    if mtu is None:
        return 1
    print(mtu)
    return 0
