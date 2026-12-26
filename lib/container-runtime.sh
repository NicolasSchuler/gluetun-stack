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


stack_runtime_error() {
  printf 'Runtime: %s\n' "$*" >&2
  return 2
}


stack_clean_env() {
  env -u CONTAINER_HOST -u CONTAINER_CONNECTION -u CONTAINER_SSHKEY \
    -u DOCKER_HOST -u DOCKER_CONTEXT -u DOCKER_TLS_VERIFY -u DOCKER_CERT_PATH \
    "$@"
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


stack_engine_bounded() {
  stack_command_seconds=$1
  stack_command_bytes=$2
  shift 2
  stack_runtime_helper verified-engine "$stack_command_seconds" "$stack_command_bytes" \
    "$stack_runtime_engine" "$stack_runtime_name" "$stack_runtime_endpoint_value" -- "$@"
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


