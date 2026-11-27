# Architecture

## The shape of it

Gluetun owns a network namespace and runs the WireGuard tunnel inside it.
qBittorrent and the tracker synchronizer join that namespace rather than getting
their own, so neither has an independent network path. Gluetun's firewall is the
kill switch: if the tunnel is down, there is nowhere for their traffic to go.

```
  Mac (host)
   │
   │  127.0.0.1:8080  ← the only published port
   ▼
┌──────────────────────────────────────────────────┐
│ network namespace, owned by  gluetun             │
│                                                  │
│   gluetun ──── WireGuard tun0 ────► Proton VPN   │
│     ├── control server  127.0.0.1:8000 (closed)  │
│     │                                            │
│   qbittorrent      ── network_mode: service:gluetun
│     └── Web UI     127.0.0.1:8080                │
│                                                  │
│   trackers-sync    ── network_mode: service:gluetun
│                                                  │
└──────────────────────────────────────────────────┘
```

Proton's forwarded torrent port exists on the VPN side and is not published on
the Mac.

## Services

| Service | Image | Network | Capabilities | Filesystem | Waits for |
| --- | --- | --- | --- | --- | --- |
| `gluetun` | `qmcgaw/gluetun` (pinned) | owns the namespace | `cap_drop: ALL` plus `NET_ADMIN`, `NET_BIND_SERVICE`, `CHOWN`, `DAC_OVERRIDE`; `no-new-privileges` | `./state` mounted at `/gluetun`; `./gluetun` read-only at `/gluetun-control` | — |
| `qbittorrent` | `qbittorrent-nox` (pinned) | `service:gluetun` | `cap_drop: ALL` plus `CHOWN`, `SETUID`, `SETGID`, `KILL`, `no-new-privileges` | read-only root, tmpfs `/tmp`, umask `077` | `gluetun` healthy |
| `trackers-sync` | same pinned Gluetun image | `service:gluetun` | `cap_drop: ALL`, `no-new-privileges`, UID/GID `65534` | read-only root, 1 MiB tmpfs `/tmp` | `gluetun` healthy + `qbittorrent` started |

qBittorrent's container *starts* as UID 0 to initialize its bind-mounted
profile. Under rootless Podman that maps through the VM user namespace; under
standard Docker it may be root inside the VM. Neither is a claim that the
daemon has host root access, and the two privilege models are not equivalent. The
image's entrypoint chowns `/config` to `qbtUser`, then re-executes qBittorrent
as that user through `doas`, so the process parsing peer traffic is
unprivileged — only the entrypoint and tini stay UID 0.

That hand-off is the only reason qBittorrent retains capabilities after `cap_drop: ALL`.
qBittorrent needs none of them once it is running — its listen port is above
1024 and it owns the files it writes:

| Capability | Used by | If dropped |
| --- | --- | --- |
| `SETUID`, `SETGID` | the `doas` switch to `qbtUser` | the container crash-loops on `doas: setresgid: Operation not permitted`, which `start-stack.sh` can only observe as a live check that never passes |
| `KILL` | tini forwarding SIGTERM across the UID boundary | a stop waits out the 30-minute `stop_grace_period` and is killed with resume data unsaved |
| `CHOWN` | `chown -R qbtUser /config` before the switch | the chown fails per file. On the macOS bind mount `qbtUser` reads and writes the profile anyway, so this is the one loss that is not visibly fatal; it is kept because access to the profile should not depend on that |

Gluetun's healthcheck (`/gluetun-entrypoint healthcheck`, 5s interval, 60s start
period) is what the dependents' `service_healthy` conditions wait on — the image
defines no `HEALTHCHECK` of its own. Compose aborts the whole `up` once a
dependency reports unhealthy, so the start period has to cover a slow first
Proton handshake rather than a typical one.

## Security model

- Podman must use a rootless local machine connection (default:
  `podman-machine-default`). Docker must target Linux Docker Engine 28.0.0+ in a
  local Colima or Docker Desktop VM, never a remote endpoint. Docker may be
  rootful inside the VM. Linux hosts are out of scope.
