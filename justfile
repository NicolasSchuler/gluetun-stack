set shell := ["sh", "-eu", "-c"]

# List available recipes
default:
  @just --list

# Rebuild dist/Gluetun Stack.app (release binary, bundled scripts, ad-hoc signing)
build *args:
  ./packaging/build-macos-app.sh --skip-dmg {{args}}

# Build dist/Gluetun Stack.app and the release .dmg
dmg *args:
  ./packaging/build-macos-app.sh {{args}}

# Rebuild and install Gluetun Stack.app into /Applications (stop VPN & quit app first)
install: build
  @if pgrep -x GluetunStack >/dev/null 2>&1; then \
    printf 'FAIL: stop the VPN and quit Gluetun Stack before replacing /Applications/Gluetun Stack.app\n' >&2; \
    exit 1; \
  fi
  rm -rf "/Applications/Gluetun Stack.app"
  cp -Rp "dist/Gluetun Stack.app" "/Applications/Gluetun Stack.app"
  @printf 'PASS: installed /Applications/Gluetun Stack.app\n'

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
  if [ "$(xcode-select -p 2>/dev/null || :)" = "/Library/Developer/CommandLineTools" ] && [ -f "$clt_plugin" ]; then \
    cd macos-app && swift test -Xswiftc -load-plugin-library -Xswiftc "$clt_plugin"; \
  else \
    cd macos-app && swift test; \
  fi

# Run linters and all automated test suites
check: lint test test-docker test-swift
