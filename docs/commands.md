# Commands

Every entry point in the repository. All paths are relative to the project root;
the scripts resolve their own directory, but Compose operations expect `.env` to
be present.

| Command | Use it when |
| --- | --- |
| [`./start-stack.sh`](#start-stacksh) | Bring the stack up and prove it works. |
| [`./check-connection.sh`](#check-connectionsh) | Verify a stack that is already running. |
| [`./monitor-stack.sh`](#monitor-stacksh) | Watch for changes after startup; normally launched automatically. |
| [`./stop-stack.sh`](#stop-stacksh) | Tear the stack down and prove it is gone. |
| [`./update-geoip.sh`](#update-geoipsh) | Refresh the local GeoIP database. |
| [`./stack-compose.sh`](#stack-composesh) | Any other Compose operation — logs, ps, pull, exec. |
| [`python3 -m unittest discover -s tests`](#tests) | Run the security regression suite. |
| [`ruff check .` / `shellcheck`](#linting) | Lint the Python helpers and the shell scripts. |

Internal helpers and sourced files are listed under [Not commands](#not-commands).

## `start-stack.sh`

```
Usage: start-stack.sh [--interactive] [--runtime docker --context NAME | --runtime podman [--connection NAME]]
```

Validates the host and configuration, starts Compose, waits for Gluetun to
become healthy, then runs `check-connection.sh` until it passes. Startup is
[transactional](./architecture.md#transactional-startup): anything short of a
passing check tears the project back down.

Before creating anything it also refuses country lists that offer no server in
the selected mode (once Gluetun's catalog exists) and, on a fresh start, a
`127.0.0.1:8080` that another program already holds.

| Flag | Meaning |
| --- | --- |
| `--runtime podman` / `--runtime docker` | Select the local engine; omitted uses the saved target, otherwise legacy Podman. |
| `--connection NAME` | Select a rootless Podman machine connection; defaults to `podman-machine-default` when `--runtime podman` is given. |
| `--context NAME` | Select a local Linux Docker context, such as `colima` or `desktop-linux`; required with `--runtime docker`. |
| `--interactive` | Pick the VPN mode and exit countries from a terminal menu. May be given only once. Requires a TTY, and requires one plain run first so Gluetun has written `state/servers/protonvpn.json`. |
| `-h`, `--help` | Print usage and exit `0`. |

Environment knobs: `VPN_MODE`, `SERVER_COUNTRIES`, `QBT_UNFORWARDED_PORT`,
`STARTUP_TIMEOUT_SECONDS`, `CHECK_ONLY`, `MONITOR_DISABLE`, and the other
`MONITOR_*` settings — see
[Configuration](./configuration.md#start-stacksh).

| Exit | Meaning |
| --- | --- |
| `0` | Stack passed startup verification; monitor handoff may still have warned. Also `--help`, and `CHECK_ONLY=1`. |
| `1` | Validation failed. If the startup transaction had opened, rollback was attempted; inspect any teardown errors. |
| `129` / `130` / `143` | Interrupted (`SIGHUP`/`SIGINT`/`SIGTERM`). |
| other | An engine or Compose command failed and its status propagated — `125` from Podman, for instance. Rollback is attempted if the startup transaction had opened. |

```sh
./start-stack.sh
./start-stack.sh --interactive                        # change mode and countries
VPN_MODE=secure-core ./start-stack.sh                 # recorded in .env
SERVER_COUNTRIES='Switzerland,Chile' ./start-stack.sh # this run only, not recorded
CHECK_ONLY=1 ./start-stack.sh                         # validate only; create nothing
CHECK_ONLY=1 ./start-stack.sh --runtime docker --context colima
./start-stack.sh --runtime docker --context desktop-linux
```

Runtime selection is saved separately from `.env` in ignored `.runtime.json`
just before real creation and retained after stop. `CHECK_ONLY` validates the
candidate without saving it. To switch, the prior target must be reachable,
with no project containers (running or stopped) and no monitor/checker. See
[Changing runtimes](./getting-started.md#changing-runtimes).

## `check-connection.sh`

```
./check-connection.sh
```

Takes **no arguments** and has no `--help`; everything is environment-driven.
Runs the documented live checks and informational lookups, and reports the VPN exit
address. The leak comparison has two baselines: the Mac's public address and the
container VM's own public address, fetched outside the tunnel by a throwaway
container on the selected engine's default network. An exit address equal to
either stops the stack. See [Verification](./verification.md#3-live-check) for
the full assertion list.

Environment knobs: `IP_CHECK_URL`, `IPV6_CHECK_URL`, `SHOW_IPS`,
`GEOIP_DB_PATH`, `PROTON_CATALOG_PATH`, `LISTEN_RECHECK_SECONDS`, `VPN_MODE` —
see [Configuration](./configuration.md#check-connectionsh). `IP_CHECK_URL` is
also read from `.env` when the environment is silent about it. Both URLs must
be `https://`.

| Exit | Meaning | Stack touched? |
| --- | --- | --- |
| `0` | Every check passed. | no |
| `1` | **Failed check** — an observed state violates an assertion. | no |
| `2` | **Unmade check** — it could not be run, so there is no verdict. | no |
| `3` | Leak detected (exit address equals the Mac's or the container VM's public address, or IPv6 reached outside the tunnel); every service stopped. | yes |
| `4` | Leak detected; at least one container could not be stopped. | yes |
| `5` | **Not ready** — fail-closed or mid-transition (qBittorrent parked on `lo`, forwarded port not yet applied, `tun0` missing, a container restarting). No verdict. | no |

The `1` / `2` / `5` split is the least obvious thing in this repo — read
[Exit codes](./verification.md#exit-codes) before acting on any of them.

```sh
./check-connection.sh
SHOW_IPS=1 ./check-connection.sh                 # also print the Mac's and the container VM's public IPs
VPN_MODE=secure-core ./check-connection.sh       # assert the running mode
IPV6_CHECK_URL= ./check-connection.sh            # skip the IPv6 egress assertion
```

## `monitor-stack.sh`

```
Not normally invoked by hand — start-stack.sh spawns it after the live check
passes, and stop-stack.sh stops it before the first container goes down.
```

The event-driven watch over a verified stack. It first runs a fresh live check
and accepts a signature only if it stayed stable throughout the check; it is silent and
packet-free after that handoff until a locally observable change (container
restart, health transition, published-port change, or Mac default route) or a
jittered daily backstop. Exit `1` or `4` tears the stack down; exit `5` is
re-checked and only torn down once it outlasts
`MONITOR_UNHEALTHY_GRACE_SECONDS`; exit `2` and unexpected checker errors remain
unmade checks, never teardowns.

Every teardown (exit `1`, exit `4`, and a not-ready or degraded stack outliving
its grace window) first stops the project's containers immediately, with a zero
stop timeout and outside the lifecycle lock, so an operator's `restart`, `pull`,
`up`, or interactive `exec` that holds the lock cannot delay it. It then runs
`./stop-stack.sh --timeout 0` for the ordered, verified removal, and retries
later if `stop-stack.sh` cannot run.
See [Verification](./verification.md#5-continuous-watch) for the response matrix.

| Exit | Meaning |
| --- | --- |
| `0` | All three project containers are gone (empty listings, not failed ones), another monitor already holds the lock, or `MONITOR_MAX_TICKS` was reached. |
| `1` | A verdict, a prolonged not-ready state, or prolonged degradation tore the stack down, or monitor setup/configuration failed. Read the log to distinguish them. |
| `130` / `143` | Interrupted by `SIGHUP`/`SIGINT`, or stopped by `SIGTERM`, respectively. |

A state it cannot read — Compose or engine inspect failing — is neither of
those: it is retried on the next tick and alerted about after
`MONITOR_MAX_CONSECUTIVE_UNKNOWN`, but it never tears the stack down and never
exits.

Log: `.monitor/monitor.log` (re-bounded every tick, kept across runs —
including across the teardown it records the reason for). Knobs:
[Configuration](./configuration.md#monitor-stacksh).

Recovery stays pending through rate limiting or an inconclusive check. One
missing service is degradation, not complete teardown, and a failed teardown
keeps the monitor retrying. `.monitor/` is private and never mounted into the
VPN containers; the log is opened by `monitor-files.py` without following links.

## `stop-stack.sh`

```
Usage: stop-stack.sh [--timeout SECONDS] [--runtime docker --context NAME | --runtime podman [--connection NAME]]
  --timeout SECONDS  graceful window per service, overriding the
                     stop_grace_period in compose.yaml
  --runtime ...      only when .runtime.json is missing: the target the
                     stack was started on; must match a saved record
```

Stops the [stack monitor](#monitor-stacksh) first, then the services in reverse
dependency order (`trackers-sync` → `qbittorrent` → `gluetun`), removes the
project, and verifies the containers and the published port are gone. A leftover
project network is only warned about — an empty network carries no traffic — so
it does not affect the exit status. Safe to run against an already stopped stack.
Before removal, it prints the last log lines of any service that exited
uncleanly, including one already stopped beforehand (for example by the
monitor's immediate stop), because Compose removal deletes those logs.

An unavailable label sweep or inconclusive port probe fails verification instead
of reporting the stack as verified. Each HTTP attempt has a five-second total
timeout. Stopping does not require a writable monitor log.

A service that cannot be stopped is recorded and the remaining services are
still stopped, so one stuck container cannot leave the rest running. If Compose
cannot render the project at all — a missing or broken `.env` — the containers
are found by their Compose project and service labels instead and removed with
the selected engine's force-remove command.

It removes the monitor's lock and keeps its log. Set `STACK_MONITOR_PID` to the
pid of a monitor that is *calling* this script and it will leave that process
alone; the monitor's own teardown path does exactly that.

| Flag | Meaning |
| --- | --- |
| `--timeout N`, `--timeout=N` | Replace every service's `stop_grace_period` for this run. Whole seconds. `0` kills running services immediately and reports them unclean; already-stopped services are not killed. |
| `--runtime docker --context NAME` / `--runtime podman [--connection NAME]` | Only to replace a lost `.runtime.json`: stop the stack on this explicitly named local target. `--context` is required with `docker`; `--connection` defaults to `podman-machine-default`. Each may be given once. |
| `-h`, `--help` | Print usage and exit `0`. |

An explicit target is never saved. With no saved record, `stop-stack.sh` warns
`no saved runtime record; stopping the explicitly selected … target` and
continues. If a record exists, the explicit target must match it; otherwise the
script fails with `the explicit target differs from the saved .runtime.json;
omit --runtime to stop the saved target`. Normally omit these flags. See
[Changing runtimes](./getting-started.md#changing-runtimes).

| Exit | Meaning |
| --- | --- |
| `0` | Stopped, removed, and verified; every service exited cleanly. |
| `1` | Teardown is incomplete — something still exists or still listens. |
| `2` | Stopped and removed, but a service did not exit cleanly. |

Status `2` still means the stack is down. It separates *how* a service stopped
from *whether* it stopped. `start-stack.sh`'s rollback accepts both `0` and `2`
as success, but for a human running the script directly it is a non-zero exit
worth reading the logs over.

```sh
./stop-stack.sh
./stop-stack.sh --timeout 30
./stop-stack.sh --timeout 0     # gone now; may cost qBittorrent session state
./stop-stack.sh --runtime docker --context colima   # only if .runtime.json was lost
```

## `update-geoip.sh`

```
./update-geoip.sh
```

No arguments. Keeps `geoip/dbip-city-lite.mmdb` current: if the local database
validates and is within the age threshold it does nothing, otherwise it
downloads the current month's DB-IP City Lite release, falling back to the
previous month. Called automatically by `start-stack.sh`, where a failure is
only a warning.

Environment knobs: `GEOIP_DB_PATH`, `GEOIP_DB_MAX_AGE_DAYS`,
`GEOIP_ARCHIVE_MAX_BYTES`, `GEOIP_DATABASE_MAX_BYTES` — see
[Configuration](./configuration.md#update-geoipsh).

| Exit | Meaning |
| --- | --- |
| `0` | Database is current, was installed, or the refresh failed but a usable stale copy remains (`WARN`). |
| `1` | No valid database could be downloaded and none is usable locally. |
| `129` / `130` / `143` | Interrupted (`SIGHUP`/`SIGINT`/`SIGTERM`). |

## `stack-compose.sh`

```
./stack-compose.sh SUBCOMMAND [ARGS...]
```

The Compose boundary. It pins `COMPOSE_PROJECT_NAME=gluetun-stack`, `--project-name gluetun-stack`, the absolute
`compose.yaml` plus `compose.podman.yaml` or `compose.docker.yaml`, the
explicit `--env-file`, `COMPOSE_IGNORE_ORPHANS=false`, and `COMPOSE_REMOVE_ORPHANS=false`, and clears `COMPOSE_FILE`,
`COMPOSE_PROFILES`, `COMPOSE_ENV_FILES`,
`COMPOSE_DISABLE_ENV_FILE`, `COMPOSE_PATH_SEPARATOR`, and
`COMPOSE_STATUS_STDOUT` from the environment
first, so no inherited or dotenv setting can redirect a lifecycle command at
another project or skip orphan checks. Every lifecycle script sources it; run it directly for
everything else.

Requires `.env` to exist (exits `1` otherwise). All other exit statuses are
the selected engine/Compose provider's, passed through unchanged. Every engine
operation is pinned to the saved context/connection and endpoint. The wrapper
prefers Docker's Compose plugin and accepts modern standalone Compose 2.20+
as fallback. Podman uses the modern standalone executable as its provider.
Docker commands that can start or resume services require Engine 28.0.0+.
Operator mutations (including `exec`) share the
permanent lifecycle lock with startup and stop. Reads such as `logs`, `ps`,
`stats`, `volumes`, and `config` do not acquire that lock. Supply the subcommand
first; leading global Compose flags are rejected because project and file
selection are fixed.

```sh
./stack-compose.sh ps
./stack-compose.sh logs --tail 100 gluetun
./stack-compose.sh logs --tail 100 qbittorrent
./stack-compose.sh logs --tail 100 trackers-sync
./stack-compose.sh config --quiet                              # validate the rendered file
./stack-compose.sh pull                                        # fetch the currently pinned images
./stack-compose.sh restart gluetun
./stack-compose.sh exec gluetun cat /tmp/gluetun/forwarded_port
./stack-compose.sh down --remove-orphans
```

Prefer `./stop-stack.sh` over `down` for ordinary teardown — it stops services
in the right order and verifies the result.

## Tests

```sh
python3 -m unittest discover -s tests
PYTHONPATH=tests TEST_CONTAINER_ENGINE=docker python3 -m unittest test_checker test_lifecycle test_monitor test_compose -v
```

Run from the project root. The suite fakes container engines, `curl`, `wget`, `timeout`,
`date`, and `route` on `PATH`, so it needs no container VM, external network,
or tunnel. All configuration and catalog fixtures are disposable. Process tests
require local process inspection; a few tests use ephemeral loopback ports. CI
runs it on macOS for every push and pull request.

`python3 -m unittest discover -s tests -t .` does **not** work: `tests/` has no
`__init__.py`, so unittest rejects it as a top-level start directory.

See [Verification](./verification.md#2-offline-test-suite) for what each test
pins.

## Linting

```sh
ruff check .                                        # config in ruff.toml
shellcheck -s sh ./*.sh lib/*.sh qbittorrent/sync-trackers.sh
```

Pass the whole script set to `shellcheck` in one invocation, so the sourced
helpers in `lib/` resolve.

## Not commands

| File | What it actually is |
| --- | --- |
| `lib/container-runtime.sh` | Pinned engine operations, saved target selection, and lifecycle locking. |
| `lib/stack_helpers.py` | Every parser and rule table the shell scripts share, as subcommands: compose settings, the managed `.env` block, the dotenv reader, country grammar and catalog checks, the qBittorrent settings table, route/socket parsers, GeoIP download support. |
| `lib/vpn-mode.sh` | A sourced table mapping mode names to the three Gluetun switches. Sourced by `start-stack.sh` and `check-connection.sh`. |
| `lib/monitor-lock.sh` | The sourced stack-monitor lock: where it lives, how a monitor claims it, and whether a recorded pid is still that monitor. Used by `monitor-stack.sh`, `start-stack.sh`, and `stop-stack.sh`. |
| `lib/monitor-files.py` | Internal helper for the OS process lock, private state checks, safe log opening, and rotation. Invoked by the lifecycle scripts. |
| `lib/select-countries.py` | The curses country picker, spawned by `start-stack.sh --interactive`. |
| `lib/geoip-lookup.py` | A stdlib MMDB reader called by `check-connection.sh` and `update-geoip.sh`. |
| `qbittorrent/sync-trackers.sh` | The `trackers-sync` container entrypoint, bind-mounted read-only. It loops forever; do not run it on the host. |
| `contrib/launchd/` | An optional launch agent that starts the monitor at login; see [Maintenance](./maintenance.md#monitor-at-login). |
