#!/bin/sh

set -eu

CDPATH=
project_dir=$(cd -- "$(dirname -- "$0")" && pwd)
cd "$project_dir"

env_file=.env

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

pass() {
  printf 'PASS: %s\n' "$*"
}

usage() {
  printf 'Usage: %s [--interactive]\n' "${0##*/}"
}

# The two spellings cannot be probed by falling back on failure: GNU `stat -f`
# means "filesystem status" and *succeeds* with unrelated output, so a
# `stat -f … || stat -c …` chain never reaches the second form and returns
# something that is not a mode at all. The platform is what decides.
file_mode() {
  case "$(uname -s)" in
    Darwin|*BSD) stat -f '%Lp' "$1" 2>/dev/null ;;
    *) stat -c '%a' "$1" 2>/dev/null ;;
  esac
}

require_config_line() {
  grep -Fqx "$1" "$qbt_config" ||
    fail "required qBittorrent setting is missing: $1"
}

# Reads what Compose would actually use right now, which is .env layered over
# the defaults in compose.yaml. Resolving instead of re-deriving keeps a single
# definition of those defaults and lets an existing .env survive this run.
resolve_compose_settings() {
  compose_json=$(stack_compose "$project_dir/$env_file" config --format json) ||
    fail "podman compose config failed; check compose.yaml and $env_file"
  compose_settings=$(printf '%s' "$compose_json" | python3 -c '
import json, sys

services = json.load(sys.stdin)["services"]
environment = services["gluetun"]["environment"]
for key in (
    "VPN_PORT_FORWARDING",
    "PORT_FORWARD_ONLY",
    "SECURE_CORE_ONLY",
    "SERVER_COUNTRIES",
):
    print(environment.get(key, ""))
downloads = [volume["source"] for volume in services["qbittorrent"]["volumes"]
             if volume.get("type") == "bind" and volume.get("target") == "/downloads"]
if len(downloads) != 1 or "\n" in downloads[0]:
    raise SystemExit("expected one line-oriented downloads bind mount")
print(downloads[0])
') || fail "could not read Gluetun settings from the resolved Compose configuration"

  effective_vpn_port_forwarding=$(printf '%s\n' "$compose_settings" | sed -n 1p)
  effective_port_forward_only=$(printf '%s\n' "$compose_settings" | sed -n 2p)
  effective_secure_core_only=$(printf '%s\n' "$compose_settings" | sed -n 3p)
  effective_server_countries=$(printf '%s\n' "$compose_settings" | sed -n 4p)
  downloads_path=$(printf '%s\n' "$compose_settings" | sed -n 5p)

  effective_vpn_mode=$(vpn_mode_from_flags \
    "$effective_vpn_port_forwarding" \
    "$effective_port_forward_only" \
    "$effective_secure_core_only") ||
    fail "compose.yaml and $env_file resolve to an unsupported VPN mode: port-forwarding=$effective_vpn_port_forwarding, port-forward-only=$effective_port_forward_only, secure-core-only=$effective_secure_core_only"
}

select_vpn_mode() {
  requested_mode=${VPN_MODE:-}
  if [ -z "$requested_mode" ] && [ "$interactive" -eq 1 ]; then
    printf '%s\n' \
      'Select Proton VPN mode:' \
      '  1) Port forwarding' \
      '  2) Secure Core' \
      '  3) Port forwarding off'
    printf 'Choice [keep %s]: ' "$effective_vpn_mode"
    IFS= read -r requested_mode || fail "could not read VPN mode selection"
  fi

  case "$requested_mode" in
    '') vpn_mode=$effective_vpn_mode ;;
    1) vpn_mode=port-forwarding ;;
    2) vpn_mode=secure-core ;;
    3) vpn_mode=port-forwarding-off ;;
    *) vpn_mode=$requested_mode ;;
  esac

  vpn_flags_from_mode "$vpn_mode" ||
    fail "VPN_MODE must be one of: $VPN_MODE_NAMES"

  [ "$vpn_mode" = "$effective_vpn_mode" ] || settings_changed=1
  pass "selected VPN mode: $vpn_mode"
}

