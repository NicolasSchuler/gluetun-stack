#!/bin/sh

set -eu

CDPATH=
project_dir=$(cd -- "$(dirname -- "$0")" && pwd)
cd "$project_dir"

env_file=.env
helpers="$project_dir/lib/stack_helpers.py"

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

# The stack is fail-closed or between two states — qBittorrent parked on `lo`
# by the port-forward down command during a reconnect, a forwarded port not yet
# applied, tun0 being recreated, a container restarting. None of that carries
# traffic anywhere it should not go, so it is not a verdict either; the monitor
# gives it a grace window before treating persistence as failure.
not_ready() {
  printf 'NOT READY: %s\n' "$*" >&2
  exit 5
}

helper() {
  python3 "$helpers" "$@"
}

# Called only on a positive leak verdict, never on an inconclusive check: a VPN
# exit address equal to the Mac's public address means traffic is leaving
# through the host connection instead of the tunnel, so the stack is torn down
# before the leak continues. A zero stop timeout skips qBittorrent's 30-minute
# graceful stop, and stopping the containers explicitly keeps Podman's
# `unless-stopped` restart policy from bringing the leak straight back. Exits 3
# once everything is stopped, or 4 if it could not be.
emergency_shutdown() {
  printf 'LEAK: %s\n' "$*" >&2
  printf 'Stopping every service in this Compose project...\n' >&2
  if ! stack_stop_immediately "$qbt_id" "$trackers_sync_id" "$gluetun_id" >/dev/null 2>&1; then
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

# Exact membership in the comma-separated SERVER_COUNTRIES value, tolerating the
# spaces a hand-edited .env may carry around each label.
country_is_configured() {
  printf '%s' "$configured_countries" | tr ',' '\n' |
    sed 's/^[[:space:]]*//; s/[[:space:]]*$//' | grep -Fqx "$1"
}

# Both lookups leave the machine, so both have to be authenticated: over plain
# HTTP anyone on the path could answer each leg with a different address and
# hide a real leak behind a passing comparison.
require_https_url() {
  case "$2" in
    https://?*) ;;
    *) unknown "$1 must be an https:// URL; the public-IP comparison was not made" ;;
  esac
}

# The public-IP service for both legs of the leak comparison: exported
# IP_CHECK_URL, then .env, then the built-in default. An exported variable wins
# for a single run, which is the same precedence Compose gives the shell.
if [ "${IP_CHECK_URL+x}" = x ]; then
  ip_check_url=$IP_CHECK_URL
else
  env_status=0
  ip_check_url=$(helper env-value "$env_file" IP_CHECK_URL) || env_status=$?
  case "$env_status" in
    0) ;;
    1) ip_check_url=https://api.ipify.org ;;
    *) unknown "could not read IP_CHECK_URL configuration" ;;
  esac
fi
[ -n "$ip_check_url" ] || unknown "IP_CHECK_URL is explicitly empty"
require_https_url IP_CHECK_URL "$ip_check_url"
# An IPv6-only service: it has no A record, so it can only be reached over IPv6.
# Set empty to skip the IPv6 egress assertion entirely.
ipv6_check_url="${IPV6_CHECK_URL-https://api6.ipify.org}"
[ -z "$ipv6_check_url" ] || require_https_url IPV6_CHECK_URL "$ipv6_check_url"
show_ips="${SHOW_IPS:-0}"
geoip_db_path="${GEOIP_DB_PATH:-geoip/dbip-city-lite.mmdb}"
proton_catalog_path="${PROTON_CATALOG_PATH:-state/servers/protonvpn.json}"
# How long to wait before re-observing an absent listen socket; see the binding
# assertion below for why only that one fault is re-observed.
listen_recheck_seconds="${LISTEN_RECHECK_SECONDS:-2}"

case "$listen_recheck_seconds" in
  ''|*[!0-9]*) fail "LISTEN_RECHECK_SECONDS must be a non-negative integer" ;;
esac

command -v curl >/dev/null 2>&1 || fail "curl is not installed or is not on PATH"
command -v python3 >/dev/null 2>&1 || fail "python3 is not installed or is not on PATH"

