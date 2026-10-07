# VPN modes and server selection

## The three modes

A mode is a human-facing name for one supported combination of three Gluetun
switches. Only these three combinations are supported; any other is reported
rather than interpreted.

| Mode | `VPN_PORT_FORWARDING` | `PORT_FORWARD_ONLY` | `SECURE_CORE_ONLY` |
| --- | --- | --- | --- |
| `port-forwarding` | `on` | `on` | `off` |
| `secure-core` | `off` | `off` | `on` |
| `port-forwarding-off` | `off` | `off` | `off` |

`vpn-mode.sh` holds this table once. `start-stack.sh` sources it to turn a mode
into switches; `check-connection.sh` sources it to turn a running container's
switches back into a mode. That file is the source of truth — if this page and
it ever disagree, it wins.

**`port-forwarding`** (the default) selects Proton P2P servers, obtains a
forwarded port, and synchronizes it to qBittorrent. Proton assigns a random
port; Gluetun's official up command configures qBittorrent to listen on it via
`tun0`, with random-port selection and UPnP disabled. The down command sets the
port to `0` and the interface to `lo`, including during VPN reconnects.

**`secure-core`** selects Proton's predefined multi-hop servers and disables
port forwarding. It cannot be combined with port forwarding: the bundled server
catalog has no server marked for both. It adds latency and generally reduces
throughput.

**`port-forwarding-off`** uses ordinary single-hop servers without requesting a
forwarded port. It avoids the multi-hop cost but provides no inbound
reachability for qBittorrent. In this mode `start-stack.sh` binds qBittorrent to
`tun0` with listen port `6881`, overridable with
[`QBT_UNFORWARDED_PORT`](./configuration.md#start-stacksh). That port stays
unreachable from the public internet unless the remote peer initiated the
connection.

## Selecting a mode

Interactively:

```sh
./start-stack.sh --interactive
```

The menu offers the three modes as `1`, `2`, `3`. Or set it explicitly:

```sh
VPN_MODE=port-forwarding ./start-stack.sh
VPN_MODE=secure-core ./start-stack.sh
VPN_MODE=port-forwarding-off ./start-stack.sh
```

With `VPN_MODE` unset, the current selection is kept.

A mode change keeps the recorded countries, which may offer no server in the
new mode — Secure Core exits exist in far fewer countries than P2P servers.
Once Gluetun has written its catalog, startup checks this before creating
anything: it fails if none of the countries offers a server in the mode, and
warns about the ones that do not. Before the first run there is no catalog to
check against, and Gluetun would only fail after the startup timeout.

## Country selection

**`--interactive` is how you change the country list.** A selection made in the
menu is recorded in `.env`, so it governs this run and every run after it until
you change it again.

```sh
./start-stack.sh --interactive
```

A `SERVER_COUNTRIES=` variable on the command line is a **one-run override**. It
applies to that start and is not recorded — not even when the same run changes
`VPN_MODE` — so the next plain run goes back to whatever is in `.env`:

```sh
SERVER_COUNTRIES='Switzerland,Chile' ./start-stack.sh    # this run only
```

To pin countries without the menu, write `SERVER_COUNTRIES` into `.env`
yourself.

### The picker

The menu lists every country compatible with the selected mode, read from
Gluetun's catalog at `state/servers/protonvpn.json`. Because Gluetun writes that
catalog, `--interactive` needs one ordinary `./start-stack.sh` run to have
happened first.

| Key | Action |
| --- | --- |
| `↑` / `↓`, `k` / `j` | Move |
| `PgUp` / `PgDn`, `Home` / `End` | Jump |
| `Space` | Toggle |
| `A` | Select all |
| `N` | Clear all |
| `D` | Restore the default template |
| `Enter` | Confirm |
| `Q` / `Esc` | Cancel |

Countries currently in effect are preselected and shown first.

### The default template

`D` restores a fixed thirteen-country template: the highest-scoring locations
in the [country privacy ranking](./proton-country-privacy-ranking.md), Five Eyes
members excluded, in ranking order:

```text
Switzerland,Chile,Japan,Costa Rica,Mauritius,Argentina,Mongolia,Taiwan,Panama,South Africa,Korea,Brazil,Ghana
```

It prioritizes jurisdiction over latency and does not select the fastest
endpoint. Narrow it to Switzerland or a smaller nearby pool if measured
throughput matters more than geographic diversity. Avoid pinning a single
hostname unless reduced availability is acceptable.

The template is **always the same thirteen**. It is resolved from `compose.yaml`
with `.env` deliberately excluded, so a narrower selection already recorded
there cannot shrink it — `D` is a way back to the shipped set, not a way to
re-pick whatever you last saved. Changing it means editing the
`SERVER_COUNTRIES` default in `compose.yaml`.

In a mode that does not offer all thirteen — Proton runs Secure Core exits in
seven of them — `D` selects those it can and reports how many it withheld. If the
mode offers none of them, the `D` control is hidden entirely.

In Secure Core mode this remains an **exit**-country filter: only listed
countries that Proton currently offers as Secure Core exits can match, and
Gluetun picks the corresponding protected entry route itself.

Country labels are accepted only from a narrow grammar before they can be
written back to `.env` — this is what stops a hostile catalog entry from
injecting dotenv syntax, and it is covered by the
[test suite](./verification.md#2-offline-test-suite).

## How the selection is recorded

When a run selects something other than what is already in effect,
`start-stack.sh` rewrites `.env` with a managed block. See
[Configuration → The managed block](./configuration.md#the-managed-block) for
the exact semantics — in particular that `VPN_MODE` in that file is a label
only, and that editing it alone changes nothing.

A run that selects nothing new leaves `.env` untouched.

What counts as "new" is measured against what `.env` (or the `compose.yaml`
default) records, resolved without any `SERVER_COUNTRIES` you passed in the
shell. That is what makes a `SERVER_COUNTRIES=` override a one-run affair while
a menu selection persists.

## Notes

- `QBT_TORRENTING_PORT` is deliberately unset. The official qBittorrent image
  would otherwise reapply a static command-line port after every restart.
- Keep Gluetun's default WireGuard MTU unless measurements show fragmentation or
  poor throughput; tune it only with before-and-after tests.
- Inspect the current forwarded port with
  `./stack-compose.sh exec gluetun cat /tmp/gluetun/forwarded_port`. That status
  file is planned for deprecation in Gluetun v4.
