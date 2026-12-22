#!/bin/sh

set -eu

CDPATH=
code_dir=$(cd -- "$(dirname -- "$0")" && pwd)
project_dir=$code_dir

[ -r "$code_dir/stack-compose.sh" ] || {
  printf 'FAIL: %s/stack-compose.sh is missing or unreadable\n' "$code_dir" >&2
  exit 1
}
# shellcheck source=stack-compose.sh
. "$code_dir/stack-compose.sh"
case "${1:-}" in
  -h|--help) ;;
  *)
    stack_require_python || {
      printf 'FAIL: python3 is not installed or is not on PATH\n' >&2
      exit 1
    }
    stack_init_state_dir --create || exit 1
    cd "$state_dir"
    stack_lifecycle_lock "$@" || exit 1
    ;;
esac

env_file=.env
helpers=$(stack_helper_script)
catalog_path=state/servers.json

emit_progress() {
  [ "${GLUETUN_PROGRESS_EVENTS:-0}" = "1" ] || return 0
  helper emit-progress -- "$@" || :
}

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

pass() {
  printf 'PASS: %s\n' "$*"
}

usage() {
  printf 'Usage: %s [--interactive] [--runtime docker --context NAME | --runtime podman [--connection NAME]]\n' \
    "${GLUETUN_STACK_PROG:-${0##*/}}"
  cat <<'EOF'

Start the stack, verify it, and start the monitor. If the checks do not pass in
time, the containers are stopped and removed again.

  --interactive     Choose the VPN mode and exit countries first
  --runtime ...     Container runtime to use; needed only for the first start

Environment
  CHECK_ONLY=1               Check the setup without starting any container
  AUTO_START_VM=1            Start the saved runtime's VM first if it is stopped
  MONITOR_DISABLE=1          Do not start the monitor
  STARTUP_TIMEOUT_SECONDS=N  How long to wait for a verified connection (180)

Exit status: 0 when the stack is verified, anything else when it is not running.
EOF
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

helper() {
  "$stack_python" "$helpers" "$@"
}

# Reads what Compose would actually use right now, which is .env layered over
# the defaults in compose.yaml. Resolving instead of re-deriving keeps a single
# definition of those defaults and lets an existing .env survive this run.
resolve_compose_settings() {
  compose_json=$(stack_compose "$state_dir/$env_file" config --format json) ||
    fail "Compose config failed; check compose.yaml and $env_file"
  printf '%s' "$compose_json" | helper validate-compose-mounts \
    --profile "$stack_profile" --proxy "$stack_proxy_enabled" \
    --watch "$stack_watch_enabled" --trackers-sync "$stack_trackers_sync_enabled" \
    -- "$state_dir" "$stack_assets_dir" ||
    fail "Compose mount verification failed; check compose.yaml and $env_file"
  compose_settings=$(printf '%s' "$compose_json" | helper compose-settings \
    --profile "$stack_profile" --watch "$stack_watch_enabled" --extra-vpn) ||
    fail "could not read Gluetun settings from the resolved Compose configuration"

  {
    IFS= read -r effective_vpn_port_forwarding || effective_vpn_port_forwarding=''
    IFS= read -r effective_port_forward_only || effective_port_forward_only=''
    IFS= read -r effective_secure_core_only || effective_secure_core_only=''
    IFS= read -r effective_server_countries || effective_server_countries=''
    IFS= read -r downloads_path || downloads_path=''
    IFS= read -r watch_path || watch_path=''
    IFS= read -r effective_server_cities || effective_server_cities=''
    IFS= read -r effective_server_hostnames || effective_server_hostnames=''
    IFS= read -r effective_wireguard_mtu || effective_wireguard_mtu=''
  } <<EOF
$compose_settings
EOF

  effective_vpn_mode=$(vpn_mode_from_flags \
    "$effective_vpn_port_forwarding" \
    "$effective_port_forward_only" \
    "$effective_secure_core_only") ||
    fail "compose.yaml and $env_file resolve to an unsupported VPN mode: port-forwarding=$effective_vpn_port_forwarding, port-forward-only=$effective_port_forward_only, secure-core-only=$effective_secure_core_only"
}

select_vpn_mode() {
  requested_mode=${VPN_MODE:-}
  if [ -z "$requested_mode" ] && [ "$interactive" -eq 1 ]; then
    if [ "$stack_profile" = "vpn-only" ]; then
      printf '%s\n' \
        'Select Proton VPN mode (VPN-only profile):' \
        '  2) Secure Core' \
        '  3) Port forwarding off'
    else
      printf '%s\n' \
        'Select Proton VPN mode:' \
        '  1) Port forwarding' \
        '  2) Secure Core' \
        '  3) Port forwarding off'
    fi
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
  if [ "$stack_profile" = "vpn-only" ] && [ "$vpn_mode" = "port-forwarding" ]; then
    fail "VPN_MODE=port-forwarding is unsupported in STACK_PROFILE=vpn-only; use port-forwarding-off or secure-core"
  fi

  [ "$vpn_mode" = "$effective_vpn_mode" ] || settings_changed=1
  pass "selected VPN mode: $vpn_mode"
}

# The country list compose.yaml falls back to, resolved with .env deliberately
# left out so the picker can still offer it after a different selection has been
# recorded there. Only the interactive path needs it, so nothing else pays for
# the extra Compose call.
default_server_countries() {
  default_json=$(SERVER_COUNTRIES='' VPN_PORT_FORWARDING='' PORT_FORWARD_ONLY='' \
    SECURE_CORE_ONLY='' STACK_PROFILE="$stack_profile" \
    VPN_PROXY_ENABLED="$stack_proxy_enabled" \
    DOWNLOADS_PATH="$downloads_path" \
    TORRENT_WATCH_PATH='' \
    stack_compose /dev/null config --format json) || return 1
  printf '%s' "$default_json" | helper compose-countries
}

# What .env (or the compose.yaml default) records, which differs from the
# effective value only when SERVER_COUNTRIES is set in the shell. That is a
# one-run override, so it must never be what a mode change writes back.
recorded_server_countries() {
  if [ -z "${SERVER_COUNTRIES+x}" ]; then
    printf '%s\n' "$effective_server_countries"
    return 0
  fi
  recorded_json=$(unset SERVER_COUNTRIES
    stack_compose "$state_dir/$env_file" config --format json) || return 1
  printf '%s' "$recorded_json" | helper compose-countries
}

select_server_countries() {
  server_countries=$effective_server_countries
  recorded_countries=$(recorded_server_countries) ||
    fail "could not resolve the SERVER_COUNTRIES recorded in $env_file"
  persisted_countries=$recorded_countries

  if [ "$interactive" -eq 1 ]; then
    country_selector="$code_dir/lib/select-countries.py"
    [ -r "$country_selector" ] || fail "$country_selector is missing or unreadable"
    recommended_countries=$(default_server_countries) || recommended_countries=""
    country_selection_file=$(mktemp "${TMPDIR:-/tmp}/gluetun-country-selection.XXXXXX")
    trap 'rm -f "$country_selection_file"' EXIT
    trap 'rm -f "$country_selection_file"; exit 129' HUP
    trap 'rm -f "$country_selection_file"; exit 130' INT
    trap 'rm -f "$country_selection_file"; exit 143' TERM

    selector_status=0
    "$stack_python" "$country_selector" \
      --mode="$vpn_mode" \
      --selected="$server_countries" \
      --recommended="$recommended_countries" \
      --catalog="$catalog_path" \
      --output="$country_selection_file" || selector_status=$?
    case "$selector_status" in
      0) ;;
      130) fail "country selection was cancelled" ;;
      *) fail "country selection failed" ;;
    esac

    server_countries=$(cat "$country_selection_file")
    rm -f "$country_selection_file"
    trap - EXIT HUP INT TERM
    persisted_countries=$server_countries
  fi

  [ -n "$server_countries" ] || fail "no VPN countries are selected"
  [ "$persisted_countries" = "$recorded_countries" ] || settings_changed=1
  validate_server_countries "$server_countries"
  validate_server_countries "$persisted_countries"
  if [ -n "${effective_server_cities:-}" ]; then
    helper validate-cities -- "$effective_server_cities" ||
      fail "SERVER_CITIES contains an unsafe or unsupported city label"
  fi
  if [ -n "${effective_server_hostnames:-}" ]; then
    helper validate-hostnames -- "$effective_server_hostnames" ||
      fail "SERVER_HOSTNAMES contains an unsafe or unsupported hostname"
  fi
  if [ -n "${effective_wireguard_mtu:-}" ]; then
    helper validate-wireguard-mtu -- "$effective_wireguard_mtu" >/dev/null ||
      fail "WIREGUARD_MTU must be an integer between 1280 and 1420"
    pass "configured WireGuard MTU: $effective_wireguard_mtu"
  fi
  check_countries_offered
  check_selection_offered
  pass "selected VPN countries: $server_countries"
  [ -z "${effective_server_cities:-}" ] ||
    pass "selected VPN cities: $effective_server_cities"
  [ -z "${effective_server_hostnames:-}" ] ||
    pass "pinned VPN hostnames: $effective_server_hostnames"
}

