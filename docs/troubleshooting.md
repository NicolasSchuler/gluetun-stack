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

**`FAIL: required qBittorrent setting is missing: …`**
or **`FAIL: qBittorrent must be bound to lo or tun0 before startup`**
A required setting was changed in the Web UI. Compare the live configuration
against the seed:

```sh
diff qbittorrent/defaults/qBittorrent.conf \
     qbittorrent/config/qBittorrent/config/qBittorrent.conf
```

The two files legitimately diverge — the live one gains a password hash, the
session port, and the tracker list — so look only at the [eleven enforced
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
a failed one: the Mac could not reach `IP_CHECK_URL`, the Web UI probe returned
no status, or the IPv6 route/probe check was inconclusive. Every check that did
run passed. Retry, or point the lookup elsewhere:

```sh
IP_CHECK_URL=https://ifconfig.me/ip ./check-connection.sh
```

The service must return the bare address as plain text. Some return HTML to
clients they do not recognize, and the in-namespace lookup uses busybox `wget` —
an HTML body is non-empty, so it would pass the emptiness guard and then fail
the comparison in a confusing way.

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

To confirm the finding by hand, or to keep the stack up while investigating:

```sh
./stack-compose.sh exec gluetun wget -qO- -T 15 https://api6.ipify.org  # expect failure
IPV6_CHECK_URL= ./check-connection.sh                                   # skip the assertion
```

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
The suite reads `.env` and `state/servers/protonvpn.json`, both git-ignored. Run
`./start-stack.sh` once, then re-run the tests.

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
Proton offers them in only six of the thirteen shipped countries. Broaden the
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

**`./stop-stack.sh` exited `1`**
Teardown is incomplete: a container still exists, or something still answers on
`127.0.0.1:8080`.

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
