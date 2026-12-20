#!/bin/sh

# shellcheck shell=sh
#
# Shared Compose boundary. The explicit project, Compose file, and interpolation
# file prevent shell or dotenv COMPOSE_* settings from redirecting lifecycle
# commands to another project or definition. Lifecycle scripts source this file;
# operators can execute it directly for logs, pull, and other Compose commands.

if [ "${0##*/}" = "stack-compose.sh" ]; then
  set -eu
  CDPATH=
  code_dir=$(cd -- "$(dirname -- "$0")" && pwd)
  project_dir=$code_dir
fi

# shellcheck source=lib/container-runtime.sh
. "$code_dir/lib/container-runtime.sh"

stack_profile=full
stack_proxy_enabled=0
stack_proxy_port=8888
stack_watch_enabled=0
stack_tracker_mode=public
stack_trackers_sync_enabled=1
stack_active_services='gluetun qbittorrent trackers-sync'

stack_resolve_topology() {
  stack_topo_env=${1:-$state_dir/.env}
  stack_topo_out=$(stack_runtime_helper stack-topology -- "$stack_topo_env") || return 1
  {
    IFS= read -r stack_profile || stack_profile='full'
    IFS= read -r stack_proxy_enabled || stack_proxy_enabled='0'
    # shellcheck disable=SC2034  # used by scripts sourcing stack-compose.sh
    IFS= read -r stack_proxy_port || stack_proxy_port='8888'
    IFS= read -r stack_active_services || stack_active_services='gluetun qbittorrent trackers-sync'
    IFS= read -r stack_watch_enabled || stack_watch_enabled='0'
    # shellcheck disable=SC2034  # used by scripts sourcing stack-compose.sh
    IFS= read -r stack_tracker_mode || stack_tracker_mode='public'
    IFS= read -r stack_trackers_sync_enabled || stack_trackers_sync_enabled='1'
  } <<EOF
$stack_topo_out
EOF
}

stack_compose_run() {
  stack_compose_runner=$1
  stack_compose_env_file=$2
  shift 2

  stack_compose_ready || return 1
  stack_runtime_verify_endpoint || return 2
  stack_resolve_topology "$stack_compose_env_file" || return 1
  if [ "$stack_profile" = "vpn-only" ]; then
    set -- --project-name "$stack_project_name" \
      --project-directory "$state_dir" \
      --file "$code_dir/compose.vpn-only.yaml" \
      --file "$code_dir/compose.proxy.yaml" \
      --file "$code_dir/compose.proxy.$stack_runtime_engine.yaml" \
      --env-file "$stack_compose_env_file" "$@"
  else
    # Append the ordered Compose overlay flags after the caller's arguments,
    # then rotate the caller's arguments back to the end to preserve quoting
    # even when paths contain spaces.
    stack_orig_count=$#
    set -- "$@" \
      --project-name "$stack_project_name" \
      --project-directory "$state_dir" \
      --file "$code_dir/compose.yaml" \
      --file "$code_dir/compose.$stack_runtime_engine.yaml"
    if [ "$stack_trackers_sync_enabled" = "1" ]; then
      set -- "$@" \
        --file "$code_dir/compose.trackers.yaml" \
        --file "$code_dir/compose.trackers.$stack_runtime_engine.yaml"
    fi
    if [ "$stack_proxy_enabled" = "1" ]; then
      set -- "$@" \
        --file "$code_dir/compose.proxy.yaml" \
        --file "$code_dir/compose.proxy.$stack_runtime_engine.yaml"
    fi
    if [ "$stack_watch_enabled" = "1" ]; then
      set -- "$@" --file "$code_dir/compose.watch.yaml"
    fi
    set -- "$@" --env-file "$stack_compose_env_file"
    stack_rot_idx=0
    while [ "$stack_rot_idx" -lt "$stack_orig_count" ]; do
      set -- "$@" "$1"
      shift
      stack_rot_idx=$((stack_rot_idx + 1))
    done
  fi
  case "$stack_compose_provider" in
    podman)
      stack_podman_compose_target || return 2
      set -- podman --connection "$stack_runtime_name" compose "$@"
      ;;
    plugin) set -- docker --context "$stack_runtime_name" compose "$@" ;;
    standalone) set -- docker-compose "$@" ;;
    *) stack_runtime_error 'unsupported Compose provider'; return 2 ;;
  esac

  # Explicit environment values also beat routing variables in a dotenv file.
  # Podman supplies its provider's socket itself; an empty Docker context keeps
  # the provider from inheriting the user's unrelated global Docker selection.
  if [ "$stack_runtime_engine" = docker ]; then
    set -- env DOCKER_CONTEXT="$stack_runtime_name" \
      DOCKER_HOST="$stack_runtime_endpoint_value" DOCKER_TLS_VERIFY= DOCKER_CERT_PATH= "$@"
  else
    # podman-compose launches fresh podman processes, so carry the explicit
    # connection through their environment as well as the outer CLI flag.
    set -- env CONTAINER_CONNECTION="$stack_runtime_name" \
      DOCKER_CONTEXT= DOCKER_TLS_VERIFY= DOCKER_CERT_PATH= "$@"
  fi
  "$stack_compose_runner" env \
    -u COMPOSE_FILE \
    -u COMPOSE_PROFILES \
    -u COMPOSE_ENV_FILES \
    -u COMPOSE_DISABLE_ENV_FILE \
    -u COMPOSE_PATH_SEPARATOR \
    -u COMPOSE_STATUS_STDOUT \
    COMPOSE_PROJECT_NAME="$stack_project_name" \
    COMPOSE_IGNORE_ORPHANS=false \
    COMPOSE_REMOVE_ORPHANS=false \
    STACK_ASSETS_DIR="$stack_assets_dir" \
    STACK_STATE_DIR="$state_dir" \
    "$@"
}