check_selection_offered() {
  if [ -z "${effective_server_cities:-}" ] && [ -z "${effective_server_hostnames:-}" ]; then
    return 0
  fi
  sel_status=0
  sel_warn=$(helper servers-for-selection \
    --catalog="$catalog_path" \
    --mode="$vpn_mode" \
    --countries="$server_countries" \
    --cities="${effective_server_cities:-}" \
    --hostnames="${effective_server_hostnames:-}" 2>/dev/null) || sel_status=$?
  case "$sel_status" in
    0)
      [ -z "$sel_warn" ] ||
        printf 'WARN: %s\n' "$sel_warn" >&2
      ;;
    3)
      printf 'NOTE: %s is missing or unusable, so cities/hostnames were not checked against %s mode\n' \
        "$catalog_path" "$vpn_mode"
      ;;
    *)
      fail "no $vpn_mode server matches the selected countries/cities/hostnames"
      ;;
  esac
}

# Keep the persisted dotenv value line-oriented and inert regardless of whether
# it came from the Gluetun catalog, .env, or a shell override. The grammar is
# the one the picker uses, defined once in lib/stack_helpers.py.
validate_server_countries() {
  helper validate-countries -- "$1" ||
    fail "SERVER_COUNTRIES contains an unsafe or unsupported country label"
}

# A mode switch without --interactive keeps the old country list, which may
# offer no server at all in the new mode — Secure Core exits exist in far fewer
# countries than P2P servers. Gluetun would only fail after the full startup
# timeout, so the catalog is consulted first. Before Gluetun has written a
# catalog there is nothing to consult, and the check is skipped.
check_countries_offered() {
  offered_status=0
  unavailable=$(helper countries-for-mode --catalog="$catalog_path" \
    --mode="$vpn_mode" --selected="$server_countries" 2>/dev/null) ||
    offered_status=$?
  case "$offered_status" in
    0)
      [ -z "$unavailable" ] ||
        printf 'WARN: no %s server in %s; Gluetun will use the other selected countries\n' \
          "$vpn_mode" "$unavailable" >&2
      ;;
    3)
      printf 'NOTE: %s is missing or unusable, so the countries were not checked against %s mode\n' \
        "$catalog_path" "$vpn_mode"
      ;;
    *)
      fail "none of the selected countries offers a $vpn_mode server; choose others with ./start-stack.sh --interactive"
      ;;
  esac
}

