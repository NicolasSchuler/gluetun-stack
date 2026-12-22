# Documentation

[**Set up**](getting-started.md) · [Mac app](app.md) · [Commands](commands.md) · [Settings](configuration.md) · [Clients & Automation](clients.md) · [Glossary](#glossary)

## Fix a problem

- [Stop everything now](troubleshooting.md#emergency-stop)
- [I saw a leak warning](troubleshooting.md#exit-3-4-leak)
- [My first start failed](troubleshooting.md#the-stack-wont-start)
- [The monitor didn’t start](troubleshooting.md#monitor-not-running) or [sent an alert](troubleshooting.md#monitor-alerts)
- [I can’t open qBittorrent](troubleshooting.md#web-ui-wont-load) or [I lost my password](troubleshooting.md#lost-password)
- [Find a message](troubleshooting.md#look-up-a-message) or [look up an exit code](troubleshooting.md#look-up-an-exit-code)

## Use the stack

- [Find your way around the Mac app](app.md)
- [Choose a runtime](getting-started.md#choose-a-runtime) or [start again after a reboot](maintenance.md#after-a-reboot-or-vm-restart)
- [Check the monitor](maintenance.md#check-that-the-monitor-is-running) or [start it at login](maintenance.md#monitor-at-login)
- [Choose a VPN mode](vpn-modes.md#which-mode-should-i-use) or [exit countries](vpn-modes.md#change-exit-countries)
- [Change the downloads folder](maintenance.md#change-the-downloads-folder)
- [Manage torrents from CLI, Watch Folder & third-party clients](clients.md)
  or [connect Sonarr, Radarr and Prowlarr](clients.md#sonarr-radarr-and-prowlarr)
- [Get leak and shutdown alerts on your phone](commands.md#gluetun-stack-alerts)
- [Update](maintenance.md#update-to-a-new-version), [back up](maintenance.md#back-up-and-restore) or [switch runtimes](maintenance.md#switch-runtimes)
- [All maintenance tasks](maintenance.md) · [All troubleshooting topics](troubleshooting.md)

## Understand the checks

- [How the stack works](verification.md) and [what it cannot verify](verification.md#what-it-cannot-do)
- [What each check result means](verification.md#what-the-results-mean)
- [Try to get around the VPN yourself](verification.md#try-to-break-out)
- [See what happened and when](verification.md#look-back-at-what-happened)
- [Verify a download](packaging.md#verify-a-download)
- [What a dry run changes](verification.md#dry-run-what-it-checks)
- [Who sees your IP address](verification.md#trust-boundaries) and [public vs. private tracker mode](maintenance.md#tracker-synchronization)
- [What’s been tested live](live-test-results.md)
- [Why these exit countries](proton-country-privacy-ranking.md)

<a id="project"></a>

## Contribute

[Architecture](architecture.md) · [Packaging](packaging.md) · [Project rules](../AGENTS.md) · [Contributing](../CONTRIBUTING.md) · [Artwork](artwork.md) · [Security](../SECURITY.md) · [LLM guide](../llms.txt) · [Planning notes](../dev/README.md)

## Glossary

### Checking the connection

- **Live check** · `./check-connection.sh` inspects the running stack and compares
  the public IP addresses of the Mac, the container VM and the VPN exit.
- **Monitor** · The background process on your Mac that repeats the live check
  when it detects changes and about once a day by default.
- **Parked** · qBittorrent waits on the loopback interface (`lo`, port `0`)
  while the VPN connects or reconnects.
- **Startup rollback** · If a start cannot complete verification, the script
  tries to stop and remove the containers. Your saved settings remain.
- **Leak shutdown** · The emergency stop triggered by a leak verdict.
  [Exit 4 needs immediate action](troubleshooting.md#exit-3-4-leak).

For **passed**, **failed check**, **could not check** (also called **unmade**),
**leak** and **not ready**, see [the check results](verification.md#what-the-results-mean).

### Running on a Mac

- **Container VM** · The Linux virtual machine in which your containers run.
- **Runtime** · Docker in Colima or Docker Desktop, or rootless Podman.
  The **saved runtime** in `.runtime.json` identifies the engine, context or
  connection, and endpoint. Keep this file after a stop.
- **Rootless** · The engine runs as an unprivileged user. Docker may run as
  root inside its VM.
- **Managed block** · The lines in `.env` where `./start-stack.sh` records
  your VPN mode and exit countries.
- **Lifecycle lock** · Allows one start, stop or Compose change at a time.

### Networking

- **Network namespace** · Gluetun’s network interfaces, routes and firewall,
  shared with qBittorrent and the tracker sync.
- **Kill switch** · Gluetun’s firewall restricts traffic when the tunnel drops.
- **Port forwarding** · Proton opens an inbound port for peers. The default
  mode needs **NAT-PMP** enabled in your Proton WireGuard configuration.
- **Secure Core** · Proton routes traffic through an extra VPN server.
  Port forwarding is off in this mode.
- **IP echo service** · An HTTPS service that reports your public address.
  [You can use separate services](configuration.md#your-own-ip-echo-service)
  for the VPN and the Mac/VM comparisons.

[Back to gluetun-stack](../README.md)
