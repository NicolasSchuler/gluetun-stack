#!/bin/sh

set -eu

CDPATH=
code_dir=$(cd -- "$(dirname -- "$0")" && pwd)
project_dir=$code_dir

[ -r "$code_dir/stack-compose.sh" ] || {
  printf 'UNKNOWN: %s/stack-compose.sh is missing or unreadable\n' "$code_dir" >&2
  exit 2
}
# shellcheck source=stack-compose.sh
. "$code_dir/stack-compose.sh"

env_file=.env
helpers=$(stack_helper_script)

# record_result KIND TEXT: keep a result for the local history, which
# finish_checker writes once every phase is done.
record_result() {
  [ -z "${STACK_CHECKER_RESULTS_FILE:-}" ] ||
    printf '%s\t%s\n' "$1" "$2" 2>/dev/null >>"$STACK_CHECKER_RESULTS_FILE" || :
}

# report KIND FORMAT [ARGS...]: print one result line and record it.
report() {
  report_kind=$1
  shift
  # shellcheck disable=SC2059  # every caller passes a literal format
  report_text=$(printf "$@")
  case "$report_kind" in
    PASS|SKIP) printf '%s: %s\n' "$report_kind" "$report_text" ;;
    *) printf '%s: %s\n' "$report_kind" "$report_text" >&2 ;;
  esac
  record_result "$report_kind" "$report_text"
}

fail() {
  report FAIL '%s' "$*"
  exit 1
}

pass() {
  report PASS '%s' "$*"
}

# Separates "this stack is misconfigured" from "this check could not be run".
# A Mac with no network path to the IP service says nothing about where the
# container's traffic is going, so it must not read as a verdict, must not stop
# the stack, and must not be reported as a failure of the stack itself.
unknown() {
  report UNKNOWN '%s' "$*"
  exit 2
}

# The stack is fail-closed or between two states — qBittorrent parked on `lo`
# by the port-forward down command during a reconnect, a forwarded port not yet
# applied, tun0 being recreated, a container restarting. None of that carries
# traffic anywhere it should not go, so it is not a verdict either; the monitor
# gives it a grace window before treating persistence as failure.
not_ready() {
  report 'NOT READY' '%s' "$*"
  exit 5
}

helper() {
  "$stack_python" "$helpers" "$@"
}

usage() {
  printf 'Usage: %s\n' "${GLUETUN_STACK_PROG:-${0##*/}}"
  cat <<'EOF'

Verify the running stack: exit address, firewall, DNS, qBittorrent's settings,
and that nothing is reachable from outside this Mac. A leak stops the stack at
once.

Environment
  SHOW_IPS=1   Print the observed addresses (they are hidden by default)

Exit status
  0  every check passed
  1  FAIL: something unsafe was observed
  2  UNKNOWN: a check could not be made; this says nothing about safety
  3  LEAK: traffic left outside the VPN; the stack was stopped
  4  LEAK: as 3, but stopping was incomplete; run the stop command with
     --timeout 0 now
  5  NOT READY: the stack is still connecting, and traffic is blocked
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage >&2
      unknown "unknown argument: $1"
      ;;
  esac
done

show_ips="${SHOW_IPS:-0}"
case "$show_ips" in
  0|1) ;;
  *) unknown "SHOW_IPS must be 0 or 1" ;;
esac

stack_require_python || unknown "python3 is not installed or is not on PATH"
stack_init_state_dir || unknown "could not resolve stack state directory"
[ -d "$state_dir" ] || unknown "stack state directory does not exist: $state_dir"
cd "$state_dir"
if [ "${STACK_CHECKER_EXEC_PID:-}" != "$$" ]; then
  if [ "$code_dir" = "$state_dir" ]; then
    exec "$stack_python" "$helpers" checker-exec "$code_dir" "$code_dir/${0##*/}"
  else
    exec "$stack_python" "$helpers" checker-exec --state-dir "$state_dir" "$code_dir" "$code_dir/${0##*/}"
  fi
fi

active_check_pid=''
egress_pids=''
checker_tmp_dir=''
checker_state_file=''
checker_qbt_report_file=''
checker_ipv4_report_file=''
checker_vm_cid_file=''

# shellcheck disable=SC2329  # invoked from the traps below
cleanup_checker_tmp() {
  # A verdict can arrive while other address requests are still waiting.
  for egress_pid in $egress_pids; do
    kill -TERM "$egress_pid" 2>/dev/null || :
  done
  # Each one ends its request first, which takes a moment and at most 5 seconds.
  for egress_pid in $egress_pids; do
    wait "$egress_pid" 2>/dev/null || :
  done
  egress_pids=''
  if [ -n "${checker_vm_cid_file:-}" ] && [ -s "$checker_vm_cid_file" ] &&
    [ -n "${stack_runtime_engine:-}" ]; then
    cleanup_vm_cid=$(cat "$checker_vm_cid_file" 2>/dev/null || :)
    case "$cleanup_vm_cid" in
      ''|-*|*[!A-Za-z0-9_.-]*) ;;
      *)
        if [ "${#cleanup_vm_cid}" -le 128 ]; then
          stack_emergency_engine rm -f "$cleanup_vm_cid" >/dev/null 2>&1 || :
        fi
        ;;
    esac
  fi
  [ -z "${checker_tmp_dir:-}" ] || rm -rf -- "$checker_tmp_dir" || :
}

# shellcheck disable=SC2329  # invoked from the traps below
cleanup_checker_signal() {
  trap - EXIT
  trap '' HUP INT TERM
  if [ -n "$active_check_pid" ]; then
    kill -TERM -- -"$active_check_pid" 2>/dev/null || :
    kill "$active_check_pid" 2>/dev/null || :
  fi
  if [ "${STACK_CHECKER_PGID:-}" = "$$" ]; then
    kill -TERM -- -"$$" 2>/dev/null || :
  fi
  if [ -n "$active_check_pid" ]; then
    wait "$active_check_pid" 2>/dev/null || :
  fi
  cleanup_checker_tmp
  exit "$1"
}

trap cleanup_checker_tmp EXIT
trap 'cleanup_checker_signal 129' HUP
trap 'cleanup_checker_signal 130' INT
trap 'cleanup_checker_signal 143' TERM

# Called only on a positive leak verdict, never on an inconclusive check: a VPN
# exit address equal to the Mac's public address means traffic is leaving
# through the host connection instead of the tunnel, so the stack is torn down
# before the leak continues. A zero stop timeout skips qBittorrent's 30-minute
# graceful stop. Both runtimes leave stopped containers down. Exits 3
# once all running project containers are gone, or 4 if any could not be stopped
# or verified absent.
emergency_shutdown() {
  leak_reason=$*
  printf 'LEAK: %s\n' "$leak_reason" >&2
  printf 'Stopping every service in this Compose project...\n' >&2
  set --
  for stop_id in "${proxy_id:-}" "${qbt_id:-}" "${sync_id:-}" "${gluetun_id:-}"; do
    [ -z "$stop_id" ] || set -- "$@" "$stop_id"
  done
  leak_stop_status=0
  [ "$#" -eq 0 ] || stack_stop_immediately "$@" >/dev/null 2>&1 || leak_stop_status=$?
  # Recorded only now: nothing may delay the stop above.
  record_result LEAK "$leak_reason"
  if [ "$leak_stop_status" -ne 0 ]; then
    printf 'FAIL: could not stop every container; run ./stop-stack.sh --timeout 0 now\n' >&2
    exit 4
  fi
  if [ -n "${proxy_id:-}" ]; then
    printf 'STOPPED: vpn-proxy, qBittorrent, the tracker synchronizer, and Gluetun\n' >&2
  else
    printf 'STOPPED: qBittorrent, the tracker synchronizer, and Gluetun\n' >&2
  fi
  if [ -n "${gluetun_id:-}" ]; then
    stack_save_gluetun_log "$gluetun_id"
    gluetun_leak_logs=$(stack_engine_bounded 5 16384 logs --tail 20 "$gluetun_id" 2>/dev/null) ||
      gluetun_leak_logs=''
    if [ -n "$gluetun_leak_logs" ]; then
      sanitized_leak_logs=$(printf '%s\n' "$gluetun_leak_logs" | helper sanitize-lines --annotate-benign 2>/dev/null) ||
        sanitized_leak_logs=''
      if [ -n "$sanitized_leak_logs" ]; then
        printf 'Last Gluetun logs before removal:\n%s\n' "$sanitized_leak_logs" >&2
      fi
    fi
  fi
  if ! stack_compose_bounded 15 65536 "$state_dir/.env" down --timeout 0 --remove-orphans >/dev/null 2>&1; then
    printf 'WARN: the containers are stopped but Compose removal did not complete\n' >&2
  fi
  for label in com.docker.compose.project io.podman.compose.project; do
    running_project=$(stack_emergency_engine ps -q --filter "label=$label=$stack_project_name" \
      --filter "status=running" 2>/dev/null) || {
      printf 'FAIL: could not verify whether project containers are still running; run ./stop-stack.sh --timeout 0 now\n' >&2
      exit 4
    }
    if [ -n "$running_project" ]; then
      printf 'FAIL: running project containers remain after emergency stop; run ./stop-stack.sh --timeout 0 now\n' >&2
      exit 4
    fi
  done
  exit 3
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
  if ! helper validate-https-url -- "$2" >/dev/null 2>&1; then
    unknown "$1 must be an https:// URL pointing to a public host; the public-IP comparison was not made"
  fi
}

geoip_db_path="${GEOIP_DB_PATH:-geoip/dbip-city-lite.mmdb}"
proton_catalog_path="${PROTON_CATALOG_PATH:-state/servers.json}"
# How long to wait before re-observing an absent listen socket; see the binding
# assertion below for why only that one fault is re-observed.
listen_recheck_seconds="${LISTEN_RECHECK_SECONDS-$(stack_dotenv_default LISTEN_RECHECK_SECONDS 2)}"
[ -n "$listen_recheck_seconds" ] || listen_recheck_seconds=2

case "$listen_recheck_seconds" in
  ''|*[!0-9]*|0?*) unknown "LISTEN_RECHECK_SECONDS must be a non-negative integer" ;;
esac

curl_available=0
if command -v curl >/dev/null 2>&1; then
  curl_available=1
fi

[ -r "$code_dir/lib/vpn-mode.sh" ] || unknown "$code_dir/lib/vpn-mode.sh is missing or unreadable"
# shellcheck source=lib/vpn-mode.sh
. "$code_dir/lib/vpn-mode.sh"

observe_namespace() {
  namespace=$(stack_engine_bounded 10 64 exec "$1" readlink /proc/self/ns/net) ||
    unknown "could not read the network namespace for container $1"
  identifier=${namespace#'net:['}
  identifier=${identifier%']'}
  case "$identifier" in
    ''|*[!0-9]*) unknown "could not interpret the network namespace for container $1" ;;
  esac
  [ "$namespace" = "net:[$identifier]" ] ||
    unknown "could not interpret the network namespace for container $1"
  printf '%s\n' "$namespace"
}

