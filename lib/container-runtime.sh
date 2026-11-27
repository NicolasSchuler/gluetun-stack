# shellcheck shell=sh
# shellcheck disable=SC2034  # runtime fields are shared by the entry points

# One engine target per process. The saved selection is independent of Compose
# and .env so even a broken project can still be stopped on the correct engine.
: "${project_dir:?container-runtime.sh must be sourced by a stack entry point}"
stack_project_name=gluetun-stack
stack_compose_provider=''
stack_compose_no_trunc=0
stack_podman_machine=''

stack_runtime_helper() {
  python3 "$project_dir/lib/stack_helpers.py" "$@"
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
  stack_clean_env python3 "$project_dir/lib/stack_helpers.py" bounded-output \
    10 262144 "$@"
}

stack_runtime_endpoint() {
  stack_runtime_valid_name "$2" || {
    stack_runtime_error 'invalid runtime target name'
    return 2
  }
  case "$1" in
    podman)
      stack_metadata=$(stack_metadata_command podman system connection list --format json) ||
        return 2
      ;;
    docker)
      stack_metadata=$(stack_metadata_command docker context inspect -- "$2") || return 2
      ;;
    *) stack_runtime_error 'runtime must be podman or docker'; return 2 ;;
  esac
  printf '%s\n' "$stack_metadata" | stack_runtime_helper runtime-endpoint -- "$1" "$2"
}

stack_runtime_set_fields() {
  stack_compose_provider=''
  stack_compose_no_trunc=0
  stack_podman_machine=''
  stack_runtime_fields=$(printf '%s\n' "$1" | stack_runtime_helper runtime-fields) ||
    return 2
  stack_runtime_engine=$(printf '%s\n' "$stack_runtime_fields" | sed -n '1p')
  stack_runtime_name=$(printf '%s\n' "$stack_runtime_fields" | sed -n '2p')
  stack_runtime_endpoint_value=$(printf '%s\n' "$stack_runtime_fields" | sed -n '3p')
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
  stack_runtime_previous=$(stack_runtime_helper runtime-load -- "$project_dir/.runtime.json") ||
    return 2
  stack_requested_engine=${1:-}
  stack_requested_name=${2:-}
  if [ -n "$stack_requested_engine" ]; then
    case "$stack_requested_engine" in
      docker|podman) ;;
      *) stack_runtime_error 'runtime must be podman or docker'; return 2 ;;
    esac
    [ -n "$stack_requested_name" ] || {
      stack_runtime_error 'an explicit context or connection is required'
      return 2
    }
    stack_requested_endpoint=$(stack_runtime_endpoint "$stack_requested_engine" "$stack_requested_name") ||
      return 2
    stack_selected=$(stack_runtime_helper runtime-record -- "$stack_requested_engine" \
      "$stack_requested_name" "$stack_requested_endpoint") || return 2
  elif [ -n "$stack_runtime_previous" ]; then
    stack_selected=$stack_runtime_previous
  else
    stack_default_endpoint=$(stack_runtime_endpoint podman podman-machine-default) || {
      stack_runtime_error 'no saved runtime; configure podman-machine-default or select Docker with start-stack.sh --runtime docker --context NAME'
      return 2
    }
    stack_selected=$(stack_runtime_helper runtime-record -- podman podman-machine-default \
      "$stack_default_endpoint") || return 2
  fi

  # Children inherit a snapshot, never a new choice from ambient CLI defaults.
  # A different checkout's exported snapshot cannot redirect this checkout.
  if [ -z "$stack_requested_engine" ] &&
    [ "${STACK_RUNTIME_PROJECT:-}" = "$project_dir" ] &&
    [ -n "${STACK_RUNTIME_TARGET:-}" ] &&
    [ "$STACK_RUNTIME_TARGET" != "$stack_selected" ]; then
    stack_runtime_error 'saved runtime changed while an operation was active'
    return 2
  fi
  stack_runtime_set_fields "$stack_selected" || return 2
  stack_runtime_verify_endpoint || return 2
  STACK_RUNTIME_TARGET=$stack_runtime_json
  STACK_RUNTIME_PROJECT=$project_dir
  export STACK_RUNTIME_TARGET STACK_RUNTIME_PROJECT
}

stack_engine_command() {
  stack_command_runner=$1
  shift
  case "$stack_runtime_engine" in
    podman) "$stack_command_runner" podman --connection "$stack_runtime_name" "$@" ;;
    docker) "$stack_command_runner" docker --context "$stack_runtime_name" "$@" ;;
    *) stack_runtime_error 'no container runtime is selected'; return 2 ;;
  esac
}

stack_engine_pinned() {
  stack_engine_command stack_clean_env "$@"
}

stack_engine() {
  stack_runtime_verify_endpoint || return $?
  stack_engine_pinned "$@"
}

