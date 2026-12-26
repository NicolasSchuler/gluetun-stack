#!/bin/sh

# shellcheck shell=sh
#
# Event-driven watch over a *verified* stack. start-stack.sh spawns this after
# the startup transaction commits and stop-stack.sh stops it before the first
# container goes down, so it never observes — or reacts to — a half-torn-down
# stack. In steady state the monitor itself sends no network probes: local
# triggers (container restarts, health transitions, published-port changes,
# namespace firewall/DNS/route mutations, qBittorrent config flushes, or host
# route/IP changes) run ./check-connection.sh immediately, and a jittered
# backstop check covers anything local state cannot see (while Gluetun's own
# in-tunnel health and public-IP checks continue inside the VPN).

set -eu

usage() {
  printf 'Usage: %s\n' "${GLUETUN_STACK_PROG:-${0##*/}}"
  cat <<'EOF'

Watch the stack and check it again after network changes, sleep, or a reconnect.
Starting the stack already starts this in the background, so you rarely need to
run it yourself. It writes to .monitor/monitor.log in the state directory.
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
      printf 'FAIL: unknown argument: %s\n' "$1" >&2
      exit 1
      ;;
  esac
done

# A monitor outlives startup and must never keep startup's lifecycle lock alive.
if [ "${STACK_MONITOR_LOGGED_PID:-}" != "$$" ]; then
  exec 9>&-
  unset STACK_LIFECYCLE_PID
fi

CDPATH=
code_dir=$(cd -- "$(dirname -- "$0")" && pwd)
project_dir=$code_dir

[ -r "$code_dir/stack-compose.sh" ] || {
  printf 'FAIL: %s/stack-compose.sh is missing or unreadable\n' "$code_dir" >&2
  exit 1
}
# shellcheck source=stack-compose.sh
. "$code_dir/stack-compose.sh"
stack_require_python || {
  printf 'FAIL: python3 is not installed or is not on PATH\n' >&2
  exit 1
}
stack_init_state_dir --create || exit 1
cd "$state_dir"

[ -r "$code_dir/lib/monitor-lock.sh" ] || {
  printf 'FAIL: %s/lib/monitor-lock.sh is missing or unreadable\n' "$code_dir" >&2
  exit 1
}
# shellcheck source=lib/monitor-lock.sh
. "$code_dir/lib/monitor-lock.sh"

# The helper opens the private log with O_NOFOLLOW before execing this script.
# Exec preserves the PID, including the one start-stack.sh is waiting for.
if [ "${STACK_MONITOR_LOGGED_PID:-}" != "$$" ]; then
  exec "$stack_python" "$code_dir/lib/monitor-files.py" "$monitor_state_dir" run
fi
unset STACK_MONITOR_LOGGED_PID
umask 077

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

require_positive_integer() {
  case "$2" in
    ''|*[!0-9]*|0*) fail "$1 must be a positive integer" ;;
  esac
}

require_non_negative_integer() {
  case "$2" in
    ''|*[!0-9]*|0?*) fail "$1 must be a non-negative integer" ;;
  esac
}

if [ -z "${PODMAN_COMPOSE_PROVIDER+x}" ]; then
  dotenv_podman_provider=$(stack_dotenv_default PODMAN_COMPOSE_PROVIDER '')
  [ -z "$dotenv_podman_provider" ] || export PODMAN_COMPOSE_PROVIDER="$dotenv_podman_provider"
fi
if [ -z "${VPN_MODE+x}" ]; then
  dotenv_vpn_mode=$(stack_dotenv_default VPN_MODE '')
  [ -z "$dotenv_vpn_mode" ] || export VPN_MODE="$dotenv_vpn_mode"
fi
stack_resolve_topology "$state_dir/.env" ||
  fail "invalid STACK_PROFILE, VPN_PROXY_ENABLED, VPN_PROXY_PORT, or TRACKER_MODE configuration"
export STACK_PROFILE="$stack_profile" \
  VPN_PROXY_ENABLED="$stack_proxy_enabled" \
  VPN_PROXY_PORT="$stack_proxy_port" \
  VPN_SOCKS5_ENABLED="$stack_socks5_enabled" \
  VPN_SOCKS5_PORT="$stack_socks5_port" \
  WIREGUARD_MTU="$stack_wireguard_mtu" \
  TRACKER_MODE="$stack_tracker_mode"

