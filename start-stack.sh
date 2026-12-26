#!/bin/sh

# Preflight, start, verify, and monitor the stack. Delegates to the
# single-process Python implementation (`start-cli`) while keeping `-h|--help`
# pure shell.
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
    printf 'Usage: %s [--interactive] [--runtime docker --context NAME | --runtime podman [--connection NAME]]\n' \
      "${GLUETUN_STACK_PROG:-${0##*/}}"
    cat <<'EOF'

Start the stack, verify it, and start the monitor. If the checks do not pass in
time, the containers are stopped and removed again.

  --interactive     Choose the VPN mode and exit countries first
  --runtime ...     Container runtime to use; needed only for the first start

Environment
  CHECK_ONLY=1               Check the setup without starting any container
  AUTO_START_VM=1            Start the saved runtime's VM first if it is stopped
  MONITOR_DISABLE=1          Do not start the monitor
  STARTUP_TIMEOUT_SECONDS=N  How long to wait for a verified connection (180)

Exit status: 0 when the stack is verified, anything else when it is not running.
EOF
    exit 0
    ;;
esac

stack_require_python || {
  printf 'FAIL: python3 is not installed or is not on PATH\n' >&2
  exit 1
}
exec "$stack_python" "$(stack_helper_script)" start-cli -- "$code_dir" "$@"
