# Repository Guidelines

## Project Structure & Module Organization

This repository runs Gluetun and qBittorrent over Proton WireGuard using rootless Podman or standard local Linux Docker in Colima or Docker Desktop on macOS. Docker may be rootful inside its VM and is not equivalent to rootless Podman. Remote endpoints and Linux hosts are out of scope. `compose.yaml` defines the base `gluetun` service (`compose.podman.yaml` and `compose.docker.yaml` supply explicitly selected Gluetun runtime settings); `compose.qbittorrent.yaml` and `compose.qbittorrent.{podman,docker}.yaml` layer `qbittorrent` plus Gluetun's Web UI port and port-forwarding hooks for `STACK_PROFILE=full` (omitted when `STACK_PROFILE=vpn-only`); `compose.trackers.yaml` and `compose.trackers.{podman,docker}.yaml` supply `trackers-sync` only when `STACK_PROFILE=full` and `TRACKER_MODE=public`; `compose.proxy.yaml` and `compose.proxy.{podman,docker}.yaml` supply the opt-in isolated `vpn-proxy` HTTP/HTTPS `CONNECT` proxy guard (`VPN_PROXY_ENABLED=1`), with `compose.socks5.yaml` adding the opt-in guarded SOCKS5h listener (`VPN_SOCKS5_ENABLED=1`); `compose.watch.yaml` mounts the opt-in `/watch` folder when `TORRENT_WATCH_PATH` is set; `compose.mtu.yaml` sets opt-in validated `WIREGUARD_MTU`. The root holds only operator entry points: `gluetun-stack`, `start-stack.sh`, `check-connection.sh`, `stop-stack.sh`, `monitor-stack.sh`, `update-geoip.sh`, and the Compose wrapper `stack-compose.sh`. Everything they share lives in `lib/`: the sourced shell helpers `container-runtime.sh`, `vpn-mode.sh`, and `monitor-lock.sh`, the cached-bytecode launchers `stack_entry.py` and `cli_main.py`, the core shared Python package `lib/gluetun_stack/` (`constants.py`, `text_sanitize.py`, `fs_security.py`, `dotenv.py`, `monitor_state.py`, `config_schema.py`, `progress.py`, `compose.py`, `qbt_client.py`, `diagnose_redact.py`, `lifecycle_tx.py`), the standalone scripts `select-countries.py`, `geoip-lookup.py`, and `monitor-files.py`, `completion_hooks.py`, `stack_cli.py`, and `stack_helpers.py`, which holds the parsers and rule tables used by shell scripts. Do not embed Python in shell scripts; add a `stack_helpers.py` subcommand instead so ruff and unit tests cover it.

`qbittorrent/` contains tracker synchronization and configuration assets; `gluetun/` holds the read-only control-server auth file, custom DNS firewall rules, and the isolated `proxy-guard.py` HTTP/HTTPS `CONNECT` proxy guard; `contrib/` holds optional host integration. Regression tests live in `tests/` (shared fakes and fixtures in `tests/support.py`); operational documentation lives in `docs/`. This file is the authoritative contributor guide. Read `docs/architecture.md` before changing service relationships.

## Build, Test, and Development Commands

There is no application build step. Run from the repository root:

