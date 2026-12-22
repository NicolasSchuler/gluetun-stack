# shellcheck shell=sh
# shellcheck disable=SC2034  # runtime fields are shared by the entry points
#
# Shared container-runtime, pinned-endpoint, and lifecycle-lock helpers.
# Sourced by root entry points (`start-stack.sh`, `stop-stack.sh`,
# `check-connection.sh`, `monitor-stack.sh`, `stack-compose.sh`); never executed
# directly.
#
# Invariant: every process pins to one verified `(engine, name, endpoint)` from
# `.runtime.json` (never altering global docker/podman defaults) and serializes
# mutations via FD 9 on `.monitor/lifecycle.guard`.
if [ -z "${code_dir:-}" ]; then
  code_dir=${project_dir:?container-runtime.sh must be sourced by a stack entry point}
fi
if [ -z "${state_dir:-}" ]; then
  state_dir=${project_dir:-$code_dir}
fi
project_dir=$state_dir
if [ "$code_dir" = "$state_dir" ]; then
  stack_assets_dir=$code_dir
else
  stack_assets_dir=$state_dir/assets
fi
if [ -n "${GLUETUN_STACK_PYTHON:-}" ]; then
  stack_python=$GLUETUN_STACK_PYTHON
else
  stack_python=python3
fi
stack_project_name=gluetun-stack
stack_compose_provider=''
stack_compose_no_trunc=0
stack_podman_machine=''

# Resolve and validate the Python 3.11+ interpreter (honoring GLUETUN_STACK_PYTHON).
stack_require_python() {
  if [ -n "${GLUETUN_STACK_PYTHON:-}" ]; then
    if [ -f "$GLUETUN_STACK_PYTHON" ] && [ -x "$GLUETUN_STACK_PYTHON" ]; then
      stack_python=$GLUETUN_STACK_PYTHON
      return 0
    fi
    case "$GLUETUN_STACK_PYTHON" in
      */*)
        printf 'FAIL: GLUETUN_STACK_PYTHON is not an executable file: %s\n' \
          "$GLUETUN_STACK_PYTHON" >&2
        return 1
        ;;
    esac
    if command -v "$GLUETUN_STACK_PYTHON" >/dev/null 2>&1; then
      stack_python=$GLUETUN_STACK_PYTHON
      return 0
    fi
    printf 'FAIL: GLUETUN_STACK_PYTHON is not available: %s\n' \
      "$GLUETUN_STACK_PYTHON" >&2
    return 1
  fi
  # Run from inside the Mac app: use the Python that was shipped with it.
  case "${code_dir:-}" in
    */*.app/Contents/Resources/stack)
      if [ -x "${code_dir%/stack}/python/bin/python3" ]; then
        stack_python="${code_dir%/stack}/python/bin/python3"
        return 0
      fi
      ;;
  esac
  if command -v python3 >/dev/null 2>&1; then
    stack_python=python3
    return 0
  fi
  return 1
}

# Return the cached-bytecode launcher when present, falling back to stack_helpers.py.
stack_helper_script() {
  if [ -r "$code_dir/lib/stack_entry.py" ]; then
    printf '%s/lib/stack_entry.py\n' "$code_dir"
  else
    printf '%s/lib/stack_helpers.py\n' "$code_dir"
  fi
}

# Invoke a lib/stack_helpers.py subcommand with the resolved Python interpreter.
stack_runtime_helper() {
  "$stack_python" "$(stack_helper_script)" "$@"
}

# stack_journal EVENT [KEY=VALUE...]: add one line to the local history. It never
# fails the caller. Call it only after the action it describes. The guard
# descriptors are closed in a subshell: closing them in this process would
# release its POSIX locks.
stack_journal() {
  (
    exec 8>&- 9>&-
    stack_runtime_helper journal-append -- "$state_dir" "$@"
  ) >/dev/null 2>&1 || :
}

