#!/bin/sh

set -eu

CDPATH=
project_dir=$(cd -- "$(dirname -- "$0")" && pwd)
cd "$project_dir"

# The single host port compose.yaml publishes. check-connection.sh asserts it
# stays loopback-only while the stack runs; a stopped stack has to give it back.
webui_address=127.0.0.1:8080

# Reverse dependency order. qBittorrent and the synchronizer share Gluetun's
# network namespace, so both have to be gone before the tunnel is: stopping
# qBittorrent first is what lets its "stopped" tracker announcements still leave
# through the VPN instead of failing on an interface that no longer exists.
services='trackers-sync qbittorrent gluetun'

# Compose providers disagree on the key they label a project with, so both are
# swept when looking for anything the teardown left behind.
project_label_keys='com.docker.compose.project io.podman.compose.project'

teardown_failed=0
unclean_exit=0
project_name=''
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
  printf 'Usage: %s [--timeout SECONDS]\n' "${0##*/}"
  printf '  --timeout SECONDS  graceful window per service, overriding the\n'
  printf '                     stop_grace_period in compose.yaml\n'
}

# Compose owns the mapping from service name to container. `-a` keeps already
# stopped containers in view, so a half-stopped stack is still cleaned up and
# still verified.
compose_ids() {
  stack_compose "$project_dir/.env" ps -aq "$@" 2>/dev/null
}

# Reads the project name back from a container this run actually handled rather
# than re-deriving it, so the sweeps below look for exactly the label the stack
# was carrying.
container_project() {
  for key in $project_label_keys; do
    value=$(podman inspect --format "{{index .Config.Labels \"$key\"}}" "$1" 2>/dev/null) ||
      value=''
    case "$value" in
      ''|'<no value>') ;;
      *)
        printf '%s\n' "$value"
        return 0
        ;;
    esac
  done
  return 1
}

labelled_containers() {
  for key in $project_label_keys; do
    podman ps -a --filter "label=$key=$1" --format '{{.ID}}' 2>/dev/null || :
  done | sort -u
}

labelled_networks() {
  for key in $project_label_keys; do
    podman network ls --filter "label=$key=$1" --format '{{.Name}}' 2>/dev/null || :
  done | sort -u
}

# `podman compose down` takes the container logs with it, so whatever explains
# an unexpected exit has to be shown before that happens.
show_final_logs() {
  logs=$(podman logs --tail 20 "$2" 2>&1) || logs=''
  [ -n "$logs" ] || return 0
  printf 'Last log lines from %s:\n' "$1" >&2
  printf '%s\n' "$logs" | sed 's/^/  /' >&2
}

stop_service() {
  service=$1
  id=$2

  state=$(podman inspect --format '{{.State.Status}}' "$id" 2>/dev/null) || state=unknown
  if [ "$state" != "running" ]; then
    pass "$service was already stopped"
    return 0
  fi

  grace=$stop_timeout
  if [ -z "$grace" ]; then
    # Compose writes each service's stop_grace_period onto its container, so
    # asking the container keeps that window defined in compose.yaml alone.
    grace=$(podman inspect --format '{{.Config.StopTimeout}}' "$id" 2>/dev/null) || grace=''
    case "$grace" in
      ''|*[!0-9]*) grace=10 ;;
    esac
  fi

  printf 'Stopping %s (up to %ss for a graceful exit)...\n' "$service" "$grace"
  podman stop --time "$grace" "$id" >/dev/null ||
    fail "could not stop $service; retry with \`./stop-stack.sh --timeout 0\`"

  status=$(podman inspect --format '{{.State.ExitCode}}' "$id" 2>/dev/null) || status=''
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
  remaining=$(compose_ids) ||
    fail "Compose could not confirm the teardown; inspect \`podman ps -a\`"
  stragglers=''
  [ -z "$project_name" ] || stragglers=$(labelled_containers "$project_name")

  leftovers=$(printf '%s\n%s\n' "$remaining" "$stragglers" | sed '/^[[:space:]]*$/d' | sort -u)
  if [ -n "$leftovers" ]; then
    check_failed "containers from this project still exist; remove them with \`podman rm --force\`"
    printf '%s\n' "$leftovers" | sed 's/^/  /' >&2
    return 0
  fi
  pass "no container from this project remains"
}

verify_network_removed() {
  [ -n "$project_name" ] || return 0
  networks=$(labelled_networks "$project_name")
  if [ -n "$networks" ]; then
    # Harmless on its own: an empty network carries no traffic. It is still
    # reported, because the teardown was supposed to remove it.
    warn "this project's network was not removed"
    printf '%s\n' "$networks" | sed 's/^/  /' >&2
    return 0
  fi
  pass "the project network is gone"
}

verify_webui_port_released() {
  if ! command -v curl >/dev/null 2>&1; then
    warn "curl is not installed, so $webui_address could not be probed"
    return 0
  fi

  # Podman hands the published port back a moment after the container is gone,
  # so a single immediate probe can still find it bound.
  attempt=1
  while :; do
    probe_status=0
    curl --disable --noproxy '*' -s -o /dev/null --connect-timeout 5 \
      "http://$webui_address/" || probe_status=$?
    case "$probe_status" in
      7)
        pass "nothing is listening on $webui_address"
        return 0
        ;;
      0)
        if [ "$attempt" -ge 5 ]; then
          break
        fi
        ;;
      *)
        warn "could not probe $webui_address (curl exit status $probe_status)"
        return 0
        ;;
    esac
    attempt=$((attempt + 1))
    sleep 1
  done
  check_failed "something still answers on $webui_address"
}

