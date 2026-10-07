# Verification

Five layers, cheapest first. The first two need no VPN and start no containers;
preflight may update local configuration, and tests create temporary fixtures.

| Layer | Command | Needs |
| --- | --- | --- |
| [Static preflight](#1-static-preflight-no-containers) | `CHECK_ONLY=1 ./start-stack.sh` | A reachable Podman connection |
| [Offline test suite](#2-offline-test-suite) | `python3 -m unittest discover -s tests` | Python 3.11+, local process inspection, and an ephemeral loopback listener; container operations are faked |
| [Live check](#3-live-check) | `./check-connection.sh` | A running stack |
| [Manual spot checks](#4-manual-spot-checks) | see below | A running stack |
| [Continuous watch](#5-continuous-watch) | automatic — spawned by `start-stack.sh` | A verified stack |

## 1. Static preflight (no containers)

```sh
CHECK_ONLY=1 ./start-stack.sh
```

Runs every validation `start-stack.sh` performs *before* the transaction opens,
then exits `0` without creating a container:

- `podman` and `python3` are on `PATH`;
- the active Podman connection is rootless;
- `.env` exists and is mode `600`;
- `secrets/` is mode `700` and `secrets/wireguard_private_key` is non-empty and mode `600`;
- `DOWNLOADS_PATH` is absolute, exists, and is writable;
- `qbittorrent/sync-trackers.sh` passes `sh -n`;
- the [enforced qBittorrent settings](./configuration.md#6-qbittorrent-configuration) are present in its configuration file;
- `QBT_UNFORWARDED_PORT` and `STARTUP_TIMEOUT_SECONDS` are valid;
- the selected countries offer at least one server in the selected mode, once
  Gluetun has written its catalog (skipped with a `NOTE` before that);
- the rendered Compose file is valid (`config --quiet`).

It ends with:

```
PASS: static preflight completed without starting containers
```

"Static" means no containers are created — it still needs a reachable Podman
connection, because the rootless check and the Compose render both talk to the
engine. If the Podman machine is stopped it fails with `FAIL: could not inspect
the active Podman connection`.

It is not entirely side-effect free: on a fresh installation it installs the
qBittorrent seed configuration, and it re-applies mode `600` to the live
configuration. It can also rewrite `.env` when the mode or interactive country
selection changes. It does not refresh GeoIP, check port 8080, or start the
monitor.

## 2. Offline test suite

```sh
python3 -m unittest discover -s tests
```

Run from the project root; CI runs the same command on macOS with Python 3.11
and 3.13. The suite fakes `podman`, `curl`, `wget`, `timeout`, `date`, and
`route` on `PATH` and builds its own dotenv and catalog fixtures, so it needs
no Podman machine, external network, or tunnel. It takes about four minutes,
mostly real monitor ticks.

| File | Covers |
| --- | --- |
| `tests/test_checker.py` | `check-connection.sh`: leak verdicts and emergency shutdown, IPv6 route handling, the IPv4 comparison, observed socket binding, not-ready states, port-forwarding mode, qBittorrent's runtime safety settings, HTTPS-only and bounded probes. |
| `tests/test_monitor.py` | `monitor-stack.sh`: event triggers, pending re-checks, verdict and not-ready handling, degraded grace, unreadable engines, locking, signals, private state, log bounds. |
| `tests/test_lifecycle.py` | `start-stack.sh` and `stop-stack.sh`: rollback, monitor handoff, `.env` recording, country preflight, ordered and resilient teardown, label fallback. |
| `tests/test_compose.py` | Static properties of `compose.yaml`: capability sets, hook retries, the closed control server, the default countries, and the Compose wrapper. |
| `tests/test_helpers.py` | `lib/`: the mode table, country grammar, dotenv reader, managed `.env` block, qBittorrent settings table, and the namespace parsers. |
| `tests/test_geoip.py` | The stdlib MMDB reader and its decoding budgets, and the bounded DB-IP download. |
| `tests/test_trackers.py` | The tracker synchronizer's validation boundary. |

Each test's comment says which regression or property it pins; read those
rather than a summary that can drift. Shared fakes and project builders live in
`tests/support.py`.

The monitor lifecycle tests use real local processes and `ps` to verify
process identity and shutdown ordering. A sandbox that denies `ps` or signalling
child processes produces failures despite the network commands being faked.

`-t .` does not work here — `tests/` has no `__init__.py`, so
`unittest discover -s tests -t .` fails with `Start directory is not
importable`.

## 3. Live check

```sh
./check-connection.sh
```

Checks and informational lookups, in the order they run:

1. `IP_CHECK_URL` and `IPV6_CHECK_URL` are `https://` URLs.
2. Effective Podman execution is rootless.
3. All three containers exist.
4. The Gluetun switch triple maps to a known mode (and matches `VPN_MODE` if set).
5. All three containers report running, and Gluetun reports healthy.
6. The published-port set is exactly `8080/tcp -> 127.0.0.1:8080`.
7. An unauthenticated request from the Mac to the Web UI answers `403`.
8. The namespace has no IPv6 route reaching global unicast space; if it has one,
   an IPv6-only probe must produce an IPv6 address or the result is inconclusive.
9. The in-namespace public IP differs from the Mac's public IP, both fetched
   over IPv4 and both parsed as IPv4 literals.
10. The exit address is identified against Gluetun's Proton catalog — *reported*, never asserted.
11. qBittorrent's running safety settings match the [enforced table](./configuration.md#6-qbittorrent-configuration):
    anonymous mode on, LSD off, encryption required, UPnP/NAT-PMP and WebUI
    UPnP off, random port off, CSRF/clickjacking/host-header protection on,
    no subnet whitelist, and no "run external program" on add or completion.
12. qBittorrent's `current_network_interface` is `tun0` and its listen port is a positive integer.
13. That listen port is *observed* bound on tun0's address inside the namespace — not `0.0.0.0`, not the bridge address.
14. In port-forwarding mode, the listen port equals Proton's forwarded port.

The tracker list is reported, not asserted: an empty list prints a `WARN`.

Every request made inside the namespace uses Gluetun's GNU `wget` with `-t 1`
(its default is twenty tries) and `--max-redirect=0`; every request is bounded
by a timeout.

Assertion 9 is an equality test, so it only means something while both sides are
the same address family. Both legs are pinned: `curl -4` on the Mac, `wget -4`
in the namespace. Both answers must still parse as IPv4 literals, so an echo
service that answers with HTML or an IPv6 address reports exit `2` instead of a
comparison that can never match. Both legs require HTTPS: over plain HTTP,
anyone on the path could answer each leg with a different address and hide a
real leak behind a passing comparison.

Assertion 8 inspects the routes separately from the external probe. It reads
*every* IPv6 route rather than `show default`, and treats any route whose prefix
overlaps global unicast space (`2000::/3`) as a possible path out — a
per-prefix route carries traffic off the machine with no default entry present,
and `show default` prints nothing for it. A route line the parser cannot read
reports exit `2`: dropping it would produce the same empty result as having no
route at all. Link-local and ULA routes are not a path out; a plain Podman
container already carries `fe80::/64` on `eth0`. When such a route does exist,
Proton's WireGuard tunnel cannot be carrying it, so an IPv6 address returned by
the IPv6-only service (fetched with `wget -6`) is a [leak
verdict](./architecture.md#leak-shutdown). A failed probe or a body that is not
an IPv6 address reports exit `2`. Set `IPV6_CHECK_URL=` to skip the assertion.
It runs before assertion 9, so a namespace with an IPv6 path out is judged on
that path.

Assertion 11 reads the running preferences, not the file. A setting changed in
the Web UI applies immediately; the file check at startup would only see it on
the next start. "Run external program" matters most: it turns Web API access
into code execution in the qBittorrent container. A preference missing from the
API response reports exit `2` rather than counting as safe.

Assertion 13 exists because assertion 12 cannot do its job alone.
`current_network_interface` is what qBittorrent was *told* to bind, not what
libtorrent actually bound, and the two come apart exactly when it matters: when
the named interface is missing as the session starts — `tun0` recreated by a
reconnect, or a restart racing Gluetun. Deleting `tun0` and restarting
qBittorrent on the pinned image leaves the preference reading `tun0` with
`listen_port` intact and **no listening socket at all**; libtorrent builds that
fall back to binding every interface produce the same intact preference over an
`0.0.0.0` socket. So the checker reads `/proc/net/tcp` and `/proc/net/tcp6` in
the namespace — Gluetun ships `ip` but no `ss` — and requires at least one
listener on that port with every listener on an address `tun0` holds (both
families: libtorrent binds the link-local IPv6 too). A failed table read reports
exit `2`; an absent `tcp6` table (IPv6 compiled out) is not a failure. The
listen socket is a proxy: it is what peers connect *to*; outgoing sockets cannot
be pinned this cheaply.

Assertion 10 is the only positive statement in the list — "the traffic leaves
through Proton", where assertion 9 can only say "it does not leave through the
Mac". It never fails the check: the catalog records the addresses Gluetun
connects *to*, which need not be the exit address, and a newer server is simply
absent. When the server *is* identified, its country is compared against
`SERVER_COUNTRIES` and a mismatch is warned about — except in Secure Core, where
the matched server is the entry hop. Catalog and GeoIP text is stripped of
control characters before it is printed.

Assertion 7 guards the one thing the stack cannot enforce itself. qBittorrent
grants unauthenticated admin access to any client whose source address is
loopback — which is what Gluetun's port-forward hook and the tracker
synchronizer rely on. Podman gives host connections a bridge address instead,
so the Mac still needs the password. If a Podman change ever preserved the host
loopback address, every local process would silently gain admin API access.

The report at the end:

```
VPN exit IP:       203.0.113.7
Proton server:     CH#12 (Switzerland)   # only when the catalog lists the address
Approx. location:  Zurich, Switzerland [47.37, 8.55] (DB-IP Lite)
Host public IP:    198.51.100.4          # only with SHOW_IPS=1
```

GeoIP is an estimate — VPN endpoints are commonly registered to a provider or a
nearby network location. When the database is missing or has no entry, the
location line says so instead of failing the check.

### Exit codes

The table lives in [Commands](./commands.md#check-connectionsh). What matters
here is why there are six of them rather than two.

- **`1` — failed check.** An assertion read the stack and the stack answered
  wrong: an extra published port, a socket bound off `tun0`, a weakened
  qBittorrent setting, a wrong interface other than `lo`. Under the monitor this
  tears the stack down.
- **`2` — unmade check.** The check could not be run, so there is no verdict: an
  unreachable or non-HTTPS echo service, an answer that is not an IPv4 literal,
  a failed Podman call, unreadable routes, sockets, or preferences. A Mac with
  no network path to the IP service says nothing about where the container's
  traffic goes, so this never stops the stack.
- **`3` / `4` — leak.** The [leak shutdown](./architecture.md#leak-shutdown)
  ran; `4` means it could not stop every container.
- **`5` — not ready.** The stack is fail-closed or between two states:
  qBittorrent parked on `lo` by the port-forward down command during a
  reconnect, a forwarded port not yet assigned or applied, `tun0` missing,
  nothing listening yet, a container restarting, Gluetun not yet healthy. None
  of that carries traffic anywhere it should not go. Startup retries it; the
  monitor gives it the same grace window as a degraded container and tears
  down only if it persists.

`start-stack.sh` retries `1`, `2`, and `5` until its deadline and then reports
which one it ended on. It aborts immediately on `3` or `4`.

Only a positive match triggers the leak shutdown. If the Mac itself is on the
same VPN as the stack, the two addresses legitimately match and the stack will
be stopped — the intended fail-closed direction; disconnect the Mac's VPN
first.

This is not a substitute for a dedicated DNS leak test.

## 4. Manual spot checks

```sh
# The only published port, and nothing else
./stack-compose.sh ps

# Unauthenticated Web UI access must be refused from the host
curl -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/api/v2/app/version   # 403

# Proton's forwarded port (port-forwarding mode only)
./stack-compose.sh exec gluetun cat /tmp/gluetun/forwarded_port

# Gluetun's control server must refuse everything, even inside the namespace
./stack-compose.sh exec gluetun wget -t 1 -qSO- http://127.0.0.1:8000/v1/publicip/ip   # 401

# Gluetun health and connection log
./stack-compose.sh logs --tail 100 gluetun

# Tracker synchronization
./stack-compose.sh logs --tail 100 trackers-sync
```

In port-forwarding mode the number from `forwarded_port` must equal
qBittorrent's listen port. If it reads `0`, the up-command never fired — see
[Troubleshooting](./troubleshooting.md).

The `forwarded_port` status file is planned for deprecation in Gluetun v4;
migrate monitoring to the authenticated control API before upgrading.

## 5. Continuous watch

`start-stack.sh` spawns `monitor-stack.sh` once the startup transaction commits,
and `stop-stack.sh` stops it before the first container goes down, preventing
it from reacting to the normal teardown sequence. No fourth container is
involved: the monitor is a host-side process, which keeps [the namespace
invariant](./architecture.md#the-shape-of-it) intact.

It begins with a fresh live check and accepts its first signature only if it did
not change during that check. `start-stack.sh` reports the monitor as watching
only after that handoff completes. Afterward it polls local signatures every
20 seconds by default: a container restart, Gluetun health transition,
published-port change, or Mac default-route change schedules the full [live
check](#3-live-check). Changes between observations can be missed; this is not
continuous packet inspection or a guarantee of immediate detection. Once the
handoff is complete, steady state sends no packets. A jittered backstop
(`MONITOR_BACKSTOP_SECONDS`, default one day, `0` for pure event-driven
operation) covers anything the events cannot see.

The response matrix reuses the checker's exit-code semantics exactly:

| Signal | Response |
| --- | --- |
| initial observation | live-check, then accept the signature only when it stayed stable; otherwise retry |
| steady state | nothing — no checks, no packets |
| restart, health recovery, port change, host route change, backstop due | one live check, rate-limited by `MONITOR_MIN_CHECK_INTERVAL_SECONDS` |
| check exit `0` | refresh the baseline only if the signature stayed stable during the check; otherwise retain a pending check |
| check exit `1` | teardown via `./stop-stack.sh --timeout 0`; keep monitoring and retry if teardown fails |
| check exit `2` or an unexpected checker exit | retry without accepting a baseline; alert once after `MONITOR_MAX_CONSECUTIVE_UNKNOWN` in a row — **never** a teardown |
| check exit `3` | alert only — the checker already stopped every container |
| check exit `4` | a confirmed leak with incomplete emergency shutdown: fall back to `stop-stack.sh` and keep monitoring if it fails |
| check exit `5` | keep the event pending and re-check; teardown via `stop-stack.sh --timeout 0` once not-ready has lasted `MONITOR_UNHEALTHY_GRACE_SECONDS` |
| degraded (a service missing/stopped, or Gluetun unhealthy) for `MONITOR_UNHEALTHY_GRACE_SECONDS` | alert and teardown via `stop-stack.sh --timeout 0`; keep monitoring and retry if teardown fails |
| containers' state unreadable (Compose or `inspect` failed) | retry on the next tick; alert once after `MONITOR_MAX_CONSECUTIVE_UNKNOWN` in a row — **never** a teardown, and never an exit |
| all three project containers gone (empty listings, not failed ones) | the monitor exits quietly |

While degraded the checker is *never* run: its own running and health
assertions would report not ready about a restart that might recover seconds
later. An unmade check never escalates. And the same distinction applies to the
monitor's *own* observations — an engine it cannot read is neither a degraded
stack nor an absent project, because a Podman machine restarting or a Mac
waking up says nothing about where traffic is going.

The log lives in `.monitor/monitor.log`, re-bounded every tick and kept across
runs — including across the teardown it may be recording the reason for. The
directory is mode `700`, its files mode `600`, and no VPN container mounts it.
Log access rejects links, and rotation uses the same file without opening a
temporary pathname. Observed events survive rate limiting and inconclusive
checks, even when the signature returns to its old value. Set
`MONITOR_DISABLE=1` to start the stack without it. Knobs:
[Configuration](./configuration.md#monitor-stacksh).

`start-stack.sh` confirms both that the monitor holds its lock and that it wrote
its readiness marker after a stable initial check. It waits up to 45 seconds,
separately from `STARTUP_TIMEOUT_SECONDS`. If handoff does not finish, startup
warns and keeps the monitor log's reason; a lock alone is not evidence of
continuous verification.

The monitor does not survive a reboot on its own; see [Maintenance → Monitor at
login](./maintenance.md#monitor-at-login).
