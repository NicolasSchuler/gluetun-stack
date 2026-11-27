# Troubleshooting

Symptom → cause → command.

## Startup

**The saved runtime is unavailable or its endpoint changed**

Inspect the exact target, without changing your global default:

```sh
podman --connection podman-machine-default info --format '{{.Host.Security.Rootless}}'
docker context inspect colima
docker --context colima info
# For Desktop, substitute desktop-linux for colima.
```

Restore/start the intended VM and the saved name/endpoint explicitly. Podman
must be rootless. Docker is allowed to be rootful inside its local VM. A changed
or missing target is an unmade check, never proof that the stack stopped. Do not
blindly delete `.runtime.json` or switch global defaults: the previous engine
may still contain a running stack.

If `.runtime.json` itself is gone, commands fall back to the legacy Podman
target, which may be the wrong engine. To stop the stack, name the target it was
started on:

```sh
./stop-stack.sh --runtime docker --context colima
./stop-stack.sh --runtime podman --connection podman-machine-default
```

`stop-stack.sh` warns `no saved runtime record; stopping the explicitly selected
… target` and does not save the target. If a record exists, the explicit target
must match it, otherwise the stop fails with `the explicit target differs from
the saved .runtime.json; omit --runtime to stop the saved target`; omit
`--runtime` then.

