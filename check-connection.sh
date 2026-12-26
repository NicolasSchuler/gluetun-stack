#!/bin/sh

# Verify the running stack fail-closed. Delegates to the single-process Python
# implementation (`check-cli`) while keeping `-h|--help` pure shell.
set -eu

CDPATH=
code_dir=$(cd -- "$(dirname -- "$0")" && pwd)

[ -r "$code_dir/lib/container-runtime.sh" ] || {
  printf 'UNKNOWN: %s/lib/container-runtime.sh is missing or unreadable\n' "$code_dir" >&2
  exit 2
}
# shellcheck source=lib/container-runtime.sh
. "$code_dir/lib/container-runtime.sh"

case "${1:-}" in
  -h|--help)
    printf 'Usage: %s\n' "${GLUETUN_STACK_PROG:-${0##*/}}"
    cat <<'EOF'

Verify the running stack: exit address, firewall, DNS, qBittorrent's settings,
and that nothing is reachable from outside this Mac. A leak stops the stack at
once.

Environment
  SHOW_IPS=1   Print the observed addresses (they are hidden by default)

Exit status
  0  every check passed
  1  FAIL: something unsafe was observed
  2  UNKNOWN: a check could not be made; this says nothing about safety
  3  LEAK: traffic left outside the VPN; the stack was stopped
  4  LEAK: as 3, but stopping was incomplete; run the stop command with
     --timeout 0 now
  5  NOT READY: the stack is still connecting, and traffic is blocked
EOF
    exit 0
    ;;
esac

stack_require_python || {
  printf 'UNKNOWN: python3 is not installed or is not on PATH\n' >&2
  exit 2
}
exec "$stack_python" "$(stack_helper_script)" check-cli -- "$code_dir" "$@"
