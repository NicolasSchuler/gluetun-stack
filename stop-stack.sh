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

# Published host ports checked on teardown.
webui_address=127.0.0.1:8080

# Reverse dependency order for fallback label sweeps across all possible
# profiles and overlays: cut proxy access first, stop qBittorrent and tracker
# sync before dropping the WireGuard tunnel.
all_services='vpn-proxy trackers-sync qbittorrent gluetun'
services='trackers-sync qbittorrent gluetun'

# Compose providers disagree on the key they label a project with, so both are
# swept when looking for anything the teardown left behind.
project_label_keys='com.docker.compose.project io.podman.compose.project'

teardown_failed=0
unclean_exit=0
captured=''

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

pass() {
  printf 'PASS: %s\n' "$*"
}

warn() {
  printf 'WARN: %s\n' "$*" >&2
}

# A verification that says the stack is not fully torn down. It records the
# verdict instead of exiting so that one leftover cannot hide another.
check_failed() {
  printf 'FAIL: %s\n' "$*" >&2
  teardown_failed=1
}

# The stack is down, but a service did not get there on its own terms.
unclean() {
  printf 'WARN: %s\n' "$*" >&2
  unclean_exit=1
}

usage() {
  printf 'Usage: %s [--timeout SECONDS] [--runtime docker --context NAME | --runtime podman [--connection NAME]]\n' \
    "${GLUETUN_STACK_PROG:-${0##*/}}"
  printf '\nStop the stack and verify that nothing is left running. qBittorrent gets up to\n'
  printf '30 minutes to finish cleanly; --timeout 0 stops everything at once.\n\n'
  printf '  --timeout SECONDS  graceful window per service, overriding the\n'
  printf '                     stop_grace_period in compose.yaml\n'
  printf '  --runtime ...      only when .runtime.json is missing: the target the\n'
  printf '                     stack was started on; must match a saved record\n'
  printf '\nExit status: 0 stopped and verified, 2 stopped but a service did not exit\n'
  printf 'cleanly, 1 not verified as stopped.\n'
}

# Compose owns the mapping from service name to container. `-a` keeps already
# stopped containers in view, so a half-stopped stack is still cleaned up and
# still verified.
compose_ids() {
  stack_compose_bounded 15 262144 "$state_dir/.env" ps -aq "$@" 2>/dev/null
}

# The fallback when Compose cannot render the project at all — a missing or
# broken .env must not make a running stack impossible to stop. Both label
# families are asked, as in the sweeps below.
labelled_service_containers() {
  service_ids=''
  for key in $project_label_keys; do
    prefix=${key%.project}
    label_result=$(stack_engine_bounded 10 262144 ps -a --filter "label=$prefix.project=$stack_project_name" \
      --filter "label=$prefix.service=$1" --format '{{.ID}}' 2>/dev/null) || return 1
    service_ids="$service_ids
$label_result"
  done
  printf '%s\n' "$service_ids" | sed '/^$/d' | sort -u
}

labelled_containers() {
  labelled_ids=''
  for key in $project_label_keys; do
    label_result=$(stack_engine_bounded 10 262144 ps -a --filter "label=$key=$1" --format '{{.ID}}' 2>/dev/null) || return 1
    labelled_ids="$labelled_ids
$label_result"
  done
  printf '%s\n' "$labelled_ids" | sed '/^$/d' | sort -u
}

labelled_networks() {
  labelled_names=''
  for key in $project_label_keys; do
    label_result=$(stack_engine_bounded 10 262144 network ls --filter "label=$key=$1" --format '{{.Name}}' 2>/dev/null) || return 1
    labelled_names="$labelled_names
$label_result"
  done
  printf '%s\n' "$labelled_names" | sed '/^$/d' | sort -u
}

# Compose down takes the container logs with it, so whatever explains
# an unexpected exit has to be shown before that happens.
show_final_logs() {
  logs=$(stack_engine_bounded 5 16384 logs --tail 20 "$2" 2>&1) || logs=''
  [ -n "$logs" ] || return 0
  sanitized_logs=$(printf '%s\n' "$logs" | stack_runtime_helper sanitize-lines --annotate-benign 2>/dev/null) ||
    sanitized_logs=''
  [ -n "$sanitized_logs" ] || return 0
  printf 'Last log lines from %s:\n' "$1" >&2
  printf '%s\n' "$sanitized_logs" | sed 's/^/  /' >&2
}

