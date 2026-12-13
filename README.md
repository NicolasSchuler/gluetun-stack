<h1 align="center" id="gluetun-stack">
  <img src="docs/assets/tunnel-crab-icon.webp" width="120" height="120" alt=""><br>
  gluetun-stack
</h1>
<p align="center"><strong>qBittorrent through Proton VPN on macOS</strong></p>
<a id="documentation"></a>
<p align="center">
  <a href="docs/getting-started.md"><strong>Get started</strong></a> ·
  <a href="docs/verification.md">How it works</a> ·
  <a href="docs/troubleshooting.md">Get help</a> ·
  <a href="docs/README.md">Docs</a>
</p>

<a id="what-you-get"></a>
<a id="how-it-works"></a>

Use qBittorrent in your browser while Gluetun routes torrent traffic through
Proton’s WireGuard tunnel. Your other Mac apps keep their usual connection.

At startup, the stack checks the VPN exit address, firewall rules and
qBittorrent’s network settings. If the checks don’t pass in time, it tries to
stop and remove the containers. [See how traffic flows](docs/architecture.md#how-the-services-connect).

<a id="good-to-know"></a>

> [!IMPORTANT]
> You’ll need a paid Proton VPN plan. The stack adds public trackers to new
> torrents, so [private trackers are unsupported](docs/maintenance.md#tracker-synchronization).

<a id="quick-start"></a>

## Your first start

[Set up on macOS](docs/getting-started.md) with Colima, Docker Desktop or
rootless Podman. With the default settings, look for both messages.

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
- [`./start-stack.sh --interactive`](docs/vpn-modes.md)<br>
  Choose a VPN mode or change exit countries after your first start.

## Project status

The last live test used Colima in October 2026. Later changes, rootless Podman
and Docker Desktop have only been tested offline.
[Live results](docs/live-test-results.md) · [Offline CI](https://github.com/NicolasSchuler/gluetun-stack/actions/workflows/ci.yml) · [Limits of verification](docs/verification.md#what-it-cannot-do)

<a id="contributing-and-security"></a>

[Contribute](CONTRIBUTING.md) · [Security](SECURITY.md) · [Artwork](docs/artwork.md) · [LLM guide](llm.txt) · [MIT license](LICENSE)

<a id="license-and-credits"></a>

Built on [Gluetun](https://github.com/qdm12/gluetun) and the official
[qBittorrent image](https://github.com/qbittorrent/docker-qbittorrent-nox).
IP geolocation by [DB-IP.com](https://db-ip.com) (DB-IP Lite, CC BY 4.0).
Public trackers from [ngosang/trackerslist](https://github.com/ngosang/trackerslist).

An independent project with no affiliation to Proton, Gluetun or qBittorrent.
Share only content you’re allowed to share.
