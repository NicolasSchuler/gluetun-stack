# VPN modes and exit countries

[Docs](README.md) / **VPN choices** · [Change countries](#change-exit-countries) · [Restore defaults](#default-countries)

Your VPN mode controls how Proton routes traffic and whether peers can
initiate connections. The country list controls where your traffic exits.
You can change both after your [first start](getting-started.md#start-the-stack).

## Which mode should I use?

| Choose | When you want… | What to expect |
| --- | --- | --- |
| **Port forwarding** (default) | To download and seed with incoming peer connections | Proton forwards a port and the stack sets it in qBittorrent. Requires NAT-PMP. |
| **Secure Core** | An extra hop through a Proton server | Fewer exits, potentially slower speeds and no forwarded port. |
| **Port forwarding off** | Outgoing peer connections without requesting an inbound port | Any compatible WireGuard server can qualify, including Secure Core. |

The stack doesn’t combine Secure Core with port forwarding. Without a
forwarded port, qBittorrent listens on `6881` inside the tunnel by
default. You can [change this port](configuration.md#start-stacksh).

> [!TIP]
> If the default mode [times out waiting for a port](troubleshooting.md#start-timed-out),
> check that you enabled NAT-PMP in the [Proton configuration](getting-started.md#add-your-proton-wireguard-key)
> used to create your key.

## Switch modes

- **Mac app** · Choose the mode in the window or the menu bar, or under
  **Settings → VPN**.
- **Terminal** · Use `reconnect`. It stops the stack, starts it with the new
  mode and checks it. If that fails, your previous settings come back and the
  stack stays stopped.

```sh
./gluetun-stack reconnect --mode secure-core
```

The modes are `port-forwarding`, `secure-core` and `port-forwarding-off`. Your
countries stay the same. qBittorrent pauses while the connection changes. With
the Homebrew CLI, leave out the `./`.

`reconnect` needs a running stack. If yours is stopped, save the choice for the
next start with `./gluetun-stack config set --vpn-mode secure-core`.

Startup warns about countries that don’t offer the new mode and refuses a list
without any matching server. In that case, change both at once:

```sh
./gluetun-stack reconnect --mode secure-core --countries Switzerland,Iceland
```

## Change exit countries

- **Mac app** · Use the country menu in the window or the menu bar, or
  **Settings → VPN** for the full list.
- **Terminal** · List the countries your mode supports, then pass the ones you
  want. Use the spelling from the list, for example `Korea`.

```sh
./gluetun-stack countries
./gluetun-stack reconnect --countries Switzerland,Chile
```

To get a different server in the same countries, run
`./gluetun-stack reconnect --exclude-current`.

### Choose from a menu

```sh
./start-stack.sh --interactive
```

1. Enter a mode number or press **Enter** to keep your current mode.
2. [Select exit countries](#the-picker) and press **Enter** to confirm.
3. Wait for [both startup messages](getting-started.md#start-the-stack).

There’s no need to stop first. Startup saves the selection to
[.env](configuration.md#the-managed-block) before it tests the connection. If
verification fails, the containers are removed and your selection stays saved.

### Try a selection once

Variables set for a single command override the saved settings:

```sh
SERVER_COUNTRIES='Switzerland,Chile' ./start-stack.sh
```

The countries apply to this start only. `VPN_MODE=secure-core ./start-stack.sh`
also works, but a mode change is saved for later starts.

### The picker

Use a real terminal. The picker reads Gluetun's Proton server catalog
(`state/servers/protonvpn.json` or legacy `state/servers.json`), which Gluetun
creates during startup. If the catalog is missing, [start without the
menus first](getting-started.md#start-the-stack). Compatible selections
appear first with a check mark. The picker excludes Proton's
Smart-Routing-only virtual locations (countries with no physical servers
in-country) and marks mixed physical/Smart-Routing locations (`[mixed]` in
the terminal picker, `Mixed` badge in the macOS app).

| Key | Action |
| --- | --- |
| `↑` / `↓` or `k` / `j` | Move one row |
| `PgUp` / `PgDn`, `Home` / `End` | Move a page or jump to either end |
| `Space` | Toggle the highlighted country |
| `A` / `N` | Select all or clear all |
| `D` | Select compatible [defaults](#default-countries). Hidden if none qualify. |
| `Enter` | Confirm at least one selection |
| `Q` / `Esc` | Cancel this start before applying the selection |

## Default countries

The 13 defaults prioritize jurisdiction. They exclude the EU, EEA, US
and Five Eyes members. The [country ranking](proton-country-privacy-ranking.md#configured-subset)
explains the scoring and lists the countries.

Press **D** to restore the compatible defaults from `compose.yaml`,
even if your saved list is shorter. In the catalog used for the ranking,
seven of the 13 offered Secure Core exits. The picker uses the catalog on
your Mac. You choose the exit country and Gluetun selects the entry route.

If speed matters most, try a nearby country first. Keep the default
WireGuard MTU unless measurements show a change helps.

## Under the hood

Startup and verification use the same [mode table](../lib/vpn-mode.sh).
The three switches determine the mode. Editing the `VPN_MODE` label
alone in `.env` has no effect.

- **`port-forwarding`** enables `VPN_PORT_FORWARDING` and `PORT_FORWARD_ONLY`.
  `SECURE_CORE_ONLY` is off.
- **`secure-core`** enables only `SECURE_CORE_ONLY`.
- **`port-forwarding-off`** leaves all three switches off.

Other combinations are unsupported. The stack validates country names
before writing them to `.env`. In forwarding mode, Gluetun’s hooks set
the port on `tun0` and park qBittorrent on `lo` during reconnects.
[Startup](architecture.md#transactional-startup) also applies a late
forwarded port or sets the unforwarded port in the other modes.

[Diagnose a missing forwarded port](troubleshooting.md#forwarded-port) · [All settings](configuration.md) · [All docs](README.md)
