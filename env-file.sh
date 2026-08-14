# shellcheck shell=sh
#
# One reader for the operator's `.env`. Sourced by start-stack.sh and
# check-connection.sh; not meant to be executed directly.
#
# It existed as two copies before this file did, and the two had already
# drifted on what an empty value means — the difference between reporting a
# typo and silently falling back to a built-in default.
#
# `export KEY=value` is deliberately not accepted. Compose does not read that
# form either, so accepting it here would let this file disagree with the one
# that actually renders the stack.

# Prints the value of KEY in FILE. Returns 1 when the file cannot be read, the
# key is absent, or the value is empty — an empty value is not a value, and
# treating it as one turns `IP_CHECK_URL=` into a silent fallback.
env_file_value() {
  [ -r "$1" ] || return 1
  python3 - "$1" "$2" <<'PY'
import sys
from pathlib import Path

env_path, key = sys.argv[1], sys.argv[2]
for raw_line in Path(env_path).read_text().splitlines():
    line = raw_line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    name, value = line.split("=", 1)
    if name.strip() != key:
        continue
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    if not value:
        raise SystemExit(1)
    print(value)
    raise SystemExit(0)
raise SystemExit(1)
PY
}
