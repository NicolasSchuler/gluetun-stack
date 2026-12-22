# Packaging, CLI & macOS App Guide

`gluetun-stack` supports three first-class installation modes on macOS that all share the same underlying POSIX `sh` + stdlib Python 3.11+ verification engine:

1. **macOS Desktop App (`Gluetun Stack.app`)** — Apple Silicon (`arm64`), macOS 14+, distributed as a `.dmg` on GitHub Releases and via Homebrew Cask.
2. **Homebrew CLI (`gluetun-stack`)** — Apple Silicon & Intel macOS via a personal Homebrew tap (`depends_on "python3"`).
3. **Direct Git Checkout (`./start-stack.sh`, etc.)** — Single-directory checkout for operators who prefer `git diff` auditing before updating.

New here? Start with the [setup guide](getting-started.md) or [Use the Mac app](app.md). This page covers how the packages are built and laid out.

---

## Verify a download

Releases are built on GitHub from this repository. GitHub signs a statement for the `.dmg` and the `.tar.gz` that names the commit and the workflow that produced them. With the [GitHub CLI](https://cli.github.com), check the file you downloaded:

```sh
gh attestation verify ~/Downloads/Gluetun-Stack-X.Y.Z-arm64.dmg \
  --repo NicolasSchuler/gluetun-stack
```

`Verification succeeded!` means the file is exactly what that workflow built. It says nothing about whether the code is free of mistakes, or about the container images, which are downloaded separately. Without the GitHub CLI, compare the output of `shasum -a 256` with the `.sha256` file on the release page. That detects a damaged download, but not a replaced release.

---

## Code vs. State Directory Layout

Linux container VMs (Docker Desktop, Colima, and Podman machines) share `$HOME` by default—not `/Applications` or `/opt/homebrew`. Packaged installs therefore keep immutable code and user-owned state separate:

- **Packaged default state directory:** `~/.local/share/gluetun-stack` (overridable via `GLUETUN_STACK_HOME`, which must be an absolute, dedicated, non-symlink directory with no `:` characters; keep it under `$HOME` so macOS Linux VMs can bind-mount it by default).
- **Direct git checkout:** When invoking `./start-stack.sh`, `./stop-stack.sh`, etc. directly without `GLUETUN_STACK_HOME`, `state_dir` defaults to the checkout directory (100% backward compatible).
- **Verified read-only container assets:** In split mode, startup atomically stages `gluetun/control-server-auth.toml`, `gluetun/post-rules.txt`, `gluetun/proxy-guard.py`, and `qbittorrent/sync-trackers.sh` into `$state_dir/assets/` (outside Gluetun's writable `state/` mount), prunes unexpected files/links, verifies SHA-256 equality and the deny-all TOML policy, pins `STACK_ASSETS_DIR` / `STACK_STATE_DIR` in Compose, and verifies the resolved bind mounts and `read_only: true` flags in `compose config --format json`.
- **CLI + GUI interoperability:** Both the Homebrew CLI and `Gluetun Stack.app` default to `~/.local/share/gluetun-stack` and honor the same `.runtime.json`, `lifecycle.guard`, and `monitor.guard`. You can start/stop/inspect from Terminal and watch live status in the Menu Bar interchangeably. (Because the Compose project name `gluetun-stack` and `127.0.0.1:8080` are global per engine, only one stack instance runs per container engine at a time.)

---

## Unified `gluetun-stack` CLI

```sh
gluetun-stack init            # Interactive or --non-interactive first-run setup
gluetun-stack start           # Start and verify the stack
gluetun-stack stop            # Ordered teardown and verification
gluetun-stack check           # Run live verification (exit 0/1/2/3/4/5)
gluetun-stack self-test       # Test kill switch from a separate container
gluetun-stack history         # Show past checks, starts, stops, and alerts (`--verify` checks the records)
gluetun-stack alerts test     # Test safety-alert webhook delivery
gluetun-stack reconnect       # Rotate exit IP, switch country/city/mode, or apply settings live
gluetun-stack status --json   # Fast local status snapshot (--probe for live engine check)
gluetun-stack config get      # Inspect effective settings (use `config set`/`reset` to edit)
gluetun-stack countries       # List compatible Proton countries with privacy tiers & counts
gluetun-stack wireguard-key   # Inspect, check, or replace WireGuard PrivateKey from a .conf file
gluetun-stack runtime list    # Discover local Docker/Podman runtimes (`runtime select` to switch)
gluetun-stack compose logs    # Pinned Compose wrapper
gluetun-stack proxy status    # Inspect/export/rotate/audit shared VPN proxy (`url`, `env`, `clients`, `rotate-credentials`, `container-example`)
gluetun-stack run -- CMD      # Run a host command fail-closed through the verified shared VPN proxy (`--socks5` supported)
gluetun-stack torrent list    # Manage torrents fail-closed (`add`, `label`, `pause`, `resume`, `remove`, `watch-events`, `test-hooks`)
gluetun-stack qbt-password    # Set/rotate qBittorrent Web UI password (user: admin)
gluetun-stack diagnose        # Collect a redacted diagnostic bundle (`--check` for live verification)
gluetun-stack images          # Show local container images (`prune-images` removes superseded ones)
gluetun-stack upgrade-images  # Guided container image pull, verification, and rollback
gluetun-stack launchd install # Manage KeepAlive=false login monitor LaunchAgent
gluetun-stack migrate OLD_DIR # Migrate state from an existing git checkout
gluetun-stack update-geoip    # Refresh local DB-IP City Lite database
gluetun-stack completion zsh  # Print shell Tab completion (`zsh`, `bash`, `fish`)
```

### Migrating an Existing Git Checkout

Stop any running stack in the old checkout first, uninstall any old checkout plist, then run:

```sh
gluetun-stack migrate ~/gluetun-stack
CHECK_ONLY=1 gluetun-stack start
```

---

## macOS Desktop App (`Gluetun Stack.app`)

`Gluetun Stack.app` is a thin native SwiftUI hybrid app (Dock window + Menu Bar icon) wrapping the bundled `gluetun-stack` CLI and an embedded standalone Python 3 runtime. For a guided tour, see [Use the Mac app](app.md). The points below are reference details.

- **Independent host monitor:** `monitor-stack.sh` stays detached on macOS outside the GUI process. Quitting the app prompts whether to keep the VPN + monitor running in the background or stop them first.
- **Native torrent handling & Transfer HUD:** `Gluetun Stack.app` registers `magnet:` and `.torrent` handlers, queues incoming torrents fail-closed in memory when the VPN is not verified running, provides drag-and-drop and contextual clipboard quick-add, and includes a loopback-only Transfer HUD in the Dashboard with **Add Torrent**, the **Torrent Inspector** (file selection, speed limits, sequential download, trackers, peers), **Show in Finder**, and safe **Remove** confirmations. The Menu Bar popover shows a one-line transfer summary that opens the Dashboard. The qBittorrent `admin` password is stored in mode-`0600` `secrets/qbt_webui_password` so ad-hoc updates never trigger broken Keychain prompts while preserving the unauthenticated-host `403` check.
- **Power & Automation:** Opt-in idle-sleep prevention (`ProcessInfo.beginActivity(options: .idleSystemSleepDisabled)`) keeps container VM networking alive during active downloads (and optionally active uploads), paired with an IOKit **Battery Guard** (default 20% threshold), opt-in **Metered Connections** protection (Turtle Mode, pause transfers, or stop VPN on hotspots / Low Data Mode), and a one-shot **"Stop VPN when done"** toggle with a cancellable 15-second grace countdown in the Dashboard's Transfers header and the Menu Bar popover's **⋯** menu (**Stop VPN When Done**).
- **macOS Shortcuts, App Intents & Focus Mode:** `Gluetun Stack.app` exposes fail-closed Shortcuts actions (`Start VPN`, `Stop VPN`, `Rotate VPN Exit IP`, `Switch VPN Country`, `Toggle Turtle Mode`, `Add Magnet or Torrent`, `Pause All Torrents`, `Resume All Torrents`, `Get Transfer Summary`, `Get VPN Status & Exit IP`) plus a **Focus Filter** (`SetFocusFilterIntent`) for enabling Turtle Mode, pausing active torrents, or stopping the VPN during a Focus Mode. Release DMGs built with Xcode bundle `Contents/Resources/Metadata.appintents` automatically; after moving an ad-hoc signed app into `/Applications`, refresh LaunchServices if Shortcuts does not list it immediately:
  ```sh
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "/Applications/Gluetun Stack.app"
  ```
- **Six-pane Settings window:** **General** applies app preferences immediately (login items and the login agent that reattaches the safety monitor, monochrome or colorized menu bar icon, country flags, menu bar speed, Dock progress, Power & Automation, Metered Connections, the low-disk pause, update checks, data folder, Setup Wizard). **VPN** (VPN mode, searchable Exit Countries picker with privacy tiers, live server counts and Secure Core compatibility, server cities and hostnames, stack profile `Full`/`VPN Only` with the Shared HTTP/HTTPS proxy and SOCKS5h listener, DNS provider and blocking, WireGuard MTU), **Transfers** (downloads and watch folders, default torrent app, Tracker Mode, speed limits and the Turtle Mode schedule, seeding limits, queueing, completion actions and safety-alert webhook) and **Advanced** (**Test Kill Switch…**, container time zone, split IP check URLs, unforwarded port, startup and safety-monitor timing, GeoIP refresh, diagnostics report) stage edits and apply them with one **Save**, sending only the settings that changed. **Security** (WireGuard key replacement, qBittorrent `admin` password, proxy credential rotation, read-only summary of enforced kill-switch protections) and **Runtime** (pinned local Docker/Colima/Podman switching, VM auto-start, image updates) act per item. Settings that need a stopped VPN are locked while it runs, behind a banner with a **Stop VPN** button. Everything delegates to the validated `gluetun-stack` CLI under `lifecycle.guard`. When Shared VPN Proxy is enabled, the Dashboard offers one-click **Copy URL**, **Copy SOCKS5h URL** and **Copy Shell Export** actions, and the Menu Bar popover's **⋯** menu offers **Copy Proxy URL**.
- **Keyboard & menus:** **⌘O** adds a `.torrent` file, **⌘V** in the Dashboard pastes a magnet link, **⌘L** shows or hides the Activity Log, **⌘I** the Torrent Inspector, and **⌘Y** opens the History window. The **VPN & Transfers** menu holds **Verify Connection** (**⌘R**), **Test Kill Switch…**, **Rotate Exit IP** (**⇧⌘R**), **Enable/Disable Turtle Mode** (**⇧⌘T**) and **Open qBittorrent Web UI** (**⇧⌘O**). The **Help** menu opens these docs, the troubleshooting guide and the monitor log, and exports redacted diagnostics.
- **Unsigned distribution & Gatekeeper (macOS 15+ Sequoia):** Releases are ad-hoc signed, without an Apple Developer ID, so Apple hasn’t checked them. [Verify the download](#verify-a-download) first. Then open the app, and when macOS blocks it, approve it in **System Settings → Privacy & Security → Open Anyway**. macOS keeps checking the app afterwards. Only if it still refuses the Python that comes with the app, clear the download mark by hand. This switches Gatekeeper off for this one app, so do it only for a file you have verified:
  ```sh
  xattr -dr com.apple.quarantine "/Applications/Gluetun Stack.app"
  ```
- **App-only opt-in update checks (trust boundary):** Automatic GitHub release checks are disabled by default. When enabled or triggered manually in **Settings → General → Updates**, the desktop app queries `https://api.github.com/repos/NicolasSchuler/gluetun-stack/releases/latest` (bounded timeout, no redirects or proxies, no telemetry, never auto-installs) and displays a banner when a newer release exists. The CLI and `monitor-stack.sh` never make update-check requests.
- **Upgrading while running:** Always stop the VPN (`Stop VPN` or `gluetun-stack stop`) and quit the app before replacing `/Applications/Gluetun Stack.app` or running `brew upgrade gluetun-stack`.

---

## Maintainer Release & Packaging Scripts

- `packaging/build-release-tarball.sh --version X.Y.Z` — builds a clean runtime-only `.tar.gz` + `.sha256` (excluding `.git`, local `.env`, `secrets/`, `state/`, and `tests/`).
- `packaging/build-macos-app.sh --version X.Y.Z [--python-url URL --python-sha256 SHA] [--require-appintents-metadata]` — builds the `arm64` release binary, extracts `Metadata.appintents` when Xcode's `appintentsmetadataprocessor` is available (enforced in release CI via `--require-appintents-metadata`), bundles scripts and verified standalone Python 3, bottom-up ad-hoc signs all Mach-O binaries, and creates `Gluetun-Stack-X.Y.Z-arm64.dmg` + `.sha256`.
- `packaging/render-homebrew.py formula|cask --version ... --url ... --sha256 ... --output ...` — renders `Formula/gluetun-stack.rb` and `Casks/gluetun-stack.rb` from `packaging/homebrew/*.tmpl`.
- `.github/workflows/release.yml` — automated CI verification + artifact + GitHub Release pipeline on `v*` tags.
