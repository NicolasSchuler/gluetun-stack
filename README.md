# gluetun-stack

**qBittorrent behind Proton VPN on your Mac: verified on every start, watched while it runs.**

[![CI](https://github.com/NicolasSchuler/gluetun-stack/actions/workflows/ci.yml/badge.svg)](https://github.com/NicolasSchuler/gluetun-stack/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE) [![macOS: Colima, Podman, Docker Desktop](https://img.shields.io/badge/macOS-Colima%20%C2%B7%20Podman%20%C2%B7%20Docker%20Desktop-555)](docs/getting-started.md#choose-a-runtime)

```console
$ ./start-stack.sh --runtime docker --context colima
…
VPN exit IP:       203.0.113.7
Approx. location:  Zurich, Switzerland [47.37, 8.55] (DB-IP Lite)
PASS: stack started and passed the live connection check
PASS: stack monitor is watching (pid 4242, log: .monitor/monitor.log)
```

Trimmed output of a first start on Colima; the address and location are examples.

Most Gluetun + qBittorrent setups assume traffic uses the tunnel. gluetun-stack checks: a start counts only once the live check passes, otherwise everything is rolled back.

## What you get

- **[No tunnel, no traffic.](docs/verification.md#kill-switch-by-design)** qBittorrent has no network of its own, only Gluetun's VPN tunnel.
- **[Verified or rolled back.](docs/verification.md#a-verified-start-or-a-rollback)** Every start runs the live check; a failure rolls everything back.
- **[A leak stops everything.](docs/verification.md#leak-tripwires)** Triggered when the exit address matches your Mac's or VM's, or IPv6 gets out.
- **[Keeps watching.](docs/verification.md#continuous-watch)** A watcher on your Mac re-checks after restarts, network changes, and daily.
- **[Port forwarding built in.](docs/vpn-modes.md#which-mode-should-i-use)** Proton's forwarded port reaches qBittorrent automatically; Secure Core is a menu choice.
- **[Locked down.](docs/verification.md#whats-locked-down)** Loopback-only Web UI, closed VPN control API, pinned images, key kept out of environment variables.

## Quick start

You need a Mac with [Homebrew](https://brew.sh), Python 3.11 or newer (`python3 --version`; if older, run `brew install python`), and a paid Proton VPN plan. Turn off any VPN app on your Mac first, Proton's included. Prefer rootless Podman or Docker Desktop? See [Choose a runtime](docs/getting-started.md#choose-a-runtime).

1. Install and start Colima, then get the code:
   ```sh
   brew install colima docker docker-compose
   colima start
   git clone https://github.com/NicolasSchuler/gluetun-stack.git
   cd gluetun-stack
   ```
2. Create a downloads folder and `.env`, and write the folder's full path into `DOWNLOADS_PATH`:
   ```sh
   mkdir -p ~/Torrents
   (umask 077 && cp .env.example .env)
   sed -i '' "s|^DOWNLOADS_PATH=.*|DOWNLOADS_PATH=$HOME/Torrents|" .env
   ```
3. In your Proton account, create and download a GNU/Linux WireGuard configuration with NAT-PMP (port forwarding) on. Replace `proton-wg.conf` with your download's filename, then run:
   ```sh
   conf="$HOME/Downloads/proton-wg.conf"
   mkdir -p secrets && chmod 700 secrets
   (umask 077 && sed -n 's/^PrivateKey[[:space:]]*=[[:space:]]*//p' "$conf" | tr -d '[:space:]' > secrets/wireguard_private_key)
   [ -s secrets/wireguard_private_key ] && rm "$conf"
   ```
   The key never reaches your clipboard or shell history. [Help with this step](docs/getting-started.md#add-your-proton-wireguard-key).
4. Start the stack, passing `--runtime` only the first time. Done when it prints `PASS: stack started and passed the live connection check`.
   ```sh
   ./start-stack.sh --runtime docker --context colima
   ```
5. Open `http://127.0.0.1:8080`, sign in as `admin` with the temporary password from `./stack-compose.sh logs qbittorrent`, and set your own.

## How it works

qBittorrent's only way out is Gluetun's WireGuard tunnel; a watcher on your Mac keeps checking.

```mermaid
flowchart LR
  browser["Your browser<br/>127.0.0.1:8080"] --> shared
  subgraph shared["Shared network owned by Gluetun"]
    qbt["qBittorrent"] & sync["Tracker sync"] --> gluetun["Gluetun<br/>VPN + firewall"]
  end
  gluetun -->|WireGuard| proton["Proton VPN"] --> internet["Internet"]
  watcher["Watcher on your Mac"] -.->|re-checks| shared
```

qBittorrent and the tracker sync share Gluetun's network, so if the tunnel drops, their traffic has nowhere to go. Details: [How it stays safe](docs/verification.md).

## Everyday use

- `./start-stack.sh`: start and verify; it remembers your runtime.
- `./start-stack.sh --interactive`: pick VPN mode and exit countries, after your first start.
- `./check-connection.sh`: re-check a running stack.
- `./stop-stack.sh`: stop everything and confirm it is gone.

All commands, options and exit codes: [Commands](docs/commands.md).

## Good to know

- Not a DNS leak test or packet inspector. The watcher polls for changes every 20 seconds, so it notices changes late ([What it cannot do](docs/verification.md#what-it-cannot-do)).
- A VPN app on your Mac can block the tunnel or trigger a leak stop ([Troubleshooting](docs/troubleshooting.md#vpn-app-on-mac)).
- Private trackers are not supported: the required tracker sync adds public trackers to new torrents ([Tracker synchronization](docs/maintenance.md#tracker-synchronization)).
- After a reboot or container-VM restart, start your container VM (for example `colima start`) and run `./start-stack.sh` again ([After a reboot](docs/maintenance.md#after-a-reboot-or-vm-restart)).
- You trust Proton, the public tracker list and the IP echo service ([Trust boundaries](docs/verification.md#trust-boundaries)).

## Project status

Live-tested on Colima in October 2026. Later fixes, and rootless Podman and Docker Desktop, are tested offline only. Details: [Live test results](docs/live-test-results.md).

## Documentation

[Getting started](docs/getting-started.md) · [How it stays safe](docs/verification.md) · [Commands](docs/commands.md) · [Configuration](docs/configuration.md) · [Troubleshooting](docs/troubleshooting.md) · [All documentation](docs/README.md)

## Contributing and security

The offline test suite needs no VPN, container VM or Proton account: see [Contributing](CONTRIBUTING.md). Report vulnerabilities privately via the [security policy](SECURITY.md).

## License and credits

[MIT License](LICENSE). Built on [Gluetun](https://github.com/qdm12/gluetun) and the official [qBittorrent](https://github.com/qbittorrent/docker-qbittorrent-nox) image. IP geolocation by [DB-IP.com](https://db-ip.com) (DB-IP Lite, CC BY 4.0), downloaded to your machine and queried locally. Tracker list from [ngosang/trackerslist](https://github.com/ngosang/trackerslist).

A personal project, not affiliated with Proton, Gluetun or qBittorrent. Share only content you may share; a VPN does not change what is legal where you live.