stop_service() {
  service=$1
  id=$2

  inspect_line=$(stack_engine_bounded 10 262144 inspect --format \
    '{{.State.Status}}|{{.State.ExitCode}}|{{.Config.StopTimeout}}' "$id" 2>/dev/null) ||
    inspect_line='unknown||'
  IFS='|' read -r state initial_exit detected_grace <<EOF
$inspect_line
EOF
  [ -n "$state" ] || state=unknown
  case "$state" in
    exited|stopped|created|dead)
      pass "$service was already stopped"
      # Whatever stopped it — a crash, or the monitor's immediate stop before
      # this teardown — Compose down below still takes the logs with it.
      case "$initial_exit" in
        ''|0|143) ;;
        *) show_final_logs "$service" "$id" ;;
      esac
      return 0
      ;;
  esac

  grace=$stop_timeout
  if [ -z "$grace" ]; then
    # Compose writes each service's stop_grace_period onto its container, so
    # asking the container keeps that window defined in compose.yaml alone.
    grace=$detected_grace
    case "$grace" in
      ''|*[!0-9]*|0*) grace=10 ;;
    esac
  fi

  printf 'Stopping %s (up to %ss for a graceful exit)...\n' "$service" "$grace"
  # Recorded rather than raised: the remaining services still have to be
  # stopped, and an abandoned teardown would leave the tunnel up for nothing.
  if ! stack_stop "$grace" "$id" >/dev/null; then
    check_failed "could not stop $service; retry with \`./stop-stack.sh --timeout 0\`"
    return 0
  fi

  status=$(stack_engine_bounded 10 262144 inspect --format '{{.State.ExitCode}}' "$id" 2>/dev/null) || status=''
  case "$status" in
    0|143)
      # 143 is the conventional 128+SIGTERM status; the tracker synchronizer
      # reports it deliberately from its own TERM handler.
      pass "$service exited cleanly (status $status)"
      ;;
    137)
      message="$service ignored SIGTERM for ${grace}s and had to be killed"
      [ "$service" != qbittorrent ] ||
        message="$message; its session state may not have been written"
      unclean "$message"
      show_final_logs "$service" "$id"
      ;;
    *)
      unclean "$service exited with status ${status:-unknown}"
      show_final_logs "$service" "$id"
      ;;
  esac
}

verify_containers_removed() {
  remaining=''
  if [ "$compose_usable" -eq 1 ]; then
    remaining=$(compose_ids) || {
      check_failed "Compose could not confirm the teardown; inspect \`./stack-compose.sh ps -a\`"
      remaining=''
    }
  fi
  stragglers=$(labelled_containers "$stack_project_name") || {
    check_failed "could not enumerate project-labelled containers; teardown is unverified"
    return 0
  }

  leftovers=$(printf '%s\n%s\n' "$remaining" "$stragglers" | sed '/^[[:space:]]*$/d' | sort -u)
  if [ -n "$leftovers" ]; then
    check_failed "containers from this project still exist; retry \`./stop-stack.sh --timeout 0\`"
    printf '%s\n' "$leftovers" | sed 's/^/  /' >&2
    return 0
  fi
  pass "no container from this project remains"
}

verify_network_removed() {
  networks=$(labelled_networks "$stack_project_name") || {
    check_failed "could not enumerate project-labelled networks; teardown is unverified"
    return 0
  }
  if [ -n "$networks" ]; then
    # Harmless on its own: an empty network carries no traffic. It is still
    # reported, because the teardown was supposed to remove it.
    warn "this project's network was not removed"
    printf '%s\n' "$networks" | sed 's/^/  /' >&2
    case "$networks" in
      *gluetun-vpn-clients*)
        printf 'NOTE: gluetun-vpn-clients is an internal-only network; external containers still attached to it have no internet route while the stack is down\n' >&2
        ;;
    esac
    return 0
  fi
  pass "the project network is gone"
}

