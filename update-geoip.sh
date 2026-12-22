#!/bin/sh

set -eu

CDPATH=
code_dir=$(cd -- "$(dirname -- "$0")" && pwd)
project_dir=$code_dir

# shellcheck source=lib/container-runtime.sh
. "$code_dir/lib/container-runtime.sh"

db_path="${GEOIP_DB_PATH:-geoip/dbip-city-lite.mmdb}"
archive_max_bytes="${GEOIP_ARCHIVE_MAX_BYTES:-100663296}"
database_max_bytes="${GEOIP_DATABASE_MAX_BYTES:-201326592}"

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

usage() {
  printf 'Usage: %s\n' "${GLUETUN_STACK_PROG:-${0##*/}}"
  printf '\nDownload the current DB-IP City Lite database. It only names the location of the\n'
  printf 'exit address in reports; no safety check depends on it.\n'
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage >&2
      fail "unknown argument: $1"
      ;;
  esac
done

require_regular_destination() {
  if [ -L "$db_path" ] || { [ -e "$db_path" ] && [ ! -f "$db_path" ]; }; then
    fail "$db_path must be a regular file"
  fi
}

pass() {
  printf 'PASS: %s\n' "$*"
}

case "$archive_max_bytes" in
  ''|*[!0-9]*|0*) fail "GEOIP_ARCHIVE_MAX_BYTES must be a positive integer" ;;
esac
case "$database_max_bytes" in
  ''|*[!0-9]*|0*) fail "GEOIP_DATABASE_MAX_BYTES must be a positive integer" ;;
esac

command -v curl >/dev/null 2>&1 || fail "curl is not installed or is not on PATH"
stack_require_python || fail "python3 is not installed or is not on PATH"
stack_init_state_dir --create || fail "could not resolve stack state directory"
cd "$state_dir"

max_age_days="${GEOIP_DB_MAX_AGE_DAYS-$(stack_dotenv_default GEOIP_DB_MAX_AGE_DAYS 35)}"
[ -n "$max_age_days" ] || max_age_days=35
case "$max_age_days" in
  ''|*[!0-9]*|0?*) fail "GEOIP_DB_MAX_AGE_DAYS must be a non-negative integer" ;;
esac

helpers=$(stack_helper_script)
geoip_lookup="$code_dir/lib/geoip-lookup.py"

require_regular_destination

is_fresh=0
if [ -r "$db_path" ] && "$stack_python" "$helpers" geoip-fresh -- "$db_path" "$max_age_days" &&
  "$stack_python" "$geoip_lookup" --validate -- "$db_path"; then
  is_fresh=1
fi

if [ "$is_fresh" = "1" ]; then
  pass "local DB-IP City Lite database is current"
  exit 0
fi

mkdir -p -- "$(dirname -- "$db_path")"
tmp_dir=$(mktemp -d "${TMPDIR:-/tmp}/gluetun-geoip.XXXXXX")

# shellcheck disable=SC2329  # invoked from the traps below
cleanup() {
  rm -rf -- "$tmp_dir"
}

trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# The current month's release, then the previous one for the first days of a
# month before DB-IP has published.
releases=$("$stack_python" "$helpers" geoip-releases)

decompress_bounded() {
  "$stack_python" "$helpers" gunzip-bounded -- "$1" "$2" "$database_max_bytes"
}

for release in $releases; do
  archive="$tmp_dir/dbip-city-lite-${release}.mmdb.gz"
  candidate="$tmp_dir/dbip-city-lite-${release}.mmdb"
  url="https://download.db-ip.com/free/dbip-city-lite-${release}.mmdb.gz"
  printf 'Downloading DB-IP City Lite %s...\n' "$release"
  if curl --disable --noproxy '*' -fL --tlsv1.2 --proto '=https' --proto-redir '=https' \
    --max-redirs 5 --retry 1 --connect-timeout 15 --max-time 60 --retry-max-time 90 \
    --max-filesize "$archive_max_bytes" -o "$archive" -- "$url" &&
    decompress_bounded "$archive" "$candidate" &&
    "$stack_python" "$geoip_lookup" --validate -- "$candidate"
  then
    require_regular_destination
    "$stack_python" "$helpers" geoip-install -- "$candidate" "$db_path"
    pass "installed DB-IP City Lite $release at $db_path"
    exit 0
  fi
  rm -f -- "$archive" "$candidate"
done

if [ -r "$db_path" ] && "$stack_python" "$geoip_lookup" --validate -- "$db_path"; then
  printf 'WARN: GeoIP refresh failed; using the existing stale database at %s\n' "$db_path" >&2
  exit 0
fi

fail "could not download a valid DB-IP City Lite database"
