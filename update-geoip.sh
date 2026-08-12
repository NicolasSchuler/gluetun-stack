#!/bin/sh

set -eu

CDPATH=
project_dir=$(cd -- "$(dirname -- "$0")" && pwd)
cd "$project_dir"

db_path="${GEOIP_DB_PATH:-geoip/dbip-city-lite.mmdb}"
max_age_days="${GEOIP_DB_MAX_AGE_DAYS:-35}"
archive_max_bytes="${GEOIP_ARCHIVE_MAX_BYTES:-100663296}"
database_max_bytes="${GEOIP_DATABASE_MAX_BYTES:-201326592}"

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

pass() {
  printf 'PASS: %s\n' "$*"
}

case "$max_age_days" in
  ''|*[!0-9]*) fail "GEOIP_DB_MAX_AGE_DAYS must be a non-negative integer" ;;
esac
case "$archive_max_bytes" in
  ''|*[!0-9]*|0) fail "GEOIP_ARCHIVE_MAX_BYTES must be a positive integer" ;;
esac
case "$database_max_bytes" in
  ''|*[!0-9]*|0) fail "GEOIP_DATABASE_MAX_BYTES must be a positive integer" ;;
esac

command -v curl >/dev/null 2>&1 || fail "curl is not installed or is not on PATH"
command -v python3 >/dev/null 2>&1 || fail "python3 is not installed or is not on PATH"

is_fresh=0
if [ -r "$db_path" ] && python3 ./geoip-lookup.py --validate "$db_path"; then
  if python3 - "$db_path" "$max_age_days" <<'PY'
import os
import sys
import time

age_seconds = max(0, time.time() - os.stat(sys.argv[1]).st_mtime)
raise SystemExit(0 if age_seconds <= int(sys.argv[2]) * 86400 else 1)
PY
  then
    is_fresh=1
  fi
fi

if [ "$is_fresh" = "1" ]; then
  pass "local DB-IP City Lite database is current"
  exit 0
fi

mkdir -p "$(dirname "$db_path")"
tmp_dir=$(mktemp -d "${TMPDIR:-/tmp}/gluetun-geoip.XXXXXX")
destination_tmp="${db_path}.tmp.$$"

# shellcheck disable=SC2329  # invoked from the traps below
cleanup() {
  rm -rf "$tmp_dir"
  rm -f "$destination_tmp"
}

# A signal handler that does not exit would let the caller resume the loop
# below, so the signal traps terminate explicitly.
trap cleanup EXIT
trap 'cleanup; exit 130' HUP INT TERM

releases=$(python3 - <<'PY'
from datetime import date

today = date.today()
print(f"{today.year:04d}-{today.month:02d}")
if today.month == 1:
    print(f"{today.year - 1:04d}-12")
else:
    print(f"{today.year:04d}-{today.month - 1:02d}")
PY
)

decompress_bounded() {
  python3 - "$1" "$2" "$database_max_bytes" <<'PY'
import gzip
import sys
from pathlib import Path

source = Path(sys.argv[1])
destination = Path(sys.argv[2])
limit = int(sys.argv[3])
written = 0

try:
    with gzip.open(source, "rb") as compressed, destination.open("xb") as output:
        while chunk := compressed.read(1024 * 1024):
            written += len(chunk)
            if written > limit:
                raise ValueError(f"expanded database exceeds {limit} bytes")
            output.write(chunk)
except (EOFError, OSError, ValueError) as exc:
    destination.unlink(missing_ok=True)
    print(f"invalid DB-IP archive: {exc}", file=sys.stderr)
    raise SystemExit(1)
PY
}

for release in $releases; do
  archive="$tmp_dir/dbip-city-lite-${release}.mmdb.gz"
  candidate="$tmp_dir/dbip-city-lite-${release}.mmdb"
  url="https://download.db-ip.com/free/dbip-city-lite-${release}.mmdb.gz"
  printf 'Downloading DB-IP City Lite %s...\n' "$release"
  if curl --disable -fL --proto '=https' --proto-redir '=https' \
    --retry 2 --connect-timeout 15 --max-time 300 \
    --max-filesize "$archive_max_bytes" -o "$archive" "$url" &&
    decompress_bounded "$archive" "$candidate" &&
    python3 ./geoip-lookup.py --validate "$candidate"
  then
    install -m 644 "$candidate" "$destination_tmp"
    mv -f "$destination_tmp" "$db_path"
    pass "installed DB-IP City Lite $release at $db_path"
    exit 0
  fi
done

if [ -r "$db_path" ] && python3 ./geoip-lookup.py --validate "$db_path"; then
  printf 'WARN: GeoIP refresh failed; using the existing stale database at %s\n' "$db_path" >&2
  exit 0
fi

fail "could not download a valid DB-IP City Lite database"