[ -r ./lib/vpn-mode.sh ] || fail "./lib/vpn-mode.sh is missing or unreadable"
# shellcheck source=lib/vpn-mode.sh
. ./lib/vpn-mode.sh
[ -r ./stack-compose.sh ] || fail "./stack-compose.sh is missing or unreadable"
# shellcheck source=stack-compose.sh
. ./stack-compose.sh

stack_runtime_init || unknown 'could not resolve the selected container runtime'
runtime_status=0
stack_runtime_preflight || runtime_status=$?
case "$runtime_status" in
  0) ;;
  1) fail 'the selected container runtime violates the runtime requirements' ;;
  *) unknown 'could not inspect the selected container runtime' ;;
esac

gluetun_id=$(stack_compose "$project_dir/.env" ps -q gluetun 2>/dev/null) ||
  unknown "could not list Gluetun for this Compose project"
qbt_id=$(stack_compose "$project_dir/.env" ps -q qbittorrent 2>/dev/null) ||
  unknown "could not list qBittorrent for this Compose project"
trackers_sync_id=$(stack_compose "$project_dir/.env" ps -q trackers-sync 2>/dev/null) ||
  unknown "could not list tracker synchronizer for this Compose project"
[ -n "$gluetun_id" ] || fail "Gluetun is not running for this Compose project"
[ -n "$qbt_id" ] || fail "qBittorrent is not running for this Compose project"
[ -n "$trackers_sync_id" ] || fail "tracker synchronizer is not running for this Compose project"

# Docker's embedded resolver can forward inherited host DNS outside this
# namespace. The Docker overlay sets an explicit upstream so even direct
# queries to 127.0.0.11 stay subject to Gluetun's routing and firewall.
if [ "$stack_runtime_engine" = docker ]; then
  docker_dns=$(stack_engine inspect --format '{{range .HostConfig.Dns}}{{println .}}{{end}}' "$gluetun_id" 2>/dev/null) ||
    unknown "could not inspect Docker's DNS upstream configuration"
  [ "$docker_dns" = '1.1.1.1' ] ||
    fail "Docker DNS must use only the explicit 1.1.1.1 upstream; recreate the stack with compose.docker.yaml"
  pass "Docker DNS forwarding stays inside Gluetun's network namespace"
fi

