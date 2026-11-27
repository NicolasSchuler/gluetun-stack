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

Gluetun's capabilities are explicitly limited to `NET_ADMIN`,
`NET_BIND_SERVICE`, `CHOWN`, and `DAC_OVERRIDE`. The ownership requirements come
from its pinned [public-IP writer](https://github.com/qdm12/gluetun/blob/v3.41.3/internal/publicip/fs.go)
and [forwarded-port writer](https://github.com/qdm12/gluetun/blob/v3.41.3/internal/portforward/service/fs.go).
Its [health checker](https://github.com/qdm12/gluetun/blob/v3.41.3/internal/healthcheck/checker.go)
falls back to DNS when raw ICMP sockets are unavailable. A successful Compose
render only checks configuration syntax: after recreating the stack, inspect
`/proc/1/status` inside Gluetun to confirm effective/bounding capabilities, then
verify DNS, a reconnect, and at least two port/status-file updates. This catches
permissions that allow first creation but prevent rewriting an existing file.

Also confirm the control server is still closed after a Gluetun upgrade — the
auth file format and the built-in public role are upstream behaviour:

```sh
./stack-compose.sh exec gluetun wget -t 1 -qSO- http://127.0.0.1:8000/v1/publicip/ip   # expect 401
```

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

Each metadata or location decode additionally allows at most 10,000 decoded
values, 1 MiB of scalar payload, and one second of decoding time. The reader
counts repeated pointer expansion against these limits as well as checking
depth, so a tiny database cannot expand exponentially in host memory. These
are per-decode budgets, not a one-second bound on reading the database file.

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

Docker's overlay also sets `dns: [1.1.1.1]` on Gluetun. Docker's embedded
`127.0.0.11` resolver otherwise forwards inherited host DNS from the daemon's
network namespace, beyond Gluetun's firewall. An explicit upstream makes
that forwarding run inside the VPN namespace, so direct queries to
`127.0.0.11` use plaintext DNS through the tunnel and fail when egress is
blocked. This follows Docker 29.5.2's
[upstream classification](https://github.com/moby/moby/blob/docker-v29.5.2/daemon/libnetwork/internal/resolvconf/resolvconf.go)
and [resolver forwarding](https://github.com/moby/moby/blob/docker-v29.5.2/daemon/libnetwork/resolver.go).
Gluetun still manages ordinary DNS and uses plaintext DNS through
the tunnel during bootstrap before its TLS resolver is ready. Do not replace
the explicit Docker upstream with `127.0.0.1`: Gluetun's local-name forwarding
can loop back through Docker's resolver.

The checker inspects the running container's Docker DNS setting and rejects
missing, extra, or changed upstreams. Recreate containers through
`./start-stack.sh` after upgrading from a configuration without this setting.
That inspection is a configuration check, not a packet-level DNS leak test.

No LAN resolver is configured. Do not add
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

**Podman.** `compose.yaml` sets `restart: unless-stopped`, which handles runtime
process exits. Restoring containers after a Podman VM reboot additionally
requires the rootless user `podman-restart.service`, and starting the VM after
macOS login is a separate host policy. Enable those only if automatic boot-time
torrenting is desired.

**Docker.** `compose.docker.yaml` sets `restart: "no"` on all three services, so
the stack never restores itself. Docker's daemon restores `unless-stopped`
containers whenever it starts (`colima start`, Docker Desktop launching at
login) if the VM went down with the stack running, and that restore skips
Compose's `service_healthy` ordering, `start-stack.sh` verification, and the
monitor. With `"no"` a Docker stack only comes up through `./start-stack.sh`:
after a Colima or Docker Desktop restart, or a host reboot, run it again. A
container that exits stays down, and the monitor tears the rest down once its
grace window passes. Gluetun's internal VPN reconnects are not affected. Do not
set a restart policy in the Docker overlay to get boot-time torrenting; the
restored stack would run unverified and unwatched.

The host monitor is a detached process. Container restart policies do not
launch it after a host reboot, so on Podman a stack restored by its runtime
runs unverified and unwatched until something starts the monitor. Either run
`./start-stack.sh` after restoring the VM — look for the separate `PASS: stack
monitor is watching` line — or install the launch agent below. On Docker there
is nothing to restore, and `./start-stack.sh` is the only way back up.

### Monitor at login

`contrib/launchd/gluetun-stack-monitor.plist.example` starts the monitor once
per login. If a stack is running, the monitor runs a full live check before
accepting it and tears it down on a failed verdict, exactly as after
`./start-stack.sh`; if none is running, it exits quietly. It is not kept alive:
`start-stack.sh` and `stop-stack.sh` stop the monitor deliberately, and launchd
must not restart it behind their backs.

The agent mainly matters for Podman with `podman-restart.service`, where the
runtime can bring a stack back without the monitor. Docker never restores the
stack, so at login there is normally nothing for the agent to watch until you
run `./start-stack.sh`, which starts its own monitor.

```sh
mkdir -p ~/Library/LaunchAgents
agent=~/Library/LaunchAgents/local.gluetun-stack.monitor.plist
sed "s#__PROJECT_DIR__#$PWD#g" contrib/launchd/gluetun-stack-monitor.plist.example > "$agent"
plutil -lint "$agent"
launchctl bootstrap "gui/$(id -u)" "$agent"
```

Remove it with `launchctl bootout "gui/$(id -u)" "$agent" && rm "$agent"`.

Until the saved runtime answers, the monitor treats the engine as unreadable: it waits,
and alerts once after `MONITOR_MAX_CONSECUTIVE_UNKNOWN` ticks that the stack is
unwatched. Start the selected VM at login too, or expect that notification. Docker VM
startup is managed through Colima or Desktop separately from the monitor.
`PATH` in the plist must reach the selected engine and Compose provider,
`python3`, and `curl`; adjust it if
they are not under `/opt/homebrew/bin` or `/usr/local/bin`.

After a manual Compose restart, re-run `./check-connection.sh` and confirm the
monitor is still running. A one-off check does not start it.

For a runtime change, follow [Changing runtimes](./getting-started.md#changing-runtimes):
stop and verify the old target, back up configuration, share paths with the new
VM, then explicitly select it at startup. Keep `.runtime.json` after stop.
This does not migrate VM images/storage or delete existing data.

## Data, backups, and Git

Tracked: Compose configuration, scripts, documentation, and the sanitized
qBittorrent seed.

Git ignores:

| Path | Contents |
| --- | --- |
| `.env`, `.env.tmp`, `.env-*` | Local paths and the recorded VPN selection |
| `.runtime.json`, `.runtime-*` | Saved local container runtime target |
| `.devcontainer/` | Machine-specific devcontainer configuration |
| `secrets/*` (except `README.md`) | The WireGuard private key |
| `qbittorrent/config/*` | Live configuration, password hash, cookies, torrent state |
| `state/*` | Gluetun's downloaded server catalogs |
| `.monitor/` | Private host monitor lock and log |
| `geoip/*` | The DB-IP database |
| `__pycache__/` | Python bytecode |

Back up the ignored qBittorrent runtime directory and the WireGuard secret with
an encrypted backup system. The Gluetun server catalog can be recreated, and
bulk download data can follow a separate retention policy. Periodically test
restoring into a temporary directory rather than assuming a backup is usable.

The [test suite](./verification.md#2-offline-test-suite) creates its own dotenv
and catalog fixtures. A fresh checkout can run it without initializing a VPN
installation. Live startup still requires the normal configuration and key.

## Monitor state upgrade

Before applying this update to a running installation that uses
`state/monitor`, stop it with the old `./stop-stack.sh`, then update and start
normally. The new scripts use `.monitor/` outside all VPN container mounts.
They deliberately do not copy, follow, or delete legacy locks and logs from
the container-writable directory. Historical logs remain at their old path;
only the new log is used for subsequent runs.