tick_seconds="${MONITOR_TICK_SECONDS-$(stack_dotenv_default MONITOR_TICK_SECONDS 20)}"
[ -n "$tick_seconds" ] || tick_seconds=20
backstop_seconds="${MONITOR_BACKSTOP_SECONDS-$(stack_dotenv_default MONITOR_BACKSTOP_SECONDS 86400)}"
[ -n "$backstop_seconds" ] || backstop_seconds=86400
backstop_jitter_seconds="${MONITOR_BACKSTOP_JITTER_SECONDS-$(stack_dotenv_default MONITOR_BACKSTOP_JITTER_SECONDS 1800)}"
[ -n "$backstop_jitter_seconds" ] || backstop_jitter_seconds=1800
unhealthy_grace_seconds="${MONITOR_UNHEALTHY_GRACE_SECONDS-$(stack_dotenv_default MONITOR_UNHEALTHY_GRACE_SECONDS 180)}"
[ -n "$unhealthy_grace_seconds" ] || unhealthy_grace_seconds=180
min_check_interval_seconds="${MONITOR_MIN_CHECK_INTERVAL_SECONDS-$(stack_dotenv_default MONITOR_MIN_CHECK_INTERVAL_SECONDS 60)}"
[ -n "$min_check_interval_seconds" ] || min_check_interval_seconds=60
max_consecutive_unknown="${MONITOR_MAX_CONSECUTIVE_UNKNOWN-$(stack_dotenv_default MONITOR_MAX_CONSECUTIVE_UNKNOWN 4)}"
[ -n "$max_consecutive_unknown" ] || max_consecutive_unknown=4
max_ticks="${MONITOR_MAX_TICKS:-}"
alert_command="${MONITOR_ALERT_COMMAND-$(stack_dotenv_default MONITOR_ALERT_COMMAND '')}"

require_positive_integer MONITOR_TICK_SECONDS "$tick_seconds"
require_non_negative_integer MONITOR_BACKSTOP_SECONDS "$backstop_seconds"
require_non_negative_integer MONITOR_BACKSTOP_JITTER_SECONDS \
  "$backstop_jitter_seconds"
require_positive_integer MONITOR_UNHEALTHY_GRACE_SECONDS \
  "$unhealthy_grace_seconds"
require_non_negative_integer MONITOR_MIN_CHECK_INTERVAL_SECONDS \
  "$min_check_interval_seconds"
require_positive_integer MONITOR_MAX_CONSECUTIVE_UNKNOWN \
  "$max_consecutive_unknown"
[ -z "$max_ticks" ] || require_positive_integer MONITOR_MAX_TICKS "$max_ticks"

# The Python launcher holds a process lock across this shell's entire lifetime,
# including creation and removal of the ownership records below.
# The recorded pid is confirmed to still be *this* monitor
# before it is obeyed, so neither a recycled pid nor an unrelated process that
# merely names the script can silence a second instance — which, since
# start-stack.sh reports what this exit says, would otherwise leave a stack
# running with no watcher at all.
if [ -d "$monitor_lock_dir" ]; then
  if existing_pid=$(monitor_lock_holder); then
    printf 'PASS: a stack monitor is already running (pid %s)\n' "$existing_pid"
    exit 0
  fi
  # Stale: the holder is gone, or the pid now belongs to something else.
  rm -rf "$monitor_lock_dir"
fi

# The lock goes away with the monitor; the log deliberately does not, so the
# reason for a leak teardown survives later starts, until rotation. The tick
# below is waited on in the background, so it is killed here rather than left
# to outlive the monitor by up to one tick.
monitor_cleanup() {
  monitor_exit=$?
  trap '' HUP INT TERM
  # A signal can interrupt a step whose output goes to /dev/null, and the shell
  # runs this trap with that redirection still in place. Go back to the log.
  exec 1>&7
  case "$monitor_exit" in
    129) monitor_end='signal HUP: logout or closed terminal' ;;
    130) monitor_end='signal INT: interrupted' ;;
    143) monitor_end='signal TERM: asked to stop' ;;
    0) monitor_end='finished: the stack is gone' ;;
    *) monitor_end='finished: the stack was stopped after a verdict' ;;
  esac
  # The checker is a child that can still be in a network probe when teardown
  # signals us. Stop and reap it before releasing the lock or touching the
  # containers, so it cannot outlive this monitor and race the teardown.
  active_checker=''
  if active_checker=$(monitor_checker_holder); then
    kill "$active_checker" 2>/dev/null || :
    wait "$active_checker" 2>/dev/null || :
  fi
  if [ -n "${checker_pid:-}" ] && [ "$checker_pid" != "$active_checker" ]; then
    kill "$checker_pid" 2>/dev/null || :
    wait "$checker_pid" 2>/dev/null || :
  fi
  [ -z "${checker_report_file:-}" ] || rm -f "$checker_report_file" || :
  # Never remove records owned by another process (including a legacy monitor).
  # Log and journal before removing the lock directory so stop-stack.sh does not
  # race ahead into `clear-lock` while FD 8 (`monitor.guard`) is still held.
  if [ "${monitor_lock_owned:-0}" -eq 1 ] &&
    { [ ! -e "$monitor_pid_file" ] || [ "$(cat "$monitor_pid_file" 2>/dev/null)" = "$$" ]; }; then
    monitor_checker_clear
    [ -z "${tick_pid:-}" ] || kill "$tick_pid" 2>/dev/null || :
    [ -z "${tick_pid:-}" ] || wait "$tick_pid" 2>/dev/null || :
    log "exiting ($monitor_end)"
    stack_journal monitor-stop "cause=$monitor_end"
    rm -rf "$monitor_lock_dir"
  fi
}

