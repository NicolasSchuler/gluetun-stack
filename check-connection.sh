#!/bin/sh

set -eu

CDPATH=
project_dir=$(cd -- "$(dirname -- "$0")" && pwd)
cd "$project_dir"

env_file=.env

# Reads one key from .env so an operator default can stick without prefixing
# every invocation. An exported variable still wins for a single run, which is
# the same precedence Compose gives the shell over .env.
[ -r ./env-file.sh ] || {
  printf 'FAIL: ./env-file.sh is missing or unreadable\n' >&2
  exit 1
}
# shellcheck source=env-file.sh
. ./env-file.sh

# The public-IP service for both legs of the leak comparison: exported
# IP_CHECK_URL, then .env, then the built-in default.
if [ "${IP_CHECK_URL+x}" = x ]; then
  ip_check_url=$IP_CHECK_URL
else
  env_status=0
  ip_check_url=$(env_file_value "$env_file" IP_CHECK_URL) || env_status=$?
  case "$env_status" in
    0) ;;
    1) ip_check_url=https://api.ipify.org ;;
    *) printf 'UNKNOWN: could not read IP_CHECK_URL configuration\n' >&2; exit 2 ;;
  esac
fi
[ -n "$ip_check_url" ] || {
  printf 'UNKNOWN: IP_CHECK_URL is explicitly empty\n' >&2
  exit 2
}
# An IPv6-only service: it has no A record, so it can only be reached over IPv6.
# Set empty to skip the IPv6 egress assertion entirely.
ipv6_check_url="${IPV6_CHECK_URL-https://api6.ipify.org}"
show_ips="${SHOW_IPS:-0}"
geoip_db_path="${GEOIP_DB_PATH:-geoip/dbip-city-lite.mmdb}"
proton_catalog_path="${PROTON_CATALOG_PATH:-state/servers/protonvpn.json}"
# How long to wait before re-observing an absent listen socket; see the binding
# assertion below for why only that one fault is re-observed.
listen_recheck_seconds="${LISTEN_RECHECK_SECONDS:-2}"

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

pass() {
  printf 'PASS: %s\n' "$*"
}

# Separates "this stack is misconfigured" from "this check could not be run".
# A Mac with no network path to the IP service says nothing about where the
# container's traffic is going, so it must not read as a verdict, must not stop
# the stack, and must not be reported as a failure of the stack itself.
unknown() {
  printf 'UNKNOWN: %s\n' "$*" >&2
  exit 2
}

# Called only on a positive leak verdict, never on an inconclusive check: a VPN
# exit address equal to the Mac's public address means traffic is leaving
# through the host connection instead of the tunnel, so the stack is torn down
# before the leak continues. `--time 0` skips qBittorrent's 30-minute graceful
# stop, and stopping the containers explicitly keeps the `unless-stopped`
# restart policy from bringing the leak straight back. Exits 3 once everything
# is stopped, or 4 if it could not be.
emergency_shutdown() {
  printf 'LEAK: %s\n' "$*" >&2
  printf 'Stopping every service in this Compose project...\n' >&2
  if ! podman stop --time 0 "$qbt_id" "$trackers_sync_id" "$gluetun_id" >/dev/null 2>&1; then
    printf 'FAIL: could not stop every container; run ./stop-stack.sh --timeout 0 now\n' >&2
    exit 4
  fi
  printf 'STOPPED: qBittorrent, the tracker synchronizer, and Gluetun\n' >&2
  stack_compose "$project_dir/.env" down >/dev/null 2>&1 ||
    printf 'WARN: the containers are stopped but Compose removal did not complete\n' >&2
  exit 3
}

container_env_value() {
  printf '%s\n' "$container_environment" | awk -F= -v key="$1" '
    $1 == key {
      sub(/^[^=]*=/, "")
      value = $0
    }
    END { print value }
  '
}

