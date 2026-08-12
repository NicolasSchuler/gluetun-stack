# shellcheck shell=sh
# shellcheck disable=SC2034  # the values below are consumed by the sourcing script
#
# Shared Proton VPN mode table. Sourced by start-stack.sh and
# check-connection.sh; not meant to be executed directly.
#
# A mode is a human-facing name for one supported combination of three Gluetun
# switches. Only the combinations below are supported, so an unrecognized one is
# reported rather than guessed at.
#
# | Mode                | VPN_PORT_FORWARDING | PORT_FORWARD_ONLY | SECURE_CORE_ONLY |
# | ------------------- | ------------------- | ----------------- | ---------------- |
# | port-forwarding     | on                  | on                | off              |
# | secure-core         | off                 | off               | on               |
# | port-forwarding-off | off                 | off               | off              |

VPN_MODE_NAMES='port-forwarding, secure-core, port-forwarding-off'

# Prints the mode name for a flag triple, or returns 1 if the combination is
# not one this stack supports.
vpn_mode_from_flags() {
  case "$1:$2:$3" in
    on:on:off) printf 'port-forwarding\n' ;;
    off:off:on) printf 'secure-core\n' ;;
    off:off:off) printf 'port-forwarding-off\n' ;;
    *) return 1 ;;
  esac
}

# Sets vpn_port_forwarding, port_forward_only and secure_core_only for a mode
# name, or returns 1 if the name is unknown.
vpn_flags_from_mode() {
  case "$1" in
    port-forwarding)
      vpn_port_forwarding=on
      port_forward_only=on
      secure_core_only=off
      ;;
    secure-core)
      vpn_port_forwarding=off
      port_forward_only=off
      secure_core_only=on
      ;;
    port-forwarding-off)
      vpn_port_forwarding=off
      port_forward_only=off
      secure_core_only=off
      ;;
    *)
      return 1
      ;;
  esac
}