# The country list compose.yaml falls back to, resolved with .env deliberately
# left out so the picker can still offer it after a different selection has been
# recorded there. Only the interactive path needs it, so nothing else pays for
# the extra Compose call.
default_server_countries() {
  default_json=$(SERVER_COUNTRIES='' VPN_PORT_FORWARDING='' PORT_FORWARD_ONLY='' \
    SECURE_CORE_ONLY='' DOWNLOADS_PATH="$downloads_path" \
    stack_compose /dev/null config --format json) || return 1
  printf '%s' "$default_json" | python3 -c '
import json, sys

environment = json.load(sys.stdin)["services"]["gluetun"]["environment"]
print(environment.get("SERVER_COUNTRIES", ""))
'
}

select_server_countries() {
  server_countries=$effective_server_countries

  if [ "$interactive" -eq 1 ]; then
    country_selector=./select-countries.py
    [ -r "$country_selector" ] || fail "$country_selector is missing or unreadable"
    recommended_countries=$(default_server_countries) || recommended_countries=""
    country_selection_file=$(mktemp "${TMPDIR:-/tmp}/gluetun-country-selection.XXXXXX")
    trap 'rm -f "$country_selection_file"' EXIT
    trap 'rm -f "$country_selection_file"; exit 130' HUP INT TERM

    selector_status=0
    python3 "$country_selector" \
      --mode "$vpn_mode" \
      --selected "$server_countries" \
      --recommended "$recommended_countries" \
      --catalog state/servers/protonvpn.json \
      --output "$country_selection_file" || selector_status=$?
    case "$selector_status" in
      0) ;;
      130) fail "country selection was cancelled" ;;
      *) fail "country selection failed" ;;
    esac

    server_countries=$(cat "$country_selection_file")
    rm -f "$country_selection_file"
    trap - EXIT HUP INT TERM
  fi

  [ -n "$server_countries" ] || fail "no VPN countries are selected"
  [ "$server_countries" = "$effective_server_countries" ] || settings_changed=1
  validate_server_countries
  pass "selected VPN countries: $server_countries"
}

# Keep the persisted dotenv value line-oriented and inert regardless of whether
# it came from the Gluetun catalog, .env, or a shell override. This repeats the
# picker's narrow country-label grammar at the final write/use boundary.
validate_server_countries() {
  python3 - "$server_countries" <<'PY' ||
import re
import sys

country_name = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .()'&-]{0,79}\Z")
countries = sys.argv[1].split(",")
raise SystemExit(0 if countries and all(country_name.fullmatch(c) for c in countries) else 1)
PY
    fail "SERVER_COUNTRIES contains an unsafe or unsupported country label"
}

# Compose reads .env, so recording the selection there makes later Compose
# rendering reproduce this run instead of quietly falling back to the defaults
# in compose.yaml.
persist_settings() {
  python3 - "$env_file" "$vpn_mode" "$vpn_port_forwarding" "$port_forward_only" \
    "$secure_core_only" "$server_countries" <<'PY'
import os
import sys
from pathlib import Path

env_path = Path(sys.argv[1])
managed = {
    "VPN_MODE": sys.argv[2],
    "VPN_PORT_FORWARDING": sys.argv[3],
    "PORT_FORWARD_ONLY": sys.argv[4],
    "SECURE_CORE_ONLY": sys.argv[5],
    "SERVER_COUNTRIES": sys.argv[6],
}
banner = [
    "# Written by start-stack.sh. VPN_MODE and SERVER_COUNTRIES are the",
    "# selection; the three Gluetun switches are derived from VPN_MODE.",
]

kept = []
for raw_line in env_path.read_text().splitlines():
    stripped = raw_line.strip()
    name = stripped.split("=", 1)[0].strip() if "=" in stripped else ""
    if name in managed or stripped in banner:
        continue
    kept.append(raw_line)
while kept and not kept[-1].strip():
    kept.pop()

block = banner + [f"{key}={value}" for key, value in managed.items()]
content = "\n".join(kept + [""] + block) + "\n"

# Write through a fresh restricted temp file so .env is replaced atomically and
# is never briefly readable by anyone else.
tmp_path = env_path.with_name(env_path.name + ".tmp")
tmp_path.unlink(missing_ok=True)
descriptor = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(descriptor, "w") as handle:
    handle.write(content)
os.replace(tmp_path, env_path)
PY
  pass "recorded the selection in $env_file"
}