# Compose reads .env, so recording the selection there makes later Compose
# rendering reproduce this run instead of quietly falling back to the defaults
# in compose.yaml. The file is replaced atomically at mode 600.
persist_settings() {
  helper write-env -- "$env_file" \
    "VPN_MODE=$vpn_mode" \
    "VPN_PORT_FORWARDING=$vpn_port_forwarding" \
    "PORT_FORWARD_ONLY=$port_forward_only" \
    "SECURE_CORE_ONLY=$secure_core_only" \
    "SERVER_COUNTRIES=$persisted_countries" ||
    fail "could not record the selection in $env_file"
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
  trap - EXIT
  trap '' HUP INT TERM

  if [ -n "${check_child_pid:-}" ]; then
    kill "$check_child_pid" 2>/dev/null || :
    wait "$check_child_pid" 2>/dev/null || :
    check_child_pid=
  fi

  if [ -n "$check_output" ]; then
    rm -f "$check_output"
    check_output=
  fi
  [ -z "$startup_report" ] || rm -f "$startup_report"

  if [ "$startup_transaction_active" -eq 1 ]; then
    [ "$startup_status" -ne 0 ] || startup_status=1
    printf '\nStartup did not complete verification; stopping the stack...\n' >&2
    rollback_status=0
    STACK_STOP_REASON='startup rollback' "$code_dir/stop-stack.sh" --timeout 0 || rollback_status=$?
    case "$rollback_status" in
      0|2) ;;
      *)
        printf 'WARN: verified teardown failed; retrying Compose removal directly\n' >&2
        stack_compose_bounded 15 262144 "$state_dir/$env_file" down --timeout 0 --remove-orphans ||
          printf 'FAIL: automatic rollback was incomplete; run ./stop-stack.sh --timeout 0 now\n' >&2
        startup_status=1
        ;;
    esac
    stack_journal start "exit=$startup_status"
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
  emit_progress start gluetun_health "Waiting for Gluetun to report healthy"
  printf 'Waiting for Gluetun to report healthy...\n'
  health_poll=0
  while :; do
    health=$(stack_engine inspect --format '{{.State.Health.Status}}' "$gluetun_id" 2>/dev/null) ||
      health=""
    [ -n "$health" ] || health=unknown
    if [ "$health" = "healthy" ]; then
      break
    fi
    if startup_deadline_reached; then
      printf 'NOTE: Proton WireGuard configurations expire after one year unless you extend them at account.protonvpn.com\n' >&2
      fail "Gluetun did not report healthy within ${startup_timeout_seconds}s (last status: $health)"
    fi
    health_poll=$((health_poll + 1))
    if [ "$health_poll" -le 4 ]; then
      sleep 1
    else
      sleep 2
    fi
  done
  pass "Gluetun reports healthy"
}

wait_for_proxy_health() {
  emit_progress start proxy_health "Waiting for vpn-proxy to report healthy"
  proxy_id=$(stack_compose "$state_dir/$env_file" ps -q vpn-proxy 2>/dev/null)
  [ -n "$proxy_id" ] || fail "vpn-proxy did not start"
  printf 'Waiting for vpn-proxy to report healthy...\n'
  proxy_poll=0
  while :; do
    proxy_health=$(stack_engine inspect --format '{{.State.Health.Status}}' "$proxy_id" 2>/dev/null) ||
      proxy_health=""
    [ -n "$proxy_health" ] || proxy_health=unknown
    if [ "$proxy_health" = "healthy" ]; then
      break
    fi
    if startup_deadline_reached; then
      fail "vpn-proxy did not report healthy within ${startup_timeout_seconds}s (last status: $proxy_health)"
    fi
    proxy_poll=$((proxy_poll + 1))
    if [ "$proxy_poll" -le 4 ]; then
      sleep 1
    else
      sleep 2
    fi
  done
  pass "vpn-proxy reports healthy"
}

configure_unforwarded_qbittorrent() {
  printf 'Waiting for qBittorrent to apply the non-forwarded VPN binding...\n'
  # GNU wget defaults to twenty tries; this loop is the retry.
  while ! stack_engine_bounded 17 4096 exec "$gluetun_id" \
    timeout -k 2 12 wget --no-config --no-proxy --no-hsts --max-redirect=0 -t 1 -qO- -T 10 \
    --post-data "json={\"listen_port\":${torrent_port},\"current_network_interface\":\"tun0\",\"current_interface_address\":\"\",\"random_port\":false,\"upnp\":false}" \
    http://127.0.0.1:8080/api/v2/app/setPreferences >/dev/null 2>&1
  do
    if startup_deadline_reached; then
      fail "qBittorrent did not accept its non-forwarded VPN binding within ${startup_timeout_seconds}s"
    fi
    sleep 2
  done
  pass "qBittorrent is configured on tun0 without port forwarding (listen port $torrent_port)"
}