log() {
  log_dirty=1
  printf '%s monitor: %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"
}

# The directory is the lock, so the traps go up the moment it exists and before
# it is filled in: a signal landing in that gap would otherwise leave a lock
# behind with no owner and no process to release it.
monitor_lock_owned=0
exec 7>&1
mkdir "$monitor_lock_dir"
monitor_lock_owned=1
trap monitor_cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
monitor_lock_record "$$"

# Bound the log by truncating in place: the appending file descriptor above
# stays valid because O_APPEND always writes at the current end of the file.
# Called every tick rather than once at startup — this process is designed to
# live for days, and a flapping stack writes several lines a tick plus a full
# checker transcript per triggered check.
log_dirty=1

bound_log() {
  "$stack_python" "$code_dir/lib/monitor-files.py" "$monitor_state_dir" rotate
}
bound_log
log_dirty=0

write_monitor_status() {
  status_state=$1
  status_exit_code=${2:-}
  status_report=${3:-}
  status_alert_severity=${4:-}
  status_alert_message=${5:-}
  status_ready=0
  [ ! -f "$monitor_ready_file" ] || status_ready=1
  status_pid=$$
  if [ "$status_state" = "stopped" ]; then
    status_pid=''
    status_ready=0
  fi
  stack_runtime_helper write-monitor-status \
    --state "$status_state" \
    --pid "$status_pid" \
    --ready "$status_ready" \
    --exit-code "$status_exit_code" \
    --engine "${stack_runtime_engine:-}" \
    --runtime-name "${stack_runtime_name:-}" \
    --vpn-mode "${VPN_MODE:-}" \
    --stack-profile "${stack_profile:-full}" \
    --proxy-enabled "${stack_proxy_enabled:-0}" \
    --proxy-port "${stack_proxy_port:-8888}" \
    --socks5-enabled "${stack_socks5_enabled:-0}" \
    --socks5-port "${stack_socks5_port:-1080}" \
    --tracker-mode "${stack_tracker_mode:-public}" \
    --checker-report "$status_report" \
    --alert-severity "$status_alert_severity" \
    --alert-message "$status_alert_message" \
    -- "$code_dir" "$state_dir" >/dev/null 2>&1 || :
}

alert() {
  log "ALERT: $*"
  alert_sev=warn
  case "$*" in
    LEAK:*) alert_sev=leak ;;
    *failed*|*stopped*) alert_sev=error ;;
  esac
  write_monitor_status "${current_monitor_state:-unknown}" "${last_check_exit_code:-}" "" "$alert_sev" "$*"
  stack_journal alert "severity=$alert_sev" "message=$*"
  if [ -n "$alert_command" ]; then
    # The operator's command runs with the message as $1. Keep `8>&-` inside a
    # subshell so it never closes monitor.guard (FD 8) in this process.
    if ! (
      exec 8>&-
      stack_runtime_helper bounded-output 5 4096 \
        sh -c "$alert_command \"\$1\"" sh "$*"
    ) >/dev/null 2>&1; then
      log "WARN: MONITOR_ALERT_COMMAND failed or exceeded its limits"
    fi
  elif command -v osascript >/dev/null 2>&1; then
    # The message travels as an argument, never as AppleScript source, so no
    # character in it can change what the script does.
    (
      exec 8>&-
      stack_runtime_helper bounded-output 5 4096 \
        osascript -e 'on run argv' -e 'display notification (item 1 of argv)' \
        -e 'end run' "stack monitor: $*"
    ) >/dev/null 2>&1 || :
  fi
  # Off unless SAFETY_ALERT_WEBHOOK_ENABLED=1. Every caller stops an unsafe stack
  # before it alerts, so a slow webhook cannot delay that.
  if ! (
    exec 8>&-
    stack_runtime_helper bounded-output 12 4096 \
      "$stack_python" "$(stack_helper_script)" safety-alert "$state_dir" "$alert_sev" "$*"
  ) >/dev/null 2>&1; then
    log "WARN: the alert could not be sent to your webhook; try: gluetun-stack alerts test"
  fi
}

if ! command -v route >/dev/null 2>&1 && [ ! -x /sbin/route ]; then
  log "WARN: route command is unavailable; host route changes will not be detected"
fi

gluetun_id=''
qbt_id=''
sync_id=''
proxy_id=''
all_running=false
gluetun_running=false
extra_running=false
extra_ids=''
gluetun_health=missing
proxy_health=healthy
seen_signature=''

