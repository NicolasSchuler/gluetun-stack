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
# when ps cannot provide it; the matching function then also requires the
# recorded empty value and still verifies the command.
monitor_process_started() {
  ps -p "$1" -o lstart= 2>/dev/null | tr -s ' ' | sed 's/^ *//; s/ *$//'
}

monitor_record_process() {
  printf '%s\n' "$1" >"$2"
  monitor_process_started "$1" >"$3"
}

# Prints the pid only when FILES identify a live non-zombie process whose
# command names EXPECTED. The start-time comparison prevents a recycled pid
# from being mistaken for the monitor or its checker.
monitor_process_holder() {
  monitor_holder=$(cat "$1" 2>/dev/null) || return 1
  case "$monitor_holder" in
    ''|*[!0-9]*) return 1 ;;
  esac
  kill -0 "$monitor_holder" 2>/dev/null || return 1
  case "$(ps -p "$monitor_holder" -o state= 2>/dev/null)" in
    ''|Z*) return 1 ;;
  esac
  case "$(ps -p "$monitor_holder" -o command= 2>/dev/null)" in
    *"$3"*) ;;
    *) return 1 ;;
  esac
  [ "$(monitor_process_started "$monitor_holder")" = "$(cat "$2" 2>/dev/null)" ] ||
    return 1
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
  monitor_process_holder "$monitor_checker_pid_file" "$monitor_checker_started_file" check-connection.sh
}

monitor_checker_clear() {
  rm -f "$monitor_checker_pid_file" "$monitor_checker_started_file"
}