check_prepare() {
  stack_runtime_init || unknown 'could not resolve the selected container runtime'
  runtime_status=0
  stack_runtime_preflight || runtime_status=$?
  case "$runtime_status" in
    # The preflight prints its own result, so it is only recorded here.
    0) [ "$stack_runtime_engine" != podman ] ||
      record_result PASS "selected Podman connection is rootless" ;;
    1) fail 'the selected container runtime violates the runtime requirements' ;;
    *) unknown 'could not inspect the selected container runtime' ;;
  esac

  runtime_status=0
  stack_runtime_require_loopback_publication || runtime_status=$?
  case "$runtime_status" in
    0) ;;
    1) fail "the Docker server cannot guarantee loopback-only publication" ;;
    *) unknown "could not determine Docker loopback publication support" ;;
  esac

  stack_compose_ready || unknown "could not select a supported Compose provider"
  stack_resolve_topology "$state_dir/.env" ||
    unknown "could not resolve STACK_PROFILE, VPN_PROXY_ENABLED, or VPN_PROXY_PORT"
  stack_read_service_ids || unknown "could not read the project's service inventory"
  [ -n "$gluetun_id" ] || not_ready "Gluetun has no container in this Compose project"
  if [ "$stack_profile" = "vpn-only" ]; then
    for stray_service in qbittorrent trackers-sync; do
      for label_prefix in com.docker.compose io.podman.compose; do
        stray_ids=$(stack_engine_bounded 10 65536 ps -a \
          --filter "label=${label_prefix}.project=$stack_project_name" \
          --filter "label=${label_prefix}.service=$stray_service" \
          --format '{{.ID}}' 2>/dev/null) ||
          unknown "could not inspect project labels for unexpected $stray_service containers"
        [ -z "$stray_ids" ] ||
          fail "unexpected $stray_service container exists while STACK_PROFILE=vpn-only"
      done
    done
  elif [ "$stack_trackers_sync_enabled" = "0" ]; then
    for label_prefix in com.docker.compose io.podman.compose; do
      stray_ids=$(stack_engine_bounded 10 65536 ps -a \
        --filter "label=${label_prefix}.project=$stack_project_name" \
        --filter "label=${label_prefix}.service=trackers-sync" \
        --format '{{.ID}}' 2>/dev/null) ||
        unknown "could not inspect project labels for unexpected trackers-sync containers"
      [ -z "$stray_ids" ] ||
        fail "unexpected trackers-sync container exists while TRACKER_MODE=private"
    done
  fi
  prepare_not_ready=''
  if [ "$stack_profile" = "full" ]; then
    if [ -z "$qbt_id" ]; then
      prepare_not_ready="qBittorrent has no container in this Compose project"
    elif [ "$stack_trackers_sync_enabled" = "1" ] && [ -z "$sync_id" ]; then
      prepare_not_ready="tracker synchronizer has no container in this Compose project"
    fi
  fi
  if [ "$stack_proxy_enabled" = "1" ] && [ -z "${proxy_id:-}" ] && [ -z "$prepare_not_ready" ]; then
    prepare_not_ready="vpn-proxy has no container in this Compose project"
  fi

  # Docker's embedded 127.0.0.11 resolver forwards inherited host DNS from the
  # daemon's network namespace outside Gluetun's firewall, and inherited search
  # domains on either runtime survive Gluetun's /etc/resolv.conf rewrite and can
  # trigger localdns forwarding. Both runtimes must pin explicit 1.1.1.1 DNS and
  # the '.' search-domain suppression sentinel from compose.yaml.
  runtime_label=Podman
  [ "$stack_runtime_engine" != docker ] || runtime_label=Docker
  container_dns=$(stack_engine_bounded 10 65536 inspect --format '{{range .HostConfig.Dns}}{{println .}}{{end}}#SEARCH#{{println}}{{range .HostConfig.DnsSearch}}{{println .}}{{end}}' "$gluetun_id" 2>/dev/null) ||
    unknown "could not inspect ${runtime_label}'s DNS upstream configuration"
  expected_container_dns='1.1.1.1
#SEARCH#
.'
  [ "$container_dns" = "$expected_container_dns" ] ||
    fail "$runtime_label DNS must use only the explicit 1.1.1.1 upstream and '.' search domain; recreate the stack with ./start-stack.sh"
  pass "$runtime_label DNS forwarding stays inside Gluetun's network namespace"

  container_environment=$(stack_engine_bounded 10 65536 inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$gluetun_id" 2>/dev/null) ||
    unknown "could not inspect Gluetun's environment"
  dns_cfg_out=$(helper stack-dns-config -- "$state_dir/.env" 2>/dev/null) ||
    fail "invalid DNS_UPSTREAM_RESOLVERS, DNS_BLOCK_ADS, or DNS_BLOCK_SURVEILLANCE configuration"
  {
    IFS= read -r expected_dns_resolvers || expected_dns_resolvers='cloudflare,quad9'
    IFS= read -r expected_dns_block_ads || expected_dns_block_ads='off'
    IFS= read -r expected_dns_block_surveillance || expected_dns_block_surveillance='off'
  } <<EOF
$dns_cfg_out
EOF
  gluetun_report=$(printf '%s\n' "$container_environment" | helper gluetun-settings \
    --proxy-enabled "$stack_proxy_enabled" \
    --dns-resolvers "$expected_dns_resolvers" \
    --dns-block-ads "$expected_dns_block_ads" \
    --dns-block-surveillance "$expected_dns_block_surveillance") ||
    unknown "could not interpret Gluetun's environment"
  gluetun_violations=''
  {
    IFS= read -r vpn_port_forwarding || vpn_port_forwarding=''
    IFS= read -r port_forward_only || port_forward_only=''
    IFS= read -r secure_core_only || secure_core_only=''
    IFS= read -r configured_countries || configured_countries=''
    while IFS= read -r violation_line; do
      [ -z "$violation_line" ] ||
        gluetun_violations=${gluetun_violations:+$gluetun_violations
}$violation_line
    done
  } <<EOF
$gluetun_report
EOF
  if [ -n "$gluetun_violations" ]; then
    printf '%s\n' "$gluetun_violations" | sed 's/^/FAIL: /' >&2
    fail "Gluetun's firewall, DNS or control-server settings are unsafe"
  fi
  detected_vpn_mode=$(vpn_mode_from_flags "$vpn_port_forwarding" "$port_forward_only" "$secure_core_only") ||
    fail "Gluetun has an unsupported VPN mode configuration: port-forwarding=$vpn_port_forwarding, port-forward-only=$port_forward_only, secure-core-only=$secure_core_only"
  if [ "$stack_profile" = "vpn-only" ] && [ "$detected_vpn_mode" = "port-forwarding" ]; then
    fail "Gluetun must not run in port-forwarding mode under STACK_PROFILE=vpn-only"
  fi
  if [ -n "${VPN_MODE:-}" ] && [ "$VPN_MODE" != "$detected_vpn_mode" ]; then
    fail "Gluetun is running in $detected_vpn_mode mode, expected $VPN_MODE"
  fi
  if [ -n "${stack_wireguard_mtu:-}" ]; then
    case "
$container_environment
" in
      *"
WIREGUARD_MTU=$stack_wireguard_mtu
"*)
        pass "Gluetun container is configured with WIREGUARD_MTU=$stack_wireguard_mtu"
        ;;
      *)
        fail "Gluetun container environment is missing expected WIREGUARD_MTU=$stack_wireguard_mtu; recreate the stack with ./start-stack.sh"
        ;;
    esac
  fi
  pass "Gluetun is configured for $detected_vpn_mode mode with firewall and DNS-over-TLS containment"
  # A container that exists but is not running, or a Gluetun that is not healthy
  # yet, is a restart in progress. When Gluetun itself is running, defer the
  # not-ready status until firewall, DNS, and egress leak probes have executed
  # so an active leak or weakened kill switch cannot hide behind NOT READY.
  gluetun_running=$(stack_engine_bounded 10 65536 inspect --format '{{.State.Running}}' "$gluetun_id" 2>/dev/null) ||
    unknown "could not inspect container $gluetun_id"
  [ "$gluetun_running" = "true" ] || not_ready "container $gluetun_id is not running"

  qbt_running=false
  if [ "$stack_profile" = "full" ] && [ -n "$qbt_id" ]; then
    qbt_running=$(stack_engine_bounded 10 65536 inspect --format '{{.State.Running}}' "$qbt_id" 2>/dev/null) ||
      unknown "could not inspect container $qbt_id"
    if [ "$qbt_running" != "true" ] && [ -z "$prepare_not_ready" ]; then
      prepare_not_ready="container $qbt_id is not running"
    fi
  fi
  sync_running=false
  if [ "$stack_trackers_sync_enabled" = "1" ] && [ -n "$sync_id" ]; then
    sync_running=$(stack_engine_bounded 10 65536 inspect --format '{{.State.Running}}' "$sync_id" 2>/dev/null) ||
      unknown "could not inspect container $sync_id"
    if [ "$sync_running" != "true" ] && [ -z "$prepare_not_ready" ]; then
      prepare_not_ready="container $sync_id is not running"
    fi
  fi
  proxy_running=false
  if [ "$stack_proxy_enabled" = "1" ] && [ -n "${proxy_id:-}" ]; then
    proxy_running=$(stack_engine_bounded 10 65536 inspect --format '{{.State.Running}}' "$proxy_id" 2>/dev/null) ||
      unknown "could not inspect container $proxy_id"
    if [ "$proxy_running" != "true" ] && [ -z "$prepare_not_ready" ]; then
      prepare_not_ready="container $proxy_id is not running"
    fi
  fi
  if [ "$stack_profile" = "vpn-only" ]; then
    if [ "$proxy_running" = "true" ]; then
      pass "Gluetun and vpn-proxy are running (VPN-only profile)"
    fi
  elif [ "$stack_trackers_sync_enabled" = "1" ] && [ "$qbt_running" = "true" ] && [ "$sync_running" = "true" ]; then
    if [ "$stack_proxy_enabled" = "1" ]; then
      if [ "$proxy_running" = "true" ]; then
        pass "Gluetun, qBittorrent, tracker synchronizer, and vpn-proxy are running"
      fi
    else
      pass "Gluetun, qBittorrent, and tracker synchronizer are running"
    fi
  elif [ "$stack_trackers_sync_enabled" = "0" ] && [ "$qbt_running" = "true" ]; then
    if [ "$stack_proxy_enabled" = "1" ]; then
      if [ "$proxy_running" = "true" ]; then
        pass "Gluetun, qBittorrent, and vpn-proxy are running (private tracker mode)"
      fi
    else
      pass "Gluetun and qBittorrent are running (private tracker mode)"
    fi
  fi

  gluetun_namespace=$(observe_namespace "$gluetun_id") || exit "$?"
  if [ "$stack_profile" = "full" ]; then
    for container_id in "$qbt_id" "$sync_id"; do
      [ -n "$container_id" ] || continue
      if [ "$container_id" = "$qbt_id" ] && [ "$qbt_running" != "true" ]; then
        continue
      fi
      if [ "$container_id" = "$sync_id" ] &&
        { [ "$stack_trackers_sync_enabled" != "1" ] || [ "$sync_running" != "true" ]; }; then
        continue
      fi
      service_namespace=$(observe_namespace "$container_id") || exit "$?"
      [ "$service_namespace" = "$gluetun_namespace" ] ||
        fail "container $container_id does not share Gluetun's network namespace"
    done
    if [ "$stack_trackers_sync_enabled" = "1" ] && [ "$qbt_running" = "true" ] && [ "$sync_running" = "true" ]; then
      pass "qBittorrent and the tracker synchronizer share Gluetun's network namespace"
    elif [ "$stack_trackers_sync_enabled" = "0" ] && [ "$qbt_running" = "true" ]; then
      pass "qBittorrent shares Gluetun's network namespace (tracker synchronizer omitted)"
    fi
  fi
  if [ "$stack_proxy_enabled" = "1" ] && [ "$proxy_running" = "true" ]; then
    proxy_namespace=$(observe_namespace "$proxy_id") || exit "$?"
    [ "$proxy_namespace" != "$gluetun_namespace" ] ||
      fail "vpn-proxy must not share Gluetun's network namespace"
    pass "vpn-proxy runs in an isolated network namespace outside Gluetun"
  fi

  health=$(stack_engine_bounded 10 65536 inspect --format '{{.State.Health.Status}}' "$gluetun_id" 2>/dev/null) ||
    unknown "could not read Gluetun's health status"
  if [ "$health" = "healthy" ]; then
    pass "Gluetun reports healthy"
  elif [ -z "$prepare_not_ready" ]; then
    prepare_not_ready="Gluetun health is '$health', expected 'healthy'"
  fi

  if [ "$stack_proxy_enabled" = "1" ] && [ "$proxy_running" = "true" ]; then
    proxy_health=$(stack_engine_bounded 10 65536 inspect --format '{{.State.Health.Status}}' "$proxy_id" 2>/dev/null) ||
      unknown "could not read vpn-proxy's health status"
    if [ "$proxy_health" = "healthy" ]; then
      pass "vpn-proxy reports healthy"
    elif [ -z "$prepare_not_ready" ]; then
      prepare_not_ready="vpn-proxy health is '$proxy_health', expected 'healthy'"
    fi
  fi

  published_ports=$(stack_engine_bounded 10 65536 port "$gluetun_id" 2>/dev/null) ||
    unknown "could not inspect the project's published ports"
  if [ "$stack_profile" = "full" ]; then
    if [ -z "$published_ports" ]; then
      running=$(stack_engine_bounded 10 65536 inspect --format '{{.State.Running}}' "$gluetun_id" 2>/dev/null) ||
        unknown "could not inspect container $gluetun_id"
      [ "$running" = "true" ] || not_ready "container $gluetun_id is not running"
    fi
    expected_ports='8080/tcp -> 127.0.0.1:8080'
    [ "$published_ports" = "$expected_ports" ] || {
      printf 'FAIL: unexpected published-port set:\n%s\n' "${published_ports:-  (none)}" >&2
      fail "qBittorrent Web UI is not published exclusively on 127.0.0.1:8080"
    }
    pass "qBittorrent Web UI is host-loopback only"
  else
    [ -z "$published_ports" ] || {
      printf 'FAIL: unexpected Gluetun published ports in vpn-only profile:\n%s\n' "$published_ports" >&2
      fail "Gluetun must not publish host ports in vpn-only profile"
    }
    pass "Gluetun publishes no host ports in vpn-only profile"
  fi

  if [ "$stack_proxy_enabled" = "1" ] && [ "$proxy_running" = "true" ]; then
    proxy_ports=$(stack_engine_bounded 10 65536 port "$proxy_id" 2>/dev/null) ||
      unknown "could not inspect vpn-proxy's published ports"
    if [ "$stack_socks5_enabled" = "1" ]; then
      sorted_proxy_ports=$(printf '%s\n' "$proxy_ports" | LC_ALL=C sort)
      expected_proxy_ports=$(printf '1080/tcp -> 127.0.0.1:%s\n8888/tcp -> 127.0.0.1:%s\n' \
        "$stack_socks5_port" "$stack_proxy_port" | LC_ALL=C sort)
      [ "$sorted_proxy_ports" = "$expected_proxy_ports" ] || {
        printf 'FAIL: unexpected vpn-proxy published-port set:\n%s\n' "${proxy_ports:-  (none)}" >&2
        fail "vpn-proxy is not published exclusively on 127.0.0.1:${stack_proxy_port} and 127.0.0.1:${stack_socks5_port}"
      }
      pass "shared VPN proxy is host-loopback only (HTTP 127.0.0.1:${stack_proxy_port}, SOCKS5h 127.0.0.1:${stack_socks5_port})"
    else
      expected_proxy_ports="8888/tcp -> 127.0.0.1:${stack_proxy_port}"
      [ "$proxy_ports" = "$expected_proxy_ports" ] || {
        printf 'FAIL: unexpected vpn-proxy published-port set:\n%s\n' "${proxy_ports:-  (none)}" >&2
        fail "vpn-proxy is not published exclusively on 127.0.0.1:${stack_proxy_port}"
      }
      pass "shared VPN proxy is host-loopback only (127.0.0.1:${stack_proxy_port})"
    fi

    # shellcheck disable=SC2016  # Go template variables, not shell expansion
    proxy_nets=$(stack_engine_bounded 10 65536 inspect --format '{{range $k, $v := .NetworkSettings.Networks}}{{println $k}}{{end}}' "$proxy_id" 2>/dev/null) ||
      unknown "could not inspect vpn-proxy's attached networks"
    found_upstream_net=0
    found_clients_net=0
    while IFS= read -r net_name; do
      [ -n "$net_name" ] || continue
      case "$net_name" in
        *proxy-upstream*|*vpn-clients*)
          net_json=$(stack_engine_bounded 10 65536 network inspect "$net_name" 2>/dev/null) ||
            unknown "could not inspect proxy network $net_name"
          printf '%s' "$net_json" | helper validate-network-internal ||
            fail "proxy network $net_name must be configured with internal: true"
          case "$net_name" in
            *proxy-upstream*) found_upstream_net=1 ;;
            *vpn-clients*) found_clients_net=1 ;;
          esac
          ;;
      esac
    done <<EOF
