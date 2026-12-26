"""qBittorrent and namespace containment verification phase for `check-connection.sh`.

Verifies qBittorrent's live Web API preferences, saved `.conf` files, atomic
namespace addresses/TCP/UDP sockets/`/etc/resolv.conf`/iptables/ip6tables,
wildcard IPv4 loopback DNS service, WireGuard tun0 MTU, tracker sync count,
and Proton forwarded-port synchronization.
"""

from __future__ import annotations

import errno
import json
import re
import shutil
import subprocess
import sys
import time
from contextlib import suppress
from typing import TYPE_CHECKING

from gluetun_stack.checker_egress import run_tracked_bounded
from gluetun_stack.constants import RESERVED_INTERNAL_PORTS
from gluetun_stack.errors import CommandTimeout
from gluetun_stack.fs_security import read_safe_text
from gluetun_stack.netns import listen_binding, namespace_containment
from gluetun_stack.qbt_policy import (
    MAX_QBT_CONFIG_BYTES,
    PreferencesError,
    evaluate_preferences,
    qbt_config_problems,
    qbt_url_trackers_cache_problem,
)
from gluetun_stack.wireguard import parse_link_mtu

if TYPE_CHECKING:
    from gluetun_stack.checker import CheckerSession

_POS_INT_RE = re.compile(r"^[1-9][0-9]*$")
_RESERVED_PORTS = frozenset(RESERVED_INTERNAL_PORTS)
_NAMESPACE_SNAPSHOT_SCRIPT = (
    "set -e\n"
    "ip -o addr show\n"
    'printf "\\n#SOCKETS\\n"\n'
    'awk "NR == 1 || \\$4 == \\"0A\\"" /proc/net/tcp\n'
    '[ ! -e /proc/net/tcp6 ] || awk "NR == 1 || \\$4 == \\"0A\\"" /proc/net/tcp6\n'
    'printf "\\n#UDP\\n"\n'
    'awk "NR == 1 || \\$4 == \\"07\\"" /proc/net/udp\n'
    '[ ! -e /proc/net/udp6 ] || awk "NR == 1 || \\$4 == \\"07\\"" /proc/net/udp6\n'
    'printf "\\n#RESOLV\\n"\n'
    "cat /etc/resolv.conf\n"
    'printf "\\n#IPTABLES\\n"\n'
    "iptables -S\n"
    "if [ -e /proc/net/if_inet6 ]; then\n"
    '  printf "\\n#IP6TABLES\\n"\n'
    "  ip6tables -S\n"
    "fi\n"
)


def _sleep_seconds(session: CheckerSession, seconds: int) -> None:
    if seconds <= 0:
        return
    sleep_bin = shutil.which("sleep")
    if sleep_bin and sleep_bin not in ("/bin/sleep", "/usr/bin/sleep"):
        with suppress(CommandTimeout, OSError, ValueError):
            run_tracked_bounded(
                session.tracker,
                [sleep_bin, str(seconds)],
                float(seconds + 30),
                4096,
            )
    else:
        time.sleep(seconds)