# Identifies an address in Gluetun's own Proton catalog, printing the country
# and server name on success. Exits 2 when the catalog is readable but does not
# list the address, and 1 when it cannot be read or parsed.
proton_server_for_ip() {
  python3 - "$proton_catalog_path" "$1" <<'PY'
import json
import sys
from pathlib import Path

catalog_path, address = sys.argv[1], sys.argv[2]
try:
    servers = json.loads(Path(catalog_path).read_text())["servers"]
except (OSError, KeyError, TypeError, ValueError):
    raise SystemExit(1)
if not isinstance(servers, list):
    raise SystemExit(1)

for server in servers:
    if not isinstance(server, dict):
        continue
    addresses = server.get("ips")
    if isinstance(addresses, list) and address in addresses:
        print(server.get("country", ""))
        print(server.get("server_name", ""))
        raise SystemExit(0)
raise SystemExit(2)
PY
}

# Public addresses are parsed and normalized before comparison. Python rejects
# ambiguous leading-zero IPv4 forms; string equality is therefore equality of
# addresses, rather than equality of two potentially misleading spellings.
canonical_ipv4() {
  python3 - "$1" <<'PY'
import ipaddress
import sys

try:
    print(ipaddress.IPv4Address(sys.argv[1]))
except ipaddress.AddressValueError:
    raise SystemExit(1)
PY
}

is_ipv6_literal() {
  python3 - "$1" <<'PY'
import ipaddress
import sys

try:
    ipaddress.IPv6Address(sys.argv[1])
except ipaddress.AddressValueError:
    raise SystemExit(1)
PY
}


# Exact membership in the comma-separated SERVER_COUNTRIES value, tolerating the
# spaces a hand-edited .env may carry around each label.
country_is_configured() {
  printf '%s' "$configured_countries" | tr ',' '\n' |
    sed 's/^[[:space:]]*//; s/[[:space:]]*$//' | grep -Fqx "$1"
}

case "$listen_recheck_seconds" in
  ''|*[!0-9]*) fail "LISTEN_RECHECK_SECONDS must be a non-negative integer" ;;
esac

command -v podman >/dev/null 2>&1 || fail "podman is not installed or is not on PATH"
command -v curl >/dev/null 2>&1 || fail "curl is not installed or is not on PATH"
command -v python3 >/dev/null 2>&1 || fail "python3 is not installed or is not on PATH"

[ -r ./vpn-mode.sh ] || fail "./vpn-mode.sh is missing or unreadable"
. ./vpn-mode.sh
[ -r ./stack-compose.sh ] || fail "./stack-compose.sh is missing or unreadable"
. ./stack-compose.sh

rootless=$(podman info --format '{{.Host.Security.Rootless}}' 2>/dev/null) ||
  unknown "could not inspect the active Podman connection"
[ "$rootless" = "true" ] || fail "the active Podman connection is rootful"
pass "active Podman connection is rootless"

gluetun_id=$(stack_compose "$project_dir/.env" ps -q gluetun 2>/dev/null) ||
  unknown "could not list Gluetun for this Compose project"
qbt_id=$(stack_compose "$project_dir/.env" ps -q qbittorrent 2>/dev/null) ||
  unknown "could not list qBittorrent for this Compose project"
trackers_sync_id=$(stack_compose "$project_dir/.env" ps -q trackers-sync 2>/dev/null) ||
  unknown "could not list tracker synchronizer for this Compose project"
[ -n "$gluetun_id" ] || fail "Gluetun is not running for this Compose project"
[ -n "$qbt_id" ] || fail "qBittorrent is not running for this Compose project"
[ -n "$trackers_sync_id" ] || fail "tracker synchronizer is not running for this Compose project"