$proxy_nets
EOF
    [ "$found_upstream_net" -eq 1 ] ||
      fail "vpn-proxy is missing its internal proxy-upstream network"
    [ "$found_clients_net" -eq 1 ] ||
      fail "vpn-proxy is missing its internal vpn-clients network"

    # shellcheck disable=SC2016  # Go template variables, not shell expansion
    gluetun_nets=$(stack_engine_bounded 10 65536 inspect --format '{{range $k, $v := .NetworkSettings.Networks}}{{println $k}}{{end}}' "$gluetun_id" 2>/dev/null) ||
      unknown "could not inspect Gluetun's attached networks"
    gluetun_upstream_net=0
    while IFS= read -r net_name; do
      [ -n "$net_name" ] || continue
      case "$net_name" in
        *vpn-clients*)
          fail "Gluetun must not attach directly to $net_name (external containers must route only via vpn-proxy)"
          ;;
        *proxy-upstream*) gluetun_upstream_net=1 ;;
      esac
    done <<EOF
$gluetun_nets
EOF
    [ "$gluetun_upstream_net" -eq 1 ] ||
      fail "Gluetun is missing from the internal proxy-upstream network that vpn-proxy forwards to"
    pass "proxy-upstream and gluetun-vpn-clients networks are internal-only and isolate Gluetun"
  fi

  # qBittorrent grants unauthenticated admin access to any client whose source
  # address is loopback, which is what lets Gluetun's port-forward hook and the
  # tracker synchronizer reach it from inside the namespace. Podman presents host
  # connections with a bridge address instead, so that trust stops at the Mac —
  # but that is Podman's behaviour rather than something this stack controls, so
  # it is asserted here instead of assumed.
  http_unknown=0
  http_failed=0
  if [ "$stack_profile" = "full" ] && [ "$qbt_running" = "true" ]; then
    if [ "$curl_available" -eq 0 ]; then
      report 'UNKNOWN' 'curl is not installed; the Web UI authentication probe from the Mac was not made'
      http_unknown=1
    else
      webui_status=$(helper bounded-output 22 64 curl --disable --noproxy '*' -s -o /dev/null -w '%{http_code}' \
        --connect-timeout 10 --max-time 20 -g -- \
        "http://127.0.0.1:8080/api/v2/app/version") || webui_status=000
      case "$webui_status" in
        403) pass "the Web UI refuses unauthenticated requests from the host" ;;
        # curl reports 000 when it never got a response, which leaves the question
        # open rather than answering it.
        000)
          report 'UNKNOWN' 'the Web UI did not answer a probe from the Mac; its authentication was not checked'
          http_unknown=1
          ;;
        *)
          report 'FAIL' 'an unauthenticated host request to the Web UI returned HTTP %s, expected 403' \
            "$webui_status"
          http_failed=1
          ;;
      esac
    fi
  fi

  proxy_unknown=0
  proxy_failed=0
  socks5_unknown=0
  socks5_failed=0
  if [ "$stack_proxy_enabled" = "1" ] && [ "$proxy_running" = "true" ]; then
    if [ "$curl_available" -eq 0 ]; then
      report 'UNKNOWN' 'curl is not installed; the shared VPN proxy security probes were not made'
      proxy_unknown=1
    else
      proxy_unauth_status=$(helper bounded-output --always-output 22 64 curl --disable --noproxy '' \
        --proxy "http://127.0.0.1:${stack_proxy_port}" -s -o /dev/null -w '%{http_code}' \
        --connect-timeout 10 --max-time 20 -g -- \
        "http://example.invalid/") || :
      [ -n "$proxy_unauth_status" ] || proxy_unauth_status=000
      case "$proxy_unauth_status" in
        407) pass "the shared VPN proxy refuses unauthenticated requests (HTTP 407)" ;;
        000)
          report 'UNKNOWN' 'the shared VPN proxy did not answer an unauthenticated probe; its authentication was not checked'
          proxy_unknown=1
          ;;
        *)
          report 'FAIL' 'an unauthenticated request to the shared VPN proxy returned HTTP %s, expected 407' \
            "$proxy_unauth_status"
          proxy_failed=1
          ;;
      esac

      if proxy_curl_cfg=$(helper curl-proxy-config -- "$state_dir" "$stack_proxy_port" 2>/dev/null); then
        ssrf_all_403=1
        for ssrf_url in \
          "http://127.0.0.1:8080/api/v2/app/version" \
          "http://127.0.0.1:8000/v1/vpn/status" \
          "http://gluetun:8889/"
        do
          ssrf_code=$(printf '%s' "$proxy_curl_cfg" | helper bounded-output --always-output 22 64 \
            curl --disable --noproxy '' --config - -s -o /dev/null -w '%{http_code}' \
            --connect-timeout 10 --max-time 20 -g -- "$ssrf_url") || :
          [ -n "$ssrf_code" ] || ssrf_code=000
          case "$ssrf_code" in
            403) ;;
            000)
              ssrf_all_403=0
              report 'UNKNOWN' 'the shared VPN proxy did not answer SSRF probe %s' "$ssrf_url"
              proxy_unknown=1
              ;;
            *)
              ssrf_all_403=0
              report 'FAIL' 'the shared VPN proxy returned HTTP %s for forbidden target %s, expected 403' \
                "$ssrf_code" "$ssrf_url"
              proxy_failed=1
              ;;
          esac
        done

        connect_code=$(printf '%s' "$proxy_curl_cfg" | helper bounded-output --always-output 22 64 \
          curl --disable --noproxy '' --config - -s -o /dev/null -w '%{http_connect}' \
          --connect-timeout 10 --max-time 20 -g -- "https://127.0.0.1:8080/") || :
        [ -n "$connect_code" ] || connect_code=000
        case "$connect_code" in
          403) ;;
          000)
            ssrf_all_403=0
            report 'UNKNOWN' 'the shared VPN proxy did not answer CONNECT SSRF probe for 127.0.0.1:8080'
            proxy_unknown=1
            ;;
          *)
            ssrf_all_403=0
            report 'FAIL' 'the shared VPN proxy returned CONNECT HTTP %s for forbidden target 127.0.0.1:8080, expected 403' \
              "$connect_code"
            proxy_failed=1
            ;;
        esac

        if [ "$ssrf_all_403" -eq 1 ]; then
          pass "the shared VPN proxy blocks loopback and internal targets (HTTP/CONNECT 403)"
        fi
      else
        report 'UNKNOWN' 'could not load shared VPN proxy client credentials for SSRF probes'
        proxy_unknown=1
      fi
    fi

    if [ "$stack_socks5_enabled" = "1" ]; then
      socks5_probe_status=0
      socks5_probe_out=$(helper socks5-probe -- "$state_dir" "$stack_socks5_port" 2>&1) ||
        socks5_probe_status=$?
      if [ -n "$socks5_probe_out" ]; then
        printf '%s\n' "$socks5_probe_out" >&2
      fi
      case "$socks5_probe_status" in
        0) ;;
        1)
          proxy_failed=1
          socks5_failed=1
          ;;
        *)
          proxy_unknown=1
          socks5_unknown=1
          ;;
      esac
    fi
  fi

  # GNU wget returns a nonzero status on 401. Capture just the headers on both
  # sensitive routes without ever printing a response body.
  control_all_401=1
  for control_route in /v1/vpn/status /v1/publicip/ip; do
    control_status=''
    if control_headers=$(stack_engine_bounded 10 16384 exec "$gluetun_id" sh -c "
      timeout -k 2 5 wget --no-config --no-proxy --no-hsts -t 1 --max-redirect=0 \
        -T 4 -qS -O /dev/null http://127.0.0.1:8000${control_route} 2>&1 || [ \"\$?\" -eq 6 ]
    " 2>/dev/null); then
      control_status=$(printf '%s\n' "$control_headers" | helper control-status) || control_status=''
    fi
    case "$control_status" in
      401) ;;
      2??)
        control_all_401=0
        report 'FAIL' 'Gluetun allowed an unauthenticated control request to %s (HTTP %s)' \
          "$control_route" "$control_status"
        http_failed=1
        ;;
      *)
        control_all_401=0
        report 'UNKNOWN' 'could not verify Gluetun control authentication for %s (expected HTTP 401)' \
          "$control_route"
        http_unknown=1
        ;;
    esac
  done
  if [ "$control_all_401" -eq 1 ]; then
    pass "Gluetun refused the unauthenticated control request"
  fi

  helper checker-state-write -- "$STACK_CHECKER_STATE_FILE" \
    "gluetun_id=$gluetun_id" \
    "qbt_id=$qbt_id" \
    "sync_id=$sync_id" \
    "detected_vpn_mode=$detected_vpn_mode" \
    "http_unknown=$http_unknown" \
    "http_failed=$http_failed" \
    "configured_countries=$configured_countries" \
    "stack_runtime_engine=$stack_runtime_engine" \
    "stack_runtime_name=$stack_runtime_name" \
    "stack_runtime_endpoint_value=$stack_runtime_endpoint_value" \
    "stack_runtime_json=$stack_runtime_json" \
    "stack_runtime_identity=$stack_runtime_identity" \
    "qbt_running=$qbt_running" \
    "prepare_not_ready=$prepare_not_ready" \
    "stack_profile=$stack_profile" \
    "stack_proxy_enabled=$stack_proxy_enabled" \
    "stack_proxy_port=$stack_proxy_port" \
    "proxy_id=${proxy_id:-}" \
    "proxy_running=$proxy_running" \
    "proxy_unknown=$proxy_unknown" \
    "proxy_failed=$proxy_failed" \
    "socks5_unknown=$socks5_unknown" \
    "socks5_failed=$socks5_failed" \
    "stack_tracker_mode=$stack_tracker_mode" \
    "stack_trackers_sync_enabled=$stack_trackers_sync_enabled" \
    "stack_wireguard_mtu=${stack_wireguard_mtu:-}" \
    "stack_socks5_enabled=${stack_socks5_enabled:-0}" \
    "stack_socks5_port=${stack_socks5_port:-1080}" ||
    unknown "could not write the checker state file"
}

