<h1 align="center" id="gluetun-stack">
  <img src="docs/assets/tunnel-crab-icon.webp" width="120" height="120" alt=""><br>
  gluetun-stack
</h1>
<p align="center"><strong>qBittorrent through Proton VPN on macOS.<br>If the VPN fails its checks, everything stops.</strong></p>
<p align="center">
  <a href="docs/getting-started.md"><strong>Get started</strong></a> ·
  <a href="docs/verification.md">How it works</a> ·
  <a href="docs/troubleshooting.md">Get help</a> ·
  <a href="docs/README.md">Docs</a>
</p>

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screens/hero-dark.webp">
  <img src="docs/assets/screens/hero-light.webp" width="880" alt="The Mac app while connected: the window shows Connected &amp; Verified in Zurich with three Linux ISOs transferring, and the menu bar panel beside it shows the same status.">
</picture>
<br><sub>The Mac app while connected. The command line and your browser work too. Sample data.</sub>
</p>

qBittorrent runs in a container whose only way to the internet is a Proton
WireGuard tunnel. Your other Mac apps keep their usual connection.

- **No VPN, no traffic** · qBittorrent has no network connection of its own.
  Gluetun’s firewall keeps its internet traffic inside the tunnel, also while
  it reconnects.
- **Checked at every start** · The stack compares your Mac’s public address
  with the one websites see, and inspects the firewall, DNS and qBittorrent’s
  settings. If that doesn’t pass, it removes the containers again.
- **Watched while it runs** · A monitor on your Mac repeats the check when
  something changes and about once a day. On a leak it stops everything
  and tells you. `gluetun-stack history` shows what it saw.
- **Reachable for peers** · Proton’s forwarded port stays in sync with
  qBittorrent.
