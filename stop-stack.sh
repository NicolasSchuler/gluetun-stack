#!/bin/sh

# Stop the stack cleanly and verify teardown. Delegates to the single-process
# Python implementation (`stop-cli`) while keeping `-h|--help` pure shell.
set -eu

CDPATH=
code_dir=$(cd -- "$(dirname -- "$0")" && pwd)

[ -r "$code_dir/lib/container-runtime.sh" ] || {
  printf 'FAIL: %s/lib/container-runtime.sh is missing or unreadable\n' "$code_dir" >&2
  exit 1
}
# shellcheck source=lib/container-runtime.sh
. "$code_dir/lib/container-runtime.sh"

case "${1:-}" in
  -h|--help)
    printf 'Usage: %s [--timeout SECONDS] [--runtime docker --context NAME | --runtime podman [--connection NAME]]\n' \
      "${GLUETUN_STACK_PROG:-${0##*/}}"
    printf '\nStop the stack and verify that nothing is left running. qBittorrent gets up to\n'
    printf '30 minutes to finish cleanly; --timeout 0 stops everything at once.\n\n'
    printf '  --timeout SECONDS  graceful window per service, overriding the\n'
    printf '                     stop_grace_period in compose.yaml\n'
    printf '  --runtime ...      only when .runtime.json is missing: the target the\n'
    printf '                     stack was started on; must match a saved record\n'
    printf '\nExit status: 0 stopped and verified, 2 stopped but a service did not exit\n'
    printf 'cleanly, 1 not verified as stopped.\n'
    exit 0
    ;;
esac

stack_require_python || {
  printf 'FAIL: python3 is not installed or is not on PATH\n' >&2
  exit 1
}
exec "$stack_python" "$(stack_helper_script)" stop-cli -- "$code_dir" "$@"
