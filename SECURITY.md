# Security policy

[Project](README.md) / **Security** · [How verification works](docs/verification.md) · [Known limits](docs/verification.md#what-it-cannot-do)

## Reporting a vulnerability

Please report suspected security problems privately. On the repository’s
**Security** tab, choose **Report a vulnerability**.
[GitHub’s private reporting instructions](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)
explain the process. Keep unfixed problems out of public issues.

Include your runtime, what you ran, what you expected and what happened.
A redacted error message or checker exit code can help.

> [!CAUTION]
> Never share WireGuard keys, passwords, `.env`, `.runtime.json`, a
> qBittorrent profile or raw logs. Remove IP addresses, server names,
> personal paths and torrent details from examples.

This is a personal project maintained in spare time. Reports are read
and acknowledged on a best-effort basis. There is no bounty.

## In scope

- Traffic leaving outside the tunnel, including cases where the checker
  passes or cannot complete verification during a leak.
- Startup or monitoring treating an unverified stack as verified.
- Access to qBittorrent’s API or Gluetun’s control server from outside
  the shared network beyond the documented `127.0.0.1:8080` Web UI.
- The shared proxy (`vpn-proxy`, HTTP and SOCKS5h) forwarding without valid
  credentials, reaching local or private addresses, or sending traffic
  outside the tunnel.
- `Gluetun Stack.app`: exposing a stored secret, showing an unverified stack
  as verified, or acting on a magnet link, `.torrent` file or link without
  the checks the interface promises.
- Secrets, IP addresses or torrent names appearing where the documentation
  says they don’t, such as `gluetun-stack diagnose` output, the history,
  completion webhooks or safety alerts.
- `TRACKER_MODE=private` contacting public trackers or enabling DHT, peer
  exchange or local peer discovery.
- Unsafe handling of downloaded or container-written data on the Mac,
  including the tracker list, GeoIP database, Gluetun catalog, monitor
  files and runtime state.
- Operating on a different engine or endpoint while reporting the saved
  stack as verified or stopped.

## Out of scope

- Problems in Gluetun, qBittorrent, Podman, Docker, Colima, Docker Desktop
  or Proton VPN themselves. Please report those upstream.
- The [trust placed in outside services](docs/verification.md#trust-boundaries),
  including Proton, public trackers, IP echo providers and DB-IP.
- A private tracker’s own rules, such as which client versions it accepts.
- Configurations the documentation warns against, such as adding another
  container to Gluetun’s network.

## Supported versions

The latest [release](https://github.com/NicolasSchuler/gluetun-stack/releases/latest)
and the latest commit on `main` are supported. Supported deployments use
macOS with rootless Podman or local Linux Docker in Colima or Docker
Desktop. Docker may run as root inside its VM. Remote endpoints and Linux
hosts are out of scope.

[Compare privileges](docs/verification.md#rootless-podman-and-docker) · [Live test coverage](docs/live-test-results.md) · [All docs](docs/README.md)
