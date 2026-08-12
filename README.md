# Gluetun and qBittorrent with Podman and Proton VPN

This stack runs Gluetun with Proton VPN over WireGuard and places qBittorrent in
Gluetun's network namespace. Gluetun's firewall is the primary kill switch:
qBittorrent has no independent network path.

The only host-published port is qBittorrent's Web UI on `127.0.0.1:8080`.
Proton's forwarded torrent port exists on the VPN side and is not published on
the Mac.

## Security model

- Podman must use the rootless `podman-machine-default` connection.
- Gluetun receives only the required `NET_ADMIN` capability and `/dev/net/tun`.
- All services use `no-new-privileges`.
- qBittorrent and the tracker synchronizer drop every capability. qBittorrent
  still runs as UID 0 inside its namespace because the macOS bind mounts arrive
  root-owned; under rootless Podman that maps to the invoking macOS account.
- qBittorrent has a read-only root filesystem, a temporary `/tmp`, restrictive
  `077` process umask, and a 30-minute graceful-stop window.
- Gluetun's control server is bound to `127.0.0.1:8000` inside the namespace.
  Its public routes report the exit address without credentials, so it is kept
  away from the Podman bridge; only namespace members can reach it.
- The tracker synchronizer runs as an unprivileged user with no capabilities and
  a read-only root filesystem. It shares Gluetun's complete network namespace,
  including VPN egress and access to every namespace-local listener, but has no
  independent network path.
- Container logs are bounded with Podman's `k8s-file` `max-size` option.
- Images are pinned to release tags and multi-architecture digests.
- The WireGuard key is mounted as a Compose secret rather than placed in
  container environment metadata.

`label=disable` disables SELinux separation for the entire affected container.
It is retained because the SELinux-enabled Podman VM previously denied the TUN
device and macOS bind mounts. Rootless execution is therefore mandatory. Retest
this workaround one service at a time after Podman upgrades; do not remove it
from all services without successful connection, write, synchronization, and
kill-switch tests.

## One-time setup

### 1. Select rootless Podman

```sh
podman system connection default podman-machine-default
podman info --format '{{.Host.Security.Rootless}}'
```

The second command must print `true`. Both `start-stack.sh` and
`check-connection.sh` fail closed if the effective connection is rootful.

Project Compose operations go through `./stack-compose.sh`. It fixes the project
name, absolute Compose file, and explicit `.env` file, so inherited or dotenv
`COMPOSE_*` controls cannot redirect a lifecycle command to another project.

### 2. Configure local paths

```sh
cp .env.example .env
chmod 600 .env
```

Set `DOWNLOADS_PATH` to an existing absolute directory and optionally adjust
`TZ`. For example:

```dotenv
DOWNLOADS_PATH=/Users/nicolas/Downloads/qbit
TZ=Europe/Berlin
```

Create the download directory before starting the stack and keep it private to
the local account unless sharing is intentional.

### 3. Add the Proton WireGuard key

In Proton VPN, generate a GNU/Linux WireGuard configuration. Enable **NAT-PMP
(Port Forwarding)** under the VPN options if you intend to use the port-forwarding
startup mode. Copy only the `PrivateKey` value from its `[Interface]` section:

```sh
mkdir -p secrets
chmod 700 secrets
printf '%s\n' 'the-exact-PrivateKey-value' > secrets/wireguard_private_key
chmod 600 secrets/wireguard_private_key
```

Do not copy the full WireGuard configuration or its server public key. The
secret file is ignored by Git.

### 4. Start

```sh
./start-stack.sh
```

To choose the VPN mode and exit countries from an interactive menu, run:

```sh
./start-stack.sh --interactive
```

The country menu is a scrollable checklist of every country compatible with the
selected mode, read from the server catalog Gluetun writes to
`state/servers/protonvpn.json`. The countries currently in effect are preselected
and shown first. Use the arrow keys to move, Space to select or deselect, `A` to
select all, `N` to clear all, `D` to restore the built-in default list, and Enter
to confirm.

`D` reselects the thirteen countries `compose.yaml` falls back to, which is how
you get back to the shipped privacy-ranked set after saving a narrower one. In a
mode that does not offer all of them — Proton runs Secure Core exits in six of
the thirteen — it selects those it can and says how many it had to leave out.

