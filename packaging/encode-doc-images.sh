#!/bin/sh

# Compress the documentation images that GluetunStackSnapshotter --docs rendered
# into docs/assets/screens/ and describe them in manifest.json. Run it through
# `just docs-images`, which renders first. Needs `brew install webp`.
#
# RENDER_DIR holds images.tsv and the PNGs; its format is documented at
# renderDocImages in macos-app/Sources/GluetunStackSnapshotter/DocImages.swift.
# Nothing is published unless every image fits its size budget.
#
# Exit codes: 0 all images written, 1 failure.

set -eu

CDPATH=
repo_dir=$(cd -- "$(dirname -- "$0")/.." && pwd)
render_dir="$repo_dir/docs/assets/screens/.render"
output_dir="$repo_dir/docs/assets/screens"
still_budget=120000
animation_budget=1200000
tab=$(printf '\t')

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

usage() {
  printf 'Usage: %s [--render-dir DIR] [--output-dir DIR]\n' "${0##*/}"
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --render-dir)
      [ "$#" -ge 2 ] || fail '--render-dir requires a value'
      render_dir=$2
      shift 2
      ;;
    --output-dir)
      [ "$#" -ge 2 ] || fail '--output-dir requires a value'
      output_dir=$2
      shift 2
      ;;
    *)
      usage >&2
      fail "unknown argument: $1"
      ;;
  esac
done

for tool in cwebp img2webp; do
  command -v "$tool" >/dev/null 2>&1 \
    || fail "$tool is missing; install it with: brew install webp"
done
[ -s "$render_dir/images.tsv" ] \
  || fail "no rendered images in $render_dir; run: just docs-images"

file_size() {
  size=$(wc -c <"$1")
  printf '%d' "$size"
}

# encode_still PNG WEBP: the sharpest setting that fits the budget. Lossless
# comes first because flat interface colors compress well without artifacts.
encode_still() {
  for options in '-lossless -z 9' '-near_lossless 60 -m 6' \
    '-near_lossless 40 -m 6' '-near_lossless 20 -m 6' \
    '-q 85 -m 6 -sharp_yuv' '-q 75 -m 6 -sharp_yuv'; do
    # shellcheck disable=SC2086 # The options are separate words.
    cwebp -quiet $options -metadata none "$1" -o "$2" || return 1
    [ "$(file_size "$2")" -gt "$still_budget" ] || return 0
  done
  printf 'FAIL: %s is larger than %s bytes at every quality\n' \
    "${2##*/}" "$still_budget" >&2
  return 1
}

# encode_animation FRAME_DIR WEBP: an endless loop with the listed durations.
encode_animation() {
  frame_dir=$1
  animation=$2
  set --
  while IFS=$tab read -r frame milliseconds; do
    set -- "$@" -d "$milliseconds" "$frame_dir/$frame"
  done <"$frame_dir/frames.tsv"
  for near_lossless in 60 40 20; do
    img2webp -loop 0 -near_lossless "$near_lossless" -lossless -q 75 -m 6 \
      "$@" -o "$animation" >/dev/null || return 1
    [ "$(file_size "$animation")" -gt "$animation_budget" ] || return 0
  done
  printf 'FAIL: %s is larger than %s bytes at every quality\n' \
    "${animation##*/}" "$animation_budget" >&2
  return 1
}

mkdir -p "$output_dir"
work_dir=$(mktemp -d "${TMPDIR:-/tmp}/gluetun-doc-images.XXXXXX")
trap 'rm -rf -- "$work_dir"' EXIT

jobs=''
while IFS=$tab read -r type name theme source _; do
  target="$work_dir/$name-$theme.webp"
  case "$type" in
    still) encode_still "$render_dir/$source" "$target" & ;;
    animation) encode_animation "$render_dir/$source" "$target" & ;;
    *) fail "unknown image type in images.tsv: $type" ;;
  esac
  jobs="$jobs $!"
done <"$render_dir/images.tsv"
failed=0
for job in $jobs; do
  wait "$job" || failed=1
done
[ "$failed" -eq 0 ] || fail 'the images in the repository were left unchanged'

# The snapshotter refuses texts that would need escaping in a JSON string.
{
  printf '{\n  "app_version": "%s",\n  "images": [' "$(cat "$repo_dir/VERSION")"
  separator=''
  while IFS=$tab read -r type name theme _ width height display_width alt caption; do
    file="$name-$theme.webp"
    printf '%s\n    {\n' "$separator"
    printf '      "file": "%s",\n' "$file"
    printf '      "type": "%s",\n' "$type"
    printf '      "theme": "%s",\n' "$theme"
    printf '      "width": %d,\n' "$width"
    printf '      "height": %d,\n' "$height"
    printf '      "display_width": %d,\n' "$display_width"
    printf '      "bytes": %d,\n' "$(file_size "$work_dir/$file")"
    printf '      "alt": "%s",\n' "$alt"
    printf '      "caption": "%s"\n    }' "$caption"
    separator=','
  done <"$render_dir/images.tsv"
  printf '\n  ]\n}\n'
} >"$work_dir/manifest.json"

count=0
for image in "$work_dir"/*.webp; do
  cp "$image" "$output_dir/"
  count=$((count + 1))
done
cp "$work_dir/manifest.json" "$output_dir/"
printf 'PASS: wrote %d images and manifest.json to %s\n' "$count" "$output_dir"
