# Proposed Features & Roadmap

A working backlog of proposed enhancements for `gluetun-stack` (CLI, container stack, host monitor, and `Gluetun Stack.app`). Each feature is designed to be selected, planned, implemented, and verified iteratively while preserving the repository's fail-closed security invariants ([`docs/architecture.md`](architecture.md), [`AGENTS.md`](../AGENTS.md)).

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
| [Smart Sleep Prevention, Auto-Stop When Done & Battery Guard](#smart-sleep-prevention-auto-stop-when-done--battery-guard) | Reliability & macOS UX | Short spec + verification plan | Proposed |
| [macOS Shortcuts, App Intents & Focus Mode Triggers](#macos-shortcuts-app-intents--focus-mode-triggers) | macOS Automation | Short spec + verification plan | Proposed |
| [Safe Host-Side Completion Hooks & Notification Channels](#safe-host-side-completion-hooks--notification-channels) | Automation & Security | Short spec + verification plan | Proposed |
| [Proton WireGuard Config Preflight, City Selection & WireGuard MTU Tuning](#proton-wireguard-config-preflight-city-selection--wireguard-mtu-tuning) | VPN & Networking | Short spec + verification plan | Proposed |
| [Opt-In Gluetun DNS Content Blocking & DoT Upstream Presets](#opt-in-gluetun-dns-content-blocking--dot-upstream-presets) | Networking & Privacy | Short spec + verification plan | Proposed |
| [Guarded SOCKS5h Listener, Zero-URL Proxy Telemetry & External Client Audit](#guarded-socks5h-listener-zero-url-proxy-telemetry--external-client-audit) | Networking & XDCC | Short spec + security verification plan | Proposed |
| [Secret-Safe Backup/Restore, Image Pruning & Media-Stack Operations](#secret-safe-backuprestore-image-pruning--media-stack-operations) | Operations & Media | Short spec + verification plan | Proposed |
| [Global Bandwidth Controls, Turtle Mode & Speed Scheduler](#global-bandwidth-controls-turtle-mode--speed-scheduler) | Torrenting & UX | `/grill-me` + visual draft | Proposed |
| [Categories, Tags, Auto-TMM & Safe Relocate](#categories-tags-auto-tmm--safe-relocate) | Torrenting & UX | `/grill-me` + visual draft | Proposed |
| [Seeding Governance (Share Ratio & Seeding-Time Limits)](#seeding-governance-share-ratio--seeding-time-limits) | Torrenting & Privacy | `/grill-me` (pairs with Private Trackers) | Proposed |
| [Swarm & Tracker Health Inspector, Incremental Sync & Disk Guardrails](#swarm--tracker-health-inspector-incremental-sync--disk-guardrails) | Torrenting & Observability | `/grill-me` + visual draft | Proposed |
| [Batch & Season-Pack File Tree, Partial Streaming, Play in IINA & CRC32 Check](#batch--season-pack-file-tree-partial-streaming-play-in-iina--crc32-check) | Anime & Torrenting UX | `/grill-me` + visual draft | Proposed |
| [VPN-Contained RSS Auto-Downloader & Nyaa.si Seasonal Builder](#vpn-contained-rss-auto-downloader--nyaasi-seasonal-builder) | Anime & Automation | `/grill-me` + visual draft | Proposed |
| [Safe VPN-Proxied Nyaa.si XML Search](#safe-vpn-proxied-nyaasi-xml-search) | Anime & Proxy | Short spec + `/grill-me` | Proposed |
| [Native macOS Dashboard & Transfer HUD UX Polish](#native-macos-dashboard--transfer-hud-ux-polish) | macOS App UX | `/grill-me` + visual draft | Proposed |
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
  - Added [`compose.vpn-only.yaml`](../compose.vpn-only.yaml) (security parity with `compose.yaml` enforced by `tests/test_compose.py`), omitting `qbittorrent`, `trackers-sync`, `DOWNLOADS_PATH`, and port `8080` while keeping full Gluetun firewall, DoT, proxy, and egress verification.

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

### Smart Sleep Prevention, Auto-Stop When Done & Battery Guard

**Goal:** Prevent MacBook idle sleep from stalling overnight downloads while automatically releasing sleep assertions—and optionally stopping the VPN—as soon as downloads finish.

**Rationale:**
- MacBooks enter idle sleep after 10–15 minutes of inactivity, suspending Colima, Docker Desktop, or Podman VM networking and stalling large transfers.
- Leaving sleep disabled or the VPN running indefinitely after transfers finish drains battery and wastes resources.

**Proposed Design:**
- Hold a native macOS `ProcessInfo.processInfo.beginActivity(options: .idleSystemSleepDisabled, reason: ...)` assertion in `Gluetun Stack.app` strictly while `activeDownloadingCount > 0` (optionally configurable to also cover seeding), releasing it immediately once downloads finish, pause, or the VPN stops.
- Add a battery-source guard (e.g., release the sleep assertion or warn when running on battery below a configurable threshold such as 20%).
- Add a one-shot **"Stop VPN When Downloads Finish"** toggle in the Menu Bar popover and Dashboard that triggers standard verified `stopStack()` teardown (with a brief grace window so final tracker stop announces complete cleanly) and cancels automatically if another torrent is queued or the toggle is turned off.

---

### macOS Shortcuts, App Intents & Focus Mode Triggers

**Goal:** Expose core VPN and torrent controls as first-class macOS Shortcuts actions so users can automate workflows without shell scripts.

**Rationale:**
- Today automation requires invoking `gluetun-stack` from Terminal, Raycast, or custom shell wrappers.
- Native `AppIntents` unlock Spotlight actions, Apple Shortcuts, and **Focus Mode** automations (for example, automatically enabling Turtle Mode when entering a "Work" or "Meeting" Focus, or stopping the VPN when joining a specific network).

**Proposed Design:**
- Expose `AppIntents` backed by the same fail-closed controller/CLI operations: `Start VPN`, `Stop VPN`, `Rotate VPN Exit IP`, `Switch VPN Country`, `Toggle Turtle Mode`, `Add Magnet/Torrent`, and `Get VPN Status & Exit IP`.
- Preserve all fail-closed boundaries (never bypass verification or silently auto-delete files).

---

### Safe Host-Side Completion Hooks & Notification Channels

**Goal:** Let users trigger post-download actions (push notifications, Finder tags, or custom scripts) without weakening qBittorrent's container security boundary.

**Rationale:**
- `QBT_SETTINGS` intentionally forbids qBittorrent's `AutoRun\enabled` and `AutoRun\OnTorrentAdded\Enabled` because enabling them turns Web API access into code execution inside the container sharing Gluetun's network namespace.
- Users still legitimately want push notifications (e.g., ntfy, Pushover, Discord webhook), Finder tagging, or local post-processing scripts when a download finishes.

**Proposed Design:**
- Mirror the existing host-side `MONITOR_ALERT_COMMAND` design: run completion hooks strictly on the **macOS host outside containers**, driven by `Gluetun Stack.app` or a host CLI watcher (`gluetun-stack torrent watch-events`).
- Store hook configuration exclusively in host-owned `.env` / app preferences so neither qBittorrent nor any Web API client can arm or alter executed commands.
- Enforce bounded timeouts/output limits, pass sanitized metadata (hash, name, category, verified host path inside `DOWNLOADS_PATH`), and offer built-in zero-shell options (Finder tags and redacted webhook notifications).

---

### Proton WireGuard Config Preflight, City Selection & WireGuard MTU Tuning

**Goal:** Eliminate common Proton WireGuard setup pitfalls and give power users finer control over exit latency and VM tunnel reliability.

**Rationale:**
- Proton ties features like **NAT-PMP (Port Forwarding)**, **NetShield**, and **Moderate NAT** to the generated WireGuard key pair and records them in `.conf` comment headers. Today `gluetun-stack wireguard-key` extracts only `PrivateKey`, so importing a key generated without NAT-PMP only surfaces 60–180 seconds later as a startup timeout.
- Gluetun's Proton catalog (`state/servers/protonvpn.json`) already includes cities and server hostnames (`SERVER_CITIES`, `SERVER_HOSTNAMES`), but selection currently stops at `SERVER_COUNTRIES`.
- On macOS Linux VMs (Colima/VZ/Podman `gvproxy`) over PPPoE, cellular hotspots, or hotel Wi-Fi, default WireGuard MTU can cause stalled TLS handshakes or sluggish peer transfers.

**Proposed Design:**
- **`.conf` metadata preflight:** Parse Proton comment headers during `gluetun-stack wireguard-key` and Setup Wizard import (without persisting secret metadata) and warn immediately if `NAT-PMP` is absent while `port-forwarding` mode is selected.
- **City / hostname controls:** Add optional city drill-down (`SERVER_CITIES`) and per-server exclusion/pinning in CLI (`--cities`) and the country picker so users can target nearby low-latency cities or skip a congested exit when rotating IP.
- **Validated `WIREGUARD_MTU`:** Expose an opt-in, range-validated `WIREGUARD_MTU` setting (e.g., `1280`–`1420`) in `.env`, `gluetun-stack config`, and **Settings → VPN**, verified by `check-connection.sh` when set.

---

### Opt-In Gluetun DNS Content Blocking & DoT Upstream Presets

**Goal:** Let users enable ad/tracker/surveillance DNS filtering and choose preferred DoT resolvers—especially valuable when sharing the tunnel via `VPN_PROXY_ENABLED=1` or `STACK_PROFILE=vpn-only`.

**Rationale:**
- [`compose.yaml`](../compose.yaml) currently hardcodes `DNS_UPSTREAM_RESOLVERS: cloudflare,quad9` and `BLOCK_MALICIOUS: "on"`, leaving Gluetun's built-in `BLOCK_ADS` and `BLOCK_SURVEILLANCE` lists and alternative DoT upstreams (`mullvad`, `quad9`, `adguard`, `libredns`, etc.) unused.
- With the shared VPN proxy and `vpn-only` profile now supporting general web/CLI traffic, DNS-level ad and tracker blocking improves privacy across every proxied host app and container.

**Proposed Design:**
- Expose opt-in `DNS_BLOCK_ADS`, `DNS_BLOCK_SURVEILLANCE`, and allowlisted `DNS_UPSTREAM_RESOLVERS` presets via `.env`, `gluetun-stack config`, and **Settings → Security / VPN**.
- Keep `DNS_UPSTREAM_RESOLVER_TYPE=dot`, `DNS_UPSTREAM_IPV6=off`, `BLOCK_MALICIOUS=on`, and DNS-rebinding protection strictly mandatory in [`check-connection.sh`](../check-connection.sh).
- Verify in offline and live tests that optional blocklists do not break `IP_CHECK_URL` or public tracker sync.

---

### Guarded SOCKS5h Listener, Zero-URL Proxy Telemetry & External Client Audit

**Goal:** Extend `vpn-proxy` to safely serve SOCKS5h clients (including IRC/XDCC clients and SSH), expose privacy-preserving activity telemetry, and audit external containers on `gluetun-vpn-clients`.

**Rationale:**
- Many macOS tools—especially IRC/XDCC clients (**WeeChat**, **Irssi**, **Halloy**, **Textual**, **xdcc-dl**), `ssh -o ProxyCommand`, Telegram, and certain browser extensions—natively expect **SOCKS5 with remote DNS (`socks5h`)** rather than authenticated HTTP `CONNECT`.
- Today `vpn-proxy` runs silently (`HTTPPROXY_LOG=off`), so users have no visibility into whether host apps or containers are actively tunneling traffic before rotating the exit IP or stopping the stack.
- External containers attached to `gluetun-vpn-clients` could accidentally remain attached to a second, non-internal Docker/Podman bridge network that leaks traffic outside the VPN.

**Proposed Design:**
- **Guarded SOCKS5h inside isolated `vpn-proxy`:** Add an opt-in RFC 1929 username/password-authenticated SOCKS5h listener in [`gluetun/proxy-guard.py`](../gluetun/proxy-guard.py) (published loopback-only) that enforces the exact same loopback/RFC1918/CGNAT/link-local/ULA/single-label SSRF blocklist and tunnels upstream over `CONNECT` to Gluetun's internal `:8889` HTTP proxy—keeping Gluetun's own `SOCKS5_ENABLED=off` and DNS-rebinding protection untouched.
- **Zero-URL metadata telemetry:** Expose aggregate counters only (active connections, bytes relayed, blocked SSRF attempts—never logging destination hostnames, URLs, or credentials) for `gluetun-stack proxy status` and the Dashboard/Menu Bar.
- **External container audit (`gluetun-stack proxy clients`):** List containers attached to `gluetun-vpn-clients` and flag any that also attach to Gluetun's namespace or a non-internal network with an internet route.
- **Leak-proof IRC/XDCC client guide:** Document fail-closed SOCKS5h configuration in [`docs/clients.md`](clients.md) (TLS `6697`, proxying both IRC and Active DCC sockets, disabling Passive DCC to prevent LAN IP leaks, and keeping IRC `PING` intervals below `RELAY_IDLE_TIMEOUT_SECONDS`).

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
- **`gluetun-stack prune-images` (and post-upgrade prompt):** After a newly upgraded stack passes live verification, offer a scoped cleanup removing only dangling/superseded `gluetun-stack` images without touching unrelated containers or user volumes.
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

**Status:** Implemented (offline verified on Podman + Docker fake engines, Swift tests, `ruff`, and `shellcheck`; live qBittorrent `/watch` import and VueTorrent browser render remain manual checks; see [`docs/clients.md`](clients.md)).

**Goal:** Pair native macOS ergonomics with scriptable CLI/automation workflows and documented third-party Web API options.

**Implemented Design:**
- **CLI subcommands (`gluetun-stack torrent add|list|pause|resume|remove`):**
  - Fail-closed gate matching `gluetun-stack run` (`STACK_PROFILE=full`, live monitored `running` + `ready`, `127.0.0.1:8080` listening, optional `--check`), reading mode-`0600` `secrets/qbt_webui_password` shared with `Gluetun Stack.app` and stopping after a single auth failure to avoid IP bans.
  - Direct stdlib loopback HTTP client (`QbtLoopbackClient`, ignoring proxies and redirects) supporting qBittorrent v4/v5 endpoints, magnet & `.torrent` validation matching `TorrentInputParser.swift`, stdin `-`, `--paused`, `--subfolder`, `--filter`, `--json`, unique hash prefix resolution, and safe `remove` (keeps files unless `--delete-files`, refuses `--all`).
- **Opt-in Watch Folder (`TORRENT_WATCH_PATH`):**
  - Opt-in [`compose.watch.yaml`](../compose.watch.yaml) overlay layered in `full` profile only; validates separation from stack code/state/protected directories and `DOWNLOADS_PATH`; atomically syncs `watched_folders.json` after stopping qBittorrent on start; exposed in `gluetun-stack config`, `diagnose` redaction (`<TORRENT_WATCH_PATH>`), and `Gluetun Stack.app` Settings → General.
- **Third-Party Client & Alternative Web UI Guide:**
  - Added [`docs/clients.md`](clients.md) covering CLI automation, Watch Folder deletion semantics + copy/staging workflows, `QBT_SETTINGS`-compatible Web API clients, and VueTorrent setup under `/config/vuetorrent` (verified with `qbt_config_problems()` tests).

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

### Global Bandwidth Controls, Turtle Mode & Speed Scheduler

**Goal:** Give users instant, one-click global throttling and scheduled quiet hours from the Menu Bar, Dashboard, and CLI.

**Rationale:**
- Today users can only cap *individual* torrents inside `TorrentDetailsSheetView`. There is no global speed cap and no fast way to stop qBittorrent from saturating home Wi-Fi or a hotspot during a video call.
- qBittorrent natively exposes `transfer/speedLimitsMode`, `transfer/toggleSpeedLimitsMode`, `transfer/setDownloadLimit`, `transfer/setUploadLimit`, and scheduler preferences (`alt_dl_limit`, `alt_up_limit`, `scheduler_enabled`, schedule hours/days).

**Proposed Design:**
- Add a one-click **Turtle Mode (Alternative Speed Limits)** toggle in the Menu Bar popover, Dashboard Transfers header, and keyboard shortcut (`⇧⌘T`), with a clear visual indicator when throttled.
- Add normal + alternative global speed caps and an optional schedule ("Full speed overnight, throttled during work hours") in Settings.
- Add `gluetun-stack torrent throttle on|off|status` and `gluetun-stack torrent limit --down KiB --up KiB`.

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

### Seeding Governance (Share Ratio & Seeding-Time Limits)

**Goal:** Automate seeding etiquette and SSD/upload hygiene via global defaults and per-torrent share limits.

**Rationale:**
- On MacBooks with finite SSD capacity and upload bandwidth, torrents otherwise seed indefinitely until manually removed—or get stopped too early on trackers with minimum seed-time expectations.
- Pairs directly with [Private Tracker Support](#private-tracker-support), where minimum seed-time policies prevent hit-and-run penalties while public torrents benefit from automatic stop-at-ratio caps.

**Proposed Design:**
- Expose qBittorrent's global seeding defaults (`max_ratio`, `max_seeding_time`, `max_inactive_seeding_time`, `max_ratio_act` — pause, remove keeping files, remove + delete files, or super-seeding) in Settings.
- Add per-torrent ratio and seeding-time overrides (`POST /api/v2/torrents/setShareLimits`) in the Torrent inspector and CLI (`gluetun-stack torrent share-limits <hash> --ratio R --time MIN`).

---

### Swarm & Tracker Health Inspector, Incremental Sync & Disk Guardrails

**Goal:** Diagnose stalled torrents, verify end-to-end NAT-PMP peer reachability, and guard against low disk space or unplugged external drives—without ever opening the browser Web UI.

**Rationale:**
- When a torrent stalls (`stalledDL`, `metaDL`, `missingFiles`, `error`), the current HUD cannot show *why* (dead trackers, 0 seeders, port-forwarding unreachable, or corrupt pieces).
- [`TorrentModels.swift`](../macos-app/Sources/GluetunStackCore/TorrentModels.swift) (`GlobalTransferInfo`) already decodes `connectionStatus` (`connected` / `firewalled` / `disconnected`), `dlInfoData`, and `upInfoData`, yet none of them are rendered in the UI. Surfacing `connectionStatus` provides live, end-to-end proof that Proton's NAT-PMP forwarded port is accepting incoming peer connections.
- Replacing separate `transfer/info` + `torrents/info` polls with incremental `GET /api/v2/sync/maindata?rid=N` cuts polling overhead and adds `free_space_on_disk`, `dht_nodes`, `use_alt_speed_limits`, `alltime_dl`/`alltime_ul`, and `global_ratio`.

**Proposed Design:**
- **Incremental `sync/maindata` & live health pills:** Display `Incoming OK` vs. `Firewalled` (`connectionStatus`), session + all-time totals, DHT node count, and live free disk space on the downloads volume.
- **Swarm, tracker & repair controls:** Decode `num_seeds`, `num_complete`, `num_leechs`, `num_incomplete`, `availability`, `magnet_uri`, and `priority`; add `Trackers & Swarm` inspector tabs (`torrents/trackers`, `torrents/peers` showing `E` encrypted / `I` incoming flags and country), plus actions for `Force Reannounce`, `Force Recheck`, `Add Trackers`, `Copy Magnet Link`, `Export .torrent` (`torrents/export`), queue ordering (`topPrio`/`increasePrio`/`decreasePrio`/`bottomPrio`), and `Force Start`.
- **HUD search, sort & bulk actions:** Add a search bar (`⌘F`), sort selector (Added, Name, Progress, Speed, Ratio, Size, ETA), an **Errored / Stalled** filter pill, and multi-select bulk pause/resume/category/remove.
- **Disk & drive guardrails:** Add an opt-in **Low-Disk Safety Pause** (warn at e.g. 10 GiB, pause active downloads below 5 GiB), detect detached external volumes at `DOWNLOADS_PATH` with an explicit recovery banner, and expose basic queueing/concurrency presets (`max_active_downloads`, `max_active_uploads`, `preallocate_all`) in Settings.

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

### Native macOS Dashboard & Transfer HUD UX Polish

**Goal:** Elevate `Gluetun Stack.app` from a fixed-size control panel into a crisp, keyboard-friendly native macOS client.

**Rationale:**
- Direct inspection of [`GluetunStackApp.swift`](../macos-app/Sources/GluetunStack/GluetunStackApp.swift), [`DashboardView.swift`](../macos-app/Sources/GluetunStackUI/DashboardView.swift), [`MenuBarView.swift`](../macos-app/Sources/GluetunStackUI/MenuBarView.swift), and [`TorrentHUDComponents.swift`](../macos-app/Sources/GluetunStackUI/TorrentHUDComponents.swift) highlights concrete daily friction points:
  - `.windowResizability(.contentSize)` locks the Dashboard size and forces modal sheets (`TorrentDetailsSheetView`) for inspecting every torrent.
  - `GluetunStackApp` and `DashboardViewModel` maintain two separate `SettingsViewModel` instances.
  - Every `TorrentRowView` permanently displays 4 action buttons on the right, crowding long filenames (such as fansub releases), while adjacent `⏸ All` and `▶ All` toolbar buttons invite misclicks.
  - Long startup/reconnect/upgrade waits (15–60s) show only a generic busy spinner unless raw `Activity Output` is expanded.

**Proposed Design:**
- **Resizable Dashboard + native `.inspector` side panel:** Allow free window resizing with sensible min bounds, replace the modal torrent-details sheet with a collapsible right-hand macOS `.inspector` pane for rapid clicking across transfers, and unify `Settings` onto one shared `SettingsViewModel` / window.
- **Decluttered rows, context menus & keyboard shortcuts:** Reveal secondary row actions on hover, add rich right-click `.contextMenu` (`Play`, `Reveal in Finder`, `Copy Magnet`, `Inspect…`, `Force Reannounce`, `Force Recheck`, `Change Category ▸`, `Queue to Top`, `Remove…`), support double-click, collapse `Pause All` / `Resume All` into a context-aware control or overflow menu, and add standard shortcuts (`⌘F`, `Space`, `⌘I`, `⌘O`, `⌘⌫`, `⇧⌘T`, `⇧⌘R`).
- **Live visual telemetry (in-memory only):** Add a subtle 5-minute download/upload speed sparkline in the Transfers header, make the Dashboard's **VPN Exit** and **Mode** detail cells clickable to open the quick country/mode popover directly, and optionally show country flags beside exit locations.
- **Inline 4-step operation stepper:** Show live stage progress (`Wake VM` → `WireGuard Tunnel` → `Port Forward` → `Leak Verification`) with elapsed time and stage-specific failure hints during start, reconnect, and image upgrade.
- **Native macOS delight details:** Attach `Reveal in Finder` and `Play` action buttons directly to `postDownloadCompleteNotification` (`UNNotificationCategory`), render an aggregate progress bar on the app's Dock icon while downloading, and replace the thin `isDropTargeted` border with a centered frosted drag-and-drop overlay clearly stating whether drops will add immediately or queue fail-closed until VPN verification passes.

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
