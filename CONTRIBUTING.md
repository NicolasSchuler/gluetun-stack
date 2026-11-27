# Contributing

Thanks for taking an interest. Issues and pull requests are welcome; for
security problems, follow [SECURITY.md](./SECURITY.md) instead of opening a
public issue.

[AGENTS.md](./AGENTS.md) is the authoritative contributor guide — layout,
coding style, testing rules, and the safety invariants every change has to
preserve. It is written for human and AI contributors alike. Read
[docs/architecture.md](./docs/architecture.md) before changing how the
services relate to each other.

## Before opening a pull request

Run the offline checks from the repository root; CI runs the tests and linters below. Check-only preflight is an additional local check:

```sh
python3 -m unittest discover -s tests
PYTHONPATH=tests TEST_CONTAINER_ENGINE=docker python3 -m unittest test_checker test_lifecycle test_monitor test_compose -v
ruff check .
shellcheck -s sh ./*.sh lib/*.sh qbittorrent/sync-trackers.sh
CHECK_ONLY=1 ./start-stack.sh   # needs a configured checkout and reachable selected runtime
```

The Docker matrix command runs the same security/lifecycle regressions with
fake Docker routing. The suite fakes every container and network operation, so it needs no VPN,
container VM, or Proton account. Check-only preflight is separate from the
offline checks: it needs the selected engine and may update local configuration,
but never saves the runtime selection. Changes to verification, teardown, or the
monitor should come with a regression test.

If your change affects a running stack, say in the pull request whether you
ran `./start-stack.sh`, `./check-connection.sh`, and `./stop-stack.sh` against
each live runtime you exercised, and what they printed (redact addresses).
Full live acceptance remains incomplete: Colima was exercised on 2026-10-11,
while later fixes plus rootless Podman and Docker Desktop remain unverified live
(see [README.md](./README.md) and [docs/verification.md](./docs/verification.md)).
Passing fakes does not validate VM sharing, privileges, or
loopback translation. Changes to flags, configuration, or verification behaviour
should update the matching page in `docs/`.

Commit subjects use a short prefix such as `feat:`, `fix:`, `docs:`, or
`chore:`.
