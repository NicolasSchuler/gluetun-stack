# Proposed Features & Roadmap

A working backlog of proposed enhancements for `gluetun-stack` (CLI, container stack, host monitor, and `Gluetun Stack.app`). Each feature is designed to be selected, planned, implemented, and verified iteratively while preserving the repository's fail-closed security invariants ([`docs/architecture.md`](../docs/architecture.md), [`AGENTS.md`](../AGENTS.md)).

## Workflow

1. **Select a feature** from the summary table below.
2. **Plan before editing:**
   - **Fast-track infrastructure & operations:** Short architecture + verification spec defining exact checker assertions, failure modes, and offline regression tests.
   - **UI/UX-heavy features:** Interactive design interview (e.g., via `/grill-me`) plus a visual draft before implementation.
   - **Research-first features:** Resolve domain/protocol constraints first, then run a dedicated UI/UX planning session.
3. **Implement & verify:** Add targeted offline regression tests (Podman + Docker fake engines, plus Swift tests for macOS app changes), run `ruff`, `shellcheck`, and `unittest`, and list any live checks needed separately.

## Feature Overview

| Feature | Category | Planning Track | Status |
| --- | --- | --- | --- |
| [Shared VPN Tunnel for Other Apps & Containers](#shared-vpn-tunnel-for-other-apps--containers) | Networking & Security | Short spec + verification plan | [x] Implemented |
| [macOS Sleep/Wake Resilience in the Host Monitor](#macos-sleepwake-resilience-in-the-host-monitor) | Reliability | Short spec + verification plan | [x] Implemented |
| [Automatic Container VM Wake-Up on Start](#automatic-container-vm-wake-up-on-start) | Reliability & UX | Short spec + verification plan | [x] Implemented |
| [Guided Container Image Updates & Redacted Diagnostics](#guided-container-image-updates--redacted-diagnostics) | Operations | Short spec + verification plan | [x] Implemented |
| [Native Torrent Handling & Transfer HUD in `Gluetun Stack.app`](#native-torrent-handling--transfer-hud-in-gluetun-stackapp) | macOS App UX | `/grill-me` + visual draft | [x] Implemented |
| [CLI Torrent Controls, Watch Folder & Third-Party Client Guide](#cli-torrent-controls-watch-folder--third-party-client-guide) | CLI & Integrations | `/grill-me` (shared with native UX) | [x] Implemented |
| [Quick Menu Bar VPN Controls](#quick-menu-bar-vpn-controls) | macOS App UX | `/grill-me` + visual draft | [x] Implemented |
| [Private Tracker Support](#private-tracker-support) | Torrenting & Privacy | Research first, then `/grill-me` | [x] Implemented |
| [Smart Sleep Prevention, Auto-Stop When Done & Battery Guard](#smart-sleep-prevention-auto-stop-when-done--battery-guard) | Reliability & macOS UX | Short spec + verification plan | [x] Implemented |
| [macOS Shortcuts, App Intents & Focus Mode Triggers](#macos-shortcuts-app-intents--focus-mode-triggers) | macOS Automation | Short spec + verification plan | [x] Implemented |
| [Safe Host-Side Completion Hooks & Notification Channels](#safe-host-side-completion-hooks--notification-channels) | Automation & Security | Short spec + verification plan | [x] Implemented |
| [Proton WireGuard Config Preflight, City Selection & WireGuard MTU Tuning](#proton-wireguard-config-preflight-city-selection--wireguard-mtu-tuning) | VPN & Networking | Short spec + verification plan | [x] Implemented |
| [Opt-In Gluetun DNS Content Blocking & DoT Upstream Presets](#opt-in-gluetun-dns-content-blocking--dot-upstream-presets) | Networking & Privacy | Short spec + verification plan | [x] Implemented |
| [Guarded SOCKS5h Listener, Zero-URL Proxy Telemetry & External Client Audit](#guarded-socks5h-listener-zero-url-proxy-telemetry--external-client-audit) | Networking & XDCC | Short spec + security verification plan | [x] Implemented |
| [Secret-Safe Backup/Restore, Image Pruning & Media-Stack Operations](#secret-safe-backuprestore-image-pruning--media-stack-operations) | Operations & Media | Short spec + verification plan | Partial (`prune-images` implemented) |
| [Global Bandwidth Controls, Turtle Mode & Speed Scheduler](#global-bandwidth-controls-turtle-mode--speed-scheduler) | Torrenting & UX | `/grill-me` + visual draft | [x] Implemented |
| [Categories, Tags, Auto-TMM & Safe Relocate](#categories-tags-auto-tmm--safe-relocate) | Torrenting & UX | `/grill-me` + visual draft | Partial (Categories & Tags implemented) |
| [Seeding Governance (Share Ratio & Seeding-Time Limits)](#seeding-governance-share-ratio--seeding-time-limits) | Torrenting & Privacy | `/grill-me` (pairs with Private Trackers) | [x] Implemented |
| [Swarm & Tracker Health Inspector, Incremental Sync & Disk Guardrails](#swarm--tracker-health-inspector-incremental-sync--disk-guardrails) | Torrenting & Observability | `/grill-me` + visual draft | [x] Implemented |
| [Batch & Season-Pack File Tree, Partial Streaming, Play in IINA & CRC32 Check](#batch--season-pack-file-tree-partial-streaming-play-in-iina--crc32-check) | Anime & Torrenting UX | `/grill-me` + visual draft | Proposed |
| [VPN-Contained RSS Auto-Downloader & Nyaa.si Seasonal Builder](#vpn-contained-rss-auto-downloader--nyaasi-seasonal-builder) | Anime & Automation | `/grill-me` + visual draft | Proposed |
| [Safe VPN-Proxied Nyaa.si XML Search](#safe-vpn-proxied-nyaasi-xml-search) | Anime & Proxy | Short spec + `/grill-me` | Proposed |
| [Native macOS Dashboard & Transfer HUD UX Polish](#native-macos-dashboard--transfer-hud-ux-polish) | macOS App UX | `/grill-me` + visual draft | [x] Implemented |
| [Built-In Fail-Closed XDCC Downloader (`gluetun-stack xdcc`)](#built-in-fail-closed-xdcc-downloader-gluetun-stack-xdcc) | XDCC & Anime | Research first, then security spec & `/grill-me` | Proposed |

---

## Core Invariants Every Feature Must Preserve

- **Fail-closed verification:** Every start commits only after a live check passes; exit codes `0`/`1`/`2`/`3`/`4`/`5` keep their strict semantics (`1` only for observed unsafe states).
- **Loopback-only publication:** Published host ports bind exclusively to `127.0.0.1` and never expose unauthenticated admin control.
- **Namespace isolation:** Never add untrusted third-party containers to Gluetun's network namespace.
- **Closed control plane:** Gluetun's control server stays bound to namespace loopback with the read-only deny-all policy.
- **Pinned local runtimes:** Keep `.runtime.json` separate from `.env`, preserve `restart: "no"`, never mutate global Docker/Podman defaults, and preserve `lifecycle.guard` / `monitor.guard` serialization.

---

## Ready for Short Planning & Implementation

### [x] Shared VPN Tunnel for Other Apps & Containers

**Status:** Implemented (offline verified on Podman + Docker fake engines and Swift tests; live verified on Colima Docker for both `full`+proxy and `vpn-only` profiles).

**Goal:** Let host macOS apps, CLI tools, and optionally other containers reuse Gluetun's verified, monitored Proton WireGuard tunnel without breaking qBittorrent isolation or fail-closed guarantees.

**Implemented Design:**
- **Eliminated loopback SSRF / auth-bypass without breaking internal hooks:**
  - Added a dedicated, stdlib-only proxy guard [`gluetun/proxy-guard.py`](../gluetun/proxy-guard.py) running in an isolated `vpn-proxy` container (`docker.io/library/python:3-alpine`, outside Gluetun's network namespace) with read-only root, `no-new-privileges`, and immediate privilege drop to `65534:65534` after reading mode-600 secrets.
  - Enforces constant-time client `Proxy-Authorization` (`407`), rejects loopback/RFC1918/CGNAT/link-local/ULA/non-canonical numeric IPv4/single-label/local hostnames (`403`) plus `Host`/URI mismatch, userinfo, and pipelined bytes (`400`) before forwarding over an `internal: true` bridge (`proxy-upstream`) to Gluetun's internal HTTP proxy (`:8889`) using distinct upstream credentials (`HTTPPROXY_STEALTH=on`, `HTTPPROXY_LOG=off`, `SOCKS5_ENABLED=off`, `SHADOWSOCKS=off`, and DNS rebinding protection verified enabled).
- **Opt-in loopback-only authenticated HTTP/HTTPS `CONNECT` proxy (`VPN_PROXY_ENABLED=1`, `VPN_PROXY_PORT=8888`):**
  - Opt-in overlays [`compose.proxy.yaml`](../compose.proxy.yaml), [`compose.proxy.docker.yaml`](../compose.proxy.docker.yaml), and [`compose.proxy.podman.yaml`](../compose.proxy.podman.yaml) publish `127.0.0.1:${VPN_PROXY_PORT:-8888}:8888/tcp`; four mode-600 secrets under `secrets/` are auto-generated on enable/start.
  - Stopping the stack (including leak emergency teardown and monitor teardown) stops `vpn-proxy` first so configured apps fail closed.
- **Ergonomic CLI & macOS app integration:**
  - Added `gluetun-stack proxy status|url|env|rotate-credentials|container-example` and fail-closed `gluetun-stack run [--check] [--] CMD...`.
  - Added **Stack Profile** (`Full` / `VPN-only`), **Shared VPN Proxy** toggle/port, **Copy Proxy URL**, **Copy Env**, and **Rotate Credentials** to `Gluetun Stack.app` (Dashboard, Menu Bar, Settings → VPN).
- **Safe container-to-container reuse:**
  - Attaches `vpn-proxy` (and never `gluetun`) to an `internal: true` network named `gluetun-vpn-clients`, giving external containers a container-level kill switch via `http://<client_user>:<client_pass>@vpn-proxy:8888`.
- **Optional VPN-only profile (`STACK_PROFILE=vpn-only`):**
  - Refactored to service-atomic Compose files (`compose.yaml` for `gluetun` + `compose.qbittorrent.yaml` for `full` only, omitting `qbittorrent`, `trackers-sync`, `DOWNLOADS_PATH`, and port `8080` in `vpn-only` while keeping full Gluetun firewall, DoT, proxy, and egress verification).

**Verification & Regression Coverage:**
- [`check-connection.sh`](../check-connection.sh) verifies isolated `vpn-proxy` namespace, loopback-only port publication, `internal: true` networks, Gluetun exclusion from `gluetun-vpn-clients`, `HTTPPROXY_STEALTH=on` / `HTTPPROXY_LOG=off` / DNS-rebinding guards, unauthenticated `407`, authenticated HTTP & `CONNECT` SSRF `403` probes (credentials passed via `curl --config -` stdin), and HTTPS proxy egress matching the VPN exit IP (leaks trigger emergency shutdown stopping `vpn-proxy` first).
- Covered by offline tests in `tests/test_proxy_guard.py`, `tests/test_compose.py`, `tests/test_helpers.py`, `tests/test_checker.py`, `tests/test_lifecycle.py`, `tests/test_monitor.py`, `tests/test_packaging_cli.py` (Podman and Docker fake engines), and `macos-app/Tests/GluetunStackCoreTests/CoreTests.swift`.

---

### [x] macOS Sleep/Wake Resilience in the Host Monitor

**Status:** Implemented (offline verified with deterministic fake-clock tests on Podman and Docker fake engines plus Swift tests; live monitor start/check verified on Colima Docker; real MacBook lid-close sleep > 4 min remains a manual check).

**Goal:** Stop laptop sleep/wake cycles from causing false teardowns while ensuring an immediate safety re-check once connectivity resumes.

**Implemented Design:**
- Detects forward wall-clock jumps `>= max(60, 3 * MONITOR_TICK_SECONDS)` between ticks in [`monitor-stack.sh`](../monitor-stack.sh) without adding extra `date +%s` calls on normal ticks.
- Resets `consecutive_unreadable` / `unreadable_alerted`, queues a fresh post-wake live verification check (`the system woke from sleep`), and extends active degraded or `not_ready` grace clocks at most 3 times per episode (clearing the counter only after a passing live check exit `0`).
- Never delays or bypasses pending teardowns, observed safety failures (`1`), or leak verdicts (`3`/`4`).
- Observes `NSWorkspace.didWakeNotification` in [`AppController.swift`](../macos-app/Sources/GluetunStackCore/AppController.swift) to refresh status and runtime availability after wake.

**Verification & Regression Coverage:**
- Deterministic fake-clock tests in [`tests/test_monitor.py`](../tests/test_monitor.py) cover healthy sleep re-checks, degraded sleep grace extension + recovery re-check, persistent post-wake degradation teardown, bounded 3-reset cap across repeated sleeps, `not_ready` (exit `5`) grace extension + persistent teardown, and immediate shutdown on exits `1`/`3`/`4`.
- Swift unit test in `macos-app/Tests/GluetunStackCoreTests/CoreTests.swift` verifies `NSWorkspace.didWakeNotification` observer wiring.

---

### [x] Automatic Container VM Wake-Up on Start

**Status:** Implemented (offline verified on Podman and Docker fake engines, CLI config tests, and Swift tests; live verified on Colima Docker including real `colima stop` context deletion, refusal checks, `--activate=false`, live startup, and clean teardown; Docker Desktop and Podman live runs remain unrun).

**Goal:** Remove the manual step of starting Colima, Docker Desktop, or the Podman machine after every Mac reboot before clicking **Start VPN** or running `gluetun-stack start`.

**Implemented Design:**
- Added opt-in `AUTO_START_VM=1` (default `0`) and `VM_START_TIMEOUT_SECONDS` (default `120`) in [`start-stack.sh`](../start-stack.sh), [`lib/stack_cli.py`](../lib/stack_cli.py) (`gluetun-stack config set --auto-start-vm on|off --vm-start-timeout N`), and `.env.example`.
- Added `runtime-wake-vm` in [`lib/stack_helpers.py`](../lib/stack_helpers.py) and `stack_runtime_wake_vm` in [`lib/container-runtime.sh`](../lib/container-runtime.sh). Runs only after `stack_runtime_init` and `stack_runtime_check_switch` pass, only when `CHECK_ONLY=0`, and only when `stack_runtime_preflight` returns `2` (unreachable) — never on policy violations (`1`).
- **Colima (`colima` / `colima-*`):** Verifies the existing profile uses `runtime == "docker"` via `colima list --json` and invokes `colima start [--profile <profile>] --activate=false` (never mutates global contexts or creates a new VM). Handles real `colima stop` removing the Docker context metadata file while stopped (`runtime-wake-saved-colima`), refusing if a drifted context already exists, and re-verifying the recreated context matches `.runtime.json` byte-for-byte after wake.
- **Docker Desktop (`desktop-linux`):** Launches `/Applications/Docker.app` in the background (`open -g -a /Applications/Docker.app`) and polls the pinned endpoint until ready.
- **Rootless Podman:** Matches one machine by pinned SSH port, verifies `Rootful == false` before calling `podman machine start <machine>`, then re-verifies endpoint, `Rootful == false`, and rootless `info` (followed by existing Docker 28+ and Compose 2.20+ checks).
- Added **Startup Behavior** toggle in **Settings → Runtime** and a stopped-VM banner with a one-shot **"Wake VM & Start VPN"** action in `Gluetun Stack.app`.

**Verification & Regression Coverage:**
- Offline tests in [`tests/test_runtime.py`](../tests/test_runtime.py), [`tests/test_packaging_cli.py`](../tests/test_packaging_cli.py), and `macos-app/Tests/GluetunStackCoreTests/CoreTests.swift`.

---

### [x] Guided Container Image Updates & Redacted Diagnostics

**Status:** Implemented (offline verified on Podman + Docker fake engines; Swift targets build cleanly; live verified on Colima Docker for stopped pull, verified start on updated Gluetun image, running `up_to_date` skip, `diagnose`, `diagnose --check`, and clean teardown; Docker Desktop and Podman live runs remain unrun).

**Goal:** Make ongoing maintenance and troubleshooting safe, repeatable, and one-command / one-click.

**Implemented Design:**
- **Guided image updates (`gluetun-stack upgrade-images [--pull-only] [--json]` + Settings → Runtime button):**
  - Holds `.monitor/lifecycle.guard` on FD 9 across pull, ordered stop, `qBittorrent.conf` snapshot, verified start (`MONITOR_DISABLE=1`), and any rollback, releasing FD 9 immediately once the newly spawned monitor holds `.monitor/monitor.guard`.
  - Records running container image IDs/digests before pull, skips restart when already up to date, classifies compatibility failures (`qbt_config_migration`, `qbt_preferences`, `qbt_entrypoint_privilege`, `gluetun_control_server`, `gluetun_firewall_dns`, `gluetun_port_forwarding`, `proxy_guard`, `leak_detected`, `network_or_timeout`), re-tags previous image IDs, restores `qBittorrent.conf` atomically at mode `0600`, and verifies rollback.
- **Redacted diagnostics (`gluetun-stack diagnose [--check] [--include-ips] [--json] [--output PATH] [--log-lines N]` + Settings → Advanced & Activity Output buttons):**
  - Read-only collection of metadata, redacted `.runtime.json`, engine/Compose versions, allowlisted non-secret `.env` keys, secret/config metadata (modes & health only), structural Compose summary, container/image health, recent `monitor.log`, and optional `--check` (`SHOW_IPS=0` forced).
  - Two-layer redaction: structural omission plus recursive in-memory scrubbing of local secret literals, private usernames/paths, credentials/cookies/SID/PBKDF2 hashes, 44-char WireGuard keys, and all non-loopback/non-unspecified IPv4/IPv6 addresses (unless `--include-ips` is explicitly passed with a warning).

**Verification & Regression Coverage:**
- Covered by offline tests in `tests/test_packaging_cli.py` (`DiagnoseAndUpgradeTests` on both Podman and Docker fake engines) and `macos-app/Tests/GluetunStackCoreTests/CoreTests.swift`.

---

### [x] Smart Sleep Prevention, Auto-Stop When Done & Battery Guard

**Status:** Implemented (offline verified with Swift unit tests for sleep assertions, IOKit battery guard, auto-stop grace countdown, and background polling, plus full Python/shell validation; live `pmset -g assertions` and MacBook unplugged battery-threshold checks remain manual checks).

**Goal:** Prevent MacBook idle sleep from stalling overnight downloads while automatically releasing sleep assertions—and optionally stopping the VPN—as soon as downloads finish.

**Implemented Design:**
- Added [`PowerGuardManager.swift`](../macos-app/Sources/GluetunStackCore/PowerGuardManager.swift) in `GluetunStackCore` holding an opt-in native `ProcessInfo.processInfo.beginActivity(options: [.idleSystemSleepDisabled], reason: ...)` assertion strictly while active downloads exist (and optionally while actively uploading in `.uploading`/`.forcedUP` states), releasing immediately on completion, pause, VPN stop, or leak.
- Added IOKit battery monitoring (`IOPSCopyPowerSourcesInfo` + `IOPSNotificationCreateRunLoopSource`) behind a testable `PowerSourceProvider` protocol with Battery Guard (enabled by default at 20%, selectable `10%`–`30%`, no-op on desktop Macs) that releases sleep assertions and notifies once with 5% hysteresis.
- Added a session-only **"Stop VPN when done"** toggle in `MenuBarView` and `DashboardView` with a cancellable 15-second grace countdown (auto-cancelling on new/queued/draft torrents, user cancel, or leak) that triggers standard verified `stopStack()`, keeps `TorrentManager` background polling alive while armed or holding a sleep assertion, and warns in the Quit confirmation dialog if armed.

---

### [x] macOS Shortcuts, App Intents & Focus Mode Triggers

**Status:** Implemented (offline verified with Swift unit tests for `IntentRuntimeBridge`, Turtle Mode loopback HTTP client, and release packaging check on CLT-only macOS; live `Shortcuts.app` and `System Settings → Focus` discovery requires building `.app` with Xcode so `appintentsmetadataprocessor` generates `Contents/Resources/Metadata.appintents`, enforced in `.github/workflows/release.yml`).

**Goal:** Expose core VPN and torrent controls as first-class macOS Shortcuts actions so users can automate workflows without shell scripts.

**Implemented Design:**
- Added [`IntentRuntimeBridge.swift`](../macos-app/Sources/GluetunStackCore/IntentRuntimeBridge.swift) registered via `AppDependencyManager.shared` in [`GluetunStackApp.swift`](../macos-app/Sources/GluetunStack/GluetunStackApp.swift), bootstrapping cold launches and preserving all fail-closed boundaries (never bypassing verification or auto-deleting files).
- Added [`AppIntents.swift`](../macos-app/Sources/GluetunStack/AppIntents.swift) exposing `StartVPNIntent`, `StopVPNIntent`, `RotateVPNExitIPIntent`, `SwitchVPNCountryIntent` (with dynamic `VPNCountryEntityQuery`), `ToggleTurtleModeIntent` (backed by qBittorrent `speedLimitsMode`/`toggleSpeedLimitsMode`), `AddTorrentOrMagnetIntent`, `GetVPNStatusIntent`, `GluetunFocusFilterIntent` (`SetFocusFilterIntent` supporting Turtle Mode + Pause Active Torrents / Stop VPN), and `GluetunAppShortcutsProvider`.
- Updated [`packaging/build-macos-app.sh`](../packaging/build-macos-app.sh) and [`.github/workflows/release.yml`](../.github/workflows/release.yml) to extract `Contents/Resources/Metadata.appintents` via `appintentsmetadataprocessor` when Xcode is available (strictly required via `--require-appintents-metadata` in release CI; graceful warning on local CLT-only builds).

---

### [x] Safe Host-Side Completion Hooks & Notification Channels

**Status:** Implemented (offline verified on Podman + Docker fake engines, `ruff`, `shellcheck`, and Swift unit tests; live verified on macOS for `xattr` Finder tagging, loopback `ntfy` webhook delivery + redaction, env-only host command execution, and shared deduplication; external third-party webhook endpoint delivery remains a user-endpoint check).

**Goal:** Let users trigger post-download actions (push notifications, Finder tags, or custom scripts) without weakening qBittorrent's container security boundary.

**Implemented Design:**
- Added stdlib-only [`lib/completion_hooks.py`](../lib/completion_hooks.py) running strictly on the macOS host from host-owned `.env` (`TORRENT_COMPLETE_FINDER_TAG`, `TORRENT_COMPLETE_WEBHOOK_ENABLED`, `TORRENT_COMPLETE_WEBHOOK_FORMAT`, `TORRENT_COMPLETE_COMMAND`, `TORRENT_COMPLETE_TIMEOUT_SECONDS`) and mode-`0600` `secrets/completion_webhook_url` (redacted in `diagnose`), while `QBT_SETTINGS` continues forbidding container-side `AutoRun`.
- Zero-shell Finder tagging (`plistlib` + `/usr/bin/xattr -wx ... -- <path>`), redacted HTTPS push webhooks (`generic`, `ntfy`, `discord`, `pushover`, no redirects, no tracker URLs/peer IPs/local paths), and bounded env-only host command execution (`GLUETUN_TORRENT_*`, process-group `SIGKILL` on timeout, stripped `STACK_*`/proxy env vars), backed by shared atomic `flock` deduplication in `.monitor/completion-hooks.json`.
- Wired `gluetun-stack torrent watch-events|dispatch-completion|test-hooks`, `gluetun-stack config set --complete-*`, and `Gluetun Stack.app` (`TorrentManager.onTorrentCompleted`, `AppController`, and **Settings → General**).

---

### [x] Proton WireGuard Config Preflight, City Selection & WireGuard MTU Tuning

**Status:** Implemented (offline verified on Podman + Docker fake engines, `ruff`, `shellcheck`, and Swift unit tests; live verified on Colima Docker with `SERVER_CITIES=Zurich`, `WIREGUARD_MTU=1320`, verified `tun0` MTU `1320`, Proton Zurich port-forwarding handshake, monitor handoff, and clean teardown; Docker Desktop and Podman live runs remain unrun).

**Goal:** Eliminate common Proton WireGuard setup pitfalls and give power users finer control over exit latency and VM tunnel reliability.

**Implemented Design:**
- **`.conf` metadata preflight:** Added `parse_wireguard_conf_metadata()` and `preflight_wireguard_warnings()` in [`lib/stack_helpers.py`](../lib/stack_helpers.py) plus read-only `gluetun-stack wireguard-key inspect --wg-conf PATH [--vpn-mode MODE] [--json]`, warning immediately on `NAT-PMP = off` or `Moderate NAT = on` conflicts during `init`, `wireguard-key`, Setup Wizard, and **Settings → Security** without persisting secret metadata.
- **City / hostname controls:** Added `SERVER_CITIES` (supporting accented Proton city labels) and `SERVER_HOSTNAMES` in `compose.yaml`, `start-stack.sh` catalog intersection preflight, `lib/select-countries.py` (`C` city drill-down), `gluetun-stack config set` / `countries --json` / `reconnect --cities|--hostnames|--exclude-current`, and **Settings → VPN**.
- **Validated `WIREGUARD_MTU`:** Added opt-in [`compose.mtu.yaml`](../compose.mtu.yaml) (`1280`–`1420`) layered by `stack-compose.sh` in both `full` and `vpn-only` profiles and verified against both container env and live `tun0` link MTU in [`check-connection.sh`](../check-connection.sh).

---

### [x] Opt-In Gluetun DNS Content Blocking & DoT Upstream Presets

**Status:** Implemented (offline verified on Podman + Docker fake engines, `ruff`, `shellcheck`, and Swift unit tests; live verified on Colima Docker with `DNS_UPSTREAM_RESOLVERS=quad9,libredns`, `DNS_BLOCK_ADS=on`, `DNS_BLOCK_SURVEILLANCE=on`, verified DoT + 20 synced trackers + `IP_CHECK_URL`; Docker Desktop and Podman live runs remain unrun).

**Goal:** Let users enable ad/tracker/surveillance DNS filtering and choose preferred DoT resolvers—especially valuable when sharing the tunnel via `VPN_PROXY_ENABLED=1` or `STACK_PROFILE=vpn-only`.

**Implemented Design:**
- Parameterized `DNS_UPSTREAM_RESOLVERS` and added opt-in `BLOCK_ADS` (`DNS_BLOCK_ADS`) and `BLOCK_SURVEILLANCE` (`DNS_BLOCK_SURVEILLANCE`) in [`compose.yaml`](../compose.yaml) (shared across both `full` and `vpn-only` profiles).
- Added allowlisted Gluetun DoT provider validation (`ALLOWED_DOT_RESOLVERS`) and named presets (`default`, `quad9`, `privacy`, `cloudflare`, `cloudflare-security`, `family`) in [`lib/stack_helpers.py`](../lib/stack_helpers.py), explicitly excluding `quad9 unsecured`.
- Kept `DNS_UPSTREAM_RESOLVER_TYPE=dot`, `DNS_UPSTREAM_IPV6=off`, `BLOCK_MALICIOUS=on`, and DNS-rebinding protection strictly mandatory in [`check-connection.sh`](../check-connection.sh).
- Wired `gluetun-stack config set --dns-resolvers|--dns-block-ads|--dns-block-surveillance`, `diagnose` allowlist, and **Settings → DNS Privacy & Content Blocking** in `Gluetun Stack.app`.

---

### [x] Guarded SOCKS5h Listener, Zero-URL Proxy Telemetry & External Client Audit

**Status:** Implemented (offline verified on Podman + Docker fake engines, `ruff`, `shellcheck`, and Swift unit tests; live verified on Colima Docker for loopback HTTP `:8888` + SOCKS5h `:1080`, RFC 1929 auth/SSRF/UDP probes, `gluetun-stack run --socks5` egress, zero-URL telemetry counters in `proxy status`, `proxy clients` isolated vs. `bridge` leak-risk detection, and full teardown releasing `:8080`, `:8888`, and `:1080`; Docker Desktop and Podman live runs remain unrun).

**Goal:** Extend `vpn-proxy` to safely serve SOCKS5h clients (including IRC/XDCC clients and SSH), expose privacy-preserving activity telemetry, and audit external containers on `gluetun-vpn-clients`.

**Implemented Design:**
- **Guarded SOCKS5h inside isolated `vpn-proxy`:** Added opt-in [`compose.socks5.yaml`](../compose.socks5.yaml) (`VPN_SOCKS5_ENABLED=1`, `VPN_SOCKS5_PORT=1080`, loopback-only) and `Socks5GuardServer` in [`gluetun/proxy-guard.py`](../gluetun/proxy-guard.py) enforcing RFC 1929 username/password auth, the exact same SSRF blocklist, `BIND`/`UDP ASSOCIATE` rejection (`0x07`), and upstream `CONNECT` tunneling to Gluetun's `:8889` HTTP proxy (keeping Gluetun's `SOCKS5_ENABLED=off` and DNS-rebinding protection untouched).
- **Zero-URL metadata telemetry:** Added thread-safe `ProxyTelemetry` atomically flushing strictly aggregate numeric counters to `/tmp/proxy-stats.json` (never logging hostnames, IPs, URLs, or credentials), surfaced in `gluetun-stack proxy status`, `status --json`, `DashboardView`, and `MenuBarView`.
- **External container audit (`gluetun-stack proxy clients [--json]`):** Inspects `gluetun-vpn-clients` and attached containers on the pinned runtime, flagging any non-internal network leak path or Gluetun namespace sharing (exiting `1` on findings).
- **Leak-proof IRC/XDCC client guide:** Added SOCKS5h recipes for WeeChat, Irssi, Halloy, Textual, `xdcc-dl`, and `ssh`/`ncat` in [`docs/clients.md`](../docs/clients.md).

---

### Secret-Safe Backup/Restore, Image Pruning & Media-Stack Operations

**Goal:** Streamline machine migrations, prevent Colima/Podman VM disk bloat after image upgrades, simplify VueTorrent management, and document verified media-stack integrations.

**Rationale:**
- Moving to a new Mac or rebuilding a Colima/Podman VM currently requires manually copying `.env`, `qBittorrent.conf`, `BT_backup` (`.torrent`/`.fastresume`), and watched-folder config.
- `gluetun-stack upgrade-images` pulls `:latest` and retains previous image IDs for rollback; over time, superseded images bloat macOS VM virtual disks.
- Setting up VueTorrent currently requires a 5-step manual download and `[WebUI]` vs. `[Preferences]` `.conf` edit (`docs/clients.md`), risking accidental `QBT_SETTINGS` drift.
- Anime and media-server users frequently combine `gluetun-stack` with **Prowlarr**, **Sonarr**, **Jellyfin/Plex/Infuse**, and **IINA**, where macOS VM mount layouts and APFS hardlink boundaries are a common source of duplicate disk usage or indexer IP leaks.

**Proposed Design:**
- **`gluetun-stack backup export|restore`:** Package `.env`, `qBittorrent.conf`, `watched_folders.json`, and `BT_backup`—**omitting `secrets/` by default** (or requiring passphrase encryption if secrets are opted in)—and re-validating `QBT_SETTINGS` and `0600` file modes before starting after restore.
- **`gluetun-stack prune-images` (implemented):** Removes superseded `gluetun-stack` images while keeping the previous version for rollback (unless `--all` is passed) and never touching unrelated containers, volumes, or Python images.
- **Managed VueTorrent helper:** Optional verified install/update/revert command (checksum-checked, `QBT_SETTINGS`-safe) to toggle VueTorrent cleanly across qBittorrent 5.2 and 5.3+ config layouts.
- **Verified media-stack guide (`docs/clients.md`):** Add a tested recipe routing `Prowlarr` strictly over `gluetun-vpn-clients` → `vpn-proxy` while connecting `Sonarr` to `127.0.0.1:8080` with shared-mount APFS hardlinks so seeding continues with zero duplicate storage.

---

## Needs UI/UX Planning & Visual Draft (`/grill-me`)

### [x] Native Torrent Handling & Transfer HUD in `Gluetun Stack.app`

**Status:** Implemented (offline verified with Swift tests, Podman + Docker fake-engine tests, `ruff`, `shellcheck`, Light/Dark SwiftUI snapshots, `CHECK_ONLY=1` Colima preflight + `diagnose --json`, and packaged `Gluetun Stack.app` release build / `plutil` / `codesign --verify --deep --strict`; live Proton WireGuard handshake timed out on UDP 51820 during the test window, so live qBittorrent v5 API transfer verification and interactive LaunchServices click-through remain manual checks once WireGuard is reachable).

**Goal:** Cover the 90% daily torrent workflow natively on macOS so users rarely need to open the browser Web UI.

**Implemented Design:**
- **OS-level `magnet:` & `.torrent` handlers:** Registered `CFBundleURLTypes` (`magnet`), `CFBundleDocumentTypes` (`org.bittorrent.torrent`), and `UTImportedTypeDeclarations` in [`packaging/build-macos-app.sh`](../packaging/build-macos-app.sh), with cold-launch URL buffering in `AppDelegate.application(_:open:)` and a **Default Torrent Handler** row in **Settings → General**.
- **Fail-closed session queueing:** Parses magnets and `.torrent` files via a bounded stdlib Swift bencode parser (`TorrentInputParser.swift`). When the VPN is not verified `.running`, items are held in memory with a **Start VPN & Add** / **Wake VM & Add** prompt and auto-submitted once verification passes (rejected in `vpn-only`; cleared on `.leak`; Quit warns if queued).
- **Clipboard quick-add & drag-and-drop:** On-demand clipboard detection (`changeCount` checked on popover open / Dashboard activation) surfaces a contextual **Add Magnet from Clipboard** action alongside `⌘V`, **+ Add…**, and drop targets on the Dashboard and Menu Bar popover.
- **Add Torrent confirmation & Transfer HUD:** Compact 2-column VPN details card keeps the **Transfers** HUD above the fold in the Dashboard (`Active` / `All` / `Completed`, aggregate `↓ / ↑`, `Pause/Resume All`, per-row `Pause/Resume`, `Reveal in Finder`, `Inspect ⋯`, and safe `Remove` confirmation). The Menu Bar popover (`336pt`) shows a compact scrollable transfer list with inline actions and optional live speed beside the Tunnel Crab icon. The **Torrent Details** inspector sheet provides live **File Selection**, **Per-Torrent Speed Limits** (`KiB/s`), **Sequential Download**, and **Prioritize First & Last Pieces**.
- **Ad-hoc-update-safe auth preserving host `403`:** Stores the qBittorrent `admin` password in mode-`0600` `secrets/qbt_webui_password` (auto-synced by `init`/`qbt-password`/Setup Wizard/Settings, migrated by `migrate`, scrubbed by `diagnose`, validated by `start-stack.sh`). `QbtWebAPIClient` pins exclusively to `http://127.0.0.1:8080`, sends `Origin`/`Referer`, supports both v4 and v5 endpoints, and halts after a single auth failure to avoid qBittorrent IP bans.

---

### [x] CLI Torrent Controls, Watch Folder & Third-Party Client Guide

**Status:** Implemented (offline verified on Podman + Docker fake engines, Swift tests, `ruff`, and `shellcheck`; live qBittorrent `/watch` import and VueTorrent browser render remain manual checks; see [`docs/clients.md`](../docs/clients.md)).

**Goal:** Pair native macOS ergonomics with scriptable CLI/automation workflows and documented third-party Web API options.

**Implemented Design:**
- **CLI subcommands (`gluetun-stack torrent add|list|pause|resume|remove`):**
  - Fail-closed gate matching `gluetun-stack run` (`STACK_PROFILE=full`, live monitored `running` + `ready`, `127.0.0.1:8080` listening, optional `--check`), reading mode-`0600` `secrets/qbt_webui_password` shared with `Gluetun Stack.app` and stopping after a single auth failure to avoid IP bans.
  - Direct stdlib loopback HTTP client (`QbtLoopbackClient`, ignoring proxies and redirects) supporting qBittorrent v4/v5 endpoints, magnet & `.torrent` validation matching `TorrentInputParser.swift`, stdin `-`, `--paused`, `--subfolder`, `--filter`, `--json`, unique hash prefix resolution, and safe `remove` (keeps files unless `--delete-files`, refuses `--all`).
- **Opt-in Watch Folder (`TORRENT_WATCH_PATH`):**
  - Opt-in [`compose.watch.yaml`](../compose.watch.yaml) overlay layered in `full` profile only; validates separation from stack code/state/protected directories and `DOWNLOADS_PATH`; atomically syncs `watched_folders.json` after stopping qBittorrent on start; exposed in `gluetun-stack config`, `diagnose` redaction (`<TORRENT_WATCH_PATH>`), and `Gluetun Stack.app` Settings → General.
- **Third-Party Client & Alternative Web UI Guide:**
  - Added [`docs/clients.md`](../docs/clients.md) covering CLI automation, Watch Folder deletion semantics + copy/staging workflows, `QBT_SETTINGS`-compatible Web API clients, and VueTorrent setup under `/config/vuetorrent` (verified with `qbt_config_problems()` tests).

---

### [x] Quick Menu Bar VPN Controls

**Status:** Implemented (offline verified on Podman + Docker fake engines, Swift tests, `ruff`, `shellcheck`, and Light/Dark SwiftUI snapshots; live verified on Colima Docker for stopped `not_running` refusal, exit-IP rotation, atomic `port-forwarding-off` + single-country switch, restore back to `port-forwarding` + original country pool, monitor handoff, and clean teardown; Docker Desktop and Podman live runs remain unrun).

**Goal:** Make everyday VPN adjustments accessible directly from the Menu Bar without opening the Settings sheet and performing multi-step restarts.

**Implemented Design:**
- **Atomic CLI reconnect (`gluetun-stack reconnect [--mode MODE] [--countries CSV] [--json]`):**
  - Holds `.monitor/lifecycle.guard` (FD 9) across ordered `stop-stack.sh`, optional managed `.env` update, verified `start-stack.sh` (`MONITOR_DISABLE=1`), and host monitor handoff.
  - Reports `previous_exit_ip` → `exit_ip` (noting when unchanged), rejects stopped stacks and `port-forwarding` in `vpn-only`, isolates child process groups so `SIGTERM` cannot interrupt teardown, and reverts managed `.env` keys while staying safely stopped on failed or cancelled switches.
- **Compact Menu Bar VPN controls (`MenuBarView.swift`, `336pt`):**
  - Keeps **Leak / Monitor Alert** banners pinned above all controls.
  - Adds monospaced Exit IP with inline **Copy** (brief green `Copied`), **Proxy** (when enabled), and **Rotate** buttons, plus a quick **Country** drawer toggle and native **VPN Mode** pull-down menu.
  - Inline searchable **Country Picker** drawer with **Presets** (`Privacy Defaults (N)`, `Saved Pool (N)` preserving custom multi-country selections), **Favorites** (star toggles), **Recent** (last 4 pinned countries), **All Compatible** (tier/mixed/server-count badges), and `Customize Pool in Settings…`; auto-collapses the Transfer list to a clickable single-line header while open.
- **Dashboard parity (`DashboardView.swift`):**
  - Adds an inline copy button inside the **VPN Exit** detail cell and **Rotate IP** beside **Verify Now** in the bottom utility bar.

---

### [x] Global Bandwidth Controls, Turtle Mode & Speed Scheduler

**Status:** Implemented (offline verified with Swift tests, Podman + Docker fake-engine tests, `ruff`, `shellcheck`, and Light/Dark SwiftUI snapshots; live verified on Colima Docker against qBittorrent `v5.3.1` / Web API `2.16.2` for `204`+`QBT_SID_8080` auth, `throttle`, normal/alt `limit`, container-`TZ` `Europe/Berlin` scheduler auto-activation, and post-mutation `check-connection.sh` pass).

**Goal:** Give users instant, one-click global throttling and scheduled quiet hours from the Menu Bar, Dashboard, and CLI.

**Implemented Design:**
- **One-click Turtle Mode (`⇧⌘T`):** Interactive Turtle Mode pill in the Dashboard Transfers header, Menu Bar popover, Settings → Transfers, and app-wide `VPN & Transfers` menu (`⇧⌘T`), synced cleanly via `sync/maindata` (`use_alt_speed_limits`) and `transfer/speedLimitsMode`.
- **Global normal & alternative speed caps + quiet-hours scheduler:** Dedicated **Settings → Transfers** tab edits `dl_limit`, `up_limit`, `alt_dl_limit`, `alt_up_limit`, `scheduler_enabled`, paired `schedule_from_hour`/`schedule_from_min`, `schedule_to_hour`/`schedule_to_min`, and `scheduler_days` strictly via live allowlisted `app/setPreferences` patches (never mutating `qBittorrent.conf` offline or touching `QBT_SETTINGS`), displaying the container's active `TZ` and warning when both Turtle caps are `0` (unlimited).
- **CLI parity (`lib/stack_cli.py`):** Added fail-closed `gluetun-stack torrent throttle [on|off|toggle|status]`, `gluetun-stack torrent limit [--down KIB] [--up KIB] [--alt] [--hash PREFIX...]`, and `gluetun-stack torrent schedule [on|off|status] [--from HH:MM] [--to HH:MM] [--days ...]`.

---

### Categories, Tags, Auto-TMM & Safe Relocate

**Goal:** Replace the raw one-off `--subfolder` field with persistent qBittorrent Categories, Tags, Automatic Torrent Management (Auto-TMM), and safe folder relocation.

**Rationale:**
- Currently adding a torrent only offers an unstructured `Subfolder (optional)` text field with no memory, no filtering, and no way to move files after a torrent has been added.
- Power users organize transfers into categories (`Anime`, `Linux ISOs`, `Movies`, `Books`) and tags, filter active lists by category, and relocate completed downloads without breaking seeding.

**Proposed Design:**
- Wire qBittorrent's `torrents/categories`, `createCategory`/`editCategory`/`removeCategories`, `setCategory`, `torrents/tags`, `addTags`/`removeTags`, `setAutoManagement`, and `setLocation`.
- Upgrade `AddTorrentSheetView` and `gluetun-stack torrent add` with a Category picker (plus quick-create) and `--category` / `--tags`, add category/tag filter chips to the Transfer HUD, and add **Change Category / Move Folder** to the Torrent inspector.
- **Invariant fit:** Strictly validate all category save paths and `setLocation` destinations relative to `/downloads` (same boundary as `--subfolder`) so paths can never escape into `/config` or container system paths.

---

### [x] Seeding Governance (Share Ratio & Seeding-Time Limits)

**Status:** Implemented (offline verified with Swift tests, Podman + Docker fake-engine tests, `ruff`, `shellcheck`, and Light/Dark SwiftUI snapshots; live verified on Colima Docker against qBittorrent `v5.3.1` / Web API `2.16.2` for global `max_ratio_act` 0/2/3 + `share_limits_mode` `MatchAny`/`MatchAll`, `--confirm-delete` refusal, and 6-param per-torrent `setShareLimits` persistence).

**Goal:** Automate seeding etiquette and SSD/upload hygiene via global defaults and per-torrent share limits.

**Implemented Design:**
- **Global seeding defaults (`Settings → Transfers` & `gluetun-stack torrent seeding-defaults`):** Manages `max_ratio_enabled`/`max_ratio`, `max_seeding_time_enabled`/`max_seeding_time` (with `24h`/`72h`/`7d`/`14d`/`30d` presets), `max_inactive_seeding_time_enabled`/`max_inactive_seeding_time`, `share_limits_mode` (`MatchAny`/`MatchAll`), and exact upstream `max_ratio_act` mapping (`0=Stop`, `1=Remove`, `2=EnableSuperSeeding`, `3=RemoveWithContent`).
- **Per-torrent & bulk overrides (Inspector & `gluetun-stack torrent share-limits`):** Always transmits all six parameters required by qBittorrent v5.2+ (`hashes`, `ratioLimit`, `seedingTimeLimit`, `inactiveSeedingTimeLimit`, `shareLimitAction`, `shareLimitsMode`) while preserving untouched fields on partial CLI updates and supporting bulk multi-select application in the macOS Inspector.
- **Safety & private-tracker guardrails:** Selecting `RemoveWithContent` requires explicit confirmation in both the UI confirmation dialog and CLI (`--confirm-delete`), and non-blocking Hit-and-Run warnings surface whenever `TRACKER_MODE=private` is active with early stop limits.

---

### [x] Swarm & Tracker Health Inspector, Incremental Sync & Disk Guardrails

**Status:** Implemented (offline verified with Swift tests, Podman + Docker fake-engine tests, `ruff`, `shellcheck`, and Light/Dark SwiftUI snapshots; live verified on Colima Docker against qBittorrent `v5.3.1` / Web API `2.16.2` with official Debian netinst torrent for `sync/maindata`, `torrents/trackers`, `sync/torrentPeers` with `μTP`/country flags, `reannounce`, `recheck`, `setForceStart`, `topPrio` `200`/`409`, and `0600` private-passkey-warned `export`; physical external-drive unmount/remount remains a manual check).

**Goal:** Diagnose stalled torrents, verify end-to-end NAT-PMP peer reachability, and guard against low disk space or unplugged external drives—without ever opening the browser Web UI.

**Implemented Design:**
- **Incremental `sync/maindata` & live health strip:** `MaindataSyncReducer` replaces separate `transfer/info` + `torrents/info` polling with `GET /api/v2/sync/maindata?rid=N`, decoding `connection_status`, `free_space_on_disk`, `dht_nodes`, `use_alt_speed_limits`, `alltime_dl`/`alltime_ul`, `global_ratio`, `queueing`, and full swarm/share-limit fields. Surfaces a mode-aware `Incoming OK` / `Firewalled` / `No Port Forward` pill inline in the Dashboard **VPN Port** cell and a compact Transfers footer strip (`Free space · DHT · Session ↓/↑ · All-time ↓/↑ · Ratio`).
- **4-tab Inspector (`General`, `Files`, `Trackers`, `Swarm`) + repair/queue/export:** Parses v5.2+ tracker statuses (`0..6`), adds `Add Trackers` (validated URL schemes + private-torrent/private-mode warnings), polls `sync/torrentPeers` strictly while the **Swarm** tab is active (flagging `E` encrypted / `I` incoming / `uTP` with country flags), and adds `Force Reannounce`, `Force Recheck`, `Force Start`, queue ordering (`topPrio`/`increasePrio`/`decreasePrio`/`bottomPrio` with friendly `409` feedback when queueing is off), `Copy Magnet Link`, and safe `Export .torrent` (20 MiB cap, `0600` atomic write, private-passkey warning) in both UI and CLI (`reannounce`, `recheck`, `export`).
- **HUD search, sort, `Issues` filter & multi-select:** Adds Search (`⌘F`), Sort menu (Added, Name, Progress, Speed, Ratio, Size, ETA, Queue #), `Issues` filter pill (UI + `torrent list --filter issues`), and first-class multi-select (`Click`, `⌘`-click, `⇧`-click, `⌘A`, `↑`/`↓`/`⇧↑`/`⇧↓`, `Esc`) with an inline Bulk Action Bar and Multi-Selection Bulk Inspector mode.
- **Disk, queueing & external drive guardrails (`DiskGuardManager`):** Tracks `min(host, container)` free space, offers opt-in **Low-Disk Safety Pause** (default warn `< 10 GiB`, pause active downloads `< 5 GiB`, `+2 GiB` recovery hysteresis, manual *Resume Paused*), detects detached external volumes via `NSWorkspace` mount/unmount + `st_dev`/volume UUID (pausing downloads and guiding `Reconnect → Restart VPN → Recheck`), and exposes live queueing presets + `preallocate_all` in **Settings → Transfers**.

---

### Batch & Season-Pack File Tree, Partial Streaming, Play in IINA & CRC32 Check

**Goal:** Make large multi-season anime packs and multi-file torrents effortless to navigate, selectively download, stream sequentially, and play natively on macOS.

**Rationale:**
- Anime season/complete-series batches often span 100–300 GB with nested subfolders (`Season 01/`, `Season 02/`, `SPs/`, `NCOP_NCED/`, `Fonts/`, `Extras/`) and 50–200 `.mkv` files. Today `AddTorrentSheetView` and `TorrentDetailsSheetView` show only a flat list with binary skip/keep toggles and a single `Reveal in Finder` button.
- Because [`qBittorrent.conf`](../qbittorrent/defaults/qBittorrent.conf) already sets `Session\AddExtensionToIncompleteFiles=true` (`.!qB`), individual completed episodes inside a still-downloading batch are immediately distinguishable and ready to play.
- **IINA** (mpv + libass) is the standard macOS player for `.mkv` anime with styled ASS/SSA subtitles, and fansub releases commonly embed an 8-hex `[CRC32]` checksum in filenames.

**Proposed Design:**
- **Collapsible folder tree & filter:** Group torrent files into expandable `DisclosureGroup` folders with folder-level tri-state checkboxes, a text/regex filter (e.g., `S01`, exclude `NCOP`/`CM`/`PV`), and live selected-size vs. free-space summary (`Selected: 14.2 GB of 128 GB · 210 GB free`).
- **4-level priority & episode streaming preset:** Upgrade file priorities from binary on/off to `Skip` / `Normal` / `High` / `Max` (`0`/`1`/`6`/`7`), and offer an **Episode Streaming** preset combining `Sequential Download` + `Prioritize First & Last Pieces` (essential so `.mkv` headers, chapters, and attached subtitle fonts arrive first).
- **One-click Play in IINA / Default Player:** Add a direct **Play** action on completed torrents *and* on individual completed `.mkv`/media files inside an active batch (automatically targeting IINA when installed or the user's configured player).
- **Optional host-side fansub CRC32 verification:** Verify `[8-HEX]` filename checksums on the host from the file inspector to catch corrupted downloads offline.

---

### VPN-Contained RSS Auto-Downloader & Nyaa.si Seasonal Builder

**Goal:** Automate weekly anime simulcasts and recurring torrent feeds 100% inside Gluetun's VPN tunnel with a human-friendly rule builder.

**Rationale:**
- Nyaa.si exposes live RSS feeds for any search query, category, and trust level (`https://nyaa.si/?page=rss&q=...&c=1_2&f=2`), and is frequently blocked or throttled by ISPs.
- qBittorrent's native RSS reader and auto-download engine (`api/v2/rss/*`) fetches feeds directly through Gluetun's WireGuard tunnel with `Session\SSRFMitigation=true`, preventing real-IP leaks—but configuring qBittorrent's raw regex rules in the browser Web UI is notoriously error-prone.

**Proposed Design:**
- Build a guided **RSS & Seasonal Show Subscription** UI (plus `gluetun-stack torrent rss` CLI) backed directly by qBittorrent's `api/v2/rss/*` endpoints (`addFeed`, `items`, `setRule`, `matchingArticles`, `refreshItem`).
- Include a **Nyaa.si Feed Builder** (category `Anime - English` / `Non-English` / `Raw`, `Trusted Only` filter) and structured rule presets (show title, release group such as `SubsPlease`/`Erai-raws`/`Ember`/`Judas`, resolution `1080p`/`720p`, exclude terms like `HEVC`/`batch`/`v0`, smart episode deduplication for `v2` repacks, target category/folder).
- Always show a live **Dry-Run Match Preview** (`matchingArticles`) before saving, enforce HTTPS feed URLs, and preserve `AutoRun` disabled.

---

### Safe VPN-Proxied Nyaa.si XML Search

**Goal:** Enable private, fail-closed Nyaa.si search and one-click torrent adding from the CLI and macOS app without installing untrusted Python plugins inside containers.

**Rationale:**
- Users searching Nyaa.si in a regular browser either leak their real IP or hit ISP blocks unless they configure a separate proxied browser profile.
- Unlike HTML scrapers, Nyaa.si's public `?page=rss` XML endpoint directly returns structured `<nyaa:seeders>`, `<nyaa:leechers>`, `<nyaa:size>`, `<nyaa:infoHash>`, `<nyaa:trusted>`, `<nyaa:remake>`, and `<nyaa:category>` fields.

**Proposed Design:**
- Add a stdlib-only host XML client (`gluetun-stack nyaa search QUERY [--category ...] [--trusted] [--sort seeders|date|size] [--json]` and an optional in-app search sheet) that routes **exclusively through the verified `vpn-proxy` (`127.0.0.1:<port>`)** and refuses to run unless the stack and proxy are verified healthy.
- Support filtering by trusted status, seeders, resolution, and size, with one-click send to `AddTorrentSheetView` / `gluetun-stack torrent add` (constructing the verified `magnet:` URI from `<nyaa:infoHash>` and sanitized title—never executing remote scripts or touching Gluetun's namespace).

---

### [x] Native macOS Dashboard & Transfer HUD UX Polish

**Status:** Implemented (offline verified with Swift tests, Light/Dark SwiftUI snapshots across Dashboard, 4-tab/Multi-Select Inspector, Transfers Settings, 4-step Stepper, and Frosted Drop Overlay; interactive Dock progress bar and macOS notification button click-through in a packaged `.app` remain manual live checks).

**Goal:** Elevate `Gluetun Stack.app` from a fixed-size control panel into a crisp, keyboard-friendly native macOS client.

**Implemented Design:**
- **Resizable Dashboard + native `.inspector` + unified `Settings`:** Switched the Dashboard to `.defaultSize(width: 780, height: 660)` with `.windowResizability(.contentMinSize)`, replaced modal torrent-detail sheets with a collapsible native `.inspector` side panel (supporting single-select and multi-select bulk mode), and unified `Settings` onto a single `SettingsViewModel` in macOS's native `Settings` window (`openSettings`, with a new 6th **Transfers** tab).
- **Decluttered rows, multi-aware context menus & shortcuts:** Secondary row actions reveal cleanly on hover/selection; double-click plays/reveals completed torrents or inspects incomplete ones; right-click `.contextMenu` adapts to single vs. multi-selection; `Pause All`/`Resume All` collapses into one context-aware button plus a `⋯` overflow menu; added collision-free shortcuts (`⌘O`, `⇧⌘O`, `⌘F`, `Space`, `⌘V`, `⌘I`, `⌘A`, `⌘⌫`, `⇧⌘T`, `⌘R`, `⇧⌘R`, `⌘L`, `⌘,`).
- **Live visual telemetry (in-memory only):** Added `SpeedSparklineView` (150-sample 5-minute in-memory download/upload ring buffer with dashed cap indicator), made the Dashboard **VPN Exit** and **Port / Mode** cells directly interactive (country picker popover & mode switch menu), and added toggleable country flags (`CountryFlagLookup`, enabled by default).
- **Inline 4-step operation stepper (`OperationProgressTracker`):** Displays live stage progress (`Prepare/Wake VM` → `WireGuard Tunnel` → `Port Forward`/`Tunnel Binding`/`Proxy Guard` → `Leak Verification`) with elapsed timer and stage-specific failure hints during Start, Reconnect, and Image Upgrade while keeping raw Activity Log collapsed unless an error occurs (`⌘L`).
- **Native macOS delight details:** Attached `Reveal in Finder` and `Play` actions (`UNNotificationCategory` + `UNUserNotificationCenterDelegate` with `DownloadPathMapper.validateContainedHostURL` containment re-check) to download-complete notifications, added a throttled aggregate **Dock Progress Bar** (`DockProgressController`, enabled by default and toggleable in Settings → Transfers), and added `FrostedDropOverlayView` on both Dashboard and Menu Bar drag-and-drop targets.

---

## Research First, Then Dedicated UI/UX Planning

### [x] Private Tracker Support

**Status:** Implemented (offline verified on Podman + Docker fake engines, Swift tests, `ruff`, and `shellcheck`; live `public -> private -> public` switching on Colima Docker remains a manual check).

**Goal:** Safely support users on private trackers—where Proton's NAT-PMP port forwarding is especially valuable—without weakening kill-switch guarantees or risking accidental tracker rule violations.

**Implemented Design:**
- **Binary strict `TRACKER_MODE=public|private` (default `public`):** Extracted `trackers-sync` out of `compose.yaml` / `compose.{docker,podman}.yaml` into `compose.trackers.yaml` / `compose.trackers.{docker,podman}.yaml`, layered only when `STACK_PROFILE=full` and `TRACKER_MODE=public`.
- **Enforced private-mode invariants (`qBittorrent.conf` + live Web API + stray container sweep):** Rejects any stray `trackers-sync` container (`1`), requires `AddTrackersEnabled=false`, empty `AdditionalTrackers`, disabled/empty `AddTrackersFromURLEnabled` / `AdditionalTrackersURL` and absent/empty `data/additional_trackers_from_url.txt`, `DHTEnabled=false`, `PeXEnabled=false`, `LSDEnabled=false`, `AnonymousModeEnabled=false`, and `Encryption` in `{0, 1}` (sets `0` on switch; rejects `2`). Legacy `[Preferences]` keys are checked and cleaned on switch.
- **Safe mode transitions & rollback:** `start-stack.sh` fails closed on `.env` vs. `qBittorrent.conf` drift. Stopped switches use `gluetun-stack config set --tracker-mode <mode>` (atomic `qbt_sync_tracker_mode` under `lifecycle.guard`); live switches use `gluetun-stack reconnect --tracker-mode <mode>` (snapshots and rolls back both `.env` and `qBittorrent.conf` on failure/cancel, reports loaded torrent count warnings).
- **Non-blocking mismatch warnings & reminders:** `gluetun-stack torrent add` and `Gluetun Stack.app` (`TorrentInputParser.swift` / `AddTorrentSheetView`) inspect `info.private == 1` to warn on mode mismatches; `upgrade-images` and Settings → Runtime show a private-tracker client-whitelist reminder.
- **`Gluetun Stack.app` surfaces:** Setup Wizard Step 4 selector, Dashboard `Private Trackers` capsule badge, subtle Menu Bar `Private Trackers` pill (no switcher in Menu Bar), Settings → General segmented control + confirmation sheet (with loaded-torrent warning and revert on cancel), and dynamic Settings → Security enforced protections list.

---

### Built-In Fail-Closed XDCC Downloader (`gluetun-stack xdcc`)

**Goal:** Provide a turnkey, leak-proof macOS CLI (and optional Dashboard Transfers integration) for searching and downloading anime/files via IRC XDCC strictly over the verified `vpn-proxy` tunnel.

**Rationale:**
- XDCC on IRC networks (such as Rizon `#subsplease` / `#nibl`) remains a major distribution channel for anime with fast single-stream speeds and no BitTorrent ratio/seeding requirements, yet macOS tooling is fragmented (HexChat is unmaintained, and configuring WeeChat/Irssi so neither IRC nor DCC can leak your real IP is error-prone).
- [`gluetun/proxy-guard.py`](../gluetun/proxy-guard.py) already permits arbitrary public TCP ports (`1..65535`) on `CONNECT` while rejecting loopback, RFC1918, CGNAT, link-local, ULA, and local-domain targets—meaning **Active DCC SEND** (where the client connects outbound to the bot's public IPv4 + high TCP port) tunnels cleanly through `vpn-proxy`, and `proxy-guard.py` automatically blocks malicious bots attempting loopback/LAN SSRF via forged `DCC SEND` targets.

**Why Research & Security Spec Come First:**
- Verify Gluetun's internal `:8889` HTTP proxy permits `CONNECT` to IRC TLS (`6697`) and high ephemeral DCC ports without extra flags or timeouts.
- Validate IRC keepalive cadence against `RELAY_IDLE_TIMEOUT_SECONDS = 300.0` in [`gluetun/proxy-guard.py`](../gluetun/proxy-guard.py) so long XDCC bot queue waits never drop silently.
- Specify strict Active-DCC-only protocol handling:
  - Refuse Passive / Reverse DCC (never open an inbound listener or advertise any host IP).
  - Require TLS (`6697`) by default (plaintext only with explicit opt-in flag and warning).
  - Enforce strict filename sanitization on bot-supplied DCC filenames (basename only; reject/strip path traversal `../`, leading dots, NUL/control characters, and overwrite collisions).
  - Support `DCC64` (8-byte ACKs for files > 4 GiB), `DCC RESUME` for interrupted downloads, batch ranges (`#1234-1245`), atomic `.part` files inside `DOWNLOADS_PATH`, and optional fansub `[CRC32]` verification.
  - Query public XDCC pack indexes (e.g., SubsPlease XDCC JSON API / NIBL API) exclusively through verified `vpn-proxy` with bounded response sizes.

**Dedicated UI/UX Planning Needed (after research):**
- CLI workflow (`gluetun-stack xdcc search`, `xdcc get`, `xdcc status`, `--check`, `--json`) sharing the exact same fail-closed gate as `gluetun-stack run` and `gluetun-stack torrent`.
- Optional integration into the Dashboard **Transfers** list so active torrents and XDCC transfers appear side-by-side under one kill-switched roof.

---

## Intentionally Out of Scope / Anti-Patterns

Proposals explicitly rejected to protect the stack's security model and signal-to-noise ratio:

- **Built-in qBittorrent Python Search Plugins (`api/v2/search/*`):** Executes untrusted third-party Python scripts inside the `qbittorrent` container (which shares Gluetun's network namespace where `WebUI\LocalHostAuth=false` is enabled, and runs a minimal read-only `qbittorrent-nox` image). Search integrations belong on the host or in isolated containers routed strictly through `vpn-proxy` (see [Safe VPN-Proxied Nyaa.si XML Search](#safe-vpn-proxied-nyaasi-xml-search)).
- **Container-Side `AutoRun` (`AutoRun\enabled` / `OnTorrentAdded`):** Turns Web API access into code execution inside Gluetun's namespace. Post-download automation must run strictly on the host from operator-owned config (see [Safe Host-Side Completion Hooks & Notification Channels](#safe-host-side-completion-hooks--notification-channels)).
- **Peer IP Blocklists:** Widely regarded as low-value security theater behind a VPN (monitoring IPs rotate constantly) while causing false-positive peer drops and maintenance noise.
- **Passive / Reverse DCC Enabled by Default:** Requires opening an inbound listener and advertising an IP address over IRC, risking host LAN IP disclosure or port conflicts with Proton's single NAT-PMP forwarded port.