- Gluetun drops all default capabilities and adds back `NET_ADMIN`,
  `NET_BIND_SERVICE`, `CHOWN`, and `DAC_OVERRIDE`, with `/dev/net/tun`.
- All services use `no-new-privileges`.
- The tracker synchronizer drops every capability; qBittorrent keeps only the
  four its image needs to hand off to an unprivileged user (`CHOWN`, `SETUID`,
  `SETGID`, `KILL`) and none that the daemon itself uses.
- qBittorrent has a read-only root filesystem, a temporary `/tmp`, a restrictive
  `077` process umask, and a 30-minute graceful-stop window.
- Gluetun's control server is bound to `127.0.0.1:8000` inside the namespace,
  away from the engine bridge, and closed even there. Out of the box, v3.41.3
  serves `GET /v1/publicip/ip`, `GET /v1/vpn/status`, and `PUT /v1/vpn/status`
  (stop the VPN) without credentials to anything in the namespace. The
  read-only `gluetun/control-server-auth.toml` defines one role covering no
  route, which replaces that public default, so every route answers `401`.
  Nothing in the stack uses the control server.
- The tracker synchronizer runs as an unprivileged user with no capabilities and
  a read-only root filesystem. It shares Gluetun's complete network namespace,
  including VPN egress and access to every namespace-local listener, but has no
  independent network path.
- Runtime overlays bound logs: Podman uses `k8s-file` with `max-size: 10mb`;
  Docker uses `local` with `max-size: 10m` and `max-file: 3`.
- Restart policy differs by runtime. `compose.yaml` sets
  `restart: unless-stopped`, which Podman keeps. The Docker overlay sets
  `restart: "no"` on all three services. Docker's daemon restores `unless-stopped` containers
  whenever it starts (`colima start`, Docker Desktop launching at login) if the
  VM went down with the stack running, and that restore skips Compose's
  `service_healthy` ordering, `start-stack.sh` verification, and the monitor.
  With `"no"`, a Docker stack only comes up through `./start-stack.sh`; a
  container that exits stays down, and the monitor tears the rest down after its
  grace window. Gluetun's internal VPN reconnects are unaffected.