# Removing a container deletes its log, so keep a redacted tail of Gluetun's in
# .monitor/gluetun-last.log. Call it only once the containers are stopped.
stack_save_gluetun_log() {
  { stack_engine_bounded 5 262144 logs --tail 300 "$1" 2>&1 || :; } |
    stack_runtime_helper save-container-log -- "$state_dir" >/dev/null 2>&1 || :
}

# Read an allowlisted optional setting with shell > .env > default precedence.
stack_dotenv_default() {
  stack_key=$1
  stack_default=$2
  case "$stack_key" in
    '' | [0-9]* | *[!A-Za-z0-9_]*) return 1 ;;
  esac
  eval "stack_shell_val=\${$stack_key:-}"
  if [ -n "$stack_shell_val" ]; then
    printf '%s\n' "$stack_shell_val"
    return 0
  fi
  if [ -r "${state_dir:-.}/.env" ]; then
    stack_env_rc=0
    stack_env_val=$(stack_runtime_helper env-value -- "${state_dir:-.}/.env" "$stack_key") ||
      stack_env_rc=$?
    if [ "$stack_env_rc" -eq 0 ] && [ -n "$stack_env_val" ]; then
      printf '%s\n' "$stack_env_val"
      return 0
    fi
    if [ "$stack_env_rc" -ne 0 ] && [ "$stack_env_rc" -ne 1 ]; then
      return "$stack_env_rc"
    fi
  fi
  printf '%s\n' "$stack_default"
}

stack_init_state_dir() {
  stack_state_create=0
  if [ "${1:-}" = "--create" ]; then
    stack_state_create=1
  fi
  if [ -n "${GLUETUN_STACK_HOME:-}" ]; then
    if [ "$stack_state_create" -eq 1 ]; then
      state_dir=$(stack_runtime_helper resolve-state-dir --create -- "$GLUETUN_STACK_HOME") || return 1
    else
      state_dir=$(stack_runtime_helper resolve-state-dir -- "$GLUETUN_STACK_HOME") || return 1
    fi
  else
    state_dir=$code_dir
  fi
  project_dir=$state_dir
  if [ "$code_dir" = "$state_dir" ]; then
    stack_assets_dir=$code_dir
  else
    stack_assets_dir=$state_dir/assets
  fi
}

stack_stage_assets() {
  if [ "$code_dir" = "$state_dir" ]; then
    stack_assets_dir=$code_dir
    return 0
  fi
  stack_assets_dir=$(stack_runtime_helper stage-assets -- "$code_dir" "$state_dir") || return 1
}

stack_runtime_error() {
  printf 'Runtime: %s\n' "$*" >&2
  return 2
}

stack_runtime_valid_name() {
  case "$1" in
    [A-Za-z0-9]*) ;;
    *) return 1 ;;
  esac
  case "$1" in
    *[!A-Za-z0-9_.-]*) return 1 ;;
  esac
  [ "${#1}" -le 128 ]
}

stack_clean_env() {
  env -u CONTAINER_HOST -u CONTAINER_CONNECTION -u CONTAINER_SSHKEY \
    -u DOCKER_HOST -u DOCKER_CONTEXT -u DOCKER_TLS_VERIFY -u DOCKER_CERT_PATH \
    "$@"
}

stack_metadata_command() {
  stack_clean_env "$stack_python" "$(stack_helper_script)" bounded-output \
    10 262144 "$@"
}

stack_runtime_endpoint() {
  stack_runtime_helper runtime-resolve-endpoint -- "$1" "$2"
}

stack_runtime_set_fields() {
  stack_compose_provider=''
  stack_compose_no_trunc=0
  stack_podman_machine=''
  stack_runtime_identity=''
  stack_runtime_fields=$(printf '%s\n' "$1" | stack_runtime_helper runtime-fields) ||
    return 2
  {
    IFS= read -r stack_runtime_engine || stack_runtime_engine=''
    IFS= read -r stack_runtime_name || stack_runtime_name=''
    IFS= read -r stack_runtime_endpoint_value || stack_runtime_endpoint_value=''
  } <<EOF
$stack_runtime_fields
EOF
  stack_runtime_json=$1
}