container_environment=$(podman inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$gluetun_id" 2>/dev/null) ||
  unknown "could not inspect Gluetun's environment"
vpn_port_forwarding=$(container_env_value VPN_PORT_FORWARDING)
port_forward_only=$(container_env_value PORT_FORWARD_ONLY)
secure_core_only=$(container_env_value SECURE_CORE_ONLY)
configured_countries=$(container_env_value SERVER_COUNTRIES)
detected_vpn_mode=$(vpn_mode_from_flags "$vpn_port_forwarding" "$port_forward_only" "$secure_core_only") ||
  fail "Gluetun has an unsupported VPN mode configuration: port-forwarding=$vpn_port_forwarding, port-forward-only=$port_forward_only, secure-core-only=$secure_core_only"
if [ -n "${VPN_MODE:-}" ] && [ "$VPN_MODE" != "$detected_vpn_mode" ]; then
  fail "Gluetun is running in $detected_vpn_mode mode, expected $VPN_MODE"
fi
pass "Gluetun is configured for $detected_vpn_mode mode"

for container_id in "$gluetun_id" "$qbt_id" "$trackers_sync_id"; do
  running=$(podman inspect --format '{{.State.Running}}' "$container_id" 2>/dev/null) ||
    unknown "could not inspect container $container_id"
  [ "$running" = "true" ] || fail "container $container_id is not running"
done
pass "Gluetun, qBittorrent, and tracker synchronizer are running"

health=$(podman inspect --format '{{.State.Health.Status}}' "$gluetun_id" 2>/dev/null) ||
  unknown "could not read Gluetun's health status"
[ "$health" = "healthy" ] || fail "Gluetun health is '$health', expected 'healthy'"
pass "Gluetun reports healthy"

published_ports=$(podman port "$gluetun_id" 2>/dev/null) ||
  unknown "could not inspect the project's published ports"
expected_ports='8080/tcp -> 127.0.0.1:8080'
[ "$published_ports" = "$expected_ports" ] || {
  printf 'FAIL: unexpected published-port set:\n%s\n' "${published_ports:-  (none)}" >&2
  fail "qBittorrent Web UI is not published exclusively on 127.0.0.1:8080"
}
pass "qBittorrent Web UI is host-loopback only"

# qBittorrent grants unauthenticated admin access to any client whose source
# address is loopback, which is what lets Gluetun's port-forward hook and the
# tracker synchronizer reach it from inside the namespace. Podman presents host
# connections with a bridge address instead, so that trust stops at the Mac —
# but that is Podman's behaviour rather than something this stack controls, so
# it is asserted here instead of assumed.
webui_status=$(curl --disable --noproxy '*' -s -o /dev/null -w '%{http_code}' \
  --connect-timeout 10 --max-time 20 \
  "http://127.0.0.1:8080/api/v2/app/version") || webui_status=000
case "$webui_status" in
  403) ;;
  # curl reports 000 when it never got a response, which leaves the question
  # open rather than answering it.
  000) unknown "the Web UI did not answer a probe from the Mac; its authentication was not checked" ;;
  *) fail "an unauthenticated host request to the Web UI returned HTTP $webui_status, expected 403" ;;
esac
pass "the Web UI refuses unauthenticated requests from the host"