- `python3 -m unittest discover -s tests`: run regression tests (default Podman fake engine), including `test_dead_code.py` (stdlib reachability, CI/justfile sync, and operator doc-link checks).
- `PYTHONPATH=tests TEST_CONTAINER_ENGINE=docker python3 -m unittest test_checker test_lifecycle test_monitor test_compose test_runtime.ProductionHelperTests test_packaging_cli test_proxy_guard test_torrent_cli test_dns_and_socks5 test_wireguard_tuning test_completion_hooks -v`: run Docker fake-engine safety regressions.
- `ruff check .`: lint Python helpers and tests (includes `ARG` unused-argument checks, `D100` module docstrings, and `D101`/`D103` on `lib/gluetun_stack/`, `gluetun/`, and `lib/geoip-lookup.py`).
- `pyright`: static type check `lib/`, `gluetun/`, and `packaging/` (configured via `pyrightconfig.json`).
- `shellcheck -s sh ./*.sh gluetun-stack lib/*.sh qbittorrent/sync-trackers.sh packaging/*.sh`: lint all shell scripts together so sourced helpers resolve.
- `just test-swift`: build and run `macos-app/` Swift tests with `-Xswiftc -warnings-as-errors` (CI also runs SwiftLint via `macos-app/.swiftlint.yml`, Periphery via `macos-app/.periphery.yml`, and `GluetunStackSnapshotter` smoke renders).
- `CHECK_ONLY=1 ./start-stack.sh`: validate startup configuration without starting containers; may update local configuration but does not save `.runtime.json`.
- `./start-stack.sh`: start and verify the live stack.
- `./check-connection.sh`: verify a running stack; a leak verdict triggers teardown. Exit codes: `0` pass, `1` failed check, `2` unmade check, `3`/`4` leak, `5` not ready (fail-closed or mid-transition). Keep that split when adding checks: only an observed unsafe state may be `1`.
- `./stop-stack.sh`: stop the stack and verify teardown.

Route Compose operations through `./stack-compose.sh`, for example `./stack-compose.sh config --quiet`.

## Coding Style & Naming Conventions

Use POSIX `sh`, `set -eu`, two-space shell indentation, and quoted expansions. Python uses four-space indentation, descriptive snake_case identifiers, and only the standard library. Follow `ruff.toml` (Python 3.11 target, 88-character lines). Keep executable filenames descriptive and hyphenated. Reuse shared helpers instead of duplicating logic.

Document **invariants, trust boundaries, and why** (never restate obvious code):
- **Swift:** Keep `GluetunStackCore` and `GluetunStackUI` as internal targets (no unused `.library` products), prefer `public private(set) var` with explicit mutators for invariant-bearing state, and add `///` comments on public types/methods with preconditions or security boundaries.
- **Python:** Keep module docstrings (`D100`) on all non-test modules and concise docstrings (`D101`/`D103`) on `lib/gluetun_stack/` and `gluetun/`; avoid `# noqa: F401` on re-exports (use explicit `import X as X`).
- **Shell:** Include a short header block (purpose, execution vs. sourcing mode, exit codes) and 1–2 line contract comments on shared or security-critical functions.

## Testing Guidelines

Use `unittest` with `test_*` methods and focused regression fixtures; put tests in the subject file (`test_checker.py`, `test_monitor.py`, `test_lifecycle.py`, …) and shared fakes in `tests/support.py`. For faster local runs across CPU cores, `python3 tests/run_tests.py` runs the same `unittest` modules in parallel. Container operations and external requests are faked; tests create their own configuration and catalogs. Process lifecycle tests need local `ps` and child signalling; the HTTP timeout regression uses an ephemeral loopback listener. No numeric coverage threshold is configured. Add a regression for security fixes, run the four validation commands above, and report unavailable live checks separately.

## Commit & Pull Request Guidelines

History commonly uses `feat:`, `fix:`, `chore:`, and `docs:` prefixes. Write concise, descriptive subjects. Pull requests should explain behavior changes, relevant issues, validation results, and operational impact. Update affected documentation alongside flags, configuration, or verification changes. Detailed dated live-test results belong only in `docs/live-test-results.md` (with only the summary month mirrored in `README.md`).

## Security & Configuration

Preserve fail-closed verification, namespace isolation, loopback-only published access, and the closed Gluetun control server. Pin every operation to the saved engine, connection/context, and endpoint in ignored `.runtime.json`, separate from `.env`; retain the record after stop. Never change global runtime defaults. Keep host monitor state in `.monitor/`. The permanent `lifecycle.guard` serializes startup, stop, and operator Compose mutations; preserve the separate monitor guard and immediate emergency leak shutdown. Never commit `.env`, WireGuard keys, live qBittorrent configuration, or generated runtime data, or `.runtime.json`. Keep Podman rootless with its SELinux label workaround confined to the Podman overlay; Docker uses bounded local logs without that workaround, and both runtimes set `restart: "no"` so the stack never restores itself unverified. Obtain explicit authorization before live lifecycle actions, pushing, or merging; preserve unrelated changes.