stack_compose() {
  stack_compose_run stack_clean_env "$@"
}

stack_compose_bounded() {
  stack_command_seconds=$1
  stack_command_bytes=$2
  stack_compose_env_file=$3
  shift 3
  stack_compose_ready || return 1
  if [ "$code_dir" = "$state_dir" ]; then
    stack_runtime_helper verified-compose "$stack_command_seconds" "$stack_command_bytes" \
      "$stack_compose_provider" "$stack_runtime_engine" "$stack_runtime_name" \
      "$stack_runtime_endpoint_value" "${stack_podman_machine:-}" \
      "$code_dir" "$stack_compose_env_file" -- "$@"
  else
    stack_runtime_helper verified-compose \
      --state-dir "$state_dir" --assets-dir "$stack_assets_dir" \
      "$stack_command_seconds" "$stack_command_bytes" \
      "$stack_compose_provider" "$stack_runtime_engine" "$stack_runtime_name" \
      "$stack_runtime_endpoint_value" "${stack_podman_machine:-}" \
      "$code_dir" "$stack_compose_env_file" -- "$@"
  fi
}

# One Compose listing for the services monitored as a unit. Include stopped
# containers so a restart stays distinguishable from a missing service.
stack_read_service_ids() {
  stack_compose_ready || return 2
  stack_resolve_topology "$state_dir/.env" || return 2
  # Word-split the fixed allowlisted service names from stack-topology.
  # shellcheck disable=SC2086
  if [ "$stack_compose_no_trunc" -eq 1 ]; then
    stack_inventory_json=$(stack_compose_bounded 15 262144 "$state_dir/.env" ps -a --no-trunc \
      --format json $stack_active_services) || return 2
  else
    stack_inventory_json=$(stack_compose_bounded 15 262144 "$state_dir/.env" ps -a \
      --format json $stack_active_services) || return 2
  fi
  stack_inv_status=0
  stack_inventory=$(printf '%s' "$stack_inventory_json" |
    stack_runtime_helper compose-inventory --include-proxy --check-labels 2>/dev/null) ||
    stack_inv_status=$?
  if [ "$stack_inv_status" -eq 3 ]; then
    stack_labels_file=$(mktemp "${TMPDIR:-/tmp}/gluetun-compose-labels.XXXXXX") || return 2
    set --
    while IFS= read -r stack_cid; do
      [ -z "$stack_cid" ] || set -- "$@" "$stack_cid"
    done <<EOF
$stack_inventory
EOF
    if [ "$#" -gt 0 ]; then
      if ! stack_engine_bounded 10 65536 inspect \
        --format '{{.Id}}={{index .Config.Labels "com.docker.compose.oneoff"}}' \
        "$@" >"$stack_labels_file" 2>/dev/null; then
        rm -f "$stack_labels_file"
        return 2
      fi
    fi
    stack_inventory=$(printf '%s' "$stack_inventory_json" |
      stack_runtime_helper compose-inventory --include-proxy --labels-file "$stack_labels_file") || {
      rm -f "$stack_labels_file"
      return 2
    }
    rm -f "$stack_labels_file"
  elif [ "$stack_inv_status" -ne 0 ]; then
    return 2
  fi
  IFS=' ' read -r gluetun_id qbt_id sync_id proxy_id <<EOF
$stack_inventory
EOF
  [ "$gluetun_id" != '-' ] || gluetun_id=''
  [ "$qbt_id" != '-' ] || qbt_id=''
  [ "$sync_id" != '-' ] || sync_id=''
  [ "$proxy_id" != '-' ] || proxy_id=''
}

if [ "${0##*/}" = "stack-compose.sh" ]; then
  stack_compose_mutating=0
  case "${1:-}" in
    -h|--help)
      printf 'Usage: stack-compose.sh SUBCOMMAND [ARGS...]\n'
      printf 'Uses the saved runtime and fixed project files; select a runtime with start-stack.sh.\n'
      exit 0
      ;;
    config|ps|logs|images|ls|version|help|top|port|events|stats|volumes) ;;
    '') printf 'Usage: stack-compose.sh SUBCOMMAND [ARGS...]\n' >&2; exit 1 ;;
    -*) printf 'Supply a Compose subcommand first; project and file selection are fixed\n' >&2; exit 1 ;;
    *)
      stack_compose_mutating=1
      ;;
  esac
  stack_require_python || {
    printf 'FAIL: python3 is not installed or is not on PATH\n' >&2
    exit 1
  }
  if [ "$stack_compose_mutating" -eq 1 ]; then
    stack_init_state_dir --create || exit 1
    cd "$state_dir"
    stack_lifecycle_lock "$@" || exit 1
  else
    stack_init_state_dir || exit 1
    [ -d "$state_dir" ] || {
      printf 'FAIL: stack state directory does not exist: %s\n' "$state_dir" >&2
      exit 1
    }
    cd "$state_dir"
  fi
  stack_init_status=0
  stack_runtime_init || stack_init_status=$?
  case "$stack_init_status" in
    0) ;;
    3) exit 2 ;;
    *) exit 1 ;;
  esac
  if [ "$stack_compose_mutating" -eq 1 ]; then
    stack_runtime_preflight || exit 1
    case "$1" in
      down|stop|rm|kill|pause|pull) ;;
      *)
        stack_runtime_require_loopback_publication || exit 1
        stack_stage_assets || exit 1
        ;;
    esac
  fi
  [ -f .env ] || {
    printf 'FAIL: .env is missing; copy .env.example and set DOWNLOADS_PATH\n' >&2
    exit 1
  }
  stack_compose "$state_dir/.env" "$@"
fi
