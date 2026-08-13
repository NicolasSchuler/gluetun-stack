# Maintenance

## Updates

Automatic server-data updates are disabled (`UPDATER_PERIOD: "0"`). Gluetun
v3.41.3's Proton updater requires Proton account credentials and waits a full
configured interval of continuous uptime before its first run, so full account
credentials are deliberately not stored in this stack.

Image digests do not move on their own either, which is the point of pinning —
and also why staleness is invisible. `.github/dependabot.yml` makes it visible:
Dependabot opens a weekly pull request when a pinned digest changes. Treat that
pull request as a notification, not a deployment; the steps below still apply
after merging it. The Gluetun image is YAML-anchored and reused by
`trackers-sync` through an alias, so one update covers both services.

Upgrade deliberately instead:

1. Read the Gluetun and qBittorrent release notes.
2. Update each release tag and multi-architecture digest in `compose.yaml`. The
   anchored Gluetun image reference is shared by `gluetun` and `trackers-sync`.
3. `./stack-compose.sh config --quiet`
4. `./stack-compose.sh pull`
5. `./start-stack.sh` — recreates changed services, verifies them, and rolls the
   project back if verification does not pass.

Step 5 reads the mode and countries recorded in `.env`, so a selection made
earlier survives the upgrade.

A future stable Gluetun release may include
`UPDATER_PREFER_DIRECT_DOWNLOAD=yes`, which can refresh server data without
Proton credentials. Do not enable it while pinned to v3.41.3, where it does not
exist.

Before upgrading to Gluetun v4, migrate any monitoring off
`/tmp/gluetun/forwarded_port` — that status file is planned for deprecation in
favour of the authenticated control API.

## GeoIP database

```sh
./update-geoip.sh
```

Refreshes the local database without restarting the stack. `start-stack.sh`
calls it automatically before starting Compose; a failure there is only a
warning, because GeoIP is informational and not part of the connection-safety
gate.

The database is stored under the ignored `geoip/` directory and queried locally
— the exit IP is never sent to a geolocation API. The reader uses only Python's
standard library, so there is no runtime package installation. Downloads and
redirects are HTTPS-only, the compressed transfer is capped at 96 MiB, and
streaming decompression stops at 192 MiB.

DB-IP Lite is updated monthly, has reduced coverage and accuracy compared with
the commercial database, and is licensed under CC BY 4.0. IP geolocation data is
provided by [DB-IP.com](https://db-ip.com).

Knobs: [`GEOIP_*`](./configuration.md#update-geoipsh).

## Tracker synchronization

The `trackers-sync` service downloads
[`trackers_best.txt`](https://github.com/ngosang/trackerslist/blob/master/trackers_best.txt)
through Gluetun at startup and every 24 hours thereafter. The upstream project
updates this curated 20-tracker list daily.

The floating `master` URL is intentional so the list can change automatically.
HTTPS transport and syntactic validation do **not** establish that its contents
are trustworthy: the upstream project controls which tracker endpoints receive
public torrent infohashes and the VPN exit address. Keep synchronization enabled
only while that trust boundary is acceptable.

Before changing qBittorrent, the synchronizer rejects oversized input, invalid
URLs, and unexpectedly large lists, then removes blank lines and duplicates. A
valid list is written through qBittorrent's Web API as the automatic tracker
list for newly added torrents. A failed download leaves the current setting
unchanged. An API update or readback failure retries after five minutes; success
is logged only after qBittorrent returns the exact normalized list.

```sh
./stack-compose.sh logs --tail 100 trackers-sync
```

> The preference affects only torrents added **after** synchronization; existing
> torrents are not modified. qBittorrent documents no exclusion for private
> torrents, so automatically appending public trackers may violate a private
> tracker's rules. This stack assumes public torrents — stop and remove
> `trackers-sync` and clear the automatic tracker setting before adding
> private-tracker torrents.

Knobs: [`sync-trackers.sh`](./configuration.md#sync-trackerssh).

## DNS privacy

Gluetun forwards DNS over TLS through the VPN and randomly selects Cloudflare or
Google per upstream query. DNS caching and malicious-domain blocking are
enabled; upstream IPv6 is disabled.

No plaintext or LAN resolver is configured. Do not add
`DNS_UPSTREAM_PLAIN_ADDRESSES` or `FIREWALL_OUTBOUND_SUBNETS` casually — a LAN
subnet can leak DNS or overlap Proton's WireGuard/NAT-PMP route and break port
forwarding.

Ad and surveillance blocklists remain off because they can break trackers and
web seeds. Enable them only after testing. Cloudflare plus Quad9 can replace
Google if that resolver tradeoff is preferred.

`check-connection.sh` is not a substitute for a dedicated DNS leak test.

## Restart and reboot behavior

```sh
./stack-compose.sh restart
./check-connection.sh
./stop-stack.sh
```

Compose restarts qBittorrent and the tracker synchronizer after explicit
Compose-controlled Gluetun restarts or recreations, and restarts the
synchronizer after explicit qBittorrent restarts. Gluetun's internal VPN
auto-healing remains the primary recovery mechanism — do not deploy an
auto-healer that restarts only the Gluetun container.

`restart: unless-stopped` handles runtime process exits. Restoring containers
after a Podman VM reboot additionally requires the rootless user
`podman-restart.service`, and starting the VM after macOS login is a separate
host policy. Enable those only if automatic boot-time torrenting is desired.

Always re-run `./check-connection.sh` after a restart — a running stack is not
the same as a verified one.

## Data, backups, and Git

Tracked: Compose configuration, scripts, documentation, and the sanitized
qBittorrent seed.

Git ignores:

| Path | Contents |
| --- | --- |
| `.env`, `.env.tmp` | Local paths and the recorded VPN selection |
| `secrets/*` (except `README.md`) | The WireGuard private key |
| `qbittorrent/config/*` | Live configuration, password hash, cookies, torrent state |
| `state/*` | Gluetun's downloaded server catalogs |
| `geoip/*` | The DB-IP database |
| `__pycache__/` | Python bytecode |

Back up the ignored qBittorrent runtime directory and the WireGuard secret with
an encrypted backup system. The Gluetun server catalog can be recreated, and
bulk download data can follow a separate retention policy. Periodically test
restoring into a temporary directory rather than assuming a backup is usable.

The [test suite](./verification.md#2-offline-test-suite) depends on two
git-ignored files. `.env` you recreate yourself with `cp .env.example .env`;
`state/servers/protonvpn.json` Gluetun writes on the first successful run.
Startup refuses to begin without `.env`, so that one comes first.
