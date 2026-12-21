#!/bin/sh
# Synchronize public BitTorrent trackers into qBittorrent inside Gluetun's
# network namespace. Executed as the entrypoint of `trackers-sync` (only when
# STACK_PROFILE=full and TRACKER_MODE=public).
#
# Trust boundaries:
# - Downloads the remote list over the VPN namespace via a byte-bounded FIFO so
#   an oversized or slow upstream response cannot exhaust container memory/disk.
# - Filters every tracker URL through `tracker_url_awk`, rejecting non-http/udp
#   schemes and all loopback, RFC 1918, CGNAT, link-local, and non-global IPv6
#   destinations (preventing SSRF/local-network announces).
# - Exit codes: 0 on clean run-once sync, 1 on invalid configuration, 129/130/143
#   on HUP/INT/TERM after cancelling active child PIDs and cleaning temp files.

set -eu

export LC_ALL=C
umask 077

TRACKERS_URL=${TRACKERS_URL:-https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_best.txt}
QBITTORRENT_URL=${QBITTORRENT_URL:-http://127.0.0.1:8080}
SYNC_INTERVAL_SECONDS=${SYNC_INTERVAL_SECONDS:-86400}
RETRY_INTERVAL_SECONDS=${RETRY_INTERVAL_SECONDS:-300}
QBITTORRENT_READY_RETRY_SECONDS=${QBITTORRENT_READY_RETRY_SECONDS:-5}
QBITTORRENT_READY_MAX_ATTEMPTS=${QBITTORRENT_READY_MAX_ATTEMPTS:-60}
MAX_TRACKERS=${MAX_TRACKERS:-200}
MAX_DOWNLOAD_BYTES=${MAX_DOWNLOAD_BYTES:-65536}
MAX_PREFERENCES_BYTES=${MAX_PREFERENCES_BYTES:-524288}
TRACKERS_SYNC_RUN_ONCE=${TRACKERS_SYNC_RUN_ONCE:-0}

QBITTORRENT_URL=${QBITTORRENT_URL%/}
tmp_dir=''
raw_file=''
normalized_file=''
json_file=''
encoded_file=''
expected_trackers_file=''
preferences_file=''
download_fifo=''
download_status_file=''
sleep_pid=
download_pid=
consumer_pid=
qbt_pid=

log() {
  printf '%s trackers-sync: %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"
}

fail() {
  log "FAIL: $*" >&2
  exit 1
}

require_positive_integer() {
  name=$1
  value=$2
  case "$value" in
    ''|*[!0-9]*|0*) fail "$name must be a positive integer" ;;
  esac
}

cleanup_files() {
  [ -n "$tmp_dir" ] || return 0
  rm -f "$raw_file" "$normalized_file" "$json_file" "$encoded_file" \
    "$expected_trackers_file" "$preferences_file" "$download_fifo" \
    "$download_status_file"
}

cleanup_exit() {
  cleanup_files
  [ -z "$tmp_dir" ] || rm -rf "$tmp_dir"
}

terminate() {
  signal_status=$1
  if [ -n "$sleep_pid" ]; then
    kill "$sleep_pid" 2>/dev/null || :
  fi
  if [ -n "$download_pid" ]; then
    kill "$download_pid" 2>/dev/null || :
  fi
  if [ -n "$consumer_pid" ]; then
    kill "$consumer_pid" 2>/dev/null || :
  fi
  if [ -n "$qbt_pid" ]; then
    kill "$qbt_pid" 2>/dev/null || :
  fi
  exit "$signal_status"
}

run_cancellable() {
  "$@" &
  qbt_pid=$!
  qbt_status=0
  wait "$qbt_pid" || qbt_status=$?
  qbt_pid=
  return "$qbt_status"
}

sleep_for() {
  sleep "$1" &
  sleep_pid=$!
  wait "$sleep_pid" || :
  sleep_pid=
}

trap cleanup_exit EXIT
trap 'terminate 129' HUP
trap 'terminate 130' INT
trap 'terminate 143' TERM

for required_command in awk cat date grep head mkfifo mktemp rm sleep timeout tr wc wget; do
  command -v "$required_command" >/dev/null 2>&1 ||
    fail "required command is unavailable: $required_command"
