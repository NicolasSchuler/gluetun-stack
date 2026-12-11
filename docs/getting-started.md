# Getting started

This tutorial takes you from a Mac with Homebrew to a running stack that has passed its [live check](README.md#glossary). It uses Colima, with rootless Podman and Docker Desktop as collapsed alternatives.

Read this if you are setting up gluetun-stack for the first time. Looking for one task on an existing setup? See [Maintenance](maintenance.md).

## Before you begin

You need:

- A Mac with [Homebrew](https://brew.sh): `brew --version` prints `Homebrew …`.
- Python 3.11 or newer as `python3`; macOS ships 3.9, which the scripts refuse. Run `python3 --version`; if older, run `brew install python` and open a new terminal.
- A paid Proton VPN plan; the free plan lacks port forwarding and Secure Core.
- No VPN app running on your Mac, including Proton's own: [it can block the tunnel or trigger a leak stop](troubleshooting.md#vpn-app-on-mac).
- Port 8080 free for the qBittorrent Web UI: `lsof -nP -iTCP:8080 -sTCP:LISTEN` prints nothing.

## Choose a runtime

[Colima](https://github.com/abiosoft/colima) runs Docker in a small Linux virtual machine on your Mac, the container VM. Install and start it, then check the versions:

```sh
brew install colima docker docker-compose
colima start
docker --context colima version --format '{{.Server.Version}}'
docker-compose version
```

You should see `28.…` or higher, then `Docker Compose version …` at 2.20 or higher. Docker may run as root inside its VM; rootless Podman does not ([Rootless Podman and Docker](verification.md#rootless-podman-and-docker)). Live-tested runtimes: [Live test results](live-test-results.md).

<details><summary>Use rootless Podman instead</summary>

Install Podman and a Compose provider, then create, start and check a machine:

```sh
brew install podman docker-compose
podman machine init
podman machine start
podman --connection podman-machine-default info --format '{{.Host.Security.Rootless}}'
podman machine inspect podman-machine-default --format '{{.Rootful}}'
podman --connection podman-machine-default compose version
```

You should see `true`, `false`, and `Docker Compose version …` at 2.20 or higher. If Podman picks another provider, add `export PODMAN_COMPOSE_PROVIDER="$(command -v docker-compose)"` to `~/.zshrc` (or your shell profile, and to the launch agent plist if you install it) so every shell exports the modern provider. In later steps, use `--runtime podman --connection podman-machine-default` instead, and check the downloads folder with `podman machine ssh podman-machine-default ls -ld "$HOME/Torrents"`.
</details>

<details><summary>Use Docker Desktop instead</summary>

Install and start [Docker Desktop](https://docs.docker.com/desktop/). `docker --context desktop-linux version --format '{{.Server.Version}}'` should print `28.…` or higher, and `docker compose version` 2.20 or higher.

It shares `/Users` with its VM; add other folders under [Settings → Resources → File sharing](https://docs.docker.com/desktop/settings-and-maintenance/settings/) and check that they are listed. Do not enable privileged containers or host networking. In later steps, use `--runtime docker --context desktop-linux` instead.
</details>

## Get the code

Clone the repository into your home folder; plain `colima start` shares only that folder with the VM, writable:

```sh
git clone https://github.com/NicolasSchuler/gluetun-stack.git
cd gluetun-stack
```

You should see `Cloning into 'gluetun-stack'...`. Run every later command from this folder.

## Choose a downloads folder

Create the folder and your settings file `.env`, write the folder's full path into it, and check that the VM sees the folder:

```sh
mkdir -p ~/Torrents
(umask 077 && cp .env.example .env)
sed -i '' "s|^DOWNLOADS_PATH=.*|DOWNLOADS_PATH=$HOME/Torrents|" .env
grep '^DOWNLOADS_PATH=' .env
colima ssh -- ls -ld "$HOME/Torrents"
```

You should see `DOWNLOADS_PATH=/Users/…/Torrents`, then a line ending in `/Users/…/Torrents`; an error means the VM cannot see the folder. (The `colima ssh` check is for Colima: skip it on Docker Desktop, or use `podman machine ssh` for Podman as shown above.) `.env` needs an absolute path and mode 600, which the `umask` sets. Optionally, set `TZ` in `.env` to your time zone, such as `America/New_York`.

<details><summary>Use a folder outside your home folder</summary>

Before your first start, run `colima stop`, then `colima start --edit`. Under `mounts:`, add the folder and the checkout as `- location:` entries with `writable: true`; custom mounts replace the default home mount ([Colima FAQ](https://github.com/abiosoft/colima/blob/main/docs/FAQ.md)).
</details>

## Add your Proton WireGuard key

1. In your [Proton VPN account](https://account.protonvpn.com), open **Downloads**, then **WireGuard configuration**.
2. Choose **GNU/Linux** and turn on **NAT-PMP (Port Forwarding)**, which the default VPN mode needs. Without it, the first start times out after 180 seconds and rolls back.
3. Create a configuration for any server and download it; the stack uses only its private key.

Change the first line to your download (`ls ~/Downloads/*.conf` shows its name), then run:

```sh
conf="$HOME/Downloads/proton-wg.conf"
mkdir -p secrets && chmod 700 secrets
(umask 077 && sed -n 's/^PrivateKey[[:space:]]*=[[:space:]]*//p' "$conf" | tr -d '[:space:]' > secrets/wireguard_private_key)
wc -c < secrets/wireguard_private_key
```

You should see `44`. If you see `0`, fix `conf` and run the lines again, or the start fails with `FAIL: secrets/wireguard_private_key is missing or empty`. The key never touches your clipboard or shell history. Then delete the download, which holds the same key; this line does nothing while the key file is empty:

```sh
[ -s secrets/wireguard_private_key ] && rm "$conf"
```

## Do a dry run

A dry run checks your setup without starting any containers:

```sh
CHECK_ONLY=1 ./start-stack.sh --runtime docker --context colima
```

The last line should be `PASS: static preflight completed without starting containers`. A `NOTE: state/servers.json is missing or unusable` line is normal on a first run. Only `0` and `1` are valid for `CHECK_ONLY`; other values such as `CHECK_ONLY=true` are refused. What it checks and changes: [Dry run: what it checks](verification.md#dry-run-what-it-checks).

## Start the stack

Now start for real, with the same flags:

```sh
./start-stack.sh --runtime docker --context colima
```

The first start downloads two container images and the DB-IP location database, so allow a few minutes; if that download fails, the start continues without the approximate location. Gluetun then has about a minute to connect to Proton, and the stack up to 180 seconds to pass the live check.

To watch Gluetun connect, run `./stack-compose.sh logs -f gluetun` in a second terminal in this folder as soon as `compose up` starts creating containers (do not wait for `Allowing up to 180 seconds for the stack to settle...`, which prints only after Gluetun turns healthy; if Gluetun fails before that, rollback removes the containers and their logs). Control-C stops only the watching.

You should see `PASS: stack started and passed the live connection check`, then, within 45 seconds, `PASS: stack monitor is watching (pid …, log: .monitor/monitor.log)`. A start only counts once the live check passes; otherwise `compose down` rolls everything back, removing the containers and their logs. The [monitor](verification.md#continuous-watch) is a small process on your Mac that re-checks the stack after changes; it is launched detached with `nohup`, though its lifetime after a launching shell exits is still an open item in [Live test results](live-test-results.md#run-colima-october-2026).

## Open qBittorrent

Open <http://127.0.0.1:8080> and sign in as `admin` with the temporary password from `./stack-compose.sh logs qbittorrent`; you should see a line that contains it. Then set your own under **Tools → Options → Web UI → Authentication**.

> [!WARNING]
> Do not change the privacy settings the stack enforces, including **Run external program**. Changing one fails the next live check or start, and the monitor stops the stack on a failed check. See [qBittorrent settings the stack enforces](configuration.md#qbittorrent-settings-the-stack-enforces).

Finished downloads land in `~/Torrents`, unfinished ones in `~/Torrents/temp`. Exactly three containers share Gluetun's network: Gluetun, qBittorrent and the tracker sync, which adds public trackers to new torrents.

> [!CAUTION]
> Never add another container to Gluetun's network. Anything there can control qBittorrent without a password, including settings that run programs inside the qBittorrent container.

## Stop and start again

Stop the stack, then start it again without flags; your first start saved the runtime in `.runtime.json`:

```sh
./stop-stack.sh
./start-stack.sh
```

The stop should end with `PASS: stack stopped, removed, and verified`, and the start with the same two `PASS` lines as before. Keep `.runtime.json` after you stop: the scripts use it to find the stack.

On Colima, the stack stays down after Colima or your Mac restarts until you run `colima start` and `./start-stack.sh`. Rootless Podman can bring it back by itself after a reboot, unwatched until the monitor starts. See [After a reboot or VM restart](maintenance.md#after-a-reboot-or-vm-restart).

## If something went wrong

If your first start failed before containers were created, your runtime is not saved yet: rerun with the same `--runtime` flags (for example, `--runtime docker --context colima`). Then look up what you saw:

- [`the stack did not become ready within …s`](troubleshooting.md#start-timed-out): usually NAT-PMP is off.
- [`dependency failed to start: container … is unhealthy`](troubleshooting.md#dependency-unhealthy): Gluetun could not connect in time.
- [`Runtime: could not validate the previous runtime; restore it before switching`](troubleshooting.md#previous-runtime): during your first dry run or start, usually a stopped `podman-machine-default` machine; run `podman machine start`.
- [A VPN app is running on your Mac](troubleshooting.md#vpn-app-on-mac)
- [The Web UI at 127.0.0.1:8080 does not load](troubleshooting.md#web-ui-wont-load)
- [Any other message](troubleshooting.md#look-up-a-message)

## Next steps

- Pick your VPN mode and exit countries with `./start-stack.sh --interactive`: [VPN modes and exit countries](vpn-modes.md).
- Learn what the live check and the monitor look at: [How it stays safe](verification.md).
- On rootless Podman with `podman-restart.service`: [Start the monitor at login](maintenance.md#monitor-at-login).
- Look up every command and option: [Commands](commands.md).
