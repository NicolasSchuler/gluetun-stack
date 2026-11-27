# Configuration

Every knob, grouped by where it lives. Each row cites the file that reads it, so
a default can be checked rather than trusted.

The layers, outermost first:

1. [`.env`](#1-env) — the only file you normally edit.
2. [Script knobs](#2-script-knobs-passed-on-the-command-line) — passed on the command line, not read from `.env`.
3. [`compose.yaml` constants](#3-composeyaml-constants) — edit in place.
4. [Upstream pass-through](#4-upstream-pass-through) — set deliberately; changing them has security consequences.
5. [Not knobs](#5-not-knobs-but-tunable-if-you-edit-code) — hardcoded, but findable.
6. [qBittorrent config](#6-qbittorrent-configuration) — the seed and the enforced settings.

Runtime selection is independent of these layers. Startup's `--runtime` and
`--connection`/`--context` flags validate a local target. A real start records
its engine, name, and endpoint in ignored `.runtime.json` just before creation;
check-only does not save it, and stop retains it. All later commands pin that
target without changing global defaults. Do not put runtime selection in `.env`
or delete the record to bypass a switch. See
[Changing runtimes](./getting-started.md#changing-runtimes). Runtime-specific
logging, the restart policy, and Podman's SELinux workaround live in explicitly
selected overlays. On Podman, `PODMAN_COMPOSE_PROVIDER` selects the external
Compose binary (set to modern `docker-compose` 2.20+).

## 1. `.env`

Mode `600`, git-ignored, created from `.env.example`. Compose interpolates it
into `compose.yaml`; `stack-compose.sh` passes it explicitly with `--env-file`.

| Variable | Default | Controls |
| --- | --- | --- |
| `DOWNLOADS_PATH` | none — **required** | Host directory bind-mounted at `/downloads`. Hard error in `compose.yaml` if unset; startup validates the resolved Compose bind source as absolute, existing, and writable, including interpolation and exported overrides. |
| `TZ` | `Europe/Berlin` | Timezone for both `gluetun` and `qbittorrent`. Any IANA zone name. |

### The managed block

When a run selects something other than what is already in effect,
`start-stack.sh` rewrites `.env` atomically at mode `600`, appending a managed
block:

```dotenv
VPN_MODE=secure-core
VPN_PORT_FORWARDING=off
PORT_FORWARD_ONLY=off
SECURE_CORE_ONLY=on
SERVER_COUNTRIES=Switzerland,Chile
```

The three Gluetun switches are what Compose actually substitutes; recording them
makes a later render through `start-stack.sh` or `stack-compose.sh` reproduce
the same mode instead of falling back to the `compose.yaml` defaults.

`VPN_MODE` in this block is a **readable label only**. `start-stack.sh` derives
the mode by reading the three switches back, not by reading `VPN_MODE`, so
editing that line alone changes nothing. To change modes, run the script with
`VPN_MODE=…` in the environment or use `--interactive`, and let it rewrite the
whole block.

A run that selects nothing new leaves `.env` alone, so values set there by hand
are honoured rather than overwritten. A `SERVER_COUNTRIES` passed on the command
line is never written into the block — not even when the same run changes the
mode, which records the countries `.env` already held.

## 2. Script knobs, passed on the command line

Except for `IP_CHECK_URL` and the resolved VPN selection described below,
script knobs come from the environment, **not** from `.env`. Pass
them inline:

```sh
VPN_MODE=secure-core ./start-stack.sh
QBT_UNFORWARDED_PORT=6881 STARTUP_TIMEOUT_SECONDS=300 ./start-stack.sh
GEOIP_DB_MAX_AGE_DAYS=35 ./update-geoip.sh
```

### `start-stack.sh`

| Variable | Default | Controls |
| --- | --- | --- |
| `VPN_MODE` | keep whatever is in effect | `port-forwarding`, `secure-core`, or `port-forwarding-off`. The interactive menu also accepts `1`/`2`/`3`. See [VPN modes](./vpn-modes.md). |
| `SERVER_COUNTRIES` | resolved from `.env`, else the `compose.yaml` default | Comma-separated exit countries, as a **one-run override** — it is not recorded. Durable changes come from `--interactive` or from editing `.env`. Each label is re-validated against the grammar in `lib/stack_helpers.py` before it can be written anywhere, and the list is checked against Gluetun's catalog for the selected mode once that catalog exists. |
| `QBT_UNFORWARDED_PORT` | `6881` | qBittorrent's listen port when port forwarding is off. Must be 1–65535. |
| `STARTUP_TIMEOUT_SECONDS` | `180` | One shared budget covering the health wait, the qBittorrent binding, and the connection-check retries. Positive integer. |
| `CHECK_ONLY` | `0` | `1` runs the static preflight and exits `0` before creating any container. See [Verification](./verification.md#1-static-preflight-no-containers). |
| `TMPDIR` | `/tmp` | Scratch location for the country picker and the check output. |

### `check-connection.sh`

`IP_CHECK_URL` is the one script setting also read from `.env`. That reader
takes literal values only: single-line assignments, an optional `export`,
inline comments, single or double quotes, last definition wins. It does **not**
interpolate — a `$` (or a backslash inside double quotes) in `IP_CHECK_URL`
reports an unmade check instead of probing a URL it guessed at; single-quoted
values are taken literally. Other keys may use interpolation freely, because
Compose resolves service settings itself, including the `/downloads` bind
source that startup validates.

| Variable | Default | Controls |
| --- | --- | --- |
| `IP_CHECK_URL` | `https://api.ipify.org` | IPv4 echo service for the Mac, container VM, and Gluetun namespace. It must answer over HTTPS with a bare IPv4 address. An exported value takes precedence over `.env`. The default applies when the setting is absent. An empty, non-HTTPS, or malformed value makes the IPv4 comparison unmade. |
| `IPV6_CHECK_URL` | `https://api6.ipify.org` | An **IPv6-only** service over **`https://`** — it has no `A` record, so it can only be reached over IPv6, which is what makes an answer meaningful. Set it **empty** to skip the IPv6 egress assertion entirely. |
| `SHOW_IPS` | `0` | `1` also prints the Mac's public IP (`Host public IP:`) and the container VM's own public IP (`VM public IP:`) in the report. The VM address is not printed otherwise. |
| `GEOIP_DB_PATH` | `geoip/dbip-city-lite.mmdb` | MMDB used for the approximate-location line. |
| `PROTON_CATALOG_PATH` | `state/servers/protonvpn.json` | Gluetun's Proton catalog, used to identify the exit address and name the server. Missing or unreadable is fine — the identification is skipped and nothing fails. |
| `LISTEN_RECHECK_SECONDS` | `2` | Wait between re-observations of an *absent* listen socket. `tun0` is recreated on every reconnect and libtorrent re-binds a moment later, so that state is observed three times before it is reported as not ready (exit `5`). A socket on the wrong interface is never retried. |
| `VPN_MODE` | unset | If set, asserts the running stack is in that mode and fails otherwise. `start-stack.sh` sets it when it calls the checker. |

The IPv6 probe uses `wget -6` and requires an IPv6 literal in the response.

`IP_CHECK_URL` has the mirror-image requirement. All lookups are pinned to
IPv4 — `curl -4` on the Mac, Gluetun's GNU `wget -4` in the namespace and in the
throwaway container that measures the container VM's own address — and every
answer is still validated as an IPv4 literal, so a service that answers with
anything else reports exit `2` instead of feeding the [leak
backstop](./verification.md#3-live-check) an equality that could never match.
The VM-side lookup runs a container on the selected engine, so the engine must
be able to start one from the already-present Gluetun image; an echo service
that rate-limits repeated requests can also make it fail.

### `update-geoip.sh`

| Variable | Default | Controls |
| --- | --- | --- |
| `GEOIP_DB_PATH` | `geoip/dbip-city-lite.mmdb` | Install path, resolved relative to the project. |
| `GEOIP_DB_MAX_AGE_DAYS` | `35` | Refresh threshold. A non-negative integer; `0` forces a refresh every run. |
| `GEOIP_ARCHIVE_MAX_BYTES` | `100663296` (96 MiB) | `curl --max-filesize` for the compressed download. |
| `GEOIP_DATABASE_MAX_BYTES` | `201326592` (192 MiB) | Streaming decompression cap; the extraction aborts past it. |
| `TMPDIR` | `/tmp` | Download scratch directory. |

The current release is roughly 59 MiB compressed and 124 MiB expanded, so both
limits have headroom. Lower them only if you have measured the real sizes.

### `sync-trackers.sh`

These are read by the `trackers-sync` container entrypoint. The seven numeric ones
are validated as positive integers at startup; `TRACKERS_SYNC_RUN_ONCE` must be
`0` or `1`; `TRACKERS_URL` must be an `https://` URL and `QBITTORRENT_URL` must
use `http://` or `https://`.

| Variable | Default | Controls |
| --- | --- | --- |
| `TRACKERS_URL` | `https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_best.txt` | Source list. Floating `master` is intentional; must be `https://`. |
| `QBITTORRENT_URL` | `http://127.0.0.1:8080` | Web API base; a trailing `/` is stripped. Must use `http://` or `https://`. |
| `SYNC_INTERVAL_SECONDS` | `86400` | Wait after a successful sync. |
| `RETRY_INTERVAL_SECONDS` | `300` | Wait after a failed sync. |
| `QBITTORRENT_READY_RETRY_SECONDS` | `5` | Spacing between readiness polls at startup. |
| `QBITTORRENT_READY_MAX_ATTEMPTS` | `60` | Readiness polls before giving up. |
| `MAX_TRACKERS` | `200` | Reject a list with more entries than this. |
| `MAX_DOWNLOAD_BYTES` | `65536` | Reject a download larger than this. |
| `MAX_PREFERENCES_BYTES` | `524288` | Reject a `/api/v2/app/preferences` readback response larger than this. |
| `TRACKERS_SYNC_RUN_ONCE` | `0` | `1` performs a single pass and exits. Must be `0` or `1`. |

**These four are also declared literally in `compose.yaml`** — `TRACKERS_URL`,
`QBITTORRENT_URL`, `SYNC_INTERVAL_SECONDS`, `RETRY_INTERVAL_SECONDS` — with no
`${…}` indirection. Changing them means editing `compose.yaml`, not `.env`. The
other six fall through to the script defaults above and can only be set by
adding them to the service's `environment:` block.

### `monitor-stack.sh`

Spawned automatically by `start-stack.sh` (unless `MONITOR_DISABLE=1`); all
knobs are environment-only. See
[Verification](./verification.md#5-continuous-watch) for the response matrix.

The lock and log live in host-only `.monitor/` (directory `700`, files `600`),
outside Gluetun's `state/` mount. The helper rejects linked or foreign-owned
state instead of following it. Log rotation checks both a 2,000-line and 1 MiB
threshold and retains at most the newest 1,000 lines/512 KiB in the same file.

| Variable | Default | Controls |
| --- | --- | --- |
| `MONITOR_TICK_SECONDS` | `20` | Delay between local signature observations. Observations send no external probes; a triggered live check does. |
| `MONITOR_BACKSTOP_SECONDS` | `86400` | Base delay before a backstop check, plus jitter and tick/rate-limit delays; not a strict maximum. `0` disables the scheduled backstop. |
| `MONITOR_BACKSTOP_JITTER_SECONDS` | `1800` | Random extra delay on the backstop, so steady-state lookups carry no metronomic fingerprint. |
| `MONITOR_UNHEALTHY_GRACE_SECONDS` | `180` | How long a degraded stack (a container down, or Gluetun unhealthy) or a not-ready one (checker exit `5`) may recover before the monitor tears it down. The checker never runs while degraded. |
| `MONITOR_MIN_CHECK_INTERVAL_SECONDS` | `60` | Rate limit across triggers, so a flapping event source cannot hammer the echo endpoint. |
| `MONITOR_MAX_CONSECUTIVE_UNKNOWN` | `4` | How many unmade checks (exit `2`) or unreadable container states in a row before the operator is alerted that the stack runs unverified/unwatched. Never a teardown. |
| `MONITOR_ALERT_COMMAND` | *(macOS notification)* | `sh -c` command run with the message as `$1`. Alerts have a five-second deadline. |
| `MONITOR_MAX_TICKS` | *(unbounded)* | Test/benchmark knob: exit `0` after N ticks. |
| `MONITOR_DISABLE` | `0` | `1` makes `start-stack.sh` skip spawning the monitor entirely. |

## 3. `compose.yaml` constants

Edit in place; there is no indirection for these.

| Setting | Value | Notes |
| --- | --- | --- |
| Gluetun image | `qmcgaw/gluetun:v3.41.3` + digest | YAML-anchored and reused by `trackers-sync`. |
| qBittorrent image | `qbittorrentofficial/qbittorrent-nox:5.2.3-1` + digest | |
| Published port | `127.0.0.1:8080:8080/tcp` | The only host-published port. `check-connection.sh` fails if the set differs at all. |
| Gluetun healthcheck | `interval: 5s`, `timeout: 5s`, `start_period: 60s`, `retries: 3` | Raise `start_period`, not `STARTUP_TIMEOUT_SECONDS`, when the first Proton handshake is slow — Compose aborts the whole `up` once a dependency reports unhealthy. |
| Log bound | Podman: `k8s-file`, `max-size: 10mb`; Docker: `local`, `max-size: 10m`, `max-file: 3` | Per service, set by the runtime overlay. |
| `restart` | `unless-stopped` in `compose.yaml` (Podman); `"no"` in `compose.docker.yaml` | Docker's daemon restores `unless-stopped` containers whenever it starts, skipping health ordering, startup verification, and the monitor. With `"no"` a Docker stack only comes up through `./start-stack.sh`. See [Restart and reboot behavior](./maintenance.md#restart-and-reboot-behavior). |
| Docker Gluetun `dns` | `[1.1.1.1]` | Prevents Docker's embedded resolver from forwarding through the daemon outside the VPN namespace. The checker requires this exact upstream; see [DNS privacy](./maintenance.md#dns-privacy). |
| `stop_grace_period` | `30m` (qbittorrent), `35s` (trackers-sync) | Read back from the container by `stop-stack.sh`, so the window stays defined here only. |
| `qbittorrent` capabilities | `cap_drop: ALL` plus `CHOWN`, `SETUID`, `SETGID`, `KILL` | Exactly what the image's entrypoint needs to chown `/config`, re-exec as `qbtUser`, and let tini forward SIGTERM across that UID boundary. Dropping `SETUID`/`SETGID` crash-loops the container and `KILL` breaks the graceful stop; see [architecture](./architecture.md#services). |
| `gluetun` capabilities | `cap_drop: ALL` plus `NET_ADMIN`, `NET_BIND_SERVICE`, `CHOWN`, `DAC_OVERRIDE` | Tunnel/firewall, DNS binding, and creation/rewrite of PUID/PGID-owned status files. Raw ICMP is unavailable; the pinned health checker supports a DNS fallback. |
| `trackers-sync` user | `65534:65534` | Unprivileged, no capabilities. |
| `trackers-sync` tmpfs | `/tmp:size=1m,mode=1777` | Its only writable path. |
| Project name | `gluetun-stack` | Also pinned in `stack-compose.sh`; the two must agree. |
| Control-server auth | `./gluetun` mounted read-only at `/gluetun-control` | Holds `control-server-auth.toml`, which closes every route; see below. |
| Default `SERVER_COUNTRIES` | thirteen countries | From the [country ranking](./proton-country-privacy-ranking.md); `D` in the picker restores it. |

## 4. Upstream pass-through

Set deliberately. Each is a security or correctness decision, not a preference.

| Setting | Value | Why |
| --- | --- | --- |
| `VPN_SERVICE_PROVIDER` / `VPN_TYPE` | `protonvpn` / `wireguard` | What the secret and the mode table assume. |
| `VPN_INTERFACE` | `tun0` | `check-connection.sh` asserts qBittorrent is bound to it. |
| `VPN_PORT_FORWARDING_UP_COMMAND` | posts `listen_port` + `tun0` to qBittorrent | Gluetun's official port-sync integration. Also disables random-port and UPnP. Retries on a refused connection, because Gluetun can hold a port before qBittorrent's Web API is listening. |
| `VPN_PORT_FORWARDING_DOWN_COMMAND` | posts port `0` + `lo` | Fails closed on disconnect and during reconnects. No `--retry-connrefused`, unlike the up command: at teardown qBittorrent is already stopped, wget never retries a refused connection on its own, and the two `--tries=2 --timeout=2` attempts cover a mid-session hang while staying inside Gluetun's fixed 5s shutdown budget — see [Teardown](./troubleshooting.md#teardown). |
| `HTTP_CONTROL_SERVER_ADDRESS` | `127.0.0.1:8000` | Namespace loopback only. Do not move it off loopback without per-route authentication and TLS. |
| `HTTP_CONTROL_SERVER_AUTH_CONFIG_FILEPATH` | `/gluetun-control/control-server-auth.toml` | One role covering no route, so every route answers `401`. Nothing in the stack uses the control server. An *empty* file would not do: with no role configured, v3.41.3 falls back to a public role that leaves `GET /v1/publicip/ip` and `PUT /v1/vpn/status` (stop the VPN) open. To use a route, add an `apikey` role for exactly that route. |
| `DNS_UPSTREAM_RESOLVER_TYPE` / `DNS_UPSTREAM_RESOLVERS` | `dot` / `cloudflare,google` | DNS over TLS through the tunnel. See [Maintenance → DNS privacy](./maintenance.md#dns-privacy). |
| `DNS_CACHING` / `DNS_UPSTREAM_IPV6` | `on` / `off` | |
| `BLOCK_MALICIOUS` | `on` | Ad and surveillance blocklists stay off — they break trackers and web seeds. |
| `UPDATER_PERIOD` | `0` | Server-data updates disabled; the v3.41.3 Proton updater would need full account credentials. |
| `QBT_LEGAL_NOTICE` | `confirm` | Required for unattended start. |
| `QBT_WEBUI_PORT` | `8080` | Must match the published port and `QBITTORRENT_URL`. |
| `UMASK` | `077` | qBittorrent process umask. |
| `QBT_TORRENTING_PORT` | **deliberately unset** | Setting it makes the official image reapply a static command-line port after every qBittorrent restart, defeating the forwarded-port sync. |

## 5. Not knobs, but tunable if you edit code

Hardcoded values that are tuning-shaped. Listed so they can be found, not so
they can be changed casually.

| Where | What |
| --- | --- |
| `lib/stack_helpers.py` | The country-label grammar and the qBittorrent settings table (`QBT_SETTINGS`), each used by more than one script and defined only here. |
| `start-stack.sh` | Poll intervals inside the startup budget, the `wget` timeout for the qBittorrent binding POST, the 45-second monitor handoff. |
| `check-connection.sh` | `expected_ports` — the exact published-port set; curl and wget timeouts. |
| `stop-stack.sh` | The stop order `trackers-sync qbittorrent gluetun`; the Web UI probe target `127.0.0.1:8080`; the fallback grace of 10s when `StopTimeout` is unreadable; the 5-attempt port-release retry. |
| `update-geoip.sh` | The DB-IP URL template; `--retry`/`--connect-timeout`/`--max-time`; the current-then-previous-month release candidates. |
| `sync-trackers.sh` | The tracker URL grammar and 2048-character limit; download and API timeouts. |
| `lib/vpn-mode.sh` | The mode table itself — the single source of truth for mode ↔ switches. |

## 6. qBittorrent configuration

`qbittorrent/defaults/qBittorrent.conf` is the tracked, sanitized seed. On a
fresh installation `start-stack.sh` installs it at mode `600` as:

```
qbittorrent/config/qBittorrent/config/qBittorrent.conf
```

It never overwrites an existing configuration, and re-applies mode `600` on
every run. The live file diverges over time — it gains a password hash, the
session port, and the synchronized tracker list.

One table, `QBT_SETTINGS` in `lib/stack_helpers.py`, drives two checks:

- **Every start** requires these lines in the configuration file:

  ```
  Session\AnonymousModeEnabled=true
  Session\LSDEnabled=false
  Session\Encryption=1
  Connection\NAT-PMP=false
  Connection\UPnP=false
  WebUI\CSRFProtection=true
  WebUI\ClickjackingProtection=true
  WebUI\HostHeaderValidation=true
  WebUI\LocalHostAuth=false
  WebUI\AuthSubnetWhitelistEnabled=false
  Session\Interface=lo  or  Session\Interface=tun0
  ```

  and `[Network]` `PortForwardingEnabled=false` (so qBittorrent's built-in
  torrent port-forwarding does not override Gluetun's Proton port sync).

- **Every live check** reads the running preferences over the Web API and
  requires the same safety values, plus four that the seed either omits or
  relies on defaults for: random port off, WebUI UPnP off (`WebUI\UseUPnP=false`
  in the seed; `NAT-PMP` is covered alongside `UPnP` by `upnp`), and both "run
  external program" triggers (on torrent added, on completion) off. Explicit
  unsafe values for `WebUI\UseUPnP` or `AutoRun` triggers in `qBittorrent.conf`
  are also rejected at startup. A Web UI change applies immediately, so this is
  what catches it before the next start.

Changing any of them in the Web UI fails the next live check (exit `1`) and the
next startup.

`WebUI\LocalHostAuth=false` is the localhost authentication bypass that Gluetun's
port-forward hook and the tracker synchronizer depend on.
`WebUI\AuthSubnetWhitelistEnabled=false` is enforced alongside it because a
subnet whitelist would extend that same unauthenticated access to whatever the
subnet covers.