verify_port_released() {
  probe_address=$1
  if ! command -v curl >/dev/null 2>&1; then
    check_failed "curl is not installed, so $probe_address could not be probed"
    return 0
  fi

  # Podman hands the published port back a moment after the container is gone,
  # so a single immediate probe can still find it bound.
  attempt=1
  while :; do
    probe_status=0
    curl --disable --noproxy '*' -s -o /dev/null --connect-timeout 5 --max-time 5 \
      "http://$probe_address/" || probe_status=$?
    case "$probe_status" in
      7)
        pass "nothing is listening on $probe_address"
        return 0
        ;;
      0|52|56)
        if [ "$attempt" -ge 5 ]; then
          break
        fi
        ;;
      *)
        check_failed "could not probe $probe_address (curl exit status $probe_status)"
        return 0
        ;;
    esac
    attempt=$((attempt + 1))
    sleep 1
  done
  if [ "$probe_status" -eq 0 ]; then
    check_failed "something still answers on $probe_address"
  else
    check_failed "could not probe $probe_address (curl exit status $probe_status)"
  fi
}

verify_published_ports_released() {
  if [ "$stack_profile" = "full" ]; then
    verify_port_released "$webui_address"
  fi
  if [ "$stack_proxy_enabled" = "1" ]; then
    verify_port_released "127.0.0.1:$stack_proxy_port"
    if [ "$stack_socks5_enabled" = "1" ]; then
      verify_port_released "127.0.0.1:$stack_socks5_port"
    fi
  fi
}

validate_timeout() {
  case "$1" in
    ''|*[!0-9]*|0?*) fail "--timeout takes a whole number of seconds" ;;
  esac
}

stop_timeout=''
requested_runtime=''
requested_context=''
requested_connection=''
while [ "$#" -gt 0 ]; do
  case "$1" in
    --timeout)
      [ "$#" -ge 2 ] || fail "--timeout takes a whole number of seconds"
      shift
      validate_timeout "$1"
      stop_timeout=$1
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
    --timeout=*)
      validate_timeout "${1#--timeout=}"
      stop_timeout=${1#--timeout=}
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

[ -r "$code_dir/lib/monitor-lock.sh" ] || fail "$code_dir/lib/monitor-lock.sh is missing or unreadable"
# shellcheck source=lib/monitor-lock.sh
. "$code_dir/lib/monitor-lock.sh"

# Target selection is independent of .env and must be known before shutdown.
# An explicit target only replaces a lost record. It is never saved, and it may
# not redirect a stop away from a saved target, which would report a stack
# still running there as stopped.
stack_runtime_request_name "$requested_runtime" "$requested_context" "$requested_connection" ||
  fail 'invalid runtime selection'
stack_runtime_init "$requested_runtime" "$stack_request_name" ||
  fail 'could not resolve the saved container runtime'
if [ -n "$requested_runtime" ]; then
  [ -z "$stack_runtime_previous" ] || [ "$stack_runtime_previous" = "$stack_runtime_json" ] ||
    fail 'the explicit target differs from the saved .runtime.json; omit --runtime to stop the saved target'
  [ -n "$stack_runtime_previous" ] ||
    warn "no saved runtime record; stopping the explicitly selected $stack_runtime_engine target $stack_runtime_name"
fi
stack_runtime_preflight || fail 'could not validate the selected container runtime'

# The stack monitor reacts to container events by running the live check, so it
# must not observe — or react to — the half-torn-down states produced below. It
# goes down before the first container does. The lock is only a hint: the
# recorded pid is confirmed to still be *that* monitor before anything is
# signalled, so a recycled pid belonging to an unrelated process is left alone.
# The containers must be enumerable — through Compose, or through their labels
# when Compose cannot render the project — before the monitor goes down.
# Otherwise a transient engine failure could turn a running stack into an
# unwatched one.
compose_usable=1
if stack_resolve_topology "$state_dir/.env" 2>/dev/null; then
  if [ "$stack_profile" = "vpn-only" ]; then
    services='vpn-proxy gluetun'
  else
    services='gluetun'
    services="qbittorrent $services"
    [ "$stack_trackers_sync_enabled" != "1" ] || services="trackers-sync $services"
    [ "$stack_proxy_enabled" != "1" ] || services="vpn-proxy $services"
  fi
else
  warn "Compose could not render this project (check compose.yaml and .env); finding its containers by label instead"
  compose_usable=0
  services=$all_services
fi

for service in $services; do
  if [ "$compose_usable" -eq 1 ] && ! ids=$(compose_ids "$service"); then
    warn "Compose could not render this project (check compose.yaml and .env); finding its containers by label instead"
    compose_usable=0
  fi
  if [ "$compose_usable" -eq 0 ]; then
    ids=$(labelled_service_containers "$service") ||
      fail "neither Compose nor the project labels could be read; is the selected container runtime running?"
  fi
  if [ -z "$ids" ]; then
    pass "$service has no container"
    continue
  fi
  for id in $ids; do
    captured="$captured $service:$id"
  done
done
# If Compose succeeded on a subset profile/overlay, still capture any leftover
# containers from another profile (for example vpn-proxy after disabling proxy).
if [ "$compose_usable" -eq 1 ]; then
  extra_captured=''
  for extra_service in $all_services; do
    case " $services " in
      *" $extra_service "*) continue ;;
    esac
    extra_ids=$(labelled_service_containers "$extra_service" 2>/dev/null) || extra_ids=''
    for id in $extra_ids; do
      extra_captured="$extra_captured $extra_service:$id"
    done
  done
  [ -z "$extra_captured" ] || captured="$extra_captured$captured"