def _read_qbittorrent_settings(
    session: CheckerSession,
) -> tuple[bool, str, str, int, str, str]:
    rc, raw = session.namespace_wget(
        15, 1048576, ["-T", "10", "http://127.0.0.1:8080/api/v2/app/preferences"]
    )
    if rc != 0:
        return False, "", "", 0, "", ""
    try:
        parsed_json = json.loads(raw.decode("utf-8"))
        fields, violations = evaluate_preferences(
            parsed_json, tracker_mode=session.tracker_mode
        )
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        PreferencesError,
        ValueError,
        RecursionError,
    ):
        return False, "", "", 0, "", ""

    interface = fields[0] if len(fields) > 0 else ""
    listen_port = fields[1] if len(fields) > 1 else ""
    add_trackers_enabled = fields[2] if len(fields) > 2 else ""
    tracker_count = fields[3] if len(fields) > 3 else ""

    if violations:
        for violation in violations:
            print(f"FAIL: {violation}", file=sys.stderr)
        session.fail(
            "qBittorrent's running configuration violates the stack's safety settings"
        )

    if session.tracker_mode == "private":
        session.pass_msg(
            "qBittorrent's running safety settings match private-tracker mode "
            "(DHT/PeX/LSD off, auto-trackers disabled and cleared, "
            "anonymous mode off, encryption allowed)"
        )
    else:
        session.pass_msg(
            "qBittorrent's running safety settings match (encryption required, "
            "no UPnP, no proxy, no announce IP, no autorun, anonymous mode)"
        )

    if interface not in ("tun0", "lo"):
        session.fail(f"qBittorrent interface is '{interface}', expected 'tun0'")

    snapshot_port = 0
    if interface == "tun0":
        if not _POS_INT_RE.fullmatch(listen_port):
            session.fail("qBittorrent listen port is not a positive integer")
        port_int = int(listen_port)
        if port_int in _RESERVED_PORTS:
            session.fail(
                "qBittorrent listen port collides with a reserved control, "
                "Web UI, or internal proxy port"
            )
        if port_int > 65535:
            session.fail("qBittorrent listen port is out of range (1-65535)")
        snapshot_port = port_int
    elif interface == "lo" and listen_port != "0":
        if not _POS_INT_RE.fullmatch(listen_port):
            session.fail("qBittorrent listen port is not a non-negative integer")
        port_int = int(listen_port)
        if port_int in _RESERVED_PORTS:
            session.fail(
                "qBittorrent listen port collides with a reserved control, "
                "Web UI, or internal proxy port"
            )
        if port_int > 65535:
            session.fail("qBittorrent listen port is out of range (1-65535)")
        snapshot_port = port_int

    return (
        True,
        interface,
        listen_port,
        snapshot_port,
        add_trackers_enabled,
        tracker_count,
    )


def _check_saved_qbittorrent_configs(session: CheckerSession) -> None:
    config_root = session.state_dir / "qbittorrent/config"
    for rel in (
        "qbittorrent/config/qBittorrent/config/qBittorrent.conf",
        "qbittorrent/config/qBittorrent/config/qBittorrent_new.conf",
    ):
        target = session.state_dir / rel
        if not target.exists() and not target.is_symlink():
            continue
        if target.is_symlink():
            session.fail(
                f"qBittorrent configuration {rel} must not be a symbolic link"
            )
        allow_empty = rel.endswith("_new.conf")
        check_root = None if allow_empty else config_root
        try:
            config_text = read_safe_text(target, max_bytes=MAX_QBT_CONFIG_BYTES)
        except FileNotFoundError:
            if session.tracker_mode == "private" and check_root is not None:
                cache_prob = qbt_url_trackers_cache_problem(check_root)
                if cache_prob is not None:
                    print(f"FAIL: {cache_prob}", file=sys.stderr)
                    session.fail(
                        f"qBittorrent's saved configuration ({rel}) violates "
                        "the stack's safety settings"
                    )
            continue
        except UnicodeDecodeError as exc:
            print(
                f"FAIL: qBittorrent configuration is not valid UTF-8: {exc}",
                file=sys.stderr,
            )
            session.fail(
                f"qBittorrent's saved configuration ({rel}) violates "
                "the stack's safety settings"
            )
            return
        except OSError as exc:
            if exc.errno not in (errno.ELOOP, errno.ENOTDIR):
                print(
                    f"UNKNOWN: could not read qBittorrent configuration: {exc}",
                    file=sys.stderr,
                )
                session.unknown(
                    f"could not read qBittorrent's saved configuration ({rel})"
                )
            print(f"FAIL: {exc}", file=sys.stderr)
            session.fail(
                f"qBittorrent's saved configuration ({rel}) violates "
                "the stack's safety settings"
            )
            return
        except ValueError as exc:
            print(f"FAIL: {exc}", file=sys.stderr)
            session.fail(
                f"qBittorrent's saved configuration ({rel}) violates "
                "the stack's safety settings"
            )
            return

        if allow_empty and not config_text.strip():
            continue
        problems = qbt_config_problems(config_text, tracker_mode=session.tracker_mode)
        if session.tracker_mode == "private" and check_root is not None:
            cache_prob = qbt_url_trackers_cache_problem(check_root)
            if cache_prob is not None:
                problems.append(cache_prob)
        if problems:
            for prob in problems:
                print(f"FAIL: {prob}", file=sys.stderr)
            session.fail(
                f"qBittorrent's saved configuration ({rel}) violates "
                "the stack's safety settings"
            )


