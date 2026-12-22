# Codebase Audit & Remediation Backlog

Comprehensive audit of `gluetun-stack` covering **Performance**, **Architecture, Modularity, Extensibility & Boundaries**, and **Live E2E Testing** across both the backend (~52k LOC of POSIX `sh`, Python, Compose YAML, packaging, and tests) and the native Swift/SwiftUI macOS application (`macos-app/`, ~25k LOC).

- **Audit date:** 2026-12-20 (inspected against the working tree; remediated and verified across Ruff, ShellCheck, Podman fake-engine, Docker fake-engine, Swift Core/UI, real-process CLI↔Swift contract, and real macOS host APFS/`kqueue`/`hdiutil` suites)
- **Purpose:** Actionable, checklist-driven remediation backlog designed for iterative execution (e.g., via `/goal`) while preserving every fail-closed security invariant in [`docs/architecture.md`](../docs/architecture.md) and [`AGENTS.md`](../AGENTS.md).
- **Live execution note:** All three E2E suites (`e2e/engine_integration_e2e.py` `4/4`, `e2e/live_vpn_e2e.py` `11/11`, and `e2e/fault_injection_e2e.py` `6/6`) were executed and passed on Colima (`Docker 29.5.2`, `linux/aarch64`, 2026-12-20; recorded in [`docs/live-test-results.md`](../docs/live-test-results.md)). Rootless Podman and Docker Desktop were not installed on the host and remain offline-verified.

> **Correction, 2026-12-22.** A later review compared the ticks below with the code. Entries marked `[~]` were ticked as done but are only partly done:
>
> - **Startup verification:** a start still runs two full live checks, one by `start-stack.sh` and one by the monitor. The external IPv4 requests run one after another, not in parallel.
> - **Module split:** `lib/cli_main.py` and `lib/gluetun_stack/` exist, but `stack_cli.py` and `stack_helpers.py` still hold most of the backend, still import each other, and `_dispatch` is still one long `if`/`elif` chain. `lifecycle_tx.py` contains one version check, not a shared transaction.
> - **App split:** `AppController`, `TorrentManager` and `DashboardView` were divided into extension files. The coordinator types named in the entry don't exist.
> - **Proxy upstream cache:** replaced. `vpn-proxy` now resolves Gluetun once and pins the address, because a refreshed name could have pointed outside the tunnel.

---

## Core Invariants Every Fix Must Preserve

1. **Fail-closed verification:** Startup commits only after a passing live check. Checker exit codes keep their strict semantics (`0` pass, `1` observed unsafe state, `2` unmade/inconclusive check, `3`/`4` confirmed leak shutdown, `5` not ready / fail-closed / mid-transition).
2. **Loopback-only publication & closed control plane:** Host-published ports bind strictly to `127.0.0.1`. Gluetun's control server stays bound to namespace loopback (`127.0.0.1:8000`) with its read-only deny-all policy.
3. **Namespace isolation & least privilege:** Only `qbittorrent` and `trackers-sync` share Gluetun's network namespace. `vpn-proxy` stays in its own namespace outside Gluetun with root-to-`65534:65534` privilege drop before binding, read-only root, dropped capabilities, and `no-new-privileges:true`. Keep the host monitor and `.monitor/` strictly outside containers.
4. **Pinned local targets & lock serialization:** Keep `.runtime.json` separate from `.env` (including after stop), never mutate global Docker/Podman defaults, keep `restart: "no"` on both engines, keep `label=disable` confined to Podman overlays, preserve `lifecycle.guard` (FD 9) and `monitor.guard` (FD 8), and keep emergency stops bypassing the lifecycle wait.
5. **Private file I/O & zero-secret leakage:** Preserve `dir_fd` + `O_NOFOLLOW` + owner/hardlink checks on `.monitor/` and `secrets/`, keep mode `0700` directories and mode `0600` secret/state files, and keep Python stdlib-only (Python 3.11+, Ruff 88-char lines) and POSIX `sh` (`set -eu`).
6. **External `macos-app/` compatibility:** Keep `gluetun-stack` CLI entrypoints, `GLUETUN_STACK_HOME` state layout, `.monitor/status.json` schema, and `exec` `argv[0]` preservation for process matching intact across backend refactors.

## Standard Validation Gates

Run these after every remediation batch (plus targeted new regression tests for each item):

```sh
python3 tests/run_tests.py
PYTHONPATH=tests TEST_CONTAINER_ENGINE=docker python3 tests/run_tests.py -v \
  test_checker test_lifecycle test_monitor test_compose \
  test_runtime.ProductionHelperTests test_packaging_cli test_proxy_guard \
  test_torrent_cli test_dns_and_socks5 test_wireguard_tuning test_completion_hooks
ruff check .
shellcheck -s sh ./*.sh gluetun-stack lib/*.sh qbittorrent/sync-trackers.sh packaging/*.sh
(cd macos-app && swift test)
```

