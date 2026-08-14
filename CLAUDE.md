# CLAUDE.md

Gluetun + qBittorrent over Proton WireGuard, on rootless Podman on macOS. The
whole point of this repository is that torrent traffic cannot leave except
through the tunnel. Treat that as the requirement every change is measured
against.

Full documentation is in [`docs/`](./docs/README.md) — read
[`docs/architecture.md`](./docs/architecture.md) before changing how the
services fit together.

## Invariants

Do not break these without the user explicitly asking:

- **Nothing else joins Gluetun's network namespace.** A fourth container would
  inherit unauthenticated access to both qBittorrent's Web API and Gluetun's
  control server, because both trust namespace loopback.
- **`WebUI\LocalHostAuth=false` stays, and `WebUI\AuthSubnetWhitelistEnabled`
  stays `false`.** The first is what lets the port-forward hook and the tracker
  synchronizer work; a subnet whitelist would extend that same unauthenticated
  access to everything the subnet covers.
- **Gluetun's control server stays on `127.0.0.1:8000`.** Its public routes
  report the exit address and can stop the VPN without credentials.
- **Verification fails closed.** A leak verdict tears the stack down; startup
  rolls back on anything short of a passing check. Never downgrade a verdict to
  a warning to make a run succeed.
- **A failed check and an unmade check are different things.** Exit `1` is a
  verdict about the stack; exit `2` means the check could not be run and says
  nothing. Do not collapse them.
- **Rootless Podman only.** A rootful connection inspects a different engine and
  would report a running stack as stopped.
- **The only published port is `127.0.0.1:8080`.** `check-connection.sh` fails
  if the published set differs at all.

## Commands

```sh
python3 -m unittest discover -s tests          # not -t . — tests/ has no __init__.py
ruff check .
shellcheck -s sh *.sh qbittorrent/sync-trackers.sh
CHECK_ONLY=1 ./start-stack.sh                  # static preflight, creates nothing
```

All four must pass before a change is done. `shellcheck` needs the whole script
set in one invocation — the sourced `vpn-mode.sh` and `stack-compose.sh` are
resolved from the argument list.

The test suite fakes `podman`, `curl`, `wget`, `timeout` and `date` on `PATH`,
so it needs no VM, network, or tunnel. Two older tests still read the
git-ignored `.env` and `state/servers/protonvpn.json`, so a fresh clone needs
`cp .env.example .env` and one `./start-stack.sh` run first; tests added since
build their own fixtures and do not.

## Conventions

- Shell is POSIX `sh`, not bash. Every script sets `set -eu` and resolves its
  own directory.
- Python is standard library only, run by the system `python3`. No runtime
  package installation, no third-party geolocation call.
- Every Compose invocation goes through `stack_compose` in `stack-compose.sh`,
  which pins the project, file and env-file and clears the `COMPOSE_*`
  variables. Never call `podman compose` directly.
- Logic more than one script needs lives in a sourced file, never in a second
  copy: `vpn-mode.sh` (mode ↔ switch triple), `env-file.sh` (reading `.env`),
  `monitor-lock.sh` (who holds the stack monitor's lock), `stack-compose.sh`.
  Add to the file, not to a caller — copies drift silently, and the drift shows
  up as two scripts disagreeing about the same fact.
- Comments explain *why*, especially where a check looks redundant — most of
  them encode a specific failure that has already happened once. Do not delete
  one without understanding what it pins.
- Tests in `tests/test_security_regressions.py` each pin one fixed regression.
  When fixing a security-relevant bug, add the test that would have caught it.

## Docs

The documentation is unusually complete and is expected to stay that way. A
change to behaviour usually touches:

`docs/verification.md` (the assertion list and test table) ·
`docs/configuration.md` (any new knob) · `docs/commands.md` (flags, exit codes)
· `docs/architecture.md` (how it fits together) · `README.md` (feature list).
