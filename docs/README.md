# Documentation

Every page, grouped by task.

Read this if you are past the [project README](../README.md) and need the right page, or a term from the [Glossary](#glossary).

## Start here

- Trying it out? Follow [Getting started](getting-started.md).
- Deciding whether to trust it? Read [How it stays safe](verification.md), [Live test results](live-test-results.md) and the [security policy](../SECURITY.md).
- Contributing or auditing? Read [Contributing](../CONTRIBUTING.md), the [contributor guide](../AGENTS.md) and [Architecture](architecture.md).

## All pages

### Get started

- [Getting started](getting-started.md): from nothing to a verified, watched stack on Colima.

### Do a task

- [VPN modes and exit countries](vpn-modes.md): Secure Core, port forwarding and the country picker.
- [Maintenance](maintenance.md): updates, reboots, the monitor, backups and runtime switches.
- [Troubleshooting](troubleshooting.md): fix a failure or an unexpected stop.

### Look something up

- [Commands](commands.md): each script's options and exit codes.
- [Configuration](configuration.md): what you can change, and what the stack enforces.
- [Country privacy ranking](proton-country-privacy-ranking.md): why these are the default exit countries.

### Understand how it works

- [How it stays safe](verification.md): what protects your traffic, and what it cannot do.
- [Architecture](architecture.md): design and rationale, for contributors and reviewers.

### Project

- [Live test results](live-test-results.md): what was tested live, and what changed since.
- [Contributing](../CONTRIBUTING.md): run the checks and propose a change.
- [Security policy](../SECURITY.md): report a vulnerability.

## Where do I look for…

| I want to… | Go to |
| --- | --- |
| Use rootless Podman or Docker Desktop | [Choose a runtime](getting-started.md#choose-a-runtime) |
| Fix a non-zero exit code | [Look up an exit code](troubleshooting.md#look-up-an-exit-code) |
| Decode a script's message | [Look up a message](troubleshooting.md#look-up-a-message) |
| Know which results stop the stack | [What the results mean](verification.md#what-the-results-mean) |
| Know what a dry run checks and changes | [Dry run: what it checks](verification.md#dry-run-what-it-checks) |
| Restart after a reboot | [After a reboot or VM restart](maintenance.md#after-a-reboot-or-vm-restart) |
| Start the monitor at login | [Start the monitor at login](maintenance.md#monitor-at-login) |
| Use private trackers | Not supported; see [Tracker synchronization](maintenance.md#tracker-synchronization) |

## Glossary

- **Live check**: `./check-connection.sh`'s test of public addresses inside and outside the tunnel, IPv6 and qBittorrent.
- **Monitor**: `monitor-stack.sh`, the watcher on your Mac; re-runs the live check on changes and daily.
- **Passed**: exit 0; every check passed.
- **Failed check**: exit 1, `FAIL:`; the check saw an unsafe or broken state.
- **Could not check**: exit 2, `UNKNOWN:`; called "unmade" in monitor alerts and AGENTS.md.
- **Leak**: exit 3 or 4, `LEAK:`; the exit address matched your Mac's or VM's, or IPv6 left the namespace.
- **Leak shutdown**: the live check's emergency stop after a leak. Exit 4 means it was incomplete: run `./stop-stack.sh --timeout 0`.
- **Not ready**: exit 5, `NOT READY:`; fail-closed or mid-transition, such as while qBittorrent is parked.
- **Parked**: qBittorrent bound to `lo`, port 0, while the tunnel reconnects.
- **Startup rollback**: a failed start, or one not passing the live check in time, is removed.
- **Container VM**: the Linux VM running the containers: Colima, Docker Desktop or the Podman machine.
- **Runtime, saved runtime**: rootless Podman, or Docker in Colima or Docker Desktop; recorded in `.runtime.json`; keep that file after a stop.
- **Managed block**: the VPN mode and exit-country lines `./start-stack.sh` writes into `.env`.
- **Lifecycle lock**: lets only one start, stop or Compose change run at a time.
- **Network namespace**: Gluetun's private network stack, shared by qBittorrent and the tracker sync.
- **Kill switch**: qBittorrent has only Gluetun's network, so no tunnel means no traffic.
- **Port forwarding, NAT-PMP**: Proton opens one inbound port for qBittorrent via NAT-PMP; the default mode needs it turned on.
- **Secure Core**: Proton's multi-hop servers; port forwarding is off.
- **Rootless**: the container engine runs without root. Docker may run as root inside its VM.
- **IP echo service**: the HTTPS service that reports a request's public address; set by `IP_CHECK_URL`.