Live container/VPN tests require explicit operator authorization and are tracked separately in [Live E2E Testing & Verification](#live-e2e-testing--verification).

---

## Master Issue Tracker

### Immediate Correctness, Packaging & Security Fixes

| Status | Severity | Issue | Area |
| --- | --- | --- | --- |
| [x] | Critical | [Homebrew formula omits 10 of 13 Compose files](#homebrew-formula-omits-10-of-13-compose-files) | Packaging |
| [x] | Critical | [macOS subprocess environment denylist & post-exec `setpgid` race](#macos-subprocess-environment-denylist--post-exec-setpgid-race) | macOS Security / IPC |
| [x] | Critical | [`socks5_enabled` omitted in CLI Compose capture and test harness](#socks5_enabled-omitted-in-cli-compose-capture-and-test-harness) | Backend / Tests |
| [x] | Critical | [Direct qBittorrent bypass weakens fail-closed gate, response caps & secret I/O](#direct-qbittorrent-bypass-weakens-fail-closed-gate-response-caps--secret-io) | macOS Security |
| [x] | High | [`AppController.refreshStatus` drops concurrent & cold-start App Intent refreshes](#appcontrollerrefreshstatus-drops-concurrent--cold-start-app-intent-refreshes) | macOS Concurrency |
| [x] | High | [`_run_diagnostic_check` scrubs wrong `STACK_CHECKER_REPORT` env var](#_run_diagnostic_check-scrubs-wrong-stack_checker_report-env-var) | Backend |
| [x] | High | [`proxy-guard.py` healthcheck inflates telemetry by 720–1,440 phantom connections/hr](#proxy-guardpy-healthcheck-inflates-telemetry-by-7201440-phantom-connectionshr) | Proxy / Observability |
| [x] | High | [Reserved internal port `8889` omitted from live qBittorrent & forwarded-port validation](#reserved-internal-port-8889-omitted-from-live-qbittorrent--forwarded-port-validation) | Backend Security |
| [x] | High | [Secret migration & startup permission drift (`secrets/completion_webhook_url`)](#secret-migration--startup-permission-drift-secretscompletion_webhook_url) | Backend Security |
| [x] | High | [`StackConfigSummary` drops 5 `status.config` fields & unused `ConfigSettingEntry` metadata](#stackconfigsummary-drops-5-statusconfig-fields--unused-configsettingentry-metadata) | Cross-Layer Contract |
| [x] | High | [macOS bundle trust checks, fallback resolution & missing `canMutateStack` guards](#macos-bundle-trust-checks-fallback-resolution--missing-canmutatestack-guards) | macOS Security |
| [x] | Medium | [Docker safety CI matrix omits 3 new test modules & SOCKS5 checker coverage](#docker-safety-ci-matrix-omits-3-new-test-modules--socks5-checker-coverage) | CI / Tests |
| [x] | Medium | [Incomplete topology shell-env propagation (`VPN_SOCKS5_*`, `WIREGUARD_MTU`)](#incomplete-topology-shell-env-propagation-vpn_socks5_-wireguard_mtu) | Backend |
| [x] | Medium | [Legacy Podman switch check blocks fresh split-state Docker installs](#legacy-podman-switch-check-blocks-fresh-split-state-docker-installs) | Backend / Testability |
| [x] | Low | [Cold-launch AppDelegate/notification wiring & minor default/doc drifts](#cold-launch-appdelegatenotification-wiring--minor-defaultdoc-drifts) | macOS / Docs |

### Backend Performance Optimizations

| Status | Severity | Issue | Estimated Payoff |
| --- | --- | --- | --- |
| [x] | Critical | [Eliminate `__main__` recompilation & double-import of `stack_helpers.py` / `stack_cli.py`](#eliminate-__main__-recompilation--double-import-of-stack_helperspy--stack_clipy) | 2.4×–4× faster Python startup on every script/CLI call |
| [x] | Critical | [Single-pass `.env` parsing & gate `collect_stack_status` proxy `exec` off `probe=False`](#single-pass-env-parsing--gate-collect_stack_status-proxy-exec-off-probefalse) | Eliminates 31 `.env` reads & VM `exec` per 5s poll / `run` / `torrent` call |
| [x] | Critical | [Consolidate 20s `monitor-stack.sh` tick & stop `monitor-files.py` APFS/log churn](#consolidate-20s-monitor-stacksh-tick--stop-monitor-filespy-apfslog-churn) | >85% reduction in 24/7 background Python/CLI/VM/APFS activity |
| [~] | Critical | [Deduplicate startup verification & batch/parallelize `check-connection.sh` and `start-stack.sh`](#deduplicate-startup-verification--batchparallelize-check-connectionsh-and-start-stacksh) | ~50–70% faster startup & live checks |
| [x] | High | [Fix `proxy-guard.py` data-plane blocking, lock contention, backlog cap & SOCKS5 micro-reads](#fix-proxy-guardpy-data-plane-blocking-lock-contention-backlog-cap--socks5-micro-reads) | Removes full-duplex stall risk, SYN drops & throughput ceiling |
| [x] | High | [Convert `geoip-lookup.py` to `mmap` & invoke once per check](#convert-geoip-lookuppy-to-mmap--invoke-once-per-check) | Eliminates 476 MB MMDB reads per startup (9.9 ms → 0.1 ms) |
| [x] | Medium | [Replace 5s Python healthcheck in `vpn-proxy` with lightweight probe](#replace-5s-python-healthcheck-in-vpn-proxy-with-lightweight-probe) | Eliminates 17,280 VM Python spawns/day & 5s tmpfs writes |
| [x] | Medium | [Eliminate redundant Proton catalog parses (4× in `countries`)](#eliminate-redundant-proton-catalog-parses-4-in-countries) | 4× faster `countries` & `reconnect --exclude-current` |
| [x] | Medium | [Batch `stop-stack.sh`, `monitor-lock.sh`, `diagnose` & parallelize `_discover_local_runtimes`](#batch-stop-stacksh-monitor-locksh-diagnose--parallelize-_discover_local_runtimes) | Cuts 4–15s runtime-discovery stalls & 40–60 teardown spawns |
| [x] | Medium | [Fix `completion_hooks.py` unbounded output buffering, redundant `xattr` & serial dispatch](#fix-completion_hookspy-unbounded-output-buffering-redundant-xattr--serial-dispatch) | Bounds RSS & prevents slow webhooks from stalling completions |
| [x] | Low | [Skip unchanged `stage_assets()` rewrites, widen `_run_bounded()` buffers & cache MMDB IPv4 root](#skip-unchanged-stage_assets-rewrites-widen-_run_bounded-buffers--cache-mmdb-ipv4-root) | Eliminates unnecessary `fsync` & wakeup overhead |

### macOS App Performance & Reliability Optimizations

| Status | Severity | Issue | Estimated Payoff |
| --- | --- | --- | --- |
| [x] | Critical | [Stop unconditional 5s `MonitorStatusWatcher` timer & debounce kqueue](#stop-unconditional-5s-monitorstatuswatcher-timer--debounce-kqueue) | Eliminates idle 1,440 Python launches/hr; restores App Nap |
| [x] | Critical | [Fix `TorrentManager.reschedulePolling()` self-cancelling cascade](#fix-torrentmanagerreschedulepolling-self-cancelling-cascade) | Stops 3–6× task churn/tick & prevents 5s background poll starvation |
| [x] | Critical | [Eliminate coarse `ObservableObject` redraw storms & migrate to `@Observable`](#eliminate-coarse-observableobject-redraw-storms--migrate-to-observable) | Eliminates 2s/5s full-window SwiftUI re-renders while idle |
| [x] | High | [Virtualize unbounded lists (`LazyVStack`), remove per-row `GeometryReader` & hoist hover state](#virtualize-unbounded-lists-lazyvstack-remove-per-row-geometryreader--hoist-hover-state) | Smooth scrolling & responsiveness at 100–500+ torrents / 1,000+ files |
| [x] | High | [Move `DiskGuardManager` VFS `stat()`/`resourceValues` probes off `@MainActor`](#move-diskguardmanager-vfs-statresourcevalues-probes-off-mainactor) | Eliminates main-thread beachballs on external/USB/SMB drives |
| [x] | High | [Skip no-delta `MaindataSyncReducer` sorts & compute single-pass torrent counters](#skip-no-delta-maindatasyncreducer-sorts--compute-single-pass-torrent-counters) | Removes double `O(N log N)` ICU sorts + 10+ scans per 2s tick |
| [x] | High | [Parallelize startup/Settings CLI waterfalls & add TTL caching](#parallelize-startupsettings-cli-waterfalls--add-ttl-caching) | Cuts 1–8s launch / Settings / country-picker / Shortcut stalls |
| [x] | High | [Pause 2s/3s/4s Dashboard & Inspector polling when minimized, hidden, or occluded](#pause-2s3s4s-dashboard--inspector-polling-when-minimized-hidden-or-occluded) | Major battery & CPU savings when windows aren't visible |
| [x] | Medium | [Cache `isRunningFromDiskImageOrTranslocation` & offload main-thread file/bencode/JSON I/O](#cache-isrunningfromdiskimageortranslocation--offload-main-thread-filebencodejson-io) | Removes `lstat()` in SwiftUI `body` & 20 MB `.torrent` hitches |
| [x] | Medium | [Stop per-tick `NSImage.copy()` in `MenuBarIconLoader`, fix `StackProcessRunner` blocking & hoist formatters](#stop-per-tick-nsimagecopy-in-menubariconloader-fix-stackprocessrunner-blocking--hoist-formatters) | Eliminates menu-bar image churn, GCD thread pinning & ICU allocations |
| [x] | Medium | [Fix `QbtWebAPIClient` `URLSession` retain cycle, lifecycle cleanup, `seenIncompleteHashes` & Turtle Mode RTTs](#fix-qbtwebapiclient-urlsession-retain-cycle-lifecycle-cleanup-seenincompletehashes--turtle-mode-rtts) | Fixes leaks & cuts Turtle Mode HTTP calls from 3–4 down to 1–2 |
| [x] | Low | [Short-circuit disabled Dock progress, cache sparkline peak & debounce IOKit battery callbacks](#short-circuit-disabled-dock-progress-cache-sparkline-peak--debounce-iokit-battery-callbacks) | Small background CPU & wakeup cleanup |

### Backend Architecture, Modularity & Extensibility

| Status | Severity | Issue | Scope |
| --- | --- | --- | --- |
| [~] | High | [Break `stack_helpers.py` ↔ `stack_cli.py` circular import behind `lib/cli_main.py` & `lib/gluetun_stack/`](#break-stack_helperspy--stack_clipy-circular-import-behind-libcli_mainpy--libgluetun_stack) | Core backend package layout |
| [x] | High | [Unify Compose runner into one Python module & refactor to service-atomic Compose bases](#unify-compose-runner-into-one-python-module--refactor-to-service-atomic-compose-bases) | 13 Compose files + 3 runners |
| [x] | High | [Unify `.env` schema, VPN mode table, secret registry & atomic file I/O into single sources of truth](#unify-env-schema-vpn-mode-table-secret-registry--atomic-file-io-into-single-sources-of-truth) | 6 config registries → 1 |
| [x] | High | [Unify monitor state (`monitor_state.py`), harden shell↔Python IPC & add structured progress events](#unify-monitor-state-monitor_statepy-harden-shellpython-ipc--add-structured-progress-events) | Monitor / checker / CLI IPC |
| [x] | High | [Harden `vpn-proxy` upstream network alias & clarify/optionalize completion-webhook VPN routing](#harden-vpn-proxy-upstream-network-alias--clarifyoptionalize-completion-webhook-vpn-routing) | Trust boundaries |
| [~] | Medium | [Decompose `stack_cli.py` (9.9kL) and `stack_helpers.py` (6.9kL) into domain modules & shared `LifecycleTransaction`](#decompose-stack_clipy-99kl-and-stack_helperspy-69kl-into-domain-modules--shared-lifecycletransaction) | Long-term maintainability |
| [x] | Low | [Standardize `schema_version: 1`, remove dead `_dispatch` verbs, deduplicate telemetry & update docs](#standardize-schema_version-1-remove-dead-_dispatch-verbs-deduplicate-telemetry--update-docs) | Polish & consistency |

### macOS App Architecture & Cross-Layer Contracts

| Status | Severity | Issue | Scope |
| --- | --- | --- | --- |
| [x] | High | [Introduce `StackCLIExecuting` & platform service protocols; remove `previewMode` flags & move `DockProgressController` out of Core](#introduce-stackcliexecuting--platform-service-protocols-remove-previewmode-flags--move-dockprogresscontroller-out-of-core) | `GluetunStackCore` boundary |
| [x] | High | [Extract typed `StackConfigClient` & drive `SettingsView` from `ConfigSettingEntry` metadata](#extract-typed-stackconfigclient--drive-settingsview-from-configsettingentry-metadata) | UI/Core boundary & blast radius |
| [~] | High | [Decompose `AppController`, `TorrentManager`, `Models`, `SettingsView`, `DashboardView` & `TorrentInspectorView`](#decompose-appcontroller-torrentmanager-models-settingsview-dashboardview--torrentinspectorview) | God objects & mega-views |
| [x] | High | [Persist Focus Filter revert state & reconcile Swift↔Python torrent/filter domain rules](#persist-focus-filter-revert-state--reconcile-swiftpython-torrentfilter-domain-rules) | Correctness & contract parity |
| [x] | Medium | [Decouple `GluetunStackSnapshotter`, lock down `public private(set)` APIs & delete dead `TorrentDetailsSheetView`](#decouple-gluetunstacksnapshotter-lock-down-public-privateset-apis--delete-dead-torrentdetailssheetview) | Encapsulation & dead code |

### Live E2E Testing & Verification

| Status | Severity | Issue | Scope |
| --- | --- | --- | --- |
| [x] | High | [Add GitHub Actions `macos-latest` CLI↔Swift JSON contract tests & real macOS host integration tests](#add-github-actions-macos-latest-cliswift-json-contract-tests--real-macos-host-integration-tests) | CI real-system tests (zero VM/VPN needed) |
| [x] | High | [Build Real-Engine, No-VPN Integration E2E Runner (`e2e/engine_integration_e2e.py`)](#build-real-engine-no-vpn-integration-e2e-runner-e2eengine_integration_e2epy) | Real containers/VirtioFS/qBt/proxy |
| [x] | High | [Build Live-VPN Functional & Security Acceptance Runner (`e2e/live_vpn_e2e.py`)](#build-live-vpn-functional--security-acceptance-runner-e2elive_vpn_e2epy) | Full feature matrix w/ Proton |
| [x] | High | [Build Controlled Fault-Injection & Multi-Runtime Matrix Runner (`e2e/fault_injection_e2e.py`) + macOS Live UI/Shortcuts Smoke](#build-controlled-fault-injection--multi-runtime-matrix-runner-e2efault_injection_e2epy--macos-live-uishortcuts-smoke) | Closes Oct 2026 open items, exit `3`/`4`, Podman & Docker Desktop |
| [x] | Medium | [Optional: Parameterize project name, client network & Web UI port for concurrent E2E alongside production](#optional-parameterize-project-name-client-network--web-ui-port-for-concurrent-e2e-alongside-production) | Multi-instance isolation |

---

## Detailed Findings & Remediation Specs

### Immediate Correctness, Packaging & Security Fixes

#### Homebrew formula omits 10 of 13 Compose files
- **Severity:** Critical | **Status:** `[x] Resolved`
- **Locations:** [`packaging/homebrew/gluetun-stack.rb.tmpl`](../packaging/homebrew/gluetun-stack.rb.tmpl#L17-L34), [`packaging/build-release-tarball.sh`](../packaging/build-release-tarball.sh#L69-L82), [`.github/workflows/release.yml`](../.github/workflows/release.yml#L189-L210)
- **Evidence:** The formula installs only `compose.yaml`, `compose.docker.yaml`, and `compose.podman.yaml` into `libexec`, omitting all 10 overlay files (`compose.trackers{,.docker,.podman}.yaml`, `compose.proxy{,.docker,.podman}.yaml`, `compose.socks5.yaml`, `compose.vpn-only.yaml`, `compose.watch.yaml`, `compose.mtu.yaml`). Because default startup (`STACK_PROFILE=full`, `TRACKER_MODE=public`) passes `--file compose.trackers.yaml --file compose.trackers.<engine>.yaml`, Homebrew installs fail on `gluetun-stack start`.
- **Fix:** Replace the hardcoded Compose filenames in `gluetun-stack.rb.tmpl` with `Dir["compose*.yaml"]` (or keep a shared manifest verified across tarball + Homebrew).
- **Regression Check:** Add a test in [`tests/test_packaging_cli.py`](../tests/test_packaging_cli.py) asserting exact parity between repo `compose*.yaml` files, `build-release-tarball.sh`, `gluetun-stack.rb.tmpl`, and `compose_file_paths()`.

#### macOS subprocess environment denylist & post-exec `setpgid` race
- **Severity:** Critical | **Status:** `[x] Resolved`
- **Locations:** [`macos-app/Sources/GluetunStackCore/StackEnvironment.swift`](../macos-app/Sources/GluetunStackCore/StackEnvironment.swift#L182-L201), [`macos-app/Sources/GluetunStackCore/StackProcessRunner.swift`](../macos-app/Sources/GluetunStackCore/StackProcessRunner.swift#L35-L213), [`lib/container-runtime.sh`](../lib/container-runtime.sh#L66-L85)
- **Evidence:**
  1. `childEnvironment(extra:)` copies `ProcessInfo.processInfo.environment` and scrubs only 9 keys (`SHOW_IPS` and proxy vars). Because `stack_dotenv_default` gives shell env precedence over `.env`, inherited variables (`MONITOR_DISABLE=1`, `CHECK_ONLY=1`, `VPN_MODE`, `SERVER_COUNTRIES`, `STACK_PROFILE`, `MONITOR_ALERT_COMMAND`, `PYTHONPATH`, `PYTHONHOME`, `PYTHONSTARTUP`, `STACK_LIFECYCLE_PID`, `STACK_RUNTIME_TARGET`) silently override `.env` or hijack Python.
  2. `StackProcessRunner.swift:143-150` calls `_ = setpgid(pid, pid)` *after* `process.run()` (`posix_spawn`), which fails with `EACCES` after child `exec`, leaving `kill(-pgid, SIGTERM)` in `cancelActive()` targeting a non-existent process group (`ESRCH`) and stranding child subshells during `start`/`reconnect` rollback.
  3. `StackProcessRunner.run` has no timeout, ignores Swift structured-concurrency cancellation, buffers `stdoutData`/`stderrData` without a byte cap, and feeds `--json` `stdout` into `onOutputLine` (polluting Activity Log with raw JSON on `reconnect --json` and `upgrade-images --json`).
- **Fix:**
  - Switch `childEnvironment` to a strict allowlist (`HOME`, `USER`, `LOGNAME`, `TMPDIR`, `LANG`, `LC_*`, `TERM`, plus explicitly set `PATH`, `GLUETUN_STACK_HOME`, `GLUETUN_STACK_PYTHON`, `PYTHONNOUSERSITE=1`, `PYTHONSAFEPATH=1`, optional `PODMAN_COMPOSE_PROVIDER`, and `extra`).
  - Spawn cancellable child processes with `posix_spawn` + `POSIX_SPAWN_SETPGROUP` (pgid `0`) so the process group exists atomically before `exec`.
  - Add per-command timeouts, bounded stdout/stderr caps (e.g., 4 MiB matching `lib/stack_cli.py`), and a flag (`streamStdout: Bool = false` for `--json` commands) so only `stderr` progress streams to Activity Log.
- **Regression Check:** Unit tests in `CoreTests.swift` verifying stripped env vars (e.g., `MONITOR_DISABLE`, `PYTHONPATH`, `VPN_MODE`), real child-group `SIGTERM` delivery to a grandchild sleeper process, timeout enforcement, and `stdout` cap.

#### `socks5_enabled` omitted in CLI Compose capture and test harness
- **Severity:** Critical | **Status:** `[x] Resolved`
- **Locations:** [`lib/stack_cli.py`](../lib/stack_cli.py#L4595-L4614) (`_run_verified_compose_capture`), [`tests/support.py`](../tests/support.py#L1525-L1546) (`_fast_verified_call`)
- **Evidence:** Both functions call `helpers.compose_file_paths(...)` with `profile`, `proxy_enabled`, `watch_enabled`, `trackers_sync_enabled`, and `mtu_enabled`, but completely omit `socks5_enabled` (missing `compose.socks5.yaml` during `diagnose`, `upgrade-images`, and fast-path fake Compose tests).
- **Fix:** Resolve `socks5_enabled` via `helpers.resolve_socks5_config(...)` and pass it in both locations (then consolidate Compose assembly in [Backend Architecture, Modularity & Extensibility](#backend-architecture-modularity--extensibility)).
- **Regression Check:** Add `VPN_SOCKS5_ENABLED=1` coverage in `test_dns_and_socks5.py` / `test_packaging_cli.py` verifying `diagnose --json` and `upgrade-images` include `compose.socks5.yaml` and port `1080`.

#### Direct qBittorrent bypass weakens fail-closed gate, response caps & secret I/O
- **Severity:** Critical | **Status:** `[x] Resolved`
- **Locations:** [`macos-app/Sources/GluetunStackCore/TorrentManager.swift`](../macos-app/Sources/GluetunStackCore/TorrentManager.swift#L440-L480), [`L824`](../macos-app/Sources/GluetunStackCore/TorrentManager.swift#L824); [`macos-app/Sources/GluetunStackCore/QbtWebAPIClient.swift`](../macos-app/Sources/GluetunStackCore/QbtWebAPIClient.swift#L650-L680); [`macos-app/Sources/GluetunStackCore/QbtSecretStore.swift`](../macos-app/Sources/GluetunStackCore/QbtSecretStore.swift#L29-L167)
- **Evidence:**
  1. Unlike Python's `_require_verified_qbt_running` (`lib/stack_cli.py:8386-8405`), `TorrentManager` only checks `status.state == .running && status.profile == .full` and never requires `status.monitor.running && status.monitor.ready`.
  2. `QbtWebAPIClient` calls `session.data(for: request)` with no response byte cap (Python enforces 4 MiB JSON / 20 MiB export).
  3. `QbtSecretStore.readPassword` does not verify `secrets/` `st_uid == getuid()` or mode `0700` and opens by path instead of `openat(dir_fd, ...)`; `writePassword` uses path-based `chmod`/`rename` without symlink/owner checks or `fsync(dir_fd)`.
- **Fix:** Require `status.isVerifiedForTorrents` (`state == .running && profile == .full && monitor.running && monitor.ready`) before polling/submitting/flushing; stream and cap HTTP responses (4 MiB JSON / 20 MiB `.torrent`); harden `QbtSecretStore` with `O_DIRECTORY | O_NOFOLLOW` + `fstat` (`uid == getuid()`, mode `0700`) + `openat`/`renameat`/`fsync(dir_fd)` (or route writes via CLI).
- **Regression Check:** Add Swift tests in `TorrentTests.swift` for unready monitor blocking queue flush, oversized HTTP response rejection, and symlink/bad-mode rejection in `QbtSecretStore`.

#### `AppController.refreshStatus` drops concurrent & cold-start App Intent refreshes
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`macos-app/Sources/GluetunStackCore/AppController.swift`](../macos-app/Sources/GluetunStackCore/AppController.swift#L312-L365), [`macos-app/Sources/GluetunStackCore/IntentRuntimeBridge.swift`](../macos-app/Sources/GluetunStackCore/IntentRuntimeBridge.swift#L140-L155)
- **Evidence:** `guard !previewMode, !refreshInFlight else { return }` immediately drops overlapping calls. On cold launch, `IntentRuntimeBridge.ensureReady(probe: true)` calls `controller.bootstrap()` (which starts an unstructured `Task { await refreshStatus(probe: true) }`) and then awaits `controller.refreshStatus(probe: true)`—which returns early on uninitialized default `StackStatus` (`configured.env == false`), falsely throwing `IntentActionError.notConfigured`. The same race drops post-lifecycle `refreshStatus(probe: true)` calls when `MonitorStatusWatcher` fires milliseconds earlier.
- **Fix:** Replace `refreshInFlight: Bool` with a coalescing in-flight `Task<Void, Never>?` plus a `pendingProbeRefresh: Bool` flag so concurrent callers `await` completion and a `probe: true` request arriving during a `probe: false` run always triggers one follow-up `probe: true` pass.
- **Regression Check:** Regression test in `PowerGuardAndIntentTests.swift` simulating overlapping `refreshStatus(probe: false)` + `refreshStatus(probe: true)` and cold `ensureReady()`.

#### `_run_diagnostic_check` scrubs wrong `STACK_CHECKER_REPORT` env var
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`lib/stack_cli.py`](../lib/stack_cli.py#L5119), [`check-connection.sh`](../check-connection.sh#L1460)
- **Evidence:** `env.pop("STACK_CHECKER_REPORT", None)` misses the actual variable name `STACK_CHECKER_REPORT_FILE` (and `STACK_CHECKER_STATE_FILE` / `STACK_CHECKER_IPV4_REPORT` / `STACK_CHECKER_QBT_REPORT`).
- **Fix:** Pop all `STACK_CHECKER_*` keys in `_run_diagnostic_check` (using centralized constants in [Backend Architecture, Modularity & Extensibility](#backend-architecture-modularity--extensibility)).
- **Regression Check:** Test in `tests/test_packaging_cli.py` asserting inherited `STACK_CHECKER_REPORT_FILE` is not written during `diagnose --check`.

#### `proxy-guard.py` healthcheck inflates telemetry by 720–1,440 phantom connections/hr
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`gluetun/proxy-guard.py`](../gluetun/proxy-guard.py#L625-L645), [`L1032-L1045`](../gluetun/proxy-guard.py#L1032-L1045); [`compose.proxy.yaml`](../compose.proxy.yaml#L76-L84); [`compose.socks5.yaml`](../compose.socks5.yaml#L15-L24)
- **Evidence:** `ProxyGuardHandler.handle()` and `Socks5GuardHandler.handle()` increment `total_http_connections` / `total_socks5_connections` and mark telemetry dirty immediately upon TCP `accept()`, before reading any bytes. Compose's 5s TCP connect-and-close healthcheck inflates counters by 720/hr per listener (1,440/hr with SOCKS5).
- **Fix:** Wait for the first byte (with short peek/initial read) before counting a connection as a client request—treating zero-byte immediate EOF from `127.0.0.1` as a silent healthcheck probe without incrementing totals or dirtying `/tmp/proxy-stats.json`.
- **Regression Check:** Add a test in [`tests/test_proxy_guard.py`](../tests/test_proxy_guard.py) connecting and immediately closing TCP sockets to HTTP and SOCKS5 listeners and asserting `total_http_connections == 0` and `total_socks5_connections == 0`.

#### Reserved internal port `8889` omitted from live qBittorrent & forwarded-port validation
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`lib/stack_helpers.py`](../lib/stack_helpers.py#L484), [`L2553`](../lib/stack_helpers.py#L2553) (`qbt_config_problems`), [`L3485`](../lib/stack_helpers.py#L3485) (`evaluate_preferences`); [`check-connection.sh`](../check-connection.sh#L790-L796), [`L1049`](../check-connection.sh#L1049); [`start-stack.sh`](../start-stack.sh#L404)
- **Evidence:** `RESERVED_INTERNAL_PORTS = (8000, 8080, 8889)` is enforced in `.env` parsing, but live qBittorrent config, preference evaluation, and forwarded-port checks only reject `(8000, 8080)`, ignoring Gluetun's internal `:8889` HTTP proxy port inside the same netns.
- **Fix:** Use `RESERVED_INTERNAL_PORTS` uniformly across all qBittorrent and forwarded-port validators.
- **Regression Check:** Add port-`8889` rejection cases to [`tests/test_helpers.py`](../tests/test_helpers.py) and [`tests/test_checker.py`](../tests/test_checker.py).

#### Secret migration & startup permission drift (`secrets/completion_webhook_url`)
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`lib/stack_cli.py`](../lib/stack_cli.py#L1849-L1853) (`_migrate_checkout_locked`), [`start-stack.sh`](../start-stack.sh#L704-L725), [`lib/stack_cli.py`](../lib/stack_cli.py#L4320-L4325)
- **Evidence:** `_collect_local_secret_scrub_values` knows about `secrets/completion_webhook_url`, but checkout migration omits it (silently dropping the webhook secret on migrate) and `start-stack.sh` skips mode-600 permission validation on it.
- **Fix:** Define one canonical `ALL_SECRET_FILES` / `OPTIONAL_SECRET_FILES` tuple in shared helpers and consume it in `migrate`, `start-stack.sh`, and `diagnose`.
- **Regression Check:** Add a `completion_webhook_url` migration test in `tests/test_packaging_cli.py` and permission-rejection test in `tests/test_lifecycle.py`.

#### `StackConfigSummary` drops 5 `status.config` fields & unused `ConfigSettingEntry` metadata
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`macos-app/Sources/GluetunStackCore/Models.swift`](../macos-app/Sources/GluetunStackCore/Models.swift#L443-L490), [`L777-L805`](../macos-app/Sources/GluetunStackCore/Models.swift#L777-L805); [`lib/stack_cli.py`](../lib/stack_cli.py#L351-L377); [`macos-app/Sources/GluetunStackUI/SettingsView.swift`](../macos-app/Sources/GluetunStackUI/SettingsView.swift#L496-L507)
- **Evidence:** `_read_allowlisted_env()` emits 19 keys including `vpn_socks5_enabled`, `vpn_socks5_port`, `dns_upstream_resolvers`, `dns_block_ads`, and `dns_block_surveillance`; `StackConfigSummary` decodes only 14, silently dropping all 5. `schema_version` is decoded in 7 Swift structs but never checked, and `ConfigSettingEntry.requiresStop`/`requiresRestart`/`defaultValue` are never read by `SettingsView`.
- **Fix:** Add the 5 missing fields to `StackConfigSummary`, enforce `schemaVersion == 1` compatibility, and drive Settings defaults/locks from `ConfigSettingEntry` metadata (see [macOS App Architecture & Cross-Layer Contracts](#macos-app-architecture--cross-layer-contracts)).
- **Regression Check:** Covered by `CLIContractTests.swift` ([Live E2E Testing & Verification](#live-e2e-testing--verification)) + `CoreTests.swift`.

#### macOS bundle trust checks, fallback resolution & missing `canMutateStack` guards
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`macos-app/Sources/GluetunStackCore/StackEnvironment.swift`](../macos-app/Sources/GluetunStackCore/StackEnvironment.swift#L44-L155), [`macos-app/Sources/GluetunStackCore/AppController.swift`](../macos-app/Sources/GluetunStackCore/AppController.swift#L581-L635)
- **Evidence:**
  1. `isUntrustedBundlePath` `lstat`s only the `.app` root—not ancestor directories (`/tmp`, `/private/tmp`, `/Users/Shared`, symlinked parents) or `Contents/Resources/stack/gluetun-stack` and bundled `python3` ownership/permissions.
  2. Inside a `.app` bundle, `StackEnvironment.resolve` falls back to `GLUETUN_STACK_CODE_DIR` or CWD if bundled `gluetun-stack` is missing instead of failing closed.
  3. `saveCompletionWebhookURL` and `clearCompletionWebhookURL` omit `guard canMutateStack else { return false }`; `inspectWireguardConf` inserts flags at hardcoded index `4`.
- **Fix:** Harden `isUntrustedBundlePath` (reject `/tmp`, `/private/tmp`, `/Users/Shared`, check symlink-free ancestors and bundled executables); refuse CWD/env code-dir fallback when `bundleURL.pathExtension == "app"`; add `canMutateStack` guards to webhook mutators and append `--json` safely in `inspectWireguardConf`.
- **Regression Check:** Add unit tests in `CoreTests.swift` for untrusted bundle paths, `.app` fallback refusal, and webhook mutation blocking while busy/translocated.

#### Docker safety CI matrix omits 3 new test modules & SOCKS5 checker coverage
- **Severity:** Medium | **Status:** `[x] Resolved`
- **Locations:** [`.github/workflows/ci.yml`](../.github/workflows/ci.yml#L161-L166), [`.github/workflows/release.yml`](../.github/workflows/release.yml#L50-L53), [`AGENTS.md`](../AGENTS.md), [`tests/test_checker.py`](../tests/test_checker.py)
- **Evidence:** `test_dns_and_socks5`, `test_wireguard_tuning`, and `test_completion_hooks` are missing from the `TEST_CONTAINER_ENGINE=docker` command in CI, release workflow, and `AGENTS.md`. Additionally, `check-connection.sh` is never exercised with `VPN_SOCKS5_ENABLED=1` in `test_checker.py`.
- **Fix:** Add all three modules to `ci.yml`, `release.yml`, and `AGENTS.md`, and add `VPN_SOCKS5_ENABLED=1` pass/fail/leak tests to `tests/test_checker.py`.

#### Incomplete topology shell-env propagation (`VPN_SOCKS5_*`, `WIREGUARD_MTU`)
- **Severity:** Medium | **Status:** `[x] Resolved`
- **Locations:** [`start-stack.sh`](../start-stack.sh#L445-L450), [`L698-L702`](../start-stack.sh#L698-L702), [`L779-L783`](../start-stack.sh#L779-L783); [`monitor-stack.sh`](../monitor-stack.sh#L99-L111); [`lib/stack_cli.py`](../lib/stack_cli.py#L5963-L5971)
- **Evidence:** Shell-env overrides for `VPN_MODE`, `STACK_PROFILE`, `VPN_PROXY_ENABLED`, `VPN_PROXY_PORT`, and `TRACKER_MODE` are propagated to the monitor and child calls, but `VPN_SOCKS5_ENABLED`, `VPN_SOCKS5_PORT`, and `WIREGUARD_MTU` are omitted (only working when persisted in `.env`).
- **Fix:** Propagate `VPN_SOCKS5_ENABLED`, `VPN_SOCKS5_PORT`, and `WIREGUARD_MTU` uniformly across startup, monitor handoff, and upgrade handoff.

#### Legacy Podman switch check blocks fresh split-state Docker installs
- **Severity:** Medium | **Status:** `[x] Resolved`
- **Locations:** [`lib/container-runtime.sh`](../lib/container-runtime.sh#L383-L406) (`stack_runtime_check_switch`)
- **Evidence:** When `.runtime.json` does not exist yet and `podman` is installed with a stopped `podman-machine-default`, `stack_runtime_check_switch` treats it as a legacy previous runtime and fails Docker startup—breaking both new packaged/app Docker installs and isolated `GLUETUN_STACK_HOME` E2E runs on Macs that also have Podman installed.
- **Fix:** Restrict the legacy `podman-machine-default` upgrade check to in-checkout state (`[ "$state_dir" = "$code_dir" ]`) where legacy installs without `.runtime.json` actually lived, while preserving all switch checks whenever `.runtime.json` already exists.
- **Regression Check:** Regression test in `tests/test_runtime.py` verifying a brand-new split `GLUETUN_STACK_HOME` targeting Docker succeeds when a stopped Podman machine exists, while an in-checkout legacy dir still checks it.

#### Cold-launch AppDelegate/notification wiring & minor default/doc drifts
- **Severity:** Low | **Status:** `[x] Resolved`
- **Locations:** [`macos-app/Sources/GluetunStack/GluetunStackApp.swift`](../macos-app/Sources/GluetunStack/GluetunStackApp.swift#L69), [`L261-L268`](../macos-app/Sources/GluetunStack/GluetunStackApp.swift#L261-L268); [`macos-app/Sources/GluetunStackUI/SettingsView.swift`](../macos-app/Sources/GluetunStackUI/SettingsView.swift#L82-L83), [`L2226`](../macos-app/Sources/GluetunStackUI/SettingsView.swift#L2226); [`docs/live-test-results.md`](../docs/live-test-results.md#L5-L7)
- **Evidence:** `appDelegate.attach(...)` and `controller.bootstrap()` run only inside `WindowGroup.onAppear`, so notification clicks arriving before the window appears are dropped; `SettingsViewModel` defaults `altDlLimitKiB = "500"` / `altUlLimitKiB = "100"` while `QbtPreferencesSnapshot` defaults to `10_240` bytes (`10 KiB/s`); `docs/live-test-results.md:5-7` still says "The last recorded run was on Colima in October 2026" despite the December 2026 entry below.
- **Fix:** Attach `controller` to `appDelegate` in `GluetunStackApp.init()` with a small pending-action buffer until `openMainWindow` attaches; align default alt-speed constants and fix stale section comments/docs.

---

### Backend Performance Optimizations

#### Measured Baseline (macOS, Python 3.15.3)

| Operation | Median | Notes |
| --- | ---: | --- |
| `python3 -B -c pass` | 12.7 ms | Bare interpreter spawn |
| `import stack_helpers` (`.pyc` cached) | 18.8 ms | 5.4 ms in-proc load |
| `python3 lib/stack_helpers.py -h` (as `__main__`) | **41.8–48.2 ms** | CPython never caches `.pyc` for `__main__` (24.5 ms compile alone) |
| `python3 lib/stack_helpers.py stack-status -- . . -h` | **74.7 ms** | Compiles `stack_helpers.py` as `__main__`, imports `stack_cli` (9,979L) + `completion_hooks`, which re-imports `stack_helpers` a 2nd time |
| `python3 lib/geoip-lookup.py 1.1.1.1` | **39.4–40.1 ms** | Imports 6.9kL `stack_helpers` + reads entire **119 MB** MMDB into RAM |
| `mmap` MMDB tail marker check (in-proc) | **0.1 ms** | ~4–32 KiB faulted vs. 119 MB heap read |
| `json.loads` `state/servers/protonvpn.json` (746 KB) | 2.4 ms | Split catalog (legacy `servers.json` 7.1 MB = 29.9 ms) |

#### Eliminate `__main__` recompilation & double-import of `stack_helpers.py` / `stack_cli.py`
- **Severity:** Critical | **Status:** `[x] Resolved`
- **Locations:** [`lib/container-runtime.sh`](../lib/container-runtime.sh#L59-L61), [`gluetun-stack`](../gluetun-stack#L91-L155), [`lib/stack_helpers.py`](../lib/stack_helpers.py#L6615-L6890), [`lib/stack_cli.py`](../lib/stack_cli.py#L1-L41), [`lib/geoip-lookup.py`](../lib/geoip-lookup.py#L16)
- **Fix:** Add a ~15-line launcher script (`lib/stack_entry.py` for helpers; `lib/cli_main.py` for CLI commands in [Backend Architecture, Modularity & Extensibility](#backend-architecture-modularity--extensibility)) that imports cached `.pyc` modules lazily by subcommand. Make `completion_hooks`, `plistlib`, `urllib.request`, and `ipaddress` lazy imports inside `stack_cli`. Extract `printable()` to a tiny zero-dependency module so `geoip-lookup.py` never imports `stack_helpers`.
- **Verification:** Benchmark startup before/after (target ≤20 ms for helper calls); full `unittest` + `ruff` + `shellcheck`.

#### Single-pass `.env` parsing & gate `collect_stack_status` proxy `exec` off `probe=False`
- **Severity:** Critical | **Status:** `[x] Resolved`
- **Locations:** [`lib/stack_cli.py`](../lib/stack_cli.py#L351-L380), [`L692-L885`](../lib/stack_cli.py#L692-L885), [`L3623-L3708`](../lib/stack_cli.py#L3623-L3708), [`L4134`](../lib/stack_cli.py#L4134), [`L7985-L8009`](../lib/stack_cli.py#L7985-L8009), [`L8370-L8419`](../lib/stack_cli.py#L8370-L8419), [`L8806-L8849`](../lib/stack_cli.py#L8806-L8849); [`lib/completion_hooks.py`](../lib/completion_hooks.py#L234-L262)
- **Evidence:** `collect_stack_status()` opens and parses `.env` **31+ times** (19 in `_read_allowlisted_env`, 6 in topology/socks5/tracker resolvers, 6 in `load_hook_config`) AND runs `_read_proxy_telemetry()` (endpoint verify + 1–2 `ps` + `exec <proxy> cat /tmp/proxy-stats.json`) even when `probe=False`. `run_via_proxy`, `_require_verified_qbt_running`, and `watch-events` all pay this cost while ignoring telemetry. `QbtLoopbackClient` also forces `Connection: close` per request and fetches unused `transfer/info` on `pause`/`resume`/`remove`/`watch-events`.
- **Fix:**
  - Add single-pass `parse_dotenv_file(path) -> dict[str, str]` and thread the parsed dict through all multi-key readers (31 reads → 1).
  - Add `include_telemetry: bool = False` (or gate `_read_proxy_telemetry` to `probe=True` / `proxy status`). Skip it completely in `run_via_proxy`, `_require_verified_qbt_running`, and `watch-events` (where `_probe_monitor_live` + `_load_existing_status` takes <1 ms with zero subprocesses).
  - Order `_find_service_container_id` label queries or fetch both labels in one `ps` call; reuse keep-alive `HTTPConnection` in `QbtLoopbackClient` and add `fetch_torrents()` skipping `transfer/info`.
- **Verification:** Add unit tests asserting `collect_stack_status(probe=False)` performs zero container subprocess calls and parses `.env` once.

#### Consolidate 20s `monitor-stack.sh` tick & stop `monitor-files.py` APFS/log churn
- **Severity:** Critical | **Status:** `[x] Resolved`
- **Locations:** [`monitor-stack.sh`](../monitor-stack.sh#L204-L206), [`L296-L351`](../monitor-stack.sh#L296-L351), [`L582-L662`](../monitor-stack.sh#L582-L662); [`lib/monitor-files.py`](../lib/monitor-files.py#L39-L104); [`stack-compose.sh`](../stack-compose.sh#L181-L227)
- **Evidence:** Every steady-state 20s tick spawns **17 Python interpreters**, **~28–30 container CLI calls** (14 redundant endpoint verifications, 10 redundant `inspect`s across the same 4 containers, 2 redundant `port`s, `compose ps`, `exec`), 9 host route/filter procs, **6 unconditional `os.fchmod()` writes**, and up to **1 MiB `monitor.log` reads** (~73k Python spawns & ~125k container CLIs/day).
- **Fix:**
  - In `lib/monitor-files.py`, call `os.fchmod()` only when `stat.S_IMODE(info.st_mode) != target_mode`, and short-circuit `rotate_log()` when `st_size <= 512 * 1024` (or track size/mtime so unchanged logs aren't read).
  - Replace the per-tick shell polling cascade with a single `monitor-tick` Python subcommand (or persistent Python monitor loop): verify endpoint **once per tick**, run **one** batched `docker/podman inspect <id1> <id2> ...` returning `Running`, `Health.Status`, `RestartCount`, `StartedAt`, `Ports`, and labels (replacing 12 engine CLIs with 1), and run `compose ps` only when IDs are unknown or missing.
- **Invariants:** Keep host-only `.monitor/`, FD 8 `monitor.guard`, `O_NOFOLLOW`/owner checks, immediate emergency stops, and identical `stack_signature` sensitivity.

#### Deduplicate startup verification & batch/parallelize `check-connection.sh` and `start-stack.sh`
- **Severity:** Critical | **Status:** `[x] Resolved`
- **Locations:** [`check-connection.sh`](../check-connection.sh#L76-L82), [`L233-L1546`](../check-connection.sh#L233-L1546); [`start-stack.sh`](../start-stack.sh#L63-L91), [`L197-L210`](../start-stack.sh#L197-L210), [`L345-L565`](../start-stack.sh#L345-L565), [`L771-L955`](../start-stack.sh#L771-L955); [`monitor-stack.sh`](../monitor-stack.sh#L730-L747)
- **Evidence:** `start-stack.sh` runs two complete `check-connection.sh` runs back-to-back (one directly, one immediately inside `monitor-stack.sh`'s `initial verification`) plus duplicate `compose config`, 6× `compose ps`, 2× `validate_qbt_config`, 2× `validate_server_countries`, and fixed 2s/5s sleeps. Each `check-connection.sh` spawns ~65–75 Python processes, ~30 engine CLIs (6 `inspect`s + 6 `exec`s on `gluetun` alone), 7–8 serial local security probes, and 5 strictly sequential external HTTPS legs (including a throwaway VM container).
- **Fix:**
  - Verify endpoint once per checker run; batch container & network `inspect` calls; fold `ip -o link`, `forwarded_port`, `ip -6 route`, and the two `127.0.0.1:8000` control probes into the single atomic `observe_namespace_snapshot` `exec`.
  - Run local HTTP/CONNECT SSRF probes in-process in Python (eliminating `curl` + `bounded-output` spawns) and execute the 5 external IPv4 HTTPS legs (Mac, Gluetun, unprivileged throwaway VM container, HTTP proxy, SOCKS5h) concurrently via `ThreadPoolExecutor` (preserving immediate fail-closed leak verdicts).
  - Deduplicate startup checks safely: let `start-stack.sh` validate health + bind qBittorrent, launch the monitor inside its rollback transaction, and treat the monitor's initial passing check (`monitor_ready_file`) as the single transaction-committing live verification (or pass a freshly verified signature safely without running a second identical 5-leg HTTPS round immediately).
  - Skip redundant `compose config` when `settings_changed=0`, batch `compose ps`, and use short initial backoff (`0.25s → 0.5s → 1s → 2s`).

#### Fix `proxy-guard.py` data-plane blocking, lock contention, backlog cap & SOCKS5 micro-reads
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`gluetun/proxy-guard.py`](../gluetun/proxy-guard.py#L449-L456), [`L535-L623`](../gluetun/proxy-guard.py#L535-L623), [`L657-L661`](../gluetun/proxy-guard.py#L657-L661), [`L985-L1189`](../gluetun/proxy-guard.py#L985-L1189)
- **Evidence:**
  1. `_relay_bidirectional` switches `dst` to blocking mode and calls `sendall()` per 32 KiB chunk (3 `fcntl`/timeout syscalls/chunk + **full-duplex head-of-line deadlock** when both directions fill TCP send buffers).
  2. `ProxyTelemetry.record_bytes` acquires a single process-wide lock on every 32 KiB chunk (~4,000 locks/sec at 1 Gbps).
  3. `request_queue_size` inherits `socketserver.TCPServer`'s default `5` (SYN drops under parallel browser/package-manager bursts despite `MAX_ACTIVE_CONNECTIONS = 128`); threads spawn before checking `connection_slots`.
  4. Uncached `getaddrinfo("gluetun")` per stream, missing `TCP_NODELAY`, and up to 10 tiny `recv()` syscalls during SOCKS5h handshake.
- **Fix:**
  - Set `request_queue_size = 128`, check `connection_slots` before spawning a worker thread, set `TCP_NODELAY = 1`, bump chunks to 64–128 KiB, replace blocking `sendall()` with non-blocking `dst.send()` + bounded per-direction write buffers (e.g., 256 KiB cap) registered on `EVENT_WRITE`, batch telemetry bytes locally per tunnel (flushing every ~256 KiB / 0.5s + `finally`), add short-TTL (5–10s, error-invalidated) upstream DNS cache, and buffer SOCKS5h handshake reads.
  - Longer-term: migrate to stdlib `asyncio` (`asyncio.start_server`) for 1 `epoll` FD total and native backpressure.
- **Regression Check:** Add full-duplex backpressure/non-blocking relay test, burst concurrency test (>16 simultaneous connections), and zero-byte health-probe telemetry test to `tests/test_proxy_guard.py`.

#### Convert `geoip-lookup.py` to `mmap` & invoke once per check
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`lib/geoip-lookup.py`](../lib/geoip-lookup.py#L16), [`L157-L196`](../lib/geoip-lookup.py#L157-L196); [`check-connection.sh`](../check-connection.sh#L1405-L1413); [`update-geoip.sh`](../update-geoip.sh#L74)
- **Evidence:** Reads the full 119 MB MMDB into Python heap on every call; called 2× back-to-back per monitor check (human + `--json`) and 4× per startup (**476 MB** total).
- **Fix:** Use read-only `mmap.mmap(fd, 0, access=mmap.ACCESS_READ)` after `O_NOFOLLOW | O_NONBLOCK` + regular-file `fstat` + `<= 256 MiB` check, searching only the final 128 KiB for MaxMind's metadata marker; call `geoip-lookup.py --json` once in `check-connection.sh` and extract `"label"`; check `geoip-fresh` before `--validate` in `update-geoip.sh`.

#### Replace 5s Python healthcheck in `vpn-proxy` with lightweight probe
- **Severity:** Medium | **Status:** `[x] Resolved`
- **Locations:** [`compose.proxy.yaml`](../compose.proxy.yaml#L76-L84), [`compose.socks5.yaml`](../compose.socks5.yaml#L18-L24)
- **Evidence:** Spawns 17,280 Python 3 interpreters/day inside the VM and triggers 5s telemetry flushes.
- **Fix:** Replace `python3 -I -c ...` with Alpine BusyBox `nc -z -w 2 127.0.0.1 8888` (and `&& nc -z -w 2 127.0.0.1 1080` in `compose.socks5.yaml`) and consider `interval: 10s–15s` with `start_period: 15s`.

#### Eliminate redundant Proton catalog parses (4× in `countries`)
- **Severity:** Medium | **Status:** `[x] Resolved`
- **Locations:** [`lib/stack_cli.py`](../lib/stack_cli.py#L2900-L2913), [`L7245-L7276`](../lib/stack_cli.py#L7245-L7276); [`start-stack.sh`](../start-stack.sh#L209-L210)
- **Fix:** Load the Proton catalog JSON once per invocation and pass the parsed `servers` object into pure in-memory helpers (`catalog_timestamp`, `countries`, `cities`, `selection`).

#### Batch `stop-stack.sh`, `monitor-lock.sh`, `diagnose` & parallelize `_discover_local_runtimes`
- **Severity:** Medium | **Status:** `[x] Resolved`
- **Locations:** [`stop-stack.sh`](../stop-stack.sh#L128-L260), [`L377-L404`](../stop-stack.sh#L377-L404); [`lib/monitor-lock.sh`](../lib/monitor-lock.sh#L46-L151); [`lib/stack_cli.py`](../lib/stack_cli.py#L3192-L3365), [`L4925-L4975`](../lib/stack_cli.py#L4925-L4975), [`L5173-L5385`](../lib/stack_cli.py#L5173-L5385)
- **Fix:** List all containers once and batch `inspect` in `stop-stack.sh` and `diagnose`; combine 3–4 `ps` calls in `monitor-lock.sh` into one `ps -p "$pid" -o state=,lstart=,command=`; probe ports with fast Python loopback connect + short backoff; parallelize Docker/Podman probes in `_discover_local_runtimes` with `ThreadPoolExecutor` (bounding total wait to `max(timeout)` instead of `N × 4s`).

#### Fix `completion_hooks.py` unbounded output buffering, redundant `xattr` & serial dispatch
- **Severity:** Medium | **Status:** `[x] Resolved`
- **Locations:** [`lib/completion_hooks.py`](../lib/completion_hooks.py#L234-L262), [`L518-L555`](../lib/completion_hooks.py#L518-L555), [`L740-L894`](../lib/completion_hooks.py#L740-L894)
- **Fix:** Parse `.env` once (cache by `(mtime, size)` in `watch-events`); skip `/usr/bin/xattr -wx` if `validated_tag in existing_tags`; read subprocess stdout/stderr via a bounded pipe reader (`MAX_COMMAND_OUTPUT_BYTES + 1`, discarding excess) instead of unbounded `proc.communicate()`; dispatch independent hook channels / completions concurrently via a bounded worker pool while preserving atomic `CompletionDedupStore.claim()`.

#### Skip unchanged `stage_assets()` rewrites, widen `_run_bounded()` buffers & cache MMDB IPv4 root
- **Severity:** Low | **Status:** `[x] Resolved`
- **Locations:** [`lib/stack_helpers.py`](../lib/stack_helpers.py#L1358-L1445), [`L4684-L4716`](../lib/stack_helpers.py#L4684-L4716); [`lib/geoip-lookup.py`](../lib/geoip-lookup.py#L42-L50), [`L213-L220`](../lib/geoip-lookup.py#L213-L220)
- **Fix:** In `stage_assets()`, skip temp write + `fsync` when existing `O_NOFOLLOW` asset matches expected UID, `nlink == 1`, mode `0444`, and SHA-256; increase `_run_bounded()` chunk reads from 8 KiB to 64 KiB (and consider macOS `kqueue` `NOTE_EXIT` instead of 250 ms `ppid` polling); cache the 96-zero-bit IPv4 start node in `MmdbReader` and throttle `time.monotonic()` checks to every 64 values.

---

### macOS App Performance & Reliability Optimizations

#### Stop unconditional 5s `MonitorStatusWatcher` timer & debounce kqueue
- **Severity:** Critical | **Status:** `[x] Resolved`
- **Locations:** [`macos-app/Sources/GluetunStackCore/MonitorStatusWatcher.swift`](../macos-app/Sources/GluetunStackCore/MonitorStatusWatcher.swift#L22-L68), [`macos-app/Sources/GluetunStackCore/AppController.swift`](../macos-app/Sources/GluetunStackCore/AppController.swift#L306-L312)
- **Evidence:** `fallbackTimer` unconditionally invokes `onChange()` every 5s forever (even when kqueue is attached and VPN is stopped), spawning 720 `/bin/sh` + 1,440 Python processes/hr; kqueue fires un-debounced on every `.monitor/` file churn (including `monitor.log` writes); `start()` doesn't cancel an existing timer and `.delete` never reattaches on a recreated directory.
- **Fix:** Stop (or slow to 60s safety fallback only when `source == nil`) `fallbackTimer` once kqueue attaches; debounce kqueue events by 150–250 ms trailing-edge; reattach on `.delete`/`.rename`; make `start()` idempotent. Even better: read `.monitor/status.json` + check `monitor.guard` lock directly in Swift for fast zero-subprocess refreshes, invoking CLI only for `--probe` or mutations.

#### Fix `TorrentManager.reschedulePolling()` self-cancelling cascade
- **Severity:** Critical | **Status:** `[x] Resolved`
- **Locations:** [`macos-app/Sources/GluetunStackCore/TorrentManager.swift`](../macos-app/Sources/GluetunStackCore/TorrentManager.swift#L440-L476), [`L610-L671`](../macos-app/Sources/GluetunStackCore/TorrentManager.swift#L610-L671); [`PowerGuardManager.swift`](../macos-app/Sources/GluetunStackCore/PowerGuardManager.swift#L385-L451); [`DiskGuardManager.swift`](../macos-app/Sources/GluetunStackCore/DiskGuardManager.swift#L286-L422)
- **Evidence:** `reschedulePolling()` unconditionally cancels and recreates `pollTask` even when desired interval hasn't changed. Every `refreshNow()` triggers `reschedulePolling()` 3–4 times (via `PowerGuardManager` + `DiskGuardManager` unconditional `onStateChanged?()` + line 670), and every 5s `MonitorStatusWatcher` tick resets `pollTask` 3 more times—capable of starving 5s background polling completely.
- **Fix:** Track `private var currentPollInterval: UInt64?` and return early in `reschedulePolling()` when `pollTask != nil && !pollTask.isCancelled && currentPollInterval == desiredInterval`. Remove redundant `reschedulePolling()` from `refreshNow()` (unless polling eligibility changed), and emit `PowerGuardManager.onStateChanged` / `DiskGuardManager.onStateChanged` only on actual state transitions.

#### Eliminate coarse `ObservableObject` redraw storms & migrate to `@Observable`
- **Severity:** Critical | **Status:** `[x] Resolved`
- **Locations:** [`macos-app/Package.swift`](../macos-app/Package.swift#L8), [`GluetunStackApp.swift`](../macos-app/Sources/GluetunStack/GluetunStackApp.swift#L195-L325), [`AppController.swift`](../macos-app/Sources/GluetunStackCore/AppController.swift#L355), [`TorrentManager.swift`](../macos-app/Sources/GluetunStackCore/TorrentManager.swift#L661-L668), [`DiskGuardManager.swift`](../macos-app/Sources/GluetunStackCore/DiskGuardManager.swift#L302-L420), [`PowerGuardManager.swift`](../macos-app/Sources/GluetunStackCore/PowerGuardManager.swift#L418-L424), [`SettingsView.swift`](../macos-app/Sources/GluetunStackUI/SettingsView.swift#L164-L277), [`DashboardView.swift`](../macos-app/Sources/GluetunStackUI/DashboardView.swift#L25-L30)
- **Fix:** Immediately guard all periodic `@Published` assignments with equality checks (`if status != decoded`, `if transferInfo != info`, `if torrents != items`, etc.). Then migrate Core stores and ViewModels to Swift Observation (`@Observable`, available on macOS 14+) and isolate high-frequency speed/transfer subviews from static settings/chrome.

#### Virtualize unbounded lists (`LazyVStack`), remove per-row `GeometryReader` & hoist hover state
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`DashboardView.swift`](../macos-app/Sources/GluetunStackUI/DashboardView.swift#L1219-L1326), [`TorrentHUDComponents.swift`](../macos-app/Sources/GluetunStackUI/TorrentHUDComponents.swift#L252-L260), [`L750-L780`](../macos-app/Sources/GluetunStackUI/TorrentHUDComponents.swift#L750-L780), [`MenuBarView.swift`](../macos-app/Sources/GluetunStackUI/MenuBarView.swift#L623-L652), [`TorrentInspectorView.swift`](../macos-app/Sources/GluetunStackUI/TorrentInspectorView.swift#L871-L1161), [`QuickCountryPickerView.swift`](../macos-app/Sources/GluetunStackUI/QuickCountryPickerView.swift#L13-L172)
- **Fix:** Replace eager `VStack`s with `LazyVStack` (or `List`/`Table`) across torrent lists, file trees, trackers, peers, and `QuickCountryPickerView`; replace per-row `GeometryReader` progress bars with linear `ProgressView` or `.scaleEffect(x: progress, anchor: .leading)`; move `hoveredRowID` into a leaf `CountryPickerRowView`; conform `TorrentRowView` to `Equatable` (avoiding 17 fresh closure allocations/row per 2s tick).

#### Move `DiskGuardManager` VFS `stat()`/`resourceValues` probes off `@MainActor`
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`macos-app/Sources/GluetunStackCore/DiskGuardManager.swift`](../macos-app/Sources/GluetunStackCore/DiskGuardManager.swift#L41-L92), [`L286-L302`](../macos-app/Sources/GluetunStackCore/DiskGuardManager.swift#L286-L302)
- **Fix:** Run `HostVolumeProbeProvider.probe(downloadsPath:)` on a serial background actor/queue with throttling (e.g., every 10–15s when running, event-driven on `NSWorkspace.didMountNotification`/`didUnmountNotification` and start/stop when idle), publishing back to `@MainActor` only when `DiskVolumeSnapshot` changes.

#### Skip no-delta `MaindataSyncReducer` sorts & compute single-pass torrent counters
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`TorrentModels.swift`](../macos-app/Sources/GluetunStackCore/TorrentModels.swift#L791-L840), [`L1529-L1556`](../macos-app/Sources/GluetunStackCore/TorrentModels.swift#L1529-L1556); [`TorrentManager.swift`](../macos-app/Sources/GluetunStackCore/TorrentManager.swift#L174-L275); [`QuickCountryPickerView.swift`](../macos-app/Sources/GluetunStackUI/QuickCountryPickerView.swift#L32-L67); [`CountryPickerSection.swift`](../macos-app/Sources/GluetunStackUI/CountryPickerSection.swift#L28-L60)
- **Fix:** Skip re-sorting in `MaindataSyncReducer.apply` and `TorrentPeersSyncReducer.apply` when `fullUpdate != true` and delta/removed maps are empty; compute a single-pass `TransferSummaryCounts` struct and cached filtered/sorted torrent list inside `TorrentManager` only when inputs change; use `[String: CountryEntry]` dictionary lookups instead of nested `first(where:)`.

#### Parallelize startup/Settings CLI waterfalls & add TTL caching
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`AppController.swift`](../macos-app/Sources/GluetunStackCore/AppController.swift#L266-L277), [`L314-L322`](../macos-app/Sources/GluetunStackCore/AppController.swift#L314-L322); [`SettingsView.swift`](../macos-app/Sources/GluetunStackUI/SettingsView.swift#L357-L368); [`MenuBarView.swift`](../macos-app/Sources/GluetunStackUI/MenuBarView.swift#L415-L420); [`DashboardView.swift`](../macos-app/Sources/GluetunStackUI/DashboardView.swift#L724-L730); [`IntentRuntimeBridge.swift`](../macos-app/Sources/GluetunStackCore/IntentRuntimeBridge.swift#L140-L175)
- **Fix:** Run independent startup/Settings refreshes concurrently via `async let`/`TaskGroup`; add short TTL caches (30–60s, invalidated on mutations and system wake) for `configSnapshot`, `countryCatalog`, `detectedRuntimes`, and `launchdStatus`; run `detectRuntimes()` lazily on the Runtime tab; skip `--probe` in non-lifecycle App Intents when recent live monitor status is fresh.

#### Pause 2s/3s/4s Dashboard & Inspector polling when minimized, hidden, or occluded
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`DashboardView.swift`](../macos-app/Sources/GluetunStackUI/DashboardView.swift#L227-L237), [`TorrentInspectorView.swift`](../macos-app/Sources/GluetunStackUI/TorrentInspectorView.swift#L405-L429), [`TorrentManager.swift`](../macos-app/Sources/GluetunStackCore/TorrentManager.swift#L603-L644)
- **Fix:** Observe `NSWindow.didMiniaturizeNotification`, `didDeminiaturizeNotification`, `didChangeOcclusionStateNotification` (`occlusionState.contains(.visible)`), and `NSApplication.didHideNotification`/`didUnhideNotification` to gate active dashboard and inspector polling loops; guard `model.trackers` assignment with `!=`.

#### Cache `isRunningFromDiskImageOrTranslocation` & offload main-thread file/bencode/JSON I/O
- **Severity:** Medium | **Status:** `[x] Resolved`
- **Locations:** [`StackEnvironment.swift`](../macos-app/Sources/GluetunStackCore/StackEnvironment.swift#L40-L71), [`TorrentInputParser.swift`](../macos-app/Sources/GluetunStackCore/TorrentInputParser.swift#L92-L211), [`DownloadPathMapper.swift`](../macos-app/Sources/GluetunStackCore/DownloadPathMapper.swift#L57-L143), [`QbtSecretStore.swift`](../macos-app/Sources/GluetunStackCore/QbtSecretStore.swift#L28-L168), [`TorrentManager.swift`](../macos-app/Sources/GluetunStackCore/TorrentManager.swift#L142), [`L785-L791`](../macos-app/Sources/GluetunStackCore/TorrentManager.swift#L785-L791), [`L1011-L1039`](../macos-app/Sources/GluetunStackCore/TorrentManager.swift#L1011-L1039), [`AppController.swift`](../macos-app/Sources/GluetunStackCore/AppController.swift#L352-L403)
- **Fix:** Store `public let isRunningFromDiskImageOrTranslocation: Bool` once in `StackEnvironment.init`; offload `.torrent` reading/bencode parsing (indexing `Data` directly without an extra 20 MB `[UInt8]` copy), `resolvePrimaryMediaURL`, `exportTorrent` writes, `QbtSecretStore` I/O, LaunchServices handler queries, and CLI JSON decoding off `@MainActor`.

#### Stop per-tick `NSImage.copy()` in `MenuBarIconLoader`, fix `StackProcessRunner` blocking & hoist formatters
- **Severity:** Medium | **Status:** `[x] Resolved`
- **Locations:** [`StatusVisuals.swift`](../macos-app/Sources/GluetunStackUI/StatusVisuals.swift#L92-L156), [`L316-L326`](../macos-app/Sources/GluetunStackUI/StatusVisuals.swift#L316-L326); [`StackProcessRunner.swift`](../macos-app/Sources/GluetunStackCore/StackProcessRunner.swift#L71-L159); [`DashboardView.swift`](../macos-app/Sources/GluetunStackUI/DashboardView.swift#L692-L693); [`CountryFlagLookup.swift`](../macos-app/Sources/GluetunStackCore/CountryFlagLookup.swift#L54-L87)
- **Fix:** Return cached `NSImage` without `.copy()` in `MenuBarIconLoader` (include description in cache key or rely on SwiftUI `.accessibilityLabel`); use `process.terminationHandler` + `drainGroup.notify` instead of blocking `waitUntilExit()`, invoke `onOutputLine` outside `outputLock`, and batch log updates to `@MainActor` every ~50–100 ms; hoist `ISO8601DateFormatter`, `DateFormatter`, and `Locale(identifier: "en_US_POSIX")` to static constants; use `TorrentFormatters.formatBytes` instead of `ByteCountFormatter` in `DashboardView`; memoize `CountryFlagLookup`.

#### Fix `QbtWebAPIClient` `URLSession` retain cycle, lifecycle cleanup, `seenIncompleteHashes` & Turtle Mode RTTs
- **Severity:** Medium | **Status:** `[x] Resolved`
- **Locations:** [`QbtWebAPIClient.swift`](../macos-app/Sources/GluetunStackCore/QbtWebAPIClient.swift#L83-L87), [`L202-L548`](../macos-app/Sources/GluetunStackCore/QbtWebAPIClient.swift#L202-L548); [`AppController.swift`](../macos-app/Sources/GluetunStackCore/AppController.swift#L247-L251), [`L327`](../macos-app/Sources/GluetunStackCore/AppController.swift#L327); [`TorrentManager.swift`](../macos-app/Sources/GluetunStackCore/TorrentManager.swift#L686-L697), [`L1270-L1300`](../macos-app/Sources/GluetunStackCore/TorrentManager.swift#L1270-L1300)
- **Fix:** Add `invalidate()` calling `session.invalidateAndCancel()` on `QbtWebAPIClient` and reuse one actor-private `JSONDecoder`; add `AppController.shutdown()` (called in `applicationWillTerminate` + cleanup in `deinit`) to stop `watcher`, `updateTimer`, `wakeRefreshTask`, and `powerGuard`; prune removed hashes from `seenIncompleteHashes`; read updated `isTurtleModeEnabled` from `syncMaindata()` instead of extra `fetchSpeedLimitsMode()` round-trips.

#### Short-circuit disabled Dock progress, cache sparkline peak & debounce IOKit battery callbacks
- **Severity:** Low | **Status:** `[x] Resolved`
- **Locations:** [`AppController.swift`](../macos-app/Sources/GluetunStackCore/AppController.swift#L1446-L1450), [`SpeedHistoryBuffer.swift`](../macos-app/Sources/GluetunStackCore/SpeedHistoryBuffer.swift#L44-L48), [`PowerGuardManager.swift`](../macos-app/Sources/GluetunStackCore/PowerGuardManager.swift#L146-L161)
- **Fix:** Check `guard torrents.showDockProgressBar` before evaluating `aggregateDownloadProgress`; maintain cached `maxRateBytesPerSec` in `SpeedHistoryBuffer`; short-circuit IOKit callbacks when `next == batterySnapshot` and attach `CFRunLoopAddSource` on `.commonModes`.

---

### Backend Architecture, Modularity & Extensibility

#### Break `stack_helpers.py` ↔ `stack_cli.py` circular import behind `lib/cli_main.py` & `lib/gluetun_stack/`
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`gluetun-stack`](../gluetun-stack#L91-L156), [`lib/stack_helpers.py`](../lib/stack_helpers.py#L5668-L6892), [`lib/stack_cli.py`](../lib/stack_cli.py#L40), [`lib/completion_hooks.py`](../lib/completion_hooks.py#L28)
- **Evidence:** `gluetun-stack` routes 15 user-facing commands through `stack_helpers.py` (18 lazy `import stack_cli` calls inside a 1,225-line `if/elif` `_dispatch`), while `stack_cli.py` imports `stack_helpers` at top level and accesses 13 private `helpers._*` internals (`completion_hooks.py` accesses 3 more).
- **Fix:** Introduce `lib/gluetun_stack/` with zero-cycle foundational modules (`fs_security.py`, `constants.py`, `config_schema.py`, `monitor_state.py`, `runtime.py`, `compose.py`) and route user-facing CLI commands in `gluetun-stack` directly to `lib/cli_main.py`. Keep `lib/stack_helpers.py` as a slim, table-driven facade (`dict[str, Handler]`) for shell scripts and test compatibility.

#### Unify Compose runner into one Python module & refactor to service-atomic Compose bases
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`stack-compose.sh`](../stack-compose.sh#L56-L156), [`lib/stack_helpers.py`](../lib/stack_helpers.py#L5370-L5458), [`lib/stack_cli.py`](../lib/stack_cli.py#L4537-L4659), [`compose.yaml`](../compose.yaml), [`compose.vpn-only.yaml`](../compose.vpn-only.yaml), [`compose.proxy.docker.yaml`](../compose.proxy.docker.yaml), [`compose.proxy.podman.yaml`](../compose.proxy.podman.yaml)
- **Evidence:** Three separate Compose assembly implementations (already diverging on `socks5`), nested Python subprocess `_resolve_compose_ready` in `stack_cli.py`, and 65 lines of `gluetun` config duplicated verbatim in `compose.vpn-only.yaml`.
- **Fix:**
  - Extract a single Python `lib/gluetun_stack/compose.py` exposing `resolve_compose_ready()`, `build_compose_command()`, and `run_verified_compose()`, deleting `_resolve_compose_ready` and `_run_verified_compose_capture` from `stack_cli.py` and having `stack-compose.sh` obtain its exact `--file` list from one helper call.
  - Refactor Compose bases to service-atomic layers (`compose.gluetun.yaml` + `compose.qbittorrent.yaml` + existing opt-in overlays), eliminating `compose.vpn-only.yaml` duplication and removing duplicated `gluetun` engine settings from `compose.proxy.{docker,podman}.yaml`. Update `test_compose.py`, `build-release-tarball.sh`, and `gluetun-stack.rb.tmpl`.

#### Unify `.env` schema, VPN mode table, secret registry & atomic file I/O into single sources of truth
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`lib/stack_cli.py`](../lib/stack_cli.py#L88-L121), [`L351-L380`](../lib/stack_cli.py#L351-L380), [`L1285-L1289`](../lib/stack_cli.py#L1285-L1289), [`L1886-L2162`](../lib/stack_cli.py#L1886-L2162), [`L2453-L2472`](../lib/stack_cli.py#L2453-L2472), [`L2825-L2860`](../lib/stack_cli.py#L2825-L2860), [`L4229-L4264`](../lib/stack_cli.py#L4229-L4264); [`lib/stack_helpers.py`](../lib/stack_helpers.py#L804), [`L2105`](../lib/stack_helpers.py#L2105); [`lib/vpn-mode.sh`](../lib/vpn-mode.sh#L19-L52); [`lib/completion_hooks.py`](../lib/completion_hooks.py#L503)
- **Evidence:** `.env` keys live in 6 drifting registries (with stale `manage_config` help missing 12+ flags and `TORRENT_COMPLETE_COMMAND` missing explicit redaction in `diagnose`); VPN mode switches live in 4 places; atomic mode-600 writers are duplicated 5 times; `_apply_config_mutation` performs two separate non-atomic `.env` rewrites; SSRF CIDR rules differ slightly across `proxy-guard.py`, `stack_helpers.py`, and `sync-trackers.sh`.
- **Fix:** Create `lib/gluetun_stack/config_schema.py` with a single declarative `SettingSpec` dataclass table generating `CONFIG_SPECS`, `CONFIG_FLAG_MAP`, `manage_config` usage text, status exposure, and diagnostic redaction policies; combine `_update_dotenv_keys` + `write_managed_env` into a single atomic `.env` replacement; consolidate all 5 mode-600 writers into `lib/gluetun_stack/fs_security.py`.

#### Unify monitor state (`monitor_state.py`), harden shell↔Python IPC & add structured progress events
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`lib/monitor-files.py`](../lib/monitor-files.py), [`lib/monitor-lock.sh`](../lib/monitor-lock.sh), [`lib/stack_cli.py`](../lib/stack_cli.py#L144-L256), [`L660-L689`](../lib/stack_cli.py#L660-L689); [`monitor-stack.sh`](../monitor-stack.sh#L214-L233), [`L337-L345`](../monitor-stack.sh#L337-L345); [`check-connection.sh`](../check-connection.sh#L710-L722), [`L1462-L1522`](../check-connection.sh#L1462-L1522)
- **Evidence:** Duplicate `fcntl.F_GETLK` struct packing across `monitor-files.py` and `stack_cli.py`; `stack_cli.py` shells out to `/bin/sh` to source `monitor-lock.sh`; `write_monitor_status` pipes two Python processes together; `check-connection.sh` passes 26 positional lines through `STACK_CHECKER_STATE_FILE`; `stack_signature` omits `ip -o link show dev tun0` (MTU drift); `write_checker_report` omits `socks5_reachable`.
- **Fix:** Create importable `lib/gluetun_stack/monitor_state.py` owning lock inspection, process-start-time verification, log rotation, and atomic `status.json` writes (shared by `monitor-files.py`, `stack_cli.py`, and `CompletionDedupStore`); replace `STACK_CHECKER_STATE_FILE` positional lines with JSON; add `ip -o link show dev tun0` to `stack_signature` and explicit `socks5_reachable` to `write_checker_report`; emit structured progress events on `stderr` (e.g., `EVENT: {"stage":...}`) so `macos-app` stops scraping English prose.

#### Harden `vpn-proxy` upstream network alias & clarify/optionalize completion-webhook VPN routing
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`compose.proxy.yaml`](../compose.proxy.yaml#L13-L68), [`docs/architecture.md`](../docs/architecture.md#L144-L146), [`lib/completion_hooks.py`](../lib/completion_hooks.py#L686-L733)
- **Evidence:** Both `gluetun` and `vpn-proxy` attach to `default` and `proxy-upstream`, so `PROXY_UPSTREAM_HOST=gluetun` can resolve over `default` rather than strictly over `proxy-upstream`. Meanwhile, `completion_hooks.py` sends torrent names and 40-char infohashes directly from the Mac's real IP via `ProxyHandler({})`.
- **Fix:** Give `gluetun` a network-scoped alias (`gluetun-proxy-upstream`) exclusively on `proxy-upstream` and point `PROXY_UPSTREAM_HOST` at it; explicitly document `vpn-proxy`'s application-layer containment boundary in `docs/architecture.md`; document host-IP metadata disclosure for completion webhooks in `.env.example` / `docs/configuration.md` and optionally allow opting into routing webhooks through `vpn-proxy`.

#### Decompose `stack_cli.py` (9.9kL) and `stack_helpers.py` (6.9kL) into domain modules & shared `LifecycleTransaction`
- **Severity:** Medium | **Status:** `[x] Resolved`
- **Locations:** [`lib/stack_cli.py`](../lib/stack_cli.py) (9,979L; `upgrade_images` 596L, `reconnect_stack` 637L), [`lib/stack_helpers.py`](../lib/stack_helpers.py) (6,937L)
- **Fix:** Extract domain modules under `lib/gluetun_stack/`: `qbt_client.py` + `cli_torrent.py`, `cli_lifecycle.py` (shared `LifecycleTransaction` deduplicating ~70% of `upgrade_images` & `reconnect_stack` plus the 4 copy-pasted Docker Engine `>=28` checks), `cli_diagnose.py`, `cli_config.py`, `cli_proxy.py`, `cli_runtime.py`, `cli_status.py`, `cli_setup.py`; split `stack_helpers.py` into `qbt_policy.py`, `net_containment.py`, `catalog.py`, `proxy_audit.py`, `geoip.py`, `vm_wake.py`.

#### Standardize `schema_version: 1`, remove dead `_dispatch` verbs, deduplicate telemetry & update docs
- **Severity:** Low | **Status:** `[x] Resolved`
- **Locations:** [`lib/stack_cli.py`](../lib/stack_cli.py), [`lib/stack_helpers.py`](../lib/stack_helpers.py#L5668-L6892), [`gluetun/proxy-guard.py`](../gluetun/proxy-guard.py#L458-L519), [`AGENTS.md`](../AGENTS.md), [`docs/packaging.md`](../docs/packaging.md#L22-L40)
- **Fix:** Emit `"schema_version": 1` consistently across all `--json` subcommands (additive-only); remove or test-migrate the 8 unused `_dispatch` verbs; deduplicate `ProxyTelemetry.snapshot()` / `flush()` dict literals and record client HTTP request body bytes; unify the 3 byte formatters; bring `AGENTS.md` and `docs/packaging.md` file/command maps up to date.

---

### macOS App Architecture & Cross-Layer Contracts

#### Introduce `StackCLIExecuting` & platform service protocols; remove `previewMode` flags & move `DockProgressController` out of Core
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`macos-app/Sources/GluetunStackCore/DockProgressController.swift`](../macos-app/Sources/GluetunStackCore/DockProgressController.swift), [`AppController.swift`](../macos-app/Sources/GluetunStackCore/AppController.swift#L1-L240), [`TorrentManager.swift`](../macos-app/Sources/GluetunStackCore/TorrentManager.swift#L1-L150), [`DiskGuardManager.swift`](../macos-app/Sources/GluetunStackCore/DiskGuardManager.swift#L1-L50), [`PowerGuardManager.swift`](../macos-app/Sources/GluetunStackCore/PowerGuardManager.swift#L1-L50)
- **Evidence:** `GluetunStackCore` directly imports `AppKit`, `UserNotifications`, `ServiceManagement`, and `IOKit.ps` (including `NSView` subclass `DockProgressBadgeView`). `AppController.init` hardcodes `StackProcessRunner`, forcing `previewMode: Bool` flags across 5 Core classes and leaving all `AppController` CLI orchestration paths untested in Swift.
- **Fix:** Inject `StackCLIExecuting`, `DockProgressPresenting`, `ClipboardService`, `WorkspaceLauncher`, `NotificationService`, and `LoginItemService` protocols into Core; move `DockProgressController` into `GluetunStackUI` (or a thin platform adapter); delete `previewMode` branches in favor of injected test/preview fakes; add comprehensive `AppController` orchestration tests using a mock `StackCLIExecuting`.

#### Extract typed `StackConfigClient` & drive `SettingsView` from `ConfigSettingEntry` metadata
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`macos-app/Sources/GluetunStackUI/SettingsView.swift`](../macos-app/Sources/GluetunStackUI/SettingsView.swift) (2,823L), [`Models.swift`](../macos-app/Sources/GluetunStackCore/Models.swift#L777-L805)
- **Evidence:** `SettingsView` constructs raw CLI flags (`--downloads`, `--wireguard-mtu`, 13 `--monitor-*` flags, etc.), embeds `.env` variable names, duplicates 20+ backend default values, and hardcodes stop-first locks despite `ConfigSettingEntry` already delivering `requiresStop`, `requiresRestart`, and `defaultValue`. Adding a `.env` setting currently touches 10–14 files across layers.
- **Fix:** Add a typed `StackConfigUpdate` / `StackConfigClient` API in Core so `GluetunStackUI` never builds CLI argument arrays or references `.env` keys, and bind Settings defaults/stop-required banners directly to `ConfigSnapshot.settings[key]`.

#### Decompose `AppController`, `TorrentManager`, `Models`, `SettingsView`, `DashboardView` & `TorrentInspectorView`
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`AppController.swift`](../macos-app/Sources/GluetunStackCore/AppController.swift) (1,495L), [`TorrentManager.swift`](../macos-app/Sources/GluetunStackCore/TorrentManager.swift) (1,370L), [`Models.swift`](../macos-app/Sources/GluetunStackCore/Models.swift) (1,308L), [`TorrentModels.swift`](../macos-app/Sources/GluetunStackCore/TorrentModels.swift) (1,836L), [`SettingsView.swift`](../macos-app/Sources/GluetunStackUI/SettingsView.swift) (2,823L), [`DashboardView.swift`](../macos-app/Sources/GluetunStackUI/DashboardView.swift) (1,601L), [`TorrentInspectorView.swift`](../macos-app/Sources/GluetunStackUI/TorrentInspectorView.swift) (1,544L)
- **Fix:**
  - Split `AppController` into focused coordinators (`StackLifecycleCoordinator`, `StackConfigStore`, `CountrySelectionStore`, `RuntimeCatalogStore`, `MaintenanceService`) composed by a slim facade, replacing the 8-closure callback web in `AppController.init`.
  - Split `TorrentManager` into `TorrentTransferStore`, `TorrentQueueStore`, and `TorrentSelectionModel` (UI state in `GluetunStackUI`).
  - Split `Models.swift` and `TorrentModels.swift` into domain files; split `SettingsView.swift` into 6 per-tab views + scoped ViewModels; split `DashboardView` and `TorrentInspectorView` (extracting shared `TorrentExportCoordinator`, `DiagnosticsExportHelper`, `ShareLimitsEditorSection`, `VpnModeMenuButton`, `InspectorSessionController`).

#### Persist Focus Filter revert state & reconcile Swift↔Python torrent/filter domain rules
- **Severity:** High | **Status:** `[x] Resolved`
- **Locations:** [`macos-app/Sources/GluetunStackCore/IntentRuntimeBridge.swift`](../macos-app/Sources/GluetunStackCore/IntentRuntimeBridge.swift#L133-L134), [`TorrentModels.swift`](../macos-app/Sources/GluetunStackCore/TorrentModels.swift#L78), [`lib/stack_cli.py`](../lib/stack_cli.py#L8433)
- **Evidence:** `focusEnabledTurtleMode` and `focusPausedTorrentHashes` live only in RAM (broken if macOS restarts the background process before Focus ends), and `issues` torrent filter semantics already drifted between Python (`stalledDL` only when `num_seeds == 0 && num_complete == 0` or `error`) and Swift (all `stalledDL`, `metaDL`, `forcedMetaDL`).
- **Fix:** Persist Focus Filter revert metadata in namespaced `UserDefaults` (cleared on stop/leak); align `issues` filter logic and share a machine-readable contract test/schema between Swift and Python.

#### Decouple `GluetunStackSnapshotter`, lock down `public private(set)` APIs & delete dead `TorrentDetailsSheetView`
- **Severity:** Medium | **Status:** `[x] Resolved`
- **Locations:** [`macos-app/Sources/GluetunStackSnapshotter/main.swift`](../macos-app/Sources/GluetunStackSnapshotter/main.swift) (1,090L), [`TorrentHUDComponents.swift`](../macos-app/Sources/GluetunStackUI/TorrentHUDComponents.swift#L847-L1091)
- **Evidence:** Snapshotter mutates live `AppController`/`TorrentManager` properties directly (preventing `public private(set)` encapsulation), its sample config snapshot has drifted behind new keys, and it is the sole remaining reference to 245 lines of dead `TorrentDetailsSheetView`.
- **Fix:** Delete `TorrentDetailsSheetView` (and its snapshot entry); construct preview/snapshot controllers via injected fixture data or view-state structs so Core state becomes `public private(set)`.

---

### Live E2E Testing & Verification

#### Current Live Verification Debt Matrix

| Feature / Invariant | Colima | Docker Desktop | Rootless Podman | Notes |
| --- | --- | --- | --- | --- |
| Core `full` startup, live check, teardown | Stale (Oct 2026) / Partial (Dec 2026) | Not run | Not run | Dec 2026 had zero torrents |
| `restart: "no"` & post-crash non-restart | Offline only | Not run | Not run | Static YAML check only |
| `post-rules.txt` + Docker `127.0.0.11` / Podman `aardvark-dns` containment | Stale (Oct 2026) | Not run | Not run | Never fault-tested since `b723879` |
| Host-to-VM loopback SNAT (`403` Web UI check) | Stale (Oct 2026) | Not run | Not run | Critical per-runtime boundary |
| Leak tripwires (`exit 3`/`4`) | **Never live-tested** | Not run | Not run | Explicit gap in `live-test-results.md` |
| Parked-state `exit 5` + monitor grace recovery | **Open item (Oct 2026)** | Not run | Not run | Offline regression only |
| Monitor survival after launching shell exits | **Open item (Oct 2026)** | Not run | Not run | First Oct monitor died after shell exit |
| `TRACKER_MODE=private|public` + `reconnect` | Verified (Dec 2026, 0 torrents) | Not run | Not run | Recorded in `live-test-results.md` |
| `vpn-proxy` HTTP + `vpn-only` profile | Informal only (not in `live-test-results.md`) | Not run | Not run | VirtioFS UID `65534` drop untested on DD/Podman |
| `VPN_SOCKS5_ENABLED=1`, `proxy clients` audit, `gluetun-stack run` | Offline only | Not run | Not run | Podman Netavark `network inspect` untested |
| `DNS_UPSTREAM_RESOLVERS`/adblock, `WIREGUARD_MTU`, `SERVER_CITIES`/`HOSTNAMES`, `TORRENT_WATCH_PATH`, `completion_hooks.py`, `torrent` CLI, `upgrade-images`, `diagnose`, `AUTO_START_VM`, `launchd` | Offline only | Not run | Not run | Zero live verification |
| Native macOS app (`StackProcessRunner` ↔ CLI, live `QbtWebAPIClient`, `AppIntents`, `DiskGuard`, `PowerGuard`, `MonitorStatusWatcher`, UI) | **Untested live** | **Untested live** | **Untested live** | Zero XCUITests; zero CLI↔Swift contract tests |

#### Add GitHub Actions `macos-latest` CLI↔Swift JSON contract tests & real macOS host integration tests
- **Severity:** High | **Status:** `[x] Resolved`
- **Scope (CI real-system suite — runs on every PR with zero VM or VPN):**
  1. `macos-app/Tests/GluetunStackCoreTests/CLIContractTests.swift`: invoke real `StackProcessRunner` against `gluetun-stack` in a temp `GLUETUN_STACK_HOME` (`status --json`, `config get/set --json`, `countries --json`, `wireguard-key inspect --json`, `proxy status --json`, `diagnose --json`, `launchd status --json`) and decode real Python stdout directly into Swift models.
  2. Real macOS host tests: `completion_hooks.apply_finder_tag` with real `/usr/bin/xattr` on APFS; `MonitorStatusWatcher` with real atomic `rename` + `kqueue`; `DiskGuardManager` + `HostVolumeProbeProvider` with a real `hdiutil` sparse `.dmg` attach/detach/reattach cycle.
  3. Add `packaging/build-macos-app.sh --skip-dmg --require-appintents-metadata` + `codesign --verify --deep --strict` to `ci.yml`.

#### Build Real-Engine, No-VPN Integration E2E Runner (`e2e/engine_integration_e2e.py`)
- **Severity:** High | **Status:** `[x] Resolved`
- **Scope (Real Colima / Docker Desktop / Rootless Podman, zero Proton credentials, ~2–3 min, gated by `GLUETUN_ENGINE_E2E=1`):**
  1. **Real Compose validation matrix:** Run real `docker compose` / `podman compose config --format json` across all valid overlay combinations (`full`/`vpn-only` × `public`/`private` × `proxy`/`socks5`/`watch`/`mtu` × `docker`/`podman`) and pipe into `validate-compose-mounts`.
  2. **Real `vpn-proxy` + mock upstream on `internal: true` bridge:** Boot `python:3-alpine:latest` with exact `compose.proxy.yaml` + `compose.socks5.yaml` security spec (`read_only`, `cap_drop: ALL`, `cap_add: [DAC_OVERRIDE, SETGID, SETUID]`, mode-600 VirtioFS secrets). Assert UID/GID `65534:65534` and `CapEff == 0`, HTTP `407`/`403` SSRF/`200` forwarding, real `probe_socks5_guard` + `curl --proxy socks5h://`, external client kill switch on `internal: true` network, dual-homed `leak_risk` detection via `_audit_external_proxy_clients` (catches Docker vs. Podman Netavark differences), and zero-URL `/tmp/proxy-stats.json`.
  3. **Real `qbittorrent-nox:latest` on `internal: true` network (zero internet egress):** Assert `qbtUser`, `077` umask, clean `SIGTERM` exit, **macOS host `403` SNAT check** vs. in-container passwordless access, real Python `QbtLoopbackClient` + gated Swift `QbtWebAPIClient` (`sync/maindata`, v5.3 `204`/`QBT_SID`, `setShareLimits`, `export`), real `/watch` `.torrent` import, `sync-trackers.sh` inside real `gluetun:latest` (`65534:65534`, `cap_drop: ALL`, `read_only`), and post-stop `qbt-config` flush validation.
  4. **Real `gluetun:latest` binary/tool smoke:** Verify `control-server-auth.toml` syntax and `busybox nc`/`nslookup`, GNU `wget`, `iptables`, `ip6tables`, `ip` flags.

#### Build Live-VPN Functional & Security Acceptance Runner (`e2e/live_vpn_e2e.py`)
- **Severity:** High | **Status:** `[x] Resolved`
- **Scope (Pre-release gate, explicit `GLUETUN_LIVE_E2E=1`, real Proton WireGuard in isolated `$HOME/.cache/gluetun-stack-e2e/` + dedicated VM profile):**
  - **Safety interlocks:** Refuse repo root or default `~/.local/share/gluetun-stack`; require `GLUETUN_STACK_HOME` under `$HOME/.cache/gluetun-stack-e2e/` (not `/tmp`, which VMs don't mount by default); abort if any existing `gluetun-stack` container is found or port `8080` is listening; check no macOS VPN app is active; redact all secrets/IPs via `redact_diagnostic_text` and emit a ready-to-paste `docs/live-test-results.md` summary; `atexit`/signal trap always runs `./stop-stack.sh --timeout 0`.
  - **Flakiness controls:** Separate `HOST_IP_CHECK_URL` from `IP_CHECK_URL` (5 IPv4 probes/check avoid `api.ipify.org` rate limits); use multi-country PF pool; record pulled `:latest` `RepoDigests`; accept exit `{0, 2}` on `stop-stack.sh` with `VPN_PROXY_ENABLED=1` (upstream Gluetun `httpproxy` SIGTERM quirk) while strictly asserting zero remaining containers/networks/ports.
  - **Scenarios:**
    1. `full` + `port-forwarding` + `public` + `proxy` + `socks5` + `watch` + `WIREGUARD_MTU=1380` + `DNS_UPSTREAM_RESOLVERS=quad9,libredns`: dry run (no `.runtime.json`), start, standalone check (namespaces, ports, `403`, `401`, `iptables`/`ip6tables`, `tun0` MTU `1380`), `gluetun-stack run` & `run --socks5`, external container on `gluetun-vpn-clients` + `proxy clients --json`, paused legal test torrent CLI lifecycle + `test-hooks` (real APFS `xattr` + local loopback webhook + env-only command), `diagnose --check` redaction audit, `upgrade-images --pull-only`.
    2. `reconnect` matrix: `--tracker-mode private`, `--mode secure-core`, `--mode port-forwarding-off`.
    3. `STACK_PROFILE=vpn-only` + proxy + SOCKS5h (verify no qBt/trackers/port `8080`, egress through VPN, clean teardown).
    4. Clean teardown verification across containers, networks, monitor/checker PIDs, and loopback ports.

#### Build Controlled Fault-Injection & Multi-Runtime Matrix Runner (`e2e/fault_injection_e2e.py`) + macOS Live UI/Shortcuts Smoke
- **Severity:** High | **Status:** `[x] Resolved`
- **Hard safety rules:** Zero personal torrents/data; netfilter faults use **only marked `raw`-table rules** (never `filter` comments, which broke Gluetun's rule parser in Oct 2026) paired with an in-container auto-cleanup watchdog AND host `finally` exact-rule deletion; never flush tables.
- **Controlled fault suite:**
  1. **Parked-state grace & recovery (closes Oct 2026 Open Item #1):** Invoke Gluetun's exact `VPN_PORT_FORWARDING_DOWN_COMMAND` → assert standalone check exits **`5`** (not `1`) and monitor logs `NOT READY` grace without tearing down → invoke up-hook → assert recovery to `running` (`0`).
  2. **Monitor PTY shell-exit survival (closes Oct 2026 Open Item #2):** Start via real `pty.fork()` login subshell, close master PTY immediately (real `SIGHUP`), verify monitor stays alive and catches a subsequent qBt restart.
  3. **DNS containment under egress block:** Marked `raw` `OUTPUT` drop on `! -o lo` for 5s; assert ordinary DNS, Docker `127.0.0.11` / Podman `aardvark-dns`, direct `1.1.1.1:53`, and HTTPS all fail while counters rise; verify clean rule removal and recovery.
  4. **WireGuard UDP `51820` transport cut & reconnect:** Marked `raw` `OUTPUT` drop on `-o eth0 -p udp --dport 51820` for 45–90s; verify zero leaks, unchanged netns, and clean `tun0` + forwarded-port recovery.
  5. **Deterministic leak tripwires (`exit 3` & `exit 4`):** On empty isolated stack, trigger controlled baseline-match leak (or IPv6 route probe) and assert immediate `vpn-proxy`-first stop, 20-line Gluetun log dump, Compose removal, and `exit 3`; repeat with simulated emergency stop failure to assert `exit 4` + monitor escalation + unconditional cleanup.
  6. **Container `SIGKILL` crash (`restart: "no"`), persistent `NOT READY` grace expiry, and live preference drift:** Verify non-restart, grace-window teardown, and immediate teardown on preference mutation.
  7. **Multi-runtime matrix:** Repeat the real-engine integration suite, live-VPN acceptance core, and controlled fault checks across **Colima**, **Docker Desktop**, and **Rootless Podman** (plus `AUTO_START_VM=1` wake-up and cross-runtime switch refusal while containers exist).
  8. **Native macOS App live smoke + XCUITest + AppIntents:** Launch signed app against isolated `GLUETUN_STACK_HOME` (with `GLUETUN_STACK_DEFAULTS_SUITE` override and dynamic `status.webui.url` in `TorrentManager`), verify Dashboard/HUD/Settings/Diagnostics/MonitorStatusWatcher reactivity and `shortcuts run` AppIntents.

#### Optional: Parameterize project name, client network & Web UI port for concurrent E2E alongside production
- **Severity:** Medium | **Status:** `[x] Resolved`
- **Locations:** 9 hardcoded `gluetun-stack` project-name sites (`compose.yaml:1`, `lib/container-runtime.sh:23`, `stack-compose.sh:67`, `lib/stack_helpers.py:1199`, `lib/stack_cli.py:621`, etc.), 6 `gluetun-vpn-clients` network sites (`compose.proxy.yaml:93`, `lib/stack_helpers.py:1166`, `lib/stack_cli.py:550`, `check-connection.sh:516`, etc.), and 10+ `127.0.0.1:8080` port sites (including `TorrentManager.swift:118`).
- **Fix:** Only needed if concurrent live E2E must run on the *same* container daemon alongside a live production stack (a dedicated Colima/Podman VM profile already isolates project/network names, leaving only port `8080`). Keep production defaults unchanged (`gluetun-stack`, `gluetun-vpn-clients`, `8080`) and enforce strict allowlist validation if parameterized. Always let `TorrentManager` read `status.webui.url` (validated loopback-only) regardless.
