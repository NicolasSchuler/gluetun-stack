# Gluetun and qBittorrent with Podman and Proton VPN

This stack runs Gluetun with Proton VPN over WireGuard and places qBittorrent in
Gluetun's network namespace. Gluetun's firewall is the primary kill switch:
qBittorrent has no independent network path.

The only host-published port is qBittorrent's Web UI on `127.0.0.1:8080`.
Proton's forwarded torrent port exists on the VPN side and is not published on
the Mac.

## Features

- **Kill-switched egress** — qBittorrent and the tracker synchronizer join
  Gluetun's namespace; if the tunnel is down there is nowhere for traffic to go.
- **Proton WireGuard with three named modes** — port forwarding, Secure Core, or
  plain single-hop, each a fixed combination of Gluetun switches.
- **Automatic port forwarding** — Proton's assigned port is pushed into
  qBittorrent on connect and reset to `0` on disconnect.
- **Transactional startup** — any partial start, failed check, or inconclusive
  check tears the project back down. You get a verified stack or none.
- **Verification that distinguishes a failed check from an unmade one** — an
  unreachable IP service is not a verdict about your tunnel, and is never
  reported as one.
- **Leak shutdown** — if the VPN exit address ever equals the Mac's public
  address, or anything answers over IPv6 from inside the namespace, every
  service is stopped immediately, bypassing grace periods and the restart
  policy.
- **Bindings observed, not just configured** — qBittorrent's listen socket is
  read out of the namespace's own socket tables and required to sit on `tun0`'s
  address, because the preference only records what libtorrent was *told* to
  bind.
- **Local server identification** — the exit address is looked up in Gluetun's
  Proton catalog. A match names the server; a missing or stale catalog does not
  fail verification. This is supporting information, not proof of the traffic path.
- **Verified teardown** — services stop in reverse dependency order, and the
  script confirms the containers and the published port are really gone.
- **Interactive country picker** — a scrollable checklist over Gluetun's Proton
  catalog, defaulting to a documented privacy-ranked country set.
- **DNS over TLS** through the tunnel, with caching and malicious-domain
  blocking; no plaintext or LAN resolver.
- **Local GeoIP** — the exit location is resolved from a local DB-IP database
  with a stdlib reader. The exit IP is never sent to a geolocation API.
- **Daily tracker-list sync** performed from inside the namespace, with
  validation and bounded input.
- **Hardened containers** — `cap_drop: ALL` (qBittorrent keeps only the four its
  image needs to drop to an unprivileged user), `no-new-privileges`, read-only
  roots for qBittorrent and tracker sync, umask `077`, digest-pinned images,
  bounded logs, and the
  WireGuard key as a Compose secret rather than an environment variable.
- **Event-driven leak watch** — a host-side monitor (no fourth container) freshly
  verifies its initial state before accepting it, then re-runs the full check
  when a container restart, health transition, published-port change, or host
  route change is observed. It tears the stack down on a verdict and stays
  packet-free after that handoff, apart from a jittered daily backstop.
- **Private monitor state** — the host-only `.monitor/` directory is outside
  container mounts; log access rejects links and rotation uses no temporary path.
- **Offline security-regression suite** — regression checks with faked
  `podman`/`curl`/`wget`/`timeout`/`date`, needing no VM, network, or tunnel.

## Quick start

```sh
podman system connection default podman-machine-default

cp .env.example .env && chmod 600 .env      # then set DOWNLOADS_PATH

chmod 700 secrets
printf '%s\n' '<PrivateKey>' > secrets/wireguard_private_key
chmod 600 secrets/wireguard_private_key

./start-stack.sh
./check-connection.sh
```

Set `DOWNLOADS_PATH` to an existing, writable absolute directory before starting.
Startup enforces the permission modes above.

After the live check passes, startup separately waits up to 45 seconds for the
host monitor to finish its initial verification. Look for `PASS: stack monitor
is watching`; a monitor warning does not roll back an already committed start.
See [continuous watch](./docs/verification.md#5-continuous-watch) for its limits.

This configuration assumes public torrents: the tracker synchronizer adds its
list to newly added torrents. See [tracker synchronization](./docs/maintenance.md#tracker-synchronization)
before using private trackers.

Full instructions, including rootless Podman selection and the Proton key: see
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
| `python3 -m unittest discover -s tests` | Run the security regression suite |
| `ruff check . && shellcheck -s sh *.sh qbittorrent/sync-trackers.sh` | Lint everything |

Flags, exit codes, and the rest: [docs/commands.md](./docs/commands.md).

## Documentation

| Page | Answers |
| --- | --- |
| [Getting started](./docs/getting-started.md) | How do I set this up from nothing? |
| [Commands](./docs/commands.md) | What can I run, and what does each exit code mean? |
| [Verification](./docs/verification.md) | How do I confirm it is working as intended? |
| [Configuration](./docs/configuration.md) | What knobs can I turn, and where does each live? |
| [VPN modes](./docs/vpn-modes.md) | Port forwarding, Secure Core, exit countries. |
| [Architecture](./docs/architecture.md) | How is it put together, and why is it safe? |
| [Maintenance](./docs/maintenance.md) | Upgrades, GeoIP, DNS, reboots, backups. |
| [Troubleshooting](./docs/troubleshooting.md) | Something is wrong — what do I run? |
| [Country privacy ranking](./docs/proton-country-privacy-ranking.md) | Why these exit countries? |

## Security model

Rootless Podman is mandatory. Gluetun drops all default capabilities and keeps `NET_ADMIN`, `NET_BIND_SERVICE`,
`CHOWN`, and `DAC_OVERRIDE`, with `/dev/net/tun`;
the tracker synchronizer drops every capability and both it and qBittorrent run
on read-only root filesystems. qBittorrent keeps only the four capabilities its
image needs to chown its profile, re-execute as an unprivileged user, and
forward signals to it. Gluetun's control server stays on the namespace
loopback because its public routes report the exit address and can stop the VPN
without credentials. Images are digest-pinned and the WireGuard key is a Compose
secret.

Do not add another container to this namespace — it would inherit
unauthenticated access to both qBittorrent's Web API and that control server.

Full model, including the `label=disable` caveat:
[docs/architecture.md](./docs/architecture.md#security-model).