# One reading of the containers, Gluetun's network namespace, qBittorrent's saved
# settings and the Mac's routes, in one process. lib/gluetun_stack/observe.py says
# what is read and why. A failed reading leaves the last known IDs in place, so an
# emergency stop still has its targets.
observe_stack() {
  # Word-split the fixed allowlisted service names from stack-topology.
  # shellcheck disable=SC2086
  observation=$(stack_runtime_helper monitor-observe "$stack_runtime_engine" \
    "$stack_runtime_name" "$stack_runtime_endpoint_value" "$state_dir" \
    $stack_active_services 2>/dev/null) || return 1
  while IFS='=' read -r seen_key seen_value; do
    case "$seen_key" in
      gluetun_id) gluetun_id=$seen_value ;;
      qbt_id) qbt_id=$seen_value ;;
      sync_id) sync_id=$seen_value ;;
      proxy_id) proxy_id=$seen_value ;;
      all_running) all_running=$seen_value ;;
      gluetun_running) gluetun_running=$seen_value ;;
      extra_running) extra_running=$seen_value ;;
      extra_ids) extra_ids=$seen_value ;;
      gluetun_health) gluetun_health=$seen_value ;;
      proxy_health) proxy_health=$seen_value ;;
      signature) seen_signature=$seen_value ;;
    esac
  done <<EOF
$observation
EOF
}

# True when the stack still looks the way it did before the check that just ended.
unchanged_since() {
  observe_stack || return 1
  [ -n "$seen_signature" ] && [ "$1" = "$seen_signature" ]
}

random_jitter() {
  awk -v span="$backstop_jitter_seconds" \
    'BEGIN { srand(); print int(rand() * (span + 1)) }'
}

consecutive_unknown=0
unknown_alerted=0
not_ready_since_epoch=0
consecutive_unreadable=0
unreadable_alerted=0
last_check_epoch=0

record_unknown() {
  consecutive_unknown=$((consecutive_unknown + 1))
  log "UNKNOWN: $1 ($consecutive_unknown consecutive)"
  if [ "$consecutive_unknown" -ge "$max_consecutive_unknown" ] &&
    [ "$unknown_alerted" -eq 0 ]; then
    unknown_alerted=1
    alert "the live check has been unmade $consecutive_unknown times in a row; the stack is running unverified"
  fi
}

# stop-stack.sh waits for lifecycle.guard, which an operator's Compose command
# (restart, pull, an interactive exec) can hold for minutes. A teardown verdict
# must not wait for that, so the containers this tick resolved are stopped
# first with the checker's own leak-path stop, outside the guard. The ordered,
# verified removal still goes through stop-stack.sh.
stop_containers_immediately() {
  [ "$stack_runtime_initialized" -eq 1 ] || return 0
  set --
  if [ -n "${extra_ids:-}" ]; then
    # shellcheck disable=SC2086
    for container_id in $extra_ids; do
      [ -z "$container_id" ] || set -- "$@" "$container_id"
    done
  fi
  for container_id in "${proxy_id:-}" "${qbt_id:-}" "${sync_id:-}" "${gluetun_id:-}"; do
    [ -z "$container_id" ] || set -- "$@" "$container_id"
  done
  [ "$#" -gt 0 ] || return 0
  if stack_stop_immediately "$@" >/dev/null 2>&1; then
    log "stopped the project's containers immediately"
  else
    log "WARN: could not stop every container immediately; continuing with the verified teardown"
  fi
}

# Every teardown ends in the verified path. A successful-but-unclean exit 2
# still means the stack is down. Any other failure — including stop-stack.sh
# refusing while another lifecycle operation holds its lock — leaves this
# monitor alive, with its lock intact, so it can retry rather than abandoning a
# known-bad stack unwatched.
teardown_stack() {
  first_teardown=0
  if [ -z "$pending_teardown_reason" ]; then
    pending_teardown_reason=$1
    first_teardown=1
  fi
  [ "$verdict_stop_done" -eq 1 ] || stop_containers_immediately
  verdict_stop_done=0
  log "stopping the stack: ./stop-stack.sh --timeout 0"
  teardown_status=0
  STACK_MONITOR_PID=$$ "$code_dir/stop-stack.sh" --timeout 0 8>&- || teardown_status=$?
  case "$teardown_status" in
    0|2)
      case "$pending_teardown_reason" in
        LEAK:*)
          current_monitor_state=leak
          # The checker could not confirm its stop (4); this teardown did (3).
          last_check_exit_code=3
          if [ "$first_teardown" -eq 1 ]; then
            alert "$pending_teardown_reason; the monitor then stopped it"
          else
            write_monitor_status leak 3 ""
          fi
          ;;
        *)
          if [ "$first_teardown" -eq 1 ]; then
            alert "$pending_teardown_reason"
          fi
          current_monitor_state=stopped
          write_monitor_status stopped "${last_check_exit_code:-1}" ""
          ;;
      esac
      log "verified teardown completed (exit $teardown_status); the monitor exits"
      exit 1
      ;;
    *)
      if [ "$first_teardown" -eq 1 ]; then
        teardown_failure_alerted=1
        alert "$pending_teardown_reason; verified teardown failed (exit $teardown_status); run ./stop-stack.sh --timeout 0 manually"
      elif [ "$teardown_failure_alerted" -eq 0 ]; then
        teardown_failure_alerted=1
        alert "verified teardown failed (exit $teardown_status); run ./stop-stack.sh --timeout 0 manually"
      fi
      log "WARN: verified teardown failed (exit $teardown_status); the monitor will retry"
      return 1
      ;;
  esac
}