- Docker sets Gluetun's container DNS upstream explicitly to `1.1.1.1`.
  Otherwise Docker can forward queries to its embedded `127.0.0.11` resolver
  from the daemon's namespace, bypassing Gluetun's firewall. The explicit
  upstream keeps forwarding inside the VPN namespace. The checker rejects
  any other Docker DNS configuration before checking health. Ordinary DNS
  uses Gluetun's DNS-over-TLS service; direct queries to `127.0.0.11` use
  plaintext DNS through the tunnel. See [DNS privacy](./maintenance.md#dns-privacy).
- Images are pinned to release tags and multi-architecture digests.
- The WireGuard key is mounted as a Compose secret rather than placed in
  container environment metadata.
- Continuous verification is a host-side process (`monitor-stack.sh`), never a
  fourth container — a container would either join the namespace (unauthenticated
  access to the Web API and the control server) or need a published port to be
  reachable, both worse than the problem it solves. The monitor adds *detection*
  on top of the kill switch; containment was never monitoring-dependent.

The monitor's `.monitor/` directory is host-only, mode `700`, with mode `600`
files. `monitor-files.py` rejects symlinks, hard-linked files, non-regular files,
and state owned by another user before opening its log. Rotation preserves the
open log inode and uses no predictable temporary pathname. None of that state
is placed in Gluetun's writable `./state` mount. Old `state/monitor` files are
not trusted or migrated; see [Maintenance](./maintenance.md#monitor-state-upgrade).

The permanent `.monitor/lifecycle.guard` holds a `flock` across startup,
ordered stop, and operator Compose mutations. Rollback reuses startup's lock.
The launched monitor closes any inherited lifecycle lock descriptor and keeps
its separate monitor lock. Emergency leak shutdown remains immediate rather
than waiting behind an ordinary lifecycle operation, and so does the monitor's
teardown. `stop-stack.sh` refuses while any lifecycle operation or mutating
`./stack-compose.sh` command (restart, pull, up, an interactive exec) holds the
guard, so on every teardown verdict (a failed check, a leak whose emergency stop
was incomplete, or a not-ready or degraded stack outliving its grace window)
`monitor-stack.sh` first stops the project's containers with a zero stop
timeout, outside the guard. It then runs `./stop-stack.sh --timeout 0` for the
ordered, verified removal. If teardown fails, the monitor retains that verdict
and retries shutdown until it can verify removal.
Do not unlink either guard file to bypass serialization.

Both immediate stops (the checker's leak path and the monitor's) use
`stack_stop_immediately` in `lib/container-runtime.sh`. It tries the normal
verified stop and, if that fails, retries the stop pinned to the saved
context/connection name without re-checking the endpoint. The container IDs
came from the verified engine moments earlier, so a failed context or
connection metadata lookup at that instant cannot leave a bad stack running.

The launcher holds a POSIX process lock on the permanent `.monitor/monitor.guard`
file across exec into the shell. Children do not inherit lock ownership; the OS
releases it when the monitor exits. This serializes even partially initialized
PID records. Do not delete the guard file while monitoring is active. Shutdown
validates process records separately from logs, so an unusable log does not
prevent container teardown.

Gluetun's explicit capability set retains `NET_ADMIN` for WireGuard and its
firewall, `NET_BIND_SERVICE` for DNS port 53, and `CHOWN`/`DAC_OVERRIDE` for its
status files. The pinned image changes those files to PUID/PGID ownership and
then rewrites them as root. `NET_RAW` is dropped; Gluetun supports falling back
to DNS health checks when ICMP sockets are unavailable. Runtime validation of
this set is part of the upgrade procedure.

`label=disable` disables SELinux separation for the entire affected container.
It is retained because the SELinux-enabled Podman VM previously denied the TUN
device and macOS bind mounts. Rootless execution is therefore mandatory for Podman. The workaround is
confined to `compose.podman.yaml`; Docker never receives `label=disable`. Retest
this workaround one service at a time after Podman upgrades; do not remove it
from all services without successful connection, write, synchronization, and
kill-switch tests.

## Why `stack-compose.sh` exists

Every lifecycle command goes through one wrapper that pins `--project-name`, the
absolute base and runtime-overlay `--file` arguments, and an explicit
`--env-file`, and clears six `COMPOSE_*` variables from the environment first. Without it, an inherited or dotenv
`COMPOSE_FILE` or `COMPOSE_PROJECT_NAME` could point a `down` — or a
verification — at a different project entirely. A stop that silently inspects
the wrong project would report a still-running stack as stopped.

The shared `lib/container-runtime.sh` pins each engine command to the selected
connection/context and endpoint. Ignored `.runtime.json` stores that durable
selection independently of `.env`, is written just before real creation, and
survives stop. Check-only validates a candidate without saving it. With no
record, existing Podman behavior is the default. A target switch requires the
previous target to pass its runtime preflight, including rootless Podman, and
have no project containers even stopped. No monitor or checker may still be
active. A lost record or context must be restored to the
intended target explicitly, not discarded to bypass that check. For a lost
record, `stop-stack.sh` accepts `--runtime docker --context NAME` or
`--runtime podman [--connection NAME]` to stop the stack on that target: it is
never saved, and when a record exists the explicit target must match it or the
stop fails. Docker prefers
the Compose plugin and falls back to modern standalone Compose; either must
be 2.20 or newer. Podman also requires a Docker Compose provider 2.20 or newer
for JSON configuration and container listings. Starting and checking Docker
also requires Engine 28.0.0 or newer for host-loopback isolation on bridged
VMs. Teardown can still reach an older Docker Engine.

For Podman Compose, the saved SSH endpoint's port identifies the local machine.
Its `Rootful` setting must be `false`: the forwarded API socket can otherwise
serve a rootful engine even when the named SSH connection reports rootless.
The wrapper verifies this before Compose calls. Direct label-based
teardown still uses the pinned rootless connection if API forwarding is
rootful, so this Compose refusal does not block emergency cleanup.

## Startup

```
./start-stack.sh [--interactive] [--runtime docker --context NAME | --runtime podman [--connection NAME]]
  ├─ source lib/container-runtime.sh, lib/vpn-mode.sh, stack-compose.sh, lib/monitor-lock.sh
  ├─ preflight: pinned local runtime (Podman rootless) · .env 600 · secrets 700/600 · DOWNLOADS_PATH
  │             · sh -n sync-trackers.sh · qBittorrent settings · port/timeout
  ├─ resolve mode + countries  (--interactive → lib/select-countries.py)
  ├─ countries offered in the mode?  (Gluetun's catalog, once it exists)
  ├─ rewrite .env               (only if the selection changed)
  ├─ compose config --quiet
  ├─ CHECK_ONLY=1 → exit 0 here
  ├─ ./update-geoip.sh          (non-fatal; a failure is only a WARN)
  ├─ fresh start: 127.0.0.1:8080 must be free
  ├─ persist runtime selection
  ├─ stop any previous monitor and its checker (before container changes)
  │
  ══ transaction opens ═════════════════════════════════════════════
  ├─ compose up -d
  ├─ wait_for_gluetun_health
  ├─ configure_unforwarded_qbittorrent   (only when mode ≠ port-forwarding)
  ├─ ./check-connection.sh               (retry until the deadline)
  ══ commit ════════════════════════════════════════════════════════
  ├─ PASS: stack started and passed the live connection check
  └─ nohup python3 ./lib/monitor-files.py … run  (unless MONITOR_DISABLE=1)
     ├─ safely open log, then exec monitor-stack.sh
     └─ fresh live check + stable signature, then a readiness marker before PASS
```

### Transactional startup

Before stopping the previous monitor or running `up -d`, the script saves the
runtime selection for a real start. A failed save leaves the existing monitor
and its checker running and makes no container changes.
Other pre-creation side effects are: the GeoIP
refresh, the qBittorrent seed installation, re-applying mode `600` to the live
qBittorrent configuration, and the `.env` rewrite when the selection changed.
Once container creation begins, an `EXIT` trap owns the
outcome: any partial start, failed check, or inconclusive check tears the
project back down. The script promises a *verified* stack, not a running one.

Rollback runs `./stop-stack.sh --timeout 0` and accepts exit `0` or `2` — `2`
means everything is down but something exited uncleanly, which is still down. On
any other status it falls back to `compose down --timeout 0 --remove-orphans`,
and if that also fails it tells you to run `./stop-stack.sh --timeout 0`
yourself.

Every live startup replaces the previous monitor after confirming the project
can be listed. The new monitor receives the selected VPN mode after verification;
it cannot retain a previous mode or react to startup's intermediate states.
`CHECK_ONLY=1` does not stop or replace monitoring.

The settling phase after `compose up -d` shares one budget,
`STARTUP_TIMEOUT_SECONDS` (default 180). Compose startup and GeoIP refresh
precede that budget; the monitor handoff follows it and can wait another
45 seconds. Monitor setup failure warns without rolling back the committed
start. Individual blocking commands can also run past the settling deadline.
Waiting on the container's health status before running the check keeps
the script from repeatedly issuing the check's public-IP requests while the
tunnel is still coming up.

`check-connection.sh` exits `1`, `2`, and `5` are retried until the deadline
and then reported separately. Exit `3` aborts immediately because the checker stopped
everything; exit `4` also aborts immediately, but the still-active transaction
runs `stop-stack.sh --timeout 0` because its emergency shutdown was incomplete.

### Leak shutdown

Three triggers, all in `check-connection.sh`, all final:

- **The VPN exit address equals the Mac's public address.** Traffic is leaving
  through the host connection rather than the tunnel.
- **The VPN exit address equals the container VM's own public address.** The
  Mac's address is only a valid baseline while the VM's traffic leaves through
  the Mac's own routing. A VM attached directly to the LAN (Colima's bridged
  network address mode) bypasses a host VPN, so a leak out of the VM would
  differ from the Mac's address and pass the first comparison.
- **Something answered over IPv6 from inside the namespace.** Proton's WireGuard
  tunnel carries no IPv6, so an IPv6 address that comes back was reached outside
  it.

The checker first inspects the namespace's IPv6 routes — all of them, not just
the default entry, since a per-prefix route reaches the global internet with no
default present. Only a route overlapping global unicast space (`2000::/3`)
counts; the link-local route a plain container carries is not a path out.
No such route is the normal passing state. If one exists, the checker runs the
IPv6-only probe and preserves its status: an IPv6 answer is a leak verdict,
while a failed probe or a non-IPv6 body is inconclusive and reports exit `2`.

The VM-side address is measured after the Mac comparison, so a failure to
measure it never hides a leak the Mac comparison proves. A throwaway container
on the selected engine's default network fetches `IP_CHECK_URL` over IPv4. It
uses the running Gluetun image (by image ID, never pulled) with `timeout`
wrapping `wget`, `--rm`, all capabilities dropped, `no-new-privileges`, a read-only
root, and user `65534:65534`; it has no mounts or Compose labels. The request
deliberately leaves outside the tunnel, like the Mac's own request. If the VM
address cannot be measured or is not a canonical IPv4 literal, the result is an
unmade check (exit `2`), not a verdict.

None of these triggers fires on a qBittorrent binding fault. If the listen port is
observed bound outside `tun0`, the firewall still blocks `eth0` egress, so that
is a failed check (exit `1`), not a leak. A binding that is merely *absent* —
qBittorrent parked on `lo` during a reconnect, no listener yet, `tun0` being
recreated — is not even that: it carries no traffic, so it reports not ready
(exit `5`), which the monitor gives a grace window.

```
LEAK: the VPN exit address equals the Mac's public address (203.0.113.7)
Stopping every service in this Compose project...
STOPPED: qBittorrent, the tracker synchronizer, and Gluetun
```

The VM-side trigger prints `LEAK: the VPN exit address equals the container VM's
own public address (…)` instead.

It runs the selected engine's immediate stop against all three containers
(`stack_stop_immediately`, described under
[Security model](#security-model)), then `compose down`. A zero-second stop timeout
deliberately bypasses qBittorrent's 30-minute graceful window — and stopping the
containers explicitly is also what keeps Podman's `restart: unless-stopped`
policy from bringing the leak straight back. Exit `3` if everything stopped, `4`
if something did not.

Corollary: if the Mac itself is on the same VPN as the stack, both addresses
legitimately match and the stack will be stopped. That is the intended
fail-closed direction, and the container VM's address follows the same rule.

Alongside the triggers, the checker makes one *positive* statement about the
exit address: it looks the address up in Gluetun's own Proton catalog and names
the server. That is reported and never asserted. A miss is not evidence of a
leak — the catalog records the addresses Gluetun connects *to*, which need not
be the address it exits from, and a server added since Gluetun last wrote the
catalog is absent from it. Both are ordinary, so neither may fail the check.

## Teardown

Services stop in reverse dependency order — `trackers-sync`, then `qbittorrent`,
then `gluetun`. Both dependents live in Gluetun's namespace, so both have to be
gone before the tunnel is: stopping qBittorrent while the tunnel is still up is
what lets its `stopped` tracker announcements leave through the VPN instead of
failing on an interface that no longer exists.

After Compose has first proved that it can enumerate the project's containers,
the stack monitor and any live checker it owns go down *before* the first
container. This ordering avoids both an unwatched stack when the engine is
unreadable and a checker observing the half-torn-down state. The lock records
pid plus kernel start time, and the active checker has the same identity check,
so a recycled pid cannot signal an unrelated process. `stop-stack.sh` does not
report success after escalation unless both processes are gone.

Its log is *not* removed with the lock. The monitor's own teardown path runs
this script, so `.monitor/monitor.log` is where the reason for that
teardown was just written — and where this teardown's own output is still being
written as it runs. That path also passes `STACK_MONITOR_PID`, which is what
keeps this script from killing the process blocked on it: the monitor stops
itself once the call returns, and the line it logs when a teardown *fails* stays
reachable. The monitor stops the project's containers immediately before it
calls this script, so a call refused while an operator's Compose command holds
the lifecycle guard leaves the stack stopped and the monitor retrying the
verified teardown.

Each service gets the graceful window `compose.yaml` declares for it, read back
from the container so the window stays defined in one place. A service that
ignores `SIGTERM` for its whole window is killed and *reported* rather than
passed over — a killed qBittorrent may not have written its session state.

After `down --remove-orphans`, three post-conditions are verified:

- no container from this Compose project remains, running or stopped (checked
  both through Compose and by sweeping the `com.docker.compose.project` and
  `io.podman.compose.project` labels);
- the project network is gone (a warning only, not a failure);
- nothing answers on `127.0.0.1:8080`.

Failed label sweeps and inconclusive port probes fail verification. Each HTTP
attempt has a five-second total timeout, including response transfer. An observed
leftover network remains a warning, distinct from a sweep that could not run.

Failures are recorded rather than raised immediately, so one leftover cannot
hide another — and a service whose stop fails does not keep the remaining
services running.

Compose normally maps services to containers. When it cannot render the project,
teardown searches the saved engine using the same fixed project identifier as
the Compose wrapper. A missing or changed Compose file or `.env` cannot change
that search. An explicit stop timeout also applies to Compose removal.

## File map

| File | Role |
| --- | --- |
| `compose.yaml` | Shared services, images, capabilities, mounts, healthcheck. |
| `compose.podman.yaml` / `compose.docker.yaml` | Explicit runtime overlays for logging, Podman-only SELinux settings, and Docker's DNS containment and `restart: "no"`. |
| `lib/container-runtime.sh` | Pinned engine operations, durable selection, the emergency `stack_stop_immediately`, and lifecycle serialization. |
| `.runtime.json` | Saved engine, connection/context name, and endpoint; host-only, git-ignored. |
| `stack-compose.sh` | Compose boundary — sourced by every script, executable directly. |
| `lib/stack_helpers.py` | Every parser and rule table the shell scripts share, as subcommands; the single source of the country grammar and the qBittorrent settings table. |
| `lib/vpn-mode.sh` | Sourced mode ↔ switches table. Not executable. |
| `lib/monitor-lock.sh` | Shared monitor process identification and shutdown, used by startup and teardown. Not executable. |
| `lib/monitor-files.py` | Host-only process lock, state validation, safe log opening, and bounded rotation. |
| `start-stack.sh` | Preflight, selection, transactional startup. |
| `check-connection.sh` | Live verification and leak shutdown. |
| `stop-stack.sh` | Ordered, verified teardown; stops the stack monitor first. |
| `monitor-stack.sh` | Event-driven watch over a verified stack — spawned by `start-stack.sh`, stopped by `stop-stack.sh`. On a teardown verdict it stops the containers immediately, then calls `stop-stack.sh`. |
| `update-geoip.sh` | Bounded DB-IP City Lite download and install. |
| `lib/select-countries.py` | Curses country picker (`--interactive` only). |
| `lib/geoip-lookup.py` | Stdlib MMDB reader; no third-party geolocation call. |
| `gluetun/control-server-auth.toml` | Read-only control-server auth: every route closed. |
| `contrib/launchd/` | Optional launch agent that starts the monitor at login. |
| `qbittorrent/sync-trackers.sh` | `trackers-sync` entrypoint, bind-mounted read-only. |
| `qbittorrent/defaults/qBittorrent.conf` | Tracked sanitized seed configuration. |
| `tests/` | Offline regression suite; shared fakes in `tests/support.py`, one file per subject. |
| `ruff.toml` | Lint selection for the Python helpers and tests. |
| `AGENTS.md` | Contributor guidance and safety invariants. |
| `.github/workflows/ci.yml` | Lint and regression suite on macOS for every push and pull request. |
| `.github/dependabot.yml` | Opens pull requests when a pinned image digest or CI action moves. |
| `state/` | Gluetun's downloaded server catalogs (git-ignored). |
| `.monitor/` | Private host monitor lock and log, never mounted into Gluetun (git-ignored). |
| `geoip/` | Local GeoIP database (git-ignored). |
| `secrets/` | WireGuard private key (git-ignored). |
