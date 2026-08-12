#!/bin/sh

set -eu

CDPATH=
project_dir=$(cd -- "$(dirname -- "$0")" && pwd)
cd "$project_dir"

ip_check_url="${IP_CHECK_URL:-https://api.ipify.org}"
show_ips="${SHOW_IPS:-0}"
geoip_db_path="${GEOIP_DB_PATH:-geoip/dbip-city-lite.mmdb}"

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

preferences=$(podman exec "$gluetun_id" \
  wget -qO- -T 10 http://127.0.0.1:8080/api/v2/app/preferences) ||
  fail "could not query qBittorrent's namespace-local Web API"

interface=$(printf '%s' "$preferences" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("current_network_interface", ""))')
listen_port=$(printf '%s' "$preferences" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("listen_port", ""))')
random_port=$(printf '%s' "$preferences" | python3 -c 'import json,sys; print(str(json.load(sys.stdin).get("random_port", "")).lower())')
upnp=$(printf '%s' "$preferences" | python3 -c 'import json,sys; print(str(json.load(sys.stdin).get("upnp", "")).lower())')
encryption=$(printf '%s' "$preferences" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("encryption", ""))')
add_trackers_enabled=$(printf '%s' "$preferences" | python3 -c 'import json,sys; print(str(json.load(sys.stdin).get("add_trackers_enabled", "")).lower())')
tracker_count=$(printf '%s' "$preferences" | python3 -c 'import json,sys; value=json.load(sys.stdin).get("add_trackers", ""); print(len(value.splitlines()) if isinstance(value, str) else -1)')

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