def _observe_namespace_snapshot(
    session: CheckerSession, snapshot_port: int
) -> tuple[str, str]:
    rc, raw = session.engine_bounded(
        10.0,
        1048576,
        ["exec", session.gluetun_id, "sh", "-c", _NAMESPACE_SNAPSHOT_SCRIPT],
        stderr=subprocess.DEVNULL,
    )
    if rc != 0:
        session.unknown(
            "could not inspect the namespace's addresses, socket tables, DNS, "
            "or firewall; containment was not observed"
        )
    snapshot = raw.decode("utf-8", errors="replace")
    addresses, sep1, rest = snapshot.partition("\n#SOCKETS\n")
    if sep1 != "\n#SOCKETS\n":
        session.unknown(
            "could not interpret the namespace's sockets, DNS, or firewall; "
            "containment was not observed"
        )
    tcp_part, sep2, rest = rest.partition("\n#UDP\n")
    if sep2 != "\n#UDP\n":
        session.unknown(
            "could not interpret the namespace's sockets, DNS, or firewall; "
            "containment was not observed"
        )
    udp_part, sep3, rest = rest.partition("\n#RESOLV\n")
    if sep3 != "\n#RESOLV\n":
        session.unknown(
            "could not interpret the namespace's sockets, DNS, or firewall; "
            "containment was not observed"
        )
    resolv_part, sep4, rest = rest.partition("\n#IPTABLES\n")
    if sep4 != "\n#IPTABLES\n":
        session.unknown(
            "could not interpret the namespace's sockets, DNS, or firewall; "
            "containment was not observed"
        )
    v4_rules, v6_sep, v6_rules = rest.partition("\n#IP6TABLES\n")
    v6_arg = v6_rules if v6_sep == "\n#IP6TABLES\n" else None
    try:
        containment = namespace_containment(
            resolv_part, tcp_part, udp_part, v4_rules, v6_arg, addresses
        )
        binding = (
            "parked"
            if snapshot_port == 0
            else listen_binding(addresses, tcp_part, snapshot_port, udp_part)
        )
    except ValueError:
        session.unknown(
            "could not interpret the namespace's sockets, DNS, or firewall; "
            "containment was not observed"
        )
        return "", ""
    return containment, binding


def _check_wireguard_mtu(session: CheckerSession, binding: str) -> None:
    if not session.wireguard_mtu:
        return
    rc, raw = session.engine_bounded(
        10.0,
        4096,
        ["exec", session.gluetun_id, "ip", "-o", "link", "show", "dev", "tun0"],
        stderr=subprocess.DEVNULL,
    )
    if rc != 0:
        if binding == "no-tunnel-interface":
            session.not_ready(
                "tun0 does not exist in Gluetun's namespace, "
                "so WIREGUARD_MTU could not be verified"
            )
        session.unknown("could not inspect tun0 link MTU inside Gluetun's namespace")
    observed = parse_link_mtu(
        raw.decode("utf-8", errors="replace"), interface="tun0"
    )
    if observed is None:
        session.unknown("could not parse tun0 MTU from Gluetun's namespace")
        return
    if str(observed) != session.wireguard_mtu:
        session.fail(
            f"tun0 MTU is {observed}, expected configured WIREGUARD_MTU "
            f"({session.wireguard_mtu})"
        )
    session.pass_msg(f"tun0 MTU matches configured WIREGUARD_MTU ({observed})")


def _probe_wildcard_dns_ipv4(
    session: CheckerSession, containment_state: str
) -> None:
    if containment_state != "probe-ipv4":
        return
    for attempt in range(1, 3):
        rc, _ = session.engine_bounded(
            10.0,
            4096,
            [
                "exec",
                session.gluetun_id,
                "timeout",
                "-k",
                "2",
                "7",
                "sh",
                "-c",
                "busybox nc -z -w 2 127.0.0.1 53 && "
                "busybox nslookup -type=A example.org. 127.0.0.1 >/dev/null",
            ],
            stderr=subprocess.DEVNULL,
        )
        if rc == 0:
            return
        if attempt >= 2:
            session.unknown(
                "could not confirm TCP and UDP service on 127.0.0.1:53 "
                "for wildcard DNS sockets"
            )
        _sleep_seconds(session, session.listen_recheck_seconds)


