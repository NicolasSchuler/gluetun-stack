"""Addresses, routes, sockets and firewall rules seen in the namespace."""

from __future__ import annotations

import re
import sys
from typing import TYPE_CHECKING

from gluetun_stack.compose import parse_dns_block_toggle, parse_dns_resolvers
from gluetun_stack.constants import RESERVED_INTERNAL_PORTS, TUNNEL_CLIENT_ADDRESS
from gluetun_stack.text_sanitize import printable
from gluetun_stack.verb_args import expect_args

if TYPE_CHECKING:
    from typing import Any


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


def _has_tunnel_source_drop(output_rules: list[list[str]]) -> bool:
    """True when tunnel-addressed packets are dropped off tun0 before conntrack."""
    source = ["-s", f"{TUNNEL_CLIENT_ADDRESS}/32"]
    off_tunnel = ["!", "-o", "tun0"]
    for rule in output_rules:
        if "ACCEPT" in rule and _is_established_conntrack(rule):
            return False
        if rule in (
            ["-A", "OUTPUT", *source, *off_tunnel, "-j", "DROP"],
            ["-A", "OUTPUT", *off_tunnel, *source, "-j", "DROP"],
        ):
            return True
    return False


def _tunnel_address_problem(addresses: str) -> str | None:
    """Report a tun0 IPv4 address that the tunnel-source DROP does not cover."""
    for line in addresses.splitlines():
        fields = line.split()
        if len(fields) > 3 and fields[1] == "tun0" and fields[2] == "inet":
            address = fields[3].split("/")[0]
            if address != TUNNEL_CLIENT_ADDRESS:
                return (
                    f"tun0 uses {printable(address)} instead of "
                    f"{TUNNEL_CLIENT_ADDRESS}, so the firewall rule that keeps "
                    "tunnel traffic off other interfaces does not cover it"
                )
    return None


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
    # The only other egress Gluetun opens is WireGuard itself: UDP to one address
    # and port, on a named interface.
    if v4_net.prefixlen != 32 or not has_o or neg_o:
        return False
    has_p, neg_p, proto = _rule_flag_value(tokens, "-p")
    has_dp, neg_dp, dport = _rule_flag_value(tokens, "--dport")
    if (
        not has_p
        or neg_p
        or proto != "udp"
        or not has_dp
        or neg_dp
        or not dport
        or ":" in dport
    ):
        return False
    return _is_valid_port_spec(dport, forbidden=(53,))


def _vpn_endpoints(output_rules: list[list[str]]) -> set[tuple[str, str]]:
    """Public addresses and ports the OUTPUT chain opens besides the tunnel."""
    endpoints: set[tuple[str, str]] = set()
    for rule in output_rules:
        has_o, _, _ = _rule_flag_value(rule, "-o")
        _, _, destination = _rule_flag_value(rule, "-d")
        _, _, port = _rule_flag_value(rule, "--dport")
        if "ACCEPT" in rule and has_o and destination and port:
            endpoints.add((destination, port))
    return endpoints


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
        return _is_valid_port_spec(dport, forbidden=(53, *RESERVED_INTERNAL_PORTS))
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
    if not ipv6 and not _has_tunnel_source_drop(output_rules):
        return (
            "Gluetun's IPv4 firewall lacks the rule that keeps tunnel traffic off "
            "other interfaces during a reconnect; restart the stack to load it"
        )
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
    # Gluetun removes the old server's rule before it adds the next one, and the
    # tunnel only works if the single remaining rule is the real server.
    if len(_vpn_endpoints(output_rules)) > 1:
        return (
            f"Gluetun's {family} OUTPUT chain opens more than one address besides "
            "the VPN server"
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
    addresses: str = "",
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
    address_problem = _tunnel_address_problem(addresses)
    if address_problem is not None:
        return f"fail {address_problem}"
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


def verb_canonical_ipv4(raw: list[str]) -> int:
    """`canonical-ipv4 ADDRESS`: print it if it is public IPv4."""
    (value,) = expect_args("canonical-ipv4", raw, 1)
    address = canonical_ipv4(value)
    if address is None:
        return 1
    print(address)
    return 0


def verb_canonical_ipv6(raw: list[str]) -> int:
    """`canonical-ipv6 ADDRESS`: print it if it is public IPv6."""
    (value,) = expect_args("canonical-ipv6", raw, 1)
    address = canonical_ipv6(value)
    if address is None:
        return 1
    print(address)
    return 0


def verb_validate_https_url(raw: list[str]) -> int:
    """`validate-https-url URL`: exit 0 for a safe echo endpoint."""
    (url_arg,) = expect_args("validate-https-url", raw, 1)
    return 0 if is_safe_https_echo_url(url_arg) else 1


def verb_ipv6_global_routes(raw: list[str]) -> int:
    """`ipv6-global-routes`: print the global routes on stdin."""
    expect_args("ipv6-global-routes", raw, 0)
    routes = ipv6_global_routes(sys.stdin.read())
    sys.stdout.writelines(f"{line}\n" for line in routes)
    return 0


def verb_control_status(raw: list[str]) -> int:
    """`control-status`: print the HTTP status on stdin; 2 without one."""
    expect_args("control-status", raw, 0)
    # Discard response headers and never echo their values on errors.
    status = re.match(
        r"[ \t]*HTTP/1\.[01] ([1-5][0-9]{2})(?:\s|$)", sys.stdin.read()
    )
    if not status:
        return 2
    print(status[1])
    return 0


def verb_gluetun_settings(raw: list[str]) -> int:
    """`gluetun-settings [OPTIONS]`: check Gluetun's environment."""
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
    expect_args("gluetun-settings", clean, 0)
    fields, violations = gluetun_env_settings(
        sys.stdin.read(),
        proxy_enabled=proxy_opt,
        expected_dns_resolvers=expected_dns_resolvers,
        expected_block_ads=expected_block_ads,
        expected_block_surveillance=expected_block_surveillance,
    )
    print("\n".join(fields + violations))
    return 0


def verb_namespace_snapshot(raw: list[str]) -> int:
    """`namespace-snapshot PORT`: print containment and binding."""
    (port_arg,) = expect_args("namespace-snapshot", raw, 1)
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
        resolv_part, tcp_part, udp_part, v4_rules, v6_arg, addresses
    )
    port_num = int(port_arg)
    binding = (
        "parked"
        if port_num == 0
        else listen_binding(addresses, tcp_part, port_num, udp_part)
    )
    print(f"{containment}\n{binding}")
    return 0


def verb_port_in_use(raw: list[str]) -> int:
    """`port-in-use PORT`: exit 0 when 127.0.0.1:PORT accepts connections."""
    (port_arg,) = expect_args("port-in-use", raw, 1)
    return 0 if port_in_use(int(port_arg)) else 1