stack_bounded_command() {
  stack_clean_env python3 "$project_dir/lib/stack_helpers.py" bounded-output \
    "$stack_command_seconds" "$stack_command_bytes" "$@"
}

stack_engine_bounded() (
  stack_command_seconds=$1
  stack_command_bytes=$2
  shift 2
  stack_runtime_verify_endpoint || exit $?
  stack_engine_command stack_bounded_command "$@"
)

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
  stack_engine stop -t "$stack_stop_timeout" "$@"
}

# For leak and failed verdicts. When endpoint verification failed due to a
# metadata outage, the retry stays pinned to the saved name; when the target was
# specifically repointed to another endpoint, refuse name-based routing and retry
# only via an explicit local unix:// socket endpoint.
stack_stop_immediately() {
  stack_stop_status=0
  stack_stop 0 "$@" || stack_stop_status=$?
  [ "$stack_stop_status" -ne 0 ] || return 0
  if [ "$stack_stop_status" -eq 3 ]; then
    case "$stack_runtime_endpoint_value" in
      unix://*)
        stack_clean_env "$stack_runtime_engine" -H "$stack_runtime_endpoint_value" \
          stop -t 0 "$@"
        return $?
        ;;
      *)
        return 2
        ;;
    esac
  fi
  stack_engine_pinned stop -t 0 "$@"
}

stack_compose_ready() {
  [ -z "${stack_compose_provider:-}" ] || return 0
  if [ "$stack_runtime_engine" = podman ]; then
    stack_podman_machine=''
    case "$stack_runtime_endpoint_value" in
      ssh://*)
        stack_machines=$(stack_metadata_command podman machine list --format json) || return 2
        stack_podman_machine=$(printf '%s\n' "$stack_machines" |
          stack_runtime_helper podman-machine-name -- "$stack_runtime_endpoint_value") || return 2
        ;;
    esac
    stack_podman_compose_target || return 2
    stack_runtime_verify_endpoint || return 2
    if ! stack_compose_version=$(stack_metadata_command podman --connection "$stack_runtime_name" \
        compose version) ||
      ! printf '%s\n' "$stack_compose_version" | stack_runtime_helper compose-version; then
      stack_runtime_error 'Podman requires a Docker Compose provider version 2.20 or newer; set PODMAN_COMPOSE_PROVIDER to the modern docker-compose executable'
      return 2
    fi
    if printf '%s\n' "$stack_compose_version" | stack_runtime_helper compose-ps-no-trunc; then
      stack_compose_no_trunc=1
    else
      stack_compose_no_trunc=0
    fi
    stack_compose_provider=podman
    return 0
  fi
  if stack_compose_version=$(stack_metadata_command docker compose version 2>/dev/null) &&
    printf '%s\n' "$stack_compose_version" | stack_runtime_helper compose-version; then
    if printf '%s\n' "$stack_compose_version" | stack_runtime_helper compose-ps-no-trunc; then
      stack_compose_no_trunc=1
    else
      stack_compose_no_trunc=0
    fi
    stack_compose_provider=plugin
  elif command -v docker-compose >/dev/null 2>&1 &&
    stack_compose_version=$(stack_metadata_command docker-compose version 2>/dev/null) &&
    printf '%s\n' "$stack_compose_version" | stack_runtime_helper compose-version; then
    if printf '%s\n' "$stack_compose_version" | stack_runtime_helper compose-ps-no-trunc; then
      stack_compose_no_trunc=1
    else
      stack_compose_no_trunc=0
    fi
    stack_compose_provider=standalone
  else
    stack_runtime_error 'install Docker Compose 2.20 or newer (plugin or modern standalone)'
    return 1
  fi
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
  if [ -z "$stack_previous_target" ]; then
    # Legacy installs used this named connection. An entirely new Docker
    # installation does not need Podman or a running Podman VM.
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
  python3 "$project_dir/lib/monitor-files.py" "$project_dir/.monitor" inspect-lock --require-unlocked || return 2
  if monitor_lock_holder >/dev/null || monitor_checker_holder >/dev/null; then
    stack_runtime_error 'a monitor or checker is still active; stop the previous stack before switching'
    return 2
  fi
  [ -z "$stack_previous_target" ] || stack_runtime_assert_empty "$stack_previous_target"
}

stack_runtime_save() {
  printf '%s\n' "$stack_runtime_json" |
    stack_runtime_helper runtime-save -- "$project_dir/.runtime.json"
}

stack_lifecycle_lock() {
  if [ "${STACK_LIFECYCLE_PID:-}" = "$$" ]; then
    stack_runtime_helper lifecycle-check "$project_dir"
  else
    exec python3 "$project_dir/lib/stack_helpers.py" lifecycle-exec \
      "$project_dir" "$project_dir/${0##*/}" "$@"
  fi
}