done

tracker_url_awk='
  function hex_to_int(s,    i, c, v, pos) {
    v = 0
    for (i = 1; i <= length(s); i++) {
      c = substr(s, i, 1)
      pos = index("0123456789abcdef", c)
      if (pos == 0) return -1
      v = v * 16 + (pos - 1)
    }
    return v
  }
  function is_safe_ipv6(h,    dbl, left_str, right_str, left_parts, right_parts, nl, nr, i, g, total, v4, nv, k, oct, fill, out, idx) {
    if (h !~ /^[0-9a-f:.]+$/) return 0
    if (index(h, ":::") != 0) return 0
    if (h ~ /^:[^:]/ || h ~ /[^:]:$/) return 0
    dbl = index(h, "::")
    if (dbl > 0) {
      left_str = substr(h, 1, dbl - 1)
      right_str = substr(h, dbl + 2)
      if (index(right_str, "::") != 0) return 0
      nl = (left_str == "" ? 0 : split(left_str, left_parts, ":"))
      nr = (right_str == "" ? 0 : split(right_str, right_parts, ":"))
    } else {
      nl = 0
      nr = split(h, right_parts, ":")
    }
    total = 0
    for (i = 1; i <= nl; i++) {
      if (left_parts[i] !~ /^[0-9a-f]+$/ || length(left_parts[i]) < 1 || length(left_parts[i]) > 4) return 0
      total++
      g[total] = hex_to_int(left_parts[i])
      if (g[total] < 0) return 0
    }
    for (i = 1; i <= nr; i++) {
      if (i == nr && index(right_parts[i], ".") != 0) {
        nv = split(right_parts[i], v4, ".")
        if (nv != 4) return 0
        for (k = 1; k <= 4; k++) {
          if (v4[k] !~ /^(0|[1-9][0-9]*)$/) return 0
          oct = v4[k] + 0
          if (oct < 0 || oct > 255) return 0
        }
        total++
        g[total] = (v4[1] + 0) * 256 + (v4[2] + 0)
        total++
        g[total] = (v4[3] + 0) * 256 + (v4[4] + 0)
      } else {
        if (right_parts[i] !~ /^[0-9a-f]+$/ || length(right_parts[i]) < 1 || length(right_parts[i]) > 4) return 0
        total++
        g[total] = hex_to_int(right_parts[i])
        if (g[total] < 0) return 0
      }
    }
    if (dbl > 0) {
      if (total >= 8) return 0
      fill = 8 - total
      idx = 0
      for (i = 1; i <= nl; i++) out[++idx] = g[i]
      for (i = 1; i <= fill; i++) out[++idx] = 0
      for (i = nl + 1; i <= total; i++) out[++idx] = g[i]
    } else {
      if (total != 8) return 0
      for (i = 1; i <= 8; i++) out[i] = g[i]
    }
    if (out[1] < 8192 || out[1] > 16383) return 0
    if (out[1] == 8194) return 0
    return 1
  }
  function is_safe_tracker_url(url,    rest, auth, host, port, h, had_dot, n, parts, i, a, b, all_num) {
    if (url !~ /^[!-~]+$/) return 0
    if (url !~ /^(udp|http|https|ws|wss):\/\/[^[:space:]]+$/) return 0
    if (index(url, "\"") != 0 || index(url, "\\") != 0 || length(url) > 2048) return 0
    rest = url
    sub(/^(udp|http|https|ws|wss):\/\//, "", rest)
    auth = rest
    sub(/[\/?#].*$/, "", auth)
    if (auth == "" || index(auth, "@") != 0) return 0
    if (auth ~ /^\[/) {
      if (auth !~ /^\[[^]]+\](:[0-9]+)?$/) return 0
      host = auth
      sub(/^\[/, "", host)
      sub(/\](:[0-9]+)?$/, "", host)
      if (auth ~ /\]:/) {
        port = auth
        sub(/^.*\]:/, "", port)
        if (port ~ /^0/ || (port + 0) < 1 || (port + 0) > 65535) return 0
      }
      return is_safe_ipv6(tolower(host))
    }
    host = auth
    if (index(auth, ":") != 0) {
      host = auth
      sub(/:.*$/, "", host)
      port = auth
      sub(/^[^:]*:/, "", port)
      if (port !~ /^[0-9]+$/ || port ~ /^0/ || (port + 0) < 1 || (port + 0) > 65535) return 0
    }
    h = tolower(host)
    if (h == "" || length(h) > 253) return 0
    had_dot = (substr(h, length(h), 1) == ".")
    if (had_dot) h = substr(h, 1, length(h) - 1)
    if (h == "" || h !~ /^[a-z0-9.-]+$/) return 0
    if (h == "localhost" || h ~ /\.(localhost|local|localdomain|internal|home\.arpa)$/) return 0
    if (h ~ /^\./ || h ~ /\.$/ || h ~ /\.\./) return 0
    n = split(h, parts, ".")
    if (n < 2) return 0
    all_num = 1
    for (i = 1; i <= n; i++) {
      if (length(parts[i]) < 1 || length(parts[i]) > 63) return 0
      if (parts[i] ~ /^-/ || parts[i] ~ /-$/) return 0
      if (parts[i] !~ /^(0x[0-9a-f]+|[0-9]+)$/) all_num = 0
    }
    if (!all_num) {
      if (parts[n] ~ /^[0-9]+$/) return 0
      return 1
    }
    if (had_dot || n != 4) return 0
    for (i = 1; i <= 4; i++) {
      if (parts[i] !~ /^(0|[1-9][0-9]*)$/ || (parts[i] + 0) > 255) return 0
    }
    a = parts[1] + 0
    b = parts[2] + 0
    if (a == 0 || a == 10 || a == 127 || a >= 224) return 0
    if (a == 100 && b >= 64 && b <= 127) return 0
    if (a == 169 && b == 254) return 0
    if (a == 172 && b >= 16 && b <= 31) return 0
    if (a == 192 && b == 168) return 0
    if (a == 198 && (b == 18 || b == 19)) return 0
    return 1
  }
'

case "$TRACKERS_URL" in
  https://?*) ;;
  *) fail "TRACKERS_URL must be an https:// URL" ;;
