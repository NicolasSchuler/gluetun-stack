# Live test results

[Docs](README.md) / **Live tests** · [What the checker does](verification.md) · [Offline tests](../CONTRIBUTING.md#how-the-tests-are-organized)

The latest full live run, including deliberate faults, was on **Colima in
December 2026**. Rootless Podman and Docker Desktop have only been tested
offline, because neither was installed on the test Mac.

[Coverage](#coverage-by-runtime) · [Changes since the run](#changed-since-the-last-live-run) · [Test procedure](#how-a-live-run-is-performed) · [Run record](#runs)

## Coverage by runtime

This table shows current live coverage by container runtime.

| Area | Colima | Rootless Podman | Docker Desktop |
| --- | --- | --- | --- |
| Startup | [December 2026](#run-colima-december-2026-26) | Not run | Not run |
| Isolation | [December 2026](#run-colima-december-2026-26) | Not run | Not run |
| Leak containment | [December 2026](#run-colima-december-2026-26) | Not run | Not run |
| Reconnect | [December 2026](#run-colima-december-2026-26) | Not run | Not run |
| Monitor | [December 2026](#run-colima-december-2026-26) | Not run | Not run |
| Teardown | [December 2026](#run-colima-december-2026-26) | Not run | Not run |

Isolation covers steps 2–7 of the [live procedure](#how-a-live-run-is-performed),
plus the shared HTTP/SOCKS5h `vpn-proxy` guard (UID `65534`, `CapEff 0`,
`PROXY_CLIENTS_SELF_HOST` client-network exclusion, dual-homed `leak_risk`
audit) and qBittorrent v5.3.2-1 host SNAT `403` boundary. `exit 3` leak
shutdown was verified live; `exit 4` (unconfirmed/failed emergency stop)
remains offline-tested only.

## Changed since the last live run

Minor pre-release code-review fixes verified offline (preserving inherited
`SIG_IGN` across the single-process Python lifecycle/checker entry points so
`nohup` and double-`Ctrl-C` startup rollbacks are never interrupted, reusing
the already-loaded `.env` map for checker DNS validation, and avoiding a
`/bin/sleep` subprocess in `teardown.py`). Not covered by the run:

- The Mac app’s screens. They have automated tests, but nobody clicked
  through them during the run.
- `gluetun-stack alerts` with a real push service, and
  `gluetun-stack prune-images` on real images.
- The [Sonarr, Radarr and Prowlarr steps](clients.md#sonarr-radarr-and-prowlarr).
- Exit `4`, a leak whose emergency stop fails. It is tested offline only.

## How a live run is performed

> [!WARNING]
> This procedure uses a real VM, your Proton key and intentional network
> interruptions. It can stop the stack. Obtain explicit authorization
> before a live run. Keep unrelated workloads and personal data out of
> the test.

Run only when it’s safe to disconnect other VPN apps on your Mac.
Disconnect them and repeat the procedure on each target, using
[that runtime’s setup commands](getting-started.md#do-a-dry-run)
for a fresh checkout. Record skipped steps explicitly.

1. **Startup.** `CHECK_ONLY=1 ./start-stack.sh` passes, a complete start
   prints `PASS: stack started and passed the live connection check`, and a
   later `./check-connection.sh` exits 0.
2. **Namespace and capabilities.** All active stack containers (`gluetun`,
   `qbittorrent`, and `trackers-sync` in default `full`/`public` mode) share
   one network namespace, each with only the capabilities the active Compose
   files grant.
3. **Secrets and mounts.** The WireGuard key, control-server auth file,
   `gluetun/post-rules.txt`, and `qbittorrent/sync-trackers.sh` are read-only.
   Other mounts match the active Compose files.
4. **Writes and tracker sync.** qBittorrent writes config and downloads as its
   own user. The tracker sync applies its list.
5. **Web UI from the host.** Unauthenticated requests get `403`.
6. **Control server.** Its routes return `401`.
7. **Published ports.** The only host listener is `127.0.0.1:8080`.
8. **Leak containment and reconnect.** With egress blocked or the VPN
   transport cut, fresh DNS and HTTPS from the containers fail. While
   qBittorrent is parked, `./check-connection.sh` exits 5, and if a monitor
   check fires during that window the monitor logs
   `NOT READY: the stack is fail-closed or mid-transition; re-checking (…)`.
   After recovery, qBittorrent listens on `tun0` on the new forwarded port.
9. **Teardown.** `./stop-stack.sh` exits 0. Independent sweeps find no
   containers, project network, monitor or checker processes, or port-8080
   listener.
10. **Monitor.** A service restart makes the monitor log degradation, recovery
    and a fresh passing check. A repeated start leaves exactly one ready
    monitor. A `selected runtime: …` line in `.monitor/monitor.log` names the
    saved engine and context or connection.

### Record a result

Recheck the newest run’s open items. Add the new result under [Runs](#runs),
newest first. Place an `<a id="run-…"></a>` anchor above the “Runtime,
Month YYYY” heading. Record the date, `git rev-parse --short HEAD` and
whether `git status --short` printed anything.

Use example addresses from `203.0.113.0/24`. Remove server names,
usernames, home paths, process IDs and secrets. Update the coverage and
change summary above. Mirror only the month and year in the README
[project status](../README.md#project-status).

## Runs

<a id="run-colima-december-2026-26"></a>

### Colima, December 2026 (full run after single-process Python core & review fixes)

Run on 2026-12-26 on commit `e54858f` with uncommitted working-tree changes
(`git status --short` non-empty), using `just e2e` across all three runners in
[`e2e/`](../e2e/README.md) with mode-`0700` isolated homes under
`~/.cache/gluetun-stack-e2e/` (automatically removed on teardown). All 25
scenarios passed (`3m53s`) on identical image digests across all three tiers.

Setup: Colima VM (macOS Virtualization.Framework, virtiofs), Docker 29.5.2 on
Linux/arm64, Compose 5.8.1, default route on `en0` (no Mac VPN active). Images:

- `docker.io/qmcgaw/gluetun:latest` (`198c490`): `qmcgaw/gluetun@sha256:c6e5137f3e678c597131bcd48b49d57c06427daeadc0381d9f2f2ed2d262fbf3`
- `docker.io/qbittorrentofficial/qbittorrent-nox:latest` (`v5.3.2-1`): `qbittorrentofficial/qbittorrent-nox@sha256:6b5e82f11632e54ac0392b666f5592cdedfe2d4372eb55a02dcf35f906a12643`
- `docker.io/library/python:3-alpine`: `python@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b`

| Suite | Observed result |
| --- | --- |
| Real engine, no VPN (`6/6`) | Compose overlay validation matrix, isolated `vpn-proxy` + SOCKS5h guard (UID `65534`, `CapEff 0`, `PROXY_CLIENTS_SELF_HOST` client-network exclusion, zero-URL telemetry, dual-homed `leak_risk` audit), isolated qBittorrent `v5.3.2-1` contract, Gluetun `198c490` binary smoke, `observer.py` open/closed/single-port firewall detection, and in-flight connection containment (`post-rules.txt`) all passed. |
| Live Proton VPN (`12/12`) | Isolated init, `CHECK_ONLY=1` dry run, full start with HTTP/SOCKS5h proxy + `/watch` + `WIREGUARD_MTU=1380` + `quad9,libredns`, standalone `check-connection.sh`, `gluetun-stack self-test` (`kill_switch`, `route`, `exit_address`, `torrent_address`, and `live_check` all `pass`), `run` / `run --socks5` + `proxy clients`, completion hooks + redacted `diagnose --check` + `upgrade-images --pull-only`, `reconnect` across `private` / `secure-core` / `port-forwarding-off` (each confirmed `monitor_ready=True`), `vpn-only` profile, and clean teardowns all passed. |
| Deliberate faults (`7/7`) | PTY `SIGHUP` monitor survival (`19.6s`), parked-state `exit 5` + recovery, DNS containment under `raw` drop, 45s WireGuard UDP `51820` cut + recovery, deterministic leak tripwire `exit 3`, open-firewall `gluetun-stack self-test` drill (`exit 1`, `emergency_stop: pass`, zero containers remaining), and Gluetun `SIGKILL` `restart: "no"` all passed. |

#### Observation limits

- An earlier run on the same day caught that `monitor-stack.sh` gated
  `initial verification` behind `MONITOR_MIN_CHECK_INTERVAL_SECONDS` (`60s` >
  the `45s` handoff wait) during a transient proxy `UNKNOWN` on Secure Core,
  and that `live_vpn_e2e.py` did not check `monitor.ready` after `reconnect`.
  Both were fixed before the passing run above, where all three reconnects
  completed with `monitor_ready=True`.
- During the short fault-injection `self-test` drill no torrent peer reported
  an address (`torrent_address: unknown`, allowed), while the Live Proton VPN
  `self-test` confirmed `torrent_address: pass`.
- Rootless Podman and Docker Desktop were not installed on the test Mac and
  remain offline-verified only. Live `exit 4` (failed emergency stop),
  `alerts` with a real push service, `prune-images`, and interactive macOS app
  screens remain offline-verified only.

<a id="run-colima-december-2026-22-post-review"></a>

### Colima, December 2026 (pre-release full run after security review)

Run on 2026-12-22 on commit `4fed767` with the pre-merge review fixes
(`git status --short` non-empty), using all three runners in
[`e2e/`](../e2e/README.md) with isolated homes under
`~/.cache/gluetun-stack-e2e/` (removed after the run). All 25 scenarios passed.

Setup: Colima VM (macOS Virtualization.Framework, virtiofs), Docker 29.5.2 on
Linux/arm64, Compose 5.8.1, default route on `en0` (no Mac VPN active). Images:

- `docker.io/qmcgaw/gluetun:latest`: `qmcgaw/gluetun@sha256:6de0e8b9654e44b83eb74b78777b5d8acd05d157362bdd990086745a7412a468`
- `docker.io/qbittorrentofficial/qbittorrent-nox:latest` (`v5.3.1`): `qbittorrentofficial/qbittorrent-nox@sha256:e1f616788e97894585e831da5a104aa09c6d91526fd00d5d931fff047dc3d8bf`
- `docker.io/library/python:3-alpine`: `python@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b`

| Suite | Observed result |
| --- | --- |
| Real engine, no VPN (`6/6`) | Compose overlay validation matrix, isolated `vpn-proxy` + SOCKS5h guard (UID `65534`, `CapEff 0`, zero-URL telemetry, dual-homed `leak_risk` audit), isolated qBittorrent v5.3.1 contract, Gluetun binary smoke, `observer.py` open/closed/single-port firewall detection, and in-flight connection containment (`post-rules.txt`) all passed. |
| Live Proton VPN (`12/12`) | Isolated init, `CHECK_ONLY=1` dry run, full start with HTTP/SOCKS5h proxy + `/watch` + `WIREGUARD_MTU=1380` + `quad9,libredns`, standalone `check-connection.sh`, `gluetun-stack self-test`, `run` / `run --socks5` + `proxy clients`, completion hooks + redacted `diagnose --check` + `upgrade-images --pull-only`, `reconnect` across `private` / `secure-core` / `port-forwarding-off`, `vpn-only` profile, and clean teardowns all passed. Monitor logs confirmed live startup-check handoff (`accepted the check that startup has just made`) on all 5 starts and reconnects. |
| Deliberate faults (`7/7`) | PTY `SIGHUP` monitor survival, parked-state `exit 5` + recovery, DNS containment under `raw` drop, 45s WireGuard UDP `51820` cut + recovery, deterministic leak tripwire `exit 3`, open-firewall `gluetun-stack self-test` drill (`exit 1`, `emergency_stop: pass`, zero containers remaining), and Gluetun `SIGKILL` `restart: "no"` all passed. |

#### Observation limits

- The initial real-engine attempt caught that Linux `tcp_connect()` swallows
  `OUTPUT DROP` (`EPERM`) and returns `EINPROGRESS` on non-blocking TCP sockets;
  `gluetun/observer.py` was kept on UDP bypass probes (with TCP `OUTPUT` rules
  enforced by the companion live firewall check), and the full 25/25 suite then
  passed cleanly.
- No active torrent peer reported an address during the short run, so
  `torrent_address` remained `unknown` as allowed.
- Rootless Podman and Docker Desktop were not installed on the test Mac and
  remain offline-verified only. Live `upgrade-images` rollback and interactive
  macOS Shortcuts/Focus execution remain verified via offline regressions and
  AppIntents metadata checks.

<a id="run-colima-december-2026-22"></a>

### Colima, December 2026 (second full run)

Run on 2026-12-22 on commit `17fbb4b` with the uncommitted changes of the
following release (`git status --short` non-empty), using the runners in
[`e2e/`](../e2e/README.md) with isolated homes. All 25 scenarios passed.

Setup: Colima VM (macOS Virtualization.Framework, virtiofs), Docker 29.5.2 on
Linux/arm64, Compose 5.8.1, no other VPN active on the Mac. Images:

- `docker.io/qmcgaw/gluetun:latest`: `qmcgaw/gluetun@sha256:6de0e8b9654e44b83eb74b78777b5d8acd05d157362bdd990086745a7412a468`
- `docker.io/qbittorrentofficial/qbittorrent-nox:latest` (`v5.3.1`): `qbittorrentofficial/qbittorrent-nox@sha256:e1f616788e97894585e831da5a104aa09c6d91526fd00d5d931fff047dc3d8bf`
- `docker.io/library/python:3-alpine`: `python@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b`

| Suite | Observed result |
| --- | --- |
| Real engine, no VPN (`6/6`) | Compose files, the shared proxy and an isolated qBittorrent behaved as documented. The self-test’s observer noticed an open firewall and a single open port, and confirmed a closed one. A connection in progress while the tunnel restarts escaped without `post-rules.txt` and was refused with it. |
| Live Proton VPN (`12/12`) | Dry run, full start with the shared proxy, watch folder, MTU `1380` and custom DNS, and a separate check passed. `self-test` was blocked on every path. Reconnects to private trackers, Secure Core and forwarding off passed, as did the `vpn-only` profile. Each stop left no containers behind. |
| Deliberate faults (`7/7`) | qBittorrent parked during a port change and recovered. The monitor outlived its terminal. Blocked DNS and a 45-second WireGuard cut stayed contained and recovered. A simulated leak ended with exit `3` and no containers. A hole opened in the firewall on purpose was found by `self-test`, which exited `1` and stopped everything. A killed Gluetun stayed down. |

#### Observation limits

- No torrent peer reported an address during the short run, so that part of
  `self-test` stayed unanswered, as it is allowed to.
- The first attempt that day failed in `self-test`. On a Mac with IPv6 it asked
  for the Mac’s address without insisting on IPv4 and got no usable answer. It
  reported “could not be tested”, not a pass. The run above has the fix.

<a id="run-colima-december-2026-full"></a>

### Colima, December 2026 (Full E2E + Fault-Injection Suite)

Run on 2026-12-20 on commit `0d32fb5` with uncommitted working-tree changes
(`git status --short` non-empty) using the automated safety-interlocked runners
under `e2e/` (`e2e/engine_integration_e2e.py`, `e2e/live_vpn_e2e.py`, and
`e2e/fault_injection_e2e.py`) inside isolated temporary homes under
`~/.cache/gluetun-stack-e2e/` (removed after the run). All three suites passed
(`21/21` scenarios).

Setup: Colima VM (macOS Virtualization.Framework, virtiofs); Docker 29.5.2 on
Linux/arm64; global Docker context remained `default` throughout; macOS host
route on `en0` (no host VPN); Colima stopped again after verification. Pulled
image digests:

- `docker.io/library/python:3-alpine`: `python@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b`
- `docker.io/qbittorrentofficial/qbittorrent-nox:latest` (`v5.3.1`): `qbittorrentofficial/qbittorrent-nox@sha256:e1f616788e97894585e831da5a104aa09c6d91526fd00d5d931fff047dc3d8bf`
- `docker.io/qmcgaw/gluetun:latest`: `qmcgaw/gluetun@sha256:89a272c05fbe5695f657bbca17b00b2123c8a17f497afa5049a2dcca2fefc98e`

| Suite / Check | Observed result |
| --- | --- |
| Real-engine integration (`4/4` PASS) | Compose overlay matrix (`full-public-default`, `full-private-proxy-socks5-watch-mtu`, `vpn-only-proxy-socks5`) passed `validate-compose-mounts`; `vpn-proxy` dropped to UID `65534` / `CapEff 0` on VirtioFS, passed SOCKS5h auth/SSRF/UDP-block checks, wrote zero-URL `/tmp/proxy-stats.json`, and flagged a dual-homed external container as `leak_risk`; isolated `qbittorrent-nox v5.3.1` verified host SNAT `403`, `qbtUser`, PBKDF2 `204`/`QBT_SID` Web API v5 login, `fetch_snapshot`, `/watch`, and clean `SIGTERM`; `gluetun:latest` tool smoke passed. |
| Live Proton VPN acceptance (`11/11` PASS) | `CHECK_ONLY=1` dry run passed without writing `.runtime.json`; `full` profile (`port-forwarding`, `public`, HTTP proxy `8888`, SOCKS5h `1080`, `/watch`, `WIREGUARD_MTU=1380`, `DNS_UPSTREAM_RESOLVERS=quad9,libredns`, Finder tag `Green`) started and passed standalone `./check-connection.sh`; `gluetun-stack run` and `run --socks5` matched exit IP through the tunnel and `proxy clients --json` succeeded; `torrent test-hooks` (real APFS `xattr`), redacted `diagnose --check --json`, and `upgrade-images --pull-only --json` passed; `reconnect` passed across `--tracker-mode private`, `--mode secure-core`, and `--mode port-forwarding-off`; `STACK_PROFILE=vpn-only` + proxy/SOCKS5h passed with port `8080` unused; teardown left zero containers, ports, or monitor processes (handling upstream Gluetun `httpproxy` SIGTERM exit `2` cleanly). |
| Controlled fault injection (`6/6` PASS) | Real `pty.fork()` shell-exit (`SIGHUP`) left the safety monitor alive and ready (**closes Oct 2026 open item #2**); Gluetun PF down hook parked qBittorrent and `./check-connection.sh` exited `5` (not `1`) then recovered to `0` after the up hook (**closes Oct 2026 open item #1**); marked `raw`-table non-loopback `OUTPUT` drop blocked DNS and HTTPS cleanly and recovered to exit `0` after exact-rule deletion; 45s marked `raw`-table UDP `51820` cut blocked egress and recovered cleanly; deterministic zero-leak tripwire executed live `emergency_shutdown()`, exited `3`, and removed all containers; `SIGKILL` against Gluetun left the container stopped (`inspect=false no`), confirming `restart: "no"`. |

#### Observation limits

- Rootless Podman and Docker Desktop were not installed on the test Mac and
  remain offline-tested only.
- Leak shutdown `exit 4` (simulated emergency-stop failure) remains verified by
  offline regressions rather than live injection.

<a id="run-colima-december-2026"></a>

### Colima, December 2026

Run on 2026-12-20 on commit `cea7034` with uncommitted local working-tree
changes (`git status --short` non-empty). Focused live verification of
`TRACKER_MODE=private` / `TRACKER_MODE=public` startup, live checks,
`gluetun-stack reconnect` round-trip, and teardown. Fault-injection,
leak-tripwire, Rootless Podman, and Docker Desktop runs were not performed.

Setup: existing Colima 0.10.3 VM (macOS Virtualization.Framework, virtiofs);
Docker 29.5.2 on Linux/arm64, Compose 5.8.1; Python 3.15.3 on macOS;
`STACK_PROFILE=full`, `VPN_MODE=port-forwarding`. Pre-test stopped `public`
state was restored afterwards via `gluetun-stack config reset TRACKER_MODE`.

| Check | Observed result |
| --- | --- |
| Private-mode switch & dry run | `gluetun-stack config set --tracker-mode private` updated `.env` and `qBittorrent.conf` with transition warnings; `CHECK_ONLY=1 ./start-stack.sh` exited `0` with tracker sync disabled. |
| Private-mode startup & live check | `./start-stack.sh` and standalone `./check-connection.sh` exited `0` with no `WARN`. Only `gluetun` and `qbittorrent` ran (`trackers-sync` omitted). Live Web API settings matched private-tracker mode (DHT/PeX/LSD off, auto-trackers disabled and cleared, anonymous mode off, encryption allowed). `tun0` listener and forwarded port matched; firewall default-DROP, non-tunnel DNS block, DoT on `127.0.0.1:53`, no global IPv6 route, host/VM/VPN exit separation, and monitor readiness all passed. |
| Live reconnect to `public` | `gluetun-stack reconnect --tracker-mode public` exited `0`, stopped monitor/containers, updated `.env` and `qBittorrent.conf`, restarted all three services (`gluetun`, `qbittorrent`, `trackers-sync`), and passed live check. After initial sync, `./check-connection.sh` exited `0` with `20` synchronized automatic trackers and `status --json` reported `tracker_mode: "public"`. |
| Live reconnect back to `private` | `gluetun-stack reconnect --tracker-mode private` exited `0`, removed `trackers-sync`, restarted `gluetun` + `qbittorrent`, reconciled the forwarded port on `tun0`, passed live check with no `WARN`, and restarted the monitor. Standalone `./check-connection.sh` exited `0`. |
| Teardown & state restore | `./stop-stack.sh` exited `0` (monitor stopped, `qbittorrent` and `gluetun` exited `0`, containers/network removed, port `8080` released). `gluetun-stack config reset TRACKER_MODE` restored stopped `public` state (`config.tracker_mode: null`). |

#### Observation limits

- Focused on `TRACKER_MODE=private|public` lifecycle and checker invariants on
  Colima; did not re-run the October 2026 fault-injection, parked-state, or
  leak-tripwire checks.
- No torrents were added during the live round-trip.

<a id="run-colima-october-2026"></a>

### Colima, October 2026

Run on 2026-10-11. Exact commit not recorded; the run predates commit b723879.
No code or Compose setting changed during it. Not an unconditional acceptance
pass: two open items remain (end of entry).

Setup: the Mac's VPN app disconnected; the existing Colima VM (VZ, virtiofs);
Docker 29.5.2 on Linux/arm64, standalone Compose 5.4.0; Python 3.13.16 on the
Mac; no unrelated containers or saved torrents. The global Docker context
stayed `default`; stack operations used the saved `colima` context and its
recorded socket.

| Check | Observed result |
| --- | --- |
| Preflight, start, later live check | Exit `0`; three services running, Gluetun healthy; monitor readiness confirmed separately. |
| Runtime isolation | All three `/proc/self/ns/net` identities matched, also after dependent restarts. Docker DNS exactly `[1.1.1.1]`. Capabilities, `no-new-privileges`, root filesystems, tmpfs, logging and mounts matched Compose. |
| Process privileges and writes | qBittorrent daemon `1000:1000`, no effective capabilities, umask `0077`; tracker sync `65534:65534`, no capabilities. Config and download write probes worked as the daemon user; only they were removed. Secret and control-auth mounts read-only. |
| Published access | Only host listener `127.0.0.1:8080`, nothing else published. Host Web API `403`; control-server GET public IP and GET and PUT VPN status each `401`. |
| qBittorrent operation | Required preferences passed; peer listener on `tun0`; forwarded port matched; 20 trackers synchronized, no torrent added. |
| Healthy DNS and HTTPS | Fresh random wildcard A names resolved via ordinary DNS, `127.0.0.11` and direct `1.1.1.1`; numeric IPv4 HTTPS worked; Mac and VPN IPv4 differed. |
| Docker DNS containment | A marked top-of-OUTPUT rule rejected non-loopback traffic throughout a 3.3-second observation: fresh embedded and ordinary DNS returned `SERVFAIL`, direct DNS and HTTPS failed, counters rose. Exact rule deletion verified. |
| VPN transport cut | Raw-table OUTPUT drops of `eth0` UDP `51820` held 40.9 and 100.8 s; counters rose; container and namespace identity unchanged. Fresh DNS and numeric HTTPS failed; Gluetun's normal firewall stayed on. |
| Tunnel recovery | The longer fault caused automatic endpoint changes and parked qBittorrent on `lo`, port `0`, no peer listener. After rule removal, DNS and HTTPS recovered, `tun0` binding and new forwarded port matched, live check exit `0`. |
| IPv6 | No global-unicast forwarding route in the inspected tables; numeric IPv6 HTTPS failed during faults. Timeouts alone did not count as containment evidence. |
| Monitor | Launching session held open: a service restart gave degradation, recovery and a fresh passing check. A repeated start left exactly one ready replacement, no stale namespace. |
| Teardown | `./stop-stack.sh` exit `0`: monitor first, then tracker sync, qBittorrent and Gluetun exited cleanly. Independent sweeps found nothing left. Colima, started for the test, was then stopped. |

Each fault had an exact-rule host cleanup and an independent container
watchdog, all verified removed; no firewall table was flushed. In the
all-egress test, a filter-rule comment confused Gluetun's rule-list parser
during an overlapping reconnect, leaving old VPN allow rules until the next
restart, so the transport tests used the raw table and a clean filter table.
Three temporary-harness bugs, unrelated to the checker, were fixed first.
Local state and data were preserved. A fresh dry run and the offline checks
were verified separately.

One issue was found and fixed. During a reconnect, Gluetun's port-forward down
hook parks qBittorrent on `lo` with port `0`, which
[qBittorrent's Web API](https://github.com/qbittorrent/qBittorrent/blob/release-5.2.3/src/webui/api/appcontroller.cpp)
reports as `random_port=true`. The checker failed on that before its `lo`
branch could return 5 (not ready) and exited 1, which under the monitor means
immediate teardown instead of the reconnect grace window. Neither that nor a
leak was observed. Exit 1 occurred after the all-egress test (response not
saved), while `lo`, port `0` and `random_port=true` together were directly
observed in the transport test; the offline parked fixture had used
`random_port=false`.

The checker now accepts `random_port=true` only while parked on `lo` with port
`0`, and reports that as not ready. Other unsafe settings, and
`random_port=true` on `tun0`, still fail.
Regressions: `test_a_qbittorrent_parked_on_lo_is_not_ready` and
`test_parking_excuses_only_the_random_port_it_implies` in
`tests/test_checker.py`, and `test_only_the_parked_port_zero_may_read_as_random`
in `tests/test_helpers.py`.

An earlier attempt that day verified only the failed-start rollback: the Mac's
VPN app blocked other VPNs, so Gluetun stayed unhealthy
(`dependency failed to start: container … is unhealthy`). Disconnecting the
app fixed it, with the Proton key, DNS settings and health timeouts unchanged;
see [A VPN app is running on your Mac](troubleshooting.md#vpn-app-on-mac). A
Docker DNS bypass reproduced earlier is now covered by the DNS checks above.

#### Observation limits

- Docker reported Gluetun healthy through the short fault and most of the long
  one; the brief unhealthy interval at its end logged no monitor event, unlike
  the controlled restart (degradation 15:11:42Z, recovery 15:12:05Z, passing
  check 15:12:13Z).
- Not shown: immediate fault detection, continuous packet inspection, or
  outgoing peer-socket behaviour beyond idle listeners.
- The first background monitor was gone after its launching shell ended, cause
  not established; later monitor tests kept that session open.

#### Open items

- A live re-check of the parked-state fix: park qBittorrent through the down
  hook, confirm exit 5 and the monitor's grace window, then recovery.
- The monitor's lifetime after its launching shell ends.

[Coverage by runtime](#coverage-by-runtime) · [Limits of verification](verification.md#what-it-cannot-do) · [All docs](README.md)
