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
- qBittorrent has a read-only root filesystem, a temporary `/tmp`, restrictive
  `077` process umask, and a 30-minute graceful-stop window.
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

In Proton VPN, generate a GNU/Linux WireGuard configuration and enable
**NAT-PMP (Port Forwarding)** under the VPN options. Copy only the `PrivateKey`
value from its `[Interface]` section:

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

The script verifies rootless execution, local file permissions, the download
path, and qBittorrent's required privacy settings. On a fresh installation it
copies the tracked sanitized seed from
`qbittorrent/defaults/qBittorrent.conf` into the ignored runtime directory. It
never overwrites an existing qBittorrent configuration. It also validates the
tracker synchronization script before Compose starts any container.

Inspect startup with:

```sh
podman compose ps
podman compose logs --tail 100 gluetun
podman compose logs --tail 100 qbittorrent
podman compose logs --tail 100 trackers-sync
```

## Open qBittorrent

Open <http://127.0.0.1:8080>. The username is `admin`. On first startup,
qBittorrent writes a temporary password to its container log:

```sh
podman compose logs qbittorrent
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
- peer encryption in `Prefer encryption` mode.

Only Gluetun, qBittorrent, and the tracked `trackers-sync` service should share
this namespace. The synchronizer can reach qBittorrent's namespace-local Web API
without authentication because the existing port-forward integration requires
localhost authentication bypass. Do not add another container to the namespace;
it would receive the same API access.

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
podman compose logs --tail 100 trackers-sync
```

The service reuses the pinned Gluetun image, runs as UID/GID `65534`, drops all
capabilities, and has no writable persistent volume. Its only writable path is a
size-limited ephemeral `/tmp` used while validating each downloaded list.

## Proton port forwarding

`VPN_PORT_FORWARDING=on` enables Gluetun's native Proton integration, and
`PORT_FORWARD_ONLY=on` restricts selection to compatible P2P servers. Proton
assigns a random port.

Gluetun's official up command configures qBittorrent to listen on that port via
`tun0`, with random-port selection and UPnP disabled. The down command sets the
port to `0` and interface to `lo`, including during VPN reconnects.

`QBT_TORRENTING_PORT` is deliberately unset. The official qBittorrent image
would otherwise reapply a static command-line port after every qBittorrent
restart.

The current Gluetun v3 status file can be inspected with:

```sh
podman compose exec gluetun cat /tmp/gluetun/forwarded_port
```

That file is planned for deprecation in Gluetun v4. Migrate monitoring to the
authenticated control API before upgrading to v4; do not expose control port
`8000` without route-specific authentication and TLS where appropriate.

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
- automatic tracker addition is enabled with a non-empty, bounded list;
- DNS and HTTPS work through Gluetun and its public IP differs from the Mac;
- qBittorrent is bound to `tun0`;
- qBittorrent's port equals Proton's forwarded port;
- random-port and qBittorrent UPnP/NAT-PMP settings remain disabled.

Public IP values are not printed by default. To display them:

```sh
SHOW_IPS=1 ./check-connection.sh
```

If the Mac itself already uses the same VPN exit, disconnect that VPN before
running the comparison. This script does not replace a dedicated DNS leak test.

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
3. Run `podman compose config --quiet`.
4. Run `podman compose pull`.
5. Run `podman compose up -d`.
6. Run `./check-connection.sh`.

A future stable Gluetun release may include
`UPDATER_PREFER_DIRECT_DOWNLOAD=yes`, which can refresh server data without
Proton credentials. Do not enable it while pinned to v3.41.3, where it is not
available.

## Restart and reboot behavior

```sh
podman compose restart
podman compose down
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
- **Port forwarding unavailable:** confirm the Proton-generated configuration
  had NAT-PMP enabled, inspect Gluetun logs, and run `check-connection.sh`.
- **TUN or bind-mount denial:** inspect `/dev/net/tun` inside the VM and SELinux
  denials. Retain `label=disable` until a narrower configuration is proven.
- **qBittorrent prerequisite failure:** compare the ignored live configuration
  with `qbittorrent/defaults/qBittorrent.conf`; do not overwrite live state
  without a backup.
- **Write errors:** verify `DOWNLOADS_PATH`, `qbittorrent/config`, and their
  contents remain writable through rootless Podman.
- **Distant or slow exit:** narrow `SERVER_COUNTRIES` and retest before changing
  MTU or other tunnel internals.