esac
case "$TRACKERS_URL" in
  *[[:space:]]*) fail "TRACKERS_URL must not contain whitespace" ;;
esac
if ! printf '%s\n' "$TRACKERS_URL" | awk "$tracker_url_awk"'
  { exit(is_safe_tracker_url($0) ? 0 : 1) }
'; then
  fail "TRACKERS_URL must point to an external HTTPS host"
fi

qbt_port=''
case "$QBITTORRENT_URL" in
  http://127.0.0.1|https://127.0.0.1|http://\[::1\]|https://\[::1\]) ;;
  http://127.0.0.1:?*) qbt_port=${QBITTORRENT_URL#http://127.0.0.1:} ;;
  https://127.0.0.1:?*) qbt_port=${QBITTORRENT_URL#https://127.0.0.1:} ;;
  http://\[::1\]:?*) qbt_port=${QBITTORRENT_URL#http://\[::1\]:} ;;
  https://\[::1\]:?*) qbt_port=${QBITTORRENT_URL#https://\[::1\]:} ;;
  *) fail "QBITTORRENT_URL must be a loopback http:// or https:// URL" ;;
esac
if [ -n "$qbt_port" ]; then
  case "$qbt_port" in
    *[!0-9]*|0*) fail "QBITTORRENT_URL must have a valid loopback port (1-65535)" ;;
  esac
  [ "$qbt_port" -le 65535 ] ||
    fail "QBITTORRENT_URL must have a valid loopback port (1-65535)"
fi

require_positive_integer SYNC_INTERVAL_SECONDS "$SYNC_INTERVAL_SECONDS"
require_positive_integer RETRY_INTERVAL_SECONDS "$RETRY_INTERVAL_SECONDS"
require_positive_integer QBITTORRENT_READY_RETRY_SECONDS "$QBITTORRENT_READY_RETRY_SECONDS"
require_positive_integer QBITTORRENT_READY_MAX_ATTEMPTS "$QBITTORRENT_READY_MAX_ATTEMPTS"
require_positive_integer MAX_TRACKERS "$MAX_TRACKERS"
require_positive_integer MAX_DOWNLOAD_BYTES "$MAX_DOWNLOAD_BYTES"
require_positive_integer MAX_PREFERENCES_BYTES "$MAX_PREFERENCES_BYTES"
case "$TRACKERS_SYNC_RUN_ONCE" in
  0|1) ;;
  *) fail "TRACKERS_SYNC_RUN_ONCE must be 0 or 1" ;;
