#!/bin/sh

set -eu

CDPATH=
project_dir=$(cd -- "$(dirname -- "$0")" && pwd)
cd "$project_dir"

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

pass() {
  printf 'PASS: %s\n' "$*"
}

file_mode() {
  stat -f '%Lp' "$1" 2>/dev/null || stat -c '%a' "$1" 2>/dev/null
}

require_config_line() {
  grep -Fqx "$1" "$qbt_config" ||
    fail "required qBittorrent setting is missing: $1"
}

command -v podman >/dev/null 2>&1 || fail "podman is not installed or is not on PATH"
command -v python3 >/dev/null 2>&1 || fail "python3 is not installed or is not on PATH"

rootless=$(podman info --format '{{.Host.Security.Rootless}}' 2>/dev/null) ||
  fail "could not inspect the active Podman connection"
[ "$rootless" = "true" ] ||
  fail "the active Podman connection is rootful; select podman-machine-default"
pass "active Podman connection is rootless"

[ -f .env ] || fail ".env is missing; copy .env.example and set DOWNLOADS_PATH"
[ "$(file_mode .env)" = "600" ] || fail ".env must have mode 600"

[ -s secrets/wireguard_private_key ] ||
  fail "secrets/wireguard_private_key is missing or empty"
[ "$(file_mode secrets)" = "700" ] || fail "secrets must have mode 700"
[ "$(file_mode secrets/wireguard_private_key)" = "600" ] ||
  fail "secrets/wireguard_private_key must have mode 600"
pass "local secret permissions are restricted"

downloads_path=$(python3 - <<'PY'
from pathlib import Path
for raw_line in Path('.env').read_text().splitlines():
    line = raw_line.strip()
    if not line or line.startswith('#') or '=' not in line:
        continue
    key, value = line.split('=', 1)
    if key.strip() == 'DOWNLOADS_PATH':
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        print(value)
        break
PY
)
[ -n "$downloads_path" ] || fail "DOWNLOADS_PATH is missing from .env"
case "$downloads_path" in
  /*) ;;
  *) fail "DOWNLOADS_PATH must be an absolute path" ;;
esac
[ -d "$downloads_path" ] || fail "download directory does not exist: $downloads_path"
[ -w "$downloads_path" ] || fail "download directory is not writable: $downloads_path"

tracker_sync_script=qbittorrent/sync-trackers.sh
[ -r "$tracker_sync_script" ] || fail "$tracker_sync_script is missing or unreadable"
sh -n "$tracker_sync_script" || fail "$tracker_sync_script has invalid shell syntax"
pass "tracker synchronization script passed static validation"

qbt_seed=qbittorrent/defaults/qBittorrent.conf
qbt_config=qbittorrent/config/qBittorrent/config/qBittorrent.conf
if [ ! -f "$qbt_config" ]; then
  mkdir -p "$(dirname "$qbt_config")"
  install -m 600 "$qbt_seed" "$qbt_config"
  pass "installed sanitized qBittorrent seed configuration"
fi
chmod 600 "$qbt_config"

require_config_line 'Session\AnonymousModeEnabled=true'
require_config_line 'Session\LSDEnabled=false'
require_config_line 'Connection\NAT-PMP=false'
require_config_line 'Connection\UPnP=false'
require_config_line 'WebUI\CSRFProtection=true'
require_config_line 'WebUI\ClickjackingProtection=true'
require_config_line 'WebUI\HostHeaderValidation=true'
require_config_line 'WebUI\LocalHostAuth=false'
grep -Eq '^Session\\Interface=(lo|tun0)$' "$qbt_config" ||
  fail "qBittorrent must be bound to lo or tun0 before startup"
pass "qBittorrent privacy and port-sync prerequisites are present"

podman compose config --quiet

if [ "${CHECK_ONLY:-0}" = "1" ]; then
  pass "static preflight completed without starting containers"
  exit 0
fi
podman compose up -d
podman compose ps

printf '\nWait for all services, then run ./check-connection.sh.\n'
