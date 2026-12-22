#!/bin/sh

# Assemble Gluetun Stack.app (Apple Silicon arm64, macOS 14+), optionally bundle
# a SHA-256-verified standalone Python 3 runtime, bottom-up ad-hoc sign all
# Mach-O binaries/libraries, and package a drag-to-Applications .dmg + .sha256.

set -eu

CDPATH=
repo_dir=$(cd -- "$(dirname -- "$0")/.." && pwd)

usage() {
  cat <<EOF
Usage: ${0##*/} [OPTIONS]

Options:
  --version VERSION         Release version (default: VERSION file)
  --output-dir DIR          Output directory (default: dist)
  --python-tarball PATH     Local python-build-standalone .tar.gz/.tar.zst archive
  --python-url URL          HTTPS URL to download standalone Python archive
  --python-sha256 SHA256    Required SHA-256 when using --python-url or --python-tarball
  --skip-dmg                Assemble .app only without creating a .dmg
  --require-appintents-metadata
                            Fail if Xcode appintentsmetadataprocessor is unavailable
  -h, --help                Show this help message
EOF
}

version=''
output_dir="$repo_dir/dist"
python_tarball=''
python_url=''
python_sha256=''
skip_dmg=0
require_appintents_metadata=0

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
    --python-tarball)
      [ "$#" -ge 2 ] || { printf 'FAIL: --python-tarball requires a path\n' >&2; exit 1; }
      python_tarball=$2
      shift 2
      ;;
    --python-url)
      [ "$#" -ge 2 ] || { printf 'FAIL: --python-url requires a URL\n' >&2; exit 1; }
      python_url=$2
      shift 2
      ;;
    --python-sha256)
      [ "$#" -ge 2 ] || { printf 'FAIL: --python-sha256 requires a checksum\n' >&2; exit 1; }
      python_sha256=$2
      shift 2
      ;;
    --skip-dmg)
      skip_dmg=1
      shift
      ;;
    --require-appintents-metadata)
      require_appintents_metadata=1
      shift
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

if { [ -n "$python_url" ] || [ -n "$python_tarball" ]; } && [ -z "$python_sha256" ]; then
  printf 'FAIL: --python-url and --python-tarball require --python-sha256\n' >&2
  exit 1
fi

tmp_dir=$(mktemp -d "${TMPDIR:-/tmp}/gluetun-app-build.XXXXXX")
# shellcheck disable=SC2329  # invoked from EXIT trap
cleanup() {
  rm -rf -- "$tmp_dir"
}
trap cleanup EXIT

if [ -z "${DEVELOPER_DIR:-}" ] \
  && [ "$(xcode-select -p 2>/dev/null || :)" = "/Library/Developer/CommandLineTools" ] \
  && [ -x "/Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/bin/swift" ]; then
  DEVELOPER_DIR="/Applications/Xcode.app/Contents/Developer"
  export DEVELOPER_DIR
  printf 'Using Xcode toolchain at %s...\n' "$DEVELOPER_DIR"
fi

printf 'Building GluetunStack (arm64 release)...\n'
(
  cd "$repo_dir/macos-app"
  swift build -c release --arch arm64 --product GluetunStack
)
bin_dir=$(cd "$repo_dir/macos-app" && swift build -c release --arch arm64 --show-bin-path)
binary="$bin_dir/GluetunStack"
[ -x "$binary" ] || { printf 'FAIL: built binary missing at %s\n' "$binary" >&2; exit 1; }

mkdir -p "$output_dir"
if [ "$skip_dmg" -eq 1 ]; then
  app_dir="$output_dir/Gluetun Stack.app"
else
  # Keep the unpacked bundle inside the temporary workspace when packaging a
  # .dmg so local builds do not leave a duplicate .app for Spotlight/LaunchServices.
  app_dir="$tmp_dir/Gluetun Stack.app"
fi
rm -rf -- "$app_dir"
mkdir -p "$app_dir/Contents/MacOS" "$app_dir/Contents/Resources/stack"

cp -p "$binary" "$app_dir/Contents/MacOS/GluetunStack"
chmod 0755 "$app_dir/Contents/MacOS/GluetunStack"

