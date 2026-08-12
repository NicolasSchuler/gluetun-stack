#!/bin/sh

# shellcheck shell=sh
#
# Shared Compose boundary. The explicit project, Compose file, and interpolation
# file prevent shell or dotenv COMPOSE_* settings from redirecting lifecycle
# commands to another project or definition. Lifecycle scripts source this file;
# operators can execute it directly for logs, pull, and other Compose commands.

stack_compose() {
  stack_compose_env_file=$1
  shift

  env \
    -u COMPOSE_FILE \
    -u COMPOSE_PROJECT_NAME \
    -u COMPOSE_PROFILES \
    -u COMPOSE_ENV_FILES \
    -u COMPOSE_DISABLE_ENV_FILE \
    -u COMPOSE_PATH_SEPARATOR \
    podman compose \
    --project-name gluetun-stack \
    --file "$project_dir/compose.yaml" \
    --env-file "$stack_compose_env_file" \
    "$@"
}

if [ "${0##*/}" = "stack-compose.sh" ]; then
  set -eu

  CDPATH=
  project_dir=$(cd -- "$(dirname -- "$0")" && pwd)
  cd "$project_dir"
  [ -f .env ] || {
    printf 'FAIL: .env is missing; copy .env.example and set DOWNLOADS_PATH\n' >&2
    exit 1
  }
  stack_compose "$project_dir/.env" "$@"
fi