stack_runtime_verify_endpoint() {
  stack_current_endpoint=$(stack_runtime_endpoint "$stack_runtime_engine" "$stack_runtime_name") || {
    stack_runtime_error "could not resolve $stack_runtime_engine target $stack_runtime_name"
    return 2
  }
  [ "$stack_current_endpoint" = "$stack_runtime_endpoint_value" ] || {
    stack_runtime_error 'the selected context/connection now points to another endpoint; restore the saved target'
    return 3
  }
}

stack_runtime_init() {
  stack_compose_provider=''
  stack_compose_no_trunc=0
  stack_podman_machine=''
  stack_runtime_identity=''
  stack_init_status=0
  stack_init_out=$(stack_runtime_helper runtime-init -- "$state_dir" "${1:-}" "${2:-}") ||
    stack_init_status=$?
  [ "$stack_init_status" -eq 0 ] || return "$stack_init_status"
  {
    IFS= read -r stack_runtime_engine || stack_runtime_engine=''
    IFS= read -r stack_runtime_name || stack_runtime_name=''
    IFS= read -r stack_runtime_endpoint_value || stack_runtime_endpoint_value=''
    IFS= read -r stack_runtime_json || stack_runtime_json=''
    IFS= read -r stack_runtime_previous || stack_runtime_previous=''
    IFS= read -r stack_runtime_identity || stack_runtime_identity=''
  } <<EOF
$stack_init_out
EOF
  STACK_RUNTIME_TARGET=$stack_runtime_json
  STACK_RUNTIME_PROJECT=$state_dir
  export STACK_RUNTIME_TARGET STACK_RUNTIME_PROJECT
}

stack_engine() {
  stack_runtime_verify_endpoint || return $?
  case "$stack_runtime_engine" in
    podman) stack_clean_env podman --connection "$stack_runtime_name" "$@" ;;
    docker) stack_clean_env docker --context "$stack_runtime_name" "$@" ;;
    *) stack_runtime_error 'no container runtime is selected'; return 2 ;;
  esac
}

stack_engine_bounded() {
  stack_command_seconds=$1
  stack_command_bytes=$2
  shift 2
  stack_runtime_helper verified-engine "$stack_command_seconds" "$stack_command_bytes" \
    "$stack_runtime_engine" "$stack_runtime_name" "$stack_runtime_endpoint_value" -- "$@"
}

# Shared by start-stack.sh and stop-stack.sh. Docker always names a context;
# Podman defaults to the connection earlier releases used.
stack_runtime_request_name() {
  case "$1" in
    '')
      [ -z "$2$3" ] || {
        stack_runtime_error '--context and --connection require --runtime'
        return 2
      }
      stack_request_name=''
      ;;
    docker)
      [ -n "$2" ] && [ -z "$3" ] || {
        stack_runtime_error 'Docker requires --context NAME and does not accept --connection'
        return 2
      }
      stack_request_name=$2
      ;;
    podman)
      [ -z "$2" ] || {
        stack_runtime_error 'Podman does not accept --context'
        return 2
      }
      stack_request_name=${3:-podman-machine-default}
      ;;
    *) stack_runtime_error '--runtime must be podman or docker'; return 2 ;;
  esac
  if [ -n "$stack_request_name" ]; then
    stack_runtime_valid_name "$stack_request_name" || {
      stack_runtime_error 'invalid runtime target name'
      return 2
    }
  fi
}

# 1 is an observed policy violation; 2 means the engine could not be checked.
stack_runtime_preflight() {
  if [ "$stack_runtime_engine" = podman ]; then
    stack_rootless=$(stack_engine_bounded 10 65536 info --format '{{.Host.Security.Rootless}}') || return 2
    case "$stack_rootless" in
      true) printf 'PASS: selected Podman connection is rootless (%s)\n' "$stack_runtime_name" ;;
      false) printf 'FAIL: selected Podman connection is rootful\n' >&2; return 1 ;;
      *) stack_runtime_error 'could not read Podman rootless status'; return 2 ;;
    esac
  else
    stack_os_type=$(stack_engine_bounded 10 65536 info --format '{{.OSType}}') || return 2
    case "$stack_os_type" in
      linux) printf 'PASS: selected Docker context serves Linux containers (%s)\n' "$stack_runtime_name" ;;
      '') stack_runtime_error 'could not read Docker server OS'; return 2 ;;
      *) printf 'FAIL: Docker must run Linux containers\n' >&2; return 1 ;;
    esac
  fi
}