# Every in-namespace request below uses GNU wget (the Gluetun image installs
# it): `-t 1` because its default is twenty tries, which turns one slow answer
# into minutes, and `--max-redirect=0` because an echo service has no reason to
# redirect and a redirect could leave HTTPS.
namespace_wget() {
  deadline=$1
  byte_limit=$2
  shift 2
  stack_engine_bounded "$((deadline + 5))" "$byte_limit" exec "$gluetun_id" \
    timeout -k 2 "$deadline" wget --no-config --no-proxy --no-hsts \
    -t 1 --max-redirect=0 -qO- "$@"
}

read_qbittorrent_settings() {
  preferences=$(namespace_wget 15 1048576 -T 10 http://127.0.0.1:8080/api/v2/app/preferences) ||
    return 2

  # The safety settings come from one table in lib/stack_helpers.py, the same one
  # startup checks qBittorrent.conf against. A change made in the Web UI applies
  # immediately, so the running values are what count; the file only catches it
  # at the next start.
  qbt_report=$(printf '%s' "$preferences" | helper qbt-preferences --tracker-mode "${STACK_CHECKER_TRACKER_MODE:-public}") ||
    return 2

  qbt_violations=''
  {
    IFS= read -r interface || interface=''
    IFS= read -r listen_port || listen_port=''
    IFS= read -r add_trackers_enabled || add_trackers_enabled=''
    IFS= read -r tracker_count || tracker_count=''
    while IFS= read -r violation_line; do
      [ -z "$violation_line" ] ||
        qbt_violations=${qbt_violations:+$qbt_violations
}$violation_line
    done
  } <<EOF
$qbt_report
EOF

  if [ -n "$qbt_violations" ]; then
    printf '%s\n' "$qbt_violations" | sed 's/^/FAIL: /' >&2
    fail "qBittorrent's running configuration violates the stack's safety settings"
  fi
  if [ "${STACK_CHECKER_TRACKER_MODE:-public}" = "private" ]; then
    pass "qBittorrent's running safety settings match private-tracker mode (DHT/PeX/LSD off, auto-trackers disabled and cleared, anonymous mode off, encryption allowed)"
  else
    pass "qBittorrent's running safety settings match (encryption required, no UPnP, no proxy, no announce IP, no autorun, anonymous mode)"
  fi

  # `lo` is where the port-forward down command parks qBittorrent while Gluetun
  # reconnects, and where startup leaves it until the binding is applied: it
  # cannot carry peer traffic anywhere, so it is not ready rather than wrong. The
  # helper accepts the random_port=true that the parked port 0 implies.
  case "$interface" in
    tun0|lo) ;;
    *) fail "qBittorrent interface is '$interface', expected 'tun0'" ;;
  esac
  snapshot_port=0
  if [ "$interface" = "tun0" ]; then
    case "$listen_port" in
      ''|*[!0-9]*|0*) fail "qBittorrent listen port is not a positive integer" ;;
      8000|8080|8889) fail "qBittorrent listen port collides with a reserved control, Web UI, or internal proxy port" ;;
    esac
    [ "$listen_port" -le 65535 ] ||
      fail "qBittorrent listen port is out of range (1-65535)"
    snapshot_port=$listen_port
  elif [ "$interface" = "lo" ]; then
    case "$listen_port" in
      0) ;;
      ''|*[!0-9]*|0*) fail "qBittorrent listen port is not a non-negative integer" ;;
      8000|8080|8889) fail "qBittorrent listen port collides with a reserved control, Web UI, or internal proxy port" ;;
      *)
        [ "$listen_port" -le 65535 ] ||
          fail "qBittorrent listen port is out of range (1-65535)"
        snapshot_port=$listen_port
        ;;
    esac
  fi
}

check_saved_qbittorrent_configs() {
  for saved_qbt_conf in \
    qbittorrent/config/qBittorrent/config/qBittorrent.conf \
    qbittorrent/config/qBittorrent/config/qBittorrent_new.conf
  do
    if [ ! -e "$saved_qbt_conf" ] && [ ! -L "$saved_qbt_conf" ]; then
      continue
    fi
    if [ -L "$saved_qbt_conf" ]; then
      fail "qBittorrent configuration $saved_qbt_conf must not be a symbolic link"
    fi
    saved_qbt_status=0
    case "$saved_qbt_conf" in
      *_new.conf)
        saved_qbt_err=$(helper qbt-config --optional --allow-empty --tracker-mode "${STACK_CHECKER_TRACKER_MODE:-public}" -- "$saved_qbt_conf" 2>&1 >/dev/null) ||
          saved_qbt_status=$?
        ;;
      *)
        saved_qbt_err=$(helper qbt-config --optional --tracker-mode "${STACK_CHECKER_TRACKER_MODE:-public}" --config-root qbittorrent/config -- "$saved_qbt_conf" 2>&1 >/dev/null) ||
          saved_qbt_status=$?
        ;;
    esac
    case "$saved_qbt_status" in
      0) ;;
      2)
        [ -z "$saved_qbt_err" ] || printf '%s\n' "$saved_qbt_err" | sed 's/^/UNKNOWN: /' >&2
        unknown "could not read qBittorrent's saved configuration ($saved_qbt_conf)"
        ;;
      *)
        [ -z "$saved_qbt_err" ] || printf '%s\n' "$saved_qbt_err" | sed 's/^/FAIL: /' >&2
        fail "qBittorrent's saved configuration ($saved_qbt_conf) violates the stack's safety settings"
        ;;
    esac
  done
}