# Proton's WireGuard tunnel carries no IPv6, so the normal case is no IPv6 path
# out at all. Inspect that separately: once such a route exists, a failed
# external probe is inconclusive rather than evidence that the route is
# harmless.
#
# Ahead of the IPv4 comparison below on purpose. That comparison reports an
# unmade check and exits 2 the moment either side answers with something that
# is not an IPv4 literal — which is exactly what a dual-stack `IP_CHECK_URL`
# returns once the namespace *has* an IPv6 path out, because busybox wget
# prefers IPv6. Running it first would downgrade a live IPv6 leak to an unmade
# check, and an unmade check tears nothing down.
if [ -n "$ipv6_check_url" ]; then
  ipv6_routes=$(podman exec "$gluetun_id" ip -6 route show 2>/dev/null) ||
    unknown "could not inspect the namespace's IPv6 routes; IPv6 egress was not checked"
  # Every route is examined, not just the default one: a more specific route
  # covering global unicast space carries traffic off the machine with no
  # default entry present, and `show default` prints nothing for it — which
  # reads exactly like the normal passing state while leaving the probe unrun.
  # Link-local and ULA routes are not a path out; a plain Podman container
  # already carries fe80::/64 on eth0, so treating any route as suspicious
  # would probe on every healthy run instead.
  ipv6_global_routes=$(printf '%s\n' "$ipv6_routes" | python3 -c '
import ipaddress
import sys

GLOBAL_UNICAST = ipaddress.IPv6Network("2000::/3")

for line in sys.stdin:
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
        # A destination this parser cannot read is a route it did not read, not
        # a route that is absent. Skipping it produces an empty result, which
        # is indistinguishable from the normal passing state — so it reports an
        # unmade check instead. The route-type keywords that can appear here
        # are enumerated above; anything else is new.
        raise SystemExit(f"unreadable IPv6 route destination: {destination!r}")
    if network.overlaps(GLOBAL_UNICAST):
        sys.stdout.write(line)
') || unknown "could not interpret the namespace's IPv6 routes; IPv6 egress was not checked"
  if [ -z "$ipv6_global_routes" ]; then
    pass "the namespace has no IPv6 route to the global internet"
  else
    printf 'NOTE: the namespace has IPv6 routes covering global unicast space:\n%s\n' \
      "$ipv6_global_routes" >&2
    if ! ipv6_body=$(podman exec "$gluetun_id" \
      wget -qO- -T 15 "$ipv6_check_url" 2>/dev/null); then
      unknown "could not reach $ipv6_check_url despite an IPv6 route to the global internet; IPv6 egress was not checked"
    fi
    ipv6_exit=$(printf '%s' "$ipv6_body" | tr -d '[:space:]')
    if is_ipv6_literal "$ipv6_exit"; then
      emergency_shutdown "the namespace reached the IPv6 internet outside the tunnel ($ipv6_exit)"
    else
      # A body containing ':' is not necessarily an IPv6 address: HTML and
      # error text must remain an unmade check, never a leak verdict.
      unknown "$ipv6_check_url returned an unexpected body; IPv6 egress was not checked"
    fi
  fi
else
  printf 'SKIP: IPv6 egress check disabled by an empty IPV6_CHECK_URL\n'
fi

# The comparison below is only sound while both sides are the same address
# family. The namespace has no IPv6 route, so Gluetun always answers over IPv4;
# `-4` holds the Mac to the same family, which a dual-stack Mac would otherwise
# break by reporting its IPv6 address against the container's IPv4 one — an
# equality that can never match, silently degrading the leak backstop to
# always-pass. `IP_CHECK_URL` is a third party and may gain an AAAA record
# without notice.
# Capture the transfer status before normalization: a pipeline ending in tr
# accepts a partial address even when curl/wget timed out or rejected the body.
host_body=$(curl --disable --noproxy '*' -4 -fsS --connect-timeout 10 --max-time 20 \
  "$ip_check_url") ||
  unknown "could not complete the IPv4 request from the Mac; the public-IP comparison was not made"
host_ip=$(printf '%s' "$host_body" | tr -d '[:space:]')
[ -n "$host_ip" ] ||
  unknown "could not reach $ip_check_url over IPv4 from the Mac; the public-IP comparison was not made"
# Reported without the value: the Mac's public address stays behind SHOW_IPS.
host_ip=$(canonical_ipv4 "$host_ip") ||
  unknown "$ip_check_url did not answer the Mac with an unambiguous IPv4 address; the public-IP comparison was not made"

vpn_body=$(podman exec "$gluetun_id" wget -qO- -T 20 "$ip_check_url") ||
  unknown "could not complete the IPv4 request through Gluetun; the public-IP comparison was not made"
vpn_ip=$(printf '%s' "$vpn_body" | tr -d '[:space:]')
[ -n "$vpn_ip" ] ||
  unknown "could not reach $ip_check_url through Gluetun; the public-IP comparison was not made"
# Busybox wget has no `-4`, so the container side is pinned by inspection
# instead — which is what makes the family match an assertion rather than an
# assumption about what IP_CHECK_URL resolves to.
vpn_ip=$(canonical_ipv4 "$vpn_ip") ||
  unknown "$ip_check_url answered Gluetun with an ambiguous or non-IPv4 address; the public-IP comparison was not made"
[ "$host_ip" != "$vpn_ip" ] ||
  emergency_shutdown "the VPN exit address equals the Mac's public address ($vpn_ip)"
pass "DNS and HTTPS work through Gluetun and the VPN exit differs from the host"

# A positive identification, where the comparison above can only be negative:
# "the traffic leaves through Proton" rather than "it does not leave through the
# Mac". It is reported and never asserted. The catalog records the addresses
# Gluetun connects *to*, which need not be the address it exits from; a server
# added after Gluetun last wrote the catalog is missing from it; and neither
# case is a leak.
proton_country=''
proton_server_name=''
if [ -r "$proton_catalog_path" ]; then
  catalog_status=0
  catalog_match=$(proton_server_for_ip "$vpn_ip") || catalog_status=$?
  case "$catalog_status" in
    0)
      proton_country=$(printf '%s\n' "$catalog_match" | sed -n 1p)
      proton_server_name=$(printf '%s\n' "$catalog_match" | sed -n 2p)
      pass "the exit address is Proton server ${proton_server_name:-(unnamed)} in ${proton_country:-(no country)}"
      ;;
    2)
      printf 'NOTE: %s does not list the exit address, which is expected when the exit differs from the address Gluetun connects to\n' \
        "$proton_catalog_path"
      ;;
    *)
      printf 'NOTE: %s could not be read, so the exit address was not identified\n' \
        "$proton_catalog_path"
      ;;
  esac
