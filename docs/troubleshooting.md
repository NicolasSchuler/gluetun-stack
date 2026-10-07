# Troubleshooting

Symptom → cause → command.

## Startup

**`FAIL: could not inspect the active Podman connection`**
The Podman machine is not running, or no connection is selected.

```sh
podman machine start
podman system connection default podman-machine-default
podman info --format '{{.Host.Security.Rootless}}'   # must print true
```

**`FAIL: the active Podman connection is rootful`**
A rootful connection is selected. The scripts refuse it: against a different
engine they would inspect nothing, find nothing, and report a running stack as
stopped. Select `podman-machine-default` as above.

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
settings](./configuration.md#6-qbittorrent-configuration). Do not overwrite live
state without a backup.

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
IPv6 route/probe check was inconclusive, Podman info/list/inspect failed, or
the namespace tables or qBittorrent preferences could not be read. Later
checks may not have run; there is no complete verdict. Retry, or point the
lookup elsewhere:

```sh
IP_CHECK_URL=https://ifconfig.me/ip ./check-connection.sh
```

The service must return the bare address as plain text over HTTPS and IPv4.
Some return HTML to clients they do not recognize, so both answers are checked
for being IPv4 literals; an HTML body is reported as an unmade check rather than
compared.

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
One of the two [leak triggers](./architecture.md#leak-shutdown) fired and the
stack was stopped. On exit `4` something could not be stopped:

```sh
./stop-stack.sh --timeout 0
```

If the message names a *public address*, first confirm the Mac is not itself on
the same VPN — that produces a legitimate match and a deliberate fail-closed
shutdown. Disconnect the host VPN and start again.

If it names *IPv6 outside the tunnel*, the namespace reached the IPv6 internet,
which Proton's WireGuard tunnel does not carry. Check whether anything in
`compose.yaml` enabled IPv6 for Gluetun, and inspect the connection log:

```sh
./stack-compose.sh logs --tail 100 gluetun
```

For a manual probe on a running diagnostic stack:

```sh
./stack-compose.sh exec gluetun wget -qO- -T 15 https://api6.ipify.org  # expect failure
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
Compose or `podman inspect` kept failing, so the monitor could not observe the
containers at all — a stopped or restarting Podman machine, or a Mac that woke
up before it. The stack itself is untouched: an engine that cannot be read says
nothing about where traffic is going, so this is never a teardown. Bring the
Podman machine back (`podman machine start`) and the monitor picks up on its
next tick; the alert repeats only after the counter resets.

**The monitor stopped the stack: `ALERT: … stayed degraded`**
A container was down, or Gluetun unhealthy, for longer than
`MONITOR_UNHEALTHY_GRACE_SECONDS` (default 180 s). The stack came down through
`stop-stack.sh`, not a leak verdict — look in `.monitor/monitor.log` and
Gluetun's logs for what kept the tunnel from recovering, then
`./start-stack.sh` again.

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

```sh
./stack-compose.sh logs --tail 20 qbittorrent
```

This is also the expected outcome of `--timeout 0`.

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
podman ps -a --filter label=com.docker.compose.project=gluetun-stack
podman rm --force <id>
```

## Host and filesystem

**TUN or bind-mount denial**
Inspect `/dev/net/tun` inside the VM and check for SELinux denials. Retain
`label=disable` until a narrower configuration is proven — see
[Architecture → Security model](./architecture.md#security-model).

**Write errors**
Verify `DOWNLOADS_PATH`, `qbittorrent/config`, and their contents remain
writable through rootless Podman.
