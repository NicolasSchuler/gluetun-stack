# Live test results

This page records which runtimes have been tested live, what passed, and what
has changed since. Offline tests use fake engines; only a live run, inspected
by hand on a real container VM through Proton, proves VM networking,
privileges and containment.

Read this to see how far a runtime is tested, or before a live run. For what
the checks do, see [How it stays safe](verification.md).

## Coverage by runtime

No area is verified live on the current code: commits `51edb84` (which landed
fixes after the Colima run), `b723879` and later commits changed all six areas.
"Not run" means not since commit `51edb84`, which added the Docker runtimes.

| Area | Colima | Rootless Podman | Docker Desktop |
| --- | --- | --- | --- |
| Startup | [October 2026](#run-colima-october-2026) | Not run | Not run |
| Isolation | [October 2026](#run-colima-october-2026) | Not run | Not run |
| Leak containment | [October 2026, partial](#run-colima-october-2026) | Not run | Not run |
| Reconnect | [October 2026, partial](#run-colima-october-2026) | Not run | Not run |
| Monitor | [October 2026, partial](#run-colima-october-2026) | Not run | Not run |
| Teardown | [October 2026](#run-colima-october-2026) | Not run | Not run |

Isolation is steps 2 to 7 of
[How a live run is performed](#how-a-live-run-is-performed); the other areas
match their step. Partial areas have open items or unexercised paths in the run
entry (in October 2026, leak containment exercised the kill switch, not the
leak tripwires exits 3/4).

## Changed since the last live run

Everything in `1ea48b9..main` (post-run fixes committed in `51edb84`, commit
`b723879`, and later commits) is unverified live. To list those commits, run:

```sh
git log --oneline 1ea48b9..main
```

Commits `51edb84` and `b723879` (37 files in `b723879` alone) plus later fixes
include these changes tested offline but not live:

- Docker's `restart: "no"` policy.
- Comparing the VPN exit address with the container VM's public address.
- Monitor teardown without waiting for the
  [lifecycle lock](README.md#glossary).
- Retrying a failed first stop in the [leak shutdown](README.md#glossary).
- `./stop-stack.sh` with an explicit target, for a lost `.runtime.json`.
- Reporting a [parked](README.md#glossary) qBittorrent as not ready (exit 5),
  not failed (exit 1).

## How a live run is performed

A live run uses real containers and your Proton key. Turn off any VPN app on
your Mac first, run every step on each runtime you test, and never report an
unrun step as passing.

1. **Startup.** `CHECK_ONLY=1 ./start-stack.sh` passes, a complete start
   prints `PASS: stack started and passed the live connection check`, and a
   later `./check-connection.sh` exits 0.
2. **Namespace and capabilities.** All three containers share one network
   namespace, each with only the capabilities `compose.yaml` grants.
3. **Secrets and mounts.** The key and control-server auth file are read-only;
   other mounts match `compose.yaml`.
4. **Writes and tracker sync.** qBittorrent writes config and downloads as its
   own user; the tracker sync applies its list.
5. **Web UI from the host.** Unauthenticated requests get `403`.
6. **Control server.** Its routes return `401`.
7. **Published ports.** The only host listener is `127.0.0.1:8080`.
8. **Leak containment and reconnect.** With egress blocked or the VPN
   transport cut, fresh DNS and HTTPS from the containers fail. While
   qBittorrent is parked, `./check-connection.sh` exits 5, and if a monitor
   check fires during that window the monitor logs
   `NOT READY: the stack is fail-closed or mid-transition; re-checking (…)`.
   After recovery, qBittorrent listens on `tun0` on the new forwarded port.
9. **Teardown.** `./stop-stack.sh` exits 0; independent sweeps find no
   containers, project network, monitor or checker processes, or port-8080
   listener.
10. **Monitor.** A service restart makes the monitor log degradation, recovery
    and a fresh passing check. A repeated start leaves exactly one ready
    monitor. A `selected runtime: …` line in `.monitor/monitor.log` names the
    saved engine and context or connection.

Also re-check the newest run's open items. Then add the run under
[Runs](#runs), newest first: an `<a id="run-…"></a>` line directly above a
"Runtime, Month YYYY" heading, the date, `git rev-parse --short HEAD`, and
whether `git status --short` printed anything. Use 203.0.113.0/24 addresses;
omit the Proton server name, usernames, home paths and pids. Update both
sections above and the README [Project status](../README.md#project-status)
month.

## Runs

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

Observation limits:

- Docker reported Gluetun healthy through the short fault and most of the long
  one; the brief unhealthy interval at its end logged no monitor event, unlike
  the controlled restart (degradation 15:11:42Z, recovery 15:12:05Z, passing
  check 15:12:13Z).
- Not shown: immediate fault detection, continuous packet inspection, or
  outgoing peer-socket behaviour beyond idle listeners.
- The first background monitor was gone after its launching shell ended, cause
  not established; later monitor tests kept that session open.

Open items:

- A live re-check of the parked-state fix: park qBittorrent through the down
  hook, confirm exit 5 and the monitor's grace window, then recovery.
- The monitor's lifetime after its launching shell ends.