startup_deadline_reached() {
  [ "$(date +%s)" -ge "$startup_deadline" ]
}

# Once Compose is allowed to create containers, every non-successful exit rolls
# the whole project back. That includes incomplete checks: start-stack.sh
# promises a verified stack, not a running stack whose verdict is unknown.
rollback_startup() {
  startup_status=$?
  trap - EXIT HUP INT TERM

  if [ -n "$check_output" ]; then
    rm -f "$check_output"
    check_output=
  fi

  if [ "$startup_transaction_active" -eq 1 ]; then
    [ "$startup_status" -ne 0 ] || startup_status=1
    printf '\nStartup did not complete verification; stopping the stack...\n' >&2
    rollback_status=0
    ./stop-stack.sh --timeout 0 || rollback_status=$?
    case "$rollback_status" in
      0|2) ;;
      *)
        printf 'WARN: verified teardown failed; retrying Compose removal directly\n' >&2
        stack_compose "$project_dir/$env_file" down --timeout 0 --remove-orphans ||
          printf 'FAIL: automatic rollback was incomplete; run ./stop-stack.sh --timeout 0 now\n' >&2
        startup_status=1
        ;;
    esac
  fi

  exit "$startup_status"
}

complete_startup_transaction() {
  startup_transaction_active=0
  if [ -n "$check_output" ]; then
    rm -f "$check_output"
    check_output=
  fi
  trap - EXIT HUP INT TERM
}

wait_for_gluetun_health() {
  printf 'Waiting for Gluetun to report healthy...\n'
  while :; do
    health=$(podman inspect --format '{{.State.Health.Status}}' "$gluetun_id" 2>/dev/null) ||
      health=""
    [ -n "$health" ] || health=unknown
    if [ "$health" = "healthy" ]; then
      break
    fi
    if startup_deadline_reached; then
      fail "Gluetun did not report healthy within ${startup_timeout_seconds}s (last status: $health)"
    fi
    sleep 2
  done
  pass "Gluetun reports healthy"
}

configure_unforwarded_qbittorrent() {
  printf 'Waiting for qBittorrent to apply the non-forwarded VPN binding...\n'
  while ! podman exec "$gluetun_id" wget -qO- -T 10 \
    --post-data "json={\"listen_port\":${torrent_port},\"current_network_interface\":\"tun0\",\"random_port\":false,\"upnp\":false}" \
    http://127.0.0.1:8080/api/v2/app/setPreferences >/dev/null 2>&1
  do
    if startup_deadline_reached; then
      fail "qBittorrent did not accept its non-forwarded VPN binding within ${startup_timeout_seconds}s"
    fi
    sleep 2
  done
  pass "qBittorrent is configured on tun0 without port forwarding (listen port $torrent_port)"
}

# PASS here means the monitor has completed its own stable live check, not merely
# that a process created a lock. That closes the gap between startup verification
# and the monitor's first observation, where a restart or route change could
# otherwise become an unverified baseline.
start_stack_monitor() {
  if ! python3 ./monitor-files.py "$monitor_state_dir" prepare; then
    printf 'WARN: the stack monitor did not start; its private state is unsafe or unavailable\n' >&2
    return 0
  fi
  # The helper safely opens the log before exec, including for early failures.
  VPN_MODE="$vpn_mode" nohup python3 ./monitor-files.py "$monitor_state_dir" run </dev/null >/dev/null 2>&1 &

  monitor_wait=0
  while [ "$monitor_wait" -lt 45 ]; do
    if monitor_pid=$(monitor_lock_holder) && [ -f "$monitor_ready_file" ]; then
      pass "stack monitor is watching (pid $monitor_pid, log: $monitor_log_file)"
      return 0
    fi
    monitor_wait=$((monitor_wait + 1))
    sleep 1
  done

  if monitor_pid=$(monitor_lock_holder); then
    printf 'WARN: the stack monitor is running (pid %s) but did not complete initial verification; the stack remains continuously unverified\n' \
      "$monitor_pid" >&2
  else
    printf 'WARN: the stack monitor did not start; the stack is running without continuous monitoring\n' >&2
  fi
  tail -n 5 "$monitor_log_file" 2>/dev/null | sed 's/^/  /' >&2 || :
}

