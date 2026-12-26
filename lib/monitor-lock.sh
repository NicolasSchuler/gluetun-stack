# shellcheck shell=sh
# shellcheck disable=SC2034  # the paths below are consumed by the sourcing script
#
# The monitor and its live checker are both identified by pid *and* kernel start
# time. Pids are recycled, so a pid or command-name check alone can signal an
# unrelated process from another checkout.

# Host control state must never live in Gluetun's writable ./state mount.
# The old state/monitor directory is deliberately neither trusted nor migrated.
monitor_state_dir=.monitor
monitor_lock_dir=$monitor_state_dir/lock
monitor_pid_file=$monitor_lock_dir/pid
monitor_started_file=$monitor_lock_dir/started
monitor_checker_pid_file=$monitor_lock_dir/checker-pid
monitor_checker_started_file=$monitor_lock_dir/checker-started
monitor_ready_file=$monitor_lock_dir/ready
monitor_log_file=$monitor_state_dir/monitor.log

# Constant for the life of a process and different for a recycled pid. Empty
# when ps cannot provide it; pinned to C/UTC with an explicit prefix so
# timezone or locale changes do not alter the string while the monitor runs,
# while still recognizing unprefixed timestamps from an earlier upgrade.
monitor_process_started_utc() {
  LC_ALL=C TZ=UTC ps -p "$1" -o lstart= 2>/dev/null | tr -s ' ' | sed 's/^ *//; s/ *$//'
}

monitor_process_started_local() {
  ps -p "$1" -o lstart= 2>/dev/null | tr -s ' ' | sed 's/^ *//; s/ *$//'
}

monitor_process_started() {
  monitor_utc_started=$(monitor_process_started_utc "$1")
  [ -n "$monitor_utc_started" ] || return 0
  printf 'UTC:%s\n' "$monitor_utc_started"
}

monitor_record_process() {
  monitor_started=$(monitor_process_started "$1")
  [ -n "$monitor_started" ] || return 1
  printf '%s\n' "$monitor_started" >"$3"
  printf '%s\n' "$1" >"$2"
}

# Prints the pid only when FILES identify a live non-zombie process whose
# command names EXPECTED. Uses a single `ps` invocation for state, UTC lstart,
# and command to keep polling cheap while preventing recycled-PID matches.
monitor_process_holder() {
  monitor_holder=$(cat "$1" 2>/dev/null) || return 1
  case "$monitor_holder" in
    ''|*[!0-9]*|0*) return 1 ;;
  esac
  kill -0 "$monitor_holder" 2>/dev/null || return 1
  monitor_expected_started=$(cat "$2" 2>/dev/null) || return 1
  [ -n "$monitor_expected_started" ] || return 1

  monitor_ps_line=$(LC_ALL=C TZ=UTC ps -p "$monitor_holder" -o state=,lstart=,command= 2>/dev/null) || return 1
  [ -n "$monitor_ps_line" ] || return 1
  # lstart in C locale is always 5 whitespace-separated fields: Wdy Mon DD HH:MM:SS YYYY
  read -r monitor_ps_state monitor_ls1 monitor_ls2 monitor_ls3 monitor_ls4 monitor_ls5 monitor_ps_cmd <<EOF
$monitor_ps_line
EOF
  case "${monitor_ps_state:-}" in
    ''|Z*) return 1 ;;
  esac
  case "${monitor_ps_cmd:-}" in
    *"$3"*) ;;
    *)
      if [ -n "${4:-}" ]; then
        case "${monitor_ps_cmd:-}" in
          *"$4"*) ;;
          *) return 1 ;;
        esac
      else
        return 1
      fi
      ;;
  esac
  monitor_utc_actual=$(printf '%s %s %s %s %s' "$monitor_ls1" "$monitor_ls2" "$monitor_ls3" "$monitor_ls4" "$monitor_ls5" | tr -s ' ' | sed 's/^ *//; s/ *$//')
  [ -n "$monitor_utc_actual" ] || return 1

  case "$monitor_expected_started" in
    UTC:*)
      [ "UTC:$monitor_utc_actual" = "$monitor_expected_started" ] || return 1
      ;;
    *)
      if [ "$monitor_utc_actual" != "$monitor_expected_started" ]; then
        monitor_local_actual=$(monitor_process_started_local "$monitor_holder")
        [ -n "$monitor_local_actual" ] &&
          [ "$monitor_local_actual" = "$monitor_expected_started" ] || return 1
      fi
      ;;
  esac
  printf '%s\n' "$monitor_holder"
}