esac

tmp_dir=$(mktemp -d /tmp/qbittorrent-trackers.XXXXXX)
raw_file=$tmp_dir/raw
normalized_file=$tmp_dir/normalized
json_file=$tmp_dir/json
encoded_file=$tmp_dir/encoded
expected_trackers_file=$tmp_dir/expected-trackers
preferences_file=$tmp_dir/preferences
download_fifo=$tmp_dir/fifo
download_status_file=$tmp_dir/download-status

# Download a URL through a named FIFO capped at `bounded_limit + 1` bytes so
# callers can detect oversized payloads (> bounded_limit) without buffering them.
bounded_download() {
  bounded_url=$1
  bounded_destination=$2
  bounded_limit=$3
  download_limit=$((bounded_limit + 1))

  rm -f "$download_fifo" "$download_status_file"
  mkfifo "$download_fifo" || return 1

  (
    producer_download_status=0
    inner_pid=''
    trap '[ -z "$inner_pid" ] || kill "$inner_pid" 2>/dev/null || :; exit 143' HUP INT TERM
    timeout -k 5 20 wget --no-config --no-proxy --no-hsts --max-redirect=0 \
      -q -T 10 -t 1 -O- -- "$bounded_url" &
    inner_pid=$!
    wait "$inner_pid" || producer_download_status=$?
    printf '%s\n' "$producer_download_status" > "$download_status_file"
  ) > "$download_fifo" &
  download_pid=$!

  consumer_status=0
  head -c "$download_limit" < "$download_fifo" > "$bounded_destination" &
  consumer_pid=$!
  wait "$consumer_pid" || consumer_status=$?
  consumer_pid=
  producer_status=0
  wait "$download_pid" || producer_status=$?
  download_pid=

  [ "$consumer_status" -eq 0 ] && [ "$producer_status" -eq 0 ] &&
    [ -s "$download_status_file" ] || return 1

  producer_download_status=$(cat "$download_status_file")
  case "$producer_download_status" in
    ''|*[!0-9]*) return 1 ;;
  esac

  bounded_bytes=$(wc -c < "$bounded_destination" | awk '{print $1}')
  if [ "$producer_download_status" -ne 0 ] &&
    [ "$bounded_bytes" -lt "$download_limit" ]; then
    return 1
  fi
  return 0
}

# Poll qBittorrent's loopback Web API until it accepts requests or hits max attempts.
wait_for_qbittorrent() {
  qbt_ready_attempt=1
  while ! run_cancellable timeout -k 5 15 wget --no-config --no-proxy --no-hsts \
    --max-redirect=0 -q -T 10 -t 1 -O /dev/null -- "$QBITTORRENT_URL/api/v2/app/version"; do
    if [ "$qbt_ready_attempt" -ge "$QBITTORRENT_READY_MAX_ATTEMPTS" ]; then
      return 1
    fi
    sleep_for "$QBITTORRENT_READY_RETRY_SECONDS"
    qbt_ready_attempt=$((qbt_ready_attempt + 1))
  done
}

