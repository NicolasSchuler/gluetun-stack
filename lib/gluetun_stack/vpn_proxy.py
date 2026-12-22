"""Shared VPN proxy secrets, SOCKS5h probing and client audit."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack.compose import parse_proxy_port, parse_socks5_port
from gluetun_stack.constants import PROXY_SECRET_FILES, VPN_CLIENTS_NETWORK
from gluetun_stack.fs_security import (
    check_private_owner,
    ensure_owned_subdir,
    open_dir_fd,
    write_secret_atomically,
)
from gluetun_stack.verb_args import expect_args

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import Any


def ensure_proxy_secrets(state_dir: Path, *, rotate: bool = False) -> bool:
    """Create or rotate the four mode-600 proxy secret files under state_dir/secrets.

    Returns True if files were created/rotated, False if all four already existed
    and passed validation.
    """
    import secrets
    import stat

    state_root = state_dir.resolve(strict=False)
    state_fd = open_dir_fd(state_root)
    try:
        secrets_fd = ensure_owned_subdir(state_fd, "secrets", 0o700)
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
            write_secret_atomically(secrets_fd, name, value)
        return True
    finally:
        os.close(secrets_fd)


def read_proxy_client_credentials(state_dir: Path) -> tuple[str, str]:
    """Read and validate secrets/proxy_client_{user,password} strictly."""
    import stat

    secrets_dir = state_dir / "secrets"
    secrets_fd = open_dir_fd(secrets_dir)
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
    clients_network: str = VPN_CLIENTS_NETWORK,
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
        raw_config = item.get("Config")
        config: dict[str, Any] = raw_config if isinstance(raw_config, dict) else {}
        raw_labels = config.get("Labels")
        labels: dict[str, Any] = raw_labels if isinstance(raw_labels, dict) else {}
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

        raw_state = item.get("State")
        state_obj: dict[str, Any] = raw_state if isinstance(raw_state, dict) else {}
        running = bool(state_obj.get("Running", False))
        status_str = str(
            state_obj.get("Status") or ("running" if running else "exited")
        )
        image = str(config.get("Image") or "")
        raw_host_cfg = item.get("HostConfig")
        host_cfg: dict[str, Any] = (
            raw_host_cfg if isinstance(raw_host_cfg, dict) else {}
        )
        net_mode = str(host_cfg.get("NetworkMode") or "")
        raw_net_settings = item.get("NetworkSettings")
        net_settings: dict[str, Any] = (
            raw_net_settings if isinstance(raw_net_settings, dict) else {}
        )
        raw_nets_map = net_settings.get("Networks")
        nets_map: dict[str, Any] = (
            raw_nets_map if isinstance(raw_nets_map, dict) else {}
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
        raw_env_list = config.get("Env")
        env_list: list[Any] = raw_env_list if isinstance(raw_env_list, list) else []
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


def verb_ensure_proxy_secrets(raw: list[str]) -> int:
    """`ensure-proxy-secrets [--rotate] STATE_DIR`: create or rotate proxy secrets."""
    clean = list(raw)
    rotate = False
    while clean and clean[0] == "--rotate":
        rotate = True
        clean.pop(0)
    (state_arg,) = expect_args("ensure-proxy-secrets", clean, 1)
    changed = ensure_proxy_secrets(Path(state_arg), rotate=rotate)
    if changed:
        print("rotated" if rotate else "created")
    return 0


def verb_curl_proxy_config(raw: list[str]) -> int:
    """`curl-proxy-config [--scheme S] STATE_DIR PORT`: print a curl proxy config."""
    clean = list(raw)
    scheme_opt = "http"
    if clean[:1] == ["--scheme"]:
        if len(clean) < 2:
            raise ValueError("--scheme requires http or socks5h")
        scheme_opt = clean[1]
        clean = clean[2:]
    state_arg, port_arg = expect_args("curl-proxy-config", clean, 2)
    parsed_port = (
        parse_socks5_port(port_arg)
        if scheme_opt == "socks5h"
        else parse_proxy_port(port_arg)
    )
    sys.stdout.write(
        curl_proxy_config(Path(state_arg), parsed_port, scheme=scheme_opt)
    )
    return 0


def verb_socks5_probe(raw: list[str]) -> int:
    """`socks5-probe STATE_DIR PORT`: probe the guarded SOCKS5h listener."""
    state_arg, port_arg = expect_args("socks5-probe", raw, 2)
    rc, messages = probe_socks5_guard(
        Path(state_arg), parse_socks5_port(port_arg)
    )
    for line in messages:
        print(line)
    return rc


def verb_validate_network_internal(raw: list[str]) -> int:
    """`validate-network-internal`: exit 0 when stdin's network is internal."""
    expect_args("validate-network-internal", raw, 0)
    return 0 if validate_network_internal(sys.stdin.read()) else 1
