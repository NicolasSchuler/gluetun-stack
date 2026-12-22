# Maintenance

[Docs](README.md) / **Maintenance** · [Commands](commands.md) · [Troubleshooting](troubleshooting.md)

Run these commands from your `gluetun-stack` folder. After a start, look
for [both confirmations](getting-started.md#start-the-stack). The stack
can pass its live check before the monitor is ready.

## Tasks at a glance

- **Restart** · [After a reboot](#after-a-reboot-or-vm-restart) · [Check the monitor](#check-that-the-monitor-is-running) · [Monitor at login](#monitor-at-login)
- **Change** · [Runtime](#switch-runtimes) · [Downloads folder](#change-the-downloads-folder) · [WireGuard key](#replace-the-wireguard-key) · [VPN mode or countries](vpn-modes.md)
- **Maintain** · [Update](#update-to-a-new-version) · [Refresh GeoIP](#refresh-the-geoip-database) · [Check tracker sync](#tracker-synchronization)
- **Move or remove** · [Back up and restore](#back-up-and-restore) · [Uninstall](#uninstall)

## After a reboot or VM restart

1. Start your VM. Run `colima start`, open Docker Desktop or run
   `podman machine start`, depending on your saved runtime — or set
   `AUTO_START_VM=1` in `.env` (or **Settings → Runtime** in
   `Gluetun Stack.app`) so `./start-stack.sh` wakes the pinned VM
   automatically without changing global defaults.
2. Run `./start-stack.sh` and wait for both the live check and the monitor.
3. Open [qBittorrent](http://127.0.0.1:8080).

Both runtimes leave containers down after a reboot. Keep `restart: "no"`
so every start goes through verification. If just the VM restarted, the
monitor on your Mac may still be running. It can alert or remove stopped
containers after the [grace period](verification.md#continuous-watch).

Gluetun reconnects the VPN itself. Avoid watchdogs that restart only
Gluetun. A manual `./stack-compose.sh restart gluetun` also restarts
qBittorrent and tracker sync. After a Compose restart, run
[`./check-connection.sh`](commands.md#check-connectionsh) and check the
monitor separately. The checker cannot start it.

## Check that the monitor is running

`./gluetun-stack status` shows whether the monitor is running and ready.
`./gluetun-stack history` shows when it was watching over the last days.
To look at the files yourself, use this.

```sh
if [ -f .monitor/lock/pid ]; then
  ps -p "$(cat .monitor/lock/pid)" -o pid=,command=
else
  echo "no monitor PID file"
fi
ls .monitor/lock/ready 2>/dev/null || echo "not ready"
tail -n 10 .monitor/monitor.log
```

- **Running** · `ps` should show `monitor-stack.sh` for the recorded PID.
- **Ready** · Look for the `ready` file. The monitor creates it after its
  first stable check. The corresponding log line ends with
  `the monitor is ready`.
- **Still checking** · If the process exists without the file, follow the
  log with `tail -f .monitor/monitor.log`. Ctrl-C ends the log stream.

The log survives a stop. A past success alone cannot tell you whether
the process is still watching. [Resolve a missing monitor](troubleshooting.md#monitor-not-running)
or [respond to an alert](troubleshooting.md#monitor-alerts).

<a id="monitor-at-login"></a>

## Start the monitor at login

This optional macOS launch agent is useful if containers stay up across
logins. It runs the monitor once at login. It cannot start containers or
relaunch a monitor after an intentional stop. After a reboot, follow
[the normal restart steps](#after-a-reboot-or-vm-restart).

### Install

```sh
./gluetun-stack launchd install
./gluetun-stack launchd status
```

Remove it with `./gluetun-stack launchd uninstall`. The Mac app has the same
switch in **Settings → General**. The rest of this section does it by hand
and explains how to adjust the agent.

<details>
<summary>Install the agent by hand</summary>

The agent records the full path of this checkout. The block below refuses
to overwrite an existing plist and starts the agent immediately. If a
monitor is already running, the second one exits.

```sh
(
  set -eC
  dir="$HOME/Library/LaunchAgents"
  agent="$dir/local.gluetun-stack.monitor.plist"
  mkdir -p "$dir"
  cat contrib/launchd/gluetun-stack-monitor.plist.example > "$agent"
  plutil -replace WorkingDirectory -string "$PWD" "$agent"
  plutil -replace ProgramArguments.2 -string \
    "$PWD/lib/monitor-files.py" "$agent"
  plutil -lint "$agent"
  launchctl bootstrap "gui/$(id -u)" "$agent"
)
```

Expect `plutil` to print `OK`. Check the agent and the latest log entries.

```sh
launchctl print "gui/$(id -u)/local.gluetun-stack.monitor"
tail -n 10 .monitor/monitor.log
```

</details>

**What the agent’s state means**

- `Could not find service` means the agent isn’t loaded.
- `state = running` means the agent is active. [Check readiness](#check-that-the-monitor-is-running).
- If all containers are gone, the monitor logs that and exits.
- Exit `0` without a new log entry can mean another monitor is running.
- Exit `1` without a new log entry often means `PATH` resolved macOS’s older
  `/usr/bin/python3` (below 3.11) or `.monitor/` state failed validation
  (stderr goes to `/dev/null`). Verify that the first `python3` in the plist
  `PATH` prints 3.11 or newer.
- Exit `127` often means the agent couldn’t find `python3`.

### Adjust the agent’s environment

The agent doesn’t inherit your interactive shell settings. Check the
`PATH` in its plist against `command -v python3 curl podman docker docker-compose`.
It needs Python 3.11 or newer, curl, your engine and Docker Compose.
Include `PODMAN_COMPOSE_PROVIDER` if you needed it during setup.

To change an [environment setting](configuration.md#monitor-stacksh),
edit the example below and reload. Reloading can interrupt the watch. If a
monitor started by `./start-stack.sh` is already running, `launchctl bootout`
won’t stop it, so the reloaded agent will exit `0` without taking over; stop
that monitor (or restart the stack) so the agent acquires the lock, then
[verify the new monitor](#check-that-the-monitor-is-running).

```sh
agent="$HOME/Library/LaunchAgents/local.gluetun-stack.monitor.plist"
plutil -replace EnvironmentVariables.MONITOR_UNHEALTHY_GRACE_SECONDS \
  -string 300 "$agent"
plutil -lint "$agent"
launchctl bootout "gui/$(id -u)" "$agent"
launchctl bootstrap "gui/$(id -u)" "$agent"
```

### Remove

Run `./gluetun-stack launchd uninstall`. To do it by hand, unload the agent
before removing its plist from your LaunchAgents folder.

```sh
agent="$HOME/Library/LaunchAgents/local.gluetun-stack.monitor.plist"
launchctl bootout "gui/$(id -u)" "$agent"
```

After a successful unload, open `~/Library/LaunchAgents` in Finder and
move `local.gluetun-stack.monitor.plist` to the Trash. Leaving the plist
in place can reload the agent at login and blocks reinstallation.

If the stack is running, make sure it still has a monitor or
[start one by hand](commands.md#monitor-stacksh). To move the checkout
or refresh the template, [install the agent again](#install) and reapply
any custom settings.

## Switch runtimes

1. Run `./stop-stack.sh` on the old runtime. Wait for verified removal.
   If it [exits 2](troubleshooting.md#stop-exit-2), review the unclean
   shutdown before proceeding. **Leave the old VM available.**
2. [Back up](#back-up-and-restore) your settings, key and qBittorrent profile.
3. [Prepare the new runtime](getting-started.md#choose-a-runtime). Share
   your checkout and [downloads folder](getting-started.md#choose-a-downloads-folder)
   with its VM.
4. Use the [start command for the new runtime](getting-started.md#start-the-stack)
   once. Later starts reuse that selection.

The new engine downloads its own images. Docker and rootless Podman have
[different privileges](verification.md#rootless-podman-and-docker).
Your downloads stay on your Mac.

> [!IMPORTANT]
> Keep `.runtime.json` after a stop. The start needs it to check the old
> target for containers, even stopped ones, and for a monitor or checker.
> If [the switch is refused](troubleshooting.md#previous-runtime), resolve
> the old target first. If [the record is missing](troubleshooting.md#saved-runtime-missing),
> stop with the old runtime’s flags.

## Change the downloads folder

1. Run `./stop-stack.sh` and confirm removal.
2. [Create and share the new folder](getting-started.md#choose-a-downloads-folder).
   Copy existing downloads and partial files into it, keeping their paths.
3. Set `DOWNLOADS_PATH` in `.env` to the new absolute path.
4. Run `./start-stack.sh`. qBittorrent still sees `/downloads`. Confirm
   the torrents have their data before removing any old copies.

## Replace the WireGuard key

**Is it about to expire?** Proton configurations are valid for a limited
time. Open **Downloads → WireGuard configuration** in
[your Proton account](https://account.protonvpn.com) and extend yours. The
key stays the same, so there’s nothing to change here. `./gluetun-stack status`
reminds you once the installed key is 335 days old.

**To install a new key**, [create a configuration](getting-started.md#create-a-wireguard-configuration)
and import it. The command checks the file and never prints the key.

```sh
./stop-stack.sh
./gluetun-stack wireguard-key --wg-conf ~/Downloads/proton-wg.conf --force
./start-stack.sh
```

Once the connection works, delete the download and revoke the old
configuration in your Proton account. In the Mac app, use
**Settings → Security**.

<details>
<summary>Replace the key by hand</summary>

If a first import left an empty regular file and you’ve never started
the stack, follow steps 2 and 3, then [return to your dry run](getting-started.md#do-a-dry-run)
with the original runtime flags. If any part of the key path is a
symbolic link, resolve that before proceeding.

1. For an existing stack, run `./stop-stack.sh` and confirm removal.
   If the old key may be exposed, revoke it in your Proton account.
2. [Create and import a new configuration](getting-started.md#add-your-proton-wireguard-key).
   In the import block, use the download’s filename and **change the output line**
   to `out=secrets/wireguard_private_key.new`. Leave the old key in place.
3. Continue only if this import printed `44`. The following command asks
   before replacing the old key. Confirm the destination before accepting.

   ```sh
   mv -i secrets/wireguard_private_key.new secrets/wireguard_private_key
   ```

4. Run `./start-stack.sh`. Once the new key works, remove the extra
   download if you no longer need it. Keep the installed key private.

</details>

## Update to a new version

With the Homebrew CLI, stop the stack and run `brew upgrade gluetun-stack`.
For the Mac app, stop the VPN, quit the app and run
`brew upgrade --cask gluetun-stack`, or replace the app with the
[latest download](https://github.com/NicolasSchuler/gluetun-stack/releases/latest).
The rest of this section covers a checkout and the container images.

Images track `:latest` in Compose; follow the
[image update procedure](../CONTRIBUTING.md#bump-a-pinned-image).
Check for local edits before pulling changes.

```sh
git status --short
```

When you’re ready to update, bring in the changes. If `git pull` updates your
checkout, review changes to the settings, qBittorrent defaults and launch agent
templates (`ORIG_HEAD` exists only when `git pull` moved `HEAD`).

```sh
git pull --ff-only
git diff ORIG_HEAD HEAD -- .env.example qbittorrent/defaults/qBittorrent.conf contrib/launchd
```

Apply any new settings you want to `.env`. If the plist changed and you use
the agent, [remove](#remove) and [reinstall](#install) it. Then validate,
pull the latest images and start. Each step must succeed before the next.

```sh
./stack-compose.sh config --quiet &&
  ./stack-compose.sh pull &&
  ./start-stack.sh
```

A valid configuration produces no output from `config --quiet`. Startup
recreates changed services and uses your saved mode and countries.

For guided container image updates with digest reporting and automatic
rollback if post-upgrade verification fails, run:

```sh
./gluetun-stack upgrade-images
```

You can also click **Update Images** in **Settings → Runtime** in
`Gluetun Stack.app`. See [Commands](commands.md#gluetun-stack-upgrade-images)
for options (`--pull-only`, `--json`) and exit codes.

## Refresh the GeoIP database

Startup already checks the age of the local DB-IP City Lite database.
To refresh it separately, run `./update-geoip.sh`.

- **Current** · A valid copy up to 35 days old is reused by default.
- **Installed** · A new monthly release is available in `geoip/`.
- **Download failed** · A valid older copy remains usable. Without one,
  the location line is unavailable. The live check can still pass.

[Force a refresh](commands.md#update-geoipsh) · [Configure the database](configuration.md#update-geoipsh)

## Tracker synchronization

> [!NOTE]
> `trackers-sync` runs only in the default `TRACKER_MODE=public` mode
> (`STACK_PROFILE=full`), where it adds public trackers to new torrents.
> Private trackers are supported via opt-in `TRACKER_MODE=private`
> (`gluetun-stack config set --tracker-mode private` when stopped, or
> `gluetun-stack reconnect --tracker-mode private` while running), which omits
> `trackers-sync`, disables DHT/PeX/LSD/auto-trackers/anonymous mode, clears
> `AdditionalTrackers` and any cached URL tracker list, and sets
> `Encryption=0`.

At service startup and every 24 hours after a success, the sync fetches
`trackers_best.txt` from [ngosang/trackerslist](https://github.com/ngosang/trackerslist)
through the tunnel. It removes duplicates and blank lines, rejects
oversized, empty or malformed lists, and checks qBittorrent’s saved
preferences. Existing torrents keep their trackers.

```sh
./stack-compose.sh logs --tail 20 trackers-sync
```

Look for `synchronized and verified … trackers for newly added torrents`.
A failure before the update leaves the previous list in place. If the
request times out or readback fails, the new list may already apply.
The service retries after five minutes by default.

[Who receives torrent information](verification.md#trust-boundaries) · [Sync settings](configuration.md#sync-trackerssh)

## Back up and restore

Run `./stop-stack.sh` and confirm removal before copying the profile.
Save downloads separately. Leave out `.monitor/` and leave its guard
files in place.

> [!CAUTION]
> The backup contains your WireGuard private key, qBittorrent password
> hash, torrent list and runtime details. The archive itself is unencrypted.
> Use encrypted storage and keep the archive private.

On encrypted storage, choose a new archive name. This example uses your
home folder and refuses to replace an existing file.

```sh
(
  set -eC
  umask 077
  archive="$HOME/gluetun-stack-backup.tar"
  tar -cf - .env .runtime.json secrets/wireguard_private_key \
    qbittorrent/config > "$archive"
  tar -tf "$archive"
)
```

Check the listing for all four items. If you’re only making a backup, you
can now run `./start-stack.sh`.

### Restore

Use a trusted backup in a fresh checkout. Stop any stack using the old
checkout first. Run only the matching block. Both restrict access to
the key folder before restoring the files.

#### Same Mac and original VM

Restore the saved target along with the profile.

```sh
(
  set -e
  umask 077
  chmod 700 secrets
  tar -xpf "$HOME/gluetun-stack-backup.tar"
  chmod 600 .env .runtime.json secrets/wireguard_private_key
)
```

Restore your downloads and check `DOWNLOADS_PATH`. Start the original
VM and run `./start-stack.sh`.

#### Different Mac

Exclude the runtime record because it points to the original Mac’s VM.

```sh
(
  set -e
  umask 077
  chmod 700 secrets
  tar --exclude .runtime.json -xpf "$HOME/gluetun-stack-backup.tar"
  chmod 600 .env secrets/wireguard_private_key
)
```

Restore downloads, update `DOWNLOADS_PATH` and share the new paths with
the VM. [Run preflight with the new runtime flags](getting-started.md#do-a-dry-run)
and use the same flags for the first start.

## Uninstall

1. Run `./stop-stack.sh` and wait for verified removal. If you installed
   the login agent, [unload it and remove its plist](#remove).
2. [Back up](#back-up-and-restore) anything you need, including your
   downloads separately. Leave the stack stopped.
3. Confirm your downloads and backups are outside the checkout. Removing
   the checkout also removes the key, settings, profile and saved runtime.
   Container images stay in the VM until removed with your runtime’s tools.

[All tasks](#tasks-at-a-glance) · [Troubleshooting](troubleshooting.md) · [All docs](README.md)