check_qbittorrent() {
  if [ "${STACK_CHECKER_PROFILE:-full}" = "vpn-only" ] ||
    [ "${STACK_CHECKER_QBT_RUNNING:-true}" != "true" ] ||
    ! read_qbittorrent_settings; then
    # Without the preferences (or in vpn-only profile) we cannot identify a
    # peer port. Firewall and DNS containment are independent and still need
    # to be inspected.
    interface=''
    snapshot_port=0
  fi

  # One atomic namespace exec inspects addresses, TCP and UDP socket tables,
  # /etc/resolv.conf, and live iptables/ip6tables rules together. Checking UDP
  # alongside TCP covers uTP and DHT listeners; checking /etc/resolv.conf and
  # port-53 sockets confirms Gluetun's local DNS-over-TLS server has replaced
  # bootstrap plaintext DNS; checking iptables/ip6tables confirms default DROP
  # policies and the non-tunnel drop rules are active. Only listening TCP (0A) and
  # unconnected UDP (07) sockets are read back: a busy torrent has thousands of
  # peer connections, and their rows would overflow the output limit.
  observe_namespace_snapshot() {
    # shellcheck disable=SC2016  # Awk field $4 expands inside the container shell
    namespace_snapshot=$(stack_engine_bounded 10 1048576 exec "$gluetun_id" sh -c '
set -e
ip -o addr show
printf "\n#SOCKETS\n"
awk "NR == 1 || \$4 == \"0A\"" /proc/net/tcp
[ ! -e /proc/net/tcp6 ] || awk "NR == 1 || \$4 == \"0A\"" /proc/net/tcp6
printf "\n#UDP\n"
awk "NR == 1 || \$4 == \"07\"" /proc/net/udp
[ ! -e /proc/net/udp6 ] || awk "NR == 1 || \$4 == \"07\"" /proc/net/udp6
printf "\n#RESOLV\n"
cat /etc/resolv.conf
printf "\n#IPTABLES\n"
iptables -S
if [ -e /proc/net/if_inet6 ]; then
  printf "\n#IP6TABLES\n"
  ip6tables -S
fi
' 2>/dev/null) ||
      unknown "could not inspect the namespace's addresses, socket tables, DNS, or firewall; containment was not observed"

    printf '%s\n' "$namespace_snapshot" |
      helper namespace-snapshot "$snapshot_port" ||
      unknown "could not interpret the namespace's sockets, DNS, or firewall; containment was not observed"
  }

  # tun0 is recreated on every Gluetun reconnect, libtorrent re-binds a moment
  # later, and Gluetun's DoT server starts right after the tunnel healthcheck.
  # Re-observe transient not-ready states before reporting not ready or failing;
  # an observed firewall, DNS, or non-tunnel socket violation (`fail ` / `elsewhere`)
  # is never retried.
  binding_attempt=1
  while :; do
    binding_status=0
    snapshot_result=$(observe_namespace_snapshot) || binding_status=$?
    [ "$binding_status" -eq 0 ] || exit "$binding_status"
    {
      IFS= read -r containment_state || containment_state=''
      IFS= read -r listen_binding || listen_binding=''
    } <<EOF
$snapshot_result
EOF
    case "$containment_state" in
      'fail '*) fail "${containment_state#fail }" ;;
    esac
    case "$listen_binding" in
      'elsewhere '*)
        elsewhere_addrs=${listen_binding#elsewhere }
        if [ "$interface" = "lo" ]; then
          case "$elsewhere_addrs" in
            127.0.0.1|::1|'127.0.0.1, ::1'|'::1, 127.0.0.1') ;;
            *)
              fail "qBittorrent's listen port $listen_port is bound outside lo and tun0 ($elsewhere_addrs)"
              ;;
          esac
        else
          fail "qBittorrent's listen port $listen_port is bound on $elsewhere_addrs, not tun0, despite a 'tun0' preference"
        fi
        ;;
    esac
    if [ "${STACK_CHECKER_PROFILE:-full}" = "vpn-only" ]; then
      case "$containment_state" in
        'not-ready '*)
          if [ "$binding_attempt" -ge 3 ]; then
            break
          fi
          ;;
        *) break ;;
      esac
    else
      [ "$interface" = "tun0" ] || break
      case "$containment_state:$listen_binding" in
        'not-ready '*:*|*:not-listening|*:no-tunnel-interface|*:'unassigned '*)
          if [ "$binding_attempt" -ge 3 ]; then
            break
          fi
          ;;
        *) break ;;
      esac
    fi
    binding_attempt=$((binding_attempt + 1))
    sleep "$listen_recheck_seconds"
  done

  check_wireguard_mtu() {
    [ -n "${STACK_CHECKER_WIREGUARD_MTU:-}" ] || return 0
    tun0_link=$(stack_engine_bounded 10 4096 exec "$gluetun_id" ip -o link show dev tun0 2>/dev/null) || {
      if [ "$listen_binding" = "no-tunnel-interface" ]; then
        not_ready "tun0 does not exist in Gluetun's namespace, so WIREGUARD_MTU could not be verified"
      fi
      unknown "could not inspect tun0 link MTU inside Gluetun's namespace"
    }
    observed_mtu=$(printf '%s\n' "$tun0_link" | helper parse-link-mtu --interface tun0 2>/dev/null) ||
      unknown "could not parse tun0 MTU from Gluetun's namespace"
    if [ "$observed_mtu" != "$STACK_CHECKER_WIREGUARD_MTU" ]; then
      fail "tun0 MTU is $observed_mtu, expected configured WIREGUARD_MTU ($STACK_CHECKER_WIREGUARD_MTU)"
    fi
    pass "tun0 MTU matches configured WIREGUARD_MTU ($observed_mtu)"
  }

  # The pinned Go resolver may use dual-stack wildcard sockets (`[::]:53`).
  # Probe IPv4 loopback TCP and UDP once the tunnel is ready, retrying once so
  # a stale DoT connection right after a Wi-Fi reconnect or wake does not turn
  # into a false inconclusive verdict while persistent failures stay UNKNOWN.
  probe_wildcard_dns_ipv4() {
    [ "$containment_state" = probe-ipv4 ] || return 0
    dns_probe_attempt=1
    while :; do
      if stack_engine_bounded 10 4096 exec "$gluetun_id" timeout -k 2 7 sh -c '
        busybox nc -z -w 2 127.0.0.1 53 &&
        busybox nslookup -type=A example.org. 127.0.0.1 >/dev/null
      ' >/dev/null 2>&1; then
        return 0
      fi
      if [ "$dns_probe_attempt" -ge 2 ]; then
        unknown "could not confirm TCP and UDP service on 127.0.0.1:53 for wildcard DNS sockets"
      fi
      dns_probe_attempt=$((dns_probe_attempt + 1))
      sleep "$listen_recheck_seconds"
    done
  }

  if [ "${STACK_CHECKER_PROFILE:-full}" = "vpn-only" ]; then
    case "$containment_state" in
      ok|probe-ipv4) ;;
      'not-ready '*) not_ready "${containment_state#not-ready }" ;;
      *) unknown "the namespace's DNS or firewall containment could not be interpreted" ;;
    esac
    probe_wildcard_dns_ipv4
    pass "Gluetun's firewall enforces default DROP with non-tunnel DNS blocked and local DNS-over-TLS active on 127.0.0.1:53"
    check_wireguard_mtu
    return 0
  fi

  check_saved_qbittorrent_configs

  if [ "${STACK_CHECKER_QBT_RUNNING:-true}" != "true" ]; then
    return 0
  fi
  if [ -z "$interface" ]; then
    unknown "could not read qBittorrent's preferences from the namespace-local Web API"
  fi
  case "$listen_binding" in
    'unassigned '*)
      fail "qBittorrent's listen port $listen_port is bound on ${listen_binding#unassigned }, which does not match tun0's current address"
      ;;
    'ambiguous '*)
      unknown "qBittorrent's listen address (${listen_binding#ambiguous }) appears on both tun0 and another interface; binding ownership could not be verified"
      ;;
  esac

  case "$containment_state" in
    ok|probe-ipv4) ;;
    'not-ready '*)
      if [ "$interface" = "lo" ]; then
        not_ready "qBittorrent is parked on lo, the fail-closed binding used while the tunnel (re)connects"
      fi
      not_ready "${containment_state#not-ready }"
      ;;
    *)
      unknown "the namespace's DNS or firewall containment could not be interpreted"
      ;;
  esac

  if [ "$interface" = "lo" ]; then
    not_ready "qBittorrent is parked on lo, the fail-closed binding used while the tunnel (re)connects"
  fi

  case "$listen_binding" in
    'bound '*) ;;
    no-tunnel-interface)
      not_ready "tun0 does not exist in Gluetun's namespace, so qBittorrent cannot be bound to it"
      ;;
    not-listening)
      not_ready "nothing in Gluetun's namespace listens on qBittorrent's port $listen_port"
      ;;
    *)
      unknown "the namespace's sockets could not be interpreted; qBittorrent's binding was not observed"
      ;;
  esac

  # Probe IPv4 loopback only once the tunnel and peer socket are ready, so a
  # parked or reconnecting stack stays NOT READY instead of failing an upstream
  # lookup.
  probe_wildcard_dns_ipv4
  pass "Gluetun's firewall enforces default DROP with non-tunnel DNS blocked and local DNS-over-TLS active on 127.0.0.1:53"
  pass "qBittorrent's listen port $listen_port is bound on tun0 (${listen_binding#bound }) in the namespace"
  check_wireguard_mtu

  # The tracker list is availability in public mode, and strictly forbidden in
  # private mode (already enforced in evaluate_preferences above).
  if [ "${STACK_CHECKER_TRACKER_MODE:-public}" = "private" ]; then
    pass "qBittorrent enforces private-tracker mode (DHT/PeX/LSD off, automatic public tracker injection disabled and cleared)"
  else
    case "$add_trackers_enabled:$tracker_count" in
      true:[1-9]*) pass "qBittorrent has $tracker_count synchronized automatic trackers" ;;
      *) report 'WARN' 'qBittorrent has no automatic tracker list yet; see ./stack-compose.sh logs trackers-sync' ;;
    esac
  fi

  if [ "$detected_vpn_mode" = "port-forwarding" ]; then
    forwarded_port=$(stack_engine_bounded 10 64 exec "$gluetun_id" sh -c '
set -e
if [ -e /tmp/gluetun/forwarded_port ]; then cat /tmp/gluetun/forwarded_port; else echo no-file; fi
' 2>/dev/null) ||
      unknown "could not read Gluetun's forwarded-port status"
    forwarded_port=$(printf '%s' "$forwarded_port" | tr -d '[:space:]')
    # Between a reconnect and the up command, Gluetun can hold no port yet or a
    # new port qBittorrent has not been told about. Both close inbound
    # reachability rather than open anything, so they are not ready, not wrong.
    case "$forwarded_port" in
      # qBittorrent leaves lo only when Gluetun hands it a port, and Gluetun
      # writes the file before that. A port without the file is not a delay.
      no-file)
        not_ready "Gluetun gave qBittorrent port $listen_port but wrote no /tmp/gluetun/forwarded_port file to compare it with; this Gluetun version may have dropped the file" ;;
      ''|*[!0-9]*|0*) not_ready "Gluetun has not been assigned a forwarded port yet" ;;
      8000|8080|8889) not_ready "Gluetun has not been assigned a valid forwarded port yet" ;;
    esac
    [ "$forwarded_port" -le 65535 ] ||
      not_ready "Gluetun has not been assigned a valid forwarded port yet"
    [ "$listen_port" = "$forwarded_port" ] ||
      not_ready "qBittorrent listens on $listen_port but Gluetun forwards $forwarded_port; the port-forward hook has not applied it yet"
    if [ -n "${STACK_CHECKER_QBT_REPORT:-}" ]; then
      helper write-checker-fragment -- "$STACK_CHECKER_QBT_REPORT" \
        "listen_port=$listen_port" "forwarded_port=$forwarded_port" || :
    fi
    pass "qBittorrent is bound to tun0 and synchronized to Proton's forwarded port"
  else
    if [ -n "${STACK_CHECKER_QBT_REPORT:-}" ]; then
      helper write-checker-fragment -- "$STACK_CHECKER_QBT_REPORT" \
        "listen_port=$listen_port" "forwarded_port=" || :
    fi
    pass "qBittorrent is bound to tun0 with port forwarding disabled"
  fi
}

