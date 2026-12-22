# Troubleshooting

[Docs](README.md) / **Troubleshooting** · [Find a message](#look-up-a-message) · [Look up an exit code](#look-up-an-exit-code)

<a id="emergency-stop"></a>

> [!CAUTION]
> **Leak alert, or a stop that didn’t finish?** Stop everything now, using
> whichever of these you have.
>
> - **Mac app** · Click **Stop Everything Now** or **Stop VPN** in the menu bar
>   or the window.
> - **Homebrew CLI** · `gluetun-stack stop --timeout 0`
> - **Project folder** · `./stop-stack.sh --timeout 0`
>
> If it reports a failure, quit Docker Desktop, or run `colima stop` or
> `podman machine stop`. That ends every container in that VM. Afterwards,
> start the VM again and repeat the stop once, so the removal is verified.
> Exit code `3` from a check means the stack is already confirmed stopped.
> [Find the cause](#exit-3-4-leak) before you start again.

This page uses the commands for a project folder. With the Homebrew CLI or
the Mac app, use `gluetun-stack start`, `check`, `stop`, `monitor` and
`compose` in place of the `./….sh` scripts, and look for `.monitor/`,
`state/`, `qbittorrent/` and `.env` in `~/.local/share/gluetun-stack`.

**What happened?**

- [My first start failed](#the-stack-wont-start) or [timed out](#start-timed-out)
- [The connection check failed](#the-connection-check-fails) or [couldn’t finish](#exit-2-unknown)
- [The monitor warned me](#monitor-alerts) or [never became ready](#monitor-not-running)
- [The Web UI won’t load](#web-ui-wont-load) or [I can’t sign in](#lost-password)
- [Downloads stalled](#forwarded-port) or [my VM can’t see a folder](#the-vm-cannot-reach-your-folders-or-the-tun-device)
- [The stack disappeared after a reboot](#mac-vm-and-reboots)
- [I can’t stop the stack](#stopping-the-stack) or [lost the saved runtime](#saved-runtime-missing)

## First, collect the facts

**Start with the history.** It lists recent checks, starts, stops and
alerts, with the reason for each failure.

```sh
./gluetun-stack history
```

**If startup rolled back**, read the terminal output too. Look above
`Startup did not complete verification` for the last `FAIL:`, `UNKNOWN:` or
`NOT READY:` line. The final lines from an unclean service exit may also
appear there. Removing the containers deletes their logs, but the end of
Gluetun’s log is kept in `.monitor/gluetun-last.log`. qBittorrent’s own
logs remain in `qbittorrent/config/qBittorrent/data/logs/`.

**If the stack still exists**, inspect it from your project folder.

```sh
./stack-compose.sh ps -a
./stack-compose.sh logs --tail 100 gluetun
tail -n 50 .monitor/monitor.log
```

To follow a new start, run `./stack-compose.sh logs -f gluetun` in another
terminal as soon as Compose starts creating containers. A dependency can
fail before the settling countdown begins.

**For a fresh verdict**, the next command runs live probes and can stop the
stack if it detects a leak. Capture its exit code before any other command.

```sh
./check-connection.sh
echo "exit $?"
```

> [!WARNING]
> Share only the relevant, redacted lines. Remove IP addresses, server
> names, personal paths, passwords and private URLs. qBittorrent logs can
> contain a temporary password. Keep `.env`, `secrets/`, downloaded VPN
> configurations, `.runtime.json` and the live qBittorrent profile private.
> [Report security issues privately.](../SECURITY.md)

To generate a redacted snapshot automatically (or export one from
`Gluetun Stack.app` under **Settings → Advanced**, the **Activity Log**
header or **Help → Export Diagnostics…**), run:

```sh
./gluetun-stack diagnose --output gluetun-stack-diagnostics.txt
```

Add `--check` to include a redacted live check summary when the stack is
running (`SHOW_IPS=0` is forced). See
[Commands](commands.md#gluetun-stack-diagnose) for redaction guarantees.

## Look up an exit code

Start with the command that produced the code. A `2` from the checker
and a `2` from the stop script mean different things.

| Command | Follow the result |
| --- | --- |
| `start-stack.sh` | [Start refused or failed](#the-stack-wont-start) · [Monitor warning despite exit 0](#monitor-not-running) |
| `check-connection.sh` | [1 · Failed](#exit-1-fail) · [2 · Inconclusive](#exit-2-unknown) · [3 or 4 · Leak](#exit-3-4-leak) · [5 · Not ready](#exit-5-not-ready) |
| `stop-stack.sh` | [1 · Incomplete](#stop-exit-1) · [2 · Removed with an unclean exit](#stop-exit-2) |

For interrupted commands (`129`, `130`, `143`) and all other scripts,
see [Commands](commands.md). If a stop was interrupted, repeat it.

## Look up a message

Search this page for the fixed part of the message, omitting addresses,
IDs and numbers that change.

| Message | Start here |
| --- | --- |
| `LEAK:` or a request to run `--timeout 0 now` | [Emergency stop](#exit-3-4-leak) or [incomplete rollback](#stop-exit-1) |
| `dependency failed to start` | [Gluetun health](#dependency-unhealthy) |
| `FAIL: … within …s` | [Startup timeout](#start-timed-out) |
| `FAIL: Python 3.11 or newer is required` | [Install Python 3.11+](getting-started.md#before-you-begin) or check your `PATH` |
| `FAIL: DOWNLOADS_PATH` or `download directory` | [VM folders](#the-vm-cannot-reach-your-folders-or-the-tun-device) |
| `Runtime: no saved runtime` | [Missing runtime record](#saved-runtime-missing) |
| `could not validate the previous runtime` | [Runtime switch](#previous-runtime) |
| Other `Runtime:`, `stack-helpers:`, `select-countries:` or startup `FAIL:` | [Preflight](#the-start-refuses-before-creating-anything) |
| `FAIL:` during a live check | [Observed failure](#exit-1-fail) |
| `UNKNOWN:` or `NOT READY:` | [Inconclusive](#exit-2-unknown) · [Not ready](#exit-5-not-ready) |
| `WARN:` or `FAIL:` about the monitor | [Monitor readiness](#monitor-not-running) |
| `ALERT:` or a `stack monitor:` notification | [Monitor alerts](#monitor-alerts) |
| `WARN:` or `FAIL:` during a stop | [Stopping the stack](#stopping-the-stack) |
| `WARN: GeoIP database is unavailable` | [Refresh GeoIP](maintenance.md#refresh-the-geoip-database) |
| `NOTE:`, `SKIP:` or tracker and country warnings | [Informational messages](#lines-that-are-not-faults) |

## The stack won't start

- **A leak was reported.** [Confirm shutdown first](#exit-3-4-leak).
- **No containers were created.** Start with [preflight](#the-start-refuses-before-creating-anything).
- **A dependency is unhealthy.** Check [Gluetun’s connection](#dependency-unhealthy).
- **Containers started, then disappeared.** Check [the last verdict before rollback](#start-timed-out).
- **Only the monitor is missing.** [Check readiness](#monitor-not-running).

<a id="vpn-app-on-mac"></a>

### A VPN app is running on your Mac

Another VPN app, including Proton’s, can block Gluetun’s connection or
give the Mac and VPN the same public address. This can cause an unhealthy
dependency or a leak stop.

Quit the Mac VPN app if you can safely disconnect it. If you saw `LEAK:`,
follow [the leak instructions](#exit-3-4-leak) first. Otherwise retry
the [start for your runtime](getting-started.md#start-the-stack).

<a id="dependency-unhealthy"></a>

### Gluetun never becomes healthy

`dependency failed to start: container … is unhealthy` means Compose
gave up before Gluetun connected. Check your internet connection,
[Mac VPN apps](#vpn-app-on-mac) and key. To check the file length
without exposing the key, run the following.

```sh
wc -c < secrets/wireguard_private_key
```

Expect `44` bytes, or `45` with a trailing newline. This checks only length.
If the first handshake is slow, investigate
[Gluetun’s health check](https://github.com/qdm12/gluetun-wiki/blob/main/faq/healthcheck.md)
before increasing `start_period` in [Compose](configuration.md#settings-fixed-in-composeyaml).
`STARTUP_TIMEOUT_SECONDS` begins after Compose returns and cannot fix an
early dependency failure.

<a id="start-timed-out"></a>

### The start runs out of time

Search above the final `within …s` summary for `FAIL:`, `NOT READY:` or
`UNKNOWN:`. A VPN address and location can still appear after one of
these messages. Several checks share the 180-second settling budget.

- **`the stack did not become ready`** · Repeated `Gluetun has not been assigned a forwarded port yet`
  or `qBittorrent is parked on lo` in the default mode often means the
  Proton configuration lacks NAT-PMP. [Check port forwarding](#forwarded-port).
- **`wrote no /tmp/gluetun/forwarded_port file`** · Port forwarding works, but this
  Gluetun version no longer writes the file that the check compares. Update
  gluetun-stack. If that doesn’t help, [switch port forwarding off](vpn-modes.md#switch-modes)
  until it supports the new version.
- **`the live connection check could not be completed`** · Follow
  [`UNKNOWN:`](#exit-2-unknown).
- **`stack did not pass the live connection check`** · Find the last
  [`FAIL:`](#exit-1-fail).
- **`Gluetun did not report healthy`** · Check its [connection and logs](#dependency-unhealthy).
- **`qBittorrent did not accept its non-forwarded VPN binding`** · Check
  qBittorrent’s startup and logs during the next attempt.

If a service keeps restarting, inspect it while the next start is running.

```sh
./stack-compose.sh ps -a
./stack-compose.sh logs qbittorrent
```

`doas: setresgid: Operation not permitted` points to missing qBittorrent
capabilities. Restore the [shipped privileges](architecture.md#services-and-privileges).
If services are healthy but consistently need longer, see
[`STARTUP_TIMEOUT_SECONDS`](configuration.md#start-stacksh).

<a id="the-start-refuses-before-creating-anything"></a>

### Preflight refuses to start

Correct the reported problem. For an early failure on your first start,
[repeat the original runtime flags](getting-started.md#start-the-stack).

#### Local files and ports

- `.env is missing` · [Create the settings file](getting-started.md#choose-a-downloads-folder).
- `must have mode 600` or `secrets must have mode 700` · After confirming
  these are your own files and no path is a link, run `chmod 700 secrets`
  and `chmod 600 .env secrets/wireguard_private_key`.
- `secrets/wireguard_private_key is missing or empty` · If the file is
  missing, [install the key](getting-started.md#add-your-proton-wireguard-key).
  If it’s empty, [replace the existing file](maintenance.md#replace-the-wireguard-key).
  The initial import refuses to overwrite it.
- `127.0.0.1:8080 is already in use` · Identify the listener with
  `lsof -nP -iTCP:8080 -sTCP:LISTEN`. Free the port before trying again.
- `another stack lifecycle operation is running` · Wait for the active
  operation. Identify it with `pgrep -fl 'start-stack|stop-stack|stack-compose'`.
  Leave the [guard files](architecture.md#locks-and-serialization) in place.

#### Mode or country selection

- `none of the selected countries offers a … server` · Open the
  [country picker](vpn-modes.md#the-picker) for that mode and press `D`
  to select available defaults.
- `--interactive requires an interactive terminal` · Use a terminal, or
  [set the mode and countries](vpn-modes.md#switch-modes) without menus.
- `select-countries: … does not exist yet` · Complete one plain start
  [on your runtime](getting-started.md#start-the-stack) before using the picker.

#### Runtime

- `container runtime preflight failed` or `could not validate the selected container runtime`
  · [Start the VM](maintenance.md#after-a-reboot-or-vm-restart).
- `install Docker Compose 2.20.2 or newer` or `Podman requires a Docker Compose provider`
  · [Check the Compose provider](getting-started.md#choose-a-runtime).
- `Docker Engine 28.0.0 or newer is required` · Update Docker in the VM.
  Older engines can expose loopback ports. Verified shutdown remains available.
- `selected Podman connection is rootful` · [Select rootless Podman](#podman-socket-forwarding).
- `could not resolve … target` or `the selected context/connection now points to another endpoint`
  · Start the VM or restore the original socket. Keep `.runtime.json`.
  [Switch runtimes](maintenance.md#switch-runtimes) only after stopping on the old target.

### Gluetun control authentication fails

If startup rejects `gluetun/control-server-auth.toml`, compare it with
the [deny-all policy](../gluetun/control-server-auth.toml). Restore its
original contents as a regular file. An empty policy enables public defaults.

If an unauthenticated control request succeeds, stop the stack.
Check [control-server settings](configuration.md#settings-fixed-in-composeyaml)
before starting again. A request without an answer is inconclusive.

### qBittorrent's saved settings fail the start

`required qBittorrent setting is missing`, `unsafe qBittorrent setting`
or `qBittorrent must be bound to lo or tun0` indicates a profile problem.
Stop the stack, back up the profile and compare locally. The diff may
include your password hash and other sensitive values.

```sh
diff qbittorrent/defaults/qBittorrent.conf \
  qbittorrent/config/qBittorrent/config/qBittorrent.conf
```

Repair only the [enforced settings](configuration.md#qbittorrent-settings-the-stack-enforces)
named by the failure. Keep your personal settings.

<a id="podman-socket-forwarding"></a>

### Podman Compose refuses the machine

`Podman Compose requires the selected machine to forward its rootless socket`
refers to the machine’s forwarded API socket. A rootless named connection
alone cannot confirm that Compose uses the same store.

```sh
podman machine inspect --format '{{.Rootful}}' podman-machine-default
```

Expect `false`. If the machine is rootful, stop any existing stack on
its original target first. Review `podman machine set --help` before
changing the machine. Keep your default connection and saved runtime.
[Check the rootless setup](getting-started.md#rootless-podman).

<a id="previous-runtime"></a>

### The start refuses to switch runtimes

A switch needs the old runtime reachable and free of project containers,
including stopped ones. The old monitor and its checker must also be gone.
Even on your first Docker start, an existing `podman-machine-default`
connection can count as the previous runtime.

If you see `could not validate the previous runtime`, bring that VM back.
For Podman, use `podman machine start`. Stop any remaining stack on its
old runtime, then [repeat the switch](maintenance.md#switch-runtimes).
Keep the saved record and both guard files.

## The connection check fails

[Leak](#exit-3-4-leak) · [Failure](#exit-1-fail) · [Unknown](#exit-2-unknown) · [Not ready](#exit-5-not-ready) · [Warnings](#lines-that-are-not-faults)

<a id="exit-3-4-leak"></a>

### A leak triggered an emergency stop

Keep the stack down while you investigate. A `STOPPED:` line can still
be followed by a failure to verify shutdown.

**During startup**, `./start-stack.sh` reports a leak as a failed start.
It attempts rollback even if the checker already tried an emergency stop.
Read the final messages. If shutdown or rollback is incomplete or
unconfirmed, [stop the stack now](#emergency-stop) and
[verify removal](#stop-exit-1).

**During a manual check**, use the final exit code of `./check-connection.sh`.

- **Exit `4`** · A container may still be running.
  [Stop the stack now](#emergency-stop). If that fails, follow
  [incomplete shutdown](#stop-exit-1).
- **Exit `3`** · The checker confirmed the stop. Run `./stop-stack.sh`
  to complete any remaining removal and verify the result.

**After a monitor alert**, check [the latest log entries](#monitor-alerts)
for this incident. `(exit 3)` confirms the checker stopped the stack.
If the checker couldn’t finish the stop, the monitor attempts its own
teardown. Look for `verified teardown completed`. If neither confirms
shutdown, [stop the stack now](#emergency-stop). The monitor’s own exit
`1` can follow either shutdown path.

The checker prints `LEAK:` with the reason. It may also show up to 20
lines of Gluetun’s log before removing the containers.

| Reason | What to investigate |
| --- | --- |
| VPN exit equals your Mac’s public address | A [Mac VPN app](#vpn-app-on-mac) can use the same exit. Without that explanation, treat the match as a real leak. |
| VPN exit equals the container VM’s own public address | The VM may bypass the tunnel or use the same VPN exit. Keep the stack down and check routing and local Compose changes. |
| The namespace reached the IPv6 internet | This tunnel carries no IPv6. Read the routes in the preceding `NOTE:` and check for local changes enabling IPv6. |

To inspect local Compose changes, use `git diff HEAD -- compose.yaml compose.docker.yaml compose.podman.yaml`.
[How shutdown is verified](architecture.md#leak-shutdown) · [Report a suspected flaw](../SECURITY.md)

<a id="exit-1-fail"></a>

### The check fails

`FAIL:` and exit `1` mean the checker observed a problem. The manual
check leaves containers running. The monitor initiates teardown on
this result. If you see an unexpected network binding or access rule,
stop the stack while you investigate.

- **Web UI returned a status other than 403.** A program on your Mac
  may have access without a password. Keep the stack stopped until
  [authentication settings](configuration.md#qbittorrent-settings-the-stack-enforces)
  are restored. [Gluetun’s control server](#gluetun-control-authentication-fails)
  has a separate check.
- **Unexpected published ports or a different network namespace.**
  Compare your configuration with [the service layout](architecture.md#the-shape-of-it).
  Restore the intended sharing and loopback-only port.
- **Gluetun DNS, `/etc/resolv.conf`, `iptables` or `ip6tables`.**
  Check [DNS and firewall settings](architecture.md#dns-and-privacy)
  and recreate the stack from the current Compose files. After an update,
  a stack that is still running may lack a firewall rule the new version
  requires. A restart loads it.
- **Unsafe preference, wrong interface or stale listener.** Compare
  [qBittorrent’s settings](configuration.md#qbittorrent-settings-the-stack-enforces).
  The running interface should be `tun0`. A stale address can occur
  after a reconnect. A verified start refreshes qBittorrent’s binding.
- **Wrong VPN mode.** Check whether you set `VPN_MODE` for this command
  or need to [switch modes](vpn-modes.md#switch-modes).
- **Runtime or loopback publication failure.** Check the
  [engine and provider requirements](getting-started.md#choose-a-runtime).

After correcting the cause, run `./start-stack.sh` if stopped or
`./check-connection.sh` if still running. Keep the checks enabled.

<a id="exit-2-unknown"></a>

### The check could not finish

`UNKNOWN:` and exit `2` leave the result undetermined. The checker
couldn’t complete a required observation. This alone never stops a
running stack. Read the message to identify which step was unavailable.

- **Mac or VM lookup** · Check the VM, internet connection and the
  `HOST_IP_CHECK_URL` endpoint. It falls back to `IP_CHECK_URL`.
- **Through Gluetun** · Check `IP_CHECK_URL`, Gluetun’s log and the
  [echo service’s response format](configuration.md#your-own-ip-echo-service).
  The default service receives several requests per check and can rate-limit.
- **IPv6 route present** · A global or NAT64 route needs a working
  IPv6-only echo service. An empty `IPV6_CHECK_URL` leaves the result
  inconclusive when such a route exists.
- **Web UI, control authentication or preferences** · Check that the services
  are running with `./stack-compose.sh ps -a`. A missing response cannot
  establish that access is restricted.

After restoring the service or network path, choose the next step based
on the current state.

- **Still running** · Repeat `./check-connection.sh`. If this keeps
  happening, [check the monitor log](#monitor-alerts).
- **Startup rolled back** · [Start again with the same runtime flags](getting-started.md#start-the-stack).
  A manual check needs running containers.

<a id="exit-5-not-ready"></a>

### The stack is not ready

`NOT READY:` and exit `5` usually mean the VPN is connecting or a service
is unavailable. A manual check leaves the stack alone. The monitor allows
a [grace period](verification.md#continuous-watch) before it stops the stack.

If startup already rolled back, [troubleshoot the startup timeout](#start-timed-out)
before retrying. For an existing stack, follow the message below.

- **`has no container in this Compose project` or `is not running`** ·
  Check `./stack-compose.sh ps -a`. If a service is missing, use
  `./start-stack.sh` to restore and verify all three, including tracker sync.
- **`parked on lo`, DNS still starting or Gluetun reconnecting** ·
  Wait a minute and check again. Inspect `./stack-compose.sh logs --tail 100 gluetun`
  if the condition persists.
- **No forwarded port** · Check [Proton port forwarding](#forwarded-port).
- **Gluetun never becomes healthy** · Proton WireGuard configurations expire,
  after one year unless you extend them. [Check yours](maintenance.md#replace-the-wireguard-key).

### Lines that are not faults

A single `NOTE:` or `SKIP:` can be normal, for example when the server
catalog hasn’t been created yet. Read the final verdict.

- `no … server in …` means the mode excludes some selected countries.
  [Review your selection](vpn-modes.md#change-exit-countries).
- `the exit server is in …` or `the matched server is in …` comes from a
  catalog lookup. In Secure Core it can identify the entry hop and prints as
  `NOTE:`. [How the lookup works](architecture.md#checker-design-notes)
- `qBittorrent has no automatic tracker list yet` means the initial sync may
  still be pending. [Check tracker synchronization](maintenance.md#tracker-synchronization).

The following upstream container log lines and status fields are also expected
under this stack’s hardened defaults (when `stop-stack.sh` or
`check-connection.sh` prints container logs, it labels them `[benign: …]`):

- **Gluetun `401 GET /v1/vpn/status` and `401 GET /v1/publicip/ip`** · Expected
  on every live check: `check-connection.sh` probes the control server without
  credentials to prove it refuses unauthenticated requests.
- **Gluetun `listening for ICMP packets: socket open not permitted`,
  `reverting VPN interface tun0 MTU to 1320`, and `permanently falling back to
  plain DNS over UDP checks`** · Expected because `NET_RAW` is intentionally
  dropped; Gluetun falls back cleanly to MTU 1320 and DNS-over-UDP health
  checks.
- **Gluetun port-forwarding `[0/0] -> "-" [1]` (older images/configs) or
  shutdown connection refusal** · A `[0/0] -> "-" [1]` line under `ERROR` was
  `wget -nv` printing its normal HTTP 200 summary to stderr (suppressed on
  success in current `compose.qbittorrent.yaml`). A connection refusal during
  shutdown is expected because qBittorrent stops before Gluetun.
- **qBittorrent `LocalPeer: failed to listen on local socket. Error:
  QLocalServer::listen: Unknown error 22`** · Benign Qt single-instance socket
  warning inside containerized `qbittorrent-nox`.
- **`status.json` `last_alert` from an earlier run** · Historical monitor
  alerts stay recorded in `.monitor/status.json` until superseded or
  acknowledged so past warnings are not silently lost. When a newer passing
  check has verified the running stack, `gluetun-stack status` and
  `gluetun-stack diagnose` mark the alert as `historical — superseded by
  passing check`.

## A monitor alert, or the stack stopped by itself

<a id="monitor-alerts"></a>

### The monitor sent an alert

Find the latest `ALERT:` and the surrounding lines. Keep them private.

```sh
tail -n 50 .monitor/monitor.log
```

| Alert contains | Next action |
| --- | --- |
| `LEAK:` | [Check the emergency stop](#exit-3-4-leak). |
| `verified teardown failed` | Stop incomplete. The monitor retries. When the conflicting operation ends, [stop the stack yourself](#emergency-stop). |
| `the live check failed`, `stayed degraded` or `stayed not ready` | The monitor initiated removal. Look for `verified teardown completed` and fix the preceding problem before restarting. |
| `the live check has been unmade` | The stack may still be running. [Restore the missing check](#exit-2-unknown). |
| `state has been unreadable` | Check whether the VM is available. The monitor retries on its next poll. |

[When the monitor checks](verification.md#continuous-watch) · [Adjust alerts](configuration.md#monitor-stacksh)

<a id="monitor-not-running"></a>

### The monitor is not running

Startup can pass its live check and then print a monitor warning.
[Inspect the process and its latest log](maintenance.md#check-that-the-monitor-is-running).

- **Running but initial verification did not complete** · The monitor may
  still be working. Check for a later readiness message or an inconclusive
  probe before starting another process.
- **Did not start** · Look for invalid `MONITOR_*` settings, a previous
  alert, an interrupted terminal session or `MONITOR_DISABLE=1`.
- **Private state is unsafe or unavailable** · Inspect `.monitor/` for links,
  wrong ownership and permissions. Never delete `lifecycle.guard` or
  `monitor.guard` to get past a lock.
- **Exited with an incomplete or missing stack** · Find the last verdict
  and confirm shutdown before starting again.

Once the cause is resolved, `./start-stack.sh` rechecks the stack and starts
a new monitor. It briefly stops qBittorrent. To restore only the monitor
on an existing stack, use the [manual launch instructions](commands.md#monitor-stacksh).

## qBittorrent and downloads

<a id="web-ui-wont-load"></a>

### The Web UI at 127.0.0.1:8080 does not load

Open <http://127.0.0.1:8080> in a browser on the same Mac. Use HTTP.
The stack publishes no Web UI port to other devices.

Run `./stack-compose.sh ps -a`. If the stack is down after a restart,
[start the VM first](maintenance.md#after-a-reboot-or-vm-restart).
If all three services are running, [check the connection](commands.md#check-connectionsh).
[Sign-in instructions](getting-started.md#open-qbittorrent)

<a id="lost-password"></a>

### You lost the qBittorrent password

**If you never set a password**, run `./stack-compose.sh logs qbittorrent`
locally. Each start creates a temporary password until you set one.
Keep the output private.

**If you forgot a password you set**, stop the stack and confirm removal.
[Back up your profile](maintenance.md#back-up-and-restore) and keep the
stack stopped during the edit. The command below removes the stored
password hash from the active profile.

```sh
sed -i '' -E '/^(WebUI\\)?Password_PBKDF2=/d' \
  qbittorrent/config/qBittorrent/config/qBittorrent.conf
```

Run `./start-stack.sh`, retrieve the new temporary password from the log
and [set your password](getting-started.md#open-qbittorrent).

<a id="forwarded-port"></a>

### Downloads are slow or stall

First [check your VPN mode](vpn-modes.md#which-mode-should-i-use).
Secure Core and port forwarding off allow outgoing peer connections only.
In the default mode, incoming peers need a port from Proton.

With the stack running, check for a port number.

```sh
./stack-compose.sh exec gluetun cat /tmp/gluetun/forwarded_port
```

A missing, empty or zero value during a reconnect can be temporary. If
Gluetun never receives a port, check your Proton configuration for NAT-PMP.
[Replace the key](maintenance.md#replace-the-wireguard-key) if needed.
Leave qBittorrent’s router forwarding off.

If the port is present, run `./check-connection.sh` to check the binding.
For a distant exit, try [selecting nearer countries](vpn-modes.md#change-exit-countries).

## Stopping the stack

If Compose cannot render the project, the stop script tries to find the
containers by label. Check the final exit code and repair `.env` or
Compose before starting again.

### The stop takes a long time

At `Stopping qbittorrent (up to …s for a graceful exit)...`, qBittorrent
gets up to 30 minutes to save its state. It usually exits in seconds.
If every stop takes the full time, check the
[`KILL` capability](architecture.md#services-and-privileges).

Wait when possible. For an urgent stop, interrupt with Ctrl-C and run
`./stop-stack.sh --timeout 0`. This can lose progress since the last save.

<a id="stop-exit-2"></a>

### The stop finished with exit 2

The stack is stopped and removed. A service exited uncleanly, which is
common with `--timeout 0`. Check the `Last log lines from …:` block or
qBittorrent’s own log for the reason.

When `VPN_PROXY_ENABLED=1`, upstream Gluetun currently logs
`http proxy: goroutine shutdown timed out: after 400ms` and exits `1` on
`SIGTERM` (an upstream deadlock in Gluetun’s `httpproxy.Loop.Run` startup
channel when `HTTPPROXY=on`), which causes `stop-stack.sh` to return `2`
even though `vpn-proxy`, `qbittorrent`, `trackers-sync`, all networks, and
published ports were cleanly stopped and verified removed. Both
`monitor-stack.sh` and `Gluetun Stack.app` accept exit `2` as a completed
teardown.

```sh
profile=qbittorrent/config/qBittorrent
tail -n 50 "$profile/data/logs/qbittorrent.log"
```

<a id="stop-exit-1"></a>

### The stop finished with exit 1

The script refused the command, failed to stop a service or couldn’t
confirm shutdown. This also applies to `automatic rollback was incomplete`.
If neither Compose nor project labels were readable, bring the saved VM
back first. After an incomplete emergency stop, retry and inspect what remains.

```sh
./stop-stack.sh --timeout 0
./stack-compose.sh ps -a
```

If port 8080 still answers, find the listener with
`lsof -nP -iTCP:8080 -sTCP:LISTEN`. A missing runtime or unreadable
inventory does not establish that the stack is down.
[How teardown works](architecture.md#teardown)

<a id="saved-runtime-missing"></a>

### The saved runtime record is gone

Without `.runtime.json`, commands may fall back to `podman-machine-default`.
If you know which runtime originally ran the stack, stop it explicitly.
Use **only the matching command**.

- **Colima** · `./stop-stack.sh --runtime docker --context colima`
- **Docker Desktop** · `./stop-stack.sh --runtime docker --context desktop-linux`
- **Rootless Podman** · `./stop-stack.sh --runtime podman --connection podman-machine-default`

An explicit stop writes no record. If one already exists, the target
must match it. Do not delete the file to force a change.
The next [real start with explicit flags](getting-started.md#start-the-stack)
saves the target again.

## Mac, VM and reboots

### The stack is gone after a reboot or VM restart

Both runtimes leave the containers down after a reboot, even when the VM
starts automatically. [Start your VM, then run a verified start](maintenance.md#after-a-reboot-or-vm-restart).

### The VM cannot reach your folders or the TUN device

Startup checks your download folder on the Mac. The VM also has to see
both your checkout and downloads and allow writes to them.
Choose a dedicated folder such as `$HOME/Torrents` outside your checkout.
[Set the absolute path](getting-started.md#choose-a-downloads-folder)
in `.env`.

**Colima** · Check the shared folders and tunnel device.

```sh
colima ssh -- ls -ld "$PWD" "$HOME/Torrents"
colima ssh -- ls -l /dev/net/tun
```

**Rootless Podman** · Check the same paths in the selected machine.
Keep the SELinux workaround confined to the [Podman overlay](architecture.md#runtime-overlays).

```sh
machine=podman-machine-default
podman machine ssh "$machine" ls -ld "$PWD" "$HOME/Torrents"
podman machine ssh "$machine" ls -l /dev/net/tun
```

**Docker Desktop** · Confirm both paths are covered by
[File sharing](https://docs.docker.com/desktop/settings-and-maintenance/settings/).
If using an external drive, confirm the drive is mounted and writable.

[All docs](README.md) · [Commands](commands.md) · [Check results](verification.md#what-the-results-mean) · [Security policy](../SECURITY.md)