container_environment=$(stack_engine inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$gluetun_id" 2>/dev/null) ||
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

# A container that exists but is not running, or a Gluetun that is not healthy
# yet, is a restart in progress. The namespace has no path out without a
# running, connected Gluetun, so neither is a verdict.
for container_id in "$gluetun_id" "$qbt_id" "$trackers_sync_id"; do
  running=$(stack_engine inspect --format '{{.State.Running}}' "$container_id" 2>/dev/null) ||
    unknown "could not inspect container $container_id"
  [ "$running" = "true" ] || not_ready "container $container_id is not running"
done
pass "Gluetun, qBittorrent, and tracker synchronizer are running"

health=$(stack_engine inspect --format '{{.State.Health.Status}}' "$gluetun_id" 2>/dev/null) ||
  unknown "could not read Gluetun's health status"
[ "$health" = "healthy" ] || not_ready "Gluetun health is '$health', expected 'healthy'"
pass "Gluetun reports healthy"

published_ports=$(stack_engine port "$gluetun_id" 2>/dev/null) ||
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

# Every in-namespace request below uses GNU wget (the Gluetun image installs
# it): `-t 1` because its default is twenty tries, which turns one slow answer
# into minutes, and `--max-redirect=0` because an echo service has no reason to
# redirect and a redirect could leave HTTPS.
namespace_wget() {
  stack_engine exec "$gluetun_id" wget -t 1 --max-redirect=0 -qO- "$@"
}

# Proton's WireGuard tunnel carries no IPv6, so the normal case is no IPv6 path
# out at all. Inspect that separately: once such a route exists, a failed
# external probe is inconclusive rather than evidence that the route is
# harmless.
#
# Ahead of the IPv4 comparison below on purpose, so a namespace with an IPv6
# path out is judged on that path first; the IPv4 leg is pinned with `-4` and
# would otherwise say nothing about it.
if [ -n "$ipv6_check_url" ]; then
  ipv6_routes=$(stack_engine exec "$gluetun_id" ip -6 route show 2>/dev/null) ||
    unknown "could not inspect the namespace's IPv6 routes; IPv6 egress was not checked"
  # Every route is examined, not just the default one: a more specific route
  # covering global unicast space carries traffic off the machine with no
  # default entry present. Link-local and ULA routes are not a path out; a
  # plain Podman container already carries fe80::/64 on eth0.
  ipv6_global_routes=$(printf '%s\n' "$ipv6_routes" | helper ipv6-global-routes) ||
    unknown "could not interpret the namespace's IPv6 routes; IPv6 egress was not checked"
  if [ -z "$ipv6_global_routes" ]; then
    pass "the namespace has no IPv6 route to the global internet"
  else
    printf 'NOTE: the namespace has IPv6 routes covering global unicast space:\n%s\n' \
      "$ipv6_global_routes" >&2
    if ! ipv6_body=$(namespace_wget -6 -T 15 "$ipv6_check_url" 2>/dev/null); then
      unknown "could not reach $ipv6_check_url despite an IPv6 route to the global internet; IPv6 egress was not checked"
    fi
    ipv6_exit=$(printf '%s' "$ipv6_body" | tr -d '[:space:]')
    if helper is-ipv6 "$ipv6_exit"; then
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
# family, so both legs are pinned to IPv4: `curl -4` on the Mac and `wget -4` in
# the namespace. A dual-stack Mac would otherwise report its IPv6 address
# against the container's IPv4 one — an equality that can never match,
# silently degrading the leak backstop to always-pass. Both answers are still
# parsed as IPv4 literals, so an echo service that misbehaves reads as an unmade
# check rather than a mismatch.
# Capture the transfer status before normalization: a pipeline ending in tr
# accepts a partial address even when curl/wget timed out or rejected the body.
host_body=$(curl --disable --noproxy '*' -4 -fsS --proto '=https' --proto-redir '=https' \
  --connect-timeout 10 --max-time 20 "$ip_check_url") ||
  unknown "could not complete the IPv4 request from the Mac; the public-IP comparison was not made"
host_ip=$(printf '%s' "$host_body" | tr -d '[:space:]')
[ -n "$host_ip" ] ||
  unknown "could not reach $ip_check_url over IPv4 from the Mac; the public-IP comparison was not made"
# Reported without the value: the Mac's public address stays behind SHOW_IPS.
host_ip=$(helper canonical-ipv4 "$host_ip") ||
  unknown "$ip_check_url did not answer the Mac with an unambiguous IPv4 address; the public-IP comparison was not made"

vpn_body=$(namespace_wget -4 -T 20 "$ip_check_url") ||
  unknown "could not complete the IPv4 request through Gluetun; the public-IP comparison was not made"
vpn_ip=$(printf '%s' "$vpn_body" | tr -d '[:space:]')
[ -n "$vpn_ip" ] ||
  unknown "could not reach $ip_check_url through Gluetun; the public-IP comparison was not made"
vpn_ip=$(helper canonical-ipv4 "$vpn_ip") ||
  unknown "$ip_check_url answered Gluetun with an ambiguous or non-IPv4 address; the public-IP comparison was not made"
[ "$host_ip" != "$vpn_ip" ] ||
  emergency_shutdown "the VPN exit address equals the Mac's public address ($vpn_ip)"
pass "DNS and HTTPS work through Gluetun and the VPN exit differs from the host"

# The Mac's address is only the right baseline while the container VM leaves
# through the Mac's own routing. A VM attached straight to the LAN — Colima's
# bridged network address, for one — bypasses a host VPN, so a leak out of the
# VM would differ from the Mac's address and pass the comparison above. A
# throwaway container on the engine's default network asks the same echo
# service from outside the tunnel, and the stack's exit must differ from that
# too. It reuses the running Gluetun image for its GNU wget, never pulls, and
# gets no capabilities, mounts, or Compose labels. Measured after the host
# comparison so a failure here never costs that verdict.
gluetun_image=$(stack_engine inspect --format '{{.Image}}' "$gluetun_id" 2>/dev/null) ||
  unknown "could not identify Gluetun's image; the container VM's own public address was not compared"
[ -n "$gluetun_image" ] ||
  unknown "Gluetun reported no image; the container VM's own public address was not compared"
engine_body=$(stack_engine run --rm --pull=never --cap-drop ALL \
  --security-opt no-new-privileges --read-only --user 65534:65534 \
  --entrypoint wget "$gluetun_image" \
  -4 -t 1 --max-redirect=0 --no-hsts -T 20 -qO- "$ip_check_url" 2>/dev/null) ||
  unknown "could not complete the IPv4 request from the container VM outside the tunnel; its own public address was not compared"
engine_ip=$(printf '%s' "$engine_body" | tr -d '[:space:]')
# Reported without the value, like the Mac's address.
engine_ip=$(helper canonical-ipv4 "$engine_ip") ||
  unknown "$ip_check_url did not answer the container VM with an unambiguous IPv4 address; its own public address was not compared"
[ "$engine_ip" != "$vpn_ip" ] ||
  emergency_shutdown "the VPN exit address equals the container VM's own public address ($vpn_ip)"
pass "the VPN exit also differs from the container VM's own public address"

# A positive identification, where the comparison above can only be negative:
# "the traffic leaves through Proton" rather than "it does not leave through the
# Mac". It is reported and never asserted. The catalog records the addresses
# Gluetun connects *to*, which need not be the address it exits from; a server
# added after Gluetun last wrote the catalog is missing from it; and neither
# case is a leak. The helper strips control characters, because the catalog is
# written by a container and printed to this terminal.
proton_country=''
proton_server_name=''
if [ -r "$proton_catalog_path" ]; then
  catalog_status=0
  catalog_match=$(helper proton-server "$proton_catalog_path" "$vpn_ip" 2>/dev/null) ||
    catalog_status=$?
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

preferences=$(namespace_wget -T 10 http://127.0.0.1:8080/api/v2/app/preferences) ||
  unknown "could not query qBittorrent's namespace-local Web API"

# The safety settings come from one table in lib/stack_helpers.py, the same one
# startup checks qBittorrent.conf against. A change made in the Web UI applies
# immediately, so the running values are what count; the file only catches it
# at the next start.
qbt_report=$(printf '%s' "$preferences" | helper qbt-preferences) ||
  unknown "could not read qBittorrent's preferences"

interface=$(printf '%s\n' "$qbt_report" | sed -n 1p)
listen_port=$(printf '%s\n' "$qbt_report" | sed -n 2p)
add_trackers_enabled=$(printf '%s\n' "$qbt_report" | sed -n 3p)
tracker_count=$(printf '%s\n' "$qbt_report" | sed -n 4p)
qbt_violations=$(printf '%s\n' "$qbt_report" | sed -n '5,$p')

if [ -n "$qbt_violations" ]; then
  printf '%s\n' "$qbt_violations" | sed 's/^/FAIL: /' >&2
  fail "qBittorrent's running configuration violates the stack's safety settings"
fi
pass "qBittorrent's running safety settings match (encryption required, no UPnP, no autorun, anonymous mode)"

# `lo` is where the port-forward down command parks qBittorrent while Gluetun
# reconnects, and where startup leaves it until the binding is applied: it
# cannot carry peer traffic anywhere, so it is not ready rather than wrong. The
# helper accepts the random_port=true that the parked port 0 implies.
case "$interface" in
  tun0) ;;
  lo) not_ready "qBittorrent is parked on lo, the fail-closed binding used while the tunnel (re)connects" ;;
  *) fail "qBittorrent interface is '$interface', expected 'tun0'" ;;