run_connection_check() {
  printf 'Running the live connection check...\n'
  check_output=$(mktemp "${TMPDIR:-/tmp}/gluetun-connection-check.XXXXXX")

  while :; do
    check_status=0
    VPN_MODE="$vpn_mode" ./check-connection.sh >"$check_output" 2>&1 || check_status=$?
    if [ "$check_status" -eq 0 ]; then
      break
    fi
    # A leak verdict is final. Exit 3 stopped every container; exit 4 confirms
    # the leak but could not, so the still-active startup transaction rolls it
    # back through stop-stack.sh rather than claiming the stack is already down.
    case "$check_status" in
      3)
        cat "$check_output" >&2
        fail "the live connection check detected a public-IP leak and stopped the stack"
        ;;
      4)
        cat "$check_output" >&2
        fail "the live connection check detected a public-IP leak but its emergency shutdown was incomplete"
        ;;
    esac
    if startup_deadline_reached; then
      cat "$check_output" >&2
      # Status 2 is the checker reporting that it could not complete, typically
      # because the Mac has no network path to the IP service. An unmade
      # comparison is not evidence of a leak, but startup still rolls the stack
      # back because its contract is a verified stack.
      if [ "$check_status" -eq 2 ]; then
        fail "the live connection check could not be completed within ${startup_timeout_seconds}s"
      fi
      fail "stack did not pass the live connection check within ${startup_timeout_seconds}s"
    fi
    sleep 5
  done
  cat "$check_output"
}

interactive=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --interactive)
      [ "$interactive" -eq 0 ] || fail "--interactive may only be specified once"
      interactive=1
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage >&2
      fail "unknown argument: $1"
      ;;
  esac
  shift
done

if [ "$interactive" -eq 1 ] && [ ! -t 0 ]; then
  fail "--interactive requires an interactive terminal"
fi

command -v podman >/dev/null 2>&1 || fail "podman is not installed or is not on PATH"
command -v python3 >/dev/null 2>&1 || fail "python3 is not installed or is not on PATH"

[ -r ./vpn-mode.sh ] || fail "./vpn-mode.sh is missing or unreadable"
. ./vpn-mode.sh
[ -r ./stack-compose.sh ] || fail "./stack-compose.sh is missing or unreadable"
. ./stack-compose.sh
[ -r ./env-file.sh ] || fail "./env-file.sh is missing or unreadable"
. ./env-file.sh
[ -r ./monitor-lock.sh ] || fail "./monitor-lock.sh is missing or unreadable"
. ./monitor-lock.sh

rootless=$(podman info --format '{{.Host.Security.Rootless}}' 2>/dev/null) ||
  fail "could not inspect the active Podman connection"
[ "$rootless" = "true" ] ||
  fail "the active Podman connection is rootful; select podman-machine-default"
pass "active Podman connection is rootless"

[ -f "$env_file" ] || fail "$env_file is missing; copy .env.example and set DOWNLOADS_PATH"
[ "$(file_mode "$env_file")" = "600" ] || fail "$env_file must have mode 600"

[ -s secrets/wireguard_private_key ] ||
  fail "secrets/wireguard_private_key is missing or empty"
[ "$(file_mode secrets)" = "700" ] || fail "secrets must have mode 700"
[ "$(file_mode secrets/wireguard_private_key)" = "600" ] ||
  fail "secrets/wireguard_private_key must have mode 600"
pass "local secret permissions are restricted"

