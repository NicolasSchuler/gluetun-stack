# Maintenance

Step-by-step tasks for a running stack. Run every command in your checkout, the `gluetun-stack` folder. A task that ends with `./start-stack.sh` is done when it prints `PASS: stack started and passed the live connection check`; if the live check fails, everything is rolled back.

Read this if your stack already runs. Looking for an error message? See [Troubleshooting](troubleshooting.md). Terms: [glossary](README.md#glossary).

## Tasks at a glance

- **Routine:** [update](#update-to-a-new-version), [refresh GeoIP](#refresh-the-geoip-database), [back up and restore](#back-up-and-restore).
- **Restarts:** [reboot or VM restart](#after-a-reboot-or-vm-restart), [monitor at login](#monitor-at-login), [check the monitor](#check-that-the-monitor-is-running).
- **Changes:** [switch runtimes](#switch-runtimes), [downloads folder](#change-the-downloads-folder), [WireGuard key](#replace-the-wireguard-key).
- **Other:** [tracker synchronization](#tracker-synchronization), [uninstall](#uninstall).

## Update to a new version

New images come only with a new version of this repository, which pins them in `compose.yaml`. Bumping one yourself: [Bump a pinned image](../CONTRIBUTING.md#bump-a-pinned-image).

1. Run `git pull`, then `git diff --stat ORIG_HEAD HEAD -- .env.example contrib/launchd`. If it lists `.env.example`, copy new settings you want into `.env`. If it lists the plist example and you use the launch agent, [reinstall it](#remove).
2. Validate the configuration, download the new images and restart:

   ```sh
   ./stack-compose.sh config --quiet
   ./stack-compose.sh pull
   ./start-stack.sh
   ./check-connection.sh
   ```

`config --quiet` prints nothing when valid. The start recreates changed services, keeping your VPN mode and countries. Done when the start passes and `./check-connection.sh` exits 0; otherwise see [Look up an exit code](troubleshooting.md#look-up-an-exit-code).

## Refresh the GeoIP database

The live check's approximate location comes from a local DB-IP Lite copy in `geoip/`; your exit address is never sent to a geolocation service. `./start-stack.sh` refreshes it on every start, so you rarely need this.

```sh
./update-geoip.sh
```

- At most 35 days old: prints `PASS: local DB-IP City Lite database is current`.
- Older: downloads the newest monthly release and prints `PASS: installed DB-IP City Lite … at geoip/dbip-city-lite.mmdb`.
- Download failed: warns and keeps using a valid older copy.

To force a download, run `GEOIP_DB_MAX_AGE_DAYS=0 ./update-geoip.sh`. Run `./update-geoip.sh --help` for usage; unknown arguments are refused. Settings: [`update-geoip.sh` settings](configuration.md#update-geoipsh).

## After a reboot or VM restart

1. Start the container VM: run `colima start`, open Docker Desktop, or run `podman machine start`.
2. Run `./start-stack.sh`. Done when it passes and then prints `PASS: stack monitor is watching (pid …, log: .monitor/monitor.log)`.

Before step 2, both Colima/Docker Desktop and rootless Podman leave the containers down (`restart: "no"` across `compose.yaml` and both runtime overlays; see [Runtime overlays](architecture.md#runtime-overlays)). If only the VM restarted while the Mac stayed up, the old monitor may alert, then remove the stopped containers after its grace window. Do not change `restart: "no"`: a stack restored automatically by a daemon or VM boot service skips the live check and runs unwatched.
After a restart through Compose, run `./check-connection.sh`, then [check that the monitor is running](#check-that-the-monitor-is-running); a check does not start one. `./stack-compose.sh restart gluetun` also restarts qBittorrent and the tracker sync. Gluetun reconnects the VPN by itself, so do not add a watchdog that restarts only Gluetun.

<a id="monitor-at-login"></a>
## Start the monitor at login

This optional agent starts the monitor once at login. Use it if the stack can stay running across logins. After a reboot, start the VM and run `./start-stack.sh` as described above. The agent cannot start containers.

The monitor verifies a running stack and stops it on a failed verdict. It exits when the project is absent. If the VM is unavailable, the monitor alerts after four failed polls. The agent does not relaunch the monitor after an intentional stop.

### Install

Run this in your checkout: the agent records its full path. `plutil -lint` prints `…: OK`, and `launchctl bootstrap` starts the monitor right away.

```sh
mkdir -p ~/Library/LaunchAgents
agent=~/Library/LaunchAgents/local.gluetun-stack.monitor.plist
sed "s#__PROJECT_DIR__#$PWD#g" contrib/launchd/gluetun-stack-monitor.plist.example > "$agent"
plutil -lint "$agent"
launchctl bootstrap "gui/$(id -u)" "$agent"
```

To confirm, run `launchctl print "gui/$(id -u)/local.gluetun-stack.monitor"` and `tail -5 .monitor/monitor.log`:

- `Could not find service …`: the agent is not loaded.
- `state = running`, then within minutes `… monitor: initial verification completed; the monitor is ready`: it watches a running stack.
- `state = not running` and `… monitor: the project's containers are gone; the monitor exits`: no stack was running.
- `last exit code = 0` and no new log line: another monitor already watches the stack.

### Adjust the agent's environment

The agent sees only the plist's `EnvironmentVariables`, not your shell's. Its `PATH` must reach `python3` 3.11 or newer, `curl`, your engine and its Compose provider; compare it with `command -v python3 curl podman docker docker-compose`. `last exit code = 127` usually means `python3` is missing.

To change `PATH` (the whole string) or add a [monitor or checker setting](configuration.md#monitor-stacksh), edit the `plutil` line below and reload. `IP_CHECK_URL` can also live in `.env`.

```sh
agent=~/Library/LaunchAgents/local.gluetun-stack.monitor.plist
plutil -replace EnvironmentVariables.MONITOR_UNHEALTHY_GRACE_SECONDS -string 300 "$agent"
launchctl bootout "gui/$(id -u)" "$agent"
launchctl bootstrap "gui/$(id -u)" "$agent"
```

### Remove

```sh
agent=~/Library/LaunchAgents/local.gluetun-stack.monitor.plist
launchctl bootout "gui/$(id -u)" "$agent"
rm "$agent"
```

A stack its monitor watched is now unwatched: run `./start-stack.sh` or start the monitor [by hand](commands.md#monitor-stacksh). After moving the checkout or a plist example change, [install](#install) it again with your settings.

## Check that the monitor is running

Run:

```sh
ps -p "$(cat .monitor/lock/pid)" -o pid=,command=
tail -5 .monitor/monitor.log
```

It runs if `ps` prints a line ending in `monitor-stack.sh`. Nothing, or an error such as `No such file or directory`, means it does not: see [The monitor is not running](troubleshooting.md#monitor-not-running).

## Switch runtimes

Privilege differences between runtimes: [Rootless Podman and Docker](verification.md#rootless-podman-and-docker). The new engine downloads its own images; nothing on the old VM is moved or deleted.

1. [Back up](#back-up-and-restore) your settings, key and qBittorrent profile.
2. Run `./stop-stack.sh`. Continue once it prints `PASS: stack stopped, removed, and verified`, or exits 2 ([stopped, but not cleanly](troubleshooting.md#stop-exit-2)). Leave the old runtime running.
3. Set up the new runtime and share your checkout and downloads folder with its VM: see [Choose a runtime](getting-started.md#choose-a-runtime) and [Choose a downloads folder](getting-started.md#choose-a-downloads-folder).
4. Start once, naming the new runtime:

   | New runtime | Command |
   | --- | --- |
   | Colima | `./start-stack.sh --runtime docker --context colima` |
   | Docker Desktop | `./start-stack.sh --runtime docker --context desktop-linux` |
   | Rootless Podman | `./start-stack.sh --runtime podman --connection podman-machine-default` |

The start saves the new runtime in `.runtime.json` for later commands. It refuses the switch and keeps the saved runtime if the old runtime is unreachable, or still has this project's containers (even stopped ones), monitor or live check. See [The start refuses to switch runtimes](troubleshooting.md#previous-runtime).

Keep `.runtime.json` after you stop: deleting it to force a switch can hide a stack still running on the old engine. If it was lost, stop with the **old** runtime's flags (using the table in step 4), as in [The saved runtime record is gone](troubleshooting.md#saved-runtime-missing).

## Change the downloads folder

1. Run `./stop-stack.sh`.
2. Create the new folder where your container VM can see and write it; see [Choose a downloads folder](getting-started.md#choose-a-downloads-folder).
3. To keep existing torrents, move their files into it now. qBittorrent still sees the folder as `/downloads`, so it finds them.
4. In `.env`, set `DOWNLOADS_PATH=` to its absolute path, such as `/Users/you/Torrents`.
5. Run `./start-stack.sh`. A wrong path fails early; see [Look up a message](troubleshooting.md#look-up-a-message).

## Replace the WireGuard key

Do this after making a new Proton WireGuard configuration with NAT-PMP (port forwarding) on, for example because the old key may be exposed.

1. Run `./stop-stack.sh`, so Gluetun starts again with the new key.
2. Write the new key with the recipe in [Add your Proton WireGuard key](getting-started.md#add-your-proton-wireguard-key); it overwrites `secrets/wireguard_private_key`.
3. Run `./start-stack.sh`.

## Back up and restore

Back up these four items, and downloads separately. Everything else comes from Git or the next start.

- `.env`: your settings and VPN selection.
- `.runtime.json`: the saved runtime.
- `secrets/wireguard_private_key`: your WireGuard key.
- `qbittorrent/config/`: qBittorrent's settings, password hash and torrent list.

Leave out `.monitor/` (logs and locks), and do not delete its `.guard` files while you use this checkout. Stop the stack first so qBittorrent's files are complete:

```sh
./stop-stack.sh
(umask 077 && tar -cf "$HOME/gluetun-stack-backup.tar" .env .runtime.json secrets/wireguard_private_key qbittorrent/config)
tar -tvf "$HOME/gluetun-stack-backup.tar"
./start-stack.sh
```

> [!CAUTION]
> The archive contains your WireGuard private key and qBittorrent's password hash. Keep it only on encrypted storage, and delete copies you no longer need.

To restore on the same Mac, into this checkout or a fresh clone, first stop any stack running from the existing checkout with `./stop-stack.sh`. Then extract and set the file modes the start requires:

```sh
tar -xpf "$HOME/gluetun-stack-backup.tar"
chmod 600 .env secrets/wireguard_private_key
chmod 700 secrets
./start-stack.sh
```

On another Mac, add `--exclude .runtime.json` to `tar -xpf`, since that record points to the old Mac's VM, and start as in [Switch runtimes](#switch-runtimes).

## Tracker synchronization

The `trackers-sync` service sets qBittorrent's automatic trackers for new torrents. At every start and every 24 hours, it fetches the public `trackers_best.txt` list from ngosang/trackerslist through the tunnel. It drops blank lines and duplicates, and rejects a list that is too big, empty or malformed ([`sync-trackers.sh` settings](configuration.md#sync-trackerssh)).

Existing torrents are unchanged. A failure before the update request leaves the previous list in place. If the request times out or readback fails, qBittorrent may already have applied the new list. The sync retries after 5 minutes. To confirm, look for `… trackers-sync: synchronized and verified … trackers for newly added torrents` in `./stack-compose.sh logs --tail 20 trackers-sync`. The ngosang/trackerslist project chooses which trackers learn your torrents and VPN exit address; see [Trust boundaries](verification.md#trust-boundaries).

> [!WARNING]
> Private trackers are not supported. The sync adds public trackers to every new torrent, which can break a private tracker's rules. You cannot switch it off: if `trackers-sync` is stopped or removed, every live check reports `NOT READY`. A start then rolls back, and the monitor stops a running stack after its grace window.

## Uninstall

1. [Back up](#back-up-and-restore) anything you want to keep.
2. Run `./stop-stack.sh` and wait for `PASS: stack stopped, removed, and verified`. If you installed the launch agent, [remove it](#remove).
3. Delete the checkout, for example `rm -rf gluetun-stack` from its parent folder. This removes your settings, key, qBittorrent profile and saved runtime, not your downloads. Container images stay in the VM until you remove them, or the VM, with your runtime's tools.

## Next steps

- When the monitor stops the stack: [Continuous watch](verification.md#continuous-watch).
- More: [VPN modes and exit countries](vpn-modes.md), [Configuration](configuration.md), [Commands](commands.md).
