# Getting started

One-time setup, from nothing to a first verified start.

## Prerequisites

- macOS. The scripts rely on macOS tools (`stat -f`, `route -n get`,
  `osascript`) and on Podman's macOS VM.
- Podman with a rootless `podman-machine-default` machine, running.
- A working Compose provider for `podman compose` (`docker-compose` or
  `podman-compose`).
- Python 3.11 or newer as `python3`, and `curl`, on `PATH` (Python uses only
  the standard library).
- An existing, writable directory for downloads.
- A paid Proton VPN plan able to generate a GNU/Linux WireGuard configuration.
  Port forwarding (P2P servers) and Secure Core are not on the free plan.

## 1. Select rootless Podman

```sh
podman system connection default podman-machine-default
podman info --format '{{.Host.Security.Rootless}}'
```

The second command must print `true`. `start-stack.sh`, `check-connection.sh`,
and `stop-stack.sh` all fail closed against a rootful connection — against a
different engine they would inspect nothing, find nothing, and report a stack
that is still running as stopped.

All project Compose operations go through [`./stack-compose.sh`](./commands.md#stack-composesh),
which pins the project name, the Compose file, and the env file.

## 2. Configure local paths

```sh
cp .env.example .env
chmod 600 .env
```

Set `DOWNLOADS_PATH` to an existing absolute directory and optionally adjust
`TZ`:

```dotenv
DOWNLOADS_PATH=/Users/you/Downloads/qbit
TZ=Europe/Berlin
```

Create the directory before starting, and keep it private to the local account
unless sharing is intentional. Mode `600` on `.env` is enforced at startup.

## 3. Add the Proton WireGuard key

In Proton VPN, generate a GNU/Linux WireGuard configuration. Enable **NAT-PMP
(Port Forwarding)** under the VPN options if you intend to use port-forwarding
mode. Copy only the `PrivateKey` value from its `[Interface]` section to the
clipboard, then write it from there — typing or pasting the key into a command
line would leave it in your shell history:

```sh
mkdir -p secrets && chmod 700 secrets
(umask 077 && pbpaste > secrets/wireguard_private_key)
pbcopy < /dev/null                      # clear the clipboard
chmod 600 secrets/wireguard_private_key
```

Do not copy the full WireGuard configuration or its server public key. The
secret file is git-ignored and mounted as a Compose secret rather than placed in
container environment metadata. See also [`secrets/README.md`](../secrets/README.md).

## 4. First start

Run it plain the first time:

```sh
./start-stack.sh
```

**Order matters.** The interactive country picker reads Gluetun's server
catalog at `state/servers/protonvpn.json`, and Gluetun writes that file itself.
Until one ordinary run has completed, `--interactive` reports that the catalog
does not exist yet.

To validate everything without creating containers first:

```sh
CHECK_ONLY=1 ./start-stack.sh
```

### What a successful run prints

```
PASS: active Podman connection is rootless
PASS: local secret permissions are restricted
PASS: tracker synchronization script passed static validation
PASS: qBittorrent privacy and port-sync prerequisites are present
PASS: selected VPN mode: port-forwarding
PASS: selected VPN countries: Switzerland,Chile,Japan,...
PASS: local DB-IP City Lite database is current
...
Allowing up to 180 seconds for the stack to settle...
PASS: Gluetun reports healthy
...
VPN exit IP:       203.0.113.7
Approx. location:  Zurich, Switzerland [47.37, 8.55] (DB-IP Lite)
PASS: stack started and passed the live connection check
```

`PASS: recorded the selection in .env` appears too when the run changed the mode
or countries.

That final line commits startup after a passing live check. Failures after
container creation and before this commit trigger
[rollback](./architecture.md#transactional-startup); read any rollback error,
because teardown can itself fail. A preflight failure does not tear down an
already running stack.

Startup then waits up to 45 seconds for a separate monitor handoff:

```text
PASS: stack monitor is watching (pid …, log: …/.monitor/monitor.log)
```

A warning here leaves startup committed: the monitor may be absent or still
trying to complete its first stable check. Read `.monitor/monitor.log` and
[monitor troubleshooting](./troubleshooting.md#verification). `MONITOR_DISABLE=1`
skips this handoff deliberately.

The first run also downloads the DB-IP City Lite database (about 59 MiB
compressed, 124 MiB expanded) into the ignored `geoip/` directory. If DB-IP
cannot be reached, startup continues and reports the approximate location as
unavailable — GeoIP is informational, not part of the connection-safety gate.

## 5. Choose a mode and countries

Once the catalog exists:

```sh
./start-stack.sh --interactive
```

The menu is the way to change exit countries — a selection made there is
recorded in `.env` and governs later runs too.

For unattended use, the mode can be set directly and is recorded the same way:

```sh
VPN_MODE=port-forwarding ./start-stack.sh
```

`SERVER_COUNTRIES='…'` also works on the command line, but only as a one-run
override; it is not recorded.

See [VPN modes](./vpn-modes.md) for what each mode does and how the selection is
recorded in `.env`.

## 6. Open qBittorrent

Open <http://127.0.0.1:8080>. The username is `admin`. On first startup
qBittorrent writes a temporary password to its container log:

```sh
./stack-compose.sh logs qbittorrent
```

Sign in and immediately replace the temporary password under **Tools → Options →
Web UI → Authentication**.

The tracked seed deliberately contains no password hash, cookies, torrent state,
dynamic port, or user-specific host path. The live configuration it produces
provides:

- fail-closed initial torrent binding to `lo` and port `0`;
- localhost Web API authentication bypass, required by Gluetun's official port
  synchronization integration;
- anonymous mode;
- disabled Local Peer Discovery and qBittorrent-managed UPnP/NAT-PMP;
- enabled CSRF, clickjacking, and host-header protections;
- DHT and PeX enabled for public-torrent availability;
- required peer encryption — unencrypted peer connections are neither offered
  nor accepted.

Those settings are re-checked on every start, and the running values on every
live check; see [Configuration](./configuration.md#6-qbittorrent-configuration)
before changing anything in the Web UI — including **Run external program**,
which must stay off.

> **Do not add another container to this namespace.** Only Gluetun, qBittorrent,
> and the tracked `trackers-sync` service should share it. Anything else would
> receive the same unauthenticated qBittorrent Web API access, which includes
> settings that run programs inside the qBittorrent container.

## 7. Verify and stop

```sh
./check-connection.sh
./stop-stack.sh
```

See [Verification](./verification.md) and [Commands](./commands.md).
