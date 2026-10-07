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

Run the offline checks from the repository root; CI runs the same ones:

```sh
python3 -m unittest discover -s tests
ruff check .
shellcheck -s sh ./*.sh lib/*.sh qbittorrent/sync-trackers.sh
CHECK_ONLY=1 ./start-stack.sh   # needs a configured checkout and Podman
```

The suite fakes every container and network operation, so it needs no VPN,
Podman machine, or Proton account. Changes to verification, teardown, or the
monitor should come with a regression test.

If your change affects a running stack, say in the pull request whether you
ran `./start-stack.sh`, `./check-connection.sh`, and `./stop-stack.sh` against
a live setup, and what they printed (redact addresses). Changes to flags,
configuration, or verification behaviour should update the matching page in
`docs/`.

Commit subjects use a short prefix such as `feat:`, `fix:`, `docs:`, or
`chore:`.
