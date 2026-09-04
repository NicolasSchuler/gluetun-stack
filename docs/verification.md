# Verification

Five layers, cheapest first. The first two need no VPN and start no containers;
preflight may update local configuration, and tests create temporary fixtures.

| Layer | Command | Needs |
| --- | --- | --- |
| [Static preflight](#1-static-preflight-no-containers) | `CHECK_ONLY=1 ./start-stack.sh` | A reachable Podman connection |
| [Offline test suite](#2-offline-test-suite) | `python3 -m unittest discover -s tests` | Python, local process inspection, and an ephemeral loopback listener; container operations are faked |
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
- the eleven [enforced qBittorrent settings](./configuration.md#6-qbittorrent-configuration) are present;
- `QBT_UNFORWARDED_PORT` and `STARTUP_TIMEOUT_SECONDS` are valid;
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
selection changes. It does not refresh GeoIP or start the monitor.

## 2. Offline test suite

```sh
python3 -m unittest discover -s tests
# or
python3 tests/test_security_regressions.py
```

Run from the project root. Tests are grouped below, each pinning one
fixed regression or one property that must not silently change.

### Stack and checker regressions

| Test | Pins |
| --- | --- |
| `test_catalog_country_names_cannot_inject_dotenv_syntax` | A hostile country label in Gluetun's catalog cannot inject dotenv syntax into `.env`. Rejects newlines, `=`, commas, `${…}`, `#`, leading spaces, and non-ASCII. |
| `test_compose_wrapper_pins_project_inputs_and_drops_controls` | With all six `COMPOSE_*` variables poisoned, the wrapper still invokes the exact pinned project, file, and env-file, and the child sees none of the six. |
| `test_qbittorrent_keeps_the_capabilities_its_entrypoint_drops_with` | qBittorrent's capability set is pinned exactly: `cap_drop: ALL` plus `CHOWN`, `SETUID`, `SETGID`, `KILL`. A bare `cap_drop: ALL` crash-looped the container on `doas: setresgid: Operation not permitted`, visible only as a live check that never passed. |
| `test_the_port_forwarding_hooks_retry_only_where_one_can_succeed` | The port-forwarding *down* command carries `--tries=2 --timeout=2` and no `--retry-connrefused`; the *up* command keeps its retries. `--retry-connrefused` on the down command outlasted Gluetun's 5s shutdown budget, so every teardown ended in `Shutdown timed out` and exit status 1; the two bounded tries are safe because wget never retries a refused connection on its own. |
| `test_connection_checker_bypasses_host_curl_configuration` | Both curl calls pass `--disable` and `--noproxy '*'`, so a host `.curlrc` or proxy cannot alter the IP comparison; the public-IP lookup also passes `-4`. |
| `test_connection_checker_rejects_any_extra_published_port` | An extra published port fails the check — and does so *before* any curl runs. |
| `test_matching_public_address_stops_every_container` | A matching public address stops all three containers with `--time 0`, in reverse dependency order, and removes the project. Exit `3`. |
| `test_noncanonical_or_non_ipv4_public_addresses_are_not_compared` | An IPv6 or ambiguous leading-zero IPv4 answer on either side reports exit `2`, rather than making an equality comparison that can never detect a leak. |
| `test_env_file_ip_check_url_sticks_and_an_export_wins` | `IP_CHECK_URL` recorded in `.env` applies to every run, an exported variable wins for one invocation, and the built-in default holds when neither has it — the same precedence Compose gives the shell over `.env`. |
| `test_ipv6_egress_stops_every_container` | An answer over IPv6 is treated the same way: the tunnel carries no IPv6, so reaching the IPv6 internet is reaching it outside the tunnel. |
| `test_a_global_ipv6_route_without_a_default_entry_is_probed` | A `2000::/3` route with no default entry still triggers the probe. The fake filters `show default` the way `ip` does, so a checker that only asked for the default route would report the normal passing state. |
| `test_ipv6_without_a_global_route_passes` | The normal case — a link-local route only, which is what a plain Podman container carries — passes rather than probing or reporting an unmade check. |
| `test_failed_ipv6_probe_is_not_route_absence` | With a global IPv6 route present, a failed external probe reports exit `2` and stops nothing; it cannot be mistaken for route absence. |
| `test_unexpected_ipv6_body_is_not_a_verdict` | A non-address answer over some other family reports exit `2` and stops nothing. |
| `test_an_ipv6_leak_is_not_masked_by_a_non_ipv4_answer` | The IPv6 assertion runs *before* the IPv4 comparison. Busybox `wget` prefers IPv6, so the route that leaks is also what makes the container answer the IPv4 probe with an IPv6 address — behind the family check, a live leak would exit `2` and stop nothing. |
| `test_a_route_type_prefix_is_read_or_reported_never_dropped` | A `unicast`-prefixed route is still read and still probed; a prefix the parser does not know reports exit `2`. Dropping either would produce the same empty result as having no route at all. |
| `test_a_tun0_preference_does_not_stand_in_for_the_bound_socket` | A listen port bound on `0.0.0.0`, no listener at all, and a missing `tun0` each fail with exit `1` *despite* a correct `current_network_interface` preference — and none of the three tears the stack down. |
| `test_an_unread_socket_table_is_not_an_absent_one` | An absent `/proc/net/tcp6` passes (nothing could disagree with the IPv4 sockets); a socket read that *failed* reports exit `2` rather than the same empty result, which would hide a `::` wildcard bind. |
| `test_an_absent_listener_is_re_observed_before_it_is_a_verdict` | A listener that appears on the second observation passes — and the counter proves the first observation really saw nothing. |
| `test_the_observed_socket_is_reported_on_the_passing_path` | The passing path names the address it observed, so the assertion above cannot pass by never observing anything. |
| `test_exit_address_is_identified_against_the_proton_catalog` | A catalogued exit address is named in both the assertion output and the report. |
| `test_unlisted_exit_address_is_reported_without_failing` | An exit address the catalog does not list is reported and still passes — it is not evidence of a leak. |
| `test_geoip_expansion_limit_prevents_installation` | A gzip bomb aborts at the decompression limit, installs nothing, and the download used HTTPS-only with a size cap. |
| `test_failed_startup_rolls_back_the_project` | A failing connection check rolls the project back rather than leaving it running. |
| `test_gluetun_has_an_explicit_capability_allowlist` | Gluetun drops defaults and declares only the four capabilities needed by this WireGuard configuration. Runtime capability/functional verification remains a separate check. |
| `test_operational_checker_failures_are_unknown_not_verdicts` | Failed Podman info/list/inspect operations or a failed preferences read return exit `2` and stop nothing, rather than triggering monitor teardown. |
| `test_partial_ipv4_responses_are_not_successful_transfers` | A valid-looking IPv4 body from either failed transfer returns `UNKNOWN`, never a passing comparison. |

### The VPN mode table

| Test | Pins |
| --- | --- |
| `test_every_mode_round_trips_through_its_switch_triple` | Each mode maps to its exact switch triple and back. A wrong entry would run a different mode than the label claims, and every other check would still pass. |
| `test_unsupported_names_and_triples_are_rejected` | Unnamed combinations are reported rather than mapped onto the nearest supported mode. |

### The GeoIP reader

`geoip-lookup.py` parses a downloaded binary with no third-party library, and
its `--validate` mode is the gate `update-geoip.sh` uses before replacing the
installed database. The tests build synthetic MMDB files in-process.

| Test | Pins |
| --- | --- |
| `test_reader_formats_the_located_record` | A city record decodes to `city, subdivision, country [lat, lon]`. |
| `test_repeated_place_names_are_collapsed` | A city and subdivision sharing a name appear once. |
| `test_validation_accepts_a_city_database` | The gate accepts a city database. |
| `test_validation_rejects_a_non_city_database` | The gate rejects a country-level database, so it cannot be installed. |
| `test_corrupt_database_is_rejected_without_a_traceback` | A truncated file fails as a message and exit `1`, not a crash. |
| `test_missing_record_is_distinguished_from_a_corrupt_one` | A lookup miss reports "no GeoIP record found" rather than a database error. |
| `test_repeated_pointers_cannot_expand_past_the_decoding_budget` | A sub-300-byte database with nested repeated pointers is rejected within the value budget. |
| `test_metadata_and_scalar_decoding_are_also_bounded` | Metadata and cumulative scalar allocations share the same protection as location records. |
| `test_decoding_deadline_reports_a_database_error` | Exceeding the decoding deadline reports a controlled database error. |

### Tracker synchronization

The synchronizer writes network-controlled text into a qBittorrent preference,
so its validation is the boundary between an upstream list anyone can edit and
what qBittorrent applies to every newly added torrent.

| Test | Pins |
| --- | --- |
| `test_a_valid_list_is_applied_and_verified` | A valid list is posted once and confirmed by readback. |
| `test_a_quote_bearing_entry_never_reaches_qbittorrent` | A `"` would close the JSON string and let the rest of the line set other preferences. Rejected before any POST. |
| `test_a_non_url_entry_never_reaches_qbittorrent` | A non-URL scheme is rejected before any POST. |
| `test_an_oversized_list_never_reaches_qbittorrent` | A list above `MAX_TRACKERS` is rejected before any POST. |

### The `.env` rewrite

`start-stack.sh` rewrites the operator's real `.env` in place, and
`DOWNLOADS_PATH` is the one value that file cannot regenerate.

| Test | Pins |
| --- | --- |
| `test_recording_a_selection_preserves_the_rest_of_the_file` | Recording a mode keeps every unmanaged line, and the file stays mode `600`. |
| `test_repeated_runs_do_not_accumulate_managed_keys` | A second run replaces the managed block instead of appending a second copy. |
| `test_an_unsupported_mode_is_refused_before_anything_is_written` | An unknown `VPN_MODE` fails with `.env` byte-for-byte unchanged. |

### The stack monitor

The watch `start-stack.sh` leaves behind. Its contract is narrow: silent and
packet-free in steady state, one full live check when something locally
observable changed, teardown strictly through the verified path on a verdict —
and never a teardown for an unmade check.

| Test | Pins |
| --- | --- |
| `test_steady_state_runs_no_checks_and_stops_nothing` | A fresh initial check establishes a stable baseline; an unchanged state afterward produces no checks, alerts, or stops. |
| `test_a_host_network_change_runs_the_live_check_once` | A changed default route triggers exactly one check; the refreshed baseline does not re-trigger on later ticks. |
| `test_a_container_restart_runs_the_live_check_once` | A changed `RestartCount`/`StartedAt` between two ticks is caught the same way. |
| `test_a_failed_verdict_tears_the_stack_down_through_stop_stack` | Exit `1` tears the stack down via `./stop-stack.sh --timeout 0` — never a stop sequence of the monitor's own. |
| `test_unmade_checks_never_tear_the_stack_down` | Any number of exit `2` results stops nothing; the operator is alerted once that the stack runs unverified. |
| `test_a_leak_verdict_alerts_without_touching_the_stack` | Exit `3` means the checker already tore the stack down; the monitor alerts, leaves the log behind, and does not race it. |
| `test_an_incomplete_leak_shutdown_falls_back_to_verified_teardown` | Exit `4` is a confirmed leak with incomplete emergency shutdown, so the monitor delegates to `stop-stack.sh`. |
| `test_a_failed_teardown_keeps_the_monitor_retrying` | A failed verified teardown retains the monitor and retries instead of abandoning a known-bad stack unwatched. |
| `test_unexpected_checker_exit_remains_unknown_and_retries` | A crashed or unexpected checker exit is an unmade check: no baseline refresh or teardown, with an alert after the configured threshold. |
| `test_a_degraded_stack_is_never_probed` | While degraded the checker never runs — its running/health assertions would read as a verdict — and a grace window that never ends tears the stack down. |
| `test_an_unreadable_engine_never_tears_the_stack_down` | Inspects that *fail* are not a degraded stack. A Podman machine restarting must not tear down a stack whose kill switch never lapsed; the operator is alerted instead. |
| `test_the_monitor_exits_when_the_project_is_gone` | A project without containers is nothing to watch; the monitor exits cleanly without acting. |
| `test_a_failed_container_listing_is_not_an_absent_project` | A listing that could not be made is not an empty one — exiting on it would leave a running stack with no watcher. |
| `test_the_log_is_re_bounded_while_the_monitor_runs` | Lines appended *after* startup are still bounded, so a process designed to live for days cannot grow its log without limit. |
| `test_a_signal_reaps_an_active_live_checker` | SIGTERM to the monitor kills and reaps a check already in progress, so no checker can race teardown. |
| `test_the_monitor_stops_on_a_signal_without_waiting_out_its_tick` | `SIGTERM` during a 120 s tick exits `143` immediately and releases the lock, so a teardown never has to escalate to `SIGKILL`. |
| `test_stop_stack_keeps_the_log_that_records_the_teardown` | The teardown removes the lock and keeps `monitor.log` — the log it may be writing the reason for that very teardown into. |
| `test_a_pid_that_is_not_this_monitor_is_left_alone` | A live process whose command names the script but whose recorded start time does not match is not signalled. |
| `test_a_monitor_initiated_teardown_does_not_kill_its_caller` | With `STACK_MONITOR_PID` set, the teardown leaves the monitor blocked on it alive, so the line it logs on a failed teardown stays reachable. |
| `test_stop_stack_stops_the_monitor_before_the_containers` | By the time the first container stop runs, the monitor is already gone — the ordering that keeps it from reacting to its own teardown. |
| `test_a_monitor_that_did_not_start_is_reported_as_such` | A monitor that exits immediately is reported as *not* watching, with its reason kept in the log — never `PASS`. |
| `test_start_stack_spawns_the_monitor_only_after_the_check_commits` | The monitor is spawned only after the live check passes, so a failed startup leaves no watcher; `MONITOR_DISABLE=1` leaves none either. |
| `test_recovery_is_checked_even_when_the_signature_returns_to_normal` | Internal tunnel recovery still triggers a check when container timestamps did not change. |
| `test_rate_limited_recovery_stays_pending` | A recovery check is retained until the rate limit permits it. |
| `test_changes_during_later_verification_are_checked_again` | A restart during a later check cannot become an unverified baseline. |
| `test_failed_degraded_teardown_keeps_retrying` | The prolonged-degradation path survives teardown failure and retries. |
| `test_each_partial_removal_is_degraded_until_teardown` | Removing each service independently cannot make the monitor abandon the remaining containers. |
| `test_monitor_state_is_private_and_outside_container_mounts` | Monitor state has restricted modes, is absent from container mounts, and ignores a planted legacy rotation link. |
| `test_monitor_rejects_linked_state_without_touching_targets` | Linked directories/logs/locks/PID files and hard-linked logs are rejected without modifying external targets. |
| `test_log_rotation_never_uses_a_planted_temporary_link` | Rotation bounds a large single-line log and does not touch a planted temporary-path symlink. |

The suite fakes container operations and external requests and builds all of
its own dotenv and catalog fixtures. No Podman machine, external network, or
tunnel is needed. The HTTP timeout regression uses a real curl against an
ephemeral loopback listener which accepts connections but sends no response.

`tests/test_review_fixes.py` additionally covers concurrent launch before PID
records are initialized, replacing the monitor across mode changes, pending
verification after route reversals, stopped-service recovery, teardown with
unusable logs, failed label sweeps, bounded HTTP probes, resolved bind mounts,
dotenv parsing, and independent MMDB integer/boolean byte fixtures.

The monitor lifecycle tests use real local processes and `ps` to verify
process identity and shutdown ordering. Run them in an environment that
permits process inspection and signalling of their child processes; a sandbox
that denies `ps` can produce failures despite the network commands being faked.

`-t .` does not work here — `tests/` has no `__init__.py`, so
`unittest discover -s tests -t .` fails with `Start directory is not
importable`.

## 3. Live check

```sh
./check-connection.sh
```

Checks and informational lookups, in the order they run:

1. Effective Podman execution is rootless.
2. All three containers exist.
3. The Gluetun switch triple maps to a known mode (and matches `VPN_MODE` if set).
4. All three containers report running.
5. Gluetun reports healthy.
6. The published-port set is exactly `8080/tcp -> 127.0.0.1:8080`.
7. An unauthenticated request from the Mac to the Web UI answers `403`.
8. The namespace has no IPv6 route reaching global unicast space; if it has one,
   an IPv6-only probe must produce an IPv6 address or the result is inconclusive.
9. The in-namespace public IP differs from the Mac's public IP, both being IPv4 literals.
10. The exit address is identified against Gluetun's Proton catalog — *reported*, never asserted.
11. qBittorrent's `current_network_interface` is `tun0` and its listen port is a positive integer.
12. That listen port is *observed* bound on tun0's address inside the namespace — not `0.0.0.0`, not the bridge address.
13. Random-port selection and UPnP are off, peer encryption is required, and automatic tracker addition is enabled with 1–200 trackers.
14. In port-forwarding mode, the listen port equals Proton's forwarded port.

Assertion 9 is an equality test, so it only means something while both sides are
the same address family. The host lookup is pinned with `curl -4`, and both
answers must parse as IPv4 literals — the container side cannot be pinned by a
flag, because busybox `wget` has no `-4`. If `IP_CHECK_URL` ever answers with
anything else (ipify gains an `AAAA` record, or an operator points it at a
dual-stack service), a dual-stack Mac would return its IPv6 address against the
container's IPv4 one, an equality that can never match — the leak backstop would
silently degrade to always-pass. That case reports exit `2` instead.

Assertion 8 inspects the routes separately from the external probe. It reads
*every* IPv6 route rather than `show default`, and treats any route whose prefix
overlaps global unicast space (`2000::/3`) as a possible path out — a
per-prefix route carries traffic off the machine with no default entry present,
and `show default` prints nothing for it, which is indistinguishable from the
normal passing state. A route line the parser cannot read reports exit `2` for
the same reason: dropping it would produce the same empty result as having no
route at all. Link-local and ULA routes are not a path out and do not trigger
the probe; a plain Podman container already carries `fe80::/64` on `eth0`. When
such a route does exist, Proton's WireGuard tunnel cannot be carrying it, so an
IPv6 address returned by the IPv6-only service is a [leak
verdict](./architecture.md#leak-shutdown). A probe failure or a body that is not
an IPv6 address says nothing conclusive and reports exit `2`; neither can be
mistaken for route absence. Set `IPV6_CHECK_URL=` to skip the assertion entirely.

It runs *before* assertion 9 on purpose, and the two are not as independent as
they look. Busybox `wget` prefers IPv6, so the same route that gives the
namespace a path out is what makes the container answer the IPv4 probe with an
IPv6 address — which assertion 9 correctly refuses to compare, exiting `2`.
Ordered the other way, a live IPv6 leak would report an unmade check and tear
nothing down.

Assertion 12 exists because assertion 11 cannot do its job alone.
`current_network_interface` is what qBittorrent was *told* to bind, not what
libtorrent actually bound, and the two come apart exactly when it matters: when
the named interface is missing as the session starts — `tun0` recreated by a
reconnect, or a restart racing Gluetun. Deleting `tun0` and restarting
qBittorrent on the pinned image leaves the preference reading `tun0` with
`listen_port` intact and **no listening socket at all**; libtorrent builds that
fall back to binding every interface produce the same intact preference over an
`0.0.0.0` socket. The preference reads `PASS` in both.

So the checker reads the listening sockets out of `/proc/net/tcp` and
`/proc/net/tcp6` in the namespace — Gluetun ships `ip` but no `ss` — and
requires at least one listener on that port with every listener sitting on an
address `tun0` actually holds. Both families count: libtorrent binds the
interface's link-local IPv6 alongside its IPv4, so a check that collected only
`inet` addresses would fail a healthy stack on its own `fe80::` socket.

Both tables are read in one `exec`, with the existence test for `/proc/net/tcp6`
running inside the namespace. A kernel with IPv6 compiled out has no socket that
could disagree with the IPv4 ones; a read that did not happen would hide a `::`
wildcard bind behind the same empty result, and taking the second for the first
turns an unmade sub-check into a pass. A failed read reports exit `2`.

A binding fault is not itself a leak — the firewall still blocks `eth0` egress
— so it fails as a verdict about the stack rather than tearing it down. Note
the limit: the listen socket is an observable proxy for the binding, being what
peers connect *to*. Outgoing sockets cannot be pinned this cheaply.

`not-listening` and `no-tunnel-interface` are re-observed twice more before they
become that verdict (`LISTEN_RECHECK_SECONDS` apart). `tun0` is recreated on
every Gluetun reconnect and libtorrent re-binds a moment later, and under the
stack monitor a verdict tears the whole stack down — a heavy answer to a socket
that is one second from existing, and to the *absence* of traffic. A listener on
the wrong interface is never retried: that one is already the answer.

Assertion 10 is the only positive statement in the list — "the traffic leaves
through Proton", where assertion 9 can only say "it does not leave through the
Mac". It never fails the check, because a miss is not evidence of a leak: the
catalog records the addresses Gluetun connects *to*, which need not be the
address it exits from, and a server added after Gluetun last wrote the catalog
is simply absent from it. When the server *is* identified, its country is
compared against `SERVER_COUNTRIES` and a mismatch is warned about — except in
Secure Core, where the matched server is the entry hop and a different country
is the normal case.

Assertion 7 guards the one thing the stack cannot enforce itself. qBittorrent
grants unauthenticated admin access to any client whose source address is
loopback — which is exactly what Gluetun's port-forward hook and the tracker
synchronizer rely on. Podman gives host connections a bridge address instead, so
the Mac still needs the password. If a Podman change ever preserved the host
loopback address, every local process would silently gain admin API access,
including the preference that runs an external program on torrent completion.

The report at the end:

```
VPN exit IP:       203.0.113.7
Proton server:     CH#12 (Switzerland)   # only when the catalog lists the address
Approx. location:  Zurich, Switzerland [47.37, 8.55] (DB-IP Lite)
Host public IP:    198.51.100.4          # only with SHOW_IPS=1
```

The location line is `city, subdivision, country [lat, lon]` with repeated names
collapsed — a city and canton that share a name appear once.

GeoIP is an estimate — VPN endpoints are commonly registered to a provider or a
nearby network location. When the database is missing or has no entry, the
location line says so instead of failing the check.

### Exit codes

The table lives in [Commands](./commands.md#check-connectionsh). What matters
here is why there are five of them rather than two.

The `1`/`2` distinction is the point. A Mac with no network path to the IP
service says nothing about where the container's traffic is going — so it must
not read as a verdict, must not stop the stack, and must not be reported as a
failure of the stack itself. Examples that produce `2` include an unanswered
Web UI probe, a failed Podman info/list/inspect operation, an unreadable
qBittorrent API response or forwarded-port status, an unavailable public-IP
lookup, a public-IP answer that is not an IPv4 literal, failure to inspect the IPv6 routes or to read one of the route
lines, an IPv6 probe that fails or returns an unexpected body, or namespace
address and socket tables that could not be read. Every check that *did* run had
to pass to get that far.

Note which side of the line the binding observation falls on. A listen port
bound somewhere other than `tun0` is exit `1`, not `2`: the tables were read and
they answered. What they answered is a verdict about the stack.

`start-stack.sh` retries both `1` and `2` until its deadline and then reports
which of the two it ended on. It aborts immediately on `3` or `4`, because the
checker has already stopped everything and retrying would only wait out the
deadline against dead containers.

Only a positive match triggers the [leak
shutdown](./architecture.md#leak-shutdown). Note the corollary: if the Mac
itself is on the same VPN as the stack, the two addresses legitimately match and
the stack will be stopped. That is the intended fail-closed direction —
disconnect the Mac's VPN before running the comparison. The IPv4-family check in
assertion 9 is what keeps that corollary alive: across families the two
addresses could never match, and both the backstop and the corollary would
quietly become always-pass.

This is not a substitute for a dedicated DNS leak test.

## 4. Manual spot checks

```sh
# The only published port, and nothing else
./stack-compose.sh ps

# Unauthenticated Web UI access must be refused from the host
curl -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/api/v2/app/version   # 403

# Proton's forwarded port (port-forwarding mode only)
./stack-compose.sh exec gluetun cat /tmp/gluetun/forwarded_port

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
it from reacting to the normal teardown sequence. No fourth
container is involved: the monitor is a host-side process, which keeps
[the namespace invariant](./architecture.md#the-shape-of-it) intact.

It begins with a fresh live check and accepts its first signature only if it did
not change during that check. `start-stack.sh` reports the monitor as watching
only after that handoff completes. Afterward it polls local signatures every
20 seconds by default: a container restart, Gluetun health transition,
published-port change, or Mac default-route change schedules the full
[live check](#3-live-check). Changes between observations can be missed; this
is not a continuous packet inspection or a guarantee of immediate detection.
Once the handoff is complete, steady state sends no packets. A jittered backstop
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
| degraded (a service missing/stopped, or Gluetun unhealthy) for `MONITOR_UNHEALTHY_GRACE_SECONDS` | alert and teardown via `stop-stack.sh --timeout 0`; keep monitoring and retry if teardown fails |
| containers' state unreadable (Compose or `inspect` failed) | retry on the next tick; alert once after `MONITOR_MAX_CONSECUTIVE_UNKNOWN` in a row — **never** a teardown, and never an exit |
| all three project containers gone (empty listings, not failed ones) | the monitor exits quietly |

Three design notes. While degraded the checker is *never* run: its own running
and health assertions would fail and read as a verdict about the stack, tearing
down a restart that might have recovered seconds later. An unmade check never
escalates: exit `2` means the comparison was not made, which is the `1`/`2`
distinction applied to continuous operation. And the same distinction applies to
the monitor's *own* observations — an engine it cannot read is neither a
degraded stack nor an absent project, because a Podman machine restarting or a
Mac waking up says nothing about where traffic is going. Read as degradation it
would tear down a healthy stack; read as absence it would exit and leave a
running stack unwatched.

The log lives in `.monitor/monitor.log`, re-bounded every tick and kept
across runs — including across the teardown it may be recording the reason for.
The directory is mode `700`, its files mode `600`, and no VPN container mounts
it. Log access rejects links, and rotation uses the same file without opening
a temporary pathname. Observed events survive rate limiting and inconclusive
checks, even when the signature returns to its old value. They remain pending
until a stable check succeeds.
Set `MONITOR_DISABLE=1` to start the stack without it. Knobs:
[Configuration](./configuration.md#monitor-stacksh).

`start-stack.sh` confirms both that the monitor holds its lock and that it wrote
its readiness marker after a stable initial check. It waits up to 45 seconds,
separately from `STARTUP_TIMEOUT_SECONDS`. If handoff does not finish, startup warns
and keeps the monitor log's reason; a lock alone is not evidence of continuous
verification.