reconcile_forwarded_qbittorrent() {
  forwarded_port=$(stack_engine_bounded 10 64 exec "$gluetun_id" sh -c '
set -e
[ ! -e /tmp/gluetun/forwarded_port ] || cat /tmp/gluetun/forwarded_port
' 2>/dev/null) || return 1
  forwarded_port=$(printf '%s' "$forwarded_port" | tr -d '[:space:]')
  case "$forwarded_port" in
    ''|*[!0-9]*|0*|8000|8080|8889) return 1 ;;
  esac
  [ "$forwarded_port" -le 65535 ] || return 1

  qbt_prefs=$(stack_engine_bounded 10 1048576 exec "$gluetun_id" \
    timeout -k 2 5 wget --no-config --no-proxy --no-hsts -t 1 --max-redirect=0 \
    -qO- -T 5 http://127.0.0.1:8080/api/v2/app/preferences 2>/dev/null) || return 1
  qbt_report=$(printf '%s' "$qbt_prefs" | helper qbt-preferences --tracker-mode "$stack_tracker_mode" 2>/dev/null) || return 1
  qbt_reconcile_violations=''
  {
    IFS= read -r current_iface || current_iface=''
    IFS= read -r current_port || current_port=''
    IFS= read -r _unused_add || _unused_add=''
    IFS= read -r _unused_count || _unused_count=''
    IFS= read -r qbt_reconcile_violations || qbt_reconcile_violations=''
  } <<EOF
$qbt_report
EOF
  if [ "$current_iface" = "tun0" ] && [ "$current_port" = "$forwarded_port" ] &&
    [ -z "$qbt_reconcile_violations" ]; then
    return 0
  fi
  stack_engine_bounded 10 4096 exec "$gluetun_id" \
    timeout -k 2 5 wget --no-config --no-proxy --no-hsts --max-redirect=0 -t 1 -qO- -T 5 \
    --post-data "json={\"listen_port\":${forwarded_port},\"current_network_interface\":\"tun0\",\"current_interface_address\":\"\",\"random_port\":false,\"upnp\":false}" \
    http://127.0.0.1:8080/api/v2/app/setPreferences >/dev/null 2>&1 || return 1
  pass "reconciled qBittorrent forwarded port ($forwarded_port) on tun0"
}

# PASS here means the monitor has completed its own stable live check, not merely
# that a process created a lock. That closes the gap between startup verification
# and the monitor's first observation, where a restart or route change could
# otherwise become an unverified baseline.
start_stack_monitor() {
  if ! "$stack_python" "$code_dir/lib/monitor-files.py" "$monitor_state_dir" prepare; then
    printf 'WARN: the stack monitor did not start; its private state is unsafe or unavailable\n' >&2
    return 0
  fi
  # The helper safely opens the log before exec, including for early failures.
  VPN_MODE="$vpn_mode" \
    STACK_PROFILE="$stack_profile" \
    VPN_PROXY_ENABLED="$stack_proxy_enabled" \
    VPN_PROXY_PORT="$stack_proxy_port" \
    VPN_SOCKS5_ENABLED="$stack_socks5_enabled" \
    VPN_SOCKS5_PORT="$stack_socks5_port" \
    WIREGUARD_MTU="$stack_wireguard_mtu" \
    TRACKER_MODE="$stack_tracker_mode" \
    nohup "$stack_python" "$code_dir/lib/monitor-files.py" "$monitor_state_dir" run --detach 9>&- </dev/null >/dev/null 2>&1 &
  launched_pid=$!

  lifecycle_released=0
  monitor_wait=0
  while [ "$monitor_wait" -lt 45 ]; do
    if monitor_pid=$(monitor_lock_holder) && [ "$monitor_pid" = "$launched_pid" ]; then
      if [ "$lifecycle_released" -eq 0 ]; then
        exec 9>&-
        unset STACK_LIFECYCLE_PID
        lifecycle_released=1
      fi
      if [ -f "$monitor_ready_file" ]; then
        pass "stack monitor is watching (pid $monitor_pid, log: $monitor_log_file)"
        return 0
      fi
    fi
    if ! kill -0 "$launched_pid" 2>/dev/null; then
      wait "$launched_pid" 2>/dev/null || :
      break
    fi
    case "$(ps -p "$launched_pid" -o state= 2>/dev/null | tr -d '[:space:]')" in
      Z*)
        wait "$launched_pid" 2>/dev/null || :
        break
        ;;
    esac
    monitor_wait=$((monitor_wait + 1))
    sleep 1
  done

  if monitor_pid=$(monitor_lock_holder); then
    printf 'WARN: the stack monitor is running (pid %s) but did not complete initial verification; the stack remains continuously unverified\n' \
      "$monitor_pid" >&2
  else
    if ! stack_read_service_ids 2>/dev/null; then
      printf 'WARN: the stack monitor did not start and container state could not be read\n' >&2
    elif [ -z "$gluetun_id" ] && [ -z "$qbt_id" ] && [ -z "$sync_id" ] && [ -z "${proxy_id:-}" ]; then
      tail -n 5 "$monitor_log_file" 2>/dev/null | sed 's/^/  /' >&2 || :
      fail "the stack monitor exited and the stack is no longer running"
    elif [ -z "$gluetun_id" ] ||
      { [ "$stack_profile" = "full" ] && [ -z "$qbt_id" ]; } ||
      { [ "$stack_trackers_sync_enabled" = "1" ] && [ -z "$sync_id" ]; } ||
      { [ "$stack_proxy_enabled" = "1" ] && [ -z "${proxy_id:-}" ]; }; then
      tail -n 5 "$monitor_log_file" 2>/dev/null | sed 's/^/  /' >&2 || :
      fail "the stack monitor exited leaving an incomplete stack"
    else
      printf 'WARN: the stack monitor did not start; the stack is running without continuous monitoring\n' >&2
    fi
  fi
  tail -n 5 "$monitor_log_file" 2>/dev/null | sed 's/^/  /' >&2 || :
}

# What the monitor would see right now, or nothing if it can't be read.
read_stack_signature() {
  # Word-split the fixed allowlisted service names from stack-topology.
  # shellcheck disable=SC2086
  stack_runtime_helper monitor-observe "$stack_runtime_engine" "$stack_runtime_name" \
    "$stack_runtime_endpoint_value" "$state_dir" $stack_active_services 2>/dev/null |
    sed -n 's/^signature=//p'
}

