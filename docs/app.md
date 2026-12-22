# Use the Mac app

[Docs](README.md) / **Mac app** · [Set up](getting-started.md#set-up-with-the-mac-app) · [Troubleshooting](troubleshooting.md)

`Gluetun Stack.app` starts and stops the VPN, shows whether it’s verified and
manages your torrents. It lives in a window and in the menu bar. All safety
checks run in the same scripts the command line uses, and the monitor keeps
watching even when the app is closed.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/screens/hero-dark.webp">
  <img src="assets/screens/hero-light.webp" width="880" alt="The Mac app while connected: the window shows Connected &amp; Verified in Zurich with three Linux ISOs transferring, and the menu bar panel beside it shows the same status.">
</picture>
<br><sub>The window and the menu bar panel while connected. Sample data.</sub>
</p>

[Read the status](#read-the-status) · [Look back](#look-back-and-test) · [Window](#the-window) · [Menu bar](#the-menu-bar) · [Add torrents](#add-torrents) · [Change country](#change-country-or-mode) · [Automate](#let-it-work-on-its-own) · [Settings](#settings) · [Shortcuts](#keyboard-shortcuts)

## Read the status

The same status appears in the window and as a crab in the menu bar.

| Status | What it means | What to do |
| --- | --- | --- |
| **Connected & Verified** | The live check passed and the monitor is watching. | Nothing. |
| **Starting…** | The VPN is connecting or the first checks are running. | Wait. You can cancel. |
| **Reconnecting Safely** | The tunnel dropped. The kill switch blocks traffic until it’s back. | Wait. The monitor stops everything if it takes too long. |
| **Running Without Monitor** | The containers run, but nothing rechecks them. | Click **Restart Monitor**. |
| **Degraded** | A service failed its health check. | Wait for it to recover, or stop the VPN. |
| **Verification Inconclusive** | A check couldn’t finish, for example because an address service didn’t answer. | Choose **Verify Connection** in a minute. |
| **Checking Stack Status…** | The app is reading the state for the first time. | Wait a moment. |
| **Stack Status Unknown** | The app couldn’t read the stack’s state at launch. | Check that your container VM is running, then retry. |
| **Status May Be Out of Date** | The app hasn’t been able to read the state recently. | Check that your container VM is running. |
| **Leak Detected — Stack Stopped** | A check found a path around the VPN. Everything was stopped. | [Find the cause](troubleshooting.md#exit-3-4-leak) before you start again. |
| **Leak Detected — Stop Not Confirmed** | A check found a path around the VPN, and containers may still be running. | Click **Stop Everything Now**. If the status stays, [stop from Terminal](troubleshooting.md#emergency-stop). |
| **Stopped** | No VPN or qBittorrent containers are running. | Click **Start VPN**. |

A verified status describes the last check. [What a check can and can’t show](verification.md#what-it-cannot-do)

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/screens/leak-alert-dark.webp">
  <img src="assets/screens/leak-alert-light.webp" width="880" alt="After a simulated leak the window and the menu bar panel show Leak Detected — Stack Stopped, the reason in red, and buttons for the history and diagnostics.">
</picture>
<br><sub>A simulated leak: what the check observed, and that everything has been stopped.</sub>
</p>

## Look back and test

**History** (**⌘Y**, or **Show History…** in the menu bar panel and in a leak
alert) lists every check, start, stop and alert with its time and reason.
**Problems** hides everything that went well. Click **results** beside a check
to see each finding. The history stays on your Mac and contains no IP
addresses or torrent names. It’s the same record as
[`gluetun-stack history`](commands.md#gluetun-stack-history).

**Test Kill Switch…** in the **VPN & Transfers** menu starts a separate
container that tries to send data past the VPN tunnel. Every attempt has to
be refused. The VPN has to be running, and the first test downloads a small
image, which can take up to 90 seconds. If the kill switch turns out to be
open, the test stops the VPN and qBittorrent automatically; if anything
remains running, click **Stop Everything Now**.

## The window

- **Top** · The status, your exit city and country, and the start or stop
  button. The toolbar holds **Verify Connection**, **Rotate Exit IP**,
  **Open qBittorrent Web UI** and the switches for the log and inspector.
- **VPN & Stack** · Exit country, mode, forwarded port, monitor and downloads
  folder. Click the country or mode to change it. The copy button puts your
  exit address on the clipboard.
- **Notices** · Anything that needs you, such as low disk space or settings
  that apply after a restart. Each one has a button that fixes it.
- **Transfers** · Your torrents with search, filters and multiple selection.
  Double-click one, or press **⌘I**, for its files, trackers, peers, limits,
  category and tags.
- **Activity Log** · What the scripts printed. Press **⌘L**. If something
  failed, **Jump to First Failure** takes you there.

## The menu bar

Click the crab to see your exit country, address and speeds without opening
the window. From here you can start or stop the VPN, switch the country and
add a copied magnet link. **⋯** holds the rest. Right-click the Dock icon to
start, stop or verify.

The app asks for permission to send notifications after your first successful
start. Allow it so a leak alert reaches you while the window is closed.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/screens/menubar-countries-dark.webp">
  <img src="assets/screens/menubar-countries-light.webp" width="400" alt="The menu bar panel with its country list open, showing favorites, recent countries, privacy tiers and server counts.">
</picture>
<br><sub>Switching the exit country from the menu bar.</sub>
</p>

## Add torrents

Drop a `.torrent` file or a magnet link onto the window, click a magnet link
in your browser, press **⌘V** in the window or use **Add…**.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/screens/drop-to-add-dark.webp">
  <img src="assets/screens/drop-to-add-light.webp" width="760" alt="A torrent file dragged onto the connected window, which shows the target Drop to Add via Verified VPN.">
</picture>
<br><sub>Dropping a file on the window.</sub>
</p>

If the VPN isn’t verified yet, the app holds torrents in a queue and adds
them once the check passes. The queue lives in memory, so quitting the app
discards it. The app asks first.

To open magnet links from your browser with the app, make it the default
torrent app in **Settings → Transfers → Adding Torrents**.

**Sort them with categories and tags.** Right-click one or several torrents
and choose **Category** or **Tags**, or create a new one there. A category can
have its own folder inside your downloads folder, and the **Add Torrent**
window fills it in when you pick the category. Once there is a category or a
tag, a menu beside the search field shows only the torrents that have it.

## Change country or mode

Pick a country in the menu bar or in **Settings → VPN**. Countries are grouped
by how well they protect your privacy, and each shows how many servers fit
your mode. [How they’re ranked](proton-country-privacy-ranking.md) ·
[Compare the modes](vpn-modes.md#which-mode-should-i-use)

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/screens/exit-countries-dark.webp">
  <img src="assets/screens/exit-countries-light.webp" width="680" alt="The VPN settings with three modes and a list of exit countries, each with its privacy tier, score and server count.">
</picture>
<br><sub>Choosing exit countries in Settings.</sub>
</p>

Changing the country of a running VPN stops qBittorrent, reconnects and runs
the full check again. If the new country can’t be verified, the app restores
your previous choice and leaves the VPN stopped.

## Let it work on its own

- **Stop VPN when done** · In the Transfers header. Stops the VPN after the
  last download finishes, following a countdown you can cancel.
- **Stay awake** · Keeps the Mac awake while downloads are active and lets it
  sleep below a battery level you choose. **Settings → General**.
- **Turtle Mode** · Limits speeds now or on a schedule.
- **Low disk space** · Pauses downloads before the disk is full.
- **On a hotspot** · When your Mac joins a personal hotspot or a network in
  Low Data Mode, the app can turn on Turtle Mode, pause all transfers or stop
  the VPN. Choose one in **Settings → General**; it’s off at first. The app
  never undoes this by itself, it offers you a button.
- **Shortcuts and Focus** · Start or stop the VPN, change country, add a
  torrent, pause or resume all of them, or get a summary of your transfers
  from the Shortcuts app. A Focus can turn on Turtle Mode, pause torrents or
  stop the VPN.
- **Alerts on your phone** · Finished downloads, and on request leaks and
  forced stops, go to a webhook such as ntfy or Pushover. **Settings →
  Transfers → When a Download Finishes**. By default, safety alerts use your
  Mac’s normal connection, because the VPN is usually stopped by then; the
  service that receives them therefore sees your home IP address. If you turn
  on **Send Through the VPN** (`TORRENT_COMPLETE_WEBHOOK_VIA_PROXY=1`),
  webhooks never fall back to your normal connection, so safety alerts cannot
  be delivered after the VPN has stopped.
- **Key reminder** · Proton’s WireGuard configurations last a year. The app
  tells you from day 335 on, with the steps to renew yours.
- **At login** · Open the app, or only restart the monitor.
  [What the login agent does](maintenance.md#monitor-at-login)

After a reboot nothing starts by itself, so the VPN is always verified first.

## Settings

| Pane | What you’ll find |
| --- | --- |
| **General** | Startup, menu bar icon, staying awake, metered connections, low disk space, updates, data folder and the setup assistant |
| **VPN** | Mode, countries, servers, shared proxy for other apps, DNS and packet size |
| **Transfers** | Folders, magnet links, public or private trackers, speed and seeding limits, completion actions |
| **Security** | WireGuard key, qBittorrent password, proxy credentials and the protections that can’t be turned off |
| **Runtime** | Docker, Colima or Podman, starting the VM and updating container images |
| **Advanced** | Kill switch test, check addresses, timeouts, monitor behavior, location database and diagnostics |

**General** applies changes at once. **VPN**, **Transfers** and **Advanced**
wait for **Save**. Some settings need a stopped VPN and say so.

## Keyboard shortcuts

| Keys | Action |
| --- | --- |
| **⇧⌘S** | Start or stop the VPN |
| **⌘R** | Verify the connection |
| **⌘Y** | Show the history |
| **⇧⌘R** | Rotate the exit IP |
| **⇧⌘T** | Turn Turtle Mode on or off |
| **⇧⌘O** | Open the qBittorrent Web UI |
| **⌘O** | Add a torrent file |
| **⌘V** | Paste a magnet link |
| **⌘F** | Search your transfers |
| **⌘I** | Show or hide the Torrent Inspector |
| **⌘L** | Show or hide the Activity Log |

## Quit, update or remove

**Quit** asks whether to keep the VPN running. If you keep it, the monitor
keeps watching without the app and still sends notifications.

**Update** after stopping the VPN and quitting the app. Then replace it with
the [latest download](https://github.com/NicolasSchuler/gluetun-stack/releases/latest)
or run `brew upgrade --cask gluetun-stack`. The app looks for updates only if
you turn that on in **Settings → General**.

**Remove** it by stopping the VPN, quitting and moving the app to the Trash.
Your settings, key and qBittorrent profile stay in
`~/.local/share/gluetun-stack` until you delete that folder. Your downloads
are never touched.

[Packaging details](packaging.md) · [Report a problem](troubleshooting.md#first-collect-the-facts) · [All docs](README.md)