fi

# Only reachable when the catalog identified the server, and only ever a
# warning. In Secure Core the matched server is the entry hop and sits in a
# different country from the exit, so a mismatch there is the normal case.
if [ -n "$proton_country" ] && [ -n "$configured_countries" ]; then
  if country_is_configured "$proton_country"; then
    pass "the exit server's country is one of the configured SERVER_COUNTRIES"
  elif [ "$detected_vpn_mode" = "secure-core" ]; then
    printf 'NOTE: the matched server is in %s, outside SERVER_COUNTRIES — expected in Secure Core, where the match is the entry hop\n' \
      "$proton_country" >&2
  else
    printf 'WARN: the exit server is in %s, which is not in SERVER_COUNTRIES (%s)\n' \
      "$proton_country" "$configured_countries" >&2
  fi
fi

preferences=$(podman exec "$gluetun_id" \
  wget -qO- -T 10 http://127.0.0.1:8080/api/v2/app/preferences) ||
  unknown "could not query qBittorrent's namespace-local Web API"

qbt_preference_fields=$(printf '%s' "$preferences" | python3 -c '
import json, sys

preferences = json.load(sys.stdin)
trackers = preferences.get("add_trackers", "")
print(preferences.get("current_network_interface", ""))
print(preferences.get("listen_port", ""))
print(str(preferences.get("random_port", "")).lower())
print(str(preferences.get("upnp", "")).lower())
print(preferences.get("encryption", ""))
print(str(preferences.get("add_trackers_enabled", "")).lower())
print(len(trackers.splitlines()) if isinstance(trackers, str) else -1)
') || unknown "could not read qBittorrent's preferences"

interface=$(printf '%s\n' "$qbt_preference_fields" | sed -n 1p)
listen_port=$(printf '%s\n' "$qbt_preference_fields" | sed -n 2p)
random_port=$(printf '%s\n' "$qbt_preference_fields" | sed -n 3p)
upnp=$(printf '%s\n' "$qbt_preference_fields" | sed -n 4p)
encryption=$(printf '%s\n' "$qbt_preference_fields" | sed -n 5p)
add_trackers_enabled=$(printf '%s\n' "$qbt_preference_fields" | sed -n 6p)
tracker_count=$(printf '%s\n' "$qbt_preference_fields" | sed -n 7p)

[ "$interface" = "tun0" ] || fail "qBittorrent interface is '$interface', expected 'tun0'"
case "$listen_port" in
  ''|*[!0-9]*|0) fail "qBittorrent listen port is not a positive integer" ;;
esac

# `current_network_interface` is what qBittorrent was *told* to bind, not what
# libtorrent actually bound, and the two come apart exactly when it matters:
# when the named interface is missing as the session starts — tun0 recreated by
# a reconnect, or a restart racing Gluetun. Deleting tun0 and restarting
# qBittorrent on the pinned image leaves the preference reading "tun0" and
# listen_port 6881 with no listening socket at all; libtorrent builds that fall
# back to binding every interface produce the same intact preference over an
# 0.0.0.0 socket. Observing the socket catches both; reading the preference
# catches neither.
#
# The listen socket is a proxy for the whole binding: it is what peers connect
# *to*, and outgoing sockets cannot be pinned anywhere near as cheaply. Gluetun
# ships `ip` but no `ss`, so the socket tables are read straight out of /proc,
# which is per-network-namespace and needs no tooling beyond `cat`.
#
# Both address families of tun0 count as the tunnel: libtorrent binds the
# interface's link-local IPv6 alongside its IPv4, so collecting only `inet`
# would fail a healthy stack on its own fe80:: socket.
observe_listen_binding() {
  namespace_addresses=$(podman exec "$gluetun_id" ip -o addr show 2>/dev/null) ||
    unknown "could not inspect the namespace's addresses; qBittorrent's binding was not observed"
  # Both tables in one exec, and the existence test runs where the answer is:
  # `cat` cannot tell a table that is *absent* (a kernel with IPv6 compiled out
  # has no socket that could disagree with the IPv4 ones) from a read that did
  # not happen — and the second one, taken for the first, hides a `::` wildcard
  # bind behind the same empty result. `set -e` inside keeps a failed IPv4 read
  # from being papered over by a successful IPv6 one.
  namespace_sockets=$(podman exec "$gluetun_id" sh -c '
set -e
cat /proc/net/tcp
[ ! -e /proc/net/tcp6 ] || cat /proc/net/tcp6
' 2>/dev/null) ||
    unknown "could not read the namespace's socket tables; qBittorrent's binding was not observed"

  printf '%s\n#SOCKETS\n%s\n' "$namespace_addresses" "$namespace_sockets" |
    python3 -c '
import ipaddress
import sys

port = int(sys.argv[1])
addresses, _, sockets = sys.stdin.read().partition("\n#SOCKETS\n")

tunnel = set()
for line in addresses.splitlines():
    fields = line.split()
    if len(fields) > 3 and fields[1] == "tun0" and fields[2] in ("inet", "inet6"):
        try:
            tunnel.add(ipaddress.ip_address(fields[3].split("/")[0]))
        except ValueError:
            continue

bound = set()
for line in sockets.splitlines():
    fields = line.split()
    # A socket entry starts with "<index>:"; the header line does not. Field 3
    # is the state, and 0A is TCP_LISTEN.
    if len(fields) < 4 or not fields[0].endswith(":") or fields[3] != "0A":
        continue
    local, _, hex_port = fields[1].rpartition(":")
    if int(hex_port, 16) != port:
        continue
    raw = bytes.fromhex(local)
    # The kernel writes each 32-bit word in host byte order, so every four-byte
    # group reads back reversed on the little-endian machines this runs on.
    address = ipaddress.ip_address(
        b"".join(raw[at:at + 4][::-1] for at in range(0, len(raw), 4))
    )
    # A dual-stack wildcard bind appears as ::ffff:0.0.0.0, which has to compare
    # against tun0 as the IPv4 address it really is.
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    bound.add(address)

elsewhere = bound - tunnel
if not tunnel:
    print("no-tunnel-interface")
elif not bound:
    print("not-listening")
else:
    listed = ", ".join(str(a) for a in sorted(elsewhere or bound, key=str))
    print(("elsewhere " if elsewhere else "bound ") + listed)
' "$listen_port" ||
    unknown "could not interpret the namespace's sockets; qBittorrent's binding was not observed"
}

# tun0 is recreated on every Gluetun reconnect and libtorrent re-binds a moment
# later, so an absent listener can be a stack that is one second from healthy.
# It is re-observed before it becomes a verdict: under the stack monitor a
# verdict tears the whole stack down, which is a heavy answer to the *absence*
# of traffic. `elsewhere` is never retried — a socket on the wrong interface is
# already the answer, and it is the one that carries traffic off the tunnel.
binding_attempt=1
while :; do
  # `unknown` inside the substitution exits that subshell rather than this
  # script, so the status is propagated here; the message is already on stderr.
  binding_status=0
  listen_binding=$(observe_listen_binding) || binding_status=$?
  [ "$binding_status" -eq 0 ] || exit "$binding_status"
  case "$listen_binding" in
    not-listening|no-tunnel-interface)
      if [ "$binding_attempt" -ge 3 ]; then
        break
      fi
      ;;
    *) break ;;
  esac
  binding_attempt=$((binding_attempt + 1))
  sleep "$listen_recheck_seconds"