run_connection_check() {
  emit_progress start verify "Running live connection check"
  printf 'Running the live connection check...\n'
  check_output=$(mktemp "${TMPDIR:-/tmp}/gluetun-connection-check.XXXXXX")
  check_attempt=0
  # The monitor accepts this check instead of repeating it, as long as the stack
  # looks the same before the check, after it, and when the monitor starts.
  if "$stack_python" "$code_dir/lib/monitor-files.py" "$monitor_state_dir" prepare 2>/dev/null; then
    startup_report=$(mktemp "$state_dir/$monitor_state_dir/.checker-report.XXXXXX" 2>/dev/null) ||
      startup_report=
  fi

  while :; do
    signature_before=
    [ -z "$startup_report" ] || signature_before=$(read_stack_signature)
    check_status=0
    VPN_MODE="$vpn_mode" \
      STACK_PROFILE="$stack_profile" \
      VPN_PROXY_ENABLED="$stack_proxy_enabled" \
      VPN_PROXY_PORT="$stack_proxy_port" \
      VPN_SOCKS5_ENABLED="$stack_socks5_enabled" \
      VPN_SOCKS5_PORT="$stack_socks5_port" \
      WIREGUARD_MTU="$stack_wireguard_mtu" \
      TRACKER_MODE="$stack_tracker_mode" \
      STACK_CHECK_TRIGGER=startup \
      STACK_CHECKER_REPORT_FILE="$startup_report" \
      STACK_CHECK_FAIL_FAST=1 \
      "$code_dir/check-connection.sh" >"$check_output" 2>&1 &
    check_child_pid=$!
    wait "$check_child_pid" || check_status=$?
    check_child_pid=
    if [ "$check_status" -eq 0 ]; then
      break
    fi
    # A leak verdict is final. Exit 3 stopped every container; exit 4 confirms
    # the leak but could not, so the still-active startup transaction rolls it
    # back through stop-stack.sh rather than claiming the stack is already down.
    case "$check_status" in
      1)
        cat "$check_output" >&2
        fail "the live connection check detected an unsafe stack configuration"
        ;;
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
      # Status 5 is a stack still parked fail-closed or mid-transition: safe,
      # but not the verified stack startup promises.
      if [ "$check_status" -eq 5 ]; then
        fail "the stack did not become ready within ${startup_timeout_seconds}s"
      fi
      fail "stack did not pass the live connection check within ${startup_timeout_seconds}s"
    fi
    if [ "$check_status" -eq 5 ] && [ "$stack_profile" = "full" ] && [ "$vpn_mode" = "port-forwarding" ]; then
      reconcile_forwarded_qbittorrent || :
    fi
    check_attempt=$((check_attempt + 1))
    if [ "$check_attempt" -le 2 ]; then
      sleep 2
    else
      sleep 5
    fi
  done
  if [ -n "$startup_report" ]; then
    if [ -n "$signature_before" ] && [ "$signature_before" = "$(read_stack_signature)" ]; then
      VPN_MODE="$vpn_mode" \
        STACK_PROFILE="$stack_profile" \
        VPN_PROXY_ENABLED="$stack_proxy_enabled" \
        VPN_PROXY_PORT="$stack_proxy_port" \
        VPN_SOCKS5_ENABLED="$stack_socks5_enabled" \
        VPN_SOCKS5_PORT="$stack_socks5_port" \
        WIREGUARD_MTU="$stack_wireguard_mtu" \
        TRACKER_MODE="$stack_tracker_mode" \
        helper startup-check-save "$state_dir" "$signature_before" "$startup_report" || :
    fi
    rm -f "$startup_report"
    startup_report=
  fi
  cat "$check_output"
}

interactive=0
requested_runtime=''
requested_context=''
requested_connection=''
while [ "$#" -gt 0 ]; do
  case "$1" in
    --interactive)
      [ "$interactive" -eq 0 ] || fail "--interactive may only be specified once"
      interactive=1
      ;;
    --runtime|--context|--connection)
      [ "$#" -ge 2 ] && [ -n "$2" ] || fail "$1 requires a value"
      case "$1" in
        --runtime)
          [ -z "$requested_runtime" ] || fail '--runtime may only be specified once'
          requested_runtime=$2
          ;;
        --context)
          [ -z "$requested_context" ] || fail '--context may only be specified once'
          requested_context=$2
          ;;
        --connection)
          [ -z "$requested_connection" ] || fail '--connection may only be specified once'
          requested_connection=$2
          ;;
      esac
      shift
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

case "${CHECK_ONLY:-0}" in
  0|1) ;;
  *) fail "CHECK_ONLY must be 0 or 1" ;;
esac
case "${MONITOR_DISABLE:-0}" in
  0|1) ;;
  *) fail "MONITOR_DISABLE must be 0 or 1" ;;
esac

stack_require_python || fail "python3 is not installed or is not on PATH"

[ -r "$helpers" ] || fail "$helpers is missing or unreadable"
[ -r "$code_dir/lib/vpn-mode.sh" ] || fail "$code_dir/lib/vpn-mode.sh is missing or unreadable"
# shellcheck source=lib/vpn-mode.sh
. "$code_dir/lib/vpn-mode.sh"
[ -r "$code_dir/lib/monitor-lock.sh" ] || fail "$code_dir/lib/monitor-lock.sh is missing or unreadable"
# shellcheck source=lib/monitor-lock.sh
. "$code_dir/lib/monitor-lock.sh"

[ ! -L "$env_file" ] || fail "$env_file must not be a symbolic link"
if [ -z "${PODMAN_COMPOSE_PROVIDER+x}" ]; then
  dotenv_podman_provider=$(stack_dotenv_default PODMAN_COMPOSE_PROVIDER '') ||
    fail "could not read PODMAN_COMPOSE_PROVIDER from $env_file"
  [ -z "$dotenv_podman_provider" ] || export PODMAN_COMPOSE_PROVIDER="$dotenv_podman_provider"
fi
if [ -z "${AUTO_START_VM+x}" ]; then
  auto_start_vm=$(stack_dotenv_default AUTO_START_VM 0) ||
    fail "could not read AUTO_START_VM from $env_file"
else
  auto_start_vm=$AUTO_START_VM
fi
[ -n "$auto_start_vm" ] || auto_start_vm=0
case "$auto_start_vm" in
  0|1) ;;
  *) fail "AUTO_START_VM must be 0 or 1" ;;
esac
if [ -z "${VM_START_TIMEOUT_SECONDS+x}" ]; then
  vm_start_timeout_seconds=$(stack_dotenv_default VM_START_TIMEOUT_SECONDS 120) ||
    fail "could not read VM_START_TIMEOUT_SECONDS from $env_file"
else
  vm_start_timeout_seconds=$VM_START_TIMEOUT_SECONDS
fi
[ -n "$vm_start_timeout_seconds" ] || vm_start_timeout_seconds=120
case "$vm_start_timeout_seconds" in
  ''|*[!0-9]*|0*) fail "VM_START_TIMEOUT_SECONDS must be a positive integer" ;;
esac

