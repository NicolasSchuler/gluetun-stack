# Live test results

[Docs](README.md) / **Live tests** · [What the checker does](verification.md) · [Offline tests](../CONTRIBUTING.md#how-the-tests-are-organized)

The last recorded run was on **Colima in October 2026**. It covered a
real VM and Proton connection, with [two open items](#open-items).
The current code has only been tested offline.

[Coverage](#coverage-by-runtime) · [Changes since the run](#changed-since-the-last-live-run) · [Test procedure](#how-a-live-run-is-performed) · [Run record](#runs)

## Coverage by runtime

This table shows historical coverage. `51edb84` introduced Docker support
and included fixes after the run. It, `b723879` and subsequent commits
changed all six areas. “Not run” means no live run since `51edb84`.

| Area | Colima | Rootless Podman | Docker Desktop |
| --- | --- | --- | --- |
| Startup | [October 2026](#run-colima-october-2026) | Not run | Not run |
| Isolation | [October 2026](#run-colima-october-2026) | Not run | Not run |
| Leak containment | [October 2026, partial](#run-colima-october-2026) | Not run | Not run |
| Reconnect | [October 2026, partial](#run-colima-october-2026) | Not run | Not run |
| Monitor | [October 2026, partial](#run-colima-october-2026) | Not run | Not run |
| Teardown | [October 2026](#run-colima-october-2026) | Not run | Not run |

Isolation covers steps 2–7 of the [live procedure](#how-a-live-run-is-performed).
“Partial” means open questions or untested paths. For example, the run
exercised the kill switch. The leak tripwires and exit codes `3` and `4`
remain untested live.

## Changed since the last live run

Changes in `1ea48b9..main` remain unverified live. To list the commits,
run the following command.

```sh
git log --oneline 1ea48b9..main
```

Changes covered by offline tests include the following.

- `restart: "no"` enforced on both Docker and Podman.
- Non-tunnel TCP/UDP port-53 `DROP` rules in `gluetun/post-rules.txt`
  (mounted read-only at `/iptables/post-rules.txt`), `dns_search: ["."]` on
  both runtimes, and live inspection of `/etc/resolv.conf`, `127.0.0.1:53`
  listeners, and `iptables`/`ip6tables` rules.
- `HOST_IP_CHECK_URL` to separate Mac and VM IP lookups from the VPN exit
  lookup, plus comparing the VPN exit address with the container VM's public
  address.
- UDP peer-socket binding checks, stricter qBittorrent safety and
  `qBittorrent_new.conf` validation, host-path overlap checks, and pinned
  Podman SSH identity emergency stops.
- Monitor teardown without waiting for the
  [lifecycle lock](README.md#glossary).
- Retrying a failed first stop in the [leak shutdown](README.md#glossary).
- `./stop-stack.sh` with an explicit target, for a lost `.runtime.json`.
- Giving a [parked](README.md#glossary) qBittorrent the reconnect grace
  window through checker exit `5`.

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
2. **Namespace and capabilities.** All three containers share one network
   namespace, each with only the capabilities `compose.yaml` grants.
3. **Secrets and mounts.** The WireGuard key, control-server auth file,
   `gluetun/post-rules.txt`, and `qbittorrent/sync-trackers.sh` are read-only.
   Other mounts match `compose.yaml`.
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
