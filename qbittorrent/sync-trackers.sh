#!/bin/sh

set -eu

export LC_ALL=C

TRACKERS_URL=${TRACKERS_URL:-https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_best.txt}
QBITTORRENT_URL=${QBITTORRENT_URL:-http://127.0.0.1:8080}
SYNC_INTERVAL_SECONDS=${SYNC_INTERVAL_SECONDS:-86400}
RETRY_INTERVAL_SECONDS=${RETRY_INTERVAL_SECONDS:-300}
QBITTORRENT_READY_RETRY_SECONDS=${QBITTORRENT_READY_RETRY_SECONDS:-5}
QBITTORRENT_READY_MAX_ATTEMPTS=${QBITTORRENT_READY_MAX_ATTEMPTS:-60}
MAX_TRACKERS=${MAX_TRACKERS:-200}
MAX_DOWNLOAD_BYTES=${MAX_DOWNLOAD_BYTES:-65536}
TRACKERS_SYNC_RUN_ONCE=${TRACKERS_SYNC_RUN_ONCE:-0}

QBITTORRENT_URL=${QBITTORRENT_URL%/}
tmp_prefix=/tmp/qbittorrent-trackers.$$
raw_file=$tmp_prefix.raw
normalized_file=$tmp_prefix.normalized
json_file=$tmp_prefix.json
encoded_file=$tmp_prefix.encoded
expected_trackers_file=$tmp_prefix.expected-trackers
preferences_file=$tmp_prefix.preferences
download_fifo=$tmp_prefix.fifo
download_status_file=$tmp_prefix.download-status
sleep_pid=
download_pid=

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
    ''|*[!0-9]*|0) fail "$name must be a positive integer" ;;
  esac
}

cleanup() {
  rm -f "$raw_file" "$normalized_file" "$json_file" "$encoded_file" \
    "$expected_trackers_file" "$preferences_file" "$download_fifo" \
    "$download_status_file"
}

terminate() {
  signal_status=$1
  if [ -n "$sleep_pid" ]; then
    kill "$sleep_pid" 2>/dev/null || :
  fi
  if [ -n "$download_pid" ]; then
    kill "$download_pid" 2>/dev/null || :
  fi
  exit "$signal_status"
}

sleep_for() {
  sleep "$1" &
  sleep_pid=$!
  wait "$sleep_pid" || :
  sleep_pid=
}

trap cleanup EXIT
trap 'terminate 129' HUP
trap 'terminate 130' INT
trap 'terminate 143' TERM

for required_command in awk cat date grep head mkfifo rm sleep timeout wc wget; do
  command -v "$required_command" >/dev/null 2>&1 ||
    fail "required command is unavailable: $required_command"
done

require_positive_integer SYNC_INTERVAL_SECONDS "$SYNC_INTERVAL_SECONDS"
require_positive_integer RETRY_INTERVAL_SECONDS "$RETRY_INTERVAL_SECONDS"
require_positive_integer QBITTORRENT_READY_RETRY_SECONDS "$QBITTORRENT_READY_RETRY_SECONDS"
require_positive_integer QBITTORRENT_READY_MAX_ATTEMPTS "$QBITTORRENT_READY_MAX_ATTEMPTS"
require_positive_integer MAX_TRACKERS "$MAX_TRACKERS"
require_positive_integer MAX_DOWNLOAD_BYTES "$MAX_DOWNLOAD_BYTES"
case "$TRACKERS_SYNC_RUN_ONCE" in
  0|1) ;;
  *) fail "TRACKERS_SYNC_RUN_ONCE must be 0 or 1" ;;
esac

bounded_download() {
  bounded_url=$1
  bounded_destination=$2
  download_limit=$((MAX_DOWNLOAD_BYTES + 1))

  rm -f "$download_fifo" "$download_status_file"
  mkfifo "$download_fifo" || return 1

  (
    producer_download_status=0
    timeout -k 5 20 wget -q -T 10 -t 1 -O- "$bounded_url" ||
      producer_download_status=$?
    printf '%s\n' "$producer_download_status" > "$download_status_file"
  ) > "$download_fifo" &
  download_pid=$!

  consumer_status=0
  head -c "$download_limit" < "$download_fifo" > "$bounded_destination" ||
    consumer_status=$?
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

wait_for_qbittorrent() {
  qbt_ready_attempt=1
  while ! wget -q -T 30 -t 1 -O /dev/null \
    "$QBITTORRENT_URL/api/v2/app/version"; do
    if [ "$qbt_ready_attempt" -ge "$QBITTORRENT_READY_MAX_ATTEMPTS" ]; then
      return 1
    fi
    sleep_for "$QBITTORRENT_READY_RETRY_SECONDS"
    qbt_ready_attempt=$((qbt_ready_attempt + 1))
  done
}

sync_trackers() {
  cleanup

  if ! wait_for_qbittorrent; then
    log "qBittorrent Web API is unavailable"
    return 1
  fi

  if ! bounded_download "$TRACKERS_URL" "$raw_file"; then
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

  if ! awk '
    {
      sub(/\r$/, "")
      if ($0 ~ /^[[:space:]]*$/) next
      if ($0 !~ /^[!-~]+$/ ||
          $0 !~ /^(udp|http|https|ws|wss):\/\/[^[:space:]]+$/ ||
          index($0, "\"") != 0 || index($0, "\\") != 0 ||
          length($0) > 2048) exit 2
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
    END { printf "\n" }
  ' "$json_file" > "$encoded_file"

  post_data="json=$(cat "$encoded_file")"
  if ! wget -q -T 30 -t 1 -O /dev/null --post-data="$post_data" \
    "$QBITTORRENT_URL/api/v2/app/setPreferences"; then
    log "qBittorrent rejected the tracker preference update"
    return 1
  fi

  if ! wget -q -T 30 -t 1 -O "$preferences_file" \
    "$QBITTORRENT_URL/api/v2/app/preferences"; then
    log "could not read back qBittorrent tracker preferences"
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
