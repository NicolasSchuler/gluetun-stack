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

# Run Python, shell, YAML, and Swift linters (uses uv virtualenv when available)
lint:
  @if command -v uv >/dev/null 2>&1; then \
    uv run ruff check . && \
    uv run pyright && \
    uv run vulture lib gluetun packaging vulture_whitelist.py --min-confidence 80 && \
    uv run yamllint -c .yamllint.yml compose*.yaml .github/workflows/*.yml; \
  else \
    ruff check . && \
    if command -v pyright >/dev/null 2>&1; then pyright; fi; \
  fi
  shellcheck -s sh ./*.sh gluetun-stack lib/*.sh qbittorrent/sync-trackers.sh packaging/*.sh .githooks/pre-commit
  @if command -v swiftlint >/dev/null 2>&1; then (cd macos-app && swiftlint lint --strict --config .swiftlint.yml); fi

# Run Periphery dead-code scan on macos-app/
lint-swift-deadcode:
  @xcode_dev="/Applications/Xcode.app/Contents/Developer"; \
  if [ -z "${DEVELOPER_DIR:-}" ] && [ -x "$xcode_dev/Toolchains/XcodeDefault.xctoolchain/usr/bin/swift" ]; then \
    export DEVELOPER_DIR="$xcode_dev"; \
  fi; \
  cd macos-app; \
  if swift build --build-tests --build-system native >/dev/null 2>&1; then \
    bin_path="$(swift build --build-system native --show-bin-path)"; \
  else \
    swift build --build-tests >/dev/null; \
    bin_path="$(swift build --show-bin-path)"; \
  fi; \
  periphery scan --config .periphery.yml --skip-build --index-store-path "${bin_path}/index/store"

# Run the Podman fake-engine regression test suite (parallel)
test:
  python3 tests/run_tests.py

# Run the Docker fake-engine safety regression suite (kept in sync with ci.yml)
test-docker:
  PYTHONPATH=tests TEST_CONTAINER_ENGINE=docker python3 tests/run_tests.py -v \
    test_checker test_lifecycle test_monitor test_compose \
    test_runtime.ProductionHelperTests test_packaging_cli test_proxy_guard \
    test_torrent_cli test_dns_and_socks5 test_wireguard_tuning \
    test_completion_hooks test_self_test test_observe test_safety_alerts \
    test_journal test_images

# Run macOS app Swift tests with warnings-as-errors
test-swift:
  @clt_plugin="/Library/Developer/CommandLineTools/usr/lib/swift/host/plugins/testing/libTestingMacros.dylib"; \
  xcode_dev="/Applications/Xcode.app/Contents/Developer"; \
  if [ -z "${DEVELOPER_DIR:-}" ] \
    && [ "$(xcode-select -p 2>/dev/null || :)" = "/Library/Developer/CommandLineTools" ] \
    && [ -x "$xcode_dev/Toolchains/XcodeDefault.xctoolchain/usr/bin/swift" ]; then \
    cd macos-app && DEVELOPER_DIR="$xcode_dev" swift test -Xswiftc -warnings-as-errors; \
  elif [ -z "${DEVELOPER_DIR:-}" ] \
    && [ "$(xcode-select -p 2>/dev/null || :)" = "/Library/Developer/CommandLineTools" ] \
    && [ -f "$clt_plugin" ]; then \
    cd macos-app && swift test -Xswiftc -warnings-as-errors -Xswiftc -load-plugin-library -Xswiftc "$clt_plugin"; \
  else \
    cd macos-app && swift test -Xswiftc -warnings-as-errors; \
  fi

# Render the documentation screenshots from sample data into docs/assets/screens/ (needs `brew install webp`)
docs-images:
  @xcode_dev="/Applications/Xcode.app/Contents/Developer"; \
  if [ -z "${DEVELOPER_DIR:-}" ] \
    && [ "$(xcode-select -p 2>/dev/null || :)" = "/Library/Developer/CommandLineTools" ] \
    && [ -x "$xcode_dev/Toolchains/XcodeDefault.xctoolchain/usr/bin/swift" ]; then \
    export DEVELOPER_DIR="$xcode_dev"; \
  fi; \
  render_dir="$PWD/docs/assets/screens/.render"; \
  (cd macos-app && swift run GluetunStackSnapshotter --docs "$render_dir"); \
  ./packaging/encode-doc-images.sh --render-dir "$render_dir"

# Install optional fast local pre-commit hooks (.githooks/pre-commit)
install-hooks:
  chmod +x .githooks/pre-commit
  git config core.hooksPath .githooks
  printf 'PASS: enabled git hooks in .githooks/\n'

# Run linters and all automated test suites
check: lint test test-docker test-swift

# Run Tier 1 real-engine integration E2E (no VPN credentials needed; runtime: colima, docker-desktop, podman)
e2e-engine runtime="colima":
  @case "{{runtime}}" in \
    colima) engine="docker"; target="colima" ;; \
    docker-desktop) engine="docker"; target="desktop-linux" ;; \
    podman) engine="podman"; target="podman-machine-default" ;; \
    *) printf 'FAIL: runtime must be colima, docker-desktop, or podman (got %s)\n' "{{runtime}}" >&2; exit 2 ;; \
  esac; \
  GLUETUN_ENGINE_E2E=1 python3 e2e/engine_integration_e2e.py --engine "$engine" --target "$target"

# Run full live E2E verification (Tier 1 engine + Tier 2 Proton VPN + Tier 3 fault injection; disconnect Mac VPN first)
e2e runtime="colima" wg_key="":
  @case "{{runtime}}" in \
    colima) engine="docker"; target="colima" ;; \
    docker-desktop) engine="docker"; target="desktop-linux" ;; \
    podman) engine="podman"; target="podman-machine-default" ;; \
    *) printf 'FAIL: runtime must be colima, docker-desktop, or podman (got %s)\n' "{{runtime}}" >&2; exit 2 ;; \
  esac; \
  key="{{wg_key}}"; \
  if [ -z "$key" ]; then \
    if [ -f "$HOME/.local/share/gluetun-stack/secrets/wireguard_private_key" ]; then \
      key="$HOME/.local/share/gluetun-stack/secrets/wireguard_private_key"; \
    elif [ -f "secrets/wireguard_private_key" ]; then \
      key="$PWD/secrets/wireguard_private_key"; \
    else \
      printf 'FAIL: no wireguard_private_key found; pass wg_key=/path/to/key-or-wg.conf\n' >&2; \
      exit 2; \
    fi; \
  fi; \
  case "$key" in \
    *.conf) wg_flag="--wg-conf" ;; \
    *) wg_flag="--wg-key-file" ;; \
  esac; \
  GLUETUN_ENGINE_E2E=1 python3 e2e/engine_integration_e2e.py --engine "$engine" --target "$target" && \
  GLUETUN_LIVE_E2E=1 python3 e2e/live_vpn_e2e.py --engine "$engine" --target "$target" "$wg_flag" "$key" && \
  GLUETUN_LIVE_E2E=1 python3 e2e/fault_injection_e2e.py --allow-fault-injection --runtimes "{{runtime}}" "$wg_flag" "$key"

# Remove SwiftPM build trees, staging outputs, and local Python linter/test caches (preserves .env, .runtime.json, .monitor/, state/, and geoip/)
clean:
  rm -rf macos-app/.build dist .ruff_cache .pytest_cache
  find . -maxdepth 4 -type d -name '__pycache__' -not -path './.venv/*' -exec rm -rf {} +