done

case "$listen_binding" in
  'bound '*)
    pass "qBittorrent's listen port $listen_port is bound on tun0 (${listen_binding#bound }) in the namespace"
    ;;
  no-tunnel-interface)
    fail "tun0 does not exist in Gluetun's namespace, so qBittorrent cannot be bound to it"
    ;;
  not-listening)
    fail "nothing in Gluetun's namespace listens on qBittorrent's port $listen_port"
    ;;
  'elsewhere '*)
    fail "qBittorrent's listen port $listen_port is bound on ${listen_binding#elsewhere }, not tun0, despite a 'tun0' preference"
    ;;
  *)
    unknown "the namespace's sockets could not be interpreted; qBittorrent's binding was not observed"
    ;;
esac

[ "$random_port" = "false" ] || fail "qBittorrent random-port selection is enabled"
[ "$upnp" = "false" ] || fail "qBittorrent UPnP/NAT-PMP is enabled"
# 1 is qBittorrent's "require encryption", so unencrypted peer connections are
# neither offered nor accepted.
[ "$encryption" = "1" ] ||
  fail "qBittorrent peer encryption mode is '$encryption', expected '1' (require encryption)"
pass "qBittorrent requires encrypted peer connections"
[ "$add_trackers_enabled" = "true" ] || fail "automatic tracker addition is disabled"
case "$tracker_count" in
  ''|*[!0-9]*|0) fail "qBittorrent's automatic tracker list is empty" ;;
