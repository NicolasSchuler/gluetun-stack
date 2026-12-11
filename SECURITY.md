# Security policy

This project exists to keep torrent traffic inside a VPN tunnel and to notice
when it is not. A flaw that lets traffic leave outside the tunnel, makes a
leak read as a passing check, or exposes the qBittorrent Web API or Gluetun's
control server beyond what the documentation describes is a security issue.

Read this if you think you found such a flaw. Looking for how the protections
work? See [How it stays safe](./docs/verification.md).

## Reporting a vulnerability

Please report privately through GitHub's
[private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)
("Report a vulnerability" on the repository's **Security** tab). Do not open a
public issue for an unfixed problem.

Include what you ran, what you expected, and what happened — for example the
output of `./check-connection.sh` with addresses redacted. Never include your
WireGuard private key, `.env`, or qBittorrent configuration.

This is a personal project maintained in spare time. Reports are read and
acknowledged on a best-effort basis; there is no bounty.

Supported deployments are macOS rootless Podman and standard local Linux Docker
in Colima or Docker Desktop. Docker may run as root inside the VM, which is a
different boundary from rootless Podman; see
[Rootless Podman and Docker](./docs/verification.md#rootless-podman-and-docker).
Remote endpoints and Linux hosts are out of scope. Which runtimes have been
tested live, and when, is recorded in [Live test results](./docs/live-test-results.md).

## In scope

- `check-connection.sh` passing, or reporting that it could not check, while
  traffic actually leaves outside the tunnel;
- the monitor or startup accepting an unverified stack as verified;
- any path to the qBittorrent Web API or Gluetun control server from outside
  the namespace other than the documented `127.0.0.1:8080` Web UI;
- unsafe handling of downloaded or container-written data on the host (the
  tracker list, the GeoIP database, Gluetun's server catalog, monitor and runtime selection state);
- targeting a different engine or endpoint while reporting the saved stack as
  verified or stopped.

## Out of scope

- Vulnerabilities in Gluetun, qBittorrent, Podman, Docker, Colima, Docker Desktop, or Proton VPN themselves —
  report those upstream;
- the trust placed in Proton VPN, the public tracker list, the IP echo service
  and the DB-IP database, described in
  [Trust boundaries](./docs/verification.md#trust-boundaries);
- private trackers, which are not supported: the required tracker sync adds
  public trackers to new torrents (see
  [Tracker synchronization](./docs/maintenance.md#tracker-synchronization));
- configurations the documentation warns against, such as adding containers
  to Gluetun's namespace.

## Supported versions

Only the latest commit on `main` is supported.
