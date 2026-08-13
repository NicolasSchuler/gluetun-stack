# Verification

Four layers, cheapest first. The first two need no VPN and create nothing.

| Layer | Command | Needs |
| --- | --- | --- |
| [Static preflight](#1-static-preflight-no-containers) | `CHECK_ONLY=1 ./start-stack.sh` | A reachable Podman connection |
| [Offline test suite](#2-offline-test-suite) | `python3 -m unittest discover -s tests` | Nothing (fakes `podman`/`curl`/`wget`/`timeout`/`date`) |
| [Live check](#3-live-check) | `./check-connection.sh` | A running stack |
| [Manual spot checks](#4-manual-spot-checks) | see below | A running stack |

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
configuration. It rewrites `.env` only if you pass a `VPN_MODE` that differs
from what is already in effect.

## 2. Offline test suite

```sh
python3 -m unittest discover -s tests
# or
python3 tests/test_security_regressions.py
```

Run from the project root. Twenty-eight tests in five groups, each pinning one
fixed regression or one property that must not silently change.

### Stack and checker regressions

| Test | Pins |
| --- | --- |
| `test_catalog_country_names_cannot_inject_dotenv_syntax` | A hostile country label in Gluetun's catalog cannot inject dotenv syntax into `.env`. Rejects newlines, `=`, commas, `${…}`, `#`, leading spaces, and non-ASCII. |
| `test_compose_wrapper_pins_project_inputs_and_drops_controls` | With all six `COMPOSE_*` variables poisoned, the wrapper still invokes the exact pinned project, file, and env-file, and the child sees none of the six. |
| `test_connection_checker_bypasses_host_curl_configuration` | Both curl calls pass `--disable` and `--noproxy '*'`, so a host `.curlrc` or proxy cannot alter the IP comparison. |
| `test_connection_checker_rejects_any_extra_published_port` | An extra published port fails the check — and does so *before* any curl runs. |
| `test_matching_public_address_stops_every_container` | A matching public address stops all three containers with `--time 0`, in reverse dependency order, and removes the project. Exit `3`. |
| `test_ipv6_egress_stops_every_container` | An answer over IPv6 is treated the same way: the tunnel carries no IPv6, so reaching the IPv6 internet is reaching it outside the tunnel. |
| `test_absent_ipv6_path_passes` | The normal case — no IPv6 default route — passes rather than reporting an unmade check. |
| `test_failed_ipv6_probe_is_not_route_absence` | With an IPv6 default route present, a failed external probe reports exit `2` and stops nothing; it cannot be mistaken for route absence. |
| `test_unexpected_ipv6_body_is_not_a_verdict` | A non-address answer over some other family reports exit `2` and stops nothing. |
| `test_exit_address_is_identified_against_the_proton_catalog` | A catalogued exit address is named in both the assertion output and the report. |
| `test_unlisted_exit_address_is_reported_without_failing` | An exit address the catalog does not list is reported and still passes — it is not evidence of a leak. |
| `test_geoip_expansion_limit_prevents_installation` | A gzip bomb aborts at the decompression limit, installs nothing, and the download used HTTPS-only with a size cap. |
| `test_failed_startup_rolls_back_the_project` | A failing connection check rolls the project back rather than leaving it running. |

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

The suite fakes `podman`, `curl`, `wget`, `timeout`, and `date` on `PATH`, so it
needs no Podman machine, no network, and no tunnel. Two of the tests still read
`.env` and `state/servers/protonvpn.json`, both git-ignored, so **that pair does
not pass on a fresh clone** until `cp .env.example .env` and one
`./start-stack.sh` run. Everything added since builds its own fixtures.

`-t .` does not work here — `tests/` has no `__init__.py`, so
`unittest discover -s tests -t .` fails with `Start directory is not
importable`.

## 3. Live check

```sh
./check-connection.sh
```

Assertions, in the order they run:

1. Effective Podman execution is rootless.
2. All three containers exist.
3. The Gluetun switch triple maps to a known mode (and matches `VPN_MODE` if set).
4. All three containers report running.
5. Gluetun reports healthy.
6. The published-port set is exactly `8080/tcp -> 127.0.0.1:8080`.
7. An unauthenticated request from the Mac to the Web UI answers `403`.
8. The in-namespace public IP differs from the Mac's public IP.
9. The namespace has no IPv6 default route out; if it does, an IPv6-only probe
   must produce an IPv6 address or the result is inconclusive.
10. The exit address is identified against Gluetun's Proton catalog — *reported*, never asserted.
11. qBittorrent is bound to `tun0` with a positive integer listen port, random port and UPnP off, encryption required, and automatic tracker addition enabled with 1–200 trackers.
12. In port-forwarding mode, the listen port equals Proton's forwarded port.

Assertion 9 inspects the IPv6 default route separately from the external probe.
No default route is the normal passing state. If a route exists, Proton's
WireGuard tunnel cannot be carrying it, so an IPv6 address returned by the
IPv6-only service is a [leak verdict](./architecture.md#leak-shutdown). A probe
failure or a body that is not an IPv6 address says nothing conclusive and
reports exit `2`; neither can be mistaken for route absence. Set
`IPV6_CHECK_URL=` to skip the assertion entirely.

Assertion 10 is the only positive statement in the list — "the traffic leaves
through Proton", where assertion 8 can only say "it does not leave through the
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
Web UI probe, an unavailable public-IP lookup, failure to inspect the IPv6
routes, or an IPv6 probe that fails or returns an unexpected body. Every check
that *did* run had to pass to get that far.

`start-stack.sh` retries both `1` and `2` until its deadline and then reports
which of the two it ended on. It aborts immediately on `3` or `4`, because the
checker has already stopped everything and retrying would only wait out the
deadline against dead containers.

Only a positive match triggers the [leak
shutdown](./architecture.md#leak-shutdown). Note the corollary: if the Mac
itself is on the same VPN as the stack, the two addresses legitimately match and
the stack will be stopped. That is the intended fail-closed direction —
disconnect the Mac's VPN before running the comparison.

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
