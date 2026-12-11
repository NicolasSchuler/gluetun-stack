# Architecture

This page explains how the scripts enforce what [How it stays safe](./verification.md) describes. Terms follow the [glossary](./README.md#glossary).

Read this if you are changing service relationships, locks, the live check or the teardown path.

## Invariants

Keep these true. A change that weakens one needs a regression test and a reason in the pull request.

- **One network, owned by Gluetun.** qBittorrent and `trackers-sync` use `network_mode: service:gluetun`; no other container joins.
- **Loopback-only publishing.** Only `127.0.0.1:8080/tcp` is published; the live check fails on any other set, and teardown verifies the port is free.
- **Closed control server.** It listens on namespace loopback and answers every route with `401`.
- **Fail-closed verification.** A start counts only after a passing live check. Exit `1` means an observed unsafe state; a check that could not run is `2`, never `1`.
- **Pinned runtime target.** Every engine and Compose call uses the target in `.runtime.json`, kept apart from `.env` and after a stop; global defaults never change.
- **Serialized lifecycle.** `.monitor/lifecycle.guard` serializes startup, stop and mutating Compose commands; the monitor has its own guard; emergency stops never wait.
- **Host-side monitoring.** The monitor is a host process; `.monitor/` is never mounted into a container.
- **Runtime differences stay in overlays.** Rootless Podman with `label=disable` only in `compose.podman.yaml`; Docker with bounded `local` logs and `restart: "no"`.
- **Least privilege and pinning.** Each service drops all capabilities but what its image needs and sets `no-new-privileges`. Images are pinned to a release tag plus a multi-architecture digest; the key is a Compose secret.

## The shape of it

qBittorrent and the tracker sync live in Gluetun's network namespace, behind its WireGuard tunnel, so Gluetun's firewall is their [kill switch](./README.md#glossary).

```text
Mac (host): every script, including monitor-stack.sh
 │  127.0.0.1:8080, the only published port
 ▼
┌─────────────────────────────────────────────────────────┐
│ network namespace owned by gluetun                      │
│                                                         │
│   gluetun ───── WireGuard tun0 ─────► Proton VPN        │
│     └── control server 127.0.0.1:8000, every route 401  │
│                                                         │
│   qbittorrent      network_mode: service:gluetun        │
│     └── Web UI 127.0.0.1:8080                           │
│                                                         │
│   trackers-sync    network_mode: service:gluetun        │
└─────────────────────────────────────────────────────────┘
```

## Services and privileges

| Service | Network | Runs as | Writable paths | Starts after |
| --- | --- | --- | --- | --- |
| `gluetun` | owns the namespace, with `/dev/net/tun` | root | `./state` at `/gluetun` | — |
| `qbittorrent` | `service:gluetun` | entrypoint UID 0, then `qbtUser` | `/config`, `/downloads`, 64 MiB `/tmp` | Gluetun healthy |
| `trackers-sync` | `service:gluetun` | UID/GID `65534` | 1 MiB `/tmp` | Gluetun healthy, qBittorrent started |

- Both dependents have read-only roots and a `noexec,nosuid,nodev` tmpfs at `/tmp`. qBittorrent runs with `UMASK: "077"` so written config and downloads stay user-private.
- `restart: true` on each dependency restarts the dependents when Compose restarts or recreates it, not after a crash.
- `service_healthy` waits on `/gluetun-entrypoint healthcheck`. Compose extends the image's 10-second start period to 60 seconds so a slow first handshake has time to complete.
- qBittorrent itself needs no capability, since its port is above 1024 and it owns its files. Its four serve the `doas` hand-off, after which only the entrypoint and tini stay UID 0 ([Rootless Podman and Docker](./verification.md#rootless-podman-and-docker)). `trackers-sync` keeps none.

| Service | Capability | Kept for | If dropped |
| --- | --- | --- | --- |
| `gluetun` | `NET_ADMIN` | the WireGuard interface and firewall | no tunnel, no kill switch |
| `gluetun` | `NET_BIND_SERVICE` | its DNS server on port 53 | DNS cannot bind |
| `gluetun` | `CHOWN` | handing the public-IP and forwarded-port files to PUID/PGID | that chown fails |
| `gluetun` | `DAC_OVERRIDE` | rewriting those mode-644 files as root | the rewrite fails |
| `gluetun` | `NET_RAW` (dropped) | — | health check uses DNS, not ICMP |
| `qbittorrent` | `SETUID`, `SETGID` | the `doas` switch to `qbtUser` | crash loop on `doas: setresgid: Operation not permitted`; the live check never passes |
| `qbittorrent` | `KILL` | tini forwarding `SIGTERM` across UIDs | a stop waits out the 30-minute grace period and loses resume data |
| `qbittorrent` | `CHOWN` | `chown -R qbtUser /config` before the switch | per-file errors; access then relies on the macOS bind mount |

Verify a changed set at runtime; see [Bump a pinned image](../CONTRIBUTING.md#bump-a-pinned-image).

## Security model

qBittorrent lets loopback clients use its Web API without a password (`WebUI\LocalHostAuth=false`), which the port-forward hook and `trackers-sync` need. So anything in the namespace has admin access. `trackers-sync` is unprivileged and read-only but shares VPN egress and every local listener; a monitor container would need the same access or another published port.

> [!CAUTION]
> Do not add another container to Gluetun's network namespace. It would get the same password-free control of qBittorrent, including settings that run programs inside the qBittorrent container.

The control server listens on `127.0.0.1:8000`, out of the engine bridge's reach. Unauthenticated, or with an empty auth file, the pinned release serves routes such as `GET /v1/publicip/ip` and `PUT /v1/vpn/status` (stop the VPN) to the namespace. `gluetun/control-server-auth.toml`, mounted read-only outside `./state`, defines one role covering no route, so every route answers `401`.

Startup requires the checked-in deny-all policy. After Gluetun becomes healthy, the checker verifies the control settings and sends an unauthenticated `GET /v1/vpn/status` from inside the namespace. Only `401` passes. A successful response is an unsafe state. Other responses and transport failures leave authentication unverified. The healthcheck uses Gluetun's separate health server.

## Runtime overlays

| Setting | `compose.podman.yaml` | `compose.docker.yaml` |
| --- | --- | --- |
| Logging | `k8s-file`, `max-size: 10mb` | `local`, `max-size: 10m`, `max-file: 3` |
| Restart | `restart: "no"` on all three services | `restart: "no"` on all three services |
| SELinux | `label=disable` on all three services | none |

Both runtimes set `restart: "no"` on every service so neither Docker's daemon (`colima start`, Docker Desktop at login) nor Podman's `podman-restart.service` can restore containers after a reboot or VM restart without `service_healthy` ordering, `./start-stack.sh` verification, and the host monitor. An exited container stays down until the monitor tears the rest down; see [After a reboot or VM restart](./maintenance.md#after-a-reboot-or-vm-restart). Do not add a restart policy for torrenting at boot: the stack would run unverified and unwatched.
`label=disable` turns off SELinux separation for the whole container. Without it the Podman VM denied the TUN device and the macOS bind mounts, one more reason Podman must be rootless. After a Podman upgrade, retest without it one service at a time, until connection, write, synchronization and kill-switch tests pass.

## DNS and privacy

Gluetun resolves names with DNS over TLS through the tunnel to Cloudflare and Quad9, with caching and malicious-domain blocking on and upstream IPv6 off; during bootstrap, before its TLS resolver is ready, it uses plaintext DNS, still through the tunnel.

`compose.yaml` sets `dns: [1.1.1.1]` and `dns_search: ["."]` on Gluetun for both Podman and Docker, and mounts `gluetun/post-rules.txt` at `/iptables/post-rules.txt:ro`.

- On Docker, explicit `dns: [1.1.1.1]` keeps Docker's embedded `127.0.0.11` resolver inside the VPN namespace instead of forwarding inherited host DNS from the daemon's namespace outside Gluetun's firewall; see Docker's [upstream classification](https://github.com/moby/moby/blob/docker-v29.5.2/daemon/libnetwork/internal/resolvconf/resolvconf.go) and [resolver forwarding](https://github.com/moby/moby/blob/docker-v29.5.2/daemon/libnetwork/resolver.go). Do not use `127.0.0.1`, which can loop back through Docker's resolver.
- On Podman, Compose creates a custom Netavark bridge whose gateway runs `aardvark-dns` (for example `10.89.0.1:53`) on the container's `eth0` subnet, which Gluetun's firewall permits for local-link traffic. Explicit `dns: [1.1.1.1]` and `dns_search: ["."]` keep Netavark's gateway and host search domains out of `/etc/resolv.conf`, while `gluetun/post-rules.txt` inserts `iptables` and `ip6tables` `OUTPUT` `DROP` rules for non-`tun0`, non-loopback UDP and TCP port `53` ahead of Gluetun's local-subnet `ACCEPT` rules.
- The live check verifies the container's `Dns` (`["1.1.1.1"]`) and `DnsSearch` (`["."]`) config, Gluetun's DNS and firewall environment switches, `/etc/resolv.conf` pointing exclusively to `127.0.0.1` with no search domains, an active loopback listener on port `53` (`NOT READY` while Gluetun is still on bootstrap `1.1.1.1`), and live `iptables`/`ip6tables` `DROP` policies and port-`53` rules.
- The first three `OUTPUT` rules must accept loopback and drop non-tunnel TCP and UDP port 53. Both transports must serve `127.0.0.1:53`. An IPv6 wildcard in `/proc/net` may also accept IPv4. For this ambiguous case the checker tests TCP on IPv4 loopback and sends an A query for `example.org.` to the same loopback resolver over UDP. The query can reach the configured upstream DNS resolver. No HTTP request goes to that domain.
- No LAN resolver is set: `DNS_UPSTREAM_PLAIN_ADDRESSES` or a LAN subnet in `FIREWALL_OUTBOUND_SUBNETS` can leak DNS or overlap Proton's WireGuard and NAT-PMP route, breaking port forwarding.
- Ad and surveillance blocklists stay off, as they break trackers and web seeds. Keep `cloudflare` first in `DNS_UPSTREAM_RESOLVERS` so Gluetun's bootstrap resolver stays `1.1.1.1`.
- `UPDATER_PERIOD: "0"`: Proton's server-data updater needs full account credentials and waits a full interval before its first run, so the stack stores none.
- The monitor's daily backstop is jittered so `IP_CHECK_URL` lookups have no fixed cadence; see [Trust boundaries](./verification.md#trust-boundaries).
- GeoIP lookups are local; `update-geoip.sh` fetches the database over HTTPS within the [GeoIP size caps](./configuration.md#update-geoipsh). The reader refuses files over 256 MiB and caps each decode at 10,000 values, 1 MiB and one second, counting pointer expansion, so a tiny crafted file cannot expand exponentially.

## Why `stack-compose.sh` exists

Every Compose call goes through this wrapper. It pins `--project-name gluetun-stack`, absolute `--file` paths for `compose.yaml` and the saved overlay, and `--env-file`, and clears the `COMPOSE_*` variables listed in [Runtime selection](./configuration.md#runtime-selection). Otherwise an inherited or dotenv `COMPOSE_FILE` or `COMPOSE_PROJECT_NAME` could aim a `down` or verification at another project, and a stop would report a running stack as stopped.

`lib/container-runtime.sh` pins engine calls too:

- It clears routing overrides. Ordinary calls use the saved `--context` or `--connection` after verifying its endpoint. The [immediate stop](#immediate-stops) uses a direct endpoint when possible.
- The endpoint must be a `unix://` socket or a Podman `ssh://` connection to localhost. Children inherit a snapshot and fail if the record changes.
- Switching targets has its own checks; see [Switch runtimes](./maintenance.md#switch-runtimes).
- Podman Compose uses the machine's forwarded API socket, which follows its `Rootful` setting. So the wrapper requires `Rootful` to be `false` on the one machine whose SSH port matches the saved endpoint, refusing on missing or ambiguous metadata ([Podman socket forwarding](./troubleshooting.md#podman-socket-forwarding)). Emergency stops still use the pinned rootless connection, and `stop-stack.sh` falls back to label-based removal.
- On Docker, starting and checking need a minimum Engine version, since older engines can expose loopback-published ports; stopping does not. See [Choose a runtime](./getting-started.md#choose-a-runtime).

## Locks and serialization

### The lifecycle lock

`start-stack.sh`, `stop-stack.sh` and every mutating `./stack-compose.sh` subcommand first take an exclusive, non-waiting `flock` on `.monitor/lifecycle.guard`. A second operation fails at once with `another stack lifecycle operation is running`. The [read-only subcommands](./commands.md#stack-composesh) skip it.

The lock sits on descriptor 9. A lifecycle script that inherits it reuses it, which is how startup's rollback runs `stop-stack.sh`; the monitor closes it. Startup releases the lock once the new monitor holds its own, so a teardown from the monitor's first check can take it.

The monitor's teardown first stops the containers outside the lock. If your Compose command holds the lock, the follow-up `./stop-stack.sh --timeout 0` refuses; the monitor keeps the verdict and retries each tick until removal is verified.

### The monitor lock

`lib/monitor-files.py` holds a POSIX record lock on `.monitor/monitor.guard` on descriptor 8, kept across `exec` into `monitor-stack.sh`. Children do not inherit it and the OS releases it at exit, so even a half-written PID record is covered; alert commands, the checker and `stop-stack.sh` run with descriptor 8 closed.

Records in `.monitor/lock/` identify the monitor and its checker by pid, kernel start time and command name, so a recycled pid is never signalled. `monitor_stop` sends `SIGTERM`, then `SIGKILL` after 10 seconds, fails unless both are gone, and takes the monitor lock before deleting the records, so a monitor starting meanwhile keeps its lock.

> [!CAUTION]
> Do not delete or unlink either guard file to get past a lock. Two processes could then lock different files and run lifecycle operations at once.

### Immediate stops

The checker and monitor use `stack_stop_immediately` for the IDs they obtained from the verified engine. Each stop attempt has a five-second command deadline. A failed stop gets one retry. The stop, fallback label checks and VM probe cleanup use the original Unix socket or local Podman SSH URL. Podman's identity path is captured from verified metadata for this operation only. No key contents are read by the scripts or added to `.runtime.json`.

A Podman connection without an explicit identity needs fresh endpoint verification before each named call. Unavailable or changed metadata then leaves shutdown unconfirmed. Compose removal always requires fresh verification. The checker returns `4` if it cannot establish that the project stopped.

### Private monitor state

- `.monitor/` is host-only: directory `700`, files `600`, owned by you, outside `./state`. An old `state/monitor` directory is neither trusted nor migrated.
- `monitor.log` holds every checker transcript, including the VPN exit address, and survives a teardown.
- `monitor-files.py` never follows links and rejects symlinks, hard links, non-regular files and other users' state. Non-blocking opens keep a planted FIFO from hanging startup or teardown.
- The log rotates in place, keeping the monitor's inode, with no predictable temporary file. Past 2,000 lines or 1 MiB it keeps the newest 1,000 lines, at most 512 KiB.
- Shutdown checks the process records apart from the log, so an unusable log never blocks teardown.

### Internal environment variables

`STACK_LIFECYCLE_PID`, `STACK_RUNTIME_TARGET`, `STACK_RUNTIME_PROJECT`, `STACK_MONITOR_LOGGED_PID`, `STACK_MONITOR_PID` and the `STACK_CHECKER_*` variables carry the lock holder, the inherited target, and monitor and checker hand-over state between the scripts. Do not set them yourself.

## Startup

```text
./start-stack.sh [--interactive] [--runtime …]
  ├─ take the lifecycle lock
  ├─ runtime: target · switch check · rootless Podman or Linux Docker
  │           · Docker Engine floor for loopback publishing · Compose
  ├─ preflight: .env 600 · secrets 700/600 · DOWNLOADS_PATH · sh -n sync-trackers.sh
  │             · qBittorrent config (installs the seed) · port and timeout values
  ├─ mode + countries (--interactive → picker) · catalog check once it exists
  ├─ rewrite .env if the selection changed · compose config --quiet
  ├─ CHECK_ONLY=1 → exit 0 here
  ├─ ./update-geoip.sh             (a failure is only a WARN)
  ├─ list the project; on a fresh start 127.0.0.1:8080 must be free
  ├─ save .runtime.json, then stop the previous monitor and its checker
  ══ transaction opens: the EXIT trap rolls back ═══════════════════
  ├─ stop a running qBittorrent, then validate its config again
  ├─ compose up -d, then wait_for_gluetun_health
  ├─ port-forwarding:  reconcile_forwarded_qbittorrent   (best effort)
  │  other modes:      configure_unforwarded_qbittorrent
  ├─ ./check-connection.sh, retried until the deadline
  │     exit 3 or 4 → abort · exit 5 in port-forwarding → reconcile, retry
  ══ commit ═════════════════════════════════════════════════════════
  ├─ PASS: stack started and passed the live connection check
  └─ unless MONITOR_DISABLE=1: nohup python3 ./lib/monitor-files.py … run --detach
     ├─ detaches into its own session (setsid), opens the log safely, then execs monitor-stack.sh
     └─ fresh live check + stable signature → readiness marker → PASS
```

### Transactional startup

- Preflight resolves the downloads directory and checks directory identities to reject aliases of protected locations. It also checks the deny-all control policy before creating anything in the qBittorrent profile.
- **Save first.** `.runtime.json` is saved before the old monitor stops or anything is created; if that fails, the old monitor keeps running and no container changes.
- **The trap owns the outcome.** After the transaction opens, a partial start or a failed or inconclusive check tears the project down; signals exit 129, 130 or 143 through the trap. After exit `4`, the rollback's `stop-stack.sh` completes the emergency stop.
- **qBittorrent is checked twice** because it writes its settings on shutdown, possibly after the preflight read the file.
- **Rollback.** `./stop-stack.sh --timeout 0` reuses startup's lock; exit `2` also counts as down. Otherwise startup tries `compose down --timeout 0 --remove-orphans`, and if that also fails prints `FAIL: automatic rollback was incomplete; run ./stop-stack.sh --timeout 0 now`.
- **One settling budget.** Everything after `compose up -d` shares `STARTUP_TIMEOUT_SECONDS`, though one blocking command can overrun it. Waiting for Gluetun's health first avoids repeated public-IP requests while the tunnel comes up.
- **qBittorrent's binding.** Outside port-forwarding mode the hook never fires, so startup posts the `tun0` binding and `QBT_UNFORWARDED_PORT`. In port-forwarding mode it applies a port the hook missed and prints `PASS: reconciled qBittorrent forwarded port (…) on tun0`.
- **Monitor handoff.** The monitor learns the VPN mode only after verification, so it never reacts to startup's intermediate states. `CHECK_ONLY=1` never touches a monitor.

### Leak shutdown

`check-connection.sh` has three final triggers, explained in [Leak tripwires](./verification.md#leak-tripwires).

- **Order.** IPv6 runs first, so a namespace with an IPv6 path out is judged on that path. The Mac comparison, `curl -4` on the Mac against `wget -4` through the tunnel, precedes the VM probe, so an unmeasurable VM never hides a leak the Mac proves. Without the Mac's address the VM comparison still runs; without a leak the result is `2`.
- **VM probe.** It catches a VM bridged onto your LAN, as in Colima's bridged mode, whose leak would pass the Mac comparison. A throwaway container on the engine's default network reuses the running Gluetun image by ID for its GNU `wget`, with `--rm --init --pull=never --cap-drop ALL`, `no-new-privileges`, a read-only root, user `65534:65534`, and no mounts or Compose labels (manual probe command in [The check could not finish](./troubleshooting.md#exit-2-unknown)). A non-canonical IPv4 answer, an engine that cannot start a container, or an echo service that rate-limits the three requests per check gives `2`, never a verdict.
- **IPv6.** The checker always reads every route in every table, since a more specific route needs no default. Routes overlapping global unicast `2000::/3` or well-known/local-use NAT64 prefixes (`64:ff9b::/96`, `64:ff9b:1::/48`) count, not link-local or ULA ones. An unreadable route, or a counted route when `IPV6_CHECK_URL` is empty, is `2`, since dropping it would look like a pass. With a counted route, `wget -6` asks `IPV6_CHECK_URL`: an IPv6 address back is a leak, and a failed probe or other body is `2`.
- **The stop.** `stack_stop_immediately` stops all three containers with a zero timeout, skipping qBittorrent's 30-minute grace period. Both engines leave the containers down. Before removal, the checker prints up to 20 lines of Gluetun's log (bounded to 5 seconds and 16 KiB) when the endpoint verifies. The checker then attempts `compose down --timeout 0 --remove-orphans`. If removal fails, it checks both project labels for running containers. Exit `3` confirms the stop. Exit `4` means the stop failed or could not be verified. See [A leak stopped the stack](./troubleshooting.md#exit-3-4-leak).

## Checker design notes

`check-connection.sh` re-executes itself in its own process group. It runs preparation, qBittorrent, IPv6 and IPv4 in separate worker process groups. Preparation includes stopped containers and compares namespaces with `readlink /proc/self/ns/net`. `SIGHUP`, `SIGINT` or `SIGTERM` kills the active phase and exits 129, 130 or 143. A failed preparation ends the check. Otherwise a confirmed leak (`3`, `4`) takes priority, followed by a failed Web UI or control authentication check (`1`), a qBittorrent failure (`1`) or not ready (`5`), then any check that could not run (`2`).

- **Web UI probe.** qBittorrent trusts loopback clients, so the Mac's `403` shows that the runtime gives host connections a non-loopback source; only a live run on each VM can show it.
- **HTTP clients.** Requests skip proxies and user configuration (`curl --disable`, `wget --no-config --no-proxy`), make one attempt, follow no redirects and require HTTPS, so nobody on the path can answer legs differently. In-container requests run under `timeout`, within a host deadline that caps output. An echo answer must be one address within 64 bytes, optionally whitespace-padded; HTML or an IPv6 address is `2`.
- **IPv4 pinning.** Every leg uses IPv4; otherwise a dual-stack Mac would report an IPv6 address that never equals the exit, and the comparison would always pass.
- **The parked exemption.** While parked, with interface exactly `lo` and listen port exactly the integer `0`, `random_port` is exempt, since qBittorrent derives it from `port == 0`. Other unsafe preferences still fail, as does `random_port=true` on `tun0`. If the interface or port is missing and the other allows parking, `random_port=true` is no failure; the missing field gives `2` unless another setting fails. Both checks share `QBT_SETTINGS`; see [qBittorrent settings the stack enforces](./configuration.md#qbittorrent-settings-the-stack-enforces).
- **Sockets and namespace containment.** `current_network_interface` is what qBittorrent was told, not what libtorrent bound: on the pinned image, deleting `tun0` and restarting qBittorrent leaves it at `tun0` with no socket. So the checker reads `ip -o addr show`, `/proc/net/tcp`, `/proc/net/tcp6`, `/proc/net/udp`, `/proc/net/udp6`, `/etc/resolv.conf`, `iptables -S` and `ip6tables -S` in one `exec`, since Gluetun has no `ss`. At least one TCP or UDP listener must be on the BitTorrent port, and every TCP and UDP socket on that port must bind to a `tun0` address in both families; the same snapshot verifies live DoT and firewall containment.
- If preferences are unavailable, the checker still inspects the namespace firewall and DNS configuration. An observed containment violation gives `1`. Otherwise the missing preferences give `2`. A peer socket bound outside the tunnel fails immediately even while DNS is starting.
- **Binding results.** A binding fault is not a leak, since the firewall still blocks egress on `eth0`. A listener elsewhere is `1`, never retried. A missing listener, missing `tun0` or stale `tun0` address is observed up to three times in total (initial check plus two retries), `LISTEN_RECHECK_SECONDS` apart, then gives `5`, `5` and `1`. An address on `tun0` and elsewhere, or an unreadable table, is `2`. A [parked](./README.md#glossary) binding is `5`.
- **Forwarded port.** In port-forwarding mode the listen port must equal Gluetun's `/tmp/gluetun/forwarded_port`. A missing or unapplied port only affects inbound reachability, so it is `5`.
- **Catalog lookup.** A miss never fails, since the catalog lists the addresses Gluetun connects to (which need not match the exit address) and may also lack newer servers. In Secure Core the match is the entry hop, so an out-of-country match is a `NOTE`, not a `WARN`. Catalog and GeoIP text is printed without control characters.

## Teardown

`stop-stack.sh` works in this order:

1. Take the lifecycle lock and run the runtime preflight on the saved target.
2. List the containers through Compose, or by labels if Compose cannot render the project. If neither works, exit before touching the monitor, so an engine hiccup cannot leave a stack unwatched.
3. Stop the monitor and its checker, unless the caller is that monitor.
4. Stop `trackers-sync`, `qbittorrent`, then `gluetun`, so qBittorrent's `stopped` announcements leave through the VPN.
5. Run `compose down --remove-orphans`, or force-remove the found containers and labelled leftovers if that fails.
6. Verify through Compose and the `com.docker.compose.project` and `io.podman.compose.project` labels that no container remains, the network is gone, and nothing answers on `127.0.0.1:8080`.

Along the way:

- Grace periods are read back from each container unless `--timeout` overrides them; a service that outlasts its period is killed and reported.
- Uncleanly exited services, including one the monitor stopped, get their last log lines printed before removal.
- A leftover network only warns, since it carries no traffic. A label sweep that cannot run or an inconclusive port probe fails; Podman frees the port a moment late, hence up to five five-second probes.
- Failures are recorded, not raised, so one cannot hide another or keep the rest running. The fixed project name keeps a missing or changed `.env` or Compose file from redirecting the label search.

Gluetun's port-forward down command runs after qBittorrent is gone, so it omits `--retry-connrefused` to fit Gluetun's 5-second shutdown budget; see [the comment in `compose.yaml`](../compose.yaml). Exit codes are in [`stop-stack.sh`](./commands.md#stop-stacksh).

## File map

The host scripts target macOS; the monitor, for example, probes split-default FIB routes with `route -n get`. The third column lists constants changeable only in code.

### Scripts

| File | Role | Constants in code |
| --- | --- | --- |
| `start-stack.sh` | Preflight, VPN selection, transactional startup, monitor handoff | startup poll intervals; binding-post `wget` timeout; 45-second handoff |
| `check-connection.sh` | Live check and leak shutdown | `expected_ports`; curl and wget timeouts |
| `stop-stack.sh` | Verified teardown, monitor first | stop order; probe target `127.0.0.1:8080`; 10-second grace if `StopTimeout` is unreadable; five port-release attempts |
| `monitor-stack.sh` | Event-driven watch | none; settings are environment variables |
| `update-geoip.sh` | Bounded DB-IP City Lite download | URL template; curl retry and timeouts; current-then-previous-month releases |
| `stack-compose.sh` | The Compose boundary, sourced by the lifecycle, checker and monitor scripts (not `update-geoip.sh`) and runnable by you | lock-free subcommand list |
| `lib/container-runtime.sh` | Sourced: pinned engine calls, saved target, preflight, switch checks, immediate stop, lifecycle lock entry | project name `gluetun-stack`, matching `name:` in `compose.yaml` |
| `lib/stack_helpers.py` | Every shared parser and rule table, as subcommands | `QBT_SETTINGS`; country-label grammar |
| `lib/vpn-mode.sh` | Sourced, not executable: each mode's three Gluetun switches | the mode table |
| `lib/monitor-lock.sh` | Sourced, not executable: monitor records, identity checks, `monitor_stop` | 10-second wait before `SIGKILL` |
| `lib/monitor-files.py` | Monitor guard, private-state checks, safe log opening, rotation | rotation thresholds |
| `lib/select-countries.py` | Curses country picker for `--interactive` | none |
| `lib/geoip-lookup.py` | Stdlib MMDB reader | decode budgets; 256 MiB limit |
| `qbittorrent/sync-trackers.sh` | `trackers-sync` entrypoint, mounted read-only; loops forever, so do not run it on the Mac | tracker URL grammar and 2,048-character limit; download and API timeouts |

### Other tracked files

- `compose.yaml`: shared services; see [Settings fixed in `compose.yaml`](./configuration.md#settings-fixed-in-composeyaml).
- `compose.podman.yaml`, `compose.docker.yaml`: the [runtime overlays](#runtime-overlays).
- `gluetun/control-server-auth.toml`: closes every control-server route.
- `gluetun/post-rules.txt`: inserts `iptables`/`ip6tables` `OUTPUT` `DROP` rules blocking non-tunnel, non-loopback UDP and TCP port `53`.
- `qbittorrent/defaults/qBittorrent.conf`: sanitized seed config for the first start.
- `contrib/launchd/`: optional launch agent; see [Start the monitor at login](./maintenance.md#monitor-at-login).
- `tests/`: offline regression suite; see [How the tests are organized](../CONTRIBUTING.md#how-the-tests-are-organized).
- `ruff.toml`, `.github/workflows/ci.yml`: Python lint settings, and lint plus tests on macOS for pushes to `main` and pull requests.
- `.github/dependabot.yml`: pull requests when a pinned image digest or CI action moves.
- `AGENTS.md`: contributor guidance and safety invariants.
- `.env.example`, `secrets/README.md`: templates for your settings and the key folder.

### Local state, ignored by Git

- `.env`: your settings and the managed block; `.env-*` exists briefly during a rewrite.
- `.runtime.json`: the saved runtime, written just before containers are created; `.runtime-*` is its temporary file during a write.
- `.monitor/`: both guards, the monitor's process records and `monitor.log`.
- `secrets/*` except `README.md`: the WireGuard private key.
- `qbittorrent/config/*`: the live qBittorrent profile, with password hash, cookies and torrent state.
- `state/*`: Gluetun's server catalog (`state/servers.json`) and runtime state.
- `geoip/*`: the DB-IP City Lite database.
- `.devcontainer/`: machine-specific editor configuration.
- `__pycache__/`, `.DS_Store`: Python bytecode and Finder metadata.