# Fetch, SSRF-filter, push via `app/setPreferences`, and verify the active list.
sync_trackers() {
  cleanup_files

  if ! wait_for_qbittorrent; then
    log "qBittorrent Web API is unavailable"
    return 1
  fi

  if ! bounded_download "$TRACKERS_URL" "$raw_file" "$MAX_DOWNLOAD_BYTES"; then
    log "could not download $TRACKERS_URL"
    return 1
  fi

  download_bytes=$(wc -c < "$raw_file" | awk '{print $1}')
  case "$download_bytes" in
    ''|*[!0-9]*)
      log "could not determine downloaded list size"
      return 1
      ;;
  esac
  if [ "$download_bytes" -gt "$MAX_DOWNLOAD_BYTES" ]; then
    log "downloaded list exceeds $MAX_DOWNLOAD_BYTES bytes"
    return 1
  fi
  clean_bytes=$(tr -d '\000' < "$raw_file" | wc -c | awk '{print $1}')
  if [ "$download_bytes" != "$clean_bytes" ]; then
    log "downloaded list contains an invalid tracker URL"
    return 1
  fi

  if ! awk "$tracker_url_awk"'
    {
      sub(/\r$/, "")
      if ($0 ~ /^[[:space:]]*$/) next
      if (!is_safe_tracker_url($0)) exit 2
      if (!seen[$0]++) print
    }
  ' "$raw_file" > "$normalized_file"; then
    log "downloaded list contains an invalid tracker URL"
    return 1
  fi

  tracker_count=$(wc -l < "$normalized_file" | awk '{print $1}')
  case "$tracker_count" in
    ''|*[!0-9]*)
      log "could not determine tracker count"
      return 1
      ;;
  esac
  if [ "$tracker_count" -eq 0 ] || [ "$tracker_count" -gt "$MAX_TRACKERS" ]; then
    log "downloaded list has an unexpected tracker count: $tracker_count"
    return 1
  fi

  awk '
    BEGIN { printf "{\"add_trackers_enabled\":true,\"add_trackers\":\"" }
    {
      if (NR > 1) printf "\\n"
      printf "%s", $0
    }
    END { print "\"}" }
  ' "$normalized_file" > "$json_file"

  awk '
    BEGIN { printf "\"add_trackers\":\"" }
    {
      if (NR > 1) printf "\\n"
      printf "%s", $0
    }
    END { print "\"" }
  ' "$normalized_file" > "$expected_trackers_file"

  # application/x-www-form-urlencoded encoding for qBittorrent's json parameter.
  awk '
    BEGIN {
      printf "json="
      for (i = 0; i < 128; i++) {
        character = sprintf("%c", i)
        percent_encoded[character] = sprintf("%%%02X", i)
      }
    }
    {
      if (NR > 1) encode("\n")
      encode($0)
    }
    function encode(value, i, character) {
      for (i = 1; i <= length(value); i++) {
        character = substr(value, i, 1)
        if (character ~ /^[A-Za-z0-9._~-]$/) printf "%s", character
        else printf "%s", percent_encoded[character]
      }
    }
  ' "$json_file" > "$encoded_file"

  if ! run_cancellable timeout -k 5 15 wget --no-config --no-proxy --no-hsts \
    --max-redirect=0 -q -T 10 -t 1 -O /dev/null --post-file="$encoded_file" \
    -- "$QBITTORRENT_URL/api/v2/app/setPreferences"; then
    log "tracker preference update was not confirmed. Check the list in qBittorrent"
    return 1
  fi

  if ! bounded_download "$QBITTORRENT_URL/api/v2/app/preferences" \
    "$preferences_file" "$MAX_PREFERENCES_BYTES"; then
    log "could not read back qBittorrent tracker preferences. The list may have changed"
    return 1
  fi
  preferences_bytes=$(wc -c < "$preferences_file" | awk '{print $1}')
  case "$preferences_bytes" in
    ''|*[!0-9]*)
      log "could not determine qBittorrent preferences size"
      return 1
      ;;
  esac
  if [ "$preferences_bytes" -gt "$MAX_PREFERENCES_BYTES" ]; then
    log "qBittorrent tracker preferences response exceeds $MAX_PREFERENCES_BYTES bytes"
    return 1
  fi
  if ! grep -Eq '"add_trackers_enabled"[[:space:]]*:[[:space:]]*true' \
    "$preferences_file" ||
    ! grep -Fq -f "$expected_trackers_file" "$preferences_file"; then
    log "qBittorrent tracker preference readback did not match the downloaded list"
    return 1
  fi

  log "synchronized and verified $tracker_count trackers for newly added torrents"
}

while :; do
  result=0
  sync_trackers || result=$?

  if [ "$TRACKERS_SYNC_RUN_ONCE" = "1" ]; then
    exit "$result"
  fi

  if [ "$result" -eq 0 ]; then
    sleep_for "$SYNC_INTERVAL_SECONDS"
  else
    sleep_for "$RETRY_INTERVAL_SECONDS"
  fi
done