esac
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
observe_listen_binding() {
  namespace_addresses=$(stack_engine exec "$gluetun_id" ip -o addr show 2>/dev/null) ||
    unknown "could not inspect the namespace's addresses; qBittorrent's binding was not observed"
  # Both tables in one exec, and the existence test runs where the answer is:
  # `cat` cannot tell a table that is *absent* (a kernel with IPv6 compiled out
  # has no socket that could disagree with the IPv4 ones) from a read that did
  # not happen — and the second one, taken for the first, hides a `::` wildcard
  # bind behind the same empty result. `set -e` inside keeps a failed IPv4 read
  # from being papered over by a successful IPv6 one.
  namespace_sockets=$(stack_engine exec "$gluetun_id" sh -c '
set -e
cat /proc/net/tcp
[ ! -e /proc/net/tcp6 ] || cat /proc/net/tcp6
' 2>/dev/null) ||
    unknown "could not read the namespace's socket tables; qBittorrent's binding was not observed"

  printf '%s\n#SOCKETS\n%s\n' "$namespace_addresses" "$namespace_sockets" |
    helper listen-binding "$listen_port" ||
    unknown "could not interpret the namespace's sockets; qBittorrent's binding was not observed"
}

# tun0 is recreated on every Gluetun reconnect and libtorrent re-binds a moment
# later, so an absent listener can be a stack that is one second from healthy.
# It is re-observed before it is reported, and then reported as not ready: the
# absence of a socket is the absence of traffic. `elsewhere` is never retried —
# a socket on the wrong interface is already the answer, and it is the one
# that carries traffic off the tunnel.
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
    not_ready "tun0 does not exist in Gluetun's namespace, so qBittorrent cannot be bound to it"
    ;;
  not-listening)
    not_ready "nothing in Gluetun's namespace listens on qBittorrent's port $listen_port"
    ;;
  'elsewhere '*)
    fail "qBittorrent's listen port $listen_port is bound on ${listen_binding#elsewhere }, not tun0, despite a 'tun0' preference"
    ;;
  *)
    unknown "the namespace's sockets could not be interpreted; qBittorrent's binding was not observed"
    ;;