ui_bundle="$bin_dir/GluetunStack_GluetunStackUI.bundle"
[ -d "$ui_bundle" ] || { printf 'FAIL: SwiftPM UI resource bundle missing at %s\n' "$ui_bundle" >&2; exit 1; }
cp -Rp "$ui_bundle" "$app_dir/Contents/Resources/"
ui_bundle_dst="$app_dir/Contents/Resources/GluetunStack_GluetunStackUI.bundle"
if [ -d "$ui_bundle_dst/Contents/Resources/MenuBarIcons" ]; then
  ui_icons_dir="$ui_bundle_dst/Contents/Resources/MenuBarIcons"
else
  ui_icons_dir="$ui_bundle_dst/MenuBarIcons"
fi
if [ ! -f "$ui_icons_dir/menubar-connected.png" ] || [ ! -f "$ui_icons_dir/menubar-color-connected.png" ]; then
  printf 'FAIL: MenuBarIcons assets missing inside packaged SwiftPM UI bundle at %s\n' "$ui_icons_dir" >&2
  exit 1
fi

cat >"$app_dir/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>en</string>
  <key>CFBundleExecutable</key>
  <string>GluetunStack</string>
  <key>CFBundleIdentifier</key>
  <string>io.github.nicolasschuler.gluetun-stack</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>Gluetun Stack</string>
  <key>CFBundleDisplayName</key>
  <string>Gluetun Stack</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>${version}</string>
  <key>CFBundleVersion</key>
  <string>${version}</string>
  <key>LSMinimumSystemVersion</key>
  <string>14.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>NSUserNotificationAlertStyle</key>
  <string>alert</string>
  <key>CFBundleURLTypes</key>
  <array>
    <dict>
      <key>CFBundleURLName</key>
      <string>io.github.nicolasschuler.gluetun-stack.magnet</string>
      <key>CFBundleURLSchemes</key>
      <array>
        <string>magnet</string>
      </array>
      <key>LSHandlerRank</key>
      <string>Default</string>
    </dict>
  </array>
  <key>CFBundleDocumentTypes</key>
  <array>
    <dict>
      <key>CFBundleTypeName</key>
      <string>BitTorrent Document</string>
      <key>CFBundleTypeRole</key>
      <string>Viewer</string>
      <key>LSHandlerRank</key>
      <string>Default</string>
      <key>LSItemContentTypes</key>
      <array>
        <string>org.bittorrent.torrent</string>
      </array>
    </dict>
  </array>
  <key>UTImportedTypeDeclarations</key>
  <array>
    <dict>
      <key>UTTypeIdentifier</key>
      <string>org.bittorrent.torrent</string>
      <key>UTTypeDescription</key>
      <string>BitTorrent Document</string>
      <key>UTTypeConformsTo</key>
      <array>
        <string>public.data</string>
      </array>
      <key>UTTypeTagSpecification</key>
      <dict>
        <key>public.filename-extension</key>
        <array>
          <string>torrent</string>
        </array>
        <key>public.mime-type</key>
        <array>
          <string>application/x-bittorrent</string>
        </array>
      </dict>
    </dict>
  </array>
</dict>
</plist>
EOF

# Extract AppIntents metadata bundle (Metadata.appintents) for Shortcuts.app and Focus Filters
# when Xcode's appintentsmetadataprocessor is available.
metadata_tool=$(xcrun --find appintentsmetadataprocessor 2>/dev/null || true)
if [ -z "$metadata_tool" ]; then
  for candidate in \
    /Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/bin/appintentsmetadataprocessor \
    /Applications/Xcode.app/Contents/Developer/usr/bin/appintentsmetadataprocessor; do
    if [ -x "$candidate" ]; then
      metadata_tool=$candidate
      break
    fi
  done
fi

