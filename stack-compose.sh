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
  project_dir=$(cd -- "$(dirname -- "$0")" && pwd)
  cd "$project_dir"
fi

# shellcheck source=lib/container-runtime.sh
. "$project_dir/lib/container-runtime.sh"

stack_compose() {
  stack_compose_env_file=$1
  shift

  stack_compose_ready || return 1
  stack_runtime_verify_endpoint || return 2
  set -- --project-name gluetun-stack \
    --file "$project_dir/compose.yaml" \
    --file "$project_dir/compose.$stack_runtime_engine.yaml" \
    --env-file "$stack_compose_env_file" "$@"
  case "$stack_compose_provider" in
    podman)
      stack_podman_compose_target || return 2
      set -- podman --connection "$stack_runtime_name" compose "$@"
      ;;
    plugin) set -- docker --context "$stack_runtime_name" compose "$@" ;;
    standalone) set -- docker-compose "$@" ;;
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
  stack_clean_env env \
    -u COMPOSE_FILE \
    -u COMPOSE_PROJECT_NAME \
    -u COMPOSE_PROFILES \
    -u COMPOSE_ENV_FILES \
    -u COMPOSE_DISABLE_ENV_FILE \
    -u COMPOSE_PATH_SEPARATOR \
    "$@"
}

if [ "${0##*/}" = "stack-compose.sh" ]; then
  stack_compose_mutating=0
  case "${1:-}" in
    -h|--help)
      printf 'Usage: stack-compose.sh SUBCOMMAND [ARGS...]\n'
      printf 'Uses the saved runtime and fixed project files; select a runtime with start-stack.sh.\n'
      exit 0
      ;;
    config|ps|logs|images|ls|version|help|top|port|events) ;;
    '') printf 'Usage: stack-compose.sh SUBCOMMAND [ARGS...]\n' >&2; exit 1 ;;
    -*) printf 'Supply a Compose subcommand first; project and file selection are fixed\n' >&2; exit 1 ;;
    *)
      stack_lifecycle_lock "$@" || exit 1
      stack_compose_mutating=1
      ;;
  esac
  stack_runtime_init || exit 1
  if [ "$stack_compose_mutating" -eq 1 ]; then
    stack_runtime_preflight || exit 1
  fi
  [ -f .env ] || {
    printf 'FAIL: .env is missing; copy .env.example and set DOWNLOADS_PATH\n' >&2
    exit 1
  }
  stack_compose "$project_dir/.env" "$@"
fi
