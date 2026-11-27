# gluetun-stack

[![CI](https://github.com/NicolasSchuler/gluetun-stack/actions/workflows/ci.yml/badge.svg)](https://github.com/NicolasSchuler/gluetun-stack/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](./LICENSE)

qBittorrent behind Proton VPN on a Mac, with rootless Podman or local Docker
in Colima or Docker Desktop. The scripts don't
just start the stack — they check that it is working and keep checking.

[Gluetun](https://github.com/qdm12/gluetun) runs the WireGuard tunnel to Proton
and owns a network namespace; qBittorrent joins that namespace and has no
network path of its own. Startup is all-or-nothing: either the live check
passes or everything is torn down again. A host-side monitor re-runs the check
whenever something changes and stops the stack if the traffic is no longer
going where it should.

```
  Mac ── 127.0.0.1:8080 (Web UI, the only published port)
   │
   ▼
┌─ network namespace owned by gluetun ───────────────────────┐
│  gluetun ── WireGuard tun0 ──► Proton VPN                  │
│  qbittorrent    (network_mode: service:gluetun)            │
│  trackers-sync  (network_mode: service:gluetun)            │
└────────────────────────────────────────────────────────────┘
```

> **Scope.** macOS and Proton VPN only. This is a personal
> project, not affiliated with Proton, Gluetun, or qBittorrent. Use it only for
> content you are allowed to share; a VPN does not change what is legal where
> you live.

## What it guarantees, and how it checks

- **Kill switch by construction.** qBittorrent and the tracker synchronizer
  share Gluetun's namespace. If the tunnel is down, their traffic has nowhere
  to go.
- **A verified stack or none.** `./start-stack.sh` starts the stack, then
  rolls it back unless the live check passes.
- **Leaks stop the stack.** If the VPN exit address equals the Mac's public
  address or the container VM's own public address, or anything inside the
  namespace reaches the IPv6 internet, every container is stopped immediately.
  The VM comparison covers a VM attached directly to the LAN (such as Colima's
  bridged network address), whose traffic can bypass a host VPN and so differ
  from the Mac's address.
- **The live check looks, rather than trusting settings.** It compares public
  IPv4 addresses over HTTPS from the Mac, from the container VM outside the
  tunnel, and from inside the namespace, reads qBittorrent's listening
  socket from the namespace's own socket tables, and checks qBittorrent's
  safety settings as they are running.
- **Clear outcomes.** The check reports a failure (`1`), a check that could not
  run (`2`), a leak (`3`/`4`), or a stack that is safe but not ready yet (`5`).
  Only failures and leaks stop the stack.
- **Continuous watch.** A host process — not a fourth container — re-runs the
  check after a container restart, a health change, or a change of the Mac's
  network. It sends no traffic in steady state.
- **Locked down.** The only published port is the Web UI on loopback. Gluetun's
  control server is closed to every client. Containers drop all capabilities
  except the few each image needs. Images are pinned to digests, and the
  WireGuard key is a Compose secret.
- **Proton port forwarding.** Proton's assigned port is pushed into qBittorrent
  on connect and reset on disconnect. Secure Core and plain single-hop modes
  are also available.

## What it does not do

- It is not a DNS leak test, and it does not inspect packets. The monitor polls
  every 20 seconds, so a change between polls is caught late.
- Proton stays a trust boundary, and so does the upstream tracker list that
  `trackers-sync` adds to new torrents. Remove `trackers-sync` before using
  private trackers; see [tracker synchronization](./docs/maintenance.md#tracker-synchronization).
- The monitor does not survive a reboot unless you install the optional
  [launch agent](./docs/maintenance.md#monitor-at-login). Docker never restores
  the stack on its own, so after a Colima or Docker Desktop restart run
  `./start-stack.sh`; see [restart and reboot behavior](./docs/maintenance.md#restart-and-reboot-behavior).

## Requirements

- macOS with rootless [Podman](https://podman.io), or Linux Docker Engine 28.0.0+
  in [Colima](https://github.com/abiosoft/colima) or Docker Desktop
- Docker Compose 2.20+. Use modern standalone `docker-compose` as Podman's
  provider. Docker accepts the `docker compose` plugin or the standalone executable.
- Python 3.11+ as `python3` (standard library only) and `curl`
- A paid Proton VPN plan; port forwarding and Secure Core are not on the free
  plan

## Quick start

```sh
cp .env.example .env && chmod 600 .env     # then set DOWNLOADS_PATH

# Copy only the PrivateKey from a Proton WireGuard config to the clipboard first,
# so it never appears in your shell history:
mkdir -p secrets && chmod 700 secrets
(umask 077 && pbpaste > secrets/wireguard_private_key) && chmod 600 secrets/wireguard_private_key && pbcopy < /dev/null

./start-stack.sh --runtime podman --connection podman-machine-default
# Or, with a configured and running local Docker VM:
# ./start-stack.sh --runtime docker --context colima
# ./start-stack.sh --runtime docker --context desktop-linux
```

The chosen engine, name, and endpoint are saved in ignored `.runtime.json`
just before container creation. Later commands use that target without changing
your global context. Docker may run as root inside its VM and does not provide
Podman's rootless security model. Remote engines and Linux hosts are out of scope.
Full live acceptance remains incomplete. The Colima test on 2026-10-11 passed
complete startup, the containment tests, a service restart, monitor recovery and
replacement, and ordered teardown. Rootless Podman and Docker Desktop have not
been run for the runtime-support change. These changes have offline regressions
but have not been re-run live: Docker's `restart: "no"` policy, the container-VM
address comparison in the leak check, monitor teardown outside the lifecycle
lock, the emergency-stop fallback, `stop-stack.sh` with an explicit target, and
treating a parked qBittorrent as not ready. See the
[current verification results](./docs/verification.md).

Then open <http://127.0.0.1:8080>, sign in as `admin` with the temporary
password from `./stack-compose.sh logs qbittorrent`, and change it right away.

Step by step, including the Proton key and choosing exit countries:
[docs/getting-started.md](./docs/getting-started.md).

## Everyday commands

| Command | Does |
| --- | --- |
| `./start-stack.sh` | Start the stack and prove it works |
| `./start-stack.sh --interactive` | Pick the VPN mode and exit countries from a menu |
| `./check-connection.sh` | Verify a running stack |
| `./stop-stack.sh` | Tear it down and prove it is gone |
| `./stack-compose.sh logs --tail 100 gluetun` | Any other Compose operation |
| `./update-geoip.sh` | Refresh the local GeoIP database |

Flags, exit codes, and the rest: [docs/commands.md](./docs/commands.md).

## Documentation

| Page | Answers |
| --- | --- |
| [Getting started](./docs/getting-started.md) | How do I set this up from nothing? |
| [Commands](./docs/commands.md) | What can I run, and what does each exit code mean? |
| [Verification](./docs/verification.md) | What exactly is checked, and why? |
| [Configuration](./docs/configuration.md) | What can I change, and where does each setting live? |
| [VPN modes](./docs/vpn-modes.md) | Port forwarding, Secure Core, exit countries. |
| [Architecture](./docs/architecture.md) | How is it put together, and why is it safe? |
| [Maintenance](./docs/maintenance.md) | Upgrades, GeoIP, DNS, reboots, backups. |
| [Troubleshooting](./docs/troubleshooting.md) | Something is wrong — what do I run? |
| [Country privacy ranking](./docs/proton-country-privacy-ranking.md) | Why these default exit countries? |

## Contributing and security

The offline test suite needs no VPN, container VM, or external network:
`python3 -m unittest discover -s tests`. CI runs it, plus `ruff` and
`shellcheck`, on every pull request. See [CONTRIBUTING.md](./CONTRIBUTING.md).

Please report vulnerabilities privately, as described in
[SECURITY.md](./SECURITY.md).

## License and credits

MIT — see [LICENSE](./LICENSE).

Built on [Gluetun](https://github.com/qdm12/gluetun) and the official
[qBittorrent](https://github.com/qbittorrent/docker-qbittorrent-nox) image.
IP geolocation by [DB-IP.com](https://db-ip.com) (DB-IP Lite, CC BY 4.0),
downloaded to your machine and queried locally. Tracker list from
[ngosang/trackerslist](https://github.com/ngosang/trackerslist).