check_ipv6_egress() {
  # An IPv6-only service: it has no A record, so it can only be reached over IPv6.
  # Set empty to skip the IPv6 egress assertion entirely.
  ipv6_check_url="${IPV6_CHECK_URL-https://api6.ipify.org}"
  [ -z "$ipv6_check_url" ] || require_https_url IPV6_CHECK_URL "$ipv6_check_url"

  # Proton's WireGuard tunnel carries no IPv6, so the normal case is no IPv6 path
  # out at all. Inspect that separately: once such a route exists, a failed
  # external probe is inconclusive rather than evidence that the route is
  # harmless.
  #
  # Ahead of the IPv4 comparison below on purpose, so a namespace with an IPv6
  # path out is judged on that path first; the IPv4 leg is pinned with `-4` and
  # would otherwise say nothing about it.
  ipv6_routes=$(stack_engine_bounded 10 65536 exec "$gluetun_id" ip -6 route show table all 2>/dev/null) ||
    unknown "could not inspect the namespace's IPv6 routes; IPv6 egress was not checked"
  # Every route is examined, not just the default one: a more specific route
  # covering global unicast or NAT64 space carries traffic off the machine with
  # no default entry present. Link-local and ULA routes are not a path out; a
  # plain Podman container already carries fe80::/64 on eth0.
  ipv6_global_routes=$(printf '%s\n' "$ipv6_routes" | helper ipv6-global-routes) ||
    unknown "could not interpret the namespace's IPv6 routes; IPv6 egress was not checked"
  if [ -z "$ipv6_global_routes" ]; then
    pass "the namespace has no IPv6 route to the global internet"
    if [ -z "$ipv6_check_url" ]; then
      report 'SKIP' 'IPv6 egress check disabled by an empty IPV6_CHECK_URL'
    fi
  else
    printf 'NOTE: the namespace has IPv6 routes covering global unicast or NAT64 space:\n%s\n' \
      "$ipv6_global_routes" >&2
    if [ -z "$ipv6_check_url" ]; then
      unknown "IPV6_CHECK_URL is empty despite an IPv6 route to the global internet; IPv6 egress was not checked"
    fi
    if ! ipv6_body=$(namespace_wget 20 64 -6 -T 15 "$ipv6_check_url" 2>/dev/null); then
      unknown "could not reach $ipv6_check_url despite an IPv6 route to the global internet; IPv6 egress was not checked"
    fi
    if ipv6_exit=$(helper canonical-ipv6 -- "$ipv6_body"); then
      if [ "$show_ips" = "1" ]; then
        emergency_shutdown "the namespace reached the IPv6 internet outside the tunnel ($ipv6_exit)"
      else
        emergency_shutdown "the namespace reached the IPv6 internet outside the tunnel"
      fi
    else
      # A body containing ':' is not necessarily an IPv6 address: HTML and
      # error text must remain an unmade check, never a leak verdict.
      unknown "$ipv6_check_url returned an unexpected body; IPv6 egress was not checked"
    fi
  fi
}

