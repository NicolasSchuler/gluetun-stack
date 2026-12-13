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

Stop the monitor, tracker sync, qBittorrent and Gluetun, then remove the
containers and check that port 8080 is free. You can repeat a stop.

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
nohup ./monitor-stack.sh \
  </dev/null >/dev/null 2>&1 &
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

## See also

[Configuration](configuration.md) · [Troubleshooting](troubleshooting.md) · [How checks work](verification.md) · [All docs](README.md)
