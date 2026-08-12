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

rootless=$(podman info --format '{{.Host.Security.Rootless}}' 2>/dev/null) ||
  fail "could not inspect the active Podman connection"
[ "$rootless" = "true" ] || fail "the active Podman connection is rootful"
pass "active Podman connection is rootless"

gluetun_id=$(podman compose ps -q gluetun 2>/dev/null)
qbt_id=$(podman compose ps -q qbittorrent 2>/dev/null)
trackers_sync_id=$(podman compose ps -q trackers-sync 2>/dev/null)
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

published_ports=$(podman port "$gluetun_id" 8080/tcp 2>/dev/null) ||
  fail "could not inspect the qBittorrent Web UI publication"
printf '%s\n' "$published_ports" | grep -Eq '^127\.0\.0\.1:8080$' ||
  fail "qBittorrent Web UI is not published exclusively on 127.0.0.1:8080"
pass "qBittorrent Web UI is host-loopback only"

host_ip=$(curl -fsS --connect-timeout 10 --max-time 20 "$ip_check_url" | tr -d '[:space:]')
[ -n "$host_ip" ] || fail "could not determine the Mac's public IP"

vpn_ip=$(podman exec "$gluetun_id" wget -qO- -T 20 "$ip_check_url" | tr -d '[:space:]')
[ -n "$vpn_ip" ] || fail "could not determine the public IP through Gluetun"
[ "$host_ip" != "$vpn_ip" ] || fail "host and VPN public IPs are identical"
pass "DNS and HTTPS work through Gluetun and the VPN exit differs from the host"

preferences=$(podman exec "$gluetun_id" \
  wget -qO- -T 10 http://127.0.0.1:8080/api/v2/app/preferences) ||
  fail "could not query qBittorrent's namespace-local Web API"

interface=$(printf '%s' "$preferences" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("current_network_interface", ""))')
listen_port=$(printf '%s' "$preferences" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("listen_port", ""))')
random_port=$(printf '%s' "$preferences" | python3 -c 'import json,sys; print(str(json.load(sys.stdin).get("random_port", "")).lower())')
upnp=$(printf '%s' "$preferences" | python3 -c 'import json,sys; print(str(json.load(sys.stdin).get("upnp", "")).lower())')
add_trackers_enabled=$(printf '%s' "$preferences" | python3 -c 'import json,sys; print(str(json.load(sys.stdin).get("add_trackers_enabled", "")).lower())')
tracker_count=$(printf '%s' "$preferences" | python3 -c 'import json,sys; value=json.load(sys.stdin).get("add_trackers", ""); print(len(value.splitlines()) if isinstance(value, str) else -1)')

[ "$interface" = "tun0" ] || fail "qBittorrent interface is '$interface', expected 'tun0'"
case "$listen_port" in
  ''|*[!0-9]*|0) fail "qBittorrent listen port is not a positive integer" ;;
esac
[ "$random_port" = "false" ] || fail "qBittorrent random-port selection is enabled"
[ "$upnp" = "false" ] || fail "qBittorrent UPnP/NAT-PMP is enabled"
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