**The stack is not running after Colima or Docker Desktop restarted**
Expected on Docker. The Docker overlay sets `restart: "no"`, so the daemon never
restores the stack when it starts; a restore would skip health ordering,
startup verification, and the monitor. Run `./start-stack.sh`. On Podman,
`restart: unless-stopped` applies; see [Restart and reboot
behavior](./maintenance.md#restart-and-reboot-behavior).

**Switch refused because the previous target is unreadable or still occupied**

Restore the previous target, run `./stop-stack.sh`, and verify teardown. Stopped
project containers and active monitor/checker processes also block a switch.
Follow [Changing runtimes](./getting-started.md#changing-runtimes); no image or
data migration/deletion is performed.

**Podman Compose refuses the machine API forwarding setting**

A rootless SSH connection alone is insufficient: Podman's forwarded API socket
follows the machine's separate `Rootful` setting. Inspect the local machine
matching the saved endpoint's SSH port (often `podman-machine-default`):

```sh
podman machine inspect podman-machine-default --format '{{.Rootful}}'
```

This must print `false`. Restore rootless API forwarding using Podman's machine
configuration procedure before Compose operations. Missing, ambiguous, or
unreadable machine metadata also fails closed. `./stop-stack.sh` can still use
direct project-label teardown on the pinned rootless connection when Compose
is refused because forwarding is rootful. Do not change global defaults or
delete `.runtime.json` to bypass this guard.

**Compose provider rejected**

Install/use the `docker compose` plugin or modern standalone `docker-compose`
2.20+. For Podman, set `PODMAN_COMPOSE_PROVIDER` to the modern standalone
`docker-compose` executable if the machine selects Python `podman-compose`.
Startup and monitoring need Docker Compose's JSON output.

**Docker Engine version rejected**

Upgrade the Docker server inside the VM to 28.0.0 or later. Earlier servers
can expose localhost-published ports to other systems on the same network.
`./stop-stack.sh` can still stop the stack on the older server.

**`Docker DNS must use only the explicit 1.1.1.1 upstream`**

The running Gluetun container lacks the Docker DNS containment setting or was
created with different upstreams. Recreate it with `./start-stack.sh`, which
includes `compose.docker.yaml`. A restart alone does not apply Compose DNS
changes. Do not remove this check or use inherited host DNS: Docker can forward
those queries outside the VPN namespace. See [DNS privacy](./maintenance.md#dns-privacy).

**`secrets/wireguard_private_key is missing or empty`, or a mode complaint**
The file must contain only the WireGuard `PrivateKey` value, `secrets/` must be
mode `700`, and the key file mode `600`. See
[Getting started](./getting-started.md#3-add-the-proton-wireguard-key).

**`dependency failed to start: container … is unhealthy`**
Gluetun did not connect within its health grace period, so Compose gave up on
the services waiting for it.

```sh
./stack-compose.sh logs gluetun
```

Repeated `startup check` DNS timeouts can be a consequence of a non-working
tunnel. Check key validity and host connectivity before changing DNS or health
timeouts; the [upstream healthcheck guide](https://github.com/qdm12/gluetun-wiki/blob/main/faq/healthcheck.md)
lists the possible causes. The first 2026-10-11 Colima attempt reached this
state. The user then identified their host VPN as blocking other VPNs; a retry
after they disconnected it established healthy full-stack operation without
changing the Proton key, DNS override or timeouts. See the
[live results and remaining findings](./verification.md#colima-live-results-2026-10-11).

If the first Proton handshake is legitimately slow on this network, raise
`start_period` in the Gluetun `healthcheck` block in `compose.yaml` — **not**
`STARTUP_TIMEOUT_SECONDS`. Compose aborts the whole `up` on an unhealthy
dependency before the script's own budget is ever consulted.

**Startup sits on `Running the live connection check...` while a container
restarts**
Not a hang. The check re-runs every five seconds until
`STARTUP_TIMEOUT_SECONDS`, and a container in a restart loop can never satisfy
it, so the wait runs to the deadline and rolls the stack back. Name the loop
while it is still up:

```sh
./stack-compose.sh ps
./stack-compose.sh logs qbittorrent
```

`doas: setresgid: Operation not permitted` means qBittorrent lost a capability
its image needs to drop privileges. It must keep `CHOWN`, `SETUID`, `SETGID`,
and `KILL` through `cap_drop: ALL` — see
[`compose.yaml` constants](./configuration.md#3-composeyaml-constants).

**`FAIL: none of the selected countries offers a secure-core server`** (or
another mode)
The recorded country list has no server in the mode you selected — typically
after switching to Secure Core with `VPN_MODE=` instead of the menu. Pick
countries the mode offers:

```sh
./start-stack.sh --interactive     # the picker only lists compatible countries
```

**`FAIL: 127.0.0.1:8080 is already in use by another program`**
Something other than this stack answers on the Web UI port, so a fresh start
would publish qBittorrent behind it and teardown could never verify the port
was released. Find and stop it:

```sh
lsof -nP -iTCP:8080 -sTCP:LISTEN
```

**`FAIL: required qBittorrent setting is missing: …`**
or **`FAIL: qBittorrent must be bound to lo or tun0 before startup`**
A required setting was changed in the Web UI. Compare the live configuration
against the seed:

```sh
diff qbittorrent/defaults/qBittorrent.conf \
     qbittorrent/config/qBittorrent/config/qBittorrent.conf
```

The two files legitimately diverge — the live one gains a password hash, the
session port, and the tracker list — so look only at the [enforced
settings](./configuration.md#6-qbittorrent-configuration). Do not share the diff
or live file without redacting the Web UI password hash, and do not overwrite
live state without a backup.

**`FAIL: qBittorrent preference random_port is true, expected false` during reconnect**
Fixed in code; the fix has not been re-verified live. The 2026-10-11 live test
showed that the port-forward down hook parks qBittorrent on `lo` with port `0`
and that qBittorrent's API reports `random_port` as `port == 0`, so the parked
state read as `random_port=true`. The checker then exited `1`, and a monitor
sampling that state tore the stack down instead of granting reconnect grace.
The checker now exempts `random_port` only when the interface is exactly `lo`
and the listen port is exactly `0`; that state reports `NOT READY` (exit `5`).
If this message still appears, the interface is not `lo` or the port is not `0`,
so qBittorrent really is in random-port mode: treat it as a real violation of
the [enforced settings](./configuration.md#6-qbittorrent-configuration). Do not
disable preference checks or change the binding to work around it. See the
[finding and evidence limits](./verification.md#parked-reconnect-state-exited-1-fixed-in-code-live-re-check-pending).

**`FAIL: automatic rollback was incomplete`**
Startup failed *and* the rollback failed. Containers may still exist.

```sh
./stop-stack.sh --timeout 0
```

**Country menu reports a missing catalog**
Gluetun writes `state/servers/protonvpn.json` itself, so `--interactive` needs
one ordinary run first.

```sh
./start-stack.sh          # plain, once
./start-stack.sh --interactive
```

**`--interactive requires an interactive terminal`**
It was run without a TTY — from a script, a pipe, or a non-interactive session.
Use `VPN_MODE=…` instead, which is recorded the same way the menu would record
it. Countries have no unattended equivalent — a `SERVER_COUNTRIES=` override
applies to that run only, so set it in `.env` directly if it needs to stick.

## Verification

**`check-connection.sh` exited `2`**
Nothing is necessarily wrong with the stack. Exit `2` is an *unmade* check, not
a failed one: the Mac could not reach `IP_CHECK_URL`, it is not an `https://`
URL, the lookup answered with something that is not an IPv4 address, the Web UI
probe returned no status, the
IPv6 route/probe check was inconclusive, engine info/list/inspect failed, or
the namespace tables or qBittorrent preferences could not be read, or the
container VM's own public address could not be measured (see the next entry).
Later checks may not have run; there is no complete verdict. Retry, or point the
lookup elsewhere:

```sh
IP_CHECK_URL=https://ifconfig.me/ip ./check-connection.sh
```

The service must return the bare address as plain text over HTTPS and IPv4.
Some return HTML to clients they do not recognize, so both answers are checked
for being IPv4 literals; an HTML body is reported as an unmade check rather than
compared.

**`UNKNOWN: could not complete the IPv4 request from the container VM outside the tunnel`**
(or `could not identify Gluetun's image`, or `… did not answer the container VM
with an unambiguous IPv4 address`)
The leak check also asks the echo service for the container VM's own public
address, from a throwaway container on the selected engine's default network,
outside the tunnel, and could not get an answer. The Mac comparison had already
passed, so this is an unmade check, not evidence of a leak, and it never stops
the stack. Likely causes: the engine cannot run a container right now (a VM that
is low on resources or just restarted), the VM has no IPv4 HTTPS path to
`IP_CHECK_URL`, or the echo service rate-limits the three requests each check
makes. Retry first. To reproduce the request by hand (Docker shown; for Podman
use `podman --connection NAME`):

```sh
image=$(docker --context colima inspect --format '{{.Image}}' "$(./stack-compose.sh ps -q gluetun)")
docker --context colima run --rm --pull=never --cap-drop ALL \
  --security-opt no-new-privileges --read-only --user 65534:65534 \
  --entrypoint timeout "$image" -k 2 25 wget --no-config --no-proxy \
  -4 -t 1 --max-redirect=0 --no-hsts -T 20 -qO- https://api.ipify.org
```

`start-stack.sh` retries exit `2` until its deadline and then rolls back, so a
persistent failure here keeps startup from committing. Under the monitor it is
the usual unmade-check path: retried, and an alert after
`MONITOR_MAX_CONSECUTIVE_UNKNOWN` in a row.

**`check-connection.sh` exited `5` — `NOT READY:`**
The stack is fail-closed or between two states, and nothing is leaving where it
should not: qBittorrent is parked on `lo` (the port-forward down command does
this while Gluetun reconnects), Gluetun has not been assigned a forwarded port
or qBittorrent has not applied it yet, `tun0` is missing, nothing listens on
the torrent port yet, or a container is restarting. Wait a minute and run the
check again. The monitor does the same, and only tears the stack down if the
state outlasts `MONITOR_UNHEALTHY_GRACE_SECONDS`. If it persists:

```sh
./stack-compose.sh logs --tail 100 gluetun     # reconnect loop? port forwarding errors?
./stack-compose.sh restart qbittorrent         # rebinds against a healthy tunnel
./check-connection.sh
```

**`FAIL: qBittorrent preference … is …, expected …`**
A safety setting was changed in the Web UI, which applies immediately — for
example "Run external program" or a subnet authentication whitelist. Change it
back under **Tools → Options**; the [enforced
settings](./configuration.md#6-qbittorrent-configuration) list what each must
be.

**`FAIL: qBittorrent's listen port … is bound on …, not tun0`**
or **`NOT READY: tun0 does not exist in Gluetun's namespace`**
or **`NOT READY: nothing in Gluetun's namespace listens on qBittorrent's port …`**
The preference says `tun0`, but the socket observed in the namespace disagrees.
libtorrent binds every interface when the configured one is missing as the
session starts, so this usually means qBittorrent came up while `tun0` was gone
— a Gluetun reconnect, or a restart race. It is not a leak: the firewall still
blocks `eth0` egress. The last two are re-observed three times before they are
reported, so a socket that simply had not been re-bound yet does not get here.
Restarting qBittorrent against a healthy tunnel rebinds it:

```sh
./stack-compose.sh exec gluetun ip -o addr show tun0   # tun0 exists and has an address?
./stack-compose.sh restart qbittorrent
./check-connection.sh
```

**`check-connection.sh` exited `3` or `4` — `LEAK:`**
One of the [leak triggers](./architecture.md#leak-shutdown) fired and the
stack was stopped. On exit `4` something could not be stopped:

```sh
./stop-stack.sh --timeout 0
```

If the message says `the VPN exit address equals the Mac's public address`,
first confirm the Mac is not itself on the same VPN — that produces a
legitimate match and a deliberate fail-closed shutdown. Disconnect the host VPN
and start again.

If it says `the VPN exit address equals the container VM's own public address`,
the namespace's traffic is leaving through the VM's own connection instead of
the tunnel. Treat it as a real leak. The only benign explanation is a host VPN
that carries the VM's traffic and happens to use the same exit server as
Gluetun, and the Mac comparison would normally report that case first. A VM
attached directly to the LAN, such as Colima's bridged network address mode,
can differ from the Mac's address, which is why this second comparison exists.

If it names *IPv6 outside the tunnel*, the namespace reached the IPv6 internet,
which Proton's WireGuard tunnel does not carry. Check whether anything in
`compose.yaml` enabled IPv6 for Gluetun, and inspect the connection log:

```sh
./stack-compose.sh logs --tail 100 gluetun
```

For a manual probe on a running diagnostic stack:

```sh
./stack-compose.sh exec gluetun wget --no-config --no-proxy --no-hsts \
  -6 -t 1 --max-redirect=0 -qO- -T 15 https://api6.ipify.org  # expect failure
```

**`WARN: the stack monitor did not start`** or **`… did not complete initial verification`**
The stack passed startup's live check, but it is either unwatched or the monitor
could not establish a stable handoff state. `start-stack.sh` requires both a
live monitor lock and its readiness marker — written only after a fresh stable
check — before it reports continuous verification. It prints the last monitor
log lines when that does not happen. Fix the reported `MONITOR_*` or network
problem and start the monitor by hand, or run `./start-stack.sh` again:

```sh
tail -20 .monitor/monitor.log
nohup ./monitor-stack.sh </dev/null >/dev/null 2>&1 &
```

The monitor opens its own log safely. A private-state error means a directory
or file is linked, has the wrong owner, or cannot be accessed. Inspect that
path before repairing it; do not copy a legacy `state/monitor` lock into
`.monitor/` or work around the check with an external log redirection.

**`ALERT: the live check has been unmade … the stack is running unverified`**
The stack monitor ran the live check and it could not complete — repeatedly.
Nothing is wrong with the stack by that fact alone (that is the `exited 2`
case above), but the last *verified* state is stale.
Find out what has been failing, and run the check by hand once the Mac's
network path is back:

```sh
tail -50 .monitor/monitor.log
./check-connection.sh
```

**`ALERT: the containers' state has been unreadable … the stack is running unwatched`**
Compose or engine inspect kept failing, so the monitor could not observe the
containers at all — a stopped or restarting runtime VM, or a Mac that woke
up before it. The stack itself is untouched: an engine that cannot be read says
nothing about where traffic is going, so this is never a teardown. Bring the
selected VM back and the monitor picks up on its
next tick; the alert repeats only after the counter resets.

**The monitor stopped the stack: `ALERT: … stayed degraded`**
A container was down, or Gluetun unhealthy, for longer than
`MONITOR_UNHEALTHY_GRACE_SECONDS` (default 180 s). The stack came down through
`stop-stack.sh`, not a leak verdict — look in `.monitor/monitor.log` and
Gluetun's logs for what kept the tunnel from recovering, then
`./start-stack.sh` again. On Docker a container that exits is not restarted
(the overlay sets `restart: "no"`), so an exit ends this way once the grace
window passes.

The monitor stops the containers immediately before calling `stop-stack.sh`. If
the log shows `verified teardown failed` (for example because an operator's
Compose command held the lifecycle lock), the containers are already stopped and
the monitor retries; run `./stop-stack.sh` once the other command has finished.

**`ALERT: LEAK: …` in `.monitor/monitor.log`**
The monitor's periodic or event-driven check hit the same trigger as the
manual `exited 3 or 4 — LEAK:` case above: the checker tore the stack
down itself and the monitor only reported it. Treat it exactly like a manual
leak verdict.

**`NOTE: … does not list the exit address`**
Not a fault. The Proton catalog records the addresses Gluetun connects *to*,
which need not be the address it exits from, and a server added since Gluetun
last wrote the catalog is missing from it. The check still passes. Refresh the
catalog by starting the stack again, or point `PROTON_CATALOG_PATH` elsewhere.

**`WARN: the exit server is in … which is not in SERVER_COUNTRIES`**
The catalog identified the server, and its country is outside your selection.
In Secure Core this is reported as a `NOTE` instead and is expected — the
matched server is the entry hop, not the exit. Outside Secure Core, check what
`.env` actually records:

```sh
./stack-compose.sh config | grep SERVER_COUNTRIES
```

**`FAIL: unexpected published-port set`**
Something published a port beyond `8080/tcp -> 127.0.0.1:8080`. Check
`compose.yaml` for added `ports:` entries and confirm no other container joined
the namespace.

**Tests fail on a fresh clone**
Tests create their own dotenv and catalog fixtures; no initial VPN startup is
needed. Check the Python version, local process permissions, and permission to
bind an ephemeral loopback port for the HTTP timeout regression.

**Monitor tests report `Operation not permitted: ps`**
The test environment blocks local process inspection. The monitor uses `ps`
to validate process identity, and its lifecycle tests exercise real child
processes. Re-run the affected tests outside that restriction; no Podman VM
or network is needed for test execution.

**`ImportError: Start directory is not importable: '…/tests'`**
`-t .` was passed. `tests/` has no `__init__.py`:

```sh
python3 -m unittest discover -s tests     # not -t .
```

## Networking and transfers

**Port forwarding unavailable**
Confirm port-forwarding mode is selected and that the Proton-generated
configuration had NAT-PMP enabled.

```sh
./stack-compose.sh logs --tail 100 gluetun
./check-connection.sh
```

**Downloads stall with no incoming peers; the forwarded port reads `0`**
Gluetun's port-forward up command never fired, or the tunnel reconnected and the
down command set the port to `0` without a subsequent up.

```sh
./stack-compose.sh exec gluetun cat /tmp/gluetun/forwarded_port
./stack-compose.sh restart gluetun
./check-connection.sh
```

**No server found in Secure Core mode**
The configured country list contains no currently available Secure Core exit —
Proton offers them in seven of the thirteen shipped countries. Startup catches
this before creating containers once Gluetun has written its catalog. Broaden the
list with `./start-stack.sh --interactive` (`D` restores the full template, and
the picker only shows countries the mode actually offers), or inspect Gluetun's
server list.

**Distant or slow exit**
Narrow the country list with `./start-stack.sh --interactive` and retest before
changing MTU or other tunnel internals. `D` puts the full template back if the
narrower set turns out worse. See [VPN modes → Country
selection](./vpn-modes.md#country-selection).

## Teardown

**`./stop-stack.sh` exited `2`**
The stack *is* down and removed — a service just did not exit cleanly, usually
because it ignored `SIGTERM` for its whole grace window and was killed (status
`137`). A killed qBittorrent may not have written its session state.

Because `stop-stack.sh` has already removed the containers and their Compose logs,
check the final log lines `stop-stack.sh` printed to stderr before removal, or
inspect qBittorrent's persistent log directory under
`qbittorrent/config/qBittorrent/data/logs/`.

This is also the expected outcome of `--timeout 0` on running containers.

**`WARN: gluetun exited with status 1` and `Shutdown timed out` in its log**
Gluetun's port-forwarding *down* command could not reach qBittorrent's Web API.
That is expected during teardown — qBittorrent is stopped first, deliberately —
so the command is configured to fail immediately on it: wget treats a refused
connection as a fatal error it never retries, so the two `--tries=2` buys only
cover a mid-session hang, not the dead teardown target. If it is retrying
instead, the attempts outlast Gluetun's fixed 5-second shutdown budget and the
process is torn down mid-shutdown. Check that `VPN_PORT_FORWARDING_DOWN_COMMAND`
in `compose.yaml` carries no `--retry-connrefused`; the single
`ERROR [port forwarding] failed: Connection refused.` line that remains is the
expected one.

Unrelated but adjacent in the same log: `ERROR [port forwarding] … URL:http://…
[0/0] -> "-" [1]` at *startup* is `wget -nv` reporting **success** on stderr,
which Gluetun tags as `ERROR`. The port was applied.

**`WARN: Compose could not render this project … finding its containers by label instead`**
`.env` is missing or broken, or `compose.yaml` does not render. Teardown still
works: the containers are found by their Compose labels and removed directly.
Fix `.env` before the next start.

**`./stop-stack.sh` exited `1`**
Teardown is incomplete: a container could not be stopped or still exists, or
something still answers on `127.0.0.1:8080`.

```sh
./stack-compose.sh ps -a
./stop-stack.sh --timeout 0
```

## Host and filesystem

**TUN or bind-mount denial**
Inspect `/dev/net/tun` inside the selected VM. For Podman, check for SELinux
denials and retain its overlay's `label=disable` until a narrower configuration
is proven. Docker does not use that workaround — see
[Architecture → Security model](./architecture.md#security-model).

**Write errors**
Verify `DOWNLOADS_PATH`, `qbittorrent/config`, and their contents remain
shared with write access through the selected VM. For Colima, external
downloads paths need an explicit writable mount; for Desktop, check File sharing.