esac
[ "$tracker_count" -le 200 ] || fail "qBittorrent's automatic tracker list is unexpectedly large"
pass "qBittorrent has $tracker_count synchronized automatic trackers"

if [ "$detected_vpn_mode" = "port-forwarding" ]; then
  forwarded_port=$(podman exec "$gluetun_id" cat /tmp/gluetun/forwarded_port 2>/dev/null) ||
    unknown "could not read Gluetun's forwarded-port status"
  forwarded_port=$(printf '%s' "$forwarded_port" | tr -d '[:space:]')
  case "$forwarded_port" in
    ''|*[!0-9]*|0) fail "Gluetun forwarded port is not a positive integer" ;;
  esac
  [ "$listen_port" = "$forwarded_port" ] ||
    fail "qBittorrent listens on $listen_port but Gluetun forwards $forwarded_port"
  pass "qBittorrent is bound to tun0 and synchronized to Proton's forwarded port"
else
  pass "qBittorrent is bound to tun0 with port forwarding disabled"
fi

printf '\nVPN exit IP:       %s\n' "$vpn_ip"
if [ -n "$proton_server_name" ]; then
  printf 'Proton server:     %s (%s)\n' "$proton_server_name" "$proton_country"
fi
if [ ! -r "$geoip_db_path" ]; then
  printf 'Approx. location:  unavailable (no database; run ./update-geoip.sh)\n'
elif vpn_location=$(python3 ./geoip-lookup.py "$geoip_db_path" "$vpn_ip" 2>&1); then
  printf 'Approx. location:  %s (DB-IP Lite)\n' "$vpn_location"
else
  printf 'Approx. location:  unavailable (%s)\n' "$vpn_location"
fi
if [ "$show_ips" = "1" ]; then
  printf 'Host public IP:    %s\n' "$host_ip"
fi
