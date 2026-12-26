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
stack_socks5_enabled=0
stack_socks5_port=1080
stack_watch_enabled=0
stack_tracker_mode=public
stack_trackers_sync_enabled=1
stack_wireguard_mtu=''
stack_active_services='gluetun qbittorrent trackers-sync'

stack_resolve_topology() {
  stack_topo_env=${1:-$state_dir/.env}
  stack_topo_out=$(stack_runtime_helper stack-topology -- "$stack_topo_env") || return 1
  {
    # shellcheck disable=SC2034  # used by scripts sourcing stack-compose.sh
    IFS= read -r stack_profile || stack_profile='full'
    # shellcheck disable=SC2034
    IFS= read -r stack_proxy_enabled || stack_proxy_enabled='0'
    # shellcheck disable=SC2034
    IFS= read -r stack_proxy_port || stack_proxy_port='8888'
    # shellcheck disable=SC2034
    IFS= read -r stack_active_services || stack_active_services='gluetun qbittorrent trackers-sync'
    # shellcheck disable=SC2034
    IFS= read -r stack_watch_enabled || stack_watch_enabled='0'
    # shellcheck disable=SC2034
    IFS= read -r stack_tracker_mode || stack_tracker_mode='public'
    # shellcheck disable=SC2034
    IFS= read -r stack_trackers_sync_enabled || stack_trackers_sync_enabled='1'
    # Line 8 reports mtu_enabled (unused by shell callers; consume to stay aligned).
    IFS= read -r _ || :
    # shellcheck disable=SC2034
    IFS= read -r stack_wireguard_mtu || stack_wireguard_mtu=''
    # shellcheck disable=SC2034
    IFS= read -r stack_socks5_enabled || stack_socks5_enabled='0'
    # shellcheck disable=SC2034
    IFS= read -r stack_socks5_port || stack_socks5_port='1080'
  } <<EOF
$stack_topo_out
EOF
}




if [ "${0##*/}" = "stack-compose.sh" ]; then
  case "${1:-}" in
    -h|--help)
      printf 'Usage: %s SUBCOMMAND [ARGS...]\n' "${GLUETUN_STACK_PROG:-stack-compose.sh}"
      printf '\nRun a Compose command against this stack, for example: logs gluetun\n'
      printf 'The runtime and the project files are fixed. The start command chooses the runtime.\n'
      exit 0
      ;;
  esac
  stack_require_python || {
    printf 'FAIL: python3 is not installed or is not on PATH\n' >&2
    exit 1
  }
  exec "$stack_python" "$(stack_helper_script)" compose-cli -- "$code_dir" "$@"
fi
