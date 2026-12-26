"""Shared VPN proxy network, port, and live security probes for `check-connection.sh`.

Verifies `vpn-proxy` published loopback ports (HTTP and optional SOCKS5h),
`dns_search: [.]`, `internal: true` proxy networks (`proxy-upstream` restricted
strictly to `gluetun` and `vpn-proxy`; `gluetun` excluded from
`gluetun-vpn-clients`), unauthenticated HTTP `407` refusal, HTTP/CONNECT SSRF
`403` blocks, and RFC 1929 / SSRF / UDP-ASSOCIATE SOCKS5h checks.
"""

from __future__ import annotations

import json
import subprocess
import sys
from typing import TYPE_CHECKING

from gluetun_stack.vpn_proxy import (
    curl_proxy_config,
    probe_socks5_guard,
    validate_network_internal,
)

if TYPE_CHECKING:
    from gluetun_stack.checker import CheckerSession

_RESERVED_UPSTREAM_ALIAS = "gluetun-proxy-upstream"
_EXPECTED_CLIENTS_SELF_ENV = "PROXY_CLIENTS_SELF_HOST=vpn-proxy-clients-net"


def _same_container_id(
    candidate: str, expected: str, *, allow_prefix: bool
) -> bool:
    if not expected:
        return False
    if candidate == expected:
        return True
    return (
        allow_prefix
        and len(expected) >= 12
        and candidate.startswith(expected)
    )


def _claims_reserved_upstream_name(item: dict[str, object], net_name: str) -> bool:
    raw_name = item.get("Name")
    if isinstance(raw_name, str):
        cleaned = raw_name.strip().lstrip("/").rstrip(".").lower()
        if cleaned == _RESERVED_UPSTREAM_ALIAS:
            return True
    net_settings = item.get("NetworkSettings")
    networks = (
        net_settings.get("Networks") if isinstance(net_settings, dict) else None
    )
    if not isinstance(networks, dict):
        return False
    targets = (
        [networks[net_name]]
        if net_name in networks and isinstance(networks[net_name], dict)
        else [v for v in networks.values() if isinstance(v, dict)]
    )
    for net_cfg in targets:
        for field_name in ("Aliases", "DNSNames"):
            entries = net_cfg.get(field_name)
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if (
                    isinstance(entry, str)
                    and entry.strip().rstrip(".").lower() == _RESERVED_UPSTREAM_ALIAS
                ):
                    return True
    return False