if [ -n "$metadata_tool" ]; then
  printf 'Extracting AppIntents metadata with %s...\n' "$metadata_tool"
  dev_dir=${DEVELOPER_DIR:-$(xcode-select -p 2>/dev/null || printf '/Applications/Xcode.app/Contents/Developer')}
  toolchain_dir="$dev_dir/Toolchains/XcodeDefault.xctoolchain"
  if [ ! -d "$toolchain_dir" ] && [ -d /Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain ]; then
    toolchain_dir=/Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain
  fi
  sdk_root=$(xcrun --show-sdk-path)
  # SwiftPM's native build system (Xcode 26) emits no .swiftconstvalues, without
  # which the processor writes nothing. Extract them here so the metadata never
  # depends on which build system SwiftPM picked or on stale .build files.
  const_protocols="$tmp_dir/const-extract-protocols.json"
  const_file="$tmp_dir/GluetunStack.swiftconstvalues"
  const_tmp="$tmp_dir/swiftconstvalues.list"
  printf '%s\n' '["AnyResolverProviding","AppEntity","AppEnum","AppIntent","AppIntentsPackage","AppShortcutProviding","AppShortcutsProvider","DynamicOptionsProvider","EntityQuery","IntentValueQuery","Resolver","TransientEntity"]' >"$const_protocols"
  xcrun swiftc -swift-version 5 -target arm64-apple-macosx14.0 -sdk "$sdk_root" \
    -parse-as-library -wmo -O -module-name GluetunStack \
    -I "$bin_dir" -I "$bin_dir/Modules" -module-cache-path "$tmp_dir/module-cache" \
    -emit-const-values-path "$const_file" \
    -Xfrontend -const-gather-protocols-file -Xfrontend "$const_protocols" \
    -c -o "$tmp_dir/GluetunStack-const.o" \
    "$repo_dir/macos-app/Sources/GluetunStack/"*.swift
  [ -s "$const_file" ] || {
    printf 'FAIL: swiftc did not emit AppIntents const values\n' >&2
    exit 1
  }
  printf '%s\n' "$const_file" >"$const_tmp"
  if "$metadata_tool" --help 2>&1 | grep -q -- '--xcode-version'; then
    xcode_build_ver=$(xcodebuild -version 2>/dev/null | awk '/Build version/ { print $3; exit }' || true)
    [ -n "$xcode_build_ver" ] || xcode_build_ver='16A242d'
    src_tmp="$tmp_dir/source-files.list"
    : >"$src_tmp"
    for src_file in "$repo_dir/macos-app/Sources/GluetunStack/"*.swift; do
      [ -f "$src_file" ] || continue
      printf '%s\n' "$src_file" >>"$src_tmp"
    done
    "$metadata_tool" \
      --output "$app_dir/Contents/Resources" \
      --toolchain-dir "$toolchain_dir" \
      --module-name GluetunStack \
      --sdk-root "$sdk_root" \
      --xcode-version "$xcode_build_ver" \
      --platform-family macOS \
      --deployment-target 14.0 \
      --target-triple arm64-apple-macos14.0 \
      --source-file-list "$src_tmp" \
      --swift-const-vals-list "$const_tmp" \
      --force \
      --no-app-shortcuts-localization
  else
    set -- \
      --output "$app_dir/Contents/Resources" \
      --binary-file "$binary" \
      --module-name GluetunStack \
      --toolchain-dir "$toolchain_dir" \
      --sdk-root "$sdk_root" \
      --target-triple arm64-apple-macos14.0
    for src_file in "$repo_dir/macos-app/Sources/GluetunStack/"*.swift; do
      [ -f "$src_file" ] || continue
      set -- "$@" --source-files "$src_file"
    done
    "$metadata_tool" "$@" --swift-const-vals "$const_file"
  fi
  if [ ! -d "$app_dir/Contents/Resources/Metadata.appintents" ]; then
    printf 'FAIL: appintentsmetadataprocessor did not produce Metadata.appintents\n' >&2
    exit 1
  fi
elif [ "$require_appintents_metadata" -eq 1 ]; then
  printf 'FAIL: appintentsmetadataprocessor not found (Xcode is required with --require-appintents-metadata)\n' >&2
  exit 1
else
  printf 'WARN: appintentsmetadataprocessor not found (install Xcode for Shortcuts.app / Focus discovery); continuing without Metadata.appintents\n' >&2
fi

# Generate the macOS app icon from the documentation artwork
icon_source="$repo_dir/docs/assets/tunnel-crab.png"
[ -f "$icon_source" ] || { printf 'FAIL: app icon source missing at %s\n' "$icon_source" >&2; exit 1; }
printf 'Generating AppIcon.icns from %s...\n' "${icon_source#"$repo_dir"/}"
swift "$repo_dir/packaging/generate-app-icon.swift" \
  --input "$icon_source" \
  --output "$app_dir/Contents/Resources/AppIcon.icns"