The mode menu offers:

1. **Port forwarding** (the default): selects Proton P2P servers, obtains a
   forwarded port, and synchronizes it to qBittorrent.
2. **Secure Core**: selects Proton's multi-hop servers and disables port
   forwarding.
3. **Port forwarding off**: uses ordinary single-hop servers without requesting
   a forwarded port.

Because the catalog is written by Gluetun itself, `--interactive` needs one
ordinary `./start-stack.sh` run to have happened first; until then the menu
reports that the catalog does not exist yet.

For unattended use, set the choice explicitly:

```sh
VPN_MODE=port-forwarding ./start-stack.sh
VPN_MODE=secure-core ./start-stack.sh
VPN_MODE=port-forwarding-off ./start-stack.sh
SERVER_COUNTRIES='Switzerland,Chile' ./start-stack.sh
```

Whenever a run selects something other than what is already in effect, the
script records it in `.env`, which Compose reads:

```sh
VPN_MODE=secure-core
VPN_PORT_FORWARDING=off
PORT_FORWARD_ONLY=off
SECURE_CORE_ONLY=on
SERVER_COUNTRIES=Switzerland,Chile
```

The three Gluetun switches are derived from the selected mode, and they are what
Compose substitutes into `compose.yaml`; recording them makes later rendering
through `start-stack.sh` or `stack-compose.sh` reproduce the same mode instead
of falling back to the defaults there. `VPN_MODE` is written alongside them as
the readable label for that triple — `start-stack.sh` reads the mode back from
the switches, not from `VPN_MODE`, so changing that line alone has no effect. To
change modes, run the script with `VPN_MODE=...` in the environment, or use
`--interactive`, and let it rewrite the whole block. A run that selects nothing
new leaves `.env` alone, so values you set there by hand are honoured rather
than overwritten. Country names are accepted only from a narrow label grammar
before the comma-separated value can be written back to `.env`.

When port forwarding is disabled, the script binds qBittorrent to `tun0` with
listen port `6881`. Override that local, unforwarded listen port with
`QBT_UNFORWARDED_PORT`; it must be between 1 and 65535. The port remains
unreachable from the public internet unless the remote peer initiated the
connection or another mapping mechanism exists.

The script verifies rootless execution, local file permissions, the download
path, and qBittorrent's required privacy settings. On a fresh installation it
copies the tracked sanitized seed from
`qbittorrent/defaults/qBittorrent.conf` into the ignored runtime directory. It
never overwrites an existing qBittorrent configuration. It also validates the
tracker synchronization script before Compose starts any container.

Before starting Compose, it downloads the monthly DB-IP City Lite database when
the local copy is missing or more than 35 days old. The database is stored under
the ignored `geoip/` directory and is queried locally; the exit IP is not sent to
a geolocation API. The download is currently about 59 MiB and expands to roughly
124 MiB on disk. Downloads and redirects are HTTPS-only, the compressed transfer
is capped at 96 MiB, and streaming decompression stops at 192 MiB. The included
reader uses only Python's standard library, so there is no runtime package
installation. `GEOIP_DB_PATH` moves the database (default
`geoip/dbip-city-lite.mmdb`, resolved relative to the project),
`GEOIP_DB_MAX_AGE_DAYS` changes the 35-day refresh threshold, and
`GEOIP_ARCHIVE_MAX_BYTES` / `GEOIP_DATABASE_MAX_BYTES` override the two size
limits.

After Compose starts, the script waits for Gluetun to report healthy, applies the
non-forwarded qBittorrent binding when the mode calls for it, and then runs
`check-connection.sh`, retrying until it passes. The whole settling phase shares
one three-minute budget; set `STARTUP_TIMEOUT_SECONDS` to a different positive
number if the initial VPN connection regularly takes longer. Waiting on the
container's health status first keeps the script from repeatedly issuing the
check's two public-IP requests while the tunnel is still coming up. A successful
start ends by printing the VPN exit IP and its approximate city/region/country.
If DB-IP cannot be reached and no usable local database exists, startup continues
and reports that the approximate location is unavailable; GeoIP is informational,
not part of the connection-safety gate. Once container creation begins, startup
is transactional: any partial start, failed check, or inconclusive check tears
the project back down instead of leaving an unverified stack running.

