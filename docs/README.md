# Documentation

Reference for the Gluetun + qBittorrent stack. Start at
[Getting started](./getting-started.md) on a fresh machine; everything else is
lookup material.

| Page | Answers |
| --- | --- |
| [Getting started](./getting-started.md) | How do I set this up from nothing and get a first verified start? |
| [Commands](./commands.md) | What can I run, with which flags, and what does each exit code mean? |
| [Verification](./verification.md) | How do I confirm it is working as intended? |
| [Configuration](./configuration.md) | What knobs can I turn, and where does each one live? |
| [VPN modes](./vpn-modes.md) | Port forwarding, Secure Core, and how exit countries are chosen. |
| [Architecture](./architecture.md) | How is it put together, and why is it safe? |
| [Maintenance](./maintenance.md) | Upgrades, GeoIP refresh, DNS, reboots, backups. |
| [Troubleshooting](./troubleshooting.md) | Something is wrong — what do I run? |
| [Country privacy ranking](./proton-country-privacy-ranking.md) | Which exit countries are in the default list, and why? |

## Where do I look for…

| I want to… | Go to |
| --- | --- |
| Change exit countries | [VPN modes → Country selection](./vpn-modes.md#country-selection) |
| Switch to Secure Core | [VPN modes → The three modes](./vpn-modes.md#the-three-modes) |
| Decode any exit code | [Commands](./commands.md) — every table lives there |
| Understand why an exit code means what it does | [Verification → Exit codes](./verification.md#exit-codes) |
| Tune a timeout | [Configuration → Script knobs](./configuration.md#2-script-knobs-passed-on-the-command-line) |
| Change the tracker list or sync interval | [Configuration → `sync-trackers.sh`](./configuration.md#sync-trackerssh) |
| Upgrade an image | [Maintenance → Updates](./maintenance.md#updates) |
| Run the tests | [Verification → Offline test suite](./verification.md#2-offline-test-suite) |
| Check without starting containers | [Verification → Static preflight](./verification.md#1-static-preflight-no-containers) |
| Understand the startup rollback | [Architecture → Transactional startup](./architecture.md#transactional-startup) |
| Diagnose a missing monitor or an unverified handoff | [Troubleshooting → Verification](./troubleshooting.md#verification) |
| Restore monitoring after a reboot | [Maintenance → Restart and reboot behavior](./maintenance.md#restart-and-reboot-behavior) |
| Start the monitor at login | [Maintenance → Monitor at login](./maintenance.md#monitor-at-login) |
| Understand the leak shutdown | [Architecture → Leak shutdown](./architecture.md#leak-shutdown) |
| Understand a `NOT READY` (exit `5`) | [Verification → Exit codes](./verification.md#exit-codes) |
| Report a security problem | [SECURITY.md](../SECURITY.md) |