stack_runtime_request_name "$requested_runtime" "$requested_context" "$requested_connection" ||
  fail 'invalid runtime selection'
init_status=0
stack_runtime_init "$requested_runtime" "$stack_request_name" || init_status=$?
if [ "$init_status" -eq 2 ] && [ "${CHECK_ONLY:-0}" = "0" ] && [ "$auto_start_vm" = "1" ]; then
  if stack_runtime_wake_saved_colima "$requested_runtime" "$stack_request_name" "$vm_start_timeout_seconds"; then
    init_status=0
    stack_runtime_init "$requested_runtime" "$stack_request_name" || init_status=$?
  fi
fi
[ "$init_status" -eq 0 ] || fail 'could not select the container runtime'
stack_runtime_check_switch || fail 'runtime switch was not safe; the saved selection was kept'
preflight_status=0
stack_runtime_preflight || preflight_status=$?
if [ "$preflight_status" -eq 2 ] && [ "${CHECK_ONLY:-0}" = "0" ] && [ "$auto_start_vm" = "1" ]; then
  printf 'Container runtime %s (%s) is unavailable; attempting automatic VM wake-up...\n' \
    "$stack_runtime_engine" "$stack_runtime_name"
  stack_runtime_wake_vm "$vm_start_timeout_seconds" ||
    fail 'could not wake the container runtime VM'
  preflight_status=0
  stack_runtime_preflight || preflight_status=$?
fi
[ "$preflight_status" -eq 0 ] || fail 'container runtime preflight failed'
stack_runtime_require_loopback_publication || fail 'could not verify Docker loopback publication support'
stack_compose_ready || fail 'a supported Compose provider is required'
runtime_note=$(stack_runtime_helper runtime-note -- "$stack_runtime_engine" \
  "$stack_runtime_name" "$stack_runtime_endpoint_value" 2>/dev/null) || runtime_note=''
[ -z "$runtime_note" ] || printf 'NOTE: %s\n' "$runtime_note"

[ ! -L "$env_file" ] || fail "$env_file must not be a symbolic link"
[ -f "$env_file" ] || fail "$env_file is missing; copy .env.example and set DOWNLOADS_PATH"
[ "$(file_mode "$env_file")" = "600" ] || fail "$env_file must have mode 600"

stack_resolve_topology "$state_dir/$env_file" ||
  fail "invalid STACK_PROFILE, VPN_PROXY_ENABLED, VPN_PROXY_PORT, VPN_SOCKS5_ENABLED, or VPN_SOCKS5_PORT configuration"

helper stack-dns-config -- "$state_dir/$env_file" >/dev/null ||
  fail "invalid DNS_UPSTREAM_RESOLVERS, DNS_BLOCK_ADS, or DNS_BLOCK_SURVEILLANCE configuration"

[ ! -L secrets ] || fail "secrets must not be a symbolic link"
[ ! -L secrets/wireguard_private_key ] ||
  fail "secrets/wireguard_private_key must not be a symbolic link"
[ -s secrets/wireguard_private_key ] ||
  fail "secrets/wireguard_private_key is missing or empty"
[ "$(file_mode secrets)" = "700" ] || fail "secrets must have mode 700"
[ "$(file_mode secrets/wireguard_private_key)" = "600" ] ||
  fail "secrets/wireguard_private_key must have mode 600"

for optional_secret in secrets/qbt_webui_password secrets/completion_webhook_url; do
  if [ -e "$optional_secret" ] || [ -L "$optional_secret" ]; then
    [ ! -L "$optional_secret" ] ||
      fail "$optional_secret must not be a symbolic link"
    [ "$(file_mode "$optional_secret")" = "600" ] ||
      fail "$optional_secret must have mode 600"
    helper validate-secret-file -- "$optional_secret" ||
      fail "local secret files must be regular, unshared files owned by the current user"
  fi
done

if [ "$stack_proxy_enabled" = "1" ]; then
  proxy_secrets_action=$(helper ensure-proxy-secrets -- "$state_dir") ||
    fail "could not prepare private shared-proxy secret files under secrets/"
  if [ "$proxy_secrets_action" = "created" ]; then
    pass "generated private shared-proxy credentials under secrets/"
  fi
  helper validate-secret-file -- "$env_file" secrets/wireguard_private_key \
    secrets/proxy_client_user secrets/proxy_client_password \
    secrets/proxy_upstream_user secrets/proxy_upstream_password ||
    fail "local secret files must be regular, unshared files owned by the current user"
else
  helper validate-secret-file -- "$env_file" secrets/wireguard_private_key ||
    fail "local secret files must be regular, unshared files owned by the current user"
fi
pass "local secret permissions are restricted"

for overridden in $(helper exported-overrides "$env_file" 2>/dev/null || :); do
  printf 'NOTE: %s comes from your shell and is not saved; other terminals and the app use the value in .env\n' "$overridden"
done

stack_stage_assets || fail "could not stage read-only container assets"
resolve_compose_settings