# Stage clean runtime files into Contents/Resources/stack via build-release-tarball.sh
"$repo_dir/packaging/build-release-tarball.sh" --version "$version" --output-dir "$tmp_dir" >/dev/null
tar -xzf "$tmp_dir/gluetun-stack-${version}.tar.gz" -C "$tmp_dir"
cp -Rp "$tmp_dir/gluetun-stack-${version}/." "$app_dir/Contents/Resources/stack/"
chmod -R go-w "$app_dir/Contents/Resources/stack"

# Optional bundled standalone Python 3 (required for self-contained release DMGs)
if [ -n "$python_url" ] || [ -n "$python_tarball" ]; then
  if [ -n "$python_url" ]; then
    case "$python_url" in
      *.tar.gz|*.tgz)
        python_tarball="$tmp_dir/python-standalone.tar.gz"
        ;;
      *)
        printf 'FAIL: --python-url must point to a .tar.gz archive\n' >&2
        exit 1
        ;;
    esac
    printf 'Downloading standalone Python archive...\n'
    curl --disable -fL --tlsv1.2 --proto '=https' --proto-redir '=https' \
      --max-redirs 5 --connect-timeout 15 --max-time 180 \
      -o "$python_tarball" -- "$python_url"
  fi
  if [ -n "$python_sha256" ]; then
    actual_sha=$(shasum -a 256 "$python_tarball" | awk '{print $1}')
    if [ "$actual_sha" != "$python_sha256" ]; then
      printf 'FAIL: standalone Python sha256 mismatch (expected %s, got %s)\n' \
        "$python_sha256" "$actual_sha" >&2
      exit 1
    fi
  fi
  py_extract="$tmp_dir/python-extract"
  mkdir -p "$py_extract"
  tar -xf "$python_tarball" -C "$py_extract"
  if [ -d "$py_extract/python/install" ]; then
    cp -Rp "$py_extract/python/install" "$app_dir/Contents/Resources/python"
  elif [ -d "$py_extract/python" ]; then
    cp -Rp "$py_extract/python" "$app_dir/Contents/Resources/python"
  else
    printf 'FAIL: unexpected standalone Python archive layout\n' >&2
    exit 1
  fi
  [ -x "$app_dir/Contents/Resources/python/bin/python3" ] || {
    printf 'FAIL: bundled python3 executable not found after extraction\n' >&2
    exit 1
  }
fi

# Ensure the assembled bundle is never group- or world-writable even under
# permissive umasks so runtime bundle-trust checks pass cleanly.
chmod -R go-w "$app_dir"

# Bottom-up ad-hoc code signing for all nested Mach-O libraries/binaries and bundle
if command -v codesign >/dev/null 2>&1; then
  printf 'Ad-hoc signing nested binaries and app bundle...\n'
  if [ -d "$app_dir/Contents/Resources/python" ]; then
    find "$app_dir/Contents/Resources/python" -type f \( -name '*.dylib' -o -name '*.so' -o -perm -111 \) |
      while IFS= read -r target; do
        if file -b "$target" 2>/dev/null | grep -q 'Mach-O'; then
          codesign --force --sign - "$target" >/dev/null 2>&1 || :
        fi
      done
  fi
  codesign --force --sign - "$app_dir/Contents/MacOS/GluetunStack"
  codesign --force --sign - "$app_dir"
  codesign --verify --deep --strict "$app_dir"
fi

printf 'PASS: assembled %s\n' "$app_dir"

if [ "$skip_dmg" -eq 0 ]; then
  dmg_stage="$tmp_dir/dmg-stage"
  mkdir -p "$dmg_stage"
  cp -Rp "$app_dir" "$dmg_stage/"
  ln -s /Applications "$dmg_stage/Applications"
  dmg_path="$output_dir/Gluetun-Stack-${version}-arm64.dmg"
  rm -f -- "$dmg_path"
  if diskutil help image create from >/dev/null 2>&1; then
    diskutil image create from --format UDZO --volumeName "Gluetun Stack" \
      "$dmg_stage" "$dmg_path" >/dev/null
  else
    hdiutil create -volname "Gluetun Stack" -srcfolder "$dmg_stage" \
      -ov -format UDZO "$dmg_path" >/dev/null
  fi
  dmg_sha=$(shasum -a 256 "$dmg_path" | awk '{print $1}')
  printf '%s  %s\n' "$dmg_sha" "$(basename -- "$dmg_path")" >"${dmg_path}.sha256"
  printf 'PASS: packaged %s (sha256: %s)\n' "$dmg_path" "$dmg_sha"
fi
