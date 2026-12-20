# Commands

[Docs](README.md) / **Commands** · [Settings](configuration.md) · [Troubleshooting](troubleshooting.md)

| I want to… | Use |
| --- | --- |
| Start or change the VPN | [`./start-stack.sh`](#start-stacksh) |
| Check a running stack | [`./check-connection.sh`](#check-connectionsh) |
| Stop and verify removal | [`./stop-stack.sh`](#stop-stacksh) |
| View containers or logs | [`./stack-compose.sh`](#stack-composesh) |
| Restore a missing monitor | [`./monitor-stack.sh`](#monitor-stacksh) |
| Update the location database | [`./update-geoip.sh`](#update-geoipsh) |
| Share the VPN via proxy or run a command through it | [`gluetun-stack proxy` & `run`](#shared-vpn-proxy-commands) |
| Add, list, throttle, seed-govern, repair, export, or manage torrents | [`gluetun-stack torrent`](clients.md#cli-torrent-controls-gluetun-stack-torrent) |

## Conventions

- Examples assume you’re in the project folder. The scripts also work by
  path from elsewhere. Relative settings resolve against the project folder.
- All six scripts accept `-h` or `--help` and exit `0` after printing usage.
- Run `echo "$?"` immediately after a command to see its exit code.
  Codes are specific to each command. For example, `2` means an inconclusive
  connection check or an unclean but completed stop.
- `129`, `130` and `143` mean a hangup, Ctrl-C or termination interrupted
  the command. Repeat an interrupted stop to verify removal.
- `CHECK_ONLY`, `SHOW_IPS` and `MONITOR_DISABLE` accept `1` (on), `0` or empty
  (off). Values such as `true` are refused.

## `start-stack.sh`

Start the stack and check the connection. For your first start, use the
[setup guide](getting-started.md#start-the-stack). Later starts reuse the
[saved runtime](configuration.md#runtime-selection).

```sh
./start-stack.sh
```

Running this again stops qBittorrent briefly to check its saved configuration.
If the new stack cannot pass verification, startup tries to stop and remove
it. A change to the saved VPN selection can survive a failed start.

### Start options

- `--interactive` opens the VPN mode and country menus. Requires a terminal
  and a server catalog from an earlier start.
- `--runtime docker --context NAME` selects a local Docker context, usually
  `colima` or `desktop-linux`.
- `--runtime podman [--connection NAME]` selects rootless Podman.
  The connection defaults to `podman-machine-default`.

### Startup examples

- `CHECK_ONLY=1 ./start-stack.sh` runs static checks. Local files can change.
- `./start-stack.sh --interactive` opens the VPN mode and country menus.
- `SERVER_COUNTRIES='Switzerland,Chile' ./start-stack.sh` sets countries for one start.

[Startup settings](configuration.md#start-stacksh) include the timeout,
unforwarded port and monitor switch. Settings passed to startup also reach
its live checks, GeoIP updater and the monitor it launches. The monitor
keeps those settings for its lifetime.

### Startup exit codes

| Code | Outcome |
| --- | --- |
| `0` | Live check passed, or a dry run completed. A monitor warning can still mean [monitoring is unavailable](troubleshooting.md#monitor-not-running). |
| `1` | [Start refused or failed](troubleshooting.md#the-stack-wont-start). This also covers a monitor that exited with containers missing. |
| Other | An engine or Compose error may pass through. After an interrupted or incomplete startup the script attempts [rollback](architecture.md#transactional-startup). |

The [dry run](verification.md#dry-run-what-it-checks) can install the
qBittorrent profile, update `.env` and create lock files. A real start
also saves `.runtime.json` before creating containers. Keep it after a stop.

## `check-connection.sh`

Run the [live check](verification.md#what-the-live-check-looks-at) and
report the VPN exit address. **A leak verdict triggers an emergency stop.**
For a passive container listing, use `./stack-compose.sh ps -a`.

```sh
./check-connection.sh
echo "exit $?"
```

### Manual check exit codes

| Code | What to do |
| --- | --- |
| `0` | All required checks passed. |
| `1` · `FAIL:` | [Investigate the observed failure](troubleshooting.md#exit-1-fail). The manual check leaves the stack running. |
| `2` · `UNKNOWN:` | [Restore the missing information](troubleshooting.md#exit-2-unknown) and retry. There is no verdict. |
| `3` · `LEAK:` | The stop was confirmed. [Find the cause](troubleshooting.md#exit-3-4-leak) before restarting. |
| `4` · `LEAK:` | Shutdown failed or could not be confirmed. [Finish the stop immediately](troubleshooting.md#exit-3-4-leak). |
| `5` · `NOT READY:` | [Check for missing services or a reconnect](troubleshooting.md#exit-5-not-ready). |

The [monitor reacts differently](verification.md#what-the-results-mean)
to failed and not-ready checks. Interrupting the checker leaves no verdict.
It accepts no arguments beyond help. Unknown arguments return `2`.

### Checker options

- `SHOW_IPS=1 ./check-connection.sh` also prints the public addresses of
  your Mac and VM. Keep this output private.
- `VPN_MODE=secure-core ./check-connection.sh` also requires that mode.
  It does not change modes.

The checker reads `.runtime.json` and `.env`. It uses the local GeoIP
database and `state/servers.json` for optional location and server labels.
[Checker settings](configuration.md#check-connectionsh) cover echo services,
IPv6 routes, database paths and listener retries.

## `stop-stack.sh`

Stop the monitor, `vpn-proxy` (when enabled), tracker sync, qBittorrent and
Gluetun, then remove the containers and check that published ports (`8080`
in `full` and `VPN_PROXY_PORT` when proxy is enabled) are free. You can repeat
a stop.

```sh
./stop-stack.sh
```

### Stop options

- `--timeout SECONDS` or `--timeout=SECONDS` sets a whole number of seconds
  **per service**. The default comes from each service’s grace period.
  qBittorrent can take up to 30 minutes to save its state.
- `--timeout 0` requests immediate shutdown. qBittorrent may lose unsaved
  progress. Use it when [emergency shutdown is incomplete](troubleshooting.md#exit-3-4-leak).
- If [the runtime record is missing](troubleshooting.md#saved-runtime-missing),
  supply the original `--runtime` and `--context` or `--connection` options.
  The stop never writes the record or redirects an existing one.

### Stop exit codes

| Code | Outcome |
| --- | --- |
| `0` | Stopped, removed and verified. |
| `1` | Stop refused, [incomplete or unverified](troubleshooting.md#stop-exit-1). |
| `2` | Removed, but [a service exited uncleanly](troubleshooting.md#stop-exit-2). |

If Compose cannot use `.env`, the script looks up containers by project
label. It retains `.runtime.json` and `.monitor/monitor.log`.

## `stack-compose.sh`

Use this wrapper for Compose operations. It fixes the target, project name,
environment file and runtime overlay. Put the subcommand first.
[How the wrapper works](architecture.md#why-stack-composesh-exists)

```sh
./stack-compose.sh ps -a
```

This listing includes stopped containers. For other tasks, use these commands.

- `./stack-compose.sh logs -f gluetun` follows Gluetun’s log. Ctrl-C ends the log stream.
- `./stack-compose.sh logs qbittorrent` shows the temporary Web UI password on a new profile. Keep the output private.
- `./stack-compose.sh config --quiet` validates the rendered configuration silently.

Use `./start-stack.sh` and `./stop-stack.sh` for verified startup and
shutdown. Bare Compose lifecycle commands omit those checks.

<details>
<summary>Locking, engine requirements and exit codes</summary>

The wrapper needs `.env` and ignores [global routing overrides](configuration.md#runtime-selection).
The following commands can run during a start or stop.

`config`, `ps`, `logs`, `images`, `ls`, `version`, `help`, `top`, `port`,
`events`, `stats`, `volumes`.

Other commands, including `pull` and `exec`, take the lifecycle lock.
For these commands Docker Engine 28 or newer is required, except for
`down`, `stop`, `rm`, `kill`, `pause` and `pull`.

- `0` means Compose succeeded.
- `1` can mean an invalid invocation, a lock conflict, an unavailable or
  unsafe runtime, missing prerequisites or a Compose error.
- `2` can indicate a changed endpoint or
  [Podman socket mismatch](troubleshooting.md#podman-socket-forwarding).
- Compose’s own exit code passes through. Check the message first.

</details>

## `monitor-stack.sh`

Startup normally launches the host monitor and a stop ends it. If the
stack is already running, [check for an existing monitor](maintenance.md#check-that-the-monitor-is-running)
before launching one yourself.

```sh
nohup ./monitor-stack.sh </dev/null >/dev/null 2>&1 &
```

Follow [monitor messages](troubleshooting.md#monitor-alerts) in a separate
terminal. Ctrl-C ends the log stream.

```sh
tail -f .monitor/monitor.log
```

A manual launch inherits your current shell’s [monitor](configuration.md#monitor-stacksh)
and [checker](configuration.md#check-connectionsh) settings. It accepts
no arguments beyond help. Without `nohup` it runs in the foreground.

- `0` means the project containers are gone or another monitor is running.
- `1` means the monitor stopped the stack, rejected an argument or setting,
  or encountered unsafe private state. Read the log for the reason.
- A normal start or stop can send the previous monitor a termination signal.

The [monitor’s private state](architecture.md#private-monitor-state) stays
on your Mac. Never delete the guard files to bypass a lock.

## `update-geoip.sh`

Refresh the local DB-IP City Lite database used for the approximate
location line. Startup already runs this command.

```sh
./update-geoip.sh
```

To force a refresh, run `GEOIP_DB_MAX_AGE_DAYS=0 ./update-geoip.sh`.
The script accepts no arguments beyond help.
[Database path and download limits](configuration.md#update-geoipsh)

- `0` means the local database is usable, including an older copy retained
  after a download warning.
- `1` means no usable copy remains, or a setting or argument is invalid.
  The stack can start without the location line.

## Shared VPN proxy commands

When `VPN_PROXY_ENABLED=1` (or `STACK_PROFILE=vpn-only`), the unified
[`gluetun-stack`](packaging.md#unified-gluetun-stack-cli) CLI provides
proxy management and fail-closed command execution:

- `gluetun-stack proxy status [--json]` · Show proxy state, listen address,
  and whether credentials exist (never prints passwords).
- `gluetun-stack proxy url` · Print `http://<user>:<pass>@127.0.0.1:<port>`
  for pasting into an app or tool. Keep this output private.
- `gluetun-stack proxy env` · Print `export HTTP_PROXY=… HTTPS_PROXY=…
  ALL_PROXY=… NO_PROXY=''` shell commands (lower- and uppercase).
- `gluetun-stack proxy rotate-credentials` · Regenerate all four mode-600
  proxy secret files (`secrets/proxy_{client,upstream}_{user,password}`).
  Restart the stack afterwards to apply the new secrets.
- `gluetun-stack proxy container-example` · Print a redacted Docker/Podman
  Compose snippet attaching an external container to the `internal: true`
  `gluetun-vpn-clients` network using `http://<client_user>:<client_pass>@vpn-proxy:8888`.
- `gluetun-stack run [--check] [--] CMD [ARGS...]` · Verify fail-closed that
  the stack is running, monitored, and ready with `vpn-proxy` listening on
  `127.0.0.1:<port>` (pass `--check` to run a live `./check-connection.sh`
  first), then `exec` `CMD` with `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`
  (and lowercase variants) set and `NO_PROXY=""`.

## `gluetun-stack torrent`

Fail-closed CLI torrent management against the loopback-only
`http://127.0.0.1:8080` Web API (requires `STACK_PROFILE=full`, live monitored
`running`/`ready` state, and mode-`0600` `secrets/qbt_webui_password`):

- `gluetun-stack torrent add [--paused] [--subfolder RELPATH] [--check] [--json] TARGET [TARGET...]` (supports `-` for stdin)
- `gluetun-stack torrent list [--filter active|all|completed] [--check] [--json]`
- `gluetun-stack torrent pause [--all] [--check] [--json] [HASH_OR_PREFIX...]`
- `gluetun-stack torrent resume [--all] [--check] [--json] [HASH_OR_PREFIX...]`
- `gluetun-stack torrent remove [--delete-files] [--check] [--json] HASH_OR_PREFIX [HASH_OR_PREFIX...]`

See [Clients & Automation](clients.md) for JSON output, automation recipes,
Watch Folder setup, and third-party client / VueTorrent instructions.

## `gluetun-stack config`

Inspect, update, or reset allowlisted `.env` settings (including
`AUTO_START_VM` and `VM_START_TIMEOUT_SECONDS`):

- `gluetun-stack config get [--json]`
- `gluetun-stack config set [--auto-start-vm on|off] [--vm-start-timeout N] [--tracker-mode public|private] [OPTIONS...] [--json]`
- `gluetun-stack config reset KEY [KEY...] [--json]`

## `gluetun-stack upgrade-images`

Pull the latest upstream container images through the pinned runtime and
Compose wrapper while holding `lifecycle.guard`.

- `gluetun-stack upgrade-images [--pull-only] [--json]`
- If the stack is **stopped** or `--pull-only` is set, pulls active images
  and prints before/after digests without starting containers.
- If the stack is **running** and images changed, performs an ordered stop,
  snapshots `qBittorrent.conf` (in `full` profile), runs a full verified
  start, and hands off the host monitor once `monitor.guard` is held.
- If post-upgrade verification fails, classifies compatibility issues,
  re-tags previous image IDs, restores `qBittorrent.conf` at mode `0600`,
  and restarts the previous verified stack.
- Exit codes: `0` (`upgraded`, `pulled`, or `up_to_date`); `1` (`rolled_back`
  or `failed`).

## `gluetun-stack reconnect`

Rotate the VPN exit IP or switch mode/countries atomically through an ordered
stop and verified start under `lifecycle.guard`.

- `gluetun-stack reconnect [--mode MODE] [--countries CSV] [--tracker-mode public|private] [--json]`
- Refuses when the stack is stopped (`status: "not_running"`) or when
  `--mode port-forwarding` is requested under `STACK_PROFILE=vpn-only`.
- Holds `lifecycle.guard` across `stop-stack.sh`, optional managed `.env`
  update, `start-stack.sh` (`MONITOR_DISABLE=1`), and host monitor handoff.
- Reports `previous_exit_ip` and `exit_ip` (noting when Proton selects the
  same IP).
- On a failed or cancelled start after modifying `.env`, reverts the five
  managed VPN keys (`VPN_MODE`, `VPN_PORT_FORWARDING`, `PORT_FORWARD_ONLY`,
  `SECURE_CORE_ONLY`, `SERVER_COUNTRIES`), plus `TRACKER_MODE` and
  `qBittorrent.conf` when switching tracker mode, to their prior values and
  leaves the stack safely stopped.

## `gluetun-stack diagnose`

Collect a read-only, redacted troubleshooting snapshot suitable for issue
reports. Never wakes stopped VMs or acquires `lifecycle.guard`.

- `gluetun-stack diagnose [--check] [--include-ips] [--json] [--output PATH] [--log-lines N]`
- Strictly omits or scrubs WireGuard keys, proxy credentials, qBittorrent
  passwords/PBKDF2 hashes, cookies/`SID`, `Authorization` headers,
  `MONITOR_ALERT_COMMAND`, private usernames/paths, and public IPv4/IPv6
  addresses (keeping loopback `127.0.0.1` / `::1` and structural metadata).
- `--check`: when containers are running, runs `./check-connection.sh` with
  `SHOW_IPS=0` forced and includes the redacted summary (skips cleanly when
  stopped).
- `--include-ips`: prints a warning banner and omits IP redaction while
  continuing to redact all secrets, credentials, cookies, and private paths.
- `--output PATH`: writes atomically with mode `0600` (refuses symlinks).

## See also

[Configuration](configuration.md) · [Troubleshooting](troubleshooting.md) · [How checks work](verification.md) · [All docs](README.md)