stack_runtime_wake_vm() {
  stack_wake_timeout=${1:-120}
  stack_runtime_helper runtime-wake-vm -- \
    "$stack_runtime_engine" "$stack_runtime_name" \
    "$stack_runtime_endpoint_value" "$stack_wake_timeout"
}

stack_runtime_wake_saved_colima() {
  stack_runtime_helper runtime-wake-saved-colima -- \
    "$state_dir" "${1:-}" "${2:-}" "${3:-120}"
}

# Stopping and inspecting an older engine remains available for recovery.
stack_runtime_require_loopback_publication() {
  [ "$stack_runtime_engine" = docker ] || return 0
  stack_docker_server_version=$(stack_engine_bounded 10 65536 version --format '{{.Server.Version}}') ||
    return 2
  stack_runtime_helper docker-loopback-version -- "$stack_docker_server_version"
}

# `-t` on purpose: Podman spells it --time, and Docker CLIs before 28.0 accept
# only --time while 28.0 and later document --timeout. The short form works on
# every version of both.
stack_stop() {
  stack_stop_timeout=$1
  shift
  if [ "$stack_stop_timeout" = 0 ]; then
    stack_engine_bounded 10 65536 stop -t 0 "$@"
  else
    stack_engine stop -t "$stack_stop_timeout" "$@"
  fi
}

# These operations use IDs already obtained from the verified engine. A
# changed or unreadable name must never redirect a stop, sweep or cleanup.
stack_emergency_engine() {
  case "$stack_runtime_engine:$stack_runtime_endpoint_value" in
    docker:unix://*) set -- docker --host "$stack_runtime_endpoint_value" "$@" ;;
    podman:unix://*) set -- podman --url "$stack_runtime_endpoint_value" "$@" ;;
    podman:ssh://*)
      if [ -z "${stack_runtime_identity:-}" ]; then
        # A connection without an explicit key requires fresh verification.
        stack_engine_bounded 5 65536 "$@"
        return $?
      fi
      set -- podman --url "$stack_runtime_endpoint_value" --identity "$stack_runtime_identity" "$@"
      ;;
    *) stack_runtime_error 'no verified local endpoint for emergency operation'; return 2 ;;
  esac
  stack_clean_env "$stack_python" "$(stack_helper_script)" bounded-output 5 65536 "$@"
}

stack_stop_immediately() {
  stack_emergency_engine stop -t 0 "$@" || stack_emergency_engine stop -t 0 "$@"
}

stack_compose_ready() {
  [ -z "${stack_compose_provider:-}" ] || return 0
  if [ -z "${PODMAN_COMPOSE_PROVIDER+x}" ] && [ -n "${state_dir:-}" ] &&
    [ -f "$state_dir/.env" ] && [ ! -L "$state_dir/.env" ]; then
    stack_dotenv_provider=$(stack_runtime_helper env-value -- "$state_dir/.env" PODMAN_COMPOSE_PROVIDER 2>/dev/null) ||
      stack_dotenv_provider=''
    [ -z "$stack_dotenv_provider" ] || export PODMAN_COMPOSE_PROVIDER="$stack_dotenv_provider"
  fi
  stack_ready_status=0
  stack_ready_out=$(stack_runtime_helper compose-ready -- \
    "$stack_runtime_engine" "$stack_runtime_name" "$stack_runtime_endpoint_value") ||
    stack_ready_status=$?
  [ "$stack_ready_status" -eq 0 ] || return "$stack_ready_status"
  {
    IFS= read -r stack_compose_provider || stack_compose_provider=''
    IFS= read -r stack_compose_no_trunc || stack_compose_no_trunc=''
    IFS= read -r stack_podman_machine || stack_podman_machine=''
  } <<EOF
$stack_ready_out
EOF
}

