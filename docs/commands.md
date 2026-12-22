# Commands

[Docs](README.md) / **Commands** · [Settings](configuration.md) · [Troubleshooting](troubleshooting.md)

Everything is available through one program, `./gluetun-stack`. The six
scripts in the project folder do the same work and accept the same options.

| Program | Same as |
| --- | --- |
| `gluetun-stack start` | `./start-stack.sh` |
| `gluetun-stack check` | `./check-connection.sh` |
| `gluetun-stack stop` | `./stop-stack.sh` |
| `gluetun-stack monitor` | `./monitor-stack.sh` |
| `gluetun-stack compose` | `./stack-compose.sh` |
| `gluetun-stack update-geoip` | `./update-geoip.sh` |

With the Homebrew CLI, use the left column. In a checkout, both work and the
program is `./gluetun-stack`. Run `gluetun-stack help COMMAND` for the options
of any command.

| I want to… | Use |
| --- | --- |
| Set up for the first time | [`gluetun-stack init`](#gluetun-stack-init) |
| Start or change the VPN | [`./start-stack.sh`](#start-stacksh) |
| See whether everything is running | [`gluetun-stack status`](#gluetun-stack-status) |
| Check a running stack | [`./check-connection.sh`](#check-connectionsh) |
| Try to get around the VPN on purpose | [`gluetun-stack self-test`](#gluetun-stack-self-test) |
| Stop and verify removal | [`./stop-stack.sh`](#stop-stacksh) |
| See what happened and when | [`gluetun-stack history`](#gluetun-stack-history) |
| View containers or logs | [`./stack-compose.sh`](#stack-composesh) |
| Restore a missing monitor | [`./monitor-stack.sh`](#monitor-stacksh) |
| Bring the monitor back at login | [`gluetun-stack launchd`](#gluetun-stack-launchd) |
| Change a setting | [`gluetun-stack config`](#gluetun-stack-config) |
| Hear about leaks and shutdowns on my phone | [`gluetun-stack alerts`](#gluetun-stack-alerts) |
| Get another exit address, country or mode | [`gluetun-stack reconnect`](#gluetun-stack-reconnect) |
| See which countries I can use | [`gluetun-stack countries`](#gluetun-stack-countries) |
| Replace the Proton key or the qBittorrent password | [`wireguard-key`](#gluetun-stack-wireguard-key) · [`qbt-password`](#gluetun-stack-qbt-password) |
| Move to another container runtime | [`gluetun-stack runtime`](#gluetun-stack-runtime) |
| See, update or clean up the container images | [`images`](#gluetun-stack-images-and-prune-images) · [`upgrade-images`](#gluetun-stack-upgrade-images) |
| Update the location database | [`./update-geoip.sh`](#update-geoipsh) |
| Share the VPN via proxy or run a command through it | [`gluetun-stack proxy` & `run`](#shared-vpn-proxy-commands) |
| Add, list, throttle, seed-govern, repair, export, or manage torrents | [`gluetun-stack torrent`](clients.md#cli-torrent-controls-gluetun-stack-torrent) |
| Complete commands with Tab | [`gluetun-stack completion`](#gluetun-stack-completion) |

## Conventions

- Examples assume you’re in the project folder. The scripts also work by
  path from elsewhere. Relative settings resolve against the project folder.
- Every command accepts `-h` or `--help` and exits `0` after printing usage.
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

## `gluetun-stack init`

Set up a new installation: choose the runtime, the downloads folder, the VPN
mode and exit countries, install the Proton key, set the qBittorrent password
and finish with a [dry run](verification.md#dry-run-what-it-checks). It asks for
whatever you leave out, and starts nothing.

```sh
gluetun-stack init --wg-conf ~/Downloads/proton-wg.conf
```

- `--runtime docker --context NAME` or `--runtime podman --connection NAME` ·
  Where the containers run.
- `--downloads PATH` · Absolute path, created if it’s missing. Default
  `~/Torrents`.
- `--mode port-forwarding|port-forwarding-off|secure-core` · [Which mode?](vpn-modes.md#which-mode-should-i-use)
- `--countries CSV` · Exit countries, for example `Switzerland,Iceland`.
- `--tracker-mode public|private` · Use `private` with private trackers.
- `--tz ZONE` · Time zone of the containers, for example `Europe/Zurich`.
- `--skip-qbt-password` · Leave the qBittorrent password unset for now.
- `--non-interactive` · Never ask. Needs `--wg-conf`. Without
  `--qbt-password-stdin` the qBittorrent password isn’t set yet.
- `--skip-dry-run` · Leave out the check at the end.
- `--force` · Replace the settings and Proton key of an existing installation.
- `--json` · Print the summary as JSON.

## `gluetun-stack status`

Show what is running, whether the monitor is watching, the VPN mode, the result
of the last check and warnings such as an old key. It reads local files, so it
is quick and never wakes a container VM.

- `--probe` · Ask the container engine as well.
- `--json` · Print the same as JSON. The Mac app reads this.

It exits `0` when it could report, whatever the state. To test the connection
itself, use [`check-connection.sh`](#check-connectionsh).

## `gluetun-stack countries`

List the exit countries that work with a VPN mode, with the number of servers
and [privacy tier](proton-country-privacy-ranking.md). The list comes from
Gluetun’s own server list and falls back to built-in defaults before the first
start.

- `--mode MODE` · Look at another mode than the saved one.
- `--json` · Print every country with its cities and server count.

## `gluetun-stack runtime`

Choose where the containers run. The choice is saved in `.runtime.json`, and
every other command uses it.

- `gluetun-stack runtime list` · Show the Docker contexts and Podman machines on
  this Mac.
- `gluetun-stack runtime select --runtime docker --context colima`
- `gluetun-stack runtime select --runtime podman --connection podman-machine-default`

Stop the stack first. Containers and settings don’t move by themselves, so
follow [Switch runtimes](maintenance.md#switch-runtimes).

## `gluetun-stack wireguard-key`

Check a WireGuard file from Proton, or install its key. The key itself is never
printed.

- `gluetun-stack wireguard-key status` · Is a key installed, and is it private?
- `gluetun-stack wireguard-key inspect --wg-conf PATH` · Read a file without
  installing it. Warns if its options, such as NAT-PMP, don’t suit your VPN mode.
- `gluetun-stack wireguard-key --wg-conf PATH --force` · Replace the installed
  key. Stop the stack first, then start it again to use the new key.

[Replace the WireGuard key](maintenance.md#replace-the-wireguard-key)

## `gluetun-stack qbt-password`

Set the password of qBittorrent’s `admin` user. Stop the stack first. It asks for
the password twice and saves it for the Mac app and the `torrent` commands in
`secrets/qbt_webui_password`, readable only by you.

- `--password-stdin` · Read the password from standard input, for scripts and
  password managers.

## `gluetun-stack launchd`

Bring the monitor back when you log in, if the containers are still running. It
never starts the VPN.

- `gluetun-stack launchd install`, `uninstall` or `status`
- `--no-load` · Only write or read the file, without loading it.
- `--json` · Print the status as JSON.

[Monitor at login](maintenance.md#monitor-at-login)

## `gluetun-stack migrate`

Copy settings, keys, qBittorrent’s data and the saved runtime from an old project
folder into the folder that the Homebrew CLI and the Mac app use.

```sh
gluetun-stack migrate ~/gluetun-stack
```

Stop the old stack first. Your old folder stays as it is. The command refuses to
overwrite an existing installation unless you add `--force`.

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
- `gluetun-stack proxy rotate-credentials [--json]` · Regenerate all four mode-600
  proxy secret files (`secrets/proxy_{client,upstream}_{user,password}`).
  Restart the stack afterwards to apply the new secrets.
- `gluetun-stack proxy clients [--json]` · Inspect containers attached to
  `gluetun-vpn-clients` and flag any non-internal network leak path or
  Gluetun namespace sharing (exits `1` on findings).
- `gluetun-stack proxy container-example` · Print a redacted Docker/Podman
  Compose snippet attaching an external container to the `internal: true`
  `gluetun-vpn-clients` network using `http://<client_user>:<client_pass>@vpn-proxy:8888`.
- `gluetun-stack run [--check] [--socks5] [--] CMD [ARGS...]` · Verify fail-closed that
  the stack is running, monitored, and ready with `vpn-proxy` listening on
  `127.0.0.1:<port>` (pass `--check` to run a live `./check-connection.sh`
  first, and `--socks5` to export `socks5h://` URLs when `VPN_SOCKS5_ENABLED=1`),
  then `exec` `CMD` with `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`
  (and lowercase variants) set and `NO_PROXY=""`.

## `gluetun-stack self-test`

Try to send data around the running VPN and check that nothing gets out.

```sh
gluetun-stack self-test
```

```text
PASS: Every attempt to send data around the VPN was blocked.
PASS: Ordinary traffic goes into the VPN tunnel.
PASS: Websites see the VPN's address, not this Mac's.
PASS: Torrent peers see the VPN's address.
PASS: The live check passed.
```

The [live check](#check-connectionsh) reads Gluetun's firewall rules. This
command tests them: a small unprivileged container (`python:3-alpine`) joins
Gluetun's network on demand and tries to send UDP packets (ports 443, 53, 80,
51820, and 6881) directly past the tunnel (Linux TCP `connect()` swallows
`OUTPUT DROP` as `EINPROGRESS`, so TCP rules are verified by the companion live
firewall check). It does not probe arbitrary ports, ICMP, `vpn-proxy`, or
tunnel reconnect windows. The first run downloads the Python image it needs,
about 20 MB.

If any packet escapes or the follow-up live check fails a safety rule, the VPN
and qBittorrent are stopped at once.

| Exit code | Meaning |
| ---: | --- |
| `0` | Everything was blocked and the live check passed. |
| `1` | Something got out or the live check failed. The stack was stopped, unless the last line says that stopping failed. |
| `2` | The test could not be completed, for example because the VPN isn't running. |

`UNKNOWN: No torrent peer has reported an address yet` is normal without active
torrents and doesn't change the exit code. `--json` prints the same result for
scripts.

## `gluetun-stack history`

Show past checks with their results, starts, stops, alerts, and when the
monitor was running. The records stay on your Mac and contain no IP
addresses or torrent names.

- `gluetun-stack history` · The last 7 days, one line per event.
- `gluetun-stack history --days 30` · Look further back. `0` shows everything
  that is kept, up to 12 months.
- `gluetun-stack history --details` · List every individual result of each check.
- `gluetun-stack history --json` · Print the records as JSON.
- `gluetun-stack history --verify` · Look for records that were changed,
  removed or damaged. Exits `1` if it finds any.

[What the history can and can’t prove](verification.md#look-back-at-what-happened)

## `gluetun-stack torrent`

Fail-closed CLI torrent management against the loopback-only
`http://127.0.0.1:8080` Web API (requires `STACK_PROFILE=full`, live monitored
`running`/`ready` state, and mode-`0600` `secrets/qbt_webui_password`):

- `gluetun-stack torrent add [--paused] [--subfolder RELPATH] [--category NAME] [--tag NAME...] [--check] [--json] TARGET [TARGET...]` (supports `-` for stdin)
- `gluetun-stack torrent list [--filter active|all|completed|issues] [--category NAME] [--tag NAME...] [--check] [--json]`
- `gluetun-stack torrent label [--category NAME | --no-category] [--tag NAME...] [--untag NAME...] [--check] [--json] HASH_OR_PREFIX [HASH_OR_PREFIX...]`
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

`--complete-command-stdin` and `--complete-webhook-url-stdin` read the value from
standard input, so it doesn't end up in your shell history or the process list.

## `gluetun-stack alerts`

Send leak and shutdown alerts to your phone or chat, not only to this Mac.
Alerts use the webhook that's saved for finished downloads: ntfy, Pushover,
Discord or plain JSON.

```sh
gluetun-stack config set --complete-webhook-format ntfy --complete-webhook-url-stdin
gluetun-stack alerts test
gluetun-stack config set --safety-alert-webhook on
```

The first command waits for the address: paste it and press Return.
Alerts are off until the last command. They say what happened, without IP
addresses. A failed delivery never delays stopping the stack.
[Who sees what](verification.md#what-else-leaves-the-mac)

## `gluetun-stack images` and `prune-images`

- `gluetun-stack images [--json]` · Show which image versions are on this Mac and
  whether this release was tested with them. Uses no network.
- `gluetun-stack prune-images [--all] [--yes] [--json]` · Remove old Gluetun and
  qBittorrent images that newer ones have replaced. Lists them and asks first.
  The previous version stays as a way back unless you add `--all`.

The stack follows the `latest` tag of each image. A version that wasn't tested
isn't necessarily a problem, because every start checks the running stack.
Python images are never removed, since other projects may use them.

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
- `--cities CSV`, `--hostnames CSV` · Narrow the exit further.
  `--clear-cities` and `--clear-hostnames` remove the restriction.
- `--exclude-current` · Avoid the server you’re using now.
- `--wireguard-mtu 1280..1420|default` · Change the tunnel’s packet size.
- Refuses when the stack is stopped (`status: "not_running"`) or when
  `--mode port-forwarding` is requested under `STACK_PROFILE=vpn-only`.
- Holds `lifecycle.guard` across `stop-stack.sh`, optional managed `.env`
  update, `start-stack.sh` (`MONITOR_DISABLE=1`), and host monitor handoff.
- Reports `previous_exit_ip` and `exit_ip` (noting when Proton selects the
  same IP).
- On a failed or cancelled start after modifying `.env`, reverts the managed
  VPN keys (`VPN_MODE`, `VPN_PORT_FORWARDING`, `PORT_FORWARD_ONLY`,
  `SECURE_CORE_ONLY`, `SERVER_COUNTRIES`, `SERVER_CITIES`, `SERVER_HOSTNAMES`,
  `WIREGUARD_MTU`), plus `TRACKER_MODE`, `qBittorrent.conf`, and
  `additional_trackers_from_url.txt` when switching tracker mode, to their
  prior values and leaves the stack safely stopped.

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

## `gluetun-stack completion`

Print Tab completion for zsh, bash or fish. Homebrew installs it for you.
Otherwise add this line to `~/.zshrc` and open a new terminal:

```sh
source <(gluetun-stack completion zsh)
```

## Output for scripts

With `--json`, a command prints one JSON object with a `schema_version` to
standard output, also when it fails:

```json
{"schema_version": 1, "status": "error", "error": "what went wrong"}
```

Check the exit code first. Progress and warnings go to standard error.

## See also

[Configuration](configuration.md) · [Troubleshooting](troubleshooting.md) · [How checks work](verification.md) · [All docs](README.md)
