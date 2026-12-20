# Getting started

[Docs](README.md) / **Set up on macOS** · [Already installed?](maintenance.md#after-a-reboot-or-vm-restart)

By the end you’ll have qBittorrent open in your browser, a verified VPN
connection and a monitor watching for changes on your Mac.

[Choose a runtime](#choose-a-runtime) · [Get the code](#get-the-code) · [Downloads](#choose-a-downloads-folder) · [Add your key](#add-your-proton-wireguard-key) · [Check the setup](#do-a-dry-run) · [Start](#start-the-stack) · [Sign in](#open-qbittorrent)

## Before you begin

- **Mac and Terminal** with [Homebrew](https://brew.sh) and Git. Run
  `python3 --version`. If Python is missing or older than 3.11, run
  `brew install python`, open a new terminal and check again.
- **Paid Proton VPN plan** with a WireGuard configuration. You’ll create
  one below. The default mode needs Proton’s port forwarding.
- **Public or private trackers.** By default (`TRACKER_MODE=public`),
  `trackers-sync` adds public trackers to new torrents. For private trackers,
  choose private mode during setup or run
  `gluetun-stack config set --tracker-mode private`.
  [Compare tracker modes.](maintenance.md#tracker-synchronization)
- **Other VPN apps** can [block setup or trigger a leak warning](troubleshooting.md#vpn-app-on-mac).
  Disconnect them only if it’s safe for your other Mac apps to go without
  that VPN. If you need it, postpone setup.
- **Local access.** Check that the Web UI port is free.
  `lsof -nP -iTCP:8080 -sTCP:LISTEN` should print nothing.

## Choose a runtime

Pick **one** way to run the containers. If you’re starting from scratch,
[Colima](#colima) is the walkthrough’s default. Already have
[Docker Desktop](#docker-desktop) or [rootless Podman](#rootless-podman)?
Use that section and skip the other two.

All three run containers in a Linux virtual machine (VM) on your Mac. Docker
can run as root inside its VM. [Compare privileges](verification.md#rootless-podman-and-docker)
and [live test coverage](live-test-results.md#coverage-by-runtime).
Remote engines and Linux hosts are outside this guide’s scope.

### Colima

Install [Colima](https://github.com/abiosoft/colima), Docker’s command-line
tools and standalone Compose. Skip installation if you already have them.

```sh
brew install colima docker docker-compose
colima start
docker --context colima version --format '{{.Server.Version}}'
docker-compose version
```

Look for Docker Engine 28 or newer and Docker Compose 2.20 or newer (or run
`docker compose version` if you already use the Compose plugin).
[Continue to the checkout](#get-the-code).

### Docker Desktop

Install and open [Docker Desktop](https://docs.docker.com/desktop/).
Wait for its engine to start.

```sh
docker --context desktop-linux version --format '{{.Server.Version}}'
docker compose version
```

Look for Docker Engine 28 or newer and Docker Compose 2.20 or newer.
Leave host networking and privileged mode off.
[Continue to the checkout](#get-the-code).

### Rootless Podman

On a fresh installation, create and start the default machine. If it already
exists, skip `podman machine init`. If it’s running, skip the start too.

```sh
brew install podman docker-compose
podman machine init
podman machine start
machine=podman-machine-default
podman --connection "$machine" info --format '{{.Host.Security.Rootless}}'
podman machine inspect --format '{{.Rootful}}' "$machine"
podman --connection "$machine" compose version
```

Look for `true`, `false` and Docker Compose 2.20 or newer, in that order.
[If the machine is rootful](troubleshooting.md#podman-socket-forwarding),
resolve that before continuing.

<details>
<summary>Podman picked a different Compose provider</summary>

Use the standalone Docker Compose provider. Run this in the current terminal
and add it to your shell profile (usually `~/.zshrc`) for future sessions.

```sh
export PODMAN_COMPOSE_PROVIDER="$(command -v docker-compose)"
podman --connection podman-machine-default compose version
```

If you later [run the monitor at login](maintenance.md#monitor-at-login),
give the launch agent the same provider path.

</details>

## Get the code

Keep both the checkout and your downloads in your home folder so your VM
can see them. Run all remaining commands from the `gluetun-stack` folder.

```sh
cd "$HOME"
git clone https://github.com/NicolasSchuler/gluetun-stack.git
cd gluetun-stack
```

## Choose a downloads folder

This example uses `~/Torrents`. The following block creates a private
`.env` with the absolute path and refuses to replace an existing file.

```sh
(
  set -eC
  umask 077
  if [ -e .env ] || [ -L .env ]; then
    echo ".env already exists" >&2
    exit 1
  fi
  mkdir -p "$HOME/Torrents"
  awk '
    /^DOWNLOADS_PATH=/ {
      dir = ENVIRON["HOME"] "/Torrents"
      $0 = "DOWNLOADS_PATH=" dir
    }
    { print }
  ' .env.example > .env
  grep '^DOWNLOADS_PATH=' .env
)
```

Expect `DOWNLOADS_PATH=/Users/…/Torrents`. If you already have `.env`,
[check the path and permissions](configuration.md#the-env-file) there.
You can also set `TZ` to your time zone (`.env.example` defaults to
`Europe/Berlin`).

Check that your VM can see the folder. For Colima and Podman the last part
of the output should be your downloads path.

- **Colima** · `colima ssh -- ls -ld "$HOME/Torrents"`
- **Docker Desktop** · Check that your home folder is covered by
  [Settings → Resources → File sharing](https://docs.docker.com/desktop/settings-and-maintenance/settings/).
- **Podman** · `podman machine ssh podman-machine-default ls -ld "$HOME/Torrents"`

<details>
<summary>Use a different folder or an external drive</summary>

Choose a dedicated, writable directory outside the checkout. Share it and
the checkout with your VM, then enter its absolute path in `.env`.
[Check the VM mounts](troubleshooting.md#the-vm-cannot-reach-your-folders-or-the-tun-device)
if a folder is missing.

On Colima, before starting this stack, run `colima stop`, then
`colima start --edit`. This interrupts other containers in the same VM.
Under `mounts:` include both folders as `- location:` entries with
`writable: true`. Custom mounts replace the default home mount
([Colima FAQ](https://github.com/abiosoft/colima/blob/main/docs/FAQ.md)).

</details>

## Add your Proton WireGuard key

1. Open [your Proton VPN account](https://account.protonvpn.com) and go to
   **Downloads → WireGuard configuration**.
2. Select **GNU/Linux**, a P2P server and **NAT-PMP (Port Forwarding)** for
   the default mode. [Proton’s illustrated instructions](https://protonvpn.com/support/port-forwarding-manual-setup)
   show the toggle. Leave qBittorrent’s own router port forwarding off. If you
   don’t want port forwarding, pass `VPN_MODE=port-forwarding-off` or
   `VPN_MODE=secure-core` on your first dry run and start below.
3. Download the configuration. The stack uses its private key and selects
   servers according to your [VPN mode and countries](vpn-modes.md).

Edit the `conf=` path on the first line below to match your download’s
filename, then run the whole block. It checks for a single key of the
expected shape, keeps it out of the terminal output and refuses to overwrite
an installed key.

```sh
(
  conf="$HOME/Downloads/proton-wg.conf"
  set +x
  set -euC
  umask 077
  out=secrets/wireguard_private_key
  if [ -L secrets ] || [ -e "$out" ] ||
     [ -L "$out" ]; then
    echo "Check the key path." >&2
    exit 1
  fi
  chmod 700 secrets
  wg_key=$(awk '
    { sub(/^[[:space:]]*/, "") }
    /^PrivateKey[[:space:]]*=/ {
      sub(/^[^=]*=[[:space:]]*/, "")
      sub(/[[:space:]]+$/, "")
      key = $0
      count++
    }
    END {
      if (count != 1 ||
          length(key) != 44 ||
          key !~ /^[A-Za-z0-9+\/]+=$/)
        exit 1
      print key
    }
  ' "$conf") || {
    echo "Check the Proton file." >&2
    exit 1
  }
  printf '%s' "$wg_key" > "$out"
  wc -c < "$out"
)
```

Expect `44` bytes. Only a real start can confirm that the key works.
Keep the download private until then. If the destination already exists,
even as an empty file, use [Replace the WireGuard key](maintenance.md#replace-the-wireguard-key).

## Do a dry run

Run **only the command for your runtime**. The VM must be running.
This step starts no containers and saves no runtime selection. It can
[change local files](verification.md#dry-run-what-it-checks), including
installing qBittorrent’s starting configuration.

### Dry run with Colima

```sh
CHECK_ONLY=1 ./start-stack.sh --runtime docker --context colima
```

### Dry run with Docker Desktop

```sh
CHECK_ONLY=1 ./start-stack.sh --runtime docker --context desktop-linux
```

### Dry run with Rootless Podman

```sh
CHECK_ONLY=1 ./start-stack.sh --runtime podman --connection podman-machine-default
```

Look for `PASS: static preflight completed without starting containers`.
A note about missing `state/servers.json` is normal before your first start.
Use `CHECK_ONLY=1` exactly. Values such as `true` are refused.

## Start the stack

Use the **same runtime** as in the dry run. The first start downloads two
container images and tries to download the local IP location database.
Allow a few minutes. A missing location database only affects the location
shown in the report.

### Start with Colima

```sh
./start-stack.sh --runtime docker --context colima
```

### Start with Docker Desktop

```sh
./start-stack.sh --runtime docker --context desktop-linux
```

### Start with Rootless Podman

```sh
./start-stack.sh --runtime podman --connection podman-machine-default
```

With the default settings, wait for **both** confirmations.

1. `PASS: stack started and passed the live connection check`<br>
   The live check passed. A failed or timed-out verification triggers
   an attempt to remove the containers.
2. `PASS: stack monitor is watching (pid …, log: .monitor/monitor.log)`<br>
   The monitor on your Mac completed its own check. Startup waits up to
   45 seconds. A warning can leave the stack running without a ready
   monitor. [Check readiness](maintenance.md#check-that-the-monitor-is-running)
   before relying on it.

Once the connection works, remove the extra WireGuard download from
Downloads if you no longer need it. Keep `secrets/wireguard_private_key`.

## Open qBittorrent

1. Open <http://127.0.0.1:8080> on your Mac.
2. Run `./stack-compose.sh logs qbittorrent` locally to find the temporary
   password. Keep this output private.
3. Sign in as `admin`. Set your own password under
   **Tools → Options → Web UI → Authentication**, then scroll down and click
   **Save**. Until you save one, qBittorrent generates a new temporary password
   on every start.

Finished downloads appear in `~/Torrents` and partial ones in
`~/Torrents/temp` if you used the example folder.
Leave the [enforced privacy settings](configuration.md#qbittorrent-settings-the-stack-enforces)
in place, including the restrictions on running external programs.

> [!CAUTION]
> Keep other containers out of Gluetun’s network. Anything there can
> control qBittorrent without a password, including settings that run
> programs inside its container.

## Stop and start again

Run `./stop-stack.sh` when you want to stop. Look for
`PASS: stack stopped, removed, and verified`. Next time, run
`./start-stack.sh` without flags. The real start saved your target in
`.runtime.json`. Keep it even when the stack is stopped.

[After a reboot](maintenance.md#after-a-reboot-or-vm-restart) start the VM
first. Neither runtime brings the stack back automatically.

## If something went wrong

> [!CAUTION]
> If startup reports `LEAK:`, [confirm shutdown and investigate](troubleshooting.md#exit-3-4-leak)
> before restarting. If shutdown or rollback was incomplete, run
> `./stop-stack.sh --timeout 0` immediately and [verify removal](troubleshooting.md#stop-exit-1).

For other failures, [start with the terminal output](troubleshooting.md#first-collect-the-facts).
After fixing the cause, retry with the same runtime flags. An early
failure can happen before the runtime is saved.

- [Startup timed out](troubleshooting.md#start-timed-out) · Check NAT-PMP in the default mode.
- [Gluetun never became healthy](troubleshooting.md#dependency-unhealthy) · Check your key, network and Mac VPN apps.
- [The previous runtime could not be validated](troubleshooting.md#previous-runtime) · An existing Podman machine may be stopped.
- [The Web UI won’t load](troubleshooting.md#web-ui-wont-load) · Check the address and containers.
- [Find a different message](troubleshooting.md#look-up-a-message)

## Next steps

[Choose a VPN mode](vpn-modes.md) · [Understand the checks](verification.md) · [Manage the stack](maintenance.md) · [All docs](README.md)