def check_proxy_network_and_ports(session: CheckerSession) -> None:
    """Verify vpn-proxy published ports, dns_search, and internal network isolation."""
    pp_rc, pp_raw = session.engine_bounded(
        10.0, 65536, ["port", session.proxy_id], stderr=subprocess.DEVNULL
    )
    if pp_rc != 0:
        session.unknown("could not inspect vpn-proxy's published ports")
    proxy_ports = pp_raw.decode("utf-8", errors="replace").strip()
    if session.socks5_enabled:
        sorted_actual = sorted(proxy_ports.splitlines())
        expected_sorted = sorted(
            [
                f"1080/tcp -> 127.0.0.1:{session.socks5_port}",
                f"8888/tcp -> 127.0.0.1:{session.proxy_port}",
            ]
        )
        if sorted_actual != expected_sorted:
            print(
                f"FAIL: unexpected vpn-proxy published-port set:\n"
                f"{proxy_ports or '  (none)'}",
                file=sys.stderr,
            )
            session.fail(
                f"vpn-proxy is not published exclusively on "
                f"127.0.0.1:{session.proxy_port} and 127.0.0.1:{session.socks5_port}"
            )
        session.pass_msg(
            f"shared VPN proxy is host-loopback only "
            f"(HTTP 127.0.0.1:{session.proxy_port}, "
            f"SOCKS5h 127.0.0.1:{session.socks5_port})"
        )
    else:
        expected_single = f"8888/tcp -> 127.0.0.1:{session.proxy_port}"
        if proxy_ports != expected_single:
            print(
                f"FAIL: unexpected vpn-proxy published-port set:\n"
                f"{proxy_ports or '  (none)'}",
                file=sys.stderr,
            )
            session.fail(
                f"vpn-proxy is not published exclusively on "
                f"127.0.0.1:{session.proxy_port}"
            )
        session.pass_msg(
            f"shared VPN proxy is host-loopback only "
            f"(127.0.0.1:{session.proxy_port})"
        )

    pds_rc, pds_raw = session.engine_bounded(
        10.0,
        65536,
        [
            "inspect",
            "--format",
            "{{range .HostConfig.DnsSearch}}{{println .}}{{end}}",
            session.proxy_id,
        ],
        stderr=subprocess.DEVNULL,
    )
    if pds_rc != 0:
        session.unknown("could not inspect vpn-proxy's DNS search configuration")
    if pds_raw.decode("utf-8", errors="replace").strip() != ".":
        session.fail(
            "vpn-proxy must set dns_search to '.' so host search domains are "
            "not inherited; recreate the stack with ./start-stack.sh"
        )

    penv_rc, penv_raw = session.engine_bounded(
        10.0,
        65536,
        [
            "inspect",
            "--format",
            "{{range .Config.Env}}{{println .}}{{end}}",
            session.proxy_id,
        ],
        stderr=subprocess.DEVNULL,
    )
    if penv_rc != 0:
        session.unknown("could not inspect vpn-proxy's environment")
    if _EXPECTED_CLIENTS_SELF_ENV not in penv_raw.decode(
        "utf-8", errors="replace"
    ).splitlines():
        session.fail(
            "vpn-proxy must set PROXY_CLIENTS_SELF_HOST=vpn-proxy-clients-net "
            "to exclude gluetun-vpn-clients from upstream pinning; recreate "
            "the stack with ./start-stack.sh"
        )

    pn_rc, pn_raw = session.engine_bounded(
        10.0,
        65536,
        [
            "inspect",
            "--format",
            "{{range $k, $v := .NetworkSettings.Networks}}{{println $k}}{{end}}",
            session.proxy_id,
        ],
        stderr=subprocess.DEVNULL,
    )
    if pn_rc != 0:
        session.unknown("could not inspect vpn-proxy's attached networks")
    found_upstream_net = False
    found_clients_net = False
    for net_name in pn_raw.decode("utf-8", errors="replace").splitlines():
        net_name = net_name.strip()
        if not net_name:
            continue
        if "proxy-upstream" not in net_name and "vpn-clients" not in net_name:
            continue
        ni_rc, ni_raw = session.engine_bounded(
            10.0,
            65536,
            ["network", "inspect", net_name],
            stderr=subprocess.DEVNULL,
        )
        if ni_rc != 0:
            session.unknown(f"could not inspect proxy network {net_name}")
        try:
            net_internal = validate_network_internal(
                ni_raw.decode("utf-8", errors="replace")
            )
        except ValueError:
            session.unknown(f"could not interpret proxy network {net_name}")
            return
        if not net_internal:
            session.fail(
                f"proxy network {net_name} must be configured with internal: true"
            )
        if "proxy-upstream" in net_name:
            found_upstream_net = True
            mem_rc, mem_raw = session.engine_bounded(
                10.0,
                65536,
                [
                    "ps",
                    "-a",
                    "--no-trunc",
                    "--filter",
                    f"network={net_name}",
                    "--format",
                    "{{.ID}}",
                ],
                stderr=subprocess.DEVNULL,
            )
            if mem_rc != 0:
                session.unknown(f"could not list containers attached to {net_name}")
            members = [
                line.strip()
                for line in mem_raw.decode("utf-8", errors="replace").splitlines()
                if line.strip()
            ]
            for member_id in members:
                allowed = member_id in (session.gluetun_id, session.proxy_id)
                if (
                    not allowed
                    and not session.compose_no_trunc
                    and len(session.gluetun_id) >= 12
                    and len(session.proxy_id) >= 12
                    and (
                        member_id.startswith(session.gluetun_id)
                        or member_id.startswith(session.proxy_id)
                    )
                ):
                    allowed = True
                if not allowed:
                    session.fail(
                        f"unexpected container {member_id} is attached to "
                        f"internal network {net_name} (only gluetun and "
                        "vpn-proxy are permitted)"
                    )
            if len(members) > 2:
                session.fail(
                    f"internal network {net_name} has unexpected extra containers"
                )
        if "vpn-clients" in net_name:
            found_clients_net = True
            cmem_rc, cmem_raw = session.engine_bounded(
                10.0,
                65536,
                [
                    "ps",
                    "-a",
                    "--no-trunc",
                    "--filter",
                    f"network={net_name}",
                    "--format",
                    "{{.ID}}",
                ],
                stderr=subprocess.DEVNULL,
            )
            if cmem_rc != 0:
                session.unknown(f"could not list containers attached to {net_name}")
            allow_prefix = not session.compose_no_trunc
            external_ids: list[str] = []
            for member_id in cmem_raw.decode("utf-8", errors="replace").splitlines():
                member_id = member_id.strip()
                if not member_id:
                    continue
                if _same_container_id(
                    member_id, session.proxy_id, allow_prefix=allow_prefix
                ):
                    continue
                if _same_container_id(
                    member_id, session.gluetun_id, allow_prefix=allow_prefix
                ):
                    session.fail(
                        f"Gluetun must not attach directly to {net_name} "
                        "(external containers must route only via vpn-proxy)"
                    )
                external_ids.append(member_id)
            if external_ids:
                ext_rc, ext_raw = session.engine_bounded(
                    10.0,
                    262144,
                    ["inspect", *external_ids],
                    stderr=subprocess.DEVNULL,
                )
                if ext_rc != 0:
                    session.unknown(
                        f"could not inspect containers attached to {net_name}"
                    )
                try:
                    inspected = json.loads(ext_raw.decode("utf-8", errors="replace"))
                except ValueError:
                    session.unknown(
                        f"could not interpret containers attached to {net_name}"
                    )
                    return
                if not isinstance(inspected, list):
                    session.unknown(
                        f"could not interpret containers attached to {net_name}"
                    )
                    return
                for item in inspected:
                    if isinstance(item, dict) and _claims_reserved_upstream_name(
                        item, net_name
                    ):
                        cid_label = str(item.get("Id") or item.get("Name") or "unknown")
                        session.fail(
                            f"container {cid_label} on {net_name} claims reserved "
                            f"upstream name {_RESERVED_UPSTREAM_ALIAS}"
                        )

    if not found_upstream_net:
        session.fail("vpn-proxy is missing its internal proxy-upstream network")
    if not found_clients_net:
        session.fail("vpn-proxy is missing its internal vpn-clients network")

    gn_rc, gn_raw = session.engine_bounded(
        10.0,
        65536,
        [
            "inspect",
            "--format",
            "{{range $k, $v := .NetworkSettings.Networks}}{{println $k}}{{end}}",
            session.gluetun_id,
        ],
        stderr=subprocess.DEVNULL,
    )
    if gn_rc != 0:
        session.unknown("could not inspect Gluetun's attached networks")
    gluetun_upstream_net = False
    for net_name in gn_raw.decode("utf-8", errors="replace").splitlines():
        net_name = net_name.strip()
        if not net_name:
            continue
        if "vpn-clients" in net_name:
            session.fail(
                f"Gluetun must not attach directly to {net_name} "
                "(external containers must route only via vpn-proxy)"
            )
        if "proxy-upstream" in net_name:
            gluetun_upstream_net = True
    if not gluetun_upstream_net:
        session.fail(
            "Gluetun is missing from the internal proxy-upstream network "
            "that vpn-proxy forwards to"
        )
    session.pass_msg(
        "proxy-upstream and gluetun-vpn-clients networks are internal-only "
        "and isolate Gluetun"
    )


