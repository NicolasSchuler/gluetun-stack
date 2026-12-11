# Troubleshooting

Find the fix from an exit code or a message: what you see, what it means and what to run.

Read this if a command failed, the monitor alerted you, or the stack stopped by itself. Background is in [How it stays safe](verification.md), and terms in the [glossary](README.md#glossary).

## First, collect the facts

Run these from the repository folder. The first is a live check, so a leak verdict stops the stack.

```sh
./check-connection.sh
echo "exit $?"
./stack-compose.sh ps -a
./stack-compose.sh logs --tail 100 gluetun
tail -n 50 .monitor/monitor.log
```

A failed start removes the containers and their logs, so read its output instead:

- The `FAIL:` line just before `Startup did not complete verification; stopping the stack...` gives the reason.
- `Last log lines from …:` shows a crashed or killed service's last 20 log lines.
- qBittorrent's own log survives in `qbittorrent/config/qBittorrent/data/logs/`.

To watch the next start, run `./stack-compose.sh logs -f gluetun` in a second terminal as soon as `compose up` starts creating containers (do not wait for `Allowing up to 180 seconds...`, which prints only after Gluetun turns healthy; if Gluetun fails before that, rollback removes the containers and their logs).

> [!WARNING]
> Output and logs, including `.monitor/monitor.log`, contain your public addresses. Before you share them, replace the `VPN exit IP`, Proton server name, any `Host public IP` or `VM public IP`, and any `LEAK:` address. Delete the `WebUI\Password_PBKDF2` line (your password hash) from a shared qBittorrent config. Never share `secrets/` or `.env`.

## Look up an exit code

Run `echo "exit $?"` right after a command to see its exit code. `0` means success. Every command's codes are in [Commands](commands.md).

| Command | Exit | Meaning and where to go |
|---|---|---|
| `start-stack.sh` | `1` | [Refused or failed](#the-stack-wont-start); rolled back if containers were created |
| | other | [A Compose or engine command failed](#the-stack-wont-start); rolled back if containers were created |
| `check-connection.sh` | `1` | [Failed check](#exit-1-fail); nothing stopped |
| | `2` | [Could not check](#exit-2-unknown); nothing stopped |
| | `3` | [Leak](#exit-3-4-leak); every container stopped |
| | `4` | [Leak](#exit-3-4-leak), but the stop was incomplete: run `./stop-stack.sh --timeout 0` now |
| | `5` | [Not ready](#exit-5-not-ready); nothing stopped |
| `stop-stack.sh` | `1` | [Teardown incomplete](#stop-exit-1) |
| | `2` | [Removed, but a service did not exit cleanly](#stop-exit-2) |

`129`, `130` and `143` mean a hangup, Ctrl-C or `TERM` interrupted the command; a start rolls back first. Run it again.

## Look up a message

Search this page for the line's fixed text, or use this table.

| Line starts with | Go to |
|---|---|
| `FAIL: … within …s` | [The start runs out of time](#start-timed-out) |
| `Runtime:`, `stack-helpers:`, `select-countries:`, `dependency failed to start`, or another `FAIL:` from `./start-stack.sh` | [The stack won't start](#the-stack-wont-start) |
| `Runtime: no saved runtime` | [Saved runtime gone](#saved-runtime-missing) |
| `FAIL: download directory`, `FAIL: DOWNLOADS_PATH` | [VM folders](#the-vm-cannot-reach-your-folders-or-the-tun-device) |
| `LEAK:`, or a `FAIL:` about a leak or `--timeout 0 now` | [Leak](#exit-3-4-leak) |
| `FAIL:` or `WARN:` about the stack monitor | [Monitor not running](#monitor-not-running) |
| Other `FAIL:` from `./check-connection.sh` | [Check fails](#exit-1-fail) |
| `UNKNOWN:` | [Could not finish](#exit-2-unknown) |
| `NOT READY:` | [Not ready](#exit-5-not-ready) |
| `FAIL:` or `WARN:` from `./stop-stack.sh`, or `FAIL: automatic rollback was incomplete` | [Stopping the stack](#stopping-the-stack) |
| `WARN: GeoIP database is unavailable`, `Approx. location:  unavailable` | [Refresh the GeoIP database](maintenance.md#refresh-the-geoip-database) |
| `WARN: no … server in …`, `WARN: the exit server is in …`, `WARN: qBittorrent has no automatic tracker list yet`, `NOTE:`, `SKIP:` | [Not faults](#lines-that-are-not-faults) |
| `ALERT:` in the monitor log, or a `stack monitor:` notification | [Monitor alert](#monitor-alerts) |

## The stack won't start

<a id="vpn-app-on-mac"></a>
### A VPN app is running on your Mac

**You see:** `dependency failed to start: container … is unhealthy`, or `LEAK: the VPN exit address equals the Mac's public address (…)`.

**What it means:** A VPN app on your Mac, including Proton's, can block Gluetun's tunnel or trigger a leak stop.

**Fix:** Quit the VPN app, then start again.
```sh
./start-stack.sh
```
**More:** [Leak tripwires](verification.md#leak-tripwires)

<a id="dependency-unhealthy"></a>
### Gluetun never becomes healthy

**You see:** `dependency failed to start: container … is unhealthy`, and the start rolls back.

**What it means:** Gluetun did not reach Proton within its health grace period.

**Fix:** Before you touch DNS or health timeouts, rule out a [VPN app on your Mac](#vpn-app-on-mac), a wrong key and lost internet. The key file should be `44` bytes, or `45` with a trailing newline:
```sh
wc -c < secrets/wireguard_private_key
```
If your connection is slow to finish the first Proton handshake, raise `start_period` in Gluetun's `healthcheck` in `compose.yaml`; raising `STARTUP_TIMEOUT_SECONDS` alone cannot help because Compose aborts `up` before the timeout loop starts.

**More:** [Gluetun's healthcheck guide](https://github.com/qdm12/gluetun-wiki/blob/main/faq/healthcheck.md) · [Settings fixed in `compose.yaml`](configuration.md#settings-fixed-in-composeyaml)

<a id="start-timed-out"></a>
### The start runs out of time

**You see:** `FAIL: the stack did not become ready within …s`, or another summary ending in `within …s`:

- `FAIL: stack did not pass the live connection check within …s`
- `FAIL: the live connection check could not be completed within …s`
- `FAIL: Gluetun did not report healthy within …s (last status: …)`
- `FAIL: qBittorrent did not accept its non-forwarded VPN binding within …s`

**What it means:** The start retried until `STARTUP_TIMEOUT_SECONDS` ran out, then rolled back. In the default port-forwarding mode, `did not become ready` usually means NAT-PMP is off in your WireGuard configuration.

**Fix:** Look up the last `FAIL:`, `UNKNOWN:` or `NOT READY:` line above the summary. For `NOT READY: Gluetun has not been assigned a forwarded port yet` or `NOT READY: qBittorrent is parked on lo, the fail-closed binding used while the tunnel (re)connects` (common on a first start when NAT-PMP is off, since the seed config starts parked on `lo` with port `0` until a forwarded port arrives), [replace your key](maintenance.md#replace-the-wireguard-key) with one from a NAT-PMP configuration. For a restarting container, run these during the next start:
```sh
./stack-compose.sh ps
./stack-compose.sh logs qbittorrent
```
`doas: setresgid: Operation not permitted` means qBittorrent lost a capability: keep `CHOWN`, `SETUID`, `SETGID` and `KILL` in `compose.yaml`.

**More:** [Settings fixed in `compose.yaml`](configuration.md#settings-fixed-in-composeyaml)

### The start refuses before creating anything

**You see:** one of the lines below; no containers start.

**What it means:** The start checks files, settings and runtime first; a running stack keeps running.

**Fix:** Do what your line needs, then start again, repeating your `--runtime` flags on a first start.
```sh
./start-stack.sh
```

- `FAIL: .env is missing; …`: run `(umask 077 && cp .env.example .env)` and set `DOWNLOADS_PATH`.
- `FAIL: … must have mode 600`, `FAIL: secrets must have mode 700`: run `chmod 700 secrets`, then `chmod 600 .env secrets/wireguard_private_key`.
- `FAIL: secrets/wireguard_private_key is missing or empty`: [add your key](getting-started.md#add-your-proton-wireguard-key).
- `FAIL: 127.0.0.1:8080 is already in use …`: the port is fixed, so quit the program `lsof -nP -iTCP:8080 -sTCP:LISTEN` shows.
- `FAIL: none of the selected countries offers a … server; …`: common in Secure Core. Run `VPN_MODE=secure-core ./start-stack.sh --interactive` (or name your chosen mode); `D` picks the defaults for that mode.
- `FAIL: --interactive requires an interactive terminal`: from a script, use `VPN_MODE=secure-core ./start-stack.sh` and set `SERVER_COUNTRIES` in `.env`.
- `select-countries: … does not exist yet. …`: run `./start-stack.sh` once without `--interactive`.
- `Runtime: install Docker Compose 2.20 or newer …`, `Runtime: Podman requires a Docker Compose provider …`: update Docker Compose. For Podman, set `PODMAN_COMPOSE_PROVIDER` ([Runtime selection](configuration.md#runtime-selection)).
- `stack-helpers: Docker Engine 28.0.0 or newer is required …`: update the engine in your VM; older ones can expose `127.0.0.1` ports to your network. `./stop-stack.sh` still works.
- `FAIL: selected Podman connection is rootful`: use a rootless connection.
- `FAIL: container runtime preflight failed` (on start) or `FAIL: could not validate the selected container runtime` (on stop): the saved container VM is usually stopped, for example after a reboot. Start it (`colima start`, open Docker Desktop, or `podman machine start`) and retry.
- `Runtime: could not resolve … target …` or `Runtime: the selected context/connection now points to another endpoint; …`: restore the saved context or connection to its original socket (or start the VM if the context is unavailable while stopped). Do not delete `.runtime.json`: the old engine may still run the stack.
- `stack-helpers: lifecycle-exec: another stack lifecycle operation is running`: wait for the other start, stop or Compose command, which `pgrep -fl 'start-stack|stop-stack|stack-compose'` finds.

**More:** [Dry run: what it checks](verification.md#dry-run-what-it-checks)

### Gluetun control authentication fails

If startup rejects `gluetun/control-server-auth.toml`, compare it with the tracked [deny-all policy](../gluetun/control-server-auth.toml). Restore the regular file and its original contents. A missing or empty policy enables Gluetun's public defaults.

If the live check reports a successful unauthenticated control request, stop the stack. Check the policy and the control-server settings in [configuration](configuration.md#settings-fixed-in-composeyaml) before starting again. An unanswered request is inconclusive.

### qBittorrent's saved settings fail the start

**You see:** `FAIL: required qBittorrent setting is missing: …`, `FAIL: qBittorrent must be bound to lo or tun0 before startup` or `FAIL: unsafe qBittorrent setting must be false: …`.

**What it means:** A safety setting in qBittorrent's saved configuration changed, usually in the Web UI.

**Fix:** Stop the stack, back up the live file and diff it against the shipped seed. Reset each line a `FAIL:` names; other differences, such as the password hash, are fine.
```sh
./stop-stack.sh
diff qbittorrent/defaults/qBittorrent.conf qbittorrent/config/qBittorrent/config/qBittorrent.conf
```
**More:** [Enforced qBittorrent settings](configuration.md#qbittorrent-settings-the-stack-enforces)

<a id="podman-socket-forwarding"></a>
### Podman Compose refuses the machine

**You see:** `Runtime: Podman Compose requires the selected machine to forward its rootless socket; …`

**What it means:** Compose uses the machine's forwarded API socket, which follows the machine's `Rootful` setting, not your connection.

**Fix:** The line below must print `false`. If not, make the machine rootless with Podman's own settings (`podman machine set --help`). Meanwhile `./stop-stack.sh` still works; do not delete `.runtime.json` or change your default connection.
```sh
podman machine inspect podman-machine-default --format '{{.Rootful}}'
```
**More:** [Choose a runtime](getting-started.md#choose-a-runtime)

<a id="previous-runtime"></a>
### The start refuses to switch runtimes

**You see:** `Runtime: could not validate the previous runtime; …` or a similar `Runtime:` line, or `FAIL: could not open private monitor state: a monitor still owns the process lock`; then `FAIL: runtime switch was not safe; …`.

**What it means:** A switch needs the old runtime free of this stack's containers, monitor and checker. Without a saved runtime, an existing `podman-machine-default` connection counts as the old runtime, even on your first Docker start.

**Fix:** Start the old runtime, run `./stop-stack.sh` if anything remains, then retry. The block covers Podman before Colima; otherwise start the old Colima or Docker Desktop.
```sh
podman machine start
./start-stack.sh --runtime docker --context colima
```
**More:** [Switch runtimes](maintenance.md#switch-runtimes)

## The connection check fails

<a id="exit-1-fail"></a>
### The check fails

**You see:** a `FAIL:` line from `./check-connection.sh`, and exit status `1`.

**What it means:** By hand, a failed check stops nothing; under the monitor, it stops the stack.

**Fix:** Fix the cause below, then check again. Never turn off a check or change qBittorrent's binding to silence a `FAIL:` line.
```sh
./check-connection.sh
```

- `qBittorrent preference … has an unsafe value, expected …`: change it back under **Tools → Options**.
- `qBittorrent's listen port … is bound on …, not tun0, …` or `… which does not match tun0's current address`: qBittorrent started without `tun0`. Run `./stack-compose.sh restart qbittorrent`.
- `qBittorrent interface is '…', expected 'tun0'`: set the network interface back to `tun0` in the Web UI's advanced options.
- `Gluetun DNS must use only the explicit 1.1.1.1 upstream; …`, `Gluetun DNS search domains must be disabled (['.']); …`, `Gluetun /etc/resolv.conf …`, `Gluetun iptables/ip6tables …`: recreate the stack from the current Compose files: `./stop-stack.sh`, then `./start-stack.sh`.
- `unexpected published-port set:`, `container … does not share Gluetun's network namespace`: undo your `compose.yaml` changes, then stop and start the stack.
- `an unauthenticated host request to the Web UI returned HTTP …, expected 403`: programs on your Mac may control qBittorrent without a password. Run `./stop-stack.sh` and keep it stopped until you know why.
- `Gluetun is running in … mode, expected …`: you set another `VPN_MODE`. Check without it, or switch with `./start-stack.sh --interactive`.
- `the selected container runtime violates …`, `the Docker server cannot guarantee loopback-only publication`: see [Start refuses](#the-start-refuses-before-creating-anything).

**More:** [What the results mean](verification.md#what-the-results-mean)

<a id="exit-2-unknown"></a>
### The check could not finish

**You see:** an `UNKNOWN:` line, and exit status `2`.

**What it means:** A step could not run, so nothing was judged or stopped; usually the IP echo service, runtime or container VM did not answer.

**Fix:** Retry. If the Mac's lookup keeps failing, try another IP echo service that returns the bare address over HTTPS: `IP_CHECK_URL=https://ifconfig.me/ip ./check-connection.sh`.
```sh
./check-connection.sh
```
If `UNKNOWN: … from the container VM outside the tunnel; …` persists, the VM may be short on resources, lack an IPv4 HTTPS route to `IP_CHECK_URL`, or be rate-limited by the echo service. To reproduce the VM probe by hand (Docker shown; for Podman use `podman --connection NAME`):
```sh
image=$(docker --context colima inspect --format '{{.Image}}' "$(./stack-compose.sh ps -q gluetun)")
docker --context colima run --rm --init --pull=never --cap-drop ALL \
  --security-opt no-new-privileges --read-only --user 65534:65534 \
  --entrypoint timeout "$image" -k 2 25 wget --no-config --no-proxy \
  -4 -t 1 --max-redirect=0 --no-hsts -T 20 -qO- https://api.ipify.org
```

**More:** [What the results mean](verification.md#what-the-results-mean)

<a id="exit-3-4-leak"></a>
### A leak stopped the stack

**You see:** a `LEAK:` line, then `STOPPED: qBittorrent, the tracker synchronizer, and Gluetun` (exit `3`, followed by the last 20 lines of Gluetun's log when readable before removal) or `FAIL: … run ./stop-stack.sh --timeout 0 now` (exit `4`).

**What it means:** The live check saw an address that must never appear and stopped the stack. After exit `4`, a container may still run.

**Fix:** After exit `4`, finish the stop now; after exit `3`, run `./stop-stack.sh` to confirm. Find the cause below before you start again.
```sh
./stop-stack.sh --timeout 0
```

- `the VPN exit address equals the Mac's public address (…)`: usually a VPN app on your Mac exiting at the same address; [quit it](#vpn-app-on-mac). If none was running, treat it as a real leak and keep the stack stopped.
- `the VPN exit address equals the container VM's own public address (…)`: traffic bypassed the tunnel, unless a VPN carries the VM and exits at Gluetun's server. Treat it as a real leak: keep the stack stopped and run `git diff -- compose.yaml compose.docker.yaml compose.podman.yaml`.
- `the namespace reached the IPv6 internet outside the tunnel (…)`: the tunnel carries no IPv6, so this traffic bypassed it; the `NOTE:` line above lists the routes. Keep the stack stopped and look for local changes enabling IPv6.

**More:** [Leak shutdown](architecture.md#leak-shutdown)

<a id="exit-5-not-ready"></a>
### The stack is not ready

**You see:** a `NOT READY:` line, and exit status `5`.

**What it means:** The stack is fail-closed or mid-change, for example Gluetun reconnecting. A stopped or missing service gives `NOT READY: … has no container in this Compose project`.

**Fix:** If a message says `… has no container in this Compose project`, waiting or restarting qBittorrent will not bring it back: run `./start-stack.sh` (the stack requires all three services, including `trackers-sync`). Otherwise, wait a minute and check again; if it persists:
```sh
./stack-compose.sh logs --tail 100 gluetun
./stack-compose.sh restart qbittorrent
./check-connection.sh
```
The monitor stops the stack if this outlasts its grace window.

**More:** [What the results mean](verification.md#what-the-results-mean)

### Lines that are not faults

**You see:** a `NOTE:` or `SKIP:` line, or a `WARN:` about a country without servers, `the exit server is in …` or `no automatic tracker list yet`.

**What it means:** Information only; the start or check still passes.

**Fix:** No action needed for `NOTE:` and `SKIP:`. If a `WARN:` line persists, check the tracker sync and your countries:
```sh
./stack-compose.sh logs trackers-sync
./stack-compose.sh config | grep SERVER_COUNTRIES
```
In Gluetun's log, `ERROR [port forwarding] … [0/0] -> "-" [1]` at startup means success, and one `ERROR [port forwarding] failed: Connection refused.` at shutdown is expected.

**More:** [Tracker synchronization](maintenance.md#tracker-synchronization)

## A monitor alert, or the stack stopped by itself

<a id="monitor-alerts"></a>
### The monitor sent an alert

**You see:** a macOS notification starting `stack monitor:`, or `… monitor: ALERT: …` in `.monitor/monitor.log`.

**What it means:** The monitor reports what it saw and did, to your `MONITOR_ALERT_COMMAND` if you set one.

**Fix:** Read the log around the alert, then find it below:
```sh
tail -n 50 .monitor/monitor.log
```

| Alert | What to do |
|---|---|
| `the live check failed; …`, `the stack stayed degraded for over …s`, `the stack stayed not ready for over …s` | The stack is removed. Find the cause in the log, then start again. |
| `LEAK: …` | The stack was stopped. See [Leak](#exit-3-4-leak). |
| `… verified teardown failed (exit …); …` | Removal failed, often over another command's lock; the monitor retries. Once that command ends, run `./stop-stack.sh --timeout 0`. |
| `the live check has been unmade … times in a row; …` | Nothing stopped. Restore the network path, then run `./check-connection.sh`. |
| `the containers' state has been unreadable … times in a row; …` | Nothing stopped; the VM may be down. Once it is back, the monitor resumes at its next poll. |

**More:** [Continuous watch](verification.md#continuous-watch)

<a id="monitor-not-running"></a>
### The monitor is not running

**You see:** `WARN: the stack monitor …` or `FAIL: the stack monitor exited …` at the end of a start, or no monitor when you check.

**What it means:** Nothing watches the stack. Causes: an alert teardown, `MONITOR_DISABLE=1`, a Mac restart, or a hand-started monitor without `nohup` whose terminal closed.

**Fix:** Read the end of the log, then start again; that re-verifies the stack, restarts qBittorrent and launches a new monitor.
```sh
tail -n 20 .monitor/monitor.log
./start-stack.sh
```
To bring back only the monitor, see the [`monitor-stack.sh` reference](commands.md#monitor-stacksh).

`WARN: the stack monitor did not start; its private state is unsafe or unavailable` means something in `.monitor/` is a link, belongs to another user or cannot be opened. Inspect it before you repair it; never delete `lifecycle.guard` or `monitor.guard` to get around an error.

**More:** [Check that the monitor is running](maintenance.md#check-that-the-monitor-is-running)

## qBittorrent and downloads

<a id="web-ui-wont-load"></a>
### The Web UI at 127.0.0.1:8080 does not load

**You see:** your browser cannot connect to `http://127.0.0.1:8080`.

**What it means:** The Web UI exists only on your Mac's loopback address, and only while Gluetun's container runs.

**Fix:** Check that all three containers run and pass the live check. Use exactly `http://127.0.0.1:8080`: there is no HTTPS, and other devices cannot reach it.
```sh
./stack-compose.sh ps
./check-connection.sh
```
**More:** [Open qBittorrent](getting-started.md#open-qbittorrent)

<a id="lost-password"></a>
### You lost the qBittorrent password

**You see:** the Web UI rejects your password, or you no longer have the temporary one.

**What it means:** Until you set your own password, qBittorrent logs a temporary one at each start; deleting the stored hash brings that back.

**Fix:** If you never set a password, read the temporary one:
```sh
./stack-compose.sh logs qbittorrent
```
To reset a password you set, delete its hash while the stack is stopped:
```sh
./stop-stack.sh
sed -i '' '/^WebUI\\Password_PBKDF2=/d' qbittorrent/config/qBittorrent/config/qBittorrent.conf
./start-stack.sh
./stack-compose.sh logs qbittorrent
```
Then sign in as `admin` and set your own password.

**More:** [Open qBittorrent](getting-started.md#open-qbittorrent)

<a id="forwarded-port"></a>
### Downloads are slow or stall

**You see:** few peers and no incoming connections, or `NOT READY: Gluetun has not been assigned a forwarded port yet` or `NOT READY: qBittorrent is parked on lo, …` again and again (including on a first start when NAT-PMP is off).

**What it means:** Incoming peers need Proton's forwarded port: `port-forwarding` mode with NAT-PMP on.

**Fix:** Read the forwarded port:
```sh
./stack-compose.sh exec gluetun cat /tmp/gluetun/forwarded_port
```
If it is empty or `0`, restart Gluetun and check again:
```sh
./stack-compose.sh restart gluetun
./check-connection.sh
```
If Gluetun never gets one, replace your key with one from a NAT-PMP configuration. For a slow, distant exit, pick fewer, nearer countries with `./start-stack.sh --interactive`.

**More:** [Replace the WireGuard key](maintenance.md#replace-the-wireguard-key)

## Stopping the stack

`WARN: Compose could not render this project …` is harmless: the stop finds the containers by label. Fix `compose.yaml` or `.env` before the next start.

### The stop takes a long time

**You see:** `Stopping qbittorrent (up to …s for a graceful exit)...`, then nothing for minutes.

**What it means:** qBittorrent gets up to 30 minutes to save its state but usually exits in seconds. If every stop waits here, check its `KILL` capability in `compose.yaml`.

**Fix:** Wait if you can, or press Ctrl-C and stop at once; qBittorrent may lose progress since its last save.
```sh
./stop-stack.sh --timeout 0
```
**More:** [`stop-stack.sh` reference](commands.md#stop-stacksh)

<a id="stop-exit-2"></a>
### The stop finished with exit 2

**You see:** `WARN: the stack is stopped and removed, but not every service exited cleanly`, after `WARN: … ignored SIGTERM for …s and had to be killed` or `WARN: … exited with status …`.

**What it means:** The stack is gone, but a service exited uncleanly, as expected after `--timeout 0`. A killed qBittorrent may lose progress since its last save.

**Fix:** Read the `Last log lines from …:` block above, or qBittorrent's own log.
```sh
tail -n 50 qbittorrent/config/qBittorrent/data/logs/qbittorrent.log
```
**More:** [Teardown](architecture.md#teardown)

<a id="stop-exit-1"></a>
### The stop finished with exit 1

**You see:** `FAIL: the stack is not fully torn down`, after a line such as `FAIL: could not stop …`, `FAIL: containers from this project still exist; …` or `FAIL: something still answers on 127.0.0.1:8080`. A start whose rollback failed prints `FAIL: automatic rollback was incomplete; …`.

**What it means:** A container could not be stopped or still exists, or something answers on the Web UI port.

**Fix:** Stop without a grace period and list what is left. After `FAIL: neither Compose nor the project labels could be read; …`, start the container VM first. If only the port is taken, `lsof -nP -iTCP:8080 -sTCP:LISTEN` finds the program.
```sh
./stop-stack.sh --timeout 0
./stack-compose.sh ps -a
```
**More:** [`stop-stack.sh` reference](commands.md#stop-stacksh)

<a id="saved-runtime-missing"></a>
### The saved runtime record is gone

**You see:** `Runtime: no saved runtime; …`, or commands act on Podman although you use Docker.

**What it means:** Without `.runtime.json`, commands fall back to the Podman connection `podman-machine-default`, which may be the wrong engine.

**Fix:** Stop on the runtime the stack was started on: the block is for Colima, and Podman takes `--runtime podman --connection podman-machine-default`. The stop warns `no saved runtime record; …` and saves nothing; your next start with `--runtime` saves a new record.
```sh
./stop-stack.sh --runtime docker --context colima
```
If a record exists and differs, the stop fails with `the explicit target differs from the saved .runtime.json; omit --runtime to stop the saved target`.

**More:** [Switch runtimes](maintenance.md#switch-runtimes)

## Mac, VM and reboots

### The stack is gone after a reboot or VM restart

**You see:** the Web UI does not load, the live check reports `NOT READY:`, or `./start-stack.sh` / `./stop-stack.sh` fails with `FAIL: container runtime preflight failed` or `FAIL: could not validate the selected container runtime` after your Mac or the container VM restarted.

**What it means:** The container VM may still be stopped. Both Docker and Podman leave the stack down after a reboot, even when the VM starts automatically.

**Fix:** Start the container VM (`colima start`, open Docker Desktop, or `podman machine start`), then start and verify the stack:
```sh
./start-stack.sh
```
**More:** [After a reboot or VM restart](maintenance.md#after-a-reboot-or-vm-restart)

### The VM cannot reach your folders or the TUN device

**You see:** `FAIL: download directory …` or `FAIL: DOWNLOADS_PATH must be an absolute path`, write errors in qBittorrent, or Gluetun cannot open `/dev/net/tun`.

**What it means:** The start checks the folder on your Mac, but the containers see only folders the VM shares: your home folder on Colima by default, Docker Desktop's file-sharing list, or the Podman machine's mounts.

**Fix:** Set `DOWNLOADS_PATH` to an absolute path for a dedicated folder such as `$HOME/Torrents`. Keep the checkout and its private files outside that folder. Preflight resolves aliases and rejects overlap with protected directories. On Colima, set `dir` to your downloads folder, then check that the VM sees it and the TUN device:
```sh
dir="$HOME/Torrents"
mkdir -p "$dir"
colima ssh -- ls -ld "$dir"
colima ssh -- ls -l /dev/net/tun
```
On rootless Podman, run `podman machine ssh podman-machine-default ls -ld "$dir"` and `podman machine ssh podman-machine-default ls -l /dev/net/tun`, and keep `label=disable` in `compose.podman.yaml` so SELinux does not deny `/dev/net/tun` or macOS bind mounts. A folder outside your home folder needs a writable VM mount first. The checkout folder, which holds `qbittorrent/config`, must be shared and writable too.

**More:** [Change the downloads folder](maintenance.md#change-the-downloads-folder)