monitor_lock_record() {
  monitor_record_process "$1" "$monitor_pid_file" "$monitor_started_file"
}

monitor_lock_holder() {
  monitor_process_holder "$monitor_pid_file" "$monitor_started_file" monitor-stack.sh
}

monitor_checker_record() {
  monitor_record_process "$1" "$monitor_checker_pid_file" "$monitor_checker_started_file"
}

monitor_checker_holder() {
  monitor_process_holder "$monitor_checker_pid_file" "$monitor_checker_started_file" \
    check-connection.sh check-cli
}

monitor_checker_clear() {
  rm -f "$monitor_checker_pid_file" "$monitor_checker_started_file"
}

# Used by startup before container changes and by shutdown before any stop.
# Inspect only process records: an unavailable log must not block teardown.
monitor_stop() {
  [ ! -L "$monitor_state_dir" ] || {
    printf 'FAIL: monitor state must not be a symbolic link\n' >&2
    return 1
  }
  [ -d "$monitor_state_dir" ] || return 0
  "${stack_python:-python3}" "${code_dir:-.}/lib/monitor-files.py" "$monitor_state_dir" inspect-lock || return 1

  monitor_pid=$(monitor_lock_holder) || monitor_pid=''
  if [ -n "$monitor_pid" ] && [ "$monitor_pid" = "${STACK_MONITOR_PID:-}" ]; then
    printf 'The stack monitor started this teardown (pid %s); it stops itself\n' \
      "$monitor_pid"
    return 0
  fi

  if [ -n "$monitor_pid" ]; then
    printf 'Stopping the stack monitor (pid %s)...\n' "$monitor_pid"
    kill "$monitor_pid" 2>/dev/null || :
  elif [ -e "$monitor_pid_file" ]; then
    printf 'WARN: %s does not name a running stack monitor; leaving it alone\n' \
      "$monitor_pid_file" >&2
  fi

  # An orphaned checker still needs stopping when the monitor died first.
  if checker_pid=$(monitor_checker_holder); then
    kill "$checker_pid" 2>/dev/null || :
  fi
  monitor_wait=0
  while [ "$monitor_wait" -lt 10 ] &&
    { monitor_lock_holder >/dev/null || monitor_checker_holder >/dev/null; }; do
    sleep 1
    monitor_wait=$((monitor_wait + 1))
  done
  if monitor_lock_holder >/dev/null || monitor_checker_holder >/dev/null; then
    if monitor_kill_pid=$(monitor_lock_holder); then
      kill -9 "$monitor_kill_pid" 2>/dev/null || :
    fi
    if checker_kill_pid=$(monitor_checker_holder); then
      kill -9 "$checker_kill_pid" 2>/dev/null || :
    fi
    sleep 1
  fi
  if monitor_lock_holder >/dev/null || monitor_checker_holder >/dev/null; then
    printf 'FAIL: could not stop the stack monitor and its active checker\n' >&2
    return 1
  fi
  # Acquire the launcher's guard before deleting records so a concurrent new
  # monitor cannot lose its lock. Failure leaves that monitor and its state alone.
  "${stack_python:-python3}" "${code_dir:-.}/lib/monitor-files.py" "$monitor_state_dir" clear-lock || return 1
  [ -z "$monitor_pid" ] || printf 'PASS: the stack monitor is stopped\n'
}