esac

# The tracker list is availability, not safety: the synchronizer validates and
# bounds what it writes, and an empty list sends nothing anywhere. It is
# reported so a stalled synchronizer is visible, never a verdict.
case "$add_trackers_enabled:$tracker_count" in
  true:[1-9]*) pass "qBittorrent has $tracker_count synchronized automatic trackers" ;;
  *) printf 'WARN: qBittorrent has no automatic tracker list yet; see ./stack-compose.sh logs trackers-sync\n' >&2 ;;
esac

if [ "$detected_vpn_mode" = "port-forwarding" ]; then
  forwarded_port=$(stack_engine exec "$gluetun_id" cat /tmp/gluetun/forwarded_port 2>/dev/null) ||
    unknown "could not read Gluetun's forwarded-port status"
  forwarded_port=$(printf '%s' "$forwarded_port" | tr -d '[:space:]')
  # Between a reconnect and the up command, Gluetun can hold no port yet or a
  # new port qBittorrent has not been told about. Both close inbound
  # reachability rather than open anything, so they are not ready, not wrong.
  case "$forwarded_port" in
    ''|*[!0-9]*|0) not_ready "Gluetun has not been assigned a forwarded port yet" ;;
  esac
  [ "$listen_port" = "$forwarded_port" ] ||
    not_ready "qBittorrent listens on $listen_port but Gluetun forwards $forwarded_port; the port-forward hook has not applied it yet"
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
elif vpn_location=$(python3 ./lib/geoip-lookup.py "$geoip_db_path" "$vpn_ip" 2>&1); then
  printf 'Approx. location:  %s (DB-IP Lite)\n' "$vpn_location"
else
  printf 'Approx. location:  unavailable (%s)\n' "$vpn_location"
fi
if [ "$show_ips" = "1" ]; then
  printf 'Host public IP:    %s\n' "$host_ip"
  printf 'VM public IP:      %s\n' "$engine_ip"
fi
