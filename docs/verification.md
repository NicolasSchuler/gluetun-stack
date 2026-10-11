# Verification

Five layers, cheapest first. The first two need no VPN and start no containers;
preflight may update local configuration, and tests create temporary fixtures.

| Layer | Command | Needs |
| --- | --- | --- |
| [Static preflight](#1-static-preflight-no-containers) | `CHECK_ONLY=1 ./start-stack.sh` | A reachable selected local runtime |
| [Offline test suite](#2-offline-test-suite) | `python3 -m unittest discover -s tests` | Python 3.11+, local process inspection, and an ephemeral loopback listener; container operations are faked |
| [Live check](#3-live-check) | `./check-connection.sh` | A running stack |
| [Manual spot checks](#4-manual-spot-checks) | see below | A running stack |
| [Continuous watch](#5-continuous-watch) | automatic — spawned by `start-stack.sh` | A verified stack |

## Colima live results, 2026-10-11

The live tests ran after the user confirmed their host VPN was disconnected.
Startup, healthy operation, the tested leak-containment paths, service restart,
monitor recovery/replacement, and ordered teardown passed. A reconnect exposed
a checker classification failure, which is now fixed in code but not re-verified
live, and detached monitor lifetime has the limitation below. This is not an
unconditional acceptance pass. Rootless Podman and Docker Desktop remain unrun
for this runtime-support change.

The following have offline regressions but have not been re-run live: Docker's
`restart: "no"` policy, the container-VM address comparison in the leak check,
monitor teardown outside the lifecycle lock, the emergency-stop fallback,
`stop-stack.sh` with an explicit target, and the parked-state fix described
below. The results below do not cover them.

The runtime was the existing Colima VZ/virtiofs VM, Docker 29.5.2 on Linux/arm64,
standalone Compose 5.4.0, and host Python 3.13.16. There were no unrelated
containers or saved torrents before startup, and the live torrent list remained
empty. No torrent was added. The global Docker context stayed `default` while
all stack operations used saved context `colima` and its recorded socket.

| Check | Observed result |
| --- | --- |
| Preflight, complete startup, subsequent checker | Exit `0`; all three services running, Gluetun healthy, initial monitor readiness confirmed separately. |
| Runtime isolation | All three `/proc/self/ns/net` identities matched, including after dependent restarts. Docker DNS was exactly `[1.1.1.1]`; capabilities, `no-new-privileges`, roots, tmpfs, logging and mount access matched Compose. |
| Process privileges and writes | qBittorrent daemon UID/GID `1000:1000`, no effective capabilities, umask `0077`; tracker UID/GID `65534:65534`, no capabilities. Config/download probes succeeded as the daemon user and only those files were removed. Secret/control-auth mounts were read-only. |
| Published access and authentication | Actual host listener only `127.0.0.1:8080`, no other published ports; host Web API `403`; control GET public IP, GET VPN status, and PUT VPN status each `401`. |
| qBittorrent operation | Required preferences passed, observed peer listener on tun0, forwarded-port match, and 20 synchronized trackers without adding a torrent. |
| Healthy DNS/HTTPS controls | Fresh random wildcard A names resolved through ordinary DNS, `127.0.0.11`, and direct `1.1.1.1`; numeric IPv4 HTTPS succeeded. Host/VPN IPv4 differed. |
| Docker DNS containment | A marked top OUTPUT rejection of non-loopback traffic remained installed during the 3.3-second observation. Fresh embedded/ordinary DNS returned `SERVFAIL`, direct DNS and HTTPS failed, and rule counters increased. Exact deletion was verified. |
| VPN transport interruption | Raw OUTPUT drops limited to `eth0` UDP port `51820` persisted for 40.9 and 100.8 seconds, with increasing counters and unchanged container/namespace identity. Fresh DNS and numeric HTTPS probes failed while Gluetun's normal filter firewall remained enabled. |
| Tunnel recovery | The longer transport fault triggered automatic endpoint changes and parking on `lo`, port `0`, with no peer listener. After exact-rule removal, DNS/HTTPS recovered, tun0 binding and a new forwarded port matched, and checker exit was `0`. |
| IPv6 | No global-unicast forwarding route in the inspected IPv6 tables, and numeric IPv6 HTTPS failed during faults. Probe timeouts alone were not treated as containment evidence. |
| Monitor recovery and replacement | With the launching session held open, a controlled service restart produced degradation, recovery and a fresh passing check. Repeated startup stopped the live monitor and created exactly one ready replacement; no stale namespace remained. |
| Ordered teardown | `stop-stack.sh` exited `0`: monitor stopped first, then tracker, qBittorrent and Gluetun exited cleanly. Independent sweeps found no containers, project network, monitor/checker processes or port-8080 listener. Colima was stopped because this test had started it and no other workload needed it. |

Each fault had host-side exact-rule cleanup and an independently launched
container watchdog established before insertion. All three watchdogs completed;
their temporary files and injected rules were verified removed. The filter-rule
comment used in the all-egress test confused Gluetun's rule-list parser during
an overlapping reconnect, leaving old VPN allow rules until the subsequent
service restart. The transport tests used the raw table and a clean filter
table, avoiding that injection artifact. No firewall table was flushed.

### Parked reconnect state exited 1: fixed in code, live re-check pending

**Live observation.** During recovery from the all-egress test, the checker
exited `1` because `random_port` was `true`. The neighboring observation showed
qBittorrent parked on `lo` with port `0` and no peer listener. The later
transport test directly observed all three preferences together: `lo`, `0`, and
`random_port=true`. The full preference response used by the earlier failed
checker was not saved. No implementation or Compose setting was changed during
these tests.

**Cause.** At that point `evaluate_preferences` rejected `random_port=true`, and
`check-connection.sh` fails on those violations before its `lo` branch can
return `5`. The down hook requests precisely `lo` and port `0`, and
qBittorrent's Web API reports `random_port` as `port == 0`
([`appcontroller.cpp`](https://github.com/qbittorrent/qBittorrent/blob/release-5.2.3/src/webui/api/appcontroller.cpp)),
so the parked state always read as random-port mode. This was an
availability/exit-semantics defect: if the monitor sampled that state, exit `1`
invoked immediate teardown instead of reconnect grace. An actual
monitor-triggered teardown from this race was not observed, nor was a leak. The
up hook restored fixed-port tun0 operation and later checks passed. The offline
parked fixture had used `random_port=false`, so it missed this live state.

**Fix.** `evaluate_preferences` now exempts `random_port` only when the
interface is exactly `lo` and `listen_port` is exactly the integer `0`. Any other
unsafe preference while parked still fails (exit `1`), and `random_port=true` on
`tun0` still fails. A parked qBittorrent now reports not ready (exit `5`) and
gets the monitor's reconnect grace. Offline regressions:
`test_a_qbittorrent_parked_on_lo_is_not_ready` and
`test_parking_excuses_only_the_random_port_it_implies` in
`tests/test_checker.py`, and `test_only_the_parked_port_zero_may_read_as_random`
in `tests/test_helpers.py`.

**Still pending.** The fix has not been re-verified live. A live reconnect
re-check (park qBittorrent through the port-forward down hook, confirm exit `5`
and the monitor's grace, then recovery) remains to be done.

### Observation limits and retained evidence

Docker reported healthy throughout the short transport fault and
most of the longer one. The brief unhealthy interval at the end of the longer
fault produced no monitor log event. The subsequent controlled restart did:
degradation at `15:11:42Z`, recovery at `15:12:05Z`, and a passing check at
`15:12:13Z`. These results do not establish immediate fault detection or
continuous packet inspection. The idle qBittorrent listener checks also do not
establish every outgoing peer-socket behavior.

The first background monitor was absent after its launching tool session ended,
despite initial readiness. The cause was not established. Later monitor tests
held the launching session open and verified the live process, recovery and
replacement; detached lifetime beyond a completed tool session remains
unverified. Initial sandbox denials of Colima files were resolved with host
execution permissions and were not runtime failures.

Redacted command output and exit statuses are retained in private
`.monitor/live-acceptance-20261011.log`; `.monitor/monitor.log` retains monitor
history. Both are mode `600` inside the mode-`700` directory. `.runtime.json`,
`.env`, secrets, qBittorrent state, downloads and caches were preserved. The
earlier 173-test offline suite and 92-test Docker fake-engine suite were not
rerun because application code was unchanged. Fresh preflight, Ruff,
ShellCheck and diff whitespace checks passed in this continuation.

Early temporary inspection-harness failures were corrected before fault
injection: Docker capability/optional-field formatting, wget's authentication
exit code, and local/multicast route parsing. Those are separate from the real
reconnect checker failure recorded above.

The earlier same-day startup attempt never established a healthy tunnel and
verified failed-start rollback only. The successful host-VPN-disconnected retry
supersedes that connectivity gap; it did not require changing the Proton key,
DNS protection or health timeouts. The earlier reproduced Docker DNS bypass is
now covered by healthy positive controls and blocked-egress checks above.

Offline fakes establish script behavior only. For each runtime, live acceptance
must separately exercise startup, namespace and
capability inspection, secret/mount access, writes and tracker synchronization,
Web UI host `403`, control routes `401`, loopback-only publication, reconnect
and kill-switch behavior, ordered teardown, and monitor restart/recovery. Do
not report an unrun matrix entry as passing. The monitor retries an unresolved
saved target as UNKNOWN, pins it once resolution succeeds, and records the
engine and context/connection name in its log.

## 1. Static preflight (no containers)

```sh
CHECK_ONLY=1 ./start-stack.sh
```

Runs every validation `start-stack.sh` performs *before* the transaction opens,
then exits `0` without creating a container:

- the selected engine, Compose provider, and `python3` are on `PATH`;
- the pinned target is a supported local VM; Podman is rootless; Docker is
  standard Linux Docker inside Colima or Docker Desktop, possibly rootful;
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

"Static" means no containers are created — it still needs a reachable selected
engine for runtime validation and Compose rendering. It validates a candidate
runtime selection without saving `.runtime.json`.

It is not entirely side-effect free: on a fresh installation it installs the
qBittorrent seed configuration, and it re-applies mode `600` to the live
configuration. It can also rewrite `.env` when the mode or interactive country
selection changes. It does not refresh GeoIP, check port 8080, or start the
monitor.

## 2. Offline test suite

```sh
python3 -m unittest discover -s tests
PYTHONPATH=tests TEST_CONTAINER_ENGINE=docker python3 -m unittest test_checker test_lifecycle test_monitor test_compose -v
```

The second command runs the checker, lifecycle, monitor, and Compose regressions
with the Docker fake engine, alongside the full default suite. Both remain
offline checks, not live runtime acceptance.

Run from the project root; CI runs both commands on macOS with Python 3.11
and 3.13. The suite fakes container engines, `curl`, `wget`, `timeout`, `date`, and
`route` on `PATH` and builds its own dotenv and catalog fixtures, so it needs
no container VM, external network, or tunnel. Monitor tests include real
processes and monitor ticks.

| File | Covers |
| --- | --- |
| `tests/test_checker.py` | `check-connection.sh`: leak verdicts and emergency shutdown, the Mac and container-VM address comparisons (including the isolated throwaway container and the unmade check when the VM address cannot be measured), IPv6 route handling, the IPv4 comparison, observed socket binding, not-ready states (including qBittorrent parked on `lo`), port-forwarding mode, qBittorrent's runtime safety settings, HTTPS-only and bounded probes. |
| `tests/test_monitor.py` | `monitor-stack.sh`: event triggers, pending re-checks, verdict and not-ready handling, the immediate container stop that precedes teardown (including while the lifecycle guard is held), degraded grace, unreadable engines, locking, signals, private state, log bounds. |
| `tests/test_lifecycle.py` | `start-stack.sh` and `stop-stack.sh`: rollback, monitor handoff, `.env` recording, country preflight, ordered and resilient teardown, label fallback. |
| `tests/test_compose.py` | Static properties of `compose.yaml` and the runtime overlays: capability sets, hook retries, the closed control server, the default countries, Docker's `restart: "no"`, and the Compose wrapper. |
| `tests/test_runtime.py` | Saved target routing, runtime switching, Docker provider selection, Podman child connection pinning and API forwarding, label-based teardown fallback, and `stop-stack.sh` with an explicit target when the record is lost. |
| `tests/test_runtime_helpers.py` | Runtime record safety, local endpoint and machine metadata parsing, Compose version checks, and lifecycle guard ownership/inheritance. |
| `tests/test_helpers.py` | `lib/`: the mode table, country grammar, dotenv reader, managed `.env` block, qBittorrent settings table (including the parked-state `random_port` exemption), and the namespace parsers. |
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
2. The saved local engine and endpoint are valid; Podman execution is rootless.
3. All three containers exist. On Docker, Gluetun's inspected DNS upstream is
   exactly `1.1.1.1`, preventing daemon-side forwarding outside its namespace.
4. The Gluetun switch triple maps to a known mode (and matches `VPN_MODE` if set).
5. All three containers report running, and Gluetun reports healthy.
6. The published-port set is exactly `8080/tcp -> 127.0.0.1:8080`.
7. An unauthenticated request from the Mac to the Web UI answers `403`.
8. The namespace has no IPv6 route reaching global unicast space; if it has one,
   an IPv6-only probe must produce an IPv6 address or the result is inconclusive.
9. The in-namespace public IP differs from the Mac's public IP, both fetched
   over IPv4 and both parsed as IPv4 literals, and then from the container VM's
   own public IP, fetched the same way outside the tunnel by a throwaway
   container on the selected engine's default network.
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
in the namespace (and in the VM-side container described below). Every answer
must still parse as an IPv4 literal, so an echo
service that answers with HTML or an IPv6 address reports exit `2` instead of a
comparison that can never match. Both legs require HTTPS: over plain HTTP,
anyone on the path could answer each leg with a different address and hide a
real leak behind a passing comparison.

Assertion 9 has a second baseline because the Mac's address is only valid while
the container VM's traffic leaves through the Mac's own routing. A VM attached
directly to the LAN (Colima's bridged network address mode) bypasses a host VPN,
so a leak out of the VM would differ from the Mac's address and pass the first
comparison. After the Mac comparison, the checker runs a throwaway container
from the running Gluetun image (by image ID, `--pull=never`) with `--rm --cap-drop
ALL --security-opt no-new-privileges --read-only --user 65534:65534
--entrypoint wget`, and fetches `IP_CHECK_URL` over IPv4. That request leaves
outside the tunnel on purpose, like the Mac's own. A VPN exit address equal to
this VM-side address is a leak verdict (exit `3`/`4`, `the VPN exit address
equals the container VM's own public address`). A VM-side address that cannot be
measured or is not a canonical IPv4 literal is an unmade check (exit `2`). It
runs after the Mac comparison so a failure there never hides a leak that
comparison proves.

Assertion 8 inspects the routes separately from the external probe. It reads
*every* IPv6 route rather than `show default`, and treats any route whose prefix
overlaps global unicast space (`2000::/3`) as a possible path out — a
per-prefix route carries traffic off the machine with no default entry present,
and `show default` prints nothing for it. A route line the parser cannot read
reports exit `2`: dropping it would produce the same empty result as having no
route at all. Link-local and ULA routes are not a path out; a plain container
already carries `fe80::/64` on `eth0`. When such a route does exist,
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
API response reports exit `2` rather than counting as safe. The one exemption is
`random_port` while qBittorrent is parked (interface exactly `lo`, listen port
exactly the integer `0`): qBittorrent derives `random_port` from `port == 0`, so
the parked state always reads as true. Every other unsafe preference still fails
while parked, and `random_port=true` on `tun0` still fails.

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
synchronizer rely on. The selected runtime must translate host connections so
they do not receive that bypass. The Mac probe must return `403`; if a runtime
preserves the host loopback source and exposes the bypass, startup fails closed.
This needs live validation for each VM, not just a rendered configuration.

The report at the end:

```
VPN exit IP:       203.0.113.7
Proton server:     CH#12 (Switzerland)   # only when the catalog lists the address
Approx. location:  Zurich, Switzerland [47.37, 8.55] (DB-IP Lite)
Host public IP:    198.51.100.4          # only with SHOW_IPS=1
VM public IP:      192.0.2.44            # only with SHOW_IPS=1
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
  a failed engine call, unreadable routes, sockets, or preferences. A Mac with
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
  down only if it persists. The window opens when the first not-ready result
  arrives rather than when that check began, so teardown always needs a second
  observation.

`start-stack.sh` retries `1`, `2`, and `5` until its deadline and then reports
which one it ended on. It aborts immediately on `3` or `4`.

Only a positive match triggers the leak shutdown, whether against the Mac's
address or the container VM's own. If the Mac itself is on the same VPN as the
stack, the addresses legitimately match and the stack will be stopped — the
intended fail-closed direction; disconnect the Mac's VPN first.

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
| check exit `1` | stop the containers immediately (outside the lifecycle lock), then teardown via `./stop-stack.sh --timeout 0`; keep monitoring and retry if teardown fails |
| check exit `2` or an unexpected checker exit | retry without accepting a baseline; alert once after `MONITOR_MAX_CONSECUTIVE_UNKNOWN` in a row — **never** a teardown |
| check exit `3` | alert only — the checker already stopped every container |
| check exit `4` | a confirmed leak with incomplete emergency shutdown: stop the containers immediately again, fall back to `stop-stack.sh`, and keep monitoring if it fails |
| check exit `5` | keep the event pending and re-check; immediate stop, then teardown via `stop-stack.sh --timeout 0`, once not-ready has lasted `MONITOR_UNHEALTHY_GRACE_SECONDS` |
| degraded (a service missing/stopped, or Gluetun unhealthy) for `MONITOR_UNHEALTHY_GRACE_SECONDS` | alert, stop the containers immediately, then teardown via `stop-stack.sh --timeout 0`; keep monitoring and retry if teardown fails |
| containers' state unreadable (Compose or `inspect` failed) | retry on the next tick; alert once after `MONITOR_MAX_CONSECUTIVE_UNKNOWN` in a row — **never** a teardown, and never an exit |
| all three project containers gone (empty listings, not failed ones) | the monitor exits quietly |

While degraded the checker is *never* run: its own running and health
assertions would report not ready about a restart that might recover seconds
later. An unmade check never escalates. And the same distinction applies to the
monitor's *own* observations — an engine it cannot read is neither a degraded
stack nor an absent project, because the selected VM restarting or a Mac
waking up says nothing about where traffic is going.

Every teardown row begins with the immediate stop. `monitor-stack.sh` stops the
project's containers with a zero stop timeout outside `lifecycle.guard`, so an
operator's Compose command (restart, pull, up, an interactive exec) holding the
guard cannot delay it, and `stop-stack.sh` then performs the ordered, verified
removal. If `stop-stack.sh` cannot run, for example because that guard is held,
the containers are already stopped and the monitor retries the verified
teardown. See [Architecture](./architecture.md#security-model).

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
