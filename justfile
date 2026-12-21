set shell := ["sh", "-eu", "-c"]

# List available recipes
default:
  @just --list

# Assemble dist/Gluetun Stack.app without installing (use 'just install' to avoid duplicate launcher entries)
build *args:
  ./packaging/build-macos-app.sh --skip-dmg {{args}}

# Build the release .dmg and .sha256 in dist/ (without leaving an unpacked .app in dist/)
dmg *args:
  ./packaging/build-macos-app.sh {{args}}

# Rebuild and install Gluetun Stack.app into /Applications (stop VPN & quit app first)
install *args:
  @if pgrep -x GluetunStack >/dev/null 2>&1; then \
    printf 'FAIL: stop the VPN and quit Gluetun Stack before replacing /Applications/Gluetun Stack.app\n' >&2; \
    exit 1; \
  fi; \
  lsregister="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"; \
  stage_dir=$(mktemp -d "${TMPDIR:-/tmp}/gluetun-install.XXXXXX"); \
  trap 'rm -rf -- "$stage_dir"' EXIT; \
  ./packaging/build-macos-app.sh --skip-dmg --output-dir "$stage_dir" {{args}}; \
  if [ -d "dist/Gluetun Stack.app" ]; then \
    [ ! -x "$lsregister" ] || "$lsregister" -u "$PWD/dist/Gluetun Stack.app" >/dev/null 2>&1 || :; \
    rm -rf -- "dist/Gluetun Stack.app"; \
  fi; \
  rm -rf -- "/Applications/Gluetun Stack.app"; \
  cp -Rp "$stage_dir/Gluetun Stack.app" "/Applications/Gluetun Stack.app"; \
  if [ -x "$lsregister" ]; then \
    "$lsregister" -u "$stage_dir/Gluetun Stack.app" >/dev/null 2>&1 || :; \
    "$lsregister" -f "/Applications/Gluetun Stack.app" >/dev/null 2>&1 || :; \
  fi; \
  printf 'PASS: installed /Applications/Gluetun Stack.app\n'

# Run Python and shell linters
lint:
  ruff check .
  shellcheck -s sh ./*.sh gluetun-stack lib/*.sh qbittorrent/sync-trackers.sh packaging/*.sh

# Run the Podman fake-engine regression test suite (parallel)
test:
  python3 tests/run_tests.py

# Run the Docker fake-engine safety regression suite
test-docker:
  PYTHONPATH=tests TEST_CONTAINER_ENGINE=docker python3 -m unittest \
    test_checker test_lifecycle test_monitor test_compose \
    test_runtime.ProductionHelperTests test_packaging_cli -v

# Run macOS app Swift tests
test-swift:
  @clt_plugin="/Library/Developer/CommandLineTools/usr/lib/swift/host/plugins/testing/libTestingMacros.dylib"; \
  xcode_dev="/Applications/Xcode.app/Contents/Developer"; \
  if [ -z "${DEVELOPER_DIR:-}" ] \
    && [ "$(xcode-select -p 2>/dev/null || :)" = "/Library/Developer/CommandLineTools" ] \
    && [ -x "$xcode_dev/Toolchains/XcodeDefault.xctoolchain/usr/bin/swift" ]; then \
    cd macos-app && DEVELOPER_DIR="$xcode_dev" swift test; \
  elif [ -z "${DEVELOPER_DIR:-}" ] \
    && [ "$(xcode-select -p 2>/dev/null || :)" = "/Library/Developer/CommandLineTools" ] \
    && [ -f "$clt_plugin" ]; then \
    cd macos-app && swift test -Xswiftc -load-plugin-library -Xswiftc "$clt_plugin"; \
  else \
    cd macos-app && swift test; \
  fi

# Run linters and all automated test suites
check: lint test test-docker test-swift