# Collects one background address request: its exit status, and its output in
# $egress_body. Callers start the request as a plain command, never through a
# function: the bounded runner ends its child when the checker disappears, which
# it can only notice when the checker itself is its parent process.
egress_result() {
  egress_status=0
  wait "$2" || egress_status=$?
  remaining_egress=''
  for tracked_pid in $egress_pids; do
    [ "$tracked_pid" = "$2" ] || remaining_egress="$remaining_egress $tracked_pid"
  done
  egress_pids=${remaining_egress# }
  egress_body=$(cat "$egress_dir/$1" 2>/dev/null) || egress_body=''
  return "$egress_status"
}

check_ipv4_egress() {
  # IP_CHECK_URL serves the VPN tunnel leg; HOST_IP_CHECK_URL optionally splits
  # the untunneled Mac and VM baseline legs onto a separate endpoint (for
  # example a self-hosted echo server) so no single party sees both real and
  # VPN exit addresses and personal domains never cross the VPN in DNS/TLS SNI.
  # Precedence matches Compose: exported shell variable, then .env, then default.
  if [ "${IP_CHECK_URL+x}" = x ]; then
    ip_check_url=$IP_CHECK_URL
  else
    env_status=0
    ip_check_url=$(helper env-value -- "$env_file" IP_CHECK_URL) || env_status=$?
    case "$env_status" in
      0) ;;
      1) ip_check_url=https://api.ipify.org ;;
      *) unknown "could not read IP_CHECK_URL configuration" ;;
    esac
  fi
  [ -n "$ip_check_url" ] || unknown "IP_CHECK_URL is explicitly empty"
  require_https_url IP_CHECK_URL "$ip_check_url"

  if [ "${HOST_IP_CHECK_URL+x}" = x ]; then
    host_ip_check_url=$HOST_IP_CHECK_URL
  else
    host_env_status=0
    host_ip_check_url=$(helper env-value -- "$env_file" HOST_IP_CHECK_URL) || host_env_status=$?
    case "$host_env_status" in
      0) ;;
      1) host_ip_check_url=$ip_check_url ;;
      *) unknown "could not read HOST_IP_CHECK_URL configuration" ;;
    esac
  fi
  [ -n "$host_ip_check_url" ] || unknown "HOST_IP_CHECK_URL is explicitly empty"
  require_https_url HOST_IP_CHECK_URL "$host_ip_check_url"

  # The comparison below is only sound while both sides are the same address
  # family, so both legs are pinned to IPv4: `curl -4` on the Mac and `wget -4` in
  # the namespace. A dual-stack Mac would otherwise report its IPv6 address
  # against the container's IPv4 one — an equality that can never match,
  # silently degrading the leak backstop to always-pass. Both answers are still
  # parsed as IPv4 literals, so an echo service that misbehaves reads as an unmade
  # check rather than a mismatch.
  # The requests are independent, so they run at the same time and the phase
  # takes as long as the slowest one. The verdicts below keep a fixed order and
  # each is acted on as soon as the addresses it compares are known.
  egress_dir=$(mktemp -d "${TMPDIR:-/tmp}/gluetun-egress.XXXXXX") ||
    unknown "could not create a directory for the address requests"
  checker_tmp_dir=$egress_dir

  # The bounded runner reports the transfer status itself: a partial address from
  # a request that timed out or was rejected is never used.
  if [ "$curl_available" -eq 1 ]; then
    "$stack_python" "$helpers" bounded-output 22 64 curl --disable --noproxy '*' -4 -fsS \
      --proto '=https' --proto-redir '=https' --connect-timeout 10 --max-time 20 \
      -g -- "$host_ip_check_url" >"$egress_dir/host" 8>&- 9>&- &
    host_pid=$!
    egress_pids="$egress_pids $host_pid"
  fi

  "$stack_python" "$helpers" verified-engine 30 64 \
    "$stack_runtime_engine" "$stack_runtime_name" "$stack_runtime_endpoint_value" -- \
    exec "$gluetun_id" timeout -k 2 25 wget --no-config --no-proxy --no-hsts \
    -t 1 --max-redirect=0 -qO- -4 -T 20 "$ip_check_url" >"$egress_dir/vpn" 8>&- 9>&- &
  vpn_pid=$!
  egress_pids="$egress_pids $vpn_pid"

  # The Mac's address is only the right baseline while the container VM leaves
  # through the Mac's own routing. A VM attached straight to the LAN — Colima's
  # bridged network address, for one — bypasses a host VPN, so a leak out of the
  # VM would differ from the Mac's address and pass that comparison. A
  # throwaway container on the engine's default network asks the same echo
  # service from outside the tunnel, and the stack's exit must differ from that
  # too. It reuses the running Gluetun image for its GNU wget, never pulls, and
  # gets no capabilities, mounts, or Compose labels. Even when the Mac baseline is
  # unreachable, still check the VM baseline so a container-VM leak cannot hide.
  engine_unknown=0
  engine_problem=''
  engine_ip=''
  if ! gluetun_image=$(stack_engine_bounded 10 65536 inspect --format '{{.Image}}' "$gluetun_id" 2>/dev/null); then
    engine_problem="could not identify Gluetun's image"
  else
    case "$gluetun_image" in
      ''|-*) engine_problem="Gluetun reported an invalid image" ;;
    esac
  fi
  if [ -z "$engine_problem" ]; then
    vm_cidfile=${STACK_CHECKER_VM_CIDFILE:-$egress_dir/vm.cid}
    rm -f "$vm_cidfile" || unknown "could not prepare the VM probe ID file"
    "$stack_python" "$helpers" verified-engine 30 64 \
      "$stack_runtime_engine" "$stack_runtime_name" "$stack_runtime_endpoint_value" -- \
      run --rm --init --cidfile "$vm_cidfile" --pull=never --cap-drop ALL \
      --security-opt no-new-privileges --read-only --user 65534:65534 \
      --entrypoint timeout "$gluetun_image" -k 2 25 wget --no-config --no-proxy \
      -4 -t 1 --max-redirect=0 --no-hsts -T 20 -qO- "$host_ip_check_url" \
      >"$egress_dir/engine" 2>/dev/null 8>&- 9>&- &
    engine_pid=$!
    egress_pids="$egress_pids $engine_pid"
  fi

  proxy_problem=''
  socks5_problem=''
  if [ "${STACK_CHECKER_PROXY_ENABLED:-0}" = "1" ] &&
    [ "${STACK_CHECKER_PROXY_RUNNING:-false}" = "true" ]; then
    if [ "$curl_available" -eq 0 ]; then
      proxy_problem='curl is not installed; the shared VPN proxy egress check was not made'
    elif ! proxy_curl_cfg=$(helper curl-proxy-config -- "$state_dir" "${STACK_CHECKER_PROXY_PORT:-8888}" 2>/dev/null); then
      proxy_problem='could not load shared VPN proxy credentials; proxy egress was not checked'
    else
      printf '%s' "$proxy_curl_cfg" | "$stack_python" "$helpers" bounded-output 27 64 \
        curl --disable --noproxy '' \
        --config - -4 -fsS --proto '=https' --proto-redir '=https' --max-redirs 0 \
        --connect-timeout 10 --max-time 20 -g -- "$ip_check_url" >"$egress_dir/proxy" 8>&- 9>&- &
      proxy_pid=$!
      egress_pids="$egress_pids $proxy_pid"
    fi
    if [ "${STACK_CHECKER_SOCKS5_ENABLED:-0}" = "1" ]; then
      if [ "$curl_available" -eq 0 ]; then
        socks5_problem='curl is not installed; the SOCKS5h egress check was not made'
      elif ! socks5_curl_cfg=$(helper curl-proxy-config --scheme socks5h -- "$state_dir" "${STACK_CHECKER_SOCKS5_PORT:-1080}" 2>/dev/null); then
        socks5_problem='could not load SOCKS5h proxy credentials; SOCKS5h egress was not checked'
      else
        printf '%s' "$socks5_curl_cfg" | "$stack_python" "$helpers" bounded-output 27 64 \
          curl --disable --noproxy '' \
          --config - -4 -fsS --proto '=https' --proto-redir '=https' --max-redirs 0 \
          --connect-timeout 10 --max-time 20 -g -- "$ip_check_url" >"$egress_dir/socks5" 8>&- 9>&- &
        socks5_pid=$!
        egress_pids="$egress_pids $socks5_pid"
      fi
    fi
  fi

  host_unknown=0
  host_ip=''
  if [ "$curl_available" -eq 0 ]; then
    report 'UNKNOWN' 'curl is not installed; the host public-IP comparison was not made'
    host_unknown=1
  elif ! egress_result host "$host_pid"; then
    report 'UNKNOWN' 'could not complete the IPv4 request from the Mac; the host public-IP comparison was not made'
    host_unknown=1
  elif ! host_ip=$(helper canonical-ipv4 -- "$egress_body"); then
    report 'UNKNOWN' '%s did not answer the Mac with an unambiguous IPv4 address; the host public-IP comparison was not made' \
      "$host_ip_check_url"
    host_unknown=1
  fi

  egress_result vpn "$vpn_pid" ||
    unknown "could not complete the IPv4 request through Gluetun; the public-IP comparison was not made"
  vpn_ip=$(helper canonical-ipv4 -- "$egress_body") ||
    unknown "$ip_check_url answered Gluetun with an ambiguous or non-IPv4 address; the public-IP comparison was not made"
  if [ "$host_unknown" -eq 0 ]; then
    if [ "$host_ip" = "$vpn_ip" ]; then
      if [ "$show_ips" = "1" ]; then
        emergency_shutdown "the VPN exit address equals the Mac's public address ($vpn_ip)"
      else
        emergency_shutdown "the VPN exit address equals the Mac's public address"
      fi
    fi
    pass "DNS and HTTPS work through Gluetun and the VPN exit differs from the host"
  fi

  if [ -n "$engine_problem" ]; then
    report 'UNKNOWN' "%s; the container VM's own public address was not compared" "$engine_problem"
    engine_unknown=1
  else
    if ! egress_result engine "$engine_pid"; then
      if [ -s "$vm_cidfile" ]; then
        vm_cid=$(cat "$vm_cidfile" 2>/dev/null || :)
        case "$vm_cid" in
          ''|-*|*[!A-Za-z0-9_.-]*) ;;
          *)
            if [ "${#vm_cid}" -le 128 ]; then
              stack_emergency_engine rm -f "$vm_cid" >/dev/null 2>&1 || :
            fi
            ;;
        esac
      fi
      report 'UNKNOWN' "could not complete the IPv4 request from the container VM outside the tunnel; its own public address was not compared"
      engine_unknown=1
    elif ! engine_ip=$(helper canonical-ipv4 -- "$egress_body"); then
      report 'UNKNOWN' "%s did not answer the container VM with an unambiguous IPv4 address; its own public address was not compared" \
        "$host_ip_check_url"
      engine_unknown=1
    fi
    rm -f "$vm_cidfile" || :
  fi
  if [ "$engine_unknown" -eq 0 ]; then
    if [ "$engine_ip" = "$vpn_ip" ]; then
      if [ "$show_ips" = "1" ]; then
        emergency_shutdown "the VPN exit address equals the container VM's own public address ($vpn_ip)"
      else
        emergency_shutdown "the VPN exit address equals the container VM's own public address"
      fi
    fi
    pass "the VPN exit also differs from the container VM's own public address"
  fi
  proxy_egress_unknown=0
  proxy_egress_ok=0
  socks5_egress_ok=0
  if [ "${STACK_CHECKER_PROXY_ENABLED:-0}" = "1" ] &&
    [ "${STACK_CHECKER_PROXY_RUNNING:-false}" = "true" ]; then
    if [ -n "$proxy_problem" ]; then
      report 'UNKNOWN' '%s' "$proxy_problem"
      proxy_egress_unknown=1
    elif ! egress_result proxy "$proxy_pid"; then
      report 'UNKNOWN' 'could not complete the HTTPS IPv4 request through the shared VPN proxy'
      proxy_egress_unknown=1
    elif ! proxy_ip=$(helper canonical-ipv4 -- "$egress_body"); then
      report 'UNKNOWN' '%s did not answer through the shared VPN proxy with an unambiguous IPv4 address' \
        "$ip_check_url"
      proxy_egress_unknown=1
    else
      if [ "$host_unknown" -eq 0 ] && [ "$proxy_ip" = "$host_ip" ]; then
        if [ "$show_ips" = "1" ]; then
          emergency_shutdown "the shared VPN proxy exit address equals the Mac's public address ($proxy_ip)"
        else
          emergency_shutdown "the shared VPN proxy exit address equals the Mac's public address"
        fi
      fi
      if [ "$engine_unknown" -eq 0 ] && [ "$proxy_ip" = "$engine_ip" ]; then
        if [ "$show_ips" = "1" ]; then
          emergency_shutdown "the shared VPN proxy exit address equals the container VM's own public address ($proxy_ip)"
        else
          emergency_shutdown "the shared VPN proxy exit address equals the container VM's own public address"
        fi
      fi
      if [ "$proxy_ip" != "$vpn_ip" ]; then
        fail "the shared VPN proxy exited via a different public address than Gluetun"
      fi
      proxy_egress_ok=1
      pass "the shared VPN proxy routes HTTPS traffic through Gluetun's VPN exit"
    fi

    if [ "${STACK_CHECKER_SOCKS5_ENABLED:-0}" = "1" ]; then
      if [ -n "$socks5_problem" ]; then
        report 'UNKNOWN' '%s' "$socks5_problem"
        proxy_egress_unknown=1
      elif ! egress_result socks5 "$socks5_pid"; then
        report 'UNKNOWN' 'could not complete the HTTPS IPv4 request through the SOCKS5h listener'
        proxy_egress_unknown=1
      elif ! socks5_ip=$(helper canonical-ipv4 -- "$egress_body"); then
        report 'UNKNOWN' '%s did not answer through the SOCKS5h listener with an unambiguous IPv4 address' \
          "$ip_check_url"
        proxy_egress_unknown=1
      else
        if [ "$host_unknown" -eq 0 ] && [ "$socks5_ip" = "$host_ip" ]; then
          if [ "$show_ips" = "1" ]; then
            emergency_shutdown "the SOCKS5h exit address equals the Mac's public address ($socks5_ip)"
          else
            emergency_shutdown "the SOCKS5h exit address equals the Mac's public address"
          fi
        fi
        if [ "$engine_unknown" -eq 0 ] && [ "$socks5_ip" = "$engine_ip" ]; then
          if [ "$show_ips" = "1" ]; then
            emergency_shutdown "the SOCKS5h exit address equals the container VM's own public address ($socks5_ip)"
          else
            emergency_shutdown "the SOCKS5h exit address equals the container VM's own public address"
          fi
        fi
        if [ "$socks5_ip" != "$vpn_ip" ]; then
          fail "the SOCKS5h listener exited via a different public address than Gluetun"
        fi
        socks5_egress_ok=1
        pass "the SOCKS5h listener routes HTTPS traffic through Gluetun's VPN exit"
      fi
    fi
  fi

  if [ "$host_unknown" -ne 0 ] || [ "$engine_unknown" -ne 0 ] || [ "$proxy_egress_unknown" -ne 0 ]; then
    exit 2
  fi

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
    catalog_match=$(helper proton-server -- "$proton_catalog_path" "$vpn_ip" 2>/dev/null) ||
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
      report 'WARN' 'the exit server is in %s, which is not in SERVER_COUNTRIES (%s)' \
        "$proton_country" "$configured_countries"
    fi
  fi

  printf '\nVPN exit IP:       %s\n' "$vpn_ip"
  if [ -n "$proton_server_name" ]; then
    printf 'Proton server:     %s (%s)\n' "$proton_server_name" "$proton_country"
  fi
  geoip_json=''
  if [ ! -r "$geoip_db_path" ]; then
    printf 'Approx. location:  unavailable (no database; run ./update-geoip.sh)\n'
  elif geoip_both=$("$stack_python" "$code_dir/lib/geoip-lookup.py" --label-and-json -- "$geoip_db_path" "$vpn_ip" 2>&1); then
    {
      IFS= read -r vpn_location || vpn_location=''
      IFS= read -r geoip_json || geoip_json=''
    } <<EOF
$geoip_both
EOF
    printf 'Approx. location:  %s (DB-IP Lite)\n' "$vpn_location"
  else
    printf 'Approx. location:  unavailable (%s)\n' "$geoip_both"
  fi
  if [ -n "${STACK_CHECKER_IPV4_REPORT:-}" ]; then
    helper write-checker-fragment -- "$STACK_CHECKER_IPV4_REPORT" \
      "exit_ip=$vpn_ip" \
      "proton_country=$proton_country" \
      "proton_server_name=$proton_server_name" \
      "geoip_json=$geoip_json" \
      "proxy_reachable=$proxy_egress_ok" \
      "socks5_reachable=$socks5_egress_ok" || :
  fi
  if [ "$show_ips" = "1" ]; then
    printf 'Host public IP:    %s\n' "$host_ip"
    printf 'VM public IP:      %s\n' "$engine_ip"
  fi
}

if [ "${STACK_CHECKER_PHASE:-}" = "prepare" ]; then
  check_prepare
  exit 0