Inspect startup with:

```sh
./stack-compose.sh ps
./stack-compose.sh logs --tail 100 gluetun
./stack-compose.sh logs --tail 100 qbittorrent
./stack-compose.sh logs --tail 100 trackers-sync
```

Shut it down again with `./stop-stack.sh`, described under
[Stop the stack](#stop-the-stack).

## Open qBittorrent

Open <http://127.0.0.1:8080>. The username is `admin`. On first startup,
qBittorrent writes a temporary password to its container log:

```sh
./stack-compose.sh logs qbittorrent
```

Sign in and immediately replace the temporary password under **Tools → Options
→ Web UI → Authentication**.

The tracked seed intentionally contains no password hash, cookies, torrent
state, dynamic port, or user-specific host path. The ignored live configuration
provides:

- initial fail-closed torrent binding to `lo` and port `0`;
- localhost Web API authentication bypass required by Gluetun's official port
  synchronization integration;
- anonymous mode;
- disabled Local Peer Discovery and qBittorrent-managed UPnP/NAT-PMP;
- enabled CSRF, clickjacking, and host-header protections;
- DHT and PeX enabled for public-torrent availability;
- required peer encryption, so unencrypted peer connections are neither offered
  nor accepted.

Only Gluetun, qBittorrent, and the tracked `trackers-sync` service should share
this namespace. The synchronizer can reach qBittorrent's namespace-local Web API
without authentication because the existing port-forward integration requires
localhost authentication bypass. Do not add another container to the namespace;
it would receive the same API access, plus Gluetun's control server on
`127.0.0.1:8000`, whose public routes report the exit address and can stop the
VPN without credentials.

## Automatic tracker synchronization

The `trackers-sync` service downloads
[`trackers_best.txt`](https://github.com/ngosang/trackerslist/blob/master/trackers_best.txt)
through Gluetun when the stack starts and every 24 hours thereafter. The upstream
project updates this curated 20-tracker list daily.

The floating `master` URL is intentional so the list can change automatically.
HTTPS transport and syntactic validation do not establish that its contents are
trustworthy: the upstream project controls which tracker endpoints receive public
torrent infohashes and the VPN exit address. Keep synchronization enabled only
while that trust boundary is acceptable.

Before changing qBittorrent, the synchronizer rejects oversized input, invalid
URLs, and unexpectedly large lists, then removes blank lines and duplicates. A
valid list is written through qBittorrent's Web API as its automatic tracker list
for newly added torrents. A failed download leaves the current qBittorrent
setting unchanged. An API update or readback failure retries after five minutes;
success is logged only after qBittorrent returns the exact normalized list.

This qBittorrent preference affects only torrents added after synchronization;
it does not modify existing torrents. qBittorrent does not document an exclusion
for private torrents, so automatically appending public trackers may violate a
private tracker's rules. This stack assumes the feature is used for public
torrents; stop and remove `trackers-sync` and clear the automatic tracker setting
before adding private-tracker torrents.

Inspect synchronization logs with:

```sh
./stack-compose.sh logs --tail 100 trackers-sync
```

The service reuses the pinned Gluetun image, runs as UID/GID `65534`, drops all
capabilities, and has no writable persistent volume. Its only writable path is a
size-limited ephemeral `/tmp` used while validating each downloaded list.

## Proton VPN modes

The startup selection maps to Gluetun as follows:

| Startup mode | `VPN_PORT_FORWARDING` | `PORT_FORWARD_ONLY` | `SECURE_CORE_ONLY` |
| --- | --- | --- | --- |
| Port forwarding | `on` | `on` | `off` |
| Secure Core | `off` | `off` | `on` |
| Port forwarding off | `off` | `off` | `off` |

`vpn-mode.sh` holds this table once and is sourced by both `start-stack.sh`,
which turns a mode into switches, and `check-connection.sh`, which turns the
running container's switches back into a mode. Any other combination is reported
rather than interpreted.

In port-forwarding mode, Proton assigns a random port. Gluetun's official up
command configures qBittorrent to listen on that port via `tun0`, with
random-port selection and UPnP disabled. The down command sets the port to `0`
and interface to `lo`, including during VPN reconnects.

Secure Core is Proton's predefined multi-hop service. It cannot be combined with
this stack's Proton port forwarding: the bundled server catalog has no server
marked for both features. It also adds latency and generally reduces throughput.
The ordinary port-forwarding-off mode avoids that multi-hop cost but does not
provide inbound reachability for qBittorrent.

`QBT_TORRENTING_PORT` is deliberately unset. The official qBittorrent image
would otherwise reapply a static command-line port after every qBittorrent
restart.

The current Gluetun v3 status file can be inspected with:

```sh
./stack-compose.sh exec gluetun cat /tmp/gluetun/forwarded_port
```

That file is planned for deprecation in Gluetun v4. Migrate monitoring to the
authenticated control API before upgrading to v4. Control port `8000` is bound
to the namespace loopback; do not move it off `127.0.0.1` without route-specific
authentication and TLS where appropriate. On v3.41.3 its settings routes require
authentication, but `GET /v1/publicip/ip`, `GET /v1/vpn/status` and
`PUT /v1/vpn/status` do not.

## Verify the live connection

After all three services are running:

```sh
./check-connection.sh
```

The verifier checks:

- effective Podman execution is rootless;
- Gluetun, qBittorrent, and the tracker synchronizer are running, and Gluetun is
  healthy;
- the Web UI is published only on `127.0.0.1:8080`;
- the Web UI answers an unauthenticated request from the Mac with `403`;
- automatic tracker addition is enabled with a non-empty, bounded list;
- DNS and HTTPS work through Gluetun and its public IP differs from the Mac;
- qBittorrent is bound to `tun0` with a positive listen port;
- in port-forwarding mode, that port equals Proton's forwarded port;
- random-port and qBittorrent UPnP/NAT-PMP settings remain disabled;
- peer encryption is required rather than merely preferred.

The Web UI probe guards the one assumption the stack cannot enforce itself.
qBittorrent grants unauthenticated admin access to any client whose source
address is loopback, which is what Gluetun's port-forward hook and the tracker
synchronizer rely on. Podman gives host connections a bridge address instead, so
the Mac still needs the password — but if a Podman change ever preserved the
host loopback address, every local process would silently gain admin API access,
including the preferences that run an external program on torrent completion.

### Leak shutdown

A VPN exit address equal to the Mac's public address means traffic is leaving
through the host connection rather than the tunnel. The verifier treats that as
final: it stops qBittorrent, the tracker synchronizer, and Gluetun with
`--time 0`, bypassing the 30-minute graceful-stop window, then runs
`./stack-compose.sh down`. Stopping the containers explicitly also keeps the
`unless-stopped` restart policy from bringing the leak back.

| Exit status | Meaning |
| ----------- | ------- |
| `0` | every check passed |
| `1` | a check failed: the stack is running, but not as configured |
| `2` | a check could not be run, so no verdict was reached |
| `3` | leak detected, every service stopped |
| `4` | leak detected, at least one container could not be stopped |

Only a positive match triggers a shutdown. Statuses `1` and `2` both leave the
stack alone, and the difference between them matters: `1` is a verdict about the
stack, `2` is the absence of one. A Mac with no network, an IP service that is
down, and a Web UI that never answers all produce `2` — none of them says
anything about where the container's traffic is going, and every check that did
run had to pass to get that far.

`start-stack.sh` retries both until its deadline and then reports which of the
two it ended on; it aborts immediately on `3` or `4`. Any non-passing startup
result exits non-zero and removes the project, because the script promises a
verified running stack. Direct invocations of `check-connection.sh` retain the
table's behavior: statuses `1` and `2` do not alter an already-running stack.

Note the corollary: if the Mac itself is on the same VPN as the stack, both
addresses can legitimately match and the stack will be stopped. That is the
intended fail-closed direction.

The VPN exit IP and its approximate DB-IP Lite location are always printed. To
additionally print the Mac's public IP:

```sh
SHOW_IPS=1 ./check-connection.sh
```

GeoIP is an estimate: VPN endpoints are commonly registered to a provider or
nearby network location, so it should not be treated as the server's exact
physical position. When the database is missing or has no entry for the exit IP,
the location line reports why instead of failing the check.

Refresh the local database without restarting the stack with:

```sh
./update-geoip.sh
```

DB-IP Lite is updated monthly, has reduced coverage and accuracy compared with
the commercial database, and is licensed under CC BY 4.0. IP geolocation data is
provided by [DB-IP.com](https://db-ip.com).

If the Mac itself already uses the same VPN exit, disconnect that VPN before
running the comparison. This script does not replace a dedicated DNS leak test.

## Stop the stack

```sh
./stop-stack.sh
```

The services are stopped in reverse dependency order — the tracker
synchronizer, then qBittorrent, then Gluetun. qBittorrent and the synchronizer
live in Gluetun's network namespace, so both have to be gone before the tunnel
is: stopping qBittorrent first is what lets its `stopped` tracker announcements
still leave through the VPN instead of failing on an interface that no longer
exists.

Each service is given the graceful window `compose.yaml` declares for it, read
back from the container so that window stays defined in one place. qBittorrent's
is 30 minutes. A service that ignores `SIGTERM` for its whole window is killed
and reported rather than passed over: a killed qBittorrent may not have written
its session state.

The script then runs Compose `down --remove-orphans` through the fixed project
wrapper and verifies the result:

- no container from this Compose project remains, running or stopped;
- the project network is gone;
- nothing answers on `127.0.0.1:8080`, the only port the stack publishes.

Like the other scripts it refuses to run against a rootful Podman connection,
where it would inspect a different engine, find nothing, and report a rootless
stack that is still running as stopped.

To cut the graceful window short:

```sh
./stop-stack.sh --timeout 30
./stop-stack.sh --timeout 0
```

The value replaces every service's `stop_grace_period` for that run. `0` sends
`SIGTERM` and kills immediately, which reports every service as unclean and can
cost qBittorrent unsaved session state; prefer it only when the stack has to be
gone now. `check-connection.sh` uses that same immediate teardown by itself when
it reaches a leak verdict.

| Exit status | Meaning |
| ----------- | ------- |
| `0` | every service stopped and was removed, and each exited cleanly |
| `1` | the teardown is incomplete: something still exists or still listens |
| `2` | everything is stopped and removed, but a service did not exit cleanly |

Status `2` still means the stack is down. It separates *how* a service stopped
from *whether* it stopped, so an unclean qBittorrent exit is visible instead of
being averaged into an overall success.

Running the script against an already stopped stack is safe and useful: it
reports that there is nothing to stop, removes anything left over, and still
verifies that the containers, the network, and the published port are gone.

## DNS privacy

Gluetun forwards DNS over TLS through the VPN and randomly selects Cloudflare or
Google for each upstream query. DNS caching and malicious-domain blocking are
enabled; upstream IPv6 is disabled.

No plaintext or LAN resolver is configured. Do not add
`DNS_UPSTREAM_PLAIN_ADDRESSES` or `FIREWALL_OUTBOUND_SUBNETS` casually. A LAN
subnet can leak DNS or overlap Proton's WireGuard/NAT-PMP route and break port
forwarding.

Ad and surveillance blocklists remain off because they can break trackers and
web seeds. Enable them only after testing. Cloudflare plus Quad9 can replace
Google if that resolver tradeoff is preferred.

## VPN server selection

The country filter is:

```text
Switzerland,Chile,Costa Rica,Taiwan,Mauritius,Argentina,Mongolia,Korea,Panama,South Africa,Brazil,Ghana,Senegal
```

It prioritizes the documented jurisdictional ranking over latency and does not
select the fastest endpoint. Narrow it to Switzerland or a smaller nearby pool
if measured throughput matters more than geographic diversity. Avoid pinning a
single hostname unless reduced availability is acceptable. See
[the complete country ranking](./proton-country-privacy-ranking.md).

In Secure Core mode this remains an exit-country filter. Only countries in the
list that Proton currently offers as Secure Core exits can match; Gluetun chooses
the corresponding protected entry route from its server catalog.

Keep Gluetun's default WireGuard MTU unless measurements show fragmentation or
poor throughput; tune it only with before-and-after tests.

## Updates

Automatic server-data updates are disabled. Gluetun v3.41.3's Proton updater
requires Proton account credentials and waits for a full configured interval of
continuous process uptime before its first run. Full Proton account credentials
are therefore not stored in this stack.

Use deliberate upgrades instead:

1. Read the Gluetun and qBittorrent release notes.
2. Update each release tag and multi-architecture digest in `compose.yaml`; the
   anchored Gluetun image reference is shared by `gluetun` and `trackers-sync`.
3. Run `./stack-compose.sh config --quiet`.
4. Run `./stack-compose.sh pull`.
5. Run `./start-stack.sh`; it recreates changed services, verifies them, and
   rolls the project back if verification does not pass.

Step 5 reads the mode and countries recorded in `.env`, so a selection made
earlier survives the upgrade.

A future stable Gluetun release may include
`UPDATER_PREFER_DIRECT_DOWNLOAD=yes`, which can refresh server data without
Proton credentials. Do not enable it while pinned to v3.41.3, where it is not
available.

## Restart and reboot behavior

```sh
./stack-compose.sh restart
./check-connection.sh
./stop-stack.sh
```

Compose restarts qBittorrent and the tracker synchronizer after explicit
Compose-controlled Gluetun restarts or recreations. It also restarts the
synchronizer after explicit qBittorrent restarts. Gluetun's internal VPN
auto-healing remains the primary recovery mechanism; do not deploy an auto-healer
that restarts only the Gluetun container.

`restart: unless-stopped` handles runtime process exits. Restoring containers
after a Podman VM reboot additionally requires the rootless user
`podman-restart.service`, and starting the VM after macOS login is a separate
host policy. Enable those only if automatic boot-time torrenting is desired.

## Data, backups, and Git

Tracked declarative files include Compose configuration, scripts, documentation,
and the sanitized qBittorrent seed. Git ignores:

- `.env`;
- `secrets/wireguard_private_key`;
- live qBittorrent configuration, password hashes, cookies, and torrent state;
- Gluetun's downloaded server state.

Back up the ignored qBittorrent runtime directory and WireGuard secret using an
encrypted backup system. The Gluetun server catalog can be recreated, and bulk
download data can follow a separate retention policy. Periodically test restore
into a temporary directory rather than assuming a backup is usable.

## Troubleshooting

- **Rootless preflight fails:** run
  `podman system connection default podman-machine-default` and verify
  `podman info` reports rootless execution.
- **Missing secret:** ensure `secrets/wireguard_private_key` contains only the
  WireGuard `PrivateKey` value and has mode `600`.
- **Port forwarding unavailable:** confirm port-forwarding mode was selected and
  the Proton-generated configuration had NAT-PMP enabled, inspect Gluetun logs,
  and run `check-connection.sh`.
- **No server found in Secure Core mode:** the configured country list contains
  no currently available Secure Core exit; inspect Gluetun's server list or
  broaden `SERVER_COUNTRIES`.
- **`dependency failed to start: container ... is unhealthy`:** Gluetun did not
  connect within its health grace period, so Compose gave up on the services
  that wait for it. Inspect `./stack-compose.sh logs gluetun`; if the first Proton
  handshake is legitimately slow on this network, raise `start_period` in the
  Gluetun `healthcheck` block.
- **Country menu reports a missing catalog:** run `./start-stack.sh` once without
  `--interactive` so Gluetun writes `state/servers/protonvpn.json`.
- **TUN or bind-mount denial:** inspect `/dev/net/tun` inside the VM and SELinux
  denials. Retain `label=disable` until a narrower configuration is proven.
- **qBittorrent prerequisite failure:** compare the ignored live configuration
  with `qbittorrent/defaults/qBittorrent.conf`; do not overwrite live state
  without a backup.
- **Write errors:** verify `DOWNLOADS_PATH`, `qbittorrent/config`, and their
  contents remain writable through rootless Podman.
- **Distant or slow exit:** narrow `SERVER_COUNTRIES` and retest before changing
  MTU or other tunnel internals.