def check_proxy_live_probes(session: CheckerSession) -> None:
    """Probe shared HTTP/CONNECT and optional SOCKS5h auth and SSRF controls."""
    if not session.curl_available:
        session.report(
            "UNKNOWN",
            "curl is not installed; the shared VPN proxy security probes "
            "were not made",
        )
        session.proxy_unknown = 1
    else:
        _, unauth_out = session.curl_bounded(
            [
                "--disable",
                "--noproxy",
                "",
                "--proxy",
                f"http://127.0.0.1:{session.proxy_port}",
                "-s",
                "-o",
                "/dev/null",
                "-w",
                "%{http_code}",
                "--connect-timeout",
                "10",
                "--max-time",
                "20",
                "-g",
                "--",
                "http://example.invalid/",
            ],
            always_output=True,
        )
        unauth_status = unauth_out.strip() or "000"
        if unauth_status == "407":
            session.pass_msg(
                "the shared VPN proxy refuses unauthenticated requests (HTTP 407)"
            )
        elif unauth_status == "000":
            session.report(
                "UNKNOWN",
                "the shared VPN proxy did not answer an unauthenticated probe; "
                "its authentication was not checked",
            )
            session.proxy_unknown = 1
        else:
            session.report(
                "FAIL",
                f"an unauthenticated request to the shared VPN proxy returned "
                f"HTTP {unauth_status}, expected 407",
            )
            session.proxy_failed = 1

        try:
            proxy_cfg = curl_proxy_config(
                session.state_dir, session.proxy_port, scheme="http"
            )
        except (OSError, ValueError):
            session.report(
                "UNKNOWN",
                "could not load shared VPN proxy client credentials for "
                "SSRF probes",
            )
            session.proxy_unknown = 1
        else:
            cfg_bytes = proxy_cfg.encode("utf-8")
            ssrf_all_403 = True
            for ssrf_url in (
                "http://127.0.0.1:8080/api/v2/app/version",
                "http://127.0.0.1:8000/v1/vpn/status",
                "http://gluetun:8889/",
            ):
                _, code_out = session.curl_bounded(
                    [
                        "--disable",
                        "--noproxy",
                        "",
                        "--config",
                        "-",
                        "-s",
                        "-o",
                        "/dev/null",
                        "-w",
                        "%{http_code}",
                        "--connect-timeout",
                        "10",
                        "--max-time",
                        "20",
                        "-g",
                        "--",
                        ssrf_url,
                    ],
                    stdin_bytes=cfg_bytes,
                    always_output=True,
                )
                ssrf_code = code_out.strip() or "000"
                if ssrf_code == "403":
                    continue
                ssrf_all_403 = False
                if ssrf_code == "000":
                    session.report(
                        "UNKNOWN",
                        f"the shared VPN proxy did not answer SSRF probe "
                        f"{ssrf_url}",
                    )
                    session.proxy_unknown = 1
                else:
                    session.report(
                        "FAIL",
                        f"the shared VPN proxy returned HTTP {ssrf_code} for "
                        f"forbidden target {ssrf_url}, expected 403",
                    )
                    session.proxy_failed = 1

            _, conn_out = session.curl_bounded(
                [
                    "--disable",
                    "--noproxy",
                    "",
                    "--config",
                    "-",
                    "-s",
                    "-o",
                    "/dev/null",
                    "-w",
                    "%{http_connect}",
                    "--connect-timeout",
                    "10",
                    "--max-time",
                    "20",
                    "-g",
                    "--",
                    "https://127.0.0.1:8080/",
                ],
                stdin_bytes=cfg_bytes,
                always_output=True,
            )
            connect_code = conn_out.strip() or "000"
            if connect_code != "403":
                ssrf_all_403 = False
                if connect_code == "000":
                    session.report(
                        "UNKNOWN",
                        "the shared VPN proxy did not answer CONNECT SSRF probe "
                        "for 127.0.0.1:8080",
                    )
                    session.proxy_unknown = 1
                else:
                    session.report(
                        "FAIL",
                        f"the shared VPN proxy returned CONNECT HTTP "
                        f"{connect_code} for forbidden target 127.0.0.1:8080, "
                        "expected 403",
                    )
                    session.proxy_failed = 1
            if ssrf_all_403:
                session.pass_msg(
                    "the shared VPN proxy blocks loopback and internal targets "
                    "(HTTP/CONNECT 403)"
                )

    if session.socks5_enabled:
        try:
            s5_rc, s5_messages = probe_socks5_guard(
                session.state_dir, session.socks5_port
            )
        except (OSError, ValueError) as exc:
            session.report("UNKNOWN", f"SOCKS5h probe failed: {exc}")
            s5_rc, s5_messages = 2, []
        for msg in s5_messages:
            kind, sep, body = msg.partition(": ")
            if sep and kind in ("PASS", "FAIL", "UNKNOWN", "WARN"):
                session.report(kind, body)
            else:
                print(msg, file=sys.stderr)
        if s5_rc == 1:
            session.proxy_failed = 1
            session.socks5_failed = 1
        elif s5_rc != 0:
            session.proxy_unknown = 1
            session.socks5_unknown = 1