# The checker's own words for its verdict, as " (…)", or nothing.
check_reason_suffix() {
  [ -n "$checker_report_file" ] || return 0
  check_reason=$(stack_runtime_helper checker-report-reason -- "$checker_report_file" 2>/dev/null) ||
    check_reason=''
  [ -z "$check_reason" ] || printf ': %s' "$check_reason"
}

run_check() {
  run_check_reason=$1
  run_check_mode=${2:-normal}
  last_check_epoch=$(date +%s)
  log "running the live check ($run_check_reason)"
  monitor_report_dir=$(cd -- "$monitor_state_dir" && pwd -P 2>/dev/null) ||
    monitor_report_dir=''
  checker_report_file=''
  if [ -n "$monitor_report_dir" ]; then
    checker_report_file=$(mktemp "$monitor_report_dir/.checker-report.XXXXXX" 2>/dev/null) ||
      checker_report_file=''
  fi
  check_status=0
  STACK_CHECKER_REPORT_FILE="$checker_report_file" STACK_CHECK_TRIGGER="$run_check_reason" \
    STACK_CHECK_FAIL_FAST=1 \
    "$code_dir/check-connection.sh" 7>&- 8>&- &
  checker_pid=$!
  monitor_checker_record "$checker_pid"
  wait "$checker_pid" || check_status=$?
  monitor_checker_clear
  checker_pid=''
  last_check_exit_code=$check_status

  case "$check_status" in
    0)
      consecutive_unknown=0
      unknown_alerted=0
      if [ "$run_check_mode" = "degraded" ]; then
        last_tick_epoch=$(date +%s)
        current_monitor_state=degraded
        write_monitor_status degraded 0 "$checker_report_file"
        [ -z "$checker_report_file" ] || rm -f "$checker_report_file" || :
        log "the degraded safety check passed; waiting for recovery"
        return 0
      fi
      not_ready_since_epoch=0
      wake_grace_resets=0
      current_monitor_state=running
      write_monitor_status running 0 "$checker_report_file"
      [ -z "$checker_report_file" ] || rm -f "$checker_report_file" || :
      log "the live check passed"
      return 0
      ;;
    1)
      # Exit 1 is an observed stack verdict, not an unmade check. The containers
      # stop before anything is written down.
      stop_containers_immediately
      verdict_stop_done=1
      current_monitor_state=degraded
      write_monitor_status degraded 1 "$checker_report_file"
      verdict_reason=$(check_reason_suffix)
      [ -z "$checker_report_file" ] || rm -f "$checker_report_file" || :
      teardown_stack "the live check failed and the monitor stopped the stack$verdict_reason" ||
        record_unknown "the failed stack could not be torn down"
      return 1
      ;;
    2)
      last_tick_epoch=$(date +%s)
      if [ "$run_check_mode" = "degraded" ]; then
        current_monitor_state=degraded
        write_monitor_status degraded 2 "$checker_report_file"
      else
        current_monitor_state=unknown
        write_monitor_status unknown 2 "$checker_report_file"
      fi
      [ -z "$checker_report_file" ] || rm -f "$checker_report_file" || :
      record_unknown "the live check could not be completed"
      return 1
      ;;
    3)
      current_monitor_state=leak
      write_monitor_status leak 3 "$checker_report_file"
      verdict_reason=$(check_reason_suffix)
      [ -z "$checker_report_file" ] || rm -f "$checker_report_file" || :
      # The checker stopped every container itself; only its log and alert remain.
      alert "LEAK: the live check detected a leak and stopped the stack$verdict_reason"
      log "the checker already stopped the stack; the monitor exits"
      exit 1
      ;;
    4)
      # Exit 4 is also a positive leak verdict, but its emergency stop was
      # incomplete. Stop again before anything else, then fall back to the
      # verified path and keep monitoring on error.
      stop_containers_immediately
      verdict_stop_done=1
      current_monitor_state=leak
      write_monitor_status leak 4 "$checker_report_file"
      verdict_reason=$(check_reason_suffix)
      [ -z "$checker_report_file" ] || rm -f "$checker_report_file" || :
      teardown_stack "LEAK: the checker detected a leak but could not stop every container$verdict_reason" ||
        record_unknown "the leaked stack could not be torn down"
      return 1
      ;;
    5)
      if [ "$run_check_mode" = "degraded" ]; then
        consecutive_unknown=0
        unknown_alerted=0
        last_tick_epoch=$(date +%s)
        current_monitor_state=degraded
        write_monitor_status degraded 5 "$checker_report_file"
        [ -z "$checker_report_file" ] || rm -f "$checker_report_file" || :
        log "NOT READY: the degraded stack is fail-closed; waiting for recovery"
        return 0
      fi
      # Not ready: fail-closed or mid-transition (qBittorrent parked on lo
      # during a reconnect, a forwarded port not yet applied, tun0 being
      # recreated). Not a verdict, so it gets the same grace window as a
      # degraded container; the event stays pending and is re-checked.
      # The window opens when the first not-ready result arrives, not when
      # that check began, so a slow check cannot spend the whole grace before
      # a second observation.
      current_monitor_state=not_ready
      write_monitor_status not_ready 5 "$checker_report_file"
      [ -z "$checker_report_file" ] || rm -f "$checker_report_file" || :
      not_ready_observed_epoch=$(date +%s)
      last_tick_epoch=$not_ready_observed_epoch
      if [ "$not_ready_since_epoch" -eq 0 ] || [ "$not_ready_since_epoch" -gt "$not_ready_observed_epoch" ]; then
        not_ready_since_epoch=$not_ready_observed_epoch
      fi
      not_ready_seconds=$((not_ready_observed_epoch - not_ready_since_epoch))
      if [ "$not_ready_seconds" -ge "$unhealthy_grace_seconds" ]; then
        teardown_stack "the stack stayed not ready for over ${unhealthy_grace_seconds}s and the monitor stopped the stack" ||
          record_unknown "the not-ready stack could not be torn down"
      else
        log "NOT READY: the stack is fail-closed or mid-transition; re-checking (${not_ready_seconds}s of ${unhealthy_grace_seconds}s grace)"
      fi
      return 1
      ;;
    *)
      last_tick_epoch=$(date +%s)
      if [ "$run_check_mode" = "degraded" ]; then
        current_monitor_state=degraded
        write_monitor_status degraded "$check_status" "$checker_report_file"
      else
        current_monitor_state=unknown
        write_monitor_status unknown "$check_status" "$checker_report_file"
      fi
      [ -z "$checker_report_file" ] || rm -f "$checker_report_file" || :
      record_unknown "the live checker exited unexpectedly ($check_status)"
      return 1
      ;;
  esac
}