fi

monitor_stop || fail "could not stop the stack monitor before teardown"

for pair in $captured; do
  stop_service "${pair%%:*}" "${pair#*:}"
done

for pair in $captured; do
  case "$pair" in gluetun:*) stack_save_gluetun_log "${pair#*:}" ;; esac
done

printf '\nRemoving the stack containers and network...\n'
set -- down --remove-orphans
[ -z "$stop_timeout" ] || set -- "$@" --timeout "$stop_timeout"
force_remove_container() {
  if ! stack_engine_bounded 10 65536 rm --force "$2" >/dev/null 2>&1; then
    if stack_engine_bounded 10 262144 inspect "$2" >/dev/null 2>&1; then
      check_failed "$1"
    fi
  fi
}

remove_project() {
  if [ "$stop_timeout" = 0 ]; then
    stack_compose_bounded 15 262144 "$state_dir/.env" "$@"
  else
    stack_compose "$state_dir/.env" "$@"
  fi
}

if [ "$compose_usable" -eq 0 ] || ! remove_project "$@"; then
  warn "Compose removal is unavailable or did not complete; removing the stopped containers directly"
  for pair in $captured; do
    force_remove_container "could not remove the ${pair%%:*} container" "${pair#*:}"
  done
  if orphan_ids=$(labelled_containers "$stack_project_name"); then
    for orphan_id in $orphan_ids; do
      force_remove_container "could not remove leftover project container $orphan_id" "$orphan_id"
    done
  else
    check_failed "could not enumerate project-labelled containers for fallback removal"
  fi
  if orphan_networks=$(labelled_networks "$stack_project_name"); then
    for orphan_network in $orphan_networks; do
      stack_engine_bounded 10 262144 network rm "$orphan_network" >/dev/null 2>&1 || :
    done
  fi
fi

printf '\nVerifying the shutdown...\n'
verify_containers_removed
verify_network_removed
verify_published_ports_released

stop_requester=${STACK_STOP_REASON:-command}
[ -z "${STACK_MONITOR_PID:-}" ] || stop_requester=monitor
if [ "$teardown_failed" -eq 1 ]; then
  stack_journal stop exit=1 "by=$stop_requester"
  fail "the stack is not fully torn down"
fi
stack_journal stop "exit=$((unclean_exit * 2))" "by=$stop_requester"
# A leak whose emergency stop had failed is now known to be down.
stack_runtime_helper confirm-leak-stopped -- "$state_dir" >/dev/null 2>&1 || :
if [ "$unclean_exit" -eq 1 ]; then
  printf 'WARN: the stack is stopped and removed, but not every service exited cleanly\n' >&2
  exit 2
fi
pass "stack stopped, removed, and verified"
