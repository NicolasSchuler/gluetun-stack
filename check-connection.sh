#!/bin/sh

set -eu

CDPATH=
project_dir=$(cd -- "$(dirname -- "$0")" && pwd)
cd "$project_dir"

ip_check_url="${IP_CHECK_URL:-https://api.ipify.org}"
# An IPv6-only service: it has no A record, so it can only be reached over IPv6.
# Set empty to skip the IPv6 egress assertion entirely.
ipv6_check_url="${IPV6_CHECK_URL-https://api6.ipify.org}"
show_ips="${SHOW_IPS:-0}"
geoip_db_path="${GEOIP_DB_PATH:-geoip/dbip-city-lite.mmdb}"
proton_catalog_path="${PROTON_CATALOG_PATH:-state/servers/protonvpn.json}"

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

# Exact membership in the comma-separated SERVER_COUNTRIES value, tolerating the
# spaces a hand-edited .env may carry around each label.
country_is_configured() {
  printf '%s' "$configured_countries" | tr ',' '\n' |
    sed 's/^[[:space:]]*//; s/[[:space:]]*$//' | grep -Fqx "$1"
}

command -v podman >/dev/null 2>&1 || fail "podman is not installed or is not on PATH"
command -v curl >/dev/null 2>&1 || fail "curl is not installed or is not on PATH"
command -v python3 >/dev/null 2>&1 || fail "python3 is not installed or is not on PATH"

[ -r ./vpn-mode.sh ] || fail "./vpn-mode.sh is missing or unreadable"
. ./vpn-mode.sh
[ -r ./stack-compose.sh ] || fail "./stack-compose.sh is missing or unreadable"
. ./stack-compose.sh

rootless=$(podman info --format '{{.Host.Security.Rootless}}' 2>/dev/null) ||
  fail "could not inspect the active Podman connection"
[ "$rootless" = "true" ] || fail "the active Podman connection is rootful"
pass "active Podman connection is rootless"

gluetun_id=$(stack_compose "$project_dir/.env" ps -q gluetun 2>/dev/null)
qbt_id=$(stack_compose "$project_dir/.env" ps -q qbittorrent 2>/dev/null)
trackers_sync_id=$(stack_compose "$project_dir/.env" ps -q trackers-sync 2>/dev/null)
[ -n "$gluetun_id" ] || fail "Gluetun is not running for this Compose project"
[ -n "$qbt_id" ] || fail "qBittorrent is not running for this Compose project"
[ -n "$trackers_sync_id" ] || fail "tracker synchronizer is not running for this Compose project"

container_environment=$(podman inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$gluetun_id" 2>/dev/null) ||
  fail "could not inspect Gluetun's environment"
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
    fail "could not inspect container $container_id"
  [ "$running" = "true" ] || fail "container $container_id is not running"
done
pass "Gluetun, qBittorrent, and tracker synchronizer are running"

health=$(podman inspect --format '{{.State.Health.Status}}' "$gluetun_id" 2>/dev/null) ||
  fail "could not read Gluetun's health status"
[ "$health" = "healthy" ] || fail "Gluetun health is '$health', expected 'healthy'"
pass "Gluetun reports healthy"

published_ports=$(podman port "$gluetun_id" 2>/dev/null) ||
  fail "could not inspect the project's published ports"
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

host_ip=$(curl --disable --noproxy '*' -fsS --connect-timeout 10 --max-time 20 \
  "$ip_check_url" | tr -d '[:space:]')
[ -n "$host_ip" ] ||
  unknown "could not reach $ip_check_url from the Mac; the public-IP comparison was not made"

vpn_ip=$(podman exec "$gluetun_id" wget -qO- -T 20 "$ip_check_url" | tr -d '[:space:]')
[ -n "$vpn_ip" ] ||
  unknown "could not reach $ip_check_url through Gluetun; the public-IP comparison was not made"
[ "$host_ip" != "$vpn_ip" ] ||
  emergency_shutdown "the VPN exit address equals the Mac's public address ($vpn_ip)"
pass "DNS and HTTPS work through Gluetun and the VPN exit differs from the host"

# Proton's WireGuard tunnel carries no IPv6, so the normal case is no IPv6
# default route. Inspect that separately: once a route exists, a failed external
# probe is inconclusive rather than evidence that the route is harmless.
if [ -n "$ipv6_check_url" ]; then
  ipv6_default_route=$(podman exec "$gluetun_id" ip -6 route show default 2>/dev/null) ||
    unknown "could not inspect the namespace's IPv6 routes; IPv6 egress was not checked"
  if [ -z "$ipv6_default_route" ]; then
    pass "the namespace has no IPv6 default route out"
  else
    if ! ipv6_body=$(podman exec "$gluetun_id" \
      wget -qO- -T 15 "$ipv6_check_url" 2>/dev/null); then
      unknown "could not reach $ipv6_check_url despite an IPv6 default route; IPv6 egress was not checked"
    fi
    ipv6_exit=$(printf '%s' "$ipv6_body" | tr -d '[:space:]')
    case "$ipv6_exit" in
      *:*)
        emergency_shutdown "the namespace reached the IPv6 internet outside the tunnel ($ipv6_exit)"
        ;;
      *)
        # Anything without a colon is not an IPv6 literal, so the service
        # answered with something else — an empty or error body, say. That is
        # not evidence of IPv6 egress, and must not be treated as a verdict.
        unknown "$ipv6_check_url returned an unexpected body; IPv6 egress was not checked"
        ;;
    esac
  fi
else
  printf 'SKIP: IPv6 egress check disabled by an empty IPV6_CHECK_URL\n'
fi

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
  fail "could not query qBittorrent's namespace-local Web API"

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
') || fail "could not read qBittorrent's preferences"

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
  forwarded_port=$(podman exec "$gluetun_id" cat /tmp/gluetun/forwarded_port 2>/dev/null | tr -d '[:space:]') ||
    fail "could not read Gluetun's forwarded-port status"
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