# start-stack.sh leaves its passed check behind. It stands in for the monitor's own
# first check when nothing has changed since; see take_startup_check in
# lib/gluetun_stack/observe.py. It is offered once, whatever the answer.
startup_check_offered=0
accept_startup_check() {
  [ "$startup_check_offered" -eq 0 ] || return 1
  startup_check_offered=1
  accepted_report=$(mktemp "$monitor_state_dir/.checker-report.XXXXXX" 2>/dev/null) || return 1
  accepted_epoch=$(stack_runtime_helper startup-check-take \
    "$state_dir" "$current_signature" "$accepted_report" 2>/dev/null) || {
    rm -f "$accepted_report"
    return 1
  }
  last_check_epoch=$accepted_epoch
  last_check_exit_code=0
  current_monitor_state=running
  write_monitor_status running 0 "$accepted_report"
  rm -f "$accepted_report"
}

# The checked state becomes the baseline, and start-stack.sh may report success.
become_ready() {
  baseline_signature=$current_signature
  pending_check_reason=''
  log "$1; the monitor is ready"
  : >"$monitor_ready_file"
  write_monitor_status running 0 ""
  last_tick_epoch=$(date +%s)
  next_backstop_epoch=$((last_tick_epoch + backstop_seconds + $(random_jitter)))
}

verdict_stop_done=0
stack_journal monitor-start
start_epoch=$(date +%s)
last_tick_epoch=$start_epoch
wake_jump_seconds=$((tick_seconds * 3))
[ "$wake_jump_seconds" -ge 60 ] || wake_jump_seconds=60
wake_grace_resets=0
max_wake_grace_resets=3
# A backstop of 0 is pure event-driven operation, so the due date is never.
next_backstop_epoch=$((start_epoch + backstop_seconds + $(random_jitter)))
[ "$backstop_seconds" -gt 0 ] || next_backstop_epoch=2147483647

baseline_signature=''
degraded_checked_signature=''
down_since_epoch=0
pending_check_reason=''
pending_teardown_reason=''
teardown_failure_alerted=0
current_monitor_state=starting
last_check_exit_code=''
write_monitor_status starting '' ''
tick_count=0
stack_runtime_initialized=0

log "watching the verified stack (tick=${tick_seconds}s, backstop=${backstop_seconds}s, unhealthy grace=${unhealthy_grace_seconds}s, pid $$)"