def check_qbittorrent(session: CheckerSession) -> None:
    """Phase 2: qBittorrent preferences, namespace containment, DNS, MTU, port."""
    interface = ""
    listen_port = ""
    snapshot_port = 0
    add_trackers_enabled = ""
    tracker_count = ""
    if session.stack_profile != "vpn-only" and session.qbt_running:
        (
            ok_prefs,
            interface,
            listen_port,
            snapshot_port,
            add_trackers_enabled,
            tracker_count,
        ) = _read_qbittorrent_settings(session)
        if not ok_prefs:
            interface = ""
            snapshot_port = 0

    containment_state = ""
    binding = ""
    for attempt in range(1, 4):
        containment_state, binding = _observe_namespace_snapshot(
            session, snapshot_port
        )
        if containment_state.startswith("fail "):
            session.fail(containment_state.removeprefix("fail "))
        if binding.startswith("elsewhere "):
            elsewhere_addrs = binding.removeprefix("elsewhere ")
            if interface == "lo":
                if elsewhere_addrs not in (
                    "127.0.0.1",
                    "::1",
                    "127.0.0.1, ::1",
                    "::1, 127.0.0.1",
                ):
                    session.fail(
                        f"qBittorrent's listen port {listen_port} is bound "
                        f"outside lo and tun0 ({elsewhere_addrs})"
                    )
            else:
                session.fail(
                    f"qBittorrent's listen port {listen_port} is bound on "
                    f"{elsewhere_addrs}, not tun0, despite a 'tun0' preference"
                )

        retry = False
        if session.stack_profile == "vpn-only":
            if containment_state.startswith("not-ready ") and attempt < 3:
                retry = True
        elif (
            interface == "tun0"
            and (
                containment_state.startswith("not-ready ")
                or binding in ("not-listening", "no-tunnel-interface")
                or binding.startswith("unassigned ")
            )
            and attempt < 3
        ):
            retry = True
        if not retry:
            break
        _sleep_seconds(session, session.listen_recheck_seconds)

    if session.stack_profile == "vpn-only":
        if containment_state in ("ok", "probe-ipv4"):
            pass
        elif containment_state.startswith("not-ready "):
            session.not_ready(containment_state.removeprefix("not-ready "))
        else:
            session.unknown(
                "the namespace's DNS or firewall containment could not be interpreted"
            )
        _probe_wildcard_dns_ipv4(session, containment_state)
        session.pass_msg(
            "Gluetun's firewall enforces default DROP with non-tunnel DNS "
            "blocked and local DNS-over-TLS active on 127.0.0.1:53"
        )
        _check_wireguard_mtu(session, binding)
        return

    _check_saved_qbittorrent_configs(session)
    if not session.qbt_running:
        if containment_state in ("ok", "probe-ipv4"):
            pass
        elif containment_state.startswith("not-ready "):
            session.not_ready(containment_state.removeprefix("not-ready "))
        else:
            session.unknown(
                "the namespace's DNS or firewall containment could not be interpreted"
            )
        _probe_wildcard_dns_ipv4(session, containment_state)
        session.pass_msg(
            "Gluetun's firewall enforces default DROP with non-tunnel DNS "
            "blocked and local DNS-over-TLS active on 127.0.0.1:53"
        )
        _check_wireguard_mtu(session, binding)
        return
    if not interface:
        session.unknown(
            "could not read qBittorrent's preferences from the "
            "namespace-local Web API"
        )
    if binding.startswith("unassigned "):
        session.fail(
            f"qBittorrent's listen port {listen_port} is bound on "
            f"{binding.removeprefix('unassigned ')}, which does not match "
            "tun0's current address"
        )
    if binding.startswith("ambiguous "):
        session.unknown(
            f"qBittorrent's listen address "
            f"({binding.removeprefix('ambiguous ')}) appears on both tun0 "
            "and another interface; binding ownership could not be verified"
        )

    if containment_state in ("ok", "probe-ipv4"):
        pass
    elif containment_state.startswith("not-ready "):
        if interface == "lo":
            session.not_ready(
                "qBittorrent is parked on lo, the fail-closed binding used "
                "while the tunnel (re)connects"
            )
        session.not_ready(containment_state.removeprefix("not-ready "))
    else:
        session.unknown(
            "the namespace's DNS or firewall containment could not be interpreted"
        )

    if interface == "lo":
        session.not_ready(
            "qBittorrent is parked on lo, the fail-closed binding used "
            "while the tunnel (re)connects"
        )

    if binding.startswith("bound "):
        pass
    elif binding == "no-tunnel-interface":
        session.not_ready(
            "tun0 does not exist in Gluetun's namespace, so qBittorrent "
            "cannot be bound to it"
        )
    elif binding == "not-listening":
        session.not_ready(
            f"nothing in Gluetun's namespace listens on qBittorrent's "
            f"port {listen_port}"
        )
    else:
        session.unknown(
            "the namespace's sockets could not be interpreted; "
            "qBittorrent's binding was not observed"
        )

    _probe_wildcard_dns_ipv4(session, containment_state)
    session.pass_msg(
        "Gluetun's firewall enforces default DROP with non-tunnel DNS "
        "blocked and local DNS-over-TLS active on 127.0.0.1:53"
    )
    session.pass_msg(
        f"qBittorrent's listen port {listen_port} is bound on tun0 "
        f"({binding.removeprefix('bound ')}) in the namespace"
    )
    _check_wireguard_mtu(session, binding)

    if session.tracker_mode == "private":
        session.pass_msg(
            "qBittorrent enforces private-tracker mode (DHT/PeX/LSD off, "
            "automatic public tracker injection disabled and cleared)"
        )
    elif add_trackers_enabled == "true" and _POS_INT_RE.fullmatch(tracker_count):
        session.pass_msg(
            f"qBittorrent has {tracker_count} synchronized automatic trackers"
        )
    else:
        session.report(
            "WARN",
            "qBittorrent has no automatic tracker list yet; "
            "see ./stack-compose.sh logs trackers-sync",
        )

    if session.detected_vpn_mode == "port-forwarding":
        fp_rc, fp_raw = session.engine_bounded(
            10.0,
            64,
            [
                "exec",
                session.gluetun_id,
                "sh",
                "-c",
                "set -e\n"
                "if [ -e /tmp/gluetun/forwarded_port ]; then "
                "cat /tmp/gluetun/forwarded_port; else echo no-file; fi\n",
            ],
            stderr=subprocess.DEVNULL,
        )
        if fp_rc != 0:
            session.unknown("could not read Gluetun's forwarded-port status")
        forwarded_port = "".join(fp_raw.decode("utf-8", errors="replace").split())
        if forwarded_port == "no-file":
            session.not_ready(
                f"Gluetun gave qBittorrent port {listen_port} but wrote no "
                "/tmp/gluetun/forwarded_port file to compare it with; "  # noqa: S108
                "this Gluetun version may have dropped the file"
            )
        if not _POS_INT_RE.fullmatch(forwarded_port):
            session.not_ready("Gluetun has not been assigned a forwarded port yet")
        fp_int = int(forwarded_port)
        if fp_int in _RESERVED_PORTS or fp_int > 65535:
            session.not_ready(
                "Gluetun has not been assigned a valid forwarded port yet"
            )
        if listen_port != forwarded_port:
            session.not_ready(
                f"qBittorrent listens on {listen_port} but Gluetun forwards "
                f"{forwarded_port}; the port-forward hook has not applied it yet"
            )
        session.qbt_fragment = {
            "listen_port": int(listen_port),
            "forwarded_port": fp_int,
        }
        session.pass_msg(
            "qBittorrent is bound to tun0 and synchronized to Proton's "
            "forwarded port"
        )
    else:
        session.qbt_fragment = {
            "listen_port": int(listen_port),
            "forwarded_port": None,
        }
        session.pass_msg(
            "qBittorrent is bound to tun0 with port forwarding disabled"
        )
