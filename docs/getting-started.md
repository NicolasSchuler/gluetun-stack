# Getting started

One-time setup, from nothing to a first verified start.

## Prerequisites

- macOS. The scripts rely on macOS tools (`stat -f`, `route -n get`,
  `osascript`); Linux hosts and remote container endpoints are out of scope.
- A running rootless Podman machine, or Linux Docker Engine 28.0.0+ in Colima or
  Docker Desktop. Docker may be rootful inside its VM.
- Docker Compose 2.20+. For Podman, install modern standalone `docker-compose`
  and set `PODMAN_COMPOSE_PROVIDER` to its executable path if Podman selects a
  different provider. Docker prefers the `docker compose` plugin and accepts
  the standalone executable as a fallback.
- Python 3.11 or newer as `python3`, and `curl`, on `PATH`.
- An existing writable downloads directory shared with the selected VM.
- A paid Proton VPN plan able to generate a GNU/Linux WireGuard configuration.
  Port forwarding (P2P servers) and Secure Core are not on the free plan.

## 1. Choose the local runtime

Use one of these explicit selections at first startup:

```sh
./start-stack.sh --runtime podman --connection podman-machine-default
./start-stack.sh --runtime docker --context colima
./start-stack.sh --runtime docker --context desktop-linux
```

Prepare the VM and configuration below before running startup. These are
alternatives, not a sequence. Docker requires `--context`; Podman defaults to
`podman-machine-default` when `--connection` is omitted. Every command pins the
selected connection or context; the scripts never change your global default. Podman must report
rootless execution. Standard Docker inside a local VM is accepted without that
claim and has a different privilege boundary.

For Podman, configure and start the rootless machine using its upstream setup
instructions, then inspect it without changing the default connection:

```sh
podman --connection podman-machine-default info --format '{{.Host.Security.Rootless}}'
podman machine inspect podman-machine-default --format '{{.Rootful}}'
```

The connection check must print `true`; the machine check must print `false`.
Compose also uses the VM's forwarded API socket, whose rootful setting is
independent of the selected SSH connection. The wrapper identifies the local
machine by the saved endpoint's SSH port and refuses Compose if its forwarding
is rootful or cannot be verified. The provider must support Docker Compose's
JSON configuration and container listings. If machine and connection names
differ, inspect the machine matching that SSH port.
See [Podman forwarding troubleshooting](./troubleshooting.md#startup).

For Colima, install the Docker CLI, Colima, and a supported Compose provider.
An operator can create/start the Docker VM with `colima start --runtime docker`;
`colima start --edit` exposes CPU, memory, disk, VM type, and mount settings.
Choose resources for your workload. Standard `qemu` and macOS `vz` VM
options are configured there; use native architecture. A checkout under your
home directory uses Colima's default writable home mount. For downloads outside it, configure a writable
mount for that absolute host path before startup. See the upstream
[Colima configuration and mount documentation](https://github.com/abiosoft/colima/blob/main/docs/FAQ.md)
and inspect the `colima` context with `docker context inspect colima`.
For example, a custom mount list can share the checkout and external downloads:

```yaml
mounts:
  - location: /Users/you/programs/gluetun-stack
    writable: true
  - location: /Volumes/Torrents
    writable: true
```

Adapt paths and preserve any other mounts you need. Apply mount changes before
starting this stack. The [upstream configuration template](https://github.com/abiosoft/colima/blob/main/embedded/defaults/colima.yaml)
documents these fields.

With Colima's bridged network address mode, the VM is attached directly to the
LAN and its traffic can leave outside a VPN running on the Mac, so the Mac's
public address is no longer a valid baseline for it. The live check also
compares the VPN exit address with the container VM's own public address and
stops the stack on a match; see [Verification](./verification.md#3-live-check).

For Docker Desktop, use Linux containers and its `desktop-linux` context.
Share the checkout and downloads directory in
[Settings → Resources → File sharing](https://docs.docker.com/desktop/settings-and-maintenance/settings/)
when needed. Do not enable privileged containers or host networking.

All Compose operations go through [`./stack-compose.sh`](./commands.md#stack-composesh),
which pins the target, project, base file, runtime overlay, and env file.
Full live acceptance remains incomplete; see the
[Colima test results and remaining checks](./verification.md). The offline
regression suite does not establish VM mount or network behavior.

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

Run with your chosen target the first time (Colima example):

```sh
./start-stack.sh --runtime docker --context colima
```

**Order matters.** The interactive country picker reads Gluetun's server
catalog at `state/servers/protonvpn.json`, and Gluetun writes that file itself.
Until one ordinary run has completed, `--interactive` reports that the catalog
does not exist yet.

To validate everything without creating containers first:

```sh
CHECK_ONLY=1 ./start-stack.sh --runtime docker --context colima
```

The candidate is validated without saving `.runtime.json` in check-only mode.
A real start saves it just before creation, separate from VPN settings in `.env`.
Later commands reuse it, and stop retains it. Without a record the legacy
Podman target is used. A first Docker selection needs no Podman installation
when no legacy Podman connection is configured.

### What a successful Podman run prints

```
PASS: selected Podman connection is rootless (podman-machine-default)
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

After Colima or Docker Desktop restarts, run `./start-stack.sh` again: on Docker
the stack never restores itself. See [Restart and reboot
behavior](./maintenance.md#restart-and-reboot-behavior).

## Changing runtimes

Stop the saved target with `./stop-stack.sh` and verify teardown before switching.
Back up `.env`, the WireGuard secret, and the live qBittorrent profile. Share the
checkout and downloads paths with the new VM, then run startup with the explicit
new runtime and context/connection. A switch requires the old target to remain
reachable, no project containers (including stopped ones), and no active monitor
or checker. Images are fetched separately by each engine; this procedure neither
migrates engine storage nor deletes data.

If the saved record or named context/connection is lost, restore the intended
name and endpoint explicitly before operating. To stop a stack whose
`.runtime.json` is gone, name the target it was started on:

```sh
./stop-stack.sh --runtime docker --context colima
./stop-stack.sh --runtime podman --connection podman-machine-default
```

The explicit target is never saved, and it is only accepted when no record
exists or it matches the record; otherwise the stop fails. Do not delete
`.runtime.json` to force a switch: doing so can hide a stack still running on
the old engine.
