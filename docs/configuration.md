# Configuration

[Docs](README.md) / **Settings** · [Command reference](commands.md) · [Troubleshooting](troubleshooting.md)

For a typical installation, set `DOWNLOADS_PATH` and optionally `TZ`.
The default VPN mode handles port forwarding for you.

## What to change where

| Task | Where to start |
| --- | --- |
| [Move downloads](maintenance.md#change-the-downloads-folder) or change time zone | [Your `.env` file](#the-env-file) |
| Pick countries or a VPN mode | [Interactive selection](vpn-modes.md#switch-modes) |
| Keep the Mac’s IP comparison separate from the VPN’s | [IP echo services](#your-own-ip-echo-service) |
| Give a slow start more time | [Identify which timeout expired](troubleshooting.md#start-timed-out) |
| Change runtimes | [Switch safely](maintenance.md#switch-runtimes) |
| Adjust the monitor or alerts | [Monitor settings](#monitor-stacksh) |
| Share the VPN with other apps or run VPN-only | [Shared VPN proxy & stack profile](#shared-vpn-proxy--stack-profile) |
| Add torrents via CLI, watch folder, or third-party clients | [Clients & Automation](clients.md) |

**Advanced reference** · [Script settings](#script-settings) · [Tracker sync](#sync-trackerssh) · [Enforced qBittorrent settings](#qbittorrent-settings-the-stack-enforces) · [Compose settings](#settings-fixed-in-composeyaml)

## The `.env` file

[Create a private copy](getting-started.md#choose-a-downloads-folder) of
[`.env.example`](../.env.example) in the project folder. Use a regular file
with mode `600`. Here’s what a minimal installation might contain.

```dotenv
DOWNLOADS_PATH=/Users/you/Torrents
TZ=Europe/Berlin
```

- **`DOWNLOADS_PATH` is required in the default `full` profile** (not
  required when `STACK_PROFILE=vpn-only`). Replace the example with the
  absolute path to an existing, writable folder shared with the VM. qBittorrent
  sees it as `/downloads`. Use a dedicated folder outside the checkout. The
  preflight rejects the checkout, its parents and protected locations such
  as `secrets/`, `.monitor/` and `qbittorrent/`, including aliases. It also
  rejects iCloud Drive and other cloud-synced folders under `~/Library`,
  which would upload your downloads outside the tunnel.
- **`TZ`** sets the IANA time zone for Gluetun and qBittorrent. It defaults
  to `Europe/Berlin`. Another example is `America/New_York`.
- **`TORRENT_WATCH_PATH`** (optional, `full` profile only) mounts an existing,
  writable folder read-write at `/watch` via [`compose.watch.yaml`](../compose.watch.yaml)
  and registers `/watch` in `watched_folders.json` on start. Must be separate
  from `DOWNLOADS_PATH` and stack directories. qBittorrent deletes imported
  `.torrent` files from `/watch`; see [Clients & Automation](clients.md#opt-in-watch-folder-torrent_watch_path).

### Shared VPN proxy & stack profile

These optional `.env` settings let other macOS apps, CLI tools, and external
containers share Gluetun’s verified WireGuard tunnel through the isolated
`vpn-proxy` HTTP/HTTPS `CONNECT` guard ([architecture details](architecture.md#shared-vpn-httphttps-connect-proxy-opt-in)):

```dotenv
STACK_PROFILE=full
VPN_PROXY_ENABLED=1
VPN_PROXY_PORT=8888
```

- **`STACK_PROFILE`** (default `full`) · Choose `full` (Gluetun + qBittorrent
  + optional tracker sync + optional proxy) or `vpn-only` (Gluetun + `vpn-proxy`
  only, omitting qBittorrent, tracker sync, `DOWNLOADS_PATH`, and port `8080`).
  `vpn-only` requires `VPN_PROXY_ENABLED=1` (enabled automatically if unset)
  and does not allow `VPN_MODE=port-forwarding` (use `port-forwarding-off` or
  `secure-core`).
- **`TRACKER_MODE`** (default `public`) · Choose `public` (runs `trackers-sync`
  via `compose.trackers*.yaml` with DHT, PeX, Anonymous Mode on, and required
  encryption `1`) or `private` (omits `trackers-sync`, forbids stray containers,
  disables DHT/PeX/LSD/auto-trackers and Anonymous Mode, clears saved tracker
  lists and `additional_trackers_from_url.txt`, and allows encryption `0` or `1`).
  Switch safely with `gluetun-stack config set --tracker-mode <mode>` while
  stopped or `gluetun-stack reconnect --tracker-mode <mode>` while running.
- **`VPN_PROXY_ENABLED`** (default `0`, or `1` under `STACK_PROFILE=vpn-only`) ·
  Set `1` to publish the authenticated HTTP/HTTPS `CONNECT` proxy guard on
  `127.0.0.1:${VPN_PROXY_PORT}`. Startup automatically generates four random
  mode-600 secret files under `secrets/` (`proxy_client_user`,
  `proxy_client_password`, `proxy_upstream_user`, `proxy_upstream_password`).
  Use `gluetun-stack proxy url`, `gluetun-stack proxy env`,
  `gluetun-stack proxy rotate-credentials`, or `gluetun-stack run -- CMD`
  to use and rotate credentials.
- **`VPN_PROXY_PORT`** (default `8888`) · Loopback port on `127.0.0.1` for
  `vpn-proxy`. Accepts `1024` through `65535`, excluding reserved internal
  ports (`8000`, `8080`, `8889`) and `QBT_UNFORWARDED_PORT`.
- **Host-side completion webhooks (`TORRENT_COMPLETE_WEBHOOK_*`)** · By default,
  host completion webhooks send the torrent name and infohash directly from
  your Mac’s network interface (ignoring ambient host proxies). If you want to
  avoid exposing your Mac’s real IP alongside torrent metadata to an external
  webhook receiver, enable `VPN_PROXY_ENABLED=1` and set
  `TORRENT_COMPLETE_WEBHOOK_VIA_PROXY=1` (or `gluetun-stack config set
  --complete-webhook-via-proxy on`) to route non-loopback webhooks fail-closed
  through the verified local `vpn-proxy`.

- **Safety alerts (`SAFETY_ALERT_WEBHOOK_ENABLED`)** · With `1`, leak and shutdown
  alerts also go to the completion webhook. Off by default.
  [Set it up and test it](commands.md#gluetun-stack-alerts)

You can also configure these via `gluetun-stack config set --profile ... --proxy on|off --proxy-port ...`
or in `Gluetun Stack.app` (**Settings → VPN**).

A variable exported in your shell overrides the same setting in `.env`, and
`.env` overrides the Compose default. This applies to `start`, `check`, `stop`,
`monitor` and `compose` in that shell. The other `gluetun-stack` commands and the
Mac app read only `.env`, so save a setting that you want to keep. Startup prints
a `NOTE:` when any of the eight per-start overridable settings
(`STACK_PROFILE`, `TRACKER_MODE`, `VPN_PROXY_ENABLED`, `VPN_PROXY_PORT`,
`VPN_SOCKS5_ENABLED`, `VPN_SOCKS5_PORT`, `WIREGUARD_MTU`, or
`TORRENT_WATCH_PATH`) differs from `.env`. Most script settings belong in your
shell. The two IPv4 echo URLs below can also live in `.env`.

### Your own IP echo service

The checker compares the VPN exit address with two addresses measured
outside the tunnel. By default, the same service sees all three requests.

- `IP_CHECK_URL` receives the request through Gluetun. It defaults
  to `https://api.ipify.org`.
- `HOST_IP_CHECK_URL` receives the Mac and VM requests. It defaults to
  the value of `IP_CHECK_URL`.

To send only the Mac and VM comparisons to your own endpoint, set just
this line, using your own hostname.

```dotenv
HOST_IP_CHECK_URL=https://ip.example/ip
```

Leave `IP_CHECK_URL` at its default. This keeps your personal hostname out
of the VPN request and separates the real and VPN addresses across services.
[See who else receives information](verification.md#trust-boundaries).

Both URLs must use HTTPS and return a single IPv4 address as plain text
without redirects. An empty value, a rate limit or an unreadable response
makes that comparison inconclusive (`UNKNOWN:`). Avoid interpolation in
`.env`. The checker rejects `$` in unquoted or double-quoted values
and backslashes inside double quotes. Single-quoted strings are literal.

<details>
<summary>Hosting the baseline endpoint with nginx</summary>

Use a hostname with an IPv4 A record and working HTTPS. On a server that
sees the client’s actual address, an nginx location can return
`return 200 $remote_addr;` with `access_log off;`. A reverse proxy may
report its own address instead. Check the result locally before relying
on it.

</details>

### The managed block

After you [change VPN mode or save countries](vpn-modes.md), startup
updates these lines together. It replaces earlier definitions of those
keys, retains unrelated settings and writes the file at mode `600`.

```dotenv
VPN_MODE=secure-core
VPN_PORT_FORWARDING=off
PORT_FORWARD_ONLY=off
SECURE_CORE_ONLY=on
SERVER_COUNTRIES=Chile,Japan
```

- The three switches determine the mode. Editing the `VPN_MODE` label
  alone has no effect. Use `VPN_MODE=secure-core ./start-stack.sh` or
  `./start-stack.sh --interactive` to change it.
- A hand-edited `SERVER_COUNTRIES` in `.env` persists. A shell override
  alone applies to one run, even during a mode switch. The interactive
  picker saves the countries you confirm.
- The [default selection](vpn-modes.md#default-countries) contains 13
  countries. Once a local server catalog exists, at least one selected
  country must support the mode.

## Runtime selection

The first real start records the local engine, context or connection, and
endpoint in `.runtime.json` before creating containers. A dry run skips
that write. Without a saved or explicit target, scripts try the rootless
Podman connection `podman-machine-default`.

> [!IMPORTANT]
> Keep `.runtime.json` after stopping. Deleting it to force a switch can
> hide a stack on the old runtime. Follow [Switch runtimes](maintenance.md#switch-runtimes)
> or [Recover a missing record](troubleshooting.md#saved-runtime-missing).

Later commands verify the saved endpoint. They leave global defaults
alone. Both engines require a [Docker Compose 2.20.2+ provider](getting-started.md#choose-a-runtime).
Docker requires Engine 28+ for startup and live checks.

<details>
<summary>Record fields and ignored environment variables</summary>

The private JSON file is written at mode `600` and must be a regular,
unshared file owned by you.

- `engine` selects `docker` or `podman` and the corresponding overlay.
- `name` identifies the context or connection. Use up to 128 letters,
  digits, dots, underscores or hyphens, beginning with a letter or digit.
- `endpoint` records a local `unix://` socket or a Podman machine’s
  local `ssh://` endpoint.

Engine commands clear `DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_TLS_VERIFY`,
`DOCKER_CERT_PATH`, `CONTAINER_HOST`, `CONTAINER_CONNECTION` and `CONTAINER_SSHKEY`.

The [Compose wrapper](architecture.md#why-stack-composesh-exists) clears
`COMPOSE_FILE`, `COMPOSE_PROFILES`, `COMPOSE_ENV_FILES`,
`COMPOSE_DISABLE_ENV_FILE`, `COMPOSE_PATH_SEPARATOR` and `COMPOSE_STATUS_STDOUT`.
It sets `COMPOSE_PROJECT_NAME=gluetun-stack`,
`COMPOSE_IGNORE_ORPHANS=false` and `COMPOSE_REMOVE_ORPHANS=false`.

</details>

## Script settings

[Startup](#start-stacksh) · [Checker](#check-connectionsh) · [Monitor](#monitor-stacksh) · [GeoIP](#update-geoipsh) · [Trackers](#sync-trackerssh)

Set a variable before a command, as in `STARTUP_TIMEOUT_SECONDS=300 ./start-stack.sh`.
The monitor inherits the settings supplied to startup. Paths are relative
to the project folder. Temporary files use `TMPDIR` (default `/tmp`).

Use whole numbers with no leading zeroes for counts and intervals.
Use positive values unless a setting explicitly accepts `0`. For on/off
flags, `1` is on and `0` or empty is off.

### `start-stack.sh`

- `CHECK_ONLY` (default `0`) · Set `1` to [check without starting](verification.md#dry-run-what-it-checks).
  This can still change local files. Values such as `true` are refused.
- `VPN_MODE` (current mode) · Set `port-forwarding`, `secure-core` or
  `port-forwarding-off`. Startup also accepts menu numbers `1`, `2` and
  `3` respectively. It records a changed mode.
- `SERVER_COUNTRIES` (saved list or Compose default) · A comma-separated
  list of Gluetun names. Each starts with a letter or digit and may contain
  letters, digits, spaces and `.()'&-`, up to 80 characters.
- `QBT_UNFORWARDED_PORT` (default `6881`) · qBittorrent’s listen port when
  forwarding is off. Accepts `1` through `65535`, excluding reserved internal
  ports (`8000`, `8080`, `8889`) and `VPN_PROXY_PORT` when proxy is enabled.
- `STACK_PROFILE`, `VPN_PROXY_ENABLED`, and `VPN_PROXY_PORT` ·
  [Shared VPN proxy and stack profile](#shared-vpn-proxy--stack-profile).
- `STARTUP_TIMEOUT_SECONDS` (default `180`) · Shared settling time after
  Compose starts the services. A blocking call can exceed this budget.
  [Gluetun’s initial health check](troubleshooting.md#dependency-unhealthy)
  has a separate time limit.
- `MONITOR_DISABLE` (default `0`) · Set `1` to skip launching the monitor.
  The running stack then has no automatic rechecks.
- `AUTO_START_VM` (default `0`) · Set `1` to automatically wake a stopped
  pinned Colima VM (`colima start --activate=false`), Docker Desktop
  (`open -g -a /Applications/Docker.app`), or verified rootless Podman
  machine (`podman machine start`) when preflight finds the engine
  unreachable. Disabled during `CHECK_ONLY=1` dry runs, never switches
  runtimes, never mutates global defaults, and refuses policy violations
  (such as rootful Podman or non-Docker Colima profiles).
- `VM_START_TIMEOUT_SECONDS` (default `120`) · Maximum seconds to wait for
  automatic VM wake-up and readiness verification.

### `check-connection.sh`

- `IP_CHECK_URL` and `HOST_IP_CHECK_URL` · [IPv4 echo services and defaults](#your-own-ip-echo-service).
- `IPV6_CHECK_URL` (default `https://api6.ipify.org`) · An IPv6-only HTTPS
  echo service. The checker still inspects local routes when this is empty.
  With a global or NAT64 route, an empty URL or failed request leaves IPv6
  unverified (`UNKNOWN:`). An IPv6 address in the response triggers a leak stop.
- `SHOW_IPS` (default `0`) · Set `1` to print the public addresses of the
  Mac and VM alongside the VPN exit. Keep these private.
- `VPN_MODE` (unset) · Require the running mode to match one of the three
  mode names above. Startup supplies the name to its checks and monitor.
- `LISTEN_RECHECK_SECONDS` (default `2`) · Delay between up to three
  listener observations when a socket or `tun0` is missing, the address
  has changed, or local DNS-over-TLS is still starting. Accepts `0`.
- `GEOIP_DB_PATH` (default `geoip/dbip-city-lite.mmdb`) · Optional local
  location lookup. The updater uses the same path.
- `PROTON_CATALOG_PATH` (default `state/servers.json`) · Optional server
  name lookup. This override only affects the checker.

### `monitor-stack.sh`

A monitor launched [by hand](commands.md#monitor-stacksh) or
[at login](maintenance.md#monitor-at-login) uses its own environment.
An invalid setting stops the monitor. [Check readiness](maintenance.md#check-that-the-monitor-is-running)
after changing a setting.

- `MONITOR_TICK_SECONDS` (default `20`) · Poll local container and network state.
- `MONITOR_MIN_CHECK_INTERVAL_SECONDS` (default `60`) · Minimum gap between
  live checks. Accepts `0`.
- `MONITOR_BACKSTOP_SECONDS` (default `86400`) · Repeat the check about
  once a day even without an observed change. Set `0` to disable that schedule.
- `MONITOR_BACKSTOP_JITTER_SECONDS` (default `1800`) · Maximum random
  delay added to the scheduled check. Accepts `0`.
- `MONITOR_UNHEALTHY_GRACE_SECONDS` (default `180`) · Time allowed for a
  degraded or not-ready stack to recover before teardown.
- `MONITOR_MAX_CONSECUTIVE_UNKNOWN` (default `4`) · Alert after this many
  inconclusive checks or unreadable container polls in a row.
  Those results alone never trigger teardown.
- `MONITOR_ALERT_COMMAND` (unset) · Replace macOS notifications with your
  own command. Alerts still go to `.monitor/monitor.log`.

**Sleep/wake resilience:** Between ticks, a forward wall-clock jump of at
least `max(60, 3 * MONITOR_TICK_SECONDS)` seconds is treated as a system
wake event. On wake, the monitor resets `consecutive_unreadable`, queues a
fresh live check (`the system woke from sleep`) once containers settle, and
extends an active degraded or `not_ready` grace clock at most 3 times per
episode (clearing the cap only after a passing live check exit `0`).
Pending teardowns, observed safety failures (`1`), and leak verdicts
(`3`/`4`) are never delayed or bypassed.

<details>
<summary>How a custom alert command receives the message</summary>

The monitor uses `sh -c` and appends the message as the last argument.
For example, `MONITOR_ALERT_COMMAND=/usr/local/bin/notify-me` invokes
`/usr/local/bin/notify-me '…'`. Avoid including `"$1"` yourself or the
message appears twice. In a compound command only the last command
receives it.

The command has five seconds and 4 KiB of output. A failure or limit
violation logs `WARN: MONITOR_ALERT_COMMAND failed or exceeded its limits`.
Keep alert contents private.

</details>

### `update-geoip.sh`

- `GEOIP_DB_PATH` (default `geoip/dbip-city-lite.mmdb`) · A regular file.
  Symbolic links are refused.
- `GEOIP_DB_MAX_AGE_DAYS` (default `35`) · Refresh an older copy.
  Set `0` to force a download.
- `GEOIP_ARCHIVE_MAX_BYTES` (default `100663296`) · 96 MiB compressed limit.
- `GEOIP_DATABASE_MAX_BYTES` (default `201326592`) · 192 MiB expanded limit.

### `sync-trackers.sh`

These settings belong to the `trackers-sync` service inside
[`compose.trackers.yaml`](../compose.trackers.yaml). Its `environment` block
sets the first four. Add overrides for the others there. Editing the Mac’s
shell or `.env` alone has no effect on these values.

- `TRACKERS_URL` · HTTPS URL without spaces. Defaults to
  [ngosang’s public list](https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_best.txt).
- `QBITTORRENT_URL` · HTTP or HTTPS URL without spaces. Defaults to
  `http://127.0.0.1:8080` inside the shared network. A trailing slash is removed.
- `SYNC_INTERVAL_SECONDS` (default `86400`) · Wait after a successful sync.
- `RETRY_INTERVAL_SECONDS` (default `300`) · Wait after a failed sync.

<details>
<summary>Readiness, size limits and single-run mode</summary>

- `QBITTORRENT_READY_RETRY_SECONDS` (default `5`) · Pause between Web API polls.
- `QBITTORRENT_READY_MAX_ATTEMPTS` (default `60`) · Polls per sync attempt.
- `MAX_TRACKERS` (default `200`) · Maximum entries.
- `MAX_DOWNLOAD_BYTES` (default `65536`) · Maximum list size.
- `MAX_PREFERENCES_BYTES` (default `524288`) · Maximum preferences readback.
- `TRACKERS_SYNC_RUN_ONCE` (default `0`) · A value of `1` exits after a single
  pass. Keep `0` for this stack. The live check requires the service to run.

</details>

An invalid value can stop the service and cause `NOT READY:`.
[How synchronization affects new torrents](maintenance.md#tracker-synchronization)

## qBittorrent settings the stack enforces

Set your own Web UI password and keep the privacy settings below.
Startup checks the active profile and any pending `qBittorrent_new.conf`.
The live check reads running values over the Web API. A violation can
block startup or trigger [monitor teardown](verification.md#what-the-results-mean).

### Connections and peers

- Require peer encryption (`Session\Encryption=1`), enable anonymous mode
  and turn off Local Peer Discovery. The seed enables DHT and peer exchange
  for public torrents.
- Leave qBittorrent’s router UPnP and NAT-PMP off. Proton’s NAT-PMP
  option is separate. Gluetun requests the forwarded port from Proton.
- Bind to `tun0` while running. The file may also specify `lo` while parked.
  Keep random port selection off. The checker allows the value reported
  by qBittorrent while [parked on port zero](architecture.md#checker-design-notes).
- Leave the explicit interface address and tracker announce IP blank.
  Set the BitTorrent proxy type to `None`.
- Keep SSRF mitigation, HTTPS tracker certificate validation, and
  privileged-port peer blocking (`< 1024`) on, and keep peer reverse-DNS
  lookups and the WebTorrent STUN server (`webtorrent_stun_server`) disabled.
  The seed also appends `.!qB` to incomplete files and sets a short tracker
  stop timeout (`2s`) for clean shutdowns.

### Web UI and automation

- Keep CSRF protection, clickjacking protection and Host header validation on.
- Leave Web UI UPnP, subnet authentication bypass and reverse-proxy support off.
- Leave **Run external program** off for both added and finished torrents.
- The namespace-local bypass (`WebUI\LocalHostAuth=false` under
  `[Preferences]` on qBittorrent 5.2 and earlier, or `LocalHostAuth=false`
  under `[WebUI]` once qBittorrent 5.3+ migrates the file to
  `MigrationVersion >= 11`) lets Gluetun and tracker sync use the API. Your
  Mac still needs a password.
  [Never join another service to that network.](architecture.md#security-model)

<details>
<summary>Which checks run against saved files?</summary>

If `qbittorrent/config/qBittorrent/config/qBittorrent.conf` is missing,
startup installs the [sanitized seed](../qbittorrent/defaults/qBittorrent.conf).
Existing profiles keep their contents and mode `600`; when upgrading from an
older profile that omits `Session\BlockPeersOnPrivilegedPorts`,
`Session\WebTorrentSTUNServer` or `WebUI\ServerDomains`, startup backfills those
safe defaults right before starting containers while still rejecting explicit
unsafe values. A `ServerDomains` of `*`, qBittorrent’s own default, is replaced.
Match section names and capitalization when repairing the file.

The saved-file checks include `Connection\NAT-PMP=false`,
`[Network] PortForwardingEnabled=false` (and legacy
`[Preferences] Connection\UPnP=false` before qBittorrent 5.3's
`MigrationVersion=9` cleanup) and the required Web UI settings in
`[Preferences]` or `[WebUI]` according to `[Meta] MigrationVersion`. They
also reject unsafe optional values when present, including autorun and
reverse-proxy settings. Random port selection is checked live.
The shared rules and file checks are in [`lib/gluetun_stack/qbt_policy.py`](../lib/gluetun_stack/qbt_policy.py).

</details>

## Settings fixed in `compose.yaml`

The following settings live in [the base file](../compose.yaml) and
[runtime overlays](architecture.md#runtime-overlays). Changes to `.env`
cannot override them.

### Keep these settings in place

- Only publish `127.0.0.1:8080:8080/tcp` on `gluetun` in `full` (no host
  ports on `gluetun` in `vpn-only`). When `VPN_PROXY_ENABLED=1`, only
  `vpn-proxy` publishes `127.0.0.1:${VPN_PROXY_PORT:-8888}:8888/tcp` (plus
  `127.0.0.1:${VPN_SOCKS5_PORT:-1080}:1080/tcp` when `VPN_SOCKS5_ENABLED=1`).
- Keep `restart: "no"` on each service so [reboots require a verified start](maintenance.md#after-a-reboot-or-vm-restart).
- Use `protonvpn`, `wireguard` and `tun0` for `VPN_SERVICE_PROVIDER`,
  `VPN_TYPE` and `VPN_INTERFACE`. Leave `QBT_TORRENTING_PORT` unset
  so it cannot overwrite the forwarded port.
- In default mode (`VPN_PROXY_ENABLED=0`), the HTTP, Shadowsocks and SOCKS5
  proxies are off. When `VPN_PROXY_ENABLED=1`, Gluetun enables only its
  internal `:8889` HTTP proxy (`HTTPPROXY_STEALTH=on`, `HTTPPROXY_LOG=off`,
  secret-file auth) behind `vpn-proxy`; `SHADOWSOCKS`, `SOCKS5_ENABLED`, and
  `VERSION_INFORMATION` stay off. Gluetun’s control server listens on
  `127.0.0.1:8000` in the namespace with the read-only
  [deny-all policy](../gluetun/control-server-auth.toml).
- Preserve [DNS and firewall containment](architecture.md#dns-and-privacy)
  and [service privileges](architecture.md#services-and-privileges).
  Pull and verify image updates through the [image update procedure](../CONTRIBUTING.md#bump-a-pinned-image).

### Timing and storage

- Gluetun’s health check starts with `start_period: 60s`, runs every
  `5s`, times out after `5s` and allows three retries. For a slow first
  handshake see [Gluetun never becomes healthy](troubleshooting.md#dependency-unhealthy).
- Graceful stops allow `30m` for qBittorrent and `35s` for tracker sync.
  [Override the timeout for one stop](commands.md#stop-stacksh) when needed.
- Log limits are `10mb` with Podman’s `k8s-file` driver or three `10m`
  files with Docker’s `local` driver.

## See also

[Commands](commands.md) · [VPN modes](vpn-modes.md) · [Verification](verification.md) · [Architecture](architecture.md) · [All docs](README.md)