if [ "$stack_profile" = "full" ]; then
  [ -n "$downloads_path" ] || fail "the resolved downloads bind mount is empty"
  case "$downloads_path" in
    /*) ;;
    *) fail "DOWNLOADS_PATH must be an absolute path" ;;
  esac
  [ -d "$downloads_path" ] || fail "download directory does not exist: $downloads_path"
  [ -w "$downloads_path" ] || fail "download directory is not writable: $downloads_path"
  if [ "$stack_watch_enabled" = "1" ]; then
    [ -n "$watch_path" ] || fail "the resolved watch bind mount is empty"
    case "$watch_path" in
      /*) ;;
      *) fail "TORRENT_WATCH_PATH must be an absolute path" ;;
    esac
    [ -d "$watch_path" ] || fail "watch directory does not exist: $watch_path"
    [ -w "$watch_path" ] || fail "watch directory is not writable: $watch_path"
    helper validate-host-paths --code-dir "$code_dir" --state-dir "$state_dir" \
      --auth-file "$stack_assets_dir/gluetun/control-server-auth.toml" \
      --watch-path "$watch_path" -- "$downloads_path" ||
      fail "check DOWNLOADS_PATH, TORRENT_WATCH_PATH, and gluetun/control-server-auth.toml"
    export TORRENT_WATCH_PATH="$watch_path"
  else
    helper validate-host-paths --code-dir "$code_dir" --state-dir "$state_dir" \
      --auth-file "$stack_assets_dir/gluetun/control-server-auth.toml" -- "$downloads_path" ||
      fail "check DOWNLOADS_PATH and gluetun/control-server-auth.toml"
  fi
  # Keep the validated source even if a later mode change affects interpolation.
  export DOWNLOADS_PATH="$downloads_path"
  [ ! -L state ] || fail "state must not be a symbolic link"
  if [ -d state ]; then
    chmod 700 state || fail "could not restrict permissions on state"
  fi
  pass "downloads are separate from protected paths and the control policy denies access"

  if [ "$stack_trackers_sync_enabled" = "1" ]; then
    tracker_sync_script="$stack_assets_dir/qbittorrent/sync-trackers.sh"
    [ -r "$tracker_sync_script" ] || fail "$tracker_sync_script is missing or unreadable"
    sh -n "$tracker_sync_script" || fail "$tracker_sync_script has invalid shell syntax"
    pass "tracker synchronization script passed static validation"
  else
    pass "tracker synchronization disabled (TRACKER_MODE=private)"
  fi

  qbt_seed="$code_dir/qbittorrent/defaults/qBittorrent.conf"
  qbt_config_root=qbittorrent/config
  qbt_config_rel=qBittorrent/config/qBittorrent.conf

  validate_qbt_config() {
    qbt_problems_file=$(mktemp "${TMPDIR:-/tmp}/gluetun-qbt-config.XXXXXX")
    qbt_status=0
    if [ "${1:-}" = "--backfill-missing" ]; then
      qbt_prepare_out=$(helper qbt-prepare-config --backfill-missing --tracker-mode "$stack_tracker_mode" -- "$qbt_config_root" "$qbt_config_rel" "$qbt_seed" 2>"$qbt_problems_file") || qbt_status=$?
    else
      qbt_prepare_out=$(helper qbt-prepare-config --tracker-mode "$stack_tracker_mode" -- "$qbt_config_root" "$qbt_config_rel" "$qbt_seed" 2>"$qbt_problems_file") || qbt_status=$?
    fi
    qbt_problems=$(cat "$qbt_problems_file")
    rm -f "$qbt_problems_file"
    case "$qbt_prepare_out" in
      installed) pass "installed sanitized qBittorrent seed configuration ($stack_tracker_mode tracker mode)" ;;
      migrated) pass "applied missing hardened qBittorrent defaults to existing profile" ;;
    esac
    if [ "$qbt_status" -ne 0 ]; then
      [ -z "$qbt_problems" ] || printf '%s\n' "$qbt_problems" | sed 's/^/FAIL: /' >&2
      fail "qBittorrent's configuration does not meet the stack's safety settings for TRACKER_MODE=$stack_tracker_mode; if you changed TRACKER_MODE in .env, run 'gluetun-stack config set --tracker-mode $stack_tracker_mode' while stopped"
    fi
  }

  validate_qbt_config
  pass "qBittorrent privacy and port-sync prerequisites are present"

  torrent_port="${QBT_UNFORWARDED_PORT-$(stack_dotenv_default QBT_UNFORWARDED_PORT 6881)}"
  [ -n "$torrent_port" ] || torrent_port=6881
  case "$torrent_port" in
    ''|*[!0-9]*|0*) fail "QBT_UNFORWARDED_PORT must be an integer from 1 to 65535" ;;
    8000|8080|8889) fail "QBT_UNFORWARDED_PORT must not use reserved internal ports (8000, 8080, 8889)" ;;
  esac
  [ "$torrent_port" -le 65535 ] ||
    fail "QBT_UNFORWARDED_PORT must be an integer from 1 to 65535"
  if [ "$stack_proxy_enabled" = "1" ] && [ "$torrent_port" = "$stack_proxy_port" ]; then
    fail "QBT_UNFORWARDED_PORT must not collide with VPN_PROXY_PORT ($stack_proxy_port)"
  fi
  if [ "$stack_proxy_enabled" = "1" ] && [ "$stack_socks5_enabled" = "1" ] && [ "$torrent_port" = "$stack_socks5_port" ]; then
    fail "QBT_UNFORWARDED_PORT must not collide with VPN_SOCKS5_PORT ($stack_socks5_port)"
  fi
else
  helper validate-host-paths --no-downloads --code-dir "$code_dir" --state-dir "$state_dir" \
    --auth-file "$stack_assets_dir/gluetun/control-server-auth.toml" ||
    fail "check gluetun/control-server-auth.toml"
  [ ! -L state ] || fail "state must not be a symbolic link"
  if [ -d state ]; then
    chmod 700 state || fail "could not restrict permissions on state"
  fi
  pass "control policy denies access (VPN-only profile; qBittorrent omitted)"
fi

if [ "$stack_proxy_enabled" = "1" ]; then
  proxy_guard_script="$stack_assets_dir/gluetun/proxy-guard.py"
  [ -r "$proxy_guard_script" ] || fail "$proxy_guard_script is missing or unreadable"
  helper check-python-syntax --code-dir "$stack_assets_dir" -- "$proxy_guard_script" ||
    fail "$proxy_guard_script has invalid Python syntax"
  if [ "$stack_socks5_enabled" = "1" ]; then
    pass "shared VPN proxy guard script passed static validation (HTTP 127.0.0.1:$stack_proxy_port, SOCKS5h 127.0.0.1:$stack_socks5_port)"
  else
    pass "shared VPN proxy guard script passed static validation (127.0.0.1:$stack_proxy_port)"
  fi
fi

startup_timeout_seconds="${STARTUP_TIMEOUT_SECONDS-$(stack_dotenv_default STARTUP_TIMEOUT_SECONDS 180)}"
[ -n "$startup_timeout_seconds" ] || startup_timeout_seconds=180
case "$startup_timeout_seconds" in
  ''|*[!0-9]*|0*) fail "STARTUP_TIMEOUT_SECONDS must be a positive integer" ;;
esac

settings_changed=0
select_vpn_mode
select_server_countries
[ "$settings_changed" -eq 0 ] || persist_settings

export VPN_PORT_FORWARDING="$vpn_port_forwarding"
export PORT_FORWARD_ONLY="$port_forward_only"
export SECURE_CORE_ONLY="$secure_core_only"
export SERVER_COUNTRIES="$server_countries"
if [ "$settings_changed" -ne 0 ]; then
  stack_compose "$state_dir/$env_file" config --quiet
fi

if [ "${CHECK_ONLY:-0}" = "1" ]; then
  pass "static preflight completed without starting containers"
  exit 0
fi

geoip_update_script="$code_dir/update-geoip.sh"
[ -x "$geoip_update_script" ] || fail "$geoip_update_script is missing or not executable"
if ! "$geoip_update_script"; then
  printf 'WARN: GeoIP database is unavailable; the stack will start without an approximate location\n' >&2
fi

stop_stack_script="$code_dir/stop-stack.sh"
[ -x "$stop_stack_script" ] || fail "$stop_stack_script is missing or not executable"

# A previous watcher carries the previous mode and must not react to the
# container transitions this startup is about to perform. CHECK_ONLY never
# reaches this point. Keep monitoring intact if the project cannot be listed.
existing_gluetun=$(stack_compose "$state_dir/$env_file" ps -q --status running gluetun) ||
  fail "could not inspect the project before replacing its monitor"

# A fresh start publishes 127.0.0.1:8080 (in full profile) and optionally
# 127.0.0.1:$stack_proxy_port (when VPN_PROXY_ENABLED=1). If another program
# already answers there, stop-stack.sh could never verify the port was released.
if [ -z "$existing_gluetun" ] && [ "$stack_profile" = "full" ] && helper port-in-use 8080; then
  fail "127.0.0.1:8080 is already in use by another program; stop it before starting the stack"
fi
if [ "$stack_proxy_enabled" = "1" ]; then
  existing_proxy=$(stack_compose "$state_dir/$env_file" ps -q --status running vpn-proxy) ||
    fail "could not inspect vpn-proxy before checking port availability"
  if [ -z "$existing_proxy" ] && helper port-in-use "$stack_proxy_port"; then
    fail "127.0.0.1:$stack_proxy_port is already in use by another program; stop it before starting the stack"
  fi
  if [ "$stack_socks5_enabled" = "1" ] && [ -z "$existing_proxy" ] && helper port-in-use "$stack_socks5_port"; then
    fail "127.0.0.1:$stack_socks5_port is already in use by another program; stop it before starting the stack"
  fi
fi
# Persist before creation so even partial startup and independent teardown
# recover the same target. Keep monitoring intact if saving fails.
# CHECK_ONLY returns before this point.
stack_runtime_save || fail 'could not save the container runtime selection'
monitor_stop || fail "could not stop the previous monitor before startup"

startup_transaction_active=1
check_output=
startup_report=
check_child_pid=
trap rollback_startup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

if [ "$stack_profile" = "full" ]; then
  # Ensure any running qBittorrent is quiescent and validate the persisted config
  # right before `compose up -d` so an unsafe shutdown flush cannot slip through.
  existing_qbt=$(stack_compose "$state_dir/$env_file" ps -q --status running qbittorrent) ||
    fail "could not inspect qBittorrent before validating configuration"
  if [ -n "$existing_qbt" ]; then
    stack_compose "$state_dir/$env_file" stop qbittorrent >/dev/null ||
      fail "could not stop running qBittorrent before validating configuration"
  fi
  validate_qbt_config --backfill-missing
  if [ "$stack_watch_enabled" = "1" ]; then
    watch_sync_out=$(helper qbt-sync-watched-folders --enabled -- "$qbt_config_root") ||
      fail "could not update qBittorrent watched_folders.json"
    [ "$watch_sync_out" != "updated" ] || pass "configured qBittorrent watch folder at /watch"
  else
    helper qbt-sync-watched-folders --disabled -- "$qbt_config_root" >/dev/null ||
      fail "could not update qBittorrent watched_folders.json"
  fi
fi

mkdir -p state
chmod 700 state
emit_progress start compose_up "Starting stack containers"
stack_compose "$state_dir/$env_file" up -d
stack_compose "$state_dir/$env_file" ps

gluetun_id=$(stack_compose "$state_dir/$env_file" ps -q gluetun 2>/dev/null)
[ -n "$gluetun_id" ] || fail "Gluetun did not start"

printf '\nAllowing up to %s seconds for the stack to settle...\n' "$startup_timeout_seconds"
startup_deadline=$(( $(date +%s) + startup_timeout_seconds ))

wait_for_gluetun_health
if [ "$stack_proxy_enabled" = "1" ]; then
  wait_for_proxy_health
fi
if [ "$stack_profile" = "full" ]; then
  if [ "$vpn_mode" != "port-forwarding" ]; then
    configure_unforwarded_qbittorrent
  else
    reconcile_forwarded_qbittorrent || :
  fi
fi
run_connection_check

complete_startup_transaction
stack_journal start exit=0
pass "stack started and passed the live connection check"

# Spawned only after the transaction commits, so a failed or rolled-back
# startup never leaves a watcher behind — the rollback path's stop-stack call
# finds no monitor and moves on. The monitor owns its own log and lock under
# .monitor/. MONITOR_* settings pass through the environment.
if [ "${MONITOR_DISABLE:-0}" != "1" ]; then
  if [ -x "$code_dir/monitor-stack.sh" ]; then
    emit_progress start monitor "Starting host monitor"
    start_stack_monitor
  else
    printf 'WARN: %s/monitor-stack.sh is missing; the stack runs without continuous monitoring\n' "$code_dir" >&2
  fi
fi