stack_podman_compose_target() {
  [ -n "${stack_podman_machine:-}" ] || return 0
  # Podman maps a machine SSH connection to its forwarded API socket for a
  # Docker Compose provider. That socket follows the machine's Rootful setting,
  # independently of the named connection's user/socket inside the guest.
  stack_machine_rootful=$(stack_metadata_command podman machine inspect \
    --format '{{.Rootful}}' -- "$stack_podman_machine") || return 2
  [ "$stack_machine_rootful" = false ] || {
    stack_runtime_error 'Podman Compose requires the selected machine to forward its rootless socket; verify the machine Rootful setting before using Compose'
    return 2
  }
}

stack_runtime_assert_empty() (
  stack_runtime_set_fields "$1" || exit 2
  # A forwarded Unix socket can change stores without changing its endpoint.
  # Validate the previous engine before trusting an empty container inventory.
  stack_runtime_preflight || {
    stack_runtime_error 'could not validate the previous runtime; restore it before switching'
    exit 2
  }
  for stack_label in com.docker.compose.project io.podman.compose.project; do
    stack_previous_ids=$(stack_engine ps -a --filter "label=$stack_label=$stack_project_name" \
      --format '{{.ID}}') || {
      stack_runtime_error 'could not inspect the previous runtime; stop and verify it before switching'
      exit 2
    }
    [ -z "$stack_previous_ids" ] || {
      stack_runtime_error 'previous runtime still has project containers; run stop-stack.sh before switching'
      exit 2
    }
  done
)

stack_runtime_check_switch() {
  stack_previous_target=$stack_runtime_previous
  if [ -z "$stack_previous_target" ] && [ "$state_dir" = "$code_dir" ]; then
    # Legacy in-checkout installs used this named connection before .runtime.json
    # existed. Fresh split-state GLUETUN_STACK_HOME installations never had a
    # legacy in-checkout Podman state and should not fail if an unrelated Podman
    # machine is stopped on the Mac.
    if [ "$stack_runtime_engine:$stack_runtime_name" = 'podman:podman-machine-default' ]; then
      return 0
    fi
    if command -v podman >/dev/null 2>&1; then
      stack_legacy_status=0
      stack_legacy_endpoint=$(stack_runtime_endpoint podman podman-machine-default) ||
        stack_legacy_status=$?
      case "$stack_legacy_status" in
        0)
          stack_previous_target=$(stack_runtime_helper runtime-record -- podman \
            podman-machine-default "$stack_legacy_endpoint") || return 2
          ;;
        3) ;;
        *) stack_runtime_error 'could not inspect legacy Podman connection metadata'; return 2 ;;
      esac
    fi
  fi
  [ "$stack_previous_target" != "$stack_runtime_json" ] || return 0
  # Validate process records without depending on whether the log is usable.
  "$stack_python" "$code_dir/lib/monitor-files.py" "$state_dir/.monitor" inspect-lock --require-unlocked || return 2
  if monitor_lock_holder >/dev/null || monitor_checker_holder >/dev/null; then
    stack_runtime_error 'a monitor or checker is still active; stop the previous stack before switching'
    return 2
  fi
  [ -z "$stack_previous_target" ] || stack_runtime_assert_empty "$stack_previous_target"
}

stack_runtime_save() {
  printf '%s\n' "$stack_runtime_json" |
    stack_runtime_helper runtime-save -- "$state_dir/.runtime.json"
}

stack_lifecycle_lock() {
  if [ "${STACK_LIFECYCLE_PID:-}" = "$$" ]; then
    stack_runtime_helper lifecycle-check "$state_dir"
  elif [ "$code_dir" = "$state_dir" ]; then
    exec "$stack_python" "$(stack_helper_script)" lifecycle-exec \
      "$code_dir" "$code_dir/${0##*/}" "$@"
  else
    exec "$stack_python" "$(stack_helper_script)" lifecycle-exec \
      --state-dir "$state_dir" "$code_dir" "$code_dir/${0##*/}" "$@"
  fi
}
