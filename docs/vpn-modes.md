# VPN modes and exit countries

Choose how the stack connects to Proton, called the mode, and which countries your traffic exits from.

Read this if your stack has started once and you want another mode or other countries.

## Which mode should I use?

| Mode | Best for | Peers can connect in | Trade-off |
| --- | --- | --- | --- |
| Port forwarding (default) | Downloading and seeding | Yes, through a port Proton forwards | Needs NAT-PMP |
| Secure Core | An extra hop through Proton's Secure Core servers | No | Slower; exits in fewer countries |
| Port forwarding off | Plain WireGuard without port forwarding (may still pick Secure Core servers) | No | Outgoing connections only |

> [!IMPORTANT]
> Port forwarding needs NAT-PMP turned on in the Proton WireGuard configuration your key came from. Otherwise the start times out with `the stack did not become ready within …s` and rolls back; see [the startup timeout entry](troubleshooting.md#start-timed-out).

Secure Core and port forwarding cannot be combined: Proton's catalog has no server that offers both. Without port forwarding, qBittorrent listens inside the tunnel on port 6881 (`QBT_UNFORWARDED_PORT`).

## Switch modes

You don't need to stop the stack first: the start replaces the running containers, records the new mode in `.env`, and stops and removes everything if the live check does not pass (leaving nothing running while `.env` keeps the new mode).

To pick from a menu, run:

```sh
./start-stack.sh --interactive
```

Type a mode's number, or press Enter to keep the current mode; the [country picker](#the-picker) opens next.

To switch without menus, name the mode:

```sh
VPN_MODE=secure-core ./start-stack.sh
```

The other names are `port-forwarding` and `port-forwarding-off`. Adding `VPN_MODE=…` to an `--interactive` run skips the mode menu. The start records your choice in [the managed block](configuration.md#the-managed-block) in `.env`, so later plain starts keep it; editing `VPN_MODE` there by hand changes nothing.

A switch keeps your countries. Each start first checks your list against Gluetun's server catalog, warning about countries with no server in the mode and stopping if none has one. Before Gluetun's first start there is no catalog, so such a list fails only at the startup timeout.

## Change exit countries

To change countries for good, run `./start-stack.sh --interactive`, press Enter at the mode menu, and pick them in [the picker](#the-picker). The start records them in `.env`.

For one start only, set them on the command line:

```sh
SERVER_COUNTRIES='Switzerland,Chile' ./start-stack.sh
```

Without `--interactive`, this override is never recorded, even when the run also switches modes, so the next plain start uses `.env` again. With `--interactive`, the picker starts with it selected and records whatever you confirm.

To skip the picker, set `SERVER_COUNTRIES=` in `.env` yourself. Use the picker's names, such as `Korea`, not `South Korea`.

### The picker

It lists every country with a server in the chosen mode, from the catalog Gluetun writes to `state/servers.json` on its first start. It needs one plain `./start-stack.sh` first, and a real terminal, not a script or a pipe. Your current countries come first, preselected.

| Key | Action |
| --- | --- |
| `↑`/`↓`, `k`/`j`, `PgUp`/`PgDn`, `Home`/`End` | Move |
| `Space` | Toggle a country |
| `A` / `N` | Select all / clear all |
| `D` | Select the [default countries](#default-countries); hidden if the mode offers none |
| `Enter` | Confirm; needs at least one country |
| `Q` / `Esc` | Cancel; the start stops with `FAIL: country selection was cancelled` |

## Default countries

The stack ships with 13 exit countries: the highest-scoring Proton locations outside the EU/EEA and the US, without Five Eyes members. For the list and scoring, see the [country privacy ranking](proton-country-privacy-ranking.md#configured-subset).

- `D` always restores these 13 from `compose.yaml`, never from `.env`, so a narrower saved list cannot shrink them.
- Secure Core has exits in only 7 of them; `D` then selects those 7 and says 6 are not offered. The list still names exit countries; Gluetun picks the entry route itself.
- If speed matters more than jurisdiction, narrow the list to Switzerland or a few nearby countries. Keep Gluetun's default WireGuard MTU unless before-and-after measurements show a change helps.

## Under the hood

A mode names one supported combination of three Gluetun settings:

| Mode | `VPN_PORT_FORWARDING` | `PORT_FORWARD_ONLY` | `SECURE_CORE_ONLY` |
| --- | --- | --- | --- |
| `port-forwarding` | `on` | `on` | `off` |
| `secure-core` | `off` | `off` | `on` |
| `port-forwarding-off` | `off` | `off` | `off` |

`lib/vpn-mode.sh` holds this table for both `start-stack.sh` and `check-connection.sh`, and wins if this page disagrees. Any other combination is reported as unsupported.

- In port forwarding mode, Gluetun's hooks keep qBittorrent on the forwarded port on `tun0` and park it during reconnects. Startup applies the port itself if a hook is late, and binds qBittorrent to `tun0` in the other modes; see [Transactional startup](architecture.md#transactional-startup).
- Country names must match a narrow pattern before `.env` gets them, so a hostile catalog entry cannot inject dotenv syntax.

## Next steps

- Downloads stall or the forwarded port reads `0`? See [Troubleshooting](troubleshooting.md#forwarded-port).
- Change the unforwarded port or the startup timeout in [Configuration](configuration.md#start-stacksh).
