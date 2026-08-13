# Verification

Four layers, cheapest first. The first two need no VPN and create nothing.

| Layer | Command | Needs |
| --- | --- | --- |
| [Static preflight](#1-static-preflight-no-containers) | `CHECK_ONLY=1 ./start-stack.sh` | A reachable Podman connection |
| [Offline test suite](#2-offline-test-suite) | `python3 -m unittest discover -s tests` | Nothing (fakes `podman`/`curl`/`date`) |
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

Run from the project root. Six tests, each pinning one fixed security
regression:

| Test | Pins |
| --- | --- |
| `test_catalog_country_names_cannot_inject_dotenv_syntax` | A hostile country label in Gluetun's catalog cannot inject dotenv syntax into `.env`. Rejects newlines, `=`, commas, `${…}`, `#`, leading spaces, and non-ASCII. |
| `test_compose_wrapper_pins_project_inputs_and_drops_controls` | With all six `COMPOSE_*` variables poisoned, the wrapper still invokes the exact pinned project, file, and env-file, and the child sees none of the six. |
| `test_connection_checker_bypasses_host_curl_configuration` | Both curl calls pass `--disable` and `--noproxy '*'`, so a host `.curlrc` or proxy cannot alter the IP comparison. |
| `test_connection_checker_rejects_any_extra_published_port` | An extra published port fails the check — and does so *before* any curl runs. |
| `test_geoip_expansion_limit_prevents_installation` | A gzip bomb aborts at the decompression limit, installs nothing, and the download used HTTPS-only with a size cap. |
| `test_failed_startup_rolls_back_the_project` | A failing connection check rolls the project back rather than leaving it running. |

The suite fakes `podman`, `curl`, and `date` on `PATH`, so it needs no Podman
machine, no network, and no tunnel. It does read `.env` and
`state/servers/protonvpn.json`, both git-ignored, so **it does not pass on a
fresh clone** until `./start-stack.sh` has run once.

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
9. qBittorrent is bound to `tun0` with a positive integer listen port, random port and UPnP off, encryption required, and automatic tracker addition enabled with 1–200 trackers.
10. In port-forwarding mode, the listen port equals Proton's forwarded port.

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
failure of the stack itself. Three situations produce `2`: the Web UI probe
returned no HTTP status, the host IP lookup came back empty, or the in-namespace
IP lookup came back empty. Every check that *did* run had to pass to get that
far.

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