fi
if [ "${STACK_CHECKER_PHASE:-}" = "qbittorrent" ]; then
  [ -n "${stack_runtime_engine:-}" ] ||
    stack_runtime_init || unknown 'could not resolve the selected container runtime'
  check_qbittorrent
  exit 0
fi
if [ "${STACK_CHECKER_PHASE:-}" = "ipv6" ]; then
  [ -n "${stack_runtime_engine:-}" ] ||
    stack_runtime_init || unknown 'could not resolve the selected container runtime'
  check_ipv6_egress
  exit 0
fi
if [ "${STACK_CHECKER_PHASE:-}" = "ipv4" ]; then
  [ -n "${stack_runtime_engine:-}" ] ||
    stack_runtime_init || unknown 'could not resolve the selected container runtime'
  check_ipv4_egress
  exit 0
fi

run_checker_worker() {
  if [ "$code_dir" = "$state_dir" ]; then
    exec "$stack_python" "$helpers" checker-worker "$code_dir" "$1"
  else
    exec "$stack_python" "$helpers" checker-worker --state-dir "$state_dir" "$code_dir" "$1"
  fi
}

# A phase killed by a signal, or one that could not start, made no observation.
# Statuses outside the documented 0-5 therefore count as an unmade check.
normalize_check_status() {
  case "$1" in
    [0-5]) printf '%s\n' "$1" ;;
    *) printf '2\n' ;;
  esac
}

finish_checker() {
  finish_code=$1
  # Always after the verdict and any emergency stop, and never able to change it.
  # Startup polls until the stack settles, so its interim results are not kept.
  finish_history=$state_dir
  case "${STACK_CHECK_TRIGGER:-}:$finish_code" in
    startup:2|startup:5) finish_history='' ;;
  esac
  # The monitor records its own leaks; for any other caller the record is made here.
  finish_monitored=${STACK_CHECKER_REPORT_FILE:+1}
  [ "${STACK_CHECK_TRIGGER:-}" != "startup" ] || finish_monitored=''
  if [ -n "${STACK_CHECKER_REPORT_FILE:-}" ] || [ -n "$finish_history" ]; then
    helper write-checker-report \
      --report "${STACK_CHECKER_REPORT_FILE:-$checker_tmp_dir/report.json}" \
      --exit-code "$finish_code" \
      --vpn-mode "${detected_vpn_mode:-}" \
      --qbt-report "${checker_qbt_report_file:-}" \
      --ipv4-report "${checker_ipv4_report_file:-}" \
      --http-failed "${http_failed:-0}" --http-unknown "${http_unknown:-0}" \
      --stack-profile "${STACK_CHECKER_PROFILE:-full}" \
      --proxy-enabled "${STACK_CHECKER_PROXY_ENABLED:-0}" \
      --proxy-port "${STACK_CHECKER_PROXY_PORT:-8888}" \
      --proxy-failed "${proxy_failed:-0}" --proxy-unknown "${proxy_unknown:-0}" \
      --tracker-mode "${STACK_CHECKER_TRACKER_MODE:-public}" \
      --socks5-enabled "${STACK_CHECKER_SOCKS5_ENABLED:-0}" \
      --socks5-port "${STACK_CHECKER_SOCKS5_PORT:-1080}" \
      --socks5-failed "${socks5_failed:-0}" --socks5-unknown "${socks5_unknown:-0}" \
      --results "$checker_results_file" \
      --history "$finish_history" --trigger "${STACK_CHECK_TRIGGER:-}" \
      --monitored "$finish_monitored" --code-dir "$code_dir" \
      >/dev/null 2>&1 || :
  fi
  exit "$finish_code"
}

# Run all four phases in private worker process groups so signals abort stalled
# foreground engine/network calls at once without touching pipeline peers.
raw_checker_tmp_dir=$(mktemp -d "${TMPDIR:-/tmp}/gluetun-checker.XXXXXX") ||
  unknown "could not create a temporary checker state file"
checker_tmp_dir=$(cd -- "$raw_checker_tmp_dir" && pwd -P) || {
  rm -rf -- "$raw_checker_tmp_dir" || :
  unknown "could not create a temporary checker state file"
}
checker_state_file="$checker_tmp_dir/state"
checker_vm_cid_file="$checker_tmp_dir/vm.cid"
checker_qbt_report_file="$checker_tmp_dir/qbt.json"
checker_ipv4_report_file="$checker_tmp_dir/ipv4.json"
checker_results_file="$checker_tmp_dir/results"
export STACK_CHECKER_RESULTS_FILE="$checker_results_file"

prepare_status=0
STACK_CHECKER_STATE_FILE="$checker_state_file" run_checker_worker prepare &
active_check_pid=$!
wait "$active_check_pid" || prepare_status=$(normalize_check_status "$?")
active_check_pid=''
if [ "$prepare_status" -ne 0 ]; then
  finish_checker "$prepare_status"
fi

checker_state_lines=$(helper checker-state-read -- "$checker_state_file" \
  gluetun_id qbt_id sync_id detected_vpn_mode http_unknown http_failed \
  configured_countries stack_runtime_engine stack_runtime_name \
  stack_runtime_endpoint_value stack_runtime_json stack_runtime_identity \
  qbt_running prepare_not_ready stack_profile stack_proxy_enabled \
  stack_proxy_port proxy_id proxy_running proxy_unknown proxy_failed \
  socks5_unknown socks5_failed stack_tracker_mode stack_trackers_sync_enabled \
  stack_wireguard_mtu stack_socks5_enabled stack_socks5_port) ||
  unknown "could not read the checker state file"
read_checker_state() {
  IFS= read -r gluetun_id || return 2
  IFS= read -r qbt_id || return 2
  IFS= read -r sync_id || return 2
  IFS= read -r detected_vpn_mode || return 2
  IFS= read -r http_unknown || return 2
  IFS= read -r http_failed || return 2
  IFS= read -r configured_countries || return 2
  IFS= read -r stack_runtime_engine || return 2
  IFS= read -r stack_runtime_name || return 2
  IFS= read -r stack_runtime_endpoint_value || return 2
  IFS= read -r stack_runtime_json || return 2
  IFS= read -r stack_runtime_identity || return 2
  IFS= read -r STACK_CHECKER_QBT_RUNNING || return 2
  IFS= read -r prepare_not_ready || return 2
  IFS= read -r STACK_CHECKER_PROFILE || return 2
  IFS= read -r STACK_CHECKER_PROXY_ENABLED || return 2
  IFS= read -r STACK_CHECKER_PROXY_PORT || return 2
  IFS= read -r proxy_id || return 2
  IFS= read -r STACK_CHECKER_PROXY_RUNNING || return 2
  IFS= read -r proxy_unknown || return 2
  IFS= read -r proxy_failed || proxy_failed=0
  IFS= read -r socks5_unknown || socks5_unknown=0
  IFS= read -r socks5_failed || socks5_failed=0
  IFS= read -r STACK_CHECKER_TRACKER_MODE || STACK_CHECKER_TRACKER_MODE=public
  IFS= read -r STACK_CHECKER_TRACKERS_SYNC_ENABLED || STACK_CHECKER_TRACKERS_SYNC_ENABLED=1
  IFS= read -r STACK_CHECKER_WIREGUARD_MTU || STACK_CHECKER_WIREGUARD_MTU=''
  IFS= read -r STACK_CHECKER_SOCKS5_ENABLED || STACK_CHECKER_SOCKS5_ENABLED=0
  IFS= read -r STACK_CHECKER_SOCKS5_PORT || STACK_CHECKER_SOCKS5_PORT=1080
}
read_checker_state <<EOF || unknown "could not read the checker state file"
$checker_state_lines
EOF
STACK_RUNTIME_TARGET=$stack_runtime_json
STACK_RUNTIME_PROJECT=$state_dir
rm -f "$checker_state_file" || unknown "could not remove the checker state file"
checker_state_file=''
export gluetun_id qbt_id sync_id proxy_id detected_vpn_mode configured_countries curl_available \
  stack_runtime_engine stack_runtime_name stack_runtime_endpoint_value stack_runtime_json \
  stack_runtime_identity \
  STACK_RUNTIME_TARGET STACK_RUNTIME_PROJECT STACK_CHECKER_QBT_RUNNING \
  STACK_CHECKER_PROFILE STACK_CHECKER_PROXY_ENABLED STACK_CHECKER_PROXY_PORT \
  STACK_CHECKER_PROXY_RUNNING STACK_CHECKER_TRACKER_MODE \
  STACK_CHECKER_TRACKERS_SYNC_ENABLED STACK_CHECKER_WIREGUARD_MTU \
  STACK_CHECKER_SOCKS5_ENABLED STACK_CHECKER_SOCKS5_PORT \
  STACK_CHECKER_VM_CIDFILE="$checker_vm_cid_file"

# STACK_CHECK_FAIL_FAST=1 comes from callers that stop the stack on exit 1. For
# them the address checks could not change the outcome, only delay the stop. A
# check run by hand continues, because only a confirmed leak stops the stack there.
fail_fast() {
  [ "${STACK_CHECK_FAIL_FAST:-0}" != "1" ] || finish_checker 1
}

if [ "$http_failed" -ne 0 ] || [ "$proxy_failed" -ne 0 ]; then
  fail_fast
fi

qbt_status=0
STACK_CHECKER_QBT_REPORT="$checker_qbt_report_file" run_checker_worker qbittorrent &
active_check_pid=$!
wait "$active_check_pid" || qbt_status=$(normalize_check_status "$?")
active_check_pid=''

[ "$qbt_status" -ne 1 ] || fail_fast

ipv6_status=0
run_checker_worker ipv6 &
active_check_pid=$!
wait "$active_check_pid" || ipv6_status=$(normalize_check_status "$?")
active_check_pid=''
case "$ipv6_status" in 3|4) finish_checker "$ipv6_status" ;; esac

ipv4_status=0
STACK_CHECKER_IPV4_REPORT="$checker_ipv4_report_file" run_checker_worker ipv4 &
active_check_pid=$!
wait "$active_check_pid" || ipv4_status=$(normalize_check_status "$?")
active_check_pid=''
case "$ipv4_status" in 3|4) finish_checker "$ipv4_status" ;; esac
if [ "$http_failed" -ne 0 ] || [ "$proxy_failed" -ne 0 ] ||
  [ "$qbt_status" -eq 1 ] || [ "$ipv4_status" -eq 1 ]; then
  finish_checker 1
fi
if [ -n "$prepare_not_ready" ]; then
  report 'NOT READY' '%s' "$prepare_not_ready"
  finish_checker 5
fi
if [ "$qbt_status" -eq 5 ]; then
  finish_checker 5
fi
if [ "$qbt_status" -ne 0 ] || [ "$http_unknown" -ne 0 ] || [ "$proxy_unknown" -ne 0 ] ||
  [ "$ipv6_status" -ne 0 ] || [ "$ipv4_status" -ne 0 ]; then
  finish_checker 2
fi
finish_checker 0
