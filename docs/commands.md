# Commands

Reference for the six scripts you run: their options, the settings they read, and what each exit status means.

Read this if you need a flag, an exit code or an example. Looking for defaults and valid values? See [Configuration](configuration.md). Terms are in the [glossary](README.md#glossary).

## Conventions

- Run the scripts from anywhere; relative paths in settings resolve against the project folder, where the examples assume you are.
- `CHECK_ONLY`, `SHOW_IPS` and `MONITOR_DISABLE` accept only `0`, `1`, or empty; other values such as `CHECK_ONLY=true` are refused.
- Exit status `129`, `130` or `143` means a SIGHUP, SIGINT (Ctrl-C) or SIGTERM ended the command. `stop-stack.sh` does not catch signals: if you interrupt it, run it again.
- Settings you give `./start-stack.sh` also apply to its live checks and to the monitor it launches, for the monitor's whole lifetime. For example, `IPV6_CHECK_URL= ./start-stack.sh` turns off the IPv6 check until the next start.

## `start-stack.sh`

Checks your setup, starts the stack with any new VPN mode or country list, and runs the live check. A start only counts once the live check passes; otherwise everything is rolled back.

**Synopsis:** `Usage: start-stack.sh [--interactive] [--runtime docker --context NAME | --runtime podman [--connection NAME]]`

**Options**

- `--interactive`: pick the mode and countries from a menu. Needs a terminal and Gluetun's server list from an earlier start.
- `--runtime docker --context NAME`: use and save the local Docker context NAME, such as `colima` or `desktop-linux`.
- `--runtime podman [--connection NAME]`: use and save a rootless Podman machine connection; NAME defaults to `podman-machine-default`.
- `-h`, `--help`: print the usage line and exit `0`.

**Environment:** `VPN_MODE`, `SERVER_COUNTRIES`, `QBT_UNFORWARDED_PORT`, `STARTUP_TIMEOUT_SECONDS`, `CHECK_ONLY` and `MONITOR_DISABLE`, plus the `check-connection.sh`, `update-geoip.sh` and `MONITOR_*` settings, which it passes on. See [start-stack.sh settings](configuration.md#start-stacksh).

**Exit status**

| Code | Meaning | What to do |
| --- | --- | --- |
| `0` | Started and passed the live check. Also `--help` and a dry run. | None. After a monitor `WARN:`, see [the monitor is not running](troubleshooting.md#monitor-not-running). |
| `1` | Refused or rolled back: a failed preflight or live check, a timeout, another lifecycle operation running, an unsafe runtime switch, or port 8080 in use. Also when the monitor exits right after the start and the stack is gone or incomplete. | Find the last `FAIL:` line in [Look up a message](troubleshooting.md#look-up-a-message). |
| `129`, `130`, `143` | Interrupted. A start that was creating containers is rolled back first. | Run `./start-stack.sh` again. |
| other | An engine or Compose command failed; its status is passed through, after any rollback. | Read the error above it; see [The stack won't start](troubleshooting.md#the-stack-wont-start). |

**Examples**
```sh
./start-stack.sh                                       # start on the saved runtime
CHECK_ONLY=1 ./start-stack.sh                          # dry run: no containers, may edit .env
SERVER_COUNTRIES='Switzerland,Chile' ./start-stack.sh  # these countries for this run only
```

**Files:** `.env` ([managed block](configuration.md#the-managed-block) may be rewritten) · `.runtime.json` (saved before containers are created, not by a dry run) · `secrets/wireguard_private_key` (mode `600`, folder mode `700`) · `qbittorrent/config/qBittorrent/config/qBittorrent.conf` (installed from the seed, checked every start) · `state/servers.json` (Gluetun's server list, read for country checks and `--interactive`) · `.monitor/` (lifecycle lock, monitor log).

**See also:** [VPN modes and exit countries](vpn-modes.md) · [A verified start or a rollback](verification.md#a-verified-start-or-a-rollback)

## `check-connection.sh`

Runs the live check against the running stack and prints the VPN exit address. A leak verdict stops the stack.

**Synopsis:** `Usage: check-connection.sh`. Unknown arguments are refused with exit `2` (`UNKNOWN:`).

**Options:** `-h`, `--help`: print the usage line and exit `0`.

**Environment:** `IP_CHECK_URL`, `HOST_IP_CHECK_URL`, `IPV6_CHECK_URL`, `SHOW_IPS`, `GEOIP_DB_PATH`, `PROTON_CATALOG_PATH`, `LISTEN_RECHECK_SECONDS` and `VPN_MODE`. See [check-connection.sh settings](configuration.md#check-connectionsh).

**Exit status:** only a leak (`3` or `4`) stops containers.

| Code | Meaning | What to do |
| --- | --- | --- |
| `0` | Passed. | None. |
| `1` | Failed check (`FAIL:`): an observed state is unsafe or wrong. | [A check failed](troubleshooting.md#exit-1-fail) |
| `2` | Could not check (`UNKNOWN:`): a check could not run; no verdict. | [The check could not run](troubleshooting.md#exit-2-unknown) |
| `3` | Leak (`LEAK:`): the exit address matched your Mac's or the VM's, or IPv6 got out. Every container is already stopped. | [A leak was detected](troubleshooting.md#exit-3-4-leak) |
| `4` | Leak, but the emergency stop was incomplete. | Run `./stop-stack.sh --timeout 0` now, then see [a leak was detected](troubleshooting.md#exit-3-4-leak). |
| `5` | Not ready (`NOT READY:`): fail-closed or mid-transition, such as qBittorrent parked during a reconnect. | [The stack is not ready](troubleshooting.md#exit-5-not-ready) |
| `129`, `130`, `143` | Interrupted. No verdict. | Run it again. |

**Examples**
```sh
SHOW_IPS=1 ./check-connection.sh             # also print the Mac's and VM's public IPs
VPN_MODE=secure-core ./check-connection.sh   # also fail unless Secure Core is running
IPV6_CHECK_URL= ./check-connection.sh        # skip the IPv6 check
```

**Files:** `.env` (needed by Compose `ps`, and read for `IP_CHECK_URL` and `HOST_IP_CHECK_URL`) · `.runtime.json` (the runtime it checks) · `geoip/dbip-city-lite.mmdb` (the location line) · `state/servers.json` (Gluetun's server list, to name the exit server).

**See also:** [What the results mean](verification.md#what-the-results-mean) · [What the live check looks at](verification.md#what-the-live-check-looks-at)

## `monitor-stack.sh`

Watches a verified stack from your Mac and re-runs the live check when something changes. `./start-stack.sh` starts it in the background and `./stop-stack.sh` stops it; run it yourself only to bring back a missing monitor.

**Synopsis:** `Usage: monitor-stack.sh`. Unknown arguments are refused with exit `1` (`FAIL:`). Without `nohup` it holds your terminal and stops when you close it; use the `nohup` example.

**Options:** `-h`, `--help`: print the usage line and exit `0`.

**Environment:** the `MONITOR_*` settings, plus the `check-connection.sh` settings, which it passes to every live check. A monitor you start by hand sees only your shell's environment. See [monitor-stack.sh settings](configuration.md#monitor-stacksh).

**Exit status**

| Code | Meaning | What to do |
| --- | --- | --- |
| `0` | The project's containers are gone, or another monitor is already running. | None. |
| `1` | It stopped the stack after a failed check, a leak, or a not-ready or degraded state past the grace window. Also an invalid setting or unsafe private state. | Read the end of `.monitor/monitor.log`, then see [Monitor alerts](troubleshooting.md#monitor-alerts). |
| `129`, `130`, `143` | Stopped by a signal; `./start-stack.sh` and `./stop-stack.sh` send SIGTERM. | None, unless unexpected: see [the monitor is not running](troubleshooting.md#monitor-not-running). |

**Examples**
```sh
nohup ./monitor-stack.sh </dev/null >/dev/null 2>&1 &   # start it by hand
tail -n 20 .monitor/monitor.log                          # read its latest log lines
tail -f .monitor/monitor.log                             # follow the log
```

**Files:** `.monitor/monitor.log` (kept across runs, trimmed automatically) · `.monitor/lock/` (exists while a monitor runs; `pid` holds its process ID). `.monitor/` stays on your Mac and is never mounted into a container; see [Locks and serialization](architecture.md#locks-and-serialization).

**See also:** [Check that the monitor is running](maintenance.md#check-that-the-monitor-is-running) · [Start the monitor at login](maintenance.md#monitor-at-login)

## `stop-stack.sh`

Stops the monitor, then the three services in reverse order, removes them, and verifies that nothing is left and port 8080 is free. Safe to run on a stopped stack.

**Synopsis:** `Usage: stop-stack.sh [--timeout SECONDS] [--runtime docker --context NAME | --runtime podman [--connection NAME]]`

**Options**

- `--timeout SECONDS`, `--timeout=SECONDS`: give each service at most SECONDS, a whole number, to exit, instead of its `stop_grace_period` (30 minutes for qBittorrent). `0` kills running services at once; qBittorrent may lose session state.
- `--runtime docker --context NAME`, `--runtime podman [--connection NAME]`: only when `.runtime.json` is missing, the runtime the stack was started on. Never saved; if a record exists, it must match.
- `-h`, `--help`: print the usage text and exit `0`.

**Environment:** None.

**Exit status**

| Code | Meaning | What to do |
| --- | --- | --- |
| `0` | Stopped, removed and verified; every service exited cleanly. Also `--help`. | None. |
| `1` | Refused, or the teardown is incomplete: something still exists or answers on port 8080. | [stop-stack.sh exits 1](troubleshooting.md#stop-exit-1) |
| `2` | Stopped and removed, but a service did not exit cleanly. Usual after `--timeout 0`. | [stop-stack.sh exits 2](troubleshooting.md#stop-exit-2) |

**Examples**
```sh
./stop-stack.sh --timeout 30                        # at most 30 seconds per service
./stop-stack.sh --timeout 0                         # stop now
./stop-stack.sh --runtime docker --context colima   # only if .runtime.json is lost
```

**Files:** `.runtime.json` (read, never changed, kept after the stop) · `.env` (if Compose cannot render the project with it, containers are found by label) · `.monitor/` (lock removed, log kept).

**See also:** [Switch runtimes](maintenance.md#switch-runtimes) · [`.runtime.json` is missing](troubleshooting.md#saved-runtime-missing)

## `update-geoip.sh`

Keeps the local DB-IP City Lite database current. `./start-stack.sh` runs it on every start, where a failure is only a warning.

**Synopsis:** `Usage: update-geoip.sh`. Unknown arguments are refused with exit `1` (`FAIL:`).

**Options:** `-h`, `--help`: print the usage line and exit `0`.

**Environment:** `GEOIP_DB_PATH`, `GEOIP_DB_MAX_AGE_DAYS`, `GEOIP_ARCHIVE_MAX_BYTES` and `GEOIP_DATABASE_MAX_BYTES`. See [update-geoip.sh settings](configuration.md#update-geoipsh).

**Exit status**

| Code | Meaning | What to do |
| --- | --- | --- |
| `0` | Current or freshly installed, or the download failed but a usable older copy remains (`WARN:`). | None. |
| `1` | No valid database could be downloaded and none is usable locally, or a setting is invalid. | Read the `FAIL:` line in [Look up a message](troubleshooting.md#look-up-a-message). The stack still runs, without the location line. |
| `129`, `130`, `143` | Interrupted; the partial download is removed. | Run it again. |

**Examples**
```sh
./update-geoip.sh                            # download only if the copy is over 35 days old
GEOIP_DB_MAX_AGE_DAYS=0 ./update-geoip.sh    # force a fresh download
```

**Files:** `geoip/dbip-city-lite.mmdb`, or the path in `GEOIP_DB_PATH`.

**See also:** [Refresh the GeoIP database](maintenance.md#refresh-the-geoip-database)

## `stack-compose.sh`

Runs a Docker Compose command, such as `logs` or `ps`, against this project on the saved runtime, with the project name and Compose files fixed.

**Synopsis:** `Usage: stack-compose.sh SUBCOMMAND [ARGS...]`. Put the subcommand first; leading Compose flags are refused.

- Read-only subcommands skip the lifecycle lock and run even during a start or stop: `config`, `ps`, `logs`, `images`, `ls`, `version`, `help`, `top`, `port`, `events`, `stats`, `volumes`.
- Other subcommands, such as `pull` or `exec`, take the lifecycle lock and are refused while another lifecycle operation runs. On Docker, all but `down`, `stop`, `rm`, `kill`, `pause` and `pull` need Docker Engine 28 or newer.
- To stop the stack, use `./stop-stack.sh`, not `down`: it stops the services in order and verifies the result.

**Options:** `-h`, `--help`: print the usage and a note, then exit `0`. Everything else goes to Compose unchanged.

**Environment:** None of its own. It ignores `DOCKER_HOST`, `DOCKER_CONTEXT` and the `CONTAINER_*` variables, and clears six `COMPOSE_*` variables. See [Runtime selection](configuration.md#runtime-selection).

**Exit status**

| Code | Meaning | What to do |
| --- | --- | --- |
| `0` | Compose succeeded, or `--help`. | None. |
| `1` | Refused: no subcommand, a leading flag, another lifecycle operation running, an unreachable or unsafe runtime, an old Docker Engine, no supported Compose, or no `.env`. Compose can also return `1`. | Read the `FAIL:`, `Runtime:` or `stack-helpers:` line in [Look up a message](troubleshooting.md#look-up-a-message). |
| `2` | The saved context or connection now points to another endpoint, or the Podman machine's `Rootful` setting changed. | Restore the saved context or connection and retry; see [Podman socket forwarding](troubleshooting.md#podman-socket-forwarding). |
| other | Compose's own exit status, passed through. | Read Compose's message above it. |

**Examples**
```sh
./stack-compose.sh logs -f gluetun      # follow Gluetun's log, such as during a start
./stack-compose.sh logs qbittorrent     # find the temporary Web UI password
./stack-compose.sh pull                 # fetch the pinned images
```

**Files:** `.env` (required, passed with `--env-file`) · `compose.yaml` plus `compose.docker.yaml` or `compose.podman.yaml`, chosen by the saved runtime · `.runtime.json` (the saved runtime).

**See also:** [Why `stack-compose.sh` exists](architecture.md#why-stack-composesh-exists)

## See also

[Configuration](configuration.md) · [Troubleshooting](troubleshooting.md): fixes by exit code and message · [How it stays safe](verification.md)