resolve_compose_settings
[ -n "$downloads_path" ] || fail "the resolved downloads bind mount is empty"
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
require_config_line 'Session\Encryption=1'
require_config_line 'Connection\NAT-PMP=false'
require_config_line 'Connection\UPnP=false'
require_config_line 'WebUI\CSRFProtection=true'
require_config_line 'WebUI\ClickjackingProtection=true'
require_config_line 'WebUI\HostHeaderValidation=true'
require_config_line 'WebUI\LocalHostAuth=false'
# The namespace-local bypass above is deliberate; a subnet whitelist would
# extend the same unauthenticated access to whatever that subnet covers.
require_config_line 'WebUI\AuthSubnetWhitelistEnabled=false'
grep -Eq '^Session\\Interface=(lo|tun0)$' "$qbt_config" ||
  fail "qBittorrent must be bound to lo or tun0 before startup"
pass "qBittorrent privacy and port-sync prerequisites are present"

torrent_port=${QBT_UNFORWARDED_PORT:-6881}
case "$torrent_port" in
  ''|*[!0-9]*|0) fail "QBT_UNFORWARDED_PORT must be an integer from 1 to 65535" ;;
esac
[ "$torrent_port" -le 65535 ] ||
  fail "QBT_UNFORWARDED_PORT must be an integer from 1 to 65535"

startup_timeout_seconds="${STARTUP_TIMEOUT_SECONDS:-180}"
case "$startup_timeout_seconds" in
  ''|*[!0-9]*|0) fail "STARTUP_TIMEOUT_SECONDS must be a positive integer" ;;
esac

settings_changed=0
select_vpn_mode
select_server_countries
[ "$settings_changed" -eq 0 ] || persist_settings

export VPN_PORT_FORWARDING="$vpn_port_forwarding"
export PORT_FORWARD_ONLY="$port_forward_only"
export SECURE_CORE_ONLY="$secure_core_only"
export SERVER_COUNTRIES="$server_countries"
stack_compose "$project_dir/$env_file" config --quiet

if [ "${CHECK_ONLY:-0}" = "1" ]; then
  pass "static preflight completed without starting containers"
  exit 0
fi

geoip_update_script=./update-geoip.sh
[ -x "$geoip_update_script" ] || fail "$geoip_update_script is missing or not executable"
if ! "$geoip_update_script"; then
  printf 'WARN: GeoIP database is unavailable; the stack will start without an approximate location\n' >&2
fi

stop_stack_script=./stop-stack.sh
[ -x "$stop_stack_script" ] || fail "$stop_stack_script is missing or not executable"

# A previous watcher carries the previous mode and must not react to the
# container transitions this startup is about to perform. CHECK_ONLY never
# reaches this point. Keep monitoring intact if the project cannot be listed.
stack_compose "$project_dir/$env_file" ps -aq >/dev/null ||
  fail "could not inspect the project before replacing its monitor"
monitor_stop || fail "could not stop the previous monitor before startup"

startup_transaction_active=1
check_output=
trap rollback_startup EXIT
trap 'exit 130' HUP INT TERM

stack_compose "$project_dir/$env_file" up -d
stack_compose "$project_dir/$env_file" ps

gluetun_id=$(stack_compose "$project_dir/$env_file" ps -q gluetun 2>/dev/null)
[ -n "$gluetun_id" ] || fail "Gluetun did not start"

printf '\nAllowing up to %s seconds for the stack to settle...\n' "$startup_timeout_seconds"
startup_deadline=$(( $(date +%s) + startup_timeout_seconds ))

wait_for_gluetun_health
if [ "$vpn_mode" != "port-forwarding" ]; then
  configure_unforwarded_qbittorrent
fi
run_connection_check

complete_startup_transaction
pass "stack started and passed the live connection check"

# Spawned only after the transaction commits, so a failed or rolled-back
# startup never leaves a watcher behind — the rollback path's stop-stack call
# finds no monitor and moves on. The monitor owns its own log and lock under
# .monitor/. MONITOR_* settings pass through the environment.
if [ "${MONITOR_DISABLE:-0}" != "1" ]; then
  if [ -x ./monitor-stack.sh ]; then
    start_stack_monitor
  else
    printf 'WARN: ./monitor-stack.sh is missing; the stack runs without continuous monitoring\n' >&2
  fi
fi
