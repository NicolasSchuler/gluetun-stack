#!/bin/sh

# Build a clean, runtime-only release tarball (no .git, local secrets, state,
# or test fixtures) with an explicit VERSION file and SHA-256 checksum.

set -eu

CDPATH=
repo_dir=$(cd -- "$(dirname -- "$0")/.." && pwd)

usage() {
  printf 'Usage: %s [--version VERSION] [--output-dir DIR]\n' "${0##*/}"
}

version=''
output_dir="$repo_dir/dist"

while [ "$#" -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --version)
      [ "$#" -ge 2 ] || { printf 'FAIL: --version requires a value\n' >&2; exit 1; }
      version=$2
      shift 2
      ;;
    --output-dir)
      [ "$#" -ge 2 ] || { printf 'FAIL: --output-dir requires a value\n' >&2; exit 1; }
      output_dir=$2
      shift 2
      ;;
    *)
      printf 'FAIL: unknown argument: %s\n' "$1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [ -z "$version" ]; then
  if [ -r "$repo_dir/VERSION" ]; then
    version=$(tr -d '[:space:]' <"$repo_dir/VERSION")
  else
    version='0.0.0-dev'
  fi
fi

case "$version" in
  v*) version=${version#v} ;;
esac
case "$version" in
  ''|*[!A-Za-z0-9.+_-]*)
    printf 'FAIL: invalid version string: %s\n' "$version" >&2
    exit 1
    ;;
esac

tmp_dir=$(mktemp -d "${TMPDIR:-/tmp}/gluetun-release.XXXXXX")
# shellcheck disable=SC2329  # invoked from EXIT trap
cleanup() {
  rm -rf -- "$tmp_dir"
}
trap cleanup EXIT

stage_name="gluetun-stack-${version}"
stage_dir="$tmp_dir/$stage_name"
mkdir -p "$stage_dir/lib" "$stage_dir/gluetun" "$stage_dir/qbittorrent/defaults" "$stage_dir/contrib/launchd"

for file in \
  .env.example \
  README.md \
  compose.yaml \
  compose.docker.yaml \
  compose.podman.yaml \
  compose.qbittorrent.yaml \
  compose.qbittorrent.docker.yaml \
  compose.qbittorrent.podman.yaml \
  compose.proxy.yaml \
  compose.proxy.docker.yaml \
  compose.proxy.podman.yaml \
  compose.socks5.yaml \
  compose.trackers.yaml \
  compose.trackers.docker.yaml \
  compose.trackers.podman.yaml \
  compose.watch.yaml \
  compose.mtu.yaml \
  gluetun-stack \
  start-stack.sh \
  stop-stack.sh \
  check-connection.sh \
  monitor-stack.sh \
  stack-compose.sh \
  update-geoip.sh
do
  [ -f "$repo_dir/$file" ] || {
    printf 'FAIL: required release file missing: %s\n' "$file" >&2
    exit 1
  }
  cp -p "$repo_dir/$file" "$stage_dir/$file"
done
if [ -f "$repo_dir/LICENSE" ]; then
  cp -p "$repo_dir/LICENSE" "$stage_dir/LICENSE"
fi

printf '%s\n' "$version" >"$stage_dir/VERSION"

for file in \
  lib/container-runtime.sh \
  lib/vpn-mode.sh \
  lib/monitor-lock.sh \
  lib/stack_entry.py \
  lib/cli_main.py \
  lib/stack_helpers.py \
  lib/monitor-files.py \
  lib/select-countries.py \
  lib/geoip-lookup.py
do
  cp -p "$repo_dir/$file" "$stage_dir/$file"
done
# The package is copied by directory so a new module cannot be left out of the
# release; caches and anything that is not Python source stay behind.
for pkg_dir in gluetun_stack gluetun_stack/cli; do
  mkdir -p "$stage_dir/lib/$pkg_dir"
  for py_mod in "$repo_dir/lib/$pkg_dir/"*.py; do
    [ -f "$py_mod" ] || continue
    cp -p "$py_mod" "$stage_dir/lib/$pkg_dir/"
  done
done

cp -p "$repo_dir/gluetun/control-server-auth.toml" "$stage_dir/gluetun/control-server-auth.toml"
cp -p "$repo_dir/gluetun/post-rules.txt" "$stage_dir/gluetun/post-rules.txt"
for container_script in "$repo_dir/gluetun/"*.py; do
  cp -p "$container_script" "$stage_dir/gluetun/"
done
cp -p "$repo_dir/qbittorrent/sync-trackers.sh" "$stage_dir/qbittorrent/sync-trackers.sh"
cp -p "$repo_dir/qbittorrent/defaults/qBittorrent.conf" "$stage_dir/qbittorrent/defaults/qBittorrent.conf"
cp -p "$repo_dir/contrib/launchd/gluetun-stack-monitor.plist.example" \
  "$stage_dir/contrib/launchd/gluetun-stack-monitor.plist.example"

chmod -R go-w "$stage_dir"
mkdir -p "$output_dir"
tarball="$output_dir/${stage_name}.tar.gz"
# The commit time keeps the archive identical for everyone who builds this commit.
if [ -z "${SOURCE_DATE_EPOCH:-}" ]; then
  SOURCE_DATE_EPOCH=$(git -C "$repo_dir" log -1 --format=%ct 2>/dev/null) ||
    SOURCE_DATE_EPOCH=0
fi
python3 "$repo_dir/packaging/write-release-archive.py" \
  "$stage_dir" "$tarball" "${SOURCE_DATE_EPOCH:-0}"

checksum=$(shasum -a 256 "$tarball" | awk '{print $1}')
printf '%s  %s\n' "$checksum" "$(basename -- "$tarball")" >"${tarball}.sha256"
printf 'PASS: built %s (sha256: %s)\n' "$tarball" "$checksum"
