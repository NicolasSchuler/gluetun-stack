# Configuration

Most setups only need `.env`: set `DOWNLOADS_PATH` and, if you like, `TZ`. This page lists every other setting and its default.

Read this if you want to change how the stack behaves. Looking for flags and exit codes? See [Commands](commands.md). Terms are in the [glossary](README.md#glossary).

## What to change where

| I want to… | Set |
| --- | --- |
| [Change the downloads folder](maintenance.md#change-the-downloads-folder) or timezone | `DOWNLOADS_PATH` or `TZ` in `.env` |
| [Switch the VPN mode](vpn-modes.md#switch-modes) or [exit countries](vpn-modes.md#change-exit-countries) | `./start-stack.sh --interactive`, `VPN_MODE`, `SERVER_COUNTRIES`, or the [managed block](#the-managed-block) |
| [Use your own IP echo service](#your-own-ip-echo-service) | `IP_CHECK_URL` in `.env` |
| [Give a slow start more time](troubleshooting.md#start-timed-out) | `start_period` in `compose.yaml`, or `STARTUP_TIMEOUT_SECONDS` |
| Change monitor alerts or timing | [`MONITOR_*`](#monitor-stacksh) |
| [Use another public tracker list](#sync-trackerssh) | `TRACKERS_URL` in `compose.yaml` |

## The `.env` file

Create `.env` from `.env.example` in the project folder. Compose reads it; `./start-stack.sh` refuses it if it is a symbolic link or not mode `600`.

Your shell environment, including exports in your shell profile, wins over `.env`, which wins over `compose.yaml` defaults.

You set `DOWNLOADS_PATH`, `TZ` and optionally [`HOST_IP_CHECK_URL` / `IP_CHECK_URL`](#your-own-ip-echo-service); `./start-stack.sh` writes the rest into the [managed block](#the-managed-block).

| Key | Default | Meaning |
| --- | --- | --- |
| `DOWNLOADS_PATH` | none; required | Absolute path of your downloads folder, mounted at `/downloads`. It must exist, be writable and be shared with the container VM. Choose a dedicated directory. Preflight rejects the checkout, its parents and protected subdirectories such as `secrets/`, `.monitor/` and `qbittorrent/`, including aliases. |
| `TZ` | `Europe/Berlin` | IANA timezone for Gluetun and qBittorrent, such as `America/New_York`. |
| `VPN_MODE` | none | A readable label for the mode; editing it alone changes nothing. |
| `VPN_PORT_FORWARDING`, `PORT_FORWARD_ONLY`, `SECURE_CORE_ONLY` | `on`, `on`, `off` | The Gluetun switches the mode is read back from. Change them through `VPN_MODE`. |
| `SERVER_COUNTRIES` | 13 countries; see [Default countries](vpn-modes.md#default-countries) | Comma-separated Proton exit countries. Hand edits are kept and checked on the next start. |

### Your own IP echo service

The service must return your bare public IPv4 address as plain text over HTTPS. The live check returns `UNKNOWN` (exit 2) if:

- the value is empty or not HTTPS;
- the `.env` value has a `$`, or a backslash inside double quotes, because the scripts read it literally; single-quoted values are taken as written;
- the service rate-limits repeated requests.

> [!WARNING]
> A single echo service queried on all three legs sees your real address and your VPN exit address during every check. Set `HOST_IP_CHECK_URL` to your own server while leaving `IP_CHECK_URL` on a public service (`https://api.ipify.org`) so no single party sees both addresses and your personal domain never crosses the VPN in DNS or TLS SNI. See [Trust boundaries](verification.md#trust-boundaries).

To host your own baseline endpoint, serve `return 200 $remote_addr;` from nginx with `access_log off;` on a hostname with an A record, and set `HOST_IP_CHECK_URL=https://ip.example.com/ip` in `.env` (leaving `IP_CHECK_URL` unset so the VPN tunnel leg uses `https://api.ipify.org`).

### The managed block

When a run selects a new mode or countries, `./start-stack.sh` rewrites `.env` in one step at mode `600`. It drops earlier lines for these keys, keeps the rest, and appends this block, which later starts and `./stack-compose.sh` commands use:

```dotenv
# Written by start-stack.sh. VPN_MODE and SERVER_COUNTRIES are the
# selection; the three Gluetun switches are derived from VPN_MODE.
VPN_MODE=secure-core
VPN_PORT_FORWARDING=off
PORT_FORWARD_ONLY=off
SECURE_CORE_ONLY=on
SERVER_COUNTRIES=Switzerland,Chile
```

- A run that selects nothing new leaves `.env` untouched, so your hand edits stay.
- Without `--interactive`, a `SERVER_COUNTRIES` from your shell applies to that run only and is never written, even when the run changes the mode. With `--interactive`, the picker starts with it selected and records what you confirm.
- Country names are validated before writing. Once Gluetun has saved its server list, a start fails if no selected country offers a server in the selected mode.

## Runtime selection

Choose the container runtime once, with `./start-stack.sh --runtime docker --context NAME` or `--runtime podman [--connection NAME]`; it is saved in `.runtime.json`, separate from `.env`.

- A real start saves it just before creating containers; a dry run validates it without saving.
- With no saved file, the scripts use the Podman connection `podman-machine-default`.
- Later commands use it, and refuse to run if that context or connection now points to another socket.
- `./stop-stack.sh` keeps the file. Do not delete it to force a switch: that can hide a stack still running on the old runtime. To switch, see [Switch runtimes](maintenance.md#switch-runtimes).

The file is one line of JSON with mode `600`, and must be owned by you. Its fields:

- `engine`: `docker` or `podman`. It also picks the overlay, `compose.docker.yaml` or `compose.podman.yaml`.
- `name`: the Docker context or Podman connection, such as `colima`. Letters, digits, `.`, `_` and `-`, up to 128 characters, starting with a letter or digit.
- `endpoint`: the local socket the name pointed to when saved, such as `unix://…/docker.sock`, or a local `ssh://` address for a Podman machine connection.

The scripts ignore your global runtime selection and never change it:

- Engine commands run without `DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_TLS_VERIFY`, `DOCKER_CERT_PATH`, `CONTAINER_HOST`, `CONTAINER_CONNECTION` and `CONTAINER_SSHKEY`.
- `./stack-compose.sh` clears `COMPOSE_FILE`, `COMPOSE_PROFILES`, `COMPOSE_ENV_FILES`, `COMPOSE_DISABLE_ENV_FILE`, `COMPOSE_PATH_SEPARATOR` and `COMPOSE_STATUS_STDOUT`, and sets `COMPOSE_PROJECT_NAME=gluetun-stack`, `COMPOSE_IGNORE_ORPHANS=false` and `COMPOSE_REMOVE_ORPHANS=false`.

Both runtimes need Docker Compose 2.20 or newer, as the plugin or standalone. For `PODMAN_COMPOSE_PROVIDER`, see [Choose a runtime](getting-started.md#choose-a-runtime).

## Script settings

Set these per run, as in `STARTUP_TIMEOUT_SECONDS=300 ./start-stack.sh`; `IP_CHECK_URL` and `HOST_IP_CHECK_URL` may also live in `.env`. Relative paths resolve against the project folder; scratch files go under `TMPDIR` (default `/tmp`).

Valid values: a *positive integer* is digits only, at least `1`, no leading zero; a *non-negative integer* may also be `0`. With *`0` or `1`*, `1` turns the option on, `0` or empty leaves it off, and any other value is refused.

### `start-stack.sh`

| Variable | Default | Valid values | Effect |
| --- | --- | --- | --- |
| `VPN_MODE` | the mode in effect | `port-forwarding`, `secure-core`, `port-forwarding-off`, or menu number `1` to `3` | Switch to this mode and record it in the [managed block](#the-managed-block). |
| `SERVER_COUNTRIES` | from `.env`, else the `compose.yaml` default | comma-separated Gluetun country names: letters, digits, spaces and `.()'&-` | Exit countries for this run only (not recorded unless confirmed in `--interactive`). |
| `QBT_UNFORWARDED_PORT` | `6881` | `1` to `65535` | qBittorrent's listen port in modes without port forwarding. |
| `STARTUP_TIMEOUT_SECONDS` | `180` | positive integer | Seconds after `compose up` for Gluetun to turn healthy, qBittorrent to bind and the live check to pass. |
| `CHECK_ONLY` | `0` | `0` or `1` | Dry run (`1`): the static checks, then exit `0` before any container starts. |
| `MONITOR_DISABLE` | `0` | `0` or `1` | Do not launch the monitor after a successful start (`1`). |

> [!IMPORTANT]
> Only `0` and `1` are valid for `CHECK_ONLY`; values such as `CHECK_ONLY=true` are refused. A dry run can still change local files; see [Dry run: what it checks](verification.md#dry-run-what-it-checks).

Settings you give `./start-stack.sh` also reach its live checks, GeoIP update and monitor; see [Conventions](commands.md#conventions).

### `check-connection.sh`

| Variable | Default | Valid values | Effect |
| --- | --- | --- | --- |
| `IP_CHECK_URL` | `https://api.ipify.org` | `https://` URL of an IPv4 echo service | Queried through the VPN tunnel ([IP echo service](#your-own-ip-echo-service)); also read from `.env`. |
| `HOST_IP_CHECK_URL` | `IP_CHECK_URL` | `https://` URL of an IPv4 echo service | Queried on the Mac and container-VM baseline legs outside the tunnel; also read from `.env`. |
| `IPV6_CHECK_URL` | `https://api6.ipify.org` | `https://` URL of an IPv6-only service, or empty | Local global and NAT64 IPv6 routes are always inspected; if one exists, this URL is probed (an IPv6 answer is a leak, and empty returns `UNKNOWN` exit `2`). |
| `SHOW_IPS` | `0` | `0` or `1` | Also print your Mac's (`Host public IP:`) and the VM's (`VM public IP:`) public addresses (`1`). |
| `GEOIP_DB_PATH` | `geoip/dbip-city-lite.mmdb` | file path | Database for the approximate location line. |
| `PROTON_CATALOG_PATH` | `state/servers.json` | file path | Gluetun's server list, to name the exit server; if missing, that line is skipped. |
| `LISTEN_RECHECK_SECONDS` | `2` | non-negative integer | Pause between up to three looks at qBittorrent's listen socket when it or `tun0` is missing, or `tun0`'s address just changed. |
| `VPN_MODE` | unset | `port-forwarding`, `secure-core`, `port-forwarding-off` | If set, the check fails unless the stack runs in this mode. `./start-stack.sh` sets it for its checks and monitor. |

### `monitor-stack.sh`

A monitor you start by hand or [at login](maintenance.md#monitor-at-login) sees only its own environment; its live checks use the `check-connection.sh` settings too. An invalid value stops it at once, and `./start-stack.sh` warns that the stack is not monitored.

| Variable | Default | Valid values | Effect |
| --- | --- | --- | --- |
| `MONITOR_TICK_SECONDS` | `20` | positive integer | How often it polls container and network state on your Mac; polls send no traffic. |
| `MONITOR_MIN_CHECK_INTERVAL_SECONDS` | `60` | non-negative integer | Minimum gap between two live checks. |
| `MONITOR_BACKSTOP_SECONDS` | `86400` | non-negative integer | Base delay of the backstop check, daily by default; `0` turns it off. |
| `MONITOR_BACKSTOP_JITTER_SECONDS` | `1800` | non-negative integer | Random extra delay, up to this many seconds, on the backstop check. |
| `MONITOR_UNHEALTHY_GRACE_SECONDS` | `180` | positive integer | How long a degraded or not-ready stack may recover before the monitor stops it. |
| `MONITOR_MAX_CONSECUTIVE_UNKNOWN` | `4` | positive integer | Could-not-check results, or unreadable container states, in a row before you get an alert. Never a teardown. |
| `MONITOR_ALERT_COMMAND` | unset: a macOS notification | shell command | Runs for each alert instead of the notification; see below. |

The monitor runs `MONITOR_ALERT_COMMAND` through `sh -c` with the alert message appended as its final argument: `MONITOR_ALERT_COMMAND=/usr/local/bin/notify-me` runs `/usr/local/bin/notify-me '…'`.

- In a compound command such as `a; b`, only the last command gets the message. A command that already uses `"$1"` gets it twice.
- It must finish within 5 seconds and print at most 4 KiB, or it is stopped and the log shows `WARN: MONITOR_ALERT_COMMAND failed or exceeded its limits`.

### `update-geoip.sh`

| Variable | Default | Valid values | Effect |
| --- | --- | --- | --- |
| `GEOIP_DB_PATH` | `geoip/dbip-city-lite.mmdb` | path to a regular file, not a link | Where the database is installed. |
| `GEOIP_DB_MAX_AGE_DAYS` | `35` | non-negative integer | Download a new copy when the file's modification time is older than this many days; `0` always downloads. |
| `GEOIP_ARCHIVE_MAX_BYTES` | `100663296` (96 MiB) | positive integer | Largest compressed download accepted. |
| `GEOIP_DATABASE_MAX_BYTES` | `201326592` (192 MiB) | positive integer | Largest decompressed database accepted. |

Current DB-IP City Lite releases are roughly 59 MiB compressed and 121–124 MiB decompressed; lower either size limit only after measuring the real size.

### `sync-trackers.sh`

These are read inside the `trackers-sync` container, not from your shell or `.env`. Edit the first four in its `environment:` block in `compose.yaml`, and add others there. An invalid value makes the service exit, and the live check reports `NOT READY` while it is down.

| Variable | Default | Valid values | Effect |
| --- | --- | --- | --- |
| `TRACKERS_URL` | `https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_best.txt` | `https://` URL without spaces | Public tracker list added to new torrents. |
| `QBITTORRENT_URL` | `http://127.0.0.1:8080` | `http://` or `https://` URL without spaces | qBittorrent's Web API. A trailing `/` is dropped. |
| `SYNC_INTERVAL_SECONDS` | `86400` | positive integer | Wait after a successful sync. |
| `RETRY_INTERVAL_SECONDS` | `300` | positive integer | Wait after a failed sync. |
| `QBITTORRENT_READY_RETRY_SECONDS` | `5` | positive integer | Pause between Web API readiness polls before each sync. |
| `QBITTORRENT_READY_MAX_ATTEMPTS` | `60` | positive integer | Readiness polls before a sync attempt gives up. |
| `MAX_TRACKERS` | `200` | positive integer | Reject a list with more entries than this. |
| `MAX_DOWNLOAD_BYTES` | `65536` | positive integer | Reject a larger list download. |
| `MAX_PREFERENCES_BYTES` | `524288` | positive integer | Reject a larger preferences readback from qBittorrent. |
| `TRACKERS_SYNC_RUN_ONCE` | `0` | `0` or `1` | `1` does one pass and exits. Keep `0`: the live check needs this container running. |

Private trackers are not supported, because this service adds public trackers to new torrents; see [Tracker synchronization](maintenance.md#tracker-synchronization).

## qBittorrent settings the stack enforces

If `qbittorrent/config/qBittorrent/config/qBittorrent.conf` is missing, `./start-stack.sh` installs the tracked seed `qbittorrent/defaults/qBittorrent.conf` there. It never overwrites an existing file, and re-applies mode `600` on every run. The seed has DHT and peer exchange (PeX) on for public torrents, and no password hash, cookies, torrent state or personal paths.

Startup checks the active profile and any pending `qBittorrent_new.conf`. Match the seed's section names and capitalization exactly. Each live check reads the running values over the Web API. The following settings apply to both checks unless noted.

- Anonymous mode: on.
- Local Peer Discovery: off.
- Peer encryption: required (`Session\Encryption=1`).
- UPnP in qBittorrent: off.
- NAT-PMP and qBittorrent's own port forwarding (`Connection\NAT-PMP`, `[Network] PortForwardingEnabled`): off; checked at start only.
- CSRF protection, clickjacking protection and Host header validation: on.
- Bypass authentication for clients on localhost (`WebUI\LocalHostAuth=false`): on, so Gluetun's port-forward hook and the tracker sync can use the Web API without a password; checked at start only.
- Keep the subnet authentication bypass disabled.
- Keep reverse-proxy support disabled. The stack relies on the direct client's address to restrict password-free access to namespace loopback. Older profiles may omit `WebUI\ReverseProxySupportEnabled` because its default is off.
- Network interface: `lo` or `tun0` in the file; `tun0` when running, where `lo` means not ready.
- Explicit interface address and tracker announce IP (`Session\InterfaceAddress`, `Session\AnnounceIP`): empty, so qBittorrent derives the source address from `tun0` and never embeds a static IP in tracker announces.
- BitTorrent proxy (`Network\Proxy\Type`): `None` (disabled), so peer or tracker traffic cannot bypass interface binding through an external proxy.
- Random listening port: off; checked live only, except while parked.
- UPnP for the Web UI port, and Run external program on torrent added or finished: off; always checked live, and checked at start if present in `qBittorrent.conf`.

Changing one in the Web UI fails the next live check (exit 1) or start that covers it; under the monitor, that stops the stack. Do not work around a failed setting check by changing the binding or turning the check off.

Anything you add to Gluetun's network gets the same password-free control of qBittorrent, so do not add containers there. See [Security model](architecture.md#security-model).

## Settings fixed in `compose.yaml`

These live in `compose.yaml` or a runtime overlay, and `.env` cannot change them. The [Compose file itself](../compose.yaml) has the full set, with comments.

| Setting | Value | Safe to change? | Why |
| --- | --- | --- | --- |
| Gluetun healthcheck | `start_period: 60s`, `interval: 5s`, `timeout: 5s`, `retries: 3` | `start_period` only | For a slow first Proton handshake; see [dependency failed to start](troubleshooting.md#dependency-unhealthy). |
| `stop_grace_period` | `30m` qBittorrent, `35s` trackers-sync | Yes | How long `./stop-stack.sh` waits for a clean exit. |
| Log limits | Podman `k8s-file`, `10mb`; Docker `local`, `10m`, 3 files | Yes | Bounds container logs on disk. |
| DNS and firewall containment | `dns: [1.1.1.1]`, `dns_search: ["."]`, `gluetun/post-rules.txt`, DNS over TLS to `cloudflare,quad9`, caching on, IPv6 upstream off, `BLOCK_MALICIOUS=on` | With care | See [DNS and privacy](architecture.md#dns-and-privacy). |
| Published port | `127.0.0.1:8080:8080/tcp` | No | The only one; it must match `QBT_WEBUI_PORT`. The live check fails on any other set. |
| `restart` | `"no"` across `compose.yaml` and both overlays | No | Neither Docker nor Podman restores the stack unverified after a reboot or VM restart. See [After a reboot or VM restart](maintenance.md#after-a-reboot-or-vm-restart). |
| Gluetun HTTP proxy | `HTTPPROXY=off` | No | The checker accepts the pinned image's disabled empty default on existing containers. |
| Gluetun control server | `127.0.0.1:8000`, every route closed by `gluetun/control-server-auth.toml` | No | Startup requires the deny-all role. The live check requires HTTP 401 on a read-only status request. |
| `VPN_SERVICE_PROVIDER`, `VPN_TYPE`, `VPN_INTERFACE` | `protonvpn`, `wireguard`, `tun0` | No | The key, the modes and the live check assume them. |
| `QBT_TORRENTING_PORT` | not set | No | The image would re-apply that fixed port after every restart, breaking forwarded-port sync. |
| Images | pinned by digest | Only by the bump procedure | See [Bump a pinned image](../CONTRIBUTING.md#bump-a-pinned-image). |

The rest, such as capabilities, hardening, `dns: [1.1.1.1]` with `gluetun/post-rules.txt`, and `UPDATER_PERIOD: "0"`, is explained in [Architecture](architecture.md).

## See also

[Commands](commands.md) · [VPN modes and exit countries](vpn-modes.md) · [How it stays safe](verification.md) · [Architecture](architecture.md)