- **Useful beyond torrents** · An optional [local proxy](docs/commands.md#shared-vpn-proxy-commands)
  sends other apps, or a single command, through the same tunnel.

[See how traffic flows](docs/architecture.md#how-the-services-connect) · [What the checks can’t show](docs/verification.md#what-it-cannot-do) · [What leaves your Mac](docs/verification.md#trust-boundaries)

## See it in action

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark) and (prefers-reduced-motion: no-preference)" srcset="docs/assets/screens/lifecycle-dark.webp">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screens/lifecycle-still-dark.webp">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/screens/lifecycle-still-light.webp">
  <img src="docs/assets/screens/lifecycle-light.webp" width="760" alt="Animation of the window going from Stopped through four startup steps to Connected &amp; Verified, then to Leak Detected — Stack Stopped after a simulated leak.">
</picture>
<br><sub>Start, verify, download, then a simulated leak that stops everything. Shortened, with sample data.</sub>
</p>

<table>
<tr>
<td width="50%" align="center" valign="top">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screens/leak-alert-dark.webp">
  <img src="docs/assets/screens/leak-alert-light.webp" width="400" alt="After a simulated leak the window and the menu bar panel show Leak Detected — Stack Stopped, the reason in red, and buttons for the history and diagnostics.">
</picture>
<br><sub>A simulated leak: everything stops, and the app says why.</sub>
</td>
<td width="50%" align="center" valign="top">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screens/menubar-countries-dark.webp">
  <img src="docs/assets/screens/menubar-countries-light.webp" width="400" alt="The menu bar panel with its country list open, showing favorites, recent countries, privacy tiers and server counts.">
</picture>
<br><sub>Switch countries from the menu bar.</sub>
</td>
</tr>
<tr>
<td width="50%" align="center" valign="top">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screens/drop-to-add-dark.webp">
  <img src="docs/assets/screens/drop-to-add-light.webp" width="400" alt="A torrent file dragged onto the connected window, which shows the target Drop to Add via Verified VPN.">
</picture>
<br><sub>Drop a torrent or magnet link to add it.</sub>
</td>
<td width="50%" align="center" valign="top">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screens/setup-wizard-dark.webp">
  <img src="docs/assets/screens/setup-wizard-light.webp" width="400" alt="The last of six setup steps lists the runtime, downloads folder, WireGuard file, VPN mode, tracker mode and login above a Verify &amp; Finish Setup button.">
</picture>
<br><sub>Six steps from download to a checked setup.</sub>
</td>
</tr>
</table>

[Tour the Mac app](docs/app.md)

## Install

**You need**

- A paid [Proton VPN](https://protonvpn.com) plan with a WireGuard configuration.
- A Mac with Colima, Docker Desktop or rootless Podman.
  [Which one?](docs/getting-started.md#choose-a-runtime)
- For the Mac app: Apple Silicon and macOS 14 or newer.

**From source** · The newest version. The setup asks for what it needs and
prints the start command for your runtime.

```sh
git clone https://github.com/NicolasSchuler/gluetun-stack.git
cd gluetun-stack
./gluetun-stack init
```

**Mac app** · Get the `.dmg` from the [latest release](https://github.com/NicolasSchuler/gluetun-stack/releases/latest)
or use Homebrew. [macOS blocks the first launch](docs/getting-started.md#set-up-with-the-mac-app)
because the app isn’t notarized.

```sh
brew install --cask NicolasSchuler/tap/gluetun-stack
```

**Command line with Homebrew**

```sh
brew install NicolasSchuler/tap/gluetun-stack
gluetun-stack init
```

Packages can be older than this page. [Full setup guide](docs/getting-started.md)

> [!IMPORTANT]
> The stack adds public trackers to new torrents by default. If you use
> private trackers, run `./gluetun-stack init --tracker-mode private`.
> [What changes](docs/maintenance.md#tracker-synchronization)

## Your first start

Look for both messages.

```console
PASS: … live connection check
PASS: stack monitor is watching …
```

The first line confirms the live check passed. The second means the monitor
on your Mac has completed its own check and will check again when it detects
changes. [Missing the second line?](docs/maintenance.md#check-that-the-monitor-is-running)

## Everyday use

Open qBittorrent at [127.0.0.1:8080](http://127.0.0.1:8080). By default,
the stack keeps qBittorrent’s listening port in sync with Proton’s forwarded port.

- [`./start-stack.sh`](docs/commands.md#start-stacksh)<br>
  Start and verify the stack on your saved runtime, including [after a reboot](docs/maintenance.md#after-a-reboot-or-vm-restart).
- [`./check-connection.sh`](docs/commands.md#check-connectionsh)<br>
  Check the running stack. A leak verdict triggers an emergency stop.
- [`./stop-stack.sh`](docs/commands.md#stop-stacksh)<br>
  Stop the stack and confirm the containers are gone.
- [`./gluetun-stack history`](docs/commands.md#gluetun-stack-history)<br>
  See past checks, starts, stops and alerts.
- [`./start-stack.sh --interactive`](docs/vpn-modes.md)<br>
  Choose a VPN mode or change exit countries after your first start.

With Homebrew, use `gluetun-stack start`, `check` and `stop`.
**Leak alert?** [Stop everything now](docs/troubleshooting.md#emergency-stop).

## Project status

The last full live acceptance and fault-injection test used Colima in December
2026. Rootless Podman and Docker Desktop have only been tested offline.
[Live results](docs/live-test-results.md) · [Offline CI](https://github.com/NicolasSchuler/gluetun-stack/actions/workflows/ci.yml) · [Limits of verification](docs/verification.md#what-it-cannot-do)

[Contribute](CONTRIBUTING.md) · [Security](SECURITY.md) · [Artwork](docs/artwork.md) · [LLM guide](llms.txt) · [MIT license](LICENSE)

Built on [Gluetun](https://github.com/qdm12/gluetun) and the official
[qBittorrent image](https://github.com/qbittorrent/docker-qbittorrent-nox).
IP geolocation by [DB-IP.com](https://db-ip.com) (DB-IP Lite, CC BY 4.0).
Public trackers from [ngosang/trackerslist](https://github.com/ngosang/trackerslist).

An independent project with no affiliation to Proton, Gluetun or qBittorrent.
Share only content you’re allowed to share.
