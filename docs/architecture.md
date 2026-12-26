# Architecture

[Docs](README.md) / **Architecture** · [Verification](verification.md) · [Contributing](../CONTRIBUTING.md)

[Layers](#layers) · [Services](#services-and-privileges) · [Security](#security-model) · [DNS](#dns-and-privacy) · [Locks](#locks-and-serialization) · [Startup](#startup) · [Checker](#checker-design-notes) · [Teardown](#teardown) · [Files](#file-map)

<a id="the-shape-of-it"></a>

## How the services connect

qBittorrent and tracker sync share Gluetun’s [network namespace](README.md#glossary)
in a Linux VM. Gluetun’s firewall is their kill switch. The monitor runs
separately on your Mac.

<p align="center">
  <img src="assets/network.svg" width="448" alt="The Mac browser reaches qBittorrent at 127.0.0.1:8080. The host monitor checks the stack. qBittorrent and tracker sync both use Gluetun’s WireGuard tunnel to Proton VPN.">
</p>

The only published port is the Web UI. The dashed line represents checks
from the Mac. The green arrows trace outbound traffic through the VPN.

## Invariants

Check changes against these properties and add regression coverage when
a change affects them. [`AGENTS.md`](../AGENTS.md) is the authoritative
contributor guide.

- **One network** · Only `qbittorrent` and `trackers-sync` join Gluetun
  with `network_mode: service:gluetun` during normal operation. The sole
  on-demand exception is `gluetun-stack self-test`, which temporarily joins a
  short-lived, unprivileged, read-only `python:3-alpine` observer container to
  Gluetun’s network to test kill-switch egress directly. When the opt-in
  shared proxy is enabled, `vpn-proxy` runs in its own isolated network
  namespace outside Gluetun and forwards only to Gluetun’s internal `:8889`
  listener over an `internal: true` bridge.
- **Local access** · Gluetun publishes `127.0.0.1:8080/tcp` in the `full`
  profile and no host ports in `vpn-only`. When `VPN_PROXY_ENABLED=1`,
  `vpn-proxy` publishes exclusively `127.0.0.1:${VPN_PROXY_PORT:-8888}/tcp`
  (plus `127.0.0.1:${VPN_SOCKS5_PORT:-1080}/tcp` when `VPN_SOCKS5_ENABLED=1`).
  Gluetun’s control server uses namespace loopback and denies all routes.
- **Verified startup** · A start commits only after a passing live check.
  Checker exit `1` requires an observed problem. An unmade check is `2`.
- **Pinned target** · Keep `.runtime.json` separate from `.env`, including
  after a stop. Pin engine and Compose calls. Leave global defaults alone.
- **Exclusive operations** · Serialize starts, stops and Compose mutations
  on the lifecycle guard. Give the monitor its own guard. Emergency stops
  bypass the wait.
- **Host monitoring** · Keep the monitor and `.monitor/` outside containers.
- **Runtime isolation** · Keep engine differences in the overlays, require
  rootless Podman and set `restart: "no"` on both engines.
- **Least privilege** · Drop all capabilities, add back only those needed
  and set `no-new-privileges`. Track `:latest` upstream images and verify
  after pulls. Mount the WireGuard key as a Compose secret.

## Layers

Each layer builds on the ones below it. Whether a stack is safe is decided
in one place, the live check, whichever layer asked.

| Layer | What it does | Entry point |
| --- | --- | --- |
| Mac app | Shows state and runs `gluetun-stack` commands. For torrents it also uses qBittorrent’s Web API on `127.0.0.1` | [`macos-app/`](../macos-app/), [the app guide](app.md) |
| Command line | One `gluetun-stack` command per task | [`gluetun-stack`](../gluetun-stack), [`cli/`](../lib/gluetun_stack/cli/) |
| Lifecycle scripts | Start, check, watch and stop, under one lock | The `*.sh` files in the project folder |
| Shared rules | Parsers, policy tables and decisions, without shell | [`lib/gluetun_stack/`](../lib/gluetun_stack/) |
| Containers | Gluetun, qBittorrent, tracker sync and the proxy | `compose*.yaml` |

The app and the command line exchange [JSON with a `schema_version`](commands.md#output-for-scripts).
Secrets travel on standard input, because every program on the Mac can read
another one’s arguments.

## Services and privileges

[`compose.yaml`](../compose.yaml) defines the base `gluetun` service, and
service overlays (`compose.qbittorrent.yaml`, `compose.trackers.yaml`, and
`compose.proxy.yaml`) add the remaining active services and their startup
order. Tracker sync reuses the Gluetun image with its own entrypoint.

| Service | Starts when | User and writable storage |
| --- | --- | --- |
| `gluetun` | Compose starts the project | Root, `/dev/net/tun` and `./state` mounted at `/gluetun` |
| `qbittorrent` | Gluetun is healthy | UID 0 at entry, then `qbtUser`. Writes to `/config`, `/downloads` and 64 MiB of temporary space. |
| `trackers-sync` | Gluetun is healthy and qBittorrent has started | UID/GID `65534`. Only 1 MiB of temporary space. |
| `vpn-proxy` (opt-in) | Gluetun is healthy (`VPN_PROXY_ENABLED=1`) | UID 0 briefly to read mode-600 secret mounts, then drops to `65534:65534` before binding. Read-only root + 1 MiB `/tmp`. |

All dependents (`qbittorrent`, `trackers-sync`, and opt-in `vpn-proxy`) have
read-only root filesystems. Their `/tmp` mounts use `noexec,nosuid,nodev`.
qBittorrent uses `UMASK: "077"` for private files.

Compose runs `/gluetun-entrypoint healthcheck`. The 60-second start
period extends the image’s 10-second default for slow handshakes.
The dependency setting `restart: true` propagates an explicit Compose
restart or recreation to dependent services. It does nothing after a
crash.

### Resource limits

A runaway torrent client must not take the VPN down with it.

| Service | Processes | Memory | When the VM runs out of memory |
| --- | --- | --- | --- |
| `gluetun` | 512 | Not limited | Ended after the others |
| `qbittorrent` | 1,024 | Not limited, because it depends on your torrents | Ended first |
| `trackers-sync` | 64 | 64 MiB | Ended first |
| `vpn-proxy` | 256 | 256 MiB | Ended first |

### Linux capabilities

Gluetun needs four capabilities for the tunnel, DNS and state files.

| Capability | Reason |
| --- | --- |
| `NET_ADMIN` | Configure WireGuard and the firewall. |
| `NET_BIND_SERVICE` | Bind the DNS server to port 53. |
| `CHOWN` | Give the public IP and forwarded port files to the configured UID and GID. |
| `DAC_OVERRIDE` | Rewrite those mode-644 files as root after changing ownership. |

`NET_RAW` stays dropped. The health check can use DNS when ICMP sockets
are unavailable.

qBittorrent’s four capabilities support the image’s entrypoint and signal
handling. The peer process itself runs as `qbtUser`.

| Capability | Reason |
| --- | --- |
| `SETUID`, `SETGID` | `doas` switches to `qbtUser`. Without them the container can fail at `setresgid`. |
| `KILL` | `tini` forwards `SIGTERM` across UIDs. Otherwise the stop can exhaust its 30-minute grace period and lose resume data. |
| `CHOWN` | The entrypoint runs `chown -R qbtUser /config`. Without it, access depends on macOS bind-mount behavior. |

Tracker sync has no capabilities. Recheck privileges whenever you
[update a container image](../CONTRIBUTING.md#bump-a-pinned-image).

## Security model

### Two loopback interfaces

The Web UI is published on the **Mac’s loopback**. A request from the
Mac to the qBittorrent version API without credentials must return `403`.
This depends on how the VM forwards connections, so verify it on each
runtime.

Inside **Gluetun’s network**, qBittorrent permits password-free API access
from loopback (`WebUI\LocalHostAuth=false`). The port-forwarding hooks
and tracker sync depend on it. Tracker sync can reach every listener
there, even with its read-only root and limited privileges.

> [!CAUTION]
> Any additional container in this namespace could administer qBittorrent,
> including settings that run programs inside its container. Keep the
> monitor on the host.

### Closed Gluetun control server

Gluetun listens on `127.0.0.1:8000` inside the namespace, away from the
engine bridge. An empty auth file would expose routes for reading the
public address and stopping the VPN. The [deny-all policy](../gluetun/control-server-auth.toml)
defines one role with no routes, mounted read-only outside `./state`.

Startup validates the policy file. The checker inspects the control
settings and sends an unauthenticated `GET /v1/vpn/status` inside the
namespace. A `401` passes, a `2xx` fails, and any other response or
transport error is inconclusive. The health check uses a separate server.

### Shared VPN HTTP/HTTPS `CONNECT` proxy (opt-in)

When `VPN_PROXY_ENABLED=1` (or `STACK_PROFILE=vpn-only`), `stack-compose.sh`
layers [`compose.proxy.yaml`](../compose.proxy.yaml) and the matching
`compose.proxy.<engine>.yaml` overlay. Under `STACK_PROFILE=vpn-only`,
`compose.qbittorrent.yaml` and `compose.qbittorrent.<engine>.yaml` are omitted
so only `gluetun` (from [`compose.yaml`](../compose.yaml)) and `vpn-proxy` run.

- **Isolated proxy guard:** Gluetun’s built-in HTTP proxy runs inside
  Gluetun’s network namespace with no loopback or private-IP filter and logs
  rejected passwords. Therefore Gluetun’s proxy is never published to the
  host. Instead, Gluetun listens on `:8889` and exposes the network-scoped
  alias `gluetun-proxy-upstream` exclusively on an `internal: true` bridge
  (`proxy-upstream`), with `HTTPPROXY_STEALTH=on`, `HTTPPROXY_LOG=off`, and
  dedicated upstream Compose secrets (`proxy_upstream_{user,password}`).
  Because `vpn-proxy` must attach to `default` to publish loopback ports on
  the host, `vpn-proxy` relies on application-layer containment (least
  privilege, read-only root, strict SSRF filtering, and forwarding solely to
  `gluetun-proxy-upstream:8889`) rather than Gluetun’s kernel netns kill
  switch, whereas external client containers attached only to
  `gluetun-vpn-clients` retain a container-network kill switch.
- **Pinned upstream:** `vpn-proxy` holds the upstream credentials and has a
  normal route to the internet, so it must never follow a name to another
  host. It disables search-domain inheritance (`dns_search: [.]`), excludes
  both its default-route bridge and its own locally verified
  `gluetun-vpn-clients` interface (`PROXY_CLIENTS_SELF_HOST=vpn-proxy-clients-net`),
  resolves `gluetun-proxy-upstream` once at startup, accepts only a single
  private address on `proxy-upstream`, and never resolves it again. If the
  name isn’t uniquely resolvable on `proxy-upstream`, clients get `502` until
  it is.
- **SSRF & header filtering:** [`gluetun/proxy-guard.py`](../gluetun/proxy-guard.py)
  runs in `vpn-proxy` (`docker.io/library/python:3-alpine`) **outside**
  Gluetun’s namespace, starts with only `DAC_OVERRIDE`, `SETGID`, `SETUID`
  to load its four mode-600 secrets on macOS VirtioFS bind mounts, and drops
  privileges to `65534:65534` before binding `0.0.0.0:8888` (published only
  to `127.0.0.1:${VPN_PROXY_PORT:-8888}`). It requires constant-time client
  `Proxy-Authorization` (`407`), rejects loopback/RFC1918/CGNAT/link-local/
  ULA/IPv4-mapped IPv6/non-canonical numeric IPv4/single-label/local targets
  (`403`) plus `Host`/URI mismatches, userinfo, and pipelined bytes (`400`),
  strips client auth and forwarding headers, and forces `Connection: close`
  on plain HTTP. Gluetun’s DoT resolver keeps DNS rebinding protection active
  (`DNS_REBINDING_PROTECTION_EXEMPT_HOSTNAMES` and `DNS_PUBLIC_NAMES_AS_LOCAL`
  must stay empty) so public domains resolving to internal IPs are also blocked.
- **Opt-in guarded SOCKS5h & zero-URL telemetry:** When `VPN_SOCKS5_ENABLED=1`,
  `stack-compose.sh` also layers [`compose.socks5.yaml`](../compose.socks5.yaml),
  starting an RFC 1929 username/password-authenticated SOCKS5h (`CONNECT`-only)
  listener inside `vpn-proxy` (`127.0.0.1:${VPN_SOCKS5_PORT:-1080}` and
  `vpn-proxy:1080`). It enforces the exact same SSRF blocklist, rejects `BIND`
  and `UDP ASSOCIATE` (`0x07`), and tunnels upstream over `CONNECT` to Gluetun's
  internal `:8889` HTTP proxy—keeping Gluetun's `SOCKS5_ENABLED=off` and DoT
  DNS-rebinding protection untouched. `vpn-proxy` also flushes strictly
  aggregate zero-URL counters (`active_connections`, `bytes_sent`,
  `bytes_received`, `ssrf_blocked`, `auth_failures`) to `/tmp/proxy-stats.json`
  on its private tmpfs, and `gluetun-stack proxy clients` audits containers
  attached to `gluetun-vpn-clients` for non-internal network leak paths.
- **External container kill switch:** `vpn-proxy` attaches to an
  `internal: true` network named `gluetun-vpn-clients` (no default internet
  route). `gluetun` never attaches to `gluetun-vpn-clients`, so external
  containers cannot bypass `vpn-proxy` and fail closed whenever `vpn-proxy`
  stops. `SOCKS5_ENABLED=off` and `SHADOWSOCKS=off` remain enforced.

## Runtime overlays

| Setting | [Podman](../compose.podman.yaml) | [Docker](../compose.docker.yaml) |
| --- | --- | --- |
| Logging | `k8s-file`, `max-size: 10mb` | `local`, `max-size: 10m`, `max-file: 3` |
| Restart policy | `"no"` for all services | `"no"` for all services |
| SELinux | `label=disable` on each service | No workaround |

Neither Docker’s daemon nor `podman-restart.service` should restore the
project without health ordering, a live check and a monitor. An exited
container stays down. A persistent failure triggers teardown by the
monitor. [Restart after a reboot](maintenance.md#after-a-reboot-or-vm-restart)

On Podman, `label=disable` removes SELinux separation for the whole
container. The VM otherwise denied the TUN device and macOS mounts.
Keep Podman rootless. When testing a Podman upgrade, retest without
the workaround one service at a time, checking the connection, writes,
tracker sync and kill switch.

## DNS and privacy

Gluetun uses DNS over TLS via Cloudflare and Quad9, with caching and
malicious-domain blocking enabled and upstream IPv6 disabled. During
bootstrap it uses plaintext DNS before the TLS resolver is ready.
The firewall restricts that traffic. The checker inspects the resulting
configuration and rules. [Limits of verification](verification.md#what-it-cannot-do)

### Why the upstream is explicit

Both runtimes set `dns: [1.1.1.1]` and `dns_search: ["."]`. Search
domains inherited from the host could otherwise survive Gluetun’s
rewrite of `/etc/resolv.conf` and trigger local DNS forwarding.

- **Docker** · The embedded `127.0.0.11` resolver can forward inherited
  host DNS from the daemon’s network outside Gluetun’s firewall. An
  explicit upstream keeps forwarding inside the VPN namespace. Setting
  `127.0.0.1` here can loop through Docker’s resolver. See Docker’s
  [upstream classification](https://github.com/moby/moby/blob/docker-v29.5.2/daemon/libnetwork/internal/resolvconf/resolvconf.go)
  and [resolver forwarding](https://github.com/moby/moby/blob/docker-v29.5.2/daemon/libnetwork/resolver.go).
- **Podman** · The Netavark bridge gateway can run `aardvark-dns` on
  the container’s local subnet. Gluetun permits local subnet traffic.
  Keep the gateway out of the resolver configuration and block DNS
  before the local subnet `ACCEPT` rules.

### What the checker inspects

1. Confirm the engine’s `Dns` and `DnsSearch` values and Gluetun’s DNS
   and firewall settings.
2. Require `/etc/resolv.conf` to use only `127.0.0.1` without search
   domains. Bootstrap `1.1.1.1` or a missing loopback listener gives
   `NOT READY:`.
3. Check live `iptables` and `ip6tables` default `DROP` policies. The first
   three `OUTPUT` rules must accept loopback and drop non-tunnel TCP
   and UDP port 53. In `iptables`, a fourth rule must drop packets from the
   tunnel address (`10.2.0.2`) that would leave outside `tun0`. It has to
   come before Gluetun’s rule for established connections, which applies
   to every interface. The [post-rules file](../gluetun/post-rules.txt)
   is mounted read-only at `/iptables/post-rules.txt`.
4. Require TCP and UDP service on `127.0.0.1:53`. An IPv6 wildcard
   socket may also serve IPv4. In that case the checker tests TCP on
   IPv4 loopback and sends a UDP A query for `example.org.` there.
   The query can reach upstream resolvers. No HTTP request goes to
   that domain.

Avoid `DNS_UPSTREAM_PLAIN_ADDRESSES` and LAN entries in
`FIREWALL_OUTBOUND_SUBNETS`. They can expose DNS or overlap Proton’s
WireGuard and NAT-PMP route. `DNS_UPSTREAM_RESOLVERS` accepts allowlisted
Gluetun DoT provider presets (default `cloudflare,quad9`), while
`DNS_BLOCK_ADS` and `DNS_BLOCK_SURVEILLANCE` default to `off` for tracker and
web seed compatibility and can be opted into via `.env` or `gluetun-stack config`.
DoT (`DNS_UPSTREAM_RESOLVER_TYPE=dot`), `DNS_UPSTREAM_IPV6=off`,
`BLOCK_MALICIOUS=on`, and DNS-rebinding protection remain mandatory.

### Other external requests

- `UPDATER_PERIOD: "0"` disables Gluetun’s Proton server updater.
  The stack stores no full account credentials for updates.
- The monitor randomizes its daily check time within the configured
  window. [Who sees each request](verification.md#trust-boundaries)
- GeoIP lookups use a local database fetched over HTTPS with
  [download limits](configuration.md#update-geoipsh). The reader rejects
  files over 256 MiB. It limits each decode to 10,000 values, 1 MiB and
  one second, including pointer expansion.

## Why `stack-compose.sh` exists

[`stack-compose.sh`](../stack-compose.sh) pins `--project-name gluetun-stack`,
absolute paths for the shared file and selected overlay, and `--env-file`.
It clears [routing overrides](configuration.md#runtime-selection).
Otherwise a stray `COMPOSE_FILE` or `COMPOSE_PROJECT_NAME` could point
verification or shutdown at the wrong project.

[`lib/container-runtime.sh`](../lib/container-runtime.sh) applies the
same principle to engine commands.

- **Target** · Ordinary calls validate the endpoint before using the
  saved Docker context or Podman connection. Endpoints are local Unix
  sockets or Podman SSH connections to localhost. Children inherit a
  snapshot and refuse a changed record. [Switching targets](maintenance.md#switch-runtimes)
  also requires checking the previous runtime.
- **Podman** · Docker Compose uses the machine’s forwarded socket. Only
  one machine may match the saved SSH port and its `Rootful` setting
  must be `false`. Missing or ambiguous metadata blocks Compose.
  [Socket forwarding](troubleshooting.md#podman-socket-forwarding)
  can differ from the named rootless connection. An emergency stop
  can still use that pinned connection, and teardown can use labels.
- **Docker** · Startup and checking require Engine 28 or newer for
  loopback publication. Stopping remains possible on an older engine.

## Locks and serialization

> [!CAUTION]
> Keep both guard files in place. Unlinking one can let two processes
> lock different files and operate at the same time.

### The lifecycle lock

Starts, stops and [mutating Compose commands](commands.md#stack-composesh)
take an exclusive nonblocking `flock` on `.monitor/lifecycle.guard`.
A second operation fails with `another stack lifecycle operation is running`.

Descriptor 9 carries the lock. Startup rollback can reuse it when
calling `stop-stack.sh`. The monitor closes its copy. Startup releases
the lock once the new monitor holds its own guard so the monitor can
initiate teardown during its first check.

### The monitor lock

[`lib/monitor-files.py`](../lib/monitor-files.py) takes a POSIX record
lock on `.monitor/monitor.guard`. Descriptor 8 survives `exec` into the
monitor. The checker, alert commands and stop script close their copies.
The kernel releases the lock on exit, even with a partial PID record.

Records in `.monitor/lock/` identify the monitor and checker by PID,
kernel start time and command name. `monitor_stop` checks those fields
to avoid signaling a recycled PID. It sends `SIGTERM`, escalates to
`SIGKILL` after 10 seconds and requires both processes to be gone.
It takes the guard before clearing records to protect a new monitor.

### Immediate stops

Emergency shutdown calls `stack_stop_immediately` on the IDs observed on
the verified engine. Each stop attempt has a five-second command deadline
and one retry. A busy lifecycle lock cannot delay the initial stop.
If it blocks subsequent verified removal, the monitor keeps the verdict
and retries on each tick.

`.monitor/status.json` keeps `leak` with `last_exit_code` 4 for as long as the
stop isn’t confirmed. The app and `gluetun-stack status` then ask for an
emergency stop. The first verified removal, by the monitor or by
`stop-stack.sh`, changes the code to 3. The leak itself stays visible until the
next start.

Emergency stops, fallback label checks and VM probe cleanup use the
original Unix socket or local Podman SSH URL. A Podman identity path
comes from verified metadata for this operation. The scripts don’t
read the key contents or save them in `.runtime.json`.

Without an explicit Podman identity, named calls must reverify the
endpoint each time. Compose removal always requires fresh verification.
Changed or unavailable metadata can leave shutdown unconfirmed.

### Private monitor state

- `.monitor/` stays on the host. The owner is the operator. Directories
  use mode `700` and files use `600`. Old `state/monitor` data is ignored.
- `monitor.log` includes the monitor’s checker transcripts and VPN exit
  address. It survives teardown. Process checks work even if the log
  cannot be opened.
- `history-YYYY-MM.jsonl` holds one JSON record per check, start, stop,
  alert and monitor run, written by [`journal.py`](../lib/gluetun_stack/journal.py).
  Each record carries the SHA-256 of the line before it. Free text passes
  through the diagnostics redaction first. Twelve months are kept.
- Writing the history can’t change an outcome. It waits at most a second
  for its own lock, never raises, and runs after the action it records.
  Containers always stop before a leak is written down.
- `gluetun-last.log` keeps the redacted end of Gluetun’s log from the last
  stop or failed check.
- The file helper rejects symbolic links, hard links, non-regular files
  and state owned by another user. Nonblocking opens prevent a FIFO
  from hanging a start or stop.
- Past 20,000 lines or 4 MiB, the log is truncated in place to the newest
  10,000 lines, at most 2 MiB. The inode stays open throughout.

### Internal environment variables

The scripts pass lock ownership, target and monitor state through
`STACK_LIFECYCLE_PID`, `STACK_RUNTIME_TARGET`, `STACK_RUNTIME_PROJECT`,
`STACK_MONITOR_LOGGED_PID`, `STACK_MONITOR_PID` and `STACK_CHECKER_*`.
Leave these to the scripts.

## Startup

[`start-stack.sh`](../start-stack.sh) checks the selected target and
configuration before changing the running project.

1. Take the lifecycle lock. Check the target, any requested switch, the
   engine’s privileges, Docker version where applicable and Compose.
2. Check `.env` and secret permissions. Resolve the downloads folder
   and reject aliases of protected locations. Validate the deny-all
   policy before writing to the qBittorrent profile.
3. Check tracker script syntax. Install the seed profile if needed,
   validate qBittorrent’s settings, then check the port and timeout.
4. Resolve the VPN mode and countries. Consult the catalog if available.
   Persist a changed selection and validate the rendered Compose project.
   **[Dry runs](verification.md#dry-run-what-it-checks) end here.**
5. Try to refresh GeoIP. A download failure can warn without blocking
   startup. List the project and check that `127.0.0.1:8080` is available
   on a fresh start.
6. Save `.runtime.json` before stopping the previous monitor and its
   checker. A failed save leaves the old monitor and containers alone.

### Transactional startup

**Open the transaction.** Install the rollback trap, then stop a running
qBittorrent and recheck its profile. qBittorrent can flush new settings
on shutdown after the first validation.

**Start and configure.** Run Compose `up -d` and wait for Gluetun’s
health. The settling steps share `STARTUP_TIMEOUT_SECONDS`. A blocking
command can exceed it. In forwarding mode, reconcile the port if the
hook missed it. Other modes set `tun0` and `QBT_UNFORWARDED_PORT` directly.

**Verify.** Retry the live check until it passes or the deadline expires.
Exit `5` in forwarding mode triggers another port reconciliation.
An observed safety failure (`1`) or leak (`3` or `4`) ends retries immediately.

**Roll back on failure.** An incomplete start, a failed or inconclusive
final check, or a handled interruption runs `./stop-stack.sh --timeout 0`
under the same lock. This includes a second shutdown attempt after
checker exit `4`. Stop status `0` or `2` counts as down. Otherwise the
script attempts Compose `down --timeout 0 --remove-orphans`. If that
also fails, [finish the stop manually](troubleshooting.md#stop-exit-1).
Handled signals exit `129`, `130` or `143`.

**Hand off after a pass.** Startup removes the rollback trap and announces
the first pass. Unless `MONITOR_DISABLE=1`, it passes the VPN mode to
`nohup` and the monitor helper, which detaches with `setsid`, opens the
private log and executes `monitor-stack.sh`. Startup also leaves a note
of the state it has just checked in `.monitor/startup-check.json`. If the
monitor’s own first reading matches it exactly, the check counts and isn’t
repeated. Any difference, or a note older than two minutes, leads to a
fresh live check. [Monitor readiness](verification.md#continuous-watch)
is separate from committing the start.

### Leak shutdown

The checker tests [three leak conditions](verification.md#leak-tripwires)
in this order.

1. **IPv6** · Inspect routes in every table, including specific routes
   without a default. Count overlaps with global unicast `2000::/3`
   and the NAT64 prefixes `64:ff9b::/96` and `64:ff9b:1::/48`. Link-local
   and private ULA routes alone don’t count. With a matching route, an
   IPv6 address from `wget -6` is a leak. Unreadable routes, an empty
   `IPV6_CHECK_URL` despite a route, or a failed or malformed response
   leave this probe inconclusive.
2. **Mac** · Compare `curl -4` on the Mac with `wget -4` through Gluetun.
   Equal addresses trigger shutdown even if the VM cannot be measured.
3. **VM** · Compare the exit against the engine’s default network.
   This catches a bridged VM taking another path. The probe still runs
   if the Mac’s baseline is missing.

The VM probe reuses the running Gluetun image by ID in a temporary
container with `--rm --init --pull=never --cap-drop ALL`, a read-only
root, `no-new-privileges`, user `65534:65534` and no mounts or Compose
labels. A failed launch or rate-limited service can leave the comparison
[unmade](troubleshooting.md#exit-2-unknown).

A leak triggers an [immediate stop](#immediate-stops) with zero grace.
When possible the checker prints up to 20 lines of Gluetun’s log, limited
to five seconds and 16 KiB, then attempts Compose removal and checks
both project labels for running containers. Exit `3` confirms
the stop. Exit `4` means a failure or an unverified stop, even if an earlier
line said `STOPPED:`. [Respond to a leak](troubleshooting.md#exit-3-4-leak)

## Checker design notes

### How results combine

[`check-connection.sh`](../check-connection.sh) delegates to the single-process
Python verifier ([`checker.py`](../lib/gluetun_stack/checker.py),
[`checker_proxy.py`](../lib/gluetun_stack/checker_proxy.py),
[`checker_qbt.py`](../lib/gluetun_stack/checker_qbt.py), and
[`checker_egress.py`](../lib/gluetun_stack/checker_egress.py)), which tracks
each child subprocess in its own process group. `SIGHUP`, `SIGINT` or `SIGTERM`
stops all active probe groups, cleans up any throwaway VM probe container, and
exits `129`, `130` or `143` (respecting inherited `SIG_IGN`).

Preparation includes stopped containers and compares namespaces via
`readlink /proc/self/ns/net`. When Gluetun is running, a missing or
stopped dependent container or an unhealthy Gluetun defers its not-ready
status until containment and leak probes run. Otherwise, the checker
combines results in priority order.

1. A confirmed leak (`3` or `4`).
2. An observed Web UI, proxy, Gluetun authentication, firewall or qBittorrent safety failure (`1`).
3. A deferred preparation or qBittorrent not-ready state (`5`), **only** when containment and leak baselines were verified (or VPN/proxy egress was confirmed blocked); if containment or a live baseline is unverified, it returns `2` (`UNKNOWN`).
4. Any remaining inconclusive check (`2`).
5. All required checks passed (`0`).

[How the monitor responds to each result](verification.md#what-the-results-mean)

Startup and the monitor stop the stack after any observed safety failure, so
their checks end at the first one (`STACK_CHECK_FAIL_FAST=1`) instead of keeping
the shutdown waiting. A check that you run continues to the leak comparison.

### External probes

The address requests from the Mac, Gluetun and the VM run at the same time.
The IP clients skip user configuration and proxies. They use HTTPS with
one attempt, no redirects and bounded time and output. Requests inside
Gluetun also run under `timeout`. Each echo response must fit in 64 bytes
and contain one address of the expected family, optionally surrounded
by whitespace. All three requests for the two IPv4 comparisons force IPv4
so a dual-stack Mac can’t supply an address from the wrong family.

The server catalog lists connection addresses, which can differ from exit
addresses or lag new servers. A missing match is informational. In Secure
Core a match can be an entry hop. An unexpected country then produces
`NOTE:` instead of `WARN:`. The checker strips control characters from
catalog and GeoIP text.

### Preferences and sockets

The [saved and running settings](configuration.md#qbittorrent-settings-the-stack-enforces)
share `QBT_SETTINGS`. When parked on `lo` with integer port `0`, qBittorrent
can derive `random_port=true` from its port. The checker allows this while
parked. If a missing field leaves parking possible, the missing evidence
gives `2` unless another setting fails. Random ports on `tun0` fail.

The `current_network_interface` preference can still say `tun0` when
libtorrent has no listening socket. The checker collects these in one
namespace execution.

- Interface addresses from `ip -o addr show`.
- TCP and UDP sockets from `/proc/net/tcp`, `tcp6`, `udp` and `udp6`.
- `/etc/resolv.conf` and the live `iptables -S` and `ip6tables -S` rules
  where available.

At least one TCP or UDP listener must use the peer port. Every such
socket in either address family must bind to a `tun0` address. Even
without preferences, the checker still inspects DNS and the firewall.
A visible violation takes precedence over missing preferences.

| Observation | Result |
| --- | --- |
| Socket on another interface | `1` immediately, even during DNS startup |
| Address on both `tun0` and another interface, or unreadable socket data | `2` |
| No listener or no `tun0` after retries | `5` |
| Stale address still unassigned after retries | `1` |
| Parked on `lo` | `5` |
| Missing or unapplied forwarded port | `5` |

A binding fault alone doesn’t establish a leak. The firewall can still
block egress. During a reconnect the checker allows up to three
observations of transient conditions, `LISTEN_RECHECK_SECONDS` apart.
In forwarding mode it compares the listener with
`/tmp/gluetun/forwarded_port` inside Gluetun.

## Teardown

[`stop-stack.sh`](../stop-stack.sh) records failures and continues where
possible so one failure cannot hide another.

1. Take the lifecycle lock and check the saved runtime.
2. List containers through Compose or use the fixed project labels if
   Compose cannot render. If both fail, leave the monitor watching.
3. Stop the monitor and checker unless the caller is that monitor.
4. Stop `vpn-proxy` (when enabled), tracker sync, qBittorrent and finally
   Gluetun. Stopping `vpn-proxy` first cuts off external host/container proxy
   clients immediately while letting qBittorrent announce its stop through the
   VPN.
5. Attempt Compose `down --remove-orphans`. On failure, force-remove
   identified containers and sweep labeled leftovers.
6. Verify removal with Compose where available and the
   `com.docker.compose.project` and `io.podman.compose.project` labels.
   Check the network (noting if `gluetun-vpn-clients` remains attached to
   external containers, where it still has no internet route) and probe
   `127.0.0.1:8080` (in `full` profile) and `127.0.0.1:${VPN_PROXY_PORT:-8888}`
   (when proxy is enabled) for release.

Each service gets its configured grace period unless `--timeout`
overrides it. The script reports unclean exits and prints recent logs
before removal. Gluetun’s port-forwarding down hook omits
`--retry-connrefused` because qBittorrent has stopped by then and
Gluetun has a five-second shutdown budget.

An empty leftover network warns. An incomplete label sweep or
inconclusive port check fails. Podman can release the port late, so
the script allows up to five five-second probes.
[Stop exit codes](commands.md#stop-stacksh)

## File map

### Scripts

| File | Responsibility | Selected constants in code |
| --- | --- | --- |
| [`start-stack.sh`](../start-stack.sh) | Thin entry wrapper delegating to [`startup.py`](../lib/gluetun_stack/startup.py) & [`startup_preflight.py`](../lib/gluetun_stack/startup_preflight.py) | Poll intervals, binding request timeout, 45-second handoff |
| [`check-connection.sh`](../check-connection.sh) | Thin entry wrapper delegating to [`checker.py`](../lib/gluetun_stack/checker.py), [`checker_qbt.py`](../lib/gluetun_stack/checker_qbt.py), [`checker_proxy.py`](../lib/gluetun_stack/checker_proxy.py), [`checker_egress.py`](../lib/gluetun_stack/checker_egress.py) | Expected ports and HTTP deadlines |
| [`stop-stack.sh`](../stop-stack.sh) | Thin entry wrapper delegating to [`teardown.py`](../lib/gluetun_stack/teardown.py) | Stop order, 10-second fallback grace, five Web UI probes |
| [`monitor-stack.sh`](../monitor-stack.sh) | Watch local changes, including split routes via `route -n get` | [Monitor settings](configuration.md#monitor-stacksh) |
| [`update-geoip.sh`](../update-geoip.sh) | DB-IP City Lite download | URL, retries, current and previous monthly releases |
| [`stack-compose.sh`](../stack-compose.sh) | Operator wrapper delegating to [`compose_cli.py`](../lib/gluetun_stack/compose_cli.py), also sourced by `monitor-stack.sh` | Lock-free commands |
| [`lib/container-runtime.sh`](../lib/container-runtime.sh) | Shared shell runtime helpers sourced by `monitor-stack.sh` and entry wrappers | Project name `gluetun-stack` |
| [`lib/stack_helpers.py`](../lib/stack_helpers.py), [`lib/stack_entry.py`](../lib/stack_entry.py) | Entry points for the helper verbs the shell scripts call | Verb table in [`helper_verbs.py`](../lib/gluetun_stack/helper_verbs.py) |
| [`lib/cli_main.py`](../lib/cli_main.py) | Entry point for the `gluetun-stack` commands written in Python | Command table in [`cli/__init__.py`](../lib/gluetun_stack/cli/__init__.py) |
| [`lib/gluetun_stack/`](../lib/gluetun_stack/) | Shared parsers, rules and checks, one module per area; [`cli/`](../lib/gluetun_stack/cli/) holds one module per command | `QBT_SETTINGS` in [`qbt_policy.py`](../lib/gluetun_stack/qbt_policy.py), country grammar in [`catalog.py`](../lib/gluetun_stack/catalog.py) |
| [`lib/vpn-mode.sh`](../lib/vpn-mode.sh) | Map modes to Gluetun switches | [Mode table](vpn-modes.md#under-the-hood) |
| [`lib/monitor-lock.sh`](../lib/monitor-lock.sh) | Identify processes and stop the monitor | 10 seconds before `SIGKILL` |
| [`lib/monitor-files.py`](../lib/monitor-files.py) | Monitor guard, private state and safe log handling | Rotation thresholds |
| [`lib/select-countries.py`](../lib/select-countries.py) | Interactive country picker | Key bindings |
| [`lib/geoip-lookup.py`](../lib/geoip-lookup.py) | Standard library MMDB reader | Decode budgets, 256 MiB file limit |
| [`qbittorrent/sync-trackers.sh`](../qbittorrent/sync-trackers.sh) | Long-running container entrypoint. Keep it off the host. | Tracker URL grammar, 2,048-character limit, HTTP timeouts |

### Other tracked files

- [`compose.yaml`](../compose.yaml) defines the base `gluetun` service and
  [shared settings](configuration.md#settings-fixed-in-composeyaml);
  [`compose.qbittorrent.yaml`](../compose.qbittorrent.yaml) and
  `compose.qbittorrent.{docker,podman}.yaml` layer `qbittorrent` plus Gluetun's
  loopback Web UI port (`127.0.0.1:8080`) and port-forwarding hooks when
  `STACK_PROFILE=full` (omitted when `STACK_PROFILE=vpn-only`);
  [`compose.trackers.yaml`](../compose.trackers.yaml) and
  `compose.trackers.{docker,podman}.yaml` add `trackers-sync` when
  `STACK_PROFILE=full` and `TRACKER_MODE=public` (omitted in `private` mode);
  [`compose.proxy.yaml`](../compose.proxy.yaml),
  `compose.proxy.{docker,podman}.yaml`, and opt-in
  [`compose.socks5.yaml`](../compose.socks5.yaml) add the shared VPN proxy
  guard and optional SOCKS5h listener.
  [`compose.watch.yaml`](../compose.watch.yaml) adds the opt-in `/watch` bind
  mount when `STACK_PROFILE=full` and `TORRENT_WATCH_PATH` is set;
  [`compose.mtu.yaml`](../compose.mtu.yaml) injects opt-in validated
  `WIREGUARD_MTU` (`1280`–`1420`) when configured.
  The [runtime overlays](#runtime-overlays) select logging and security options.
- [`gluetun/`](../gluetun/) contains the control policy, DNS firewall rules,
  [`proxy-guard.py`](../gluetun/proxy-guard.py), and
  [`observer.py`](../gluetun/observer.py), which `gluetun-stack self-test`
  runs inside Gluetun’s network to try to get around the firewall.
- [`qbittorrent/defaults/qBittorrent.conf`](../qbittorrent/defaults/qBittorrent.conf)
  seeds a new profile.
- [`contrib/launchd/`](../contrib/launchd/) contains the optional [login agent](maintenance.md#monitor-at-login).
- [`e2e/`](../e2e/) contains the live tests, which need a container VM and
  never run by themselves. `dev/` holds working notes for contributors.
- [`tests/`](../tests/) contains the [offline tests](../CONTRIBUTING.md#how-the-tests-are-organized).
  [Ruff](../ruff.toml), [macOS CI](../.github/workflows/ci.yml) and
  [Dependabot](../.github/dependabot.yml) cover linting, tests and dependency updates.
- [`AGENTS.md`](../AGENTS.md) governs contributions. [`llms.txt`](../llms.txt)
  summarizes the project and links the main documentation for assistants.
- [`.env.example`](../.env.example) and [`secrets/README.md`](../secrets/README.md)
  guide local setup.

### Local state, ignored by Git

| Path | Contents |
| --- | --- |
| `.env` | User settings and managed block. Rewrites use `.env-*`. |
| `.runtime.json` | Saved target. Writes use `.runtime-*`. |
| `.monitor/` | Both guards, process records, readiness marker, startup’s last check, history and log |
| `secrets/` except `README.md` | WireGuard private key and (when proxy enabled) mode-600 `proxy_{client,upstream}_{user,password}` files |
| `qbittorrent/config/` | Profile, password hash, cookies and torrent state |
| `state/` | Gluetun state and `servers.json` catalog |
| `geoip/` | DB-IP City Lite database |
| `.devcontainer/`, `.claude/`, `.pi/` | Machine-specific editor and assistant configuration |
| `__pycache__/`, `.ruff_cache/`, `.DS_Store` | Python bytecode, Ruff cache and Finder metadata |

[Return to the diagram](#the-shape-of-it) · [Contributing](../CONTRIBUTING.md) · [All docs](README.md)