while :; do
  tick_count=$((tick_count + 1))
  if [ "$log_dirty" -eq 1 ] || [ $((tick_count % 15)) -eq 0 ]; then
    if bound_log; then
      log_dirty=0
    else
      log "WARN: could not rotate monitor log"
    fi
  fi

  # A listing that failed and a listing that came back empty are different
  # answers, and only one of them is about the project. Every service below is
  # named in compose.yaml, so an empty listing means the containers are gone;
  # a non-zero exit means Compose could not be asked — a Podman machine
  # restarting, a Mac waking up — which says nothing at all.
  #
  # Listing stopped containers too: a container that exists but is not running
  # is a restart in progress (an event to re-verify once it recovers), while an
  # absent container means the project is being torn down by someone else.
  unreadable=0
  if [ "$stack_runtime_initialized" -eq 0 ]; then
    if stack_runtime_init; then
      stack_runtime_initialized=1
      log "selected runtime: $stack_runtime_engine ($stack_runtime_name)"
    else
      unreadable=1
    fi
  fi
  if [ "$unreadable" -eq 0 ] && [ -z "$pending_teardown_reason" ]; then
    observe_stack || unreadable=1
  fi

  if [ "$unreadable" -eq 0 ] && [ -z "$pending_teardown_reason" ]; then
    if [ -z "$gluetun_id$qbt_id$sync_id$proxy_id" ] && [ "$extra_running" != "true" ]; then
      if stack_runtime_preflight >/dev/null 2>&1; then
        log "the project's containers are gone; the monitor exits"
        exit 0
      fi
      unreadable=1
    fi
  fi
  if [ "$unreadable" -eq 0 ]; then
    if [ "$consecutive_unreadable" -gt 0 ]; then
      degraded_checked_signature=''
      if [ -n "$baseline_signature" ] && [ -z "$pending_check_reason" ]; then
        pending_check_reason='the containers became readable again'
      fi
    fi
    consecutive_unreadable=0
    unreadable_alerted=0
  fi

  now=$(date +%s)
  [ "$last_check_epoch" -le "$now" ] || last_check_epoch=$now
  [ "$down_since_epoch" -le "$now" ] || down_since_epoch=$now
  [ "$not_ready_since_epoch" -le "$now" ] || not_ready_since_epoch=$now
  if [ "$backstop_seconds" -gt 0 ]; then
    max_next_backstop=$((now + backstop_seconds + backstop_jitter_seconds))
    [ "$next_backstop_epoch" -le "$max_next_backstop" ] ||
      next_backstop_epoch=$max_next_backstop
  fi

  if [ "$last_tick_epoch" -gt 0 ] && [ "$now" -gt "$last_tick_epoch" ]; then
    tick_gap=$((now - last_tick_epoch))
    if [ "$tick_gap" -ge "$wake_jump_seconds" ]; then
      log "detected system wake or clock jump (+${tick_gap}s between ticks)"
      consecutive_unreadable=0
      unreadable_alerted=0
      degraded_checked_signature=''
      if [ -n "$baseline_signature" ] && [ -z "$pending_check_reason" ]; then
        pending_check_reason='the system woke from sleep'
      fi
      if [ "$down_since_epoch" -gt 0 ] || [ "$not_ready_since_epoch" -gt 0 ]; then
        if [ "$wake_grace_resets" -lt "$max_wake_grace_resets" ]; then
          wake_grace_resets=$((wake_grace_resets + 1))
          [ "$down_since_epoch" -eq 0 ] || down_since_epoch=$now
          [ "$not_ready_since_epoch" -eq 0 ] || not_ready_since_epoch=$now
          log "extended recovery grace window after wake (${wake_grace_resets}/${max_wake_grace_resets})"
        else
          log "wake grace extension limit reached; keeping existing recovery deadline"
        fi
      fi
    fi
  fi
  last_tick_epoch=$now

  if [ -n "$pending_teardown_reason" ]; then
    # A failed shutdown is a pending action even through an unreadable tick
    # or a later restart. Only the verified teardown can clear the verdict.
    teardown_stack "$pending_teardown_reason" || :
  elif [ "$unreadable" -eq 1 ]; then
    # An engine that cannot be read is not a degraded stack. Treating it as one
    # would tear down a perfectly healthy stack whose kill switch never lapsed
    # every time Podman went away for longer than the grace window — the same
    # unmade-check distinction the exit-2 branch makes, in the direction that
    # destroys something. The degraded clock is left untouched, so a stack that
    # was already degraded keeps counting once it can be read again.
    consecutive_unreadable=$((consecutive_unreadable + 1))
    if [ "$current_monitor_state" != "unknown" ]; then
      current_monitor_state=unknown
      write_monitor_status unknown "${last_check_exit_code:-}" ""
    fi
    log "UNKNOWN: the containers' state could not be read ($consecutive_unreadable consecutive)"
    if [ "$consecutive_unreadable" -ge "$max_consecutive_unknown" ] &&
      [ "$unreadable_alerted" -eq 0 ]; then
      unreadable_alerted=1
      alert "the containers' state has been unreadable $consecutive_unreadable times in a row; the stack is running unwatched"
    fi
  elif [ "$all_running" != "true" ] || [ "$gluetun_health" != "healthy" ] || [ "$proxy_health" != "healthy" ]; then
    # While Gluetun itself is running, check-connection.sh defers NOT READY (5)
    # until firewall, DNS, and egress leak checks complete, so a weakened kill
    # switch or active leak still tears down immediately instead of hiding
    # behind the degraded grace window.
    if [ "$current_monitor_state" != "degraded" ]; then
      current_monitor_state=degraded
      write_monitor_status degraded "${last_check_exit_code:-}" ""
    fi
    if [ "$down_since_epoch" -eq 0 ]; then
      down_since_epoch=$now
      degraded_checked_signature=''
      log "degraded state (all running: $all_running, gluetun health: ${gluetun_health:-unknown}, proxy health: ${proxy_health:-unknown}); allowing ${unhealthy_grace_seconds}s to recover"
    fi
    if [ $((now - down_since_epoch)) -ge "$unhealthy_grace_seconds" ]; then
      teardown_stack "the stack stayed degraded for over ${unhealthy_grace_seconds}s and the monitor stopped the stack" ||
        record_unknown "the degraded stack could not be torn down"
    elif [ "$gluetun_running" = "true" ] &&
      [ "$seen_signature" != "$degraded_checked_signature" ] &&
      [ $((now - last_check_epoch)) -ge "$min_check_interval_seconds" ]; then
      degraded_reason='the stack is degraded (safety check)'
      if [ -n "$degraded_checked_signature" ]; then
        changed_parts=$(stack_runtime_helper signature-changes \
          "$degraded_checked_signature" "$seen_signature" 2>/dev/null) || changed_parts=''
        degraded_reason="the degraded stack changed${changed_parts:+: $changed_parts}"
      fi
      degraded_signature=$seen_signature
      if run_check "$degraded_reason" degraded; then
        degraded_checked_signature=$degraded_signature
      fi
    fi
  else
    if [ "$down_since_epoch" -ne 0 ]; then
      down_since_epoch=0
      degraded_checked_signature=''
      pending_check_reason='the stack recovered from a degraded state'
      log "the stack recovered from a degraded state"
    fi

    current_signature=$seen_signature
    if [ -z "$baseline_signature" ]; then
      # The monitor starts after startup's check, but a restart or route change
      # can land in the gap. The first state becomes a baseline, and
      # start-stack.sh hears that we are ready, only once a check holds for it:
      # startup's own if nothing has changed since, or else a new one.
      # Do not throttle initial verification by min_check_interval_seconds (60s):
      # startup/reconnect waits 45s for readiness, so a transient UNKNOWN or
      # NOT READY must be able to retry on the next tick inside that window.
      if accept_startup_check; then
        become_ready "accepted the check that startup has just made"
      else
        if run_check "initial verification"; then
          if unchanged_since "$current_signature"; then
            become_ready "initial verification completed"
          else
            log "the stack or host changed during initial verification; retrying"
          fi
        fi
      fi
    else
      trigger_reason=''
      if [ -n "$pending_check_reason" ]; then
        trigger_reason=$pending_check_reason
      elif [ "$current_signature" != "$baseline_signature" ]; then
        changed_parts=$(stack_runtime_helper signature-changes \
          "$baseline_signature" "$current_signature" 2>/dev/null) || changed_parts=''
        trigger_reason="the stack or the host network changed${changed_parts:+: $changed_parts}"
      elif [ "$backstop_seconds" -gt 0 ] &&
        [ "$now" -ge "$next_backstop_epoch" ]; then
        trigger_reason='the backstop check is due'
      fi

      # An observed event remains pending even if its signature returns to the
      # previous value while rate-limited, or after an inconclusive check.
      [ -z "$trigger_reason" ] || pending_check_reason=$trigger_reason

      if [ -n "$trigger_reason" ] &&
        [ $((now - last_check_epoch)) -ge "$min_check_interval_seconds" ]; then
        if run_check "$trigger_reason"; then
          # Only a completed check can verify a new baseline. Unknown, crashed,
          # and failed-teardown results keep the old value so the event retries.
          if unchanged_since "$current_signature"; then
            check_done_epoch=$(date +%s)
            next_backstop_epoch=$((check_done_epoch + backstop_seconds + $(random_jitter)))
            last_tick_epoch=$check_done_epoch
            baseline_signature=$current_signature
            pending_check_reason=''
          else
            # Keep an explicit pending event even if a later signature returns
            # to the old baseline. That returned state has not been checked.
            pending_check_reason='the stack or host changed during verification'
            log "the stack or host changed during verification; retrying"
          fi
        fi
      fi
      # A rate-limited trigger keeps the old baseline and fires on a later tick.
    fi
  fi

  if [ -n "$max_ticks" ] && [ "$tick_count" -ge "$max_ticks" ]; then
    log "reached MONITOR_MAX_TICKS=$max_ticks; the monitor exits"
    exit 0
  fi

  # Waited on in the background on purpose. A foreground child defers every
  # trap until it finishes, so a monitor sleeping through its tick would take
  # the rest of that tick to notice stop-stack.sh's TERM — long enough to be
  # escalated to SIGKILL on every single teardown, taking the EXIT trap that
  # releases the lock with it.
  sleep "$tick_seconds" &
  tick_pid=$!
  wait "$tick_pid" || :
  tick_pid=''
done
