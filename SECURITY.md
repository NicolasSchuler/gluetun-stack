# Security policy

This project exists to keep torrent traffic inside a VPN tunnel and to notice
when it is not. A flaw that lets traffic leave outside the tunnel, makes a
leak read as a passing check, or exposes the qBittorrent Web API or Gluetun's
control server beyond what the documentation describes is a security issue.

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
different boundary from rootless Podman. Remote endpoints and Linux hosts are
out of scope. Full live acceptance remains incomplete; see the
[Colima test results and remaining checks](./docs/verification.md).

## In scope

- `check-connection.sh` passing, or reporting an unmade check, while traffic
  actually leaves outside the tunnel;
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
- the trust placed in Proton VPN and in the upstream tracker list, which is
  documented in [docs/architecture.md](./docs/architecture.md#security-model)
  and [docs/maintenance.md](./docs/maintenance.md#tracker-synchronization);
- configurations the documentation warns against, such as adding containers
  to Gluetun's namespace.

## Supported versions

Only the latest commit on `main` is supported.