validate_timeout() {
  case "$1" in
    ''|*[!0-9]*) fail "--timeout takes a whole number of seconds" ;;
  esac
}

stop_timeout=''
while [ "$#" -gt 0 ]; do
  case "$1" in
    --timeout)
      [ "$#" -ge 2 ] || fail "--timeout takes a whole number of seconds"
      shift
      validate_timeout "$1"
      stop_timeout=$1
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

command -v podman >/dev/null 2>&1 || fail "podman is not installed or is not on PATH"
[ -r ./stack-compose.sh ] || fail "./stack-compose.sh is missing or unreadable"
. ./stack-compose.sh
[ -r ./monitor-lock.sh ] || fail "./monitor-lock.sh is missing or unreadable"
. ./monitor-lock.sh

# A rootful connection would inspect a different Podman engine, find nothing,
# and report a rootless stack that is still running as stopped.
rootless=$(podman info --format '{{.Host.Security.Rootless}}' 2>/dev/null) ||
  fail "could not inspect the active Podman connection; is the Podman machine running?"
[ "$rootless" = "true" ] ||
  fail "the active Podman connection is rootful; select podman-machine-default"
pass "active Podman connection is rootless"

# The stack monitor reacts to container events by running the live check, so it
# must not observe — or react to — the half-torn-down states produced below. It
# goes down before the first container does. The lock is only a hint: the
# recorded pid is confirmed to still be *that* monitor before anything is
# signalled, so a recycled pid belonging to an unrelated process is left alone.
kill_stack_monitor() {
  [ ! -L "$monitor_state_dir" ] || {
    printf 'FAIL: monitor state must not be a symbolic link\n' >&2
    return 1
  }
  [ -d "$monitor_state_dir" ] || return 0
  python3 ./monitor-files.py "$monitor_state_dir" prepare || return 1

  monitor_pid=$(monitor_lock_holder) || monitor_pid=''
  monitor_is_caller=0
  if [ -n "$monitor_pid" ] && [ "$monitor_pid" = "${STACK_MONITOR_PID:-}" ]; then
    # The monitor is blocked on this call and will release its own lock once it
    # returns; killing it here would lose the log line if teardown fails.
    monitor_is_caller=1
    printf 'The stack monitor started this teardown (pid %s); it stops itself\n' \
      "$monitor_pid"
  elif [ -n "$monitor_pid" ]; then
    printf 'Stopping the stack monitor (pid %s)...\n' "$monitor_pid"
    kill "$monitor_pid" 2>/dev/null || :
    monitor_wait=0
    while [ "$monitor_wait" -lt 10 ] &&
      { monitor_lock_holder >/dev/null || monitor_checker_holder >/dev/null; }; do
      sleep 1
      monitor_wait=$((monitor_wait + 1))
    done
    if monitor_lock_holder >/dev/null || monitor_checker_holder >/dev/null; then
      # A monitor that ignored TERM cannot run its EXIT trap to reap its child.
      # The checker has a separately identity-checked record for precisely this
      # escalation path, so neither process is left to race container teardown.
      monitor_lock_holder >/dev/null && kill -9 "$monitor_pid" 2>/dev/null || :
      if checker_pid=$(monitor_checker_holder); then
        kill -9 "$checker_pid" 2>/dev/null || :
      fi
      sleep 1
    fi
    if monitor_lock_holder >/dev/null || monitor_checker_holder >/dev/null; then
      printf 'FAIL: could not stop the stack monitor and its active checker\n' >&2
      return 1
    fi
    pass "the stack monitor is stopped"
  elif [ -e "$monitor_pid_file" ]; then
    printf 'WARN: %s does not name a running stack monitor; leaving it alone\n' \
      "$monitor_pid_file" >&2
  fi

  # The lock goes; the log stays. It may hold the reason for this very teardown.
  [ "$monitor_is_caller" -eq 1 ] || rm -rf "$monitor_lock_dir"
}
# Compose must be readable before the monitor goes down. Otherwise a transient
# engine failure could turn a running stack into an unwatched one.
for service in $services; do
  id=$(compose_ids "$service") ||
    fail "Compose could not read this project; check compose.yaml and .env"
  if [ -z "$id" ]; then
    pass "$service has no container"
    continue
  fi
  captured="$captured $service:$id"
  [ -n "$project_name" ] || project_name=$(container_project "$id") || project_name=''
done

kill_stack_monitor || fail "could not stop the stack monitor before teardown"

for pair in $captured; do
  stop_service "${pair%%:*}" "${pair#*:}"
done

# With nothing left running there is no container label to read the project name
# from, so fall back to the name compose.yaml declares.
[ -n "$project_name" ] ||
  project_name=$(sed -n 's/^name:[[:space:]]*\([^[:space:]#]*\).*/\1/p' compose.yaml | head -1)

printf '\nRemoving the stack containers and network...\n'
if ! stack_compose "$project_dir/.env" down --remove-orphans; then
  warn "Compose removal did not complete; removing the stopped containers directly"
  for pair in $captured; do
    podman rm --force "${pair#*:}" >/dev/null 2>&1 ||
      check_failed "could not remove the ${pair%%:*} container"
  done
fi

printf '\nVerifying the shutdown...\n'
verify_containers_removed
verify_network_removed
verify_webui_port_released

if [ "$teardown_failed" -eq 1 ]; then
  fail "the stack is not fully torn down"
fi
if [ "$unclean_exit" -eq 1 ]; then
  printf 'WARN: the stack is stopped and removed, but not every service exited cleanly\n' >&2
  exit 2
fi
pass "stack stopped, removed, and verified"
