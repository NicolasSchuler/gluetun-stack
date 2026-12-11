# Contributing

Issues and pull requests are welcome. Read this if you want to change code or
docs; report security problems privately as the
[security policy](./SECURITY.md) describes.

[AGENTS.md](./AGENTS.md) is the authoritative contributor guide, including the
safety rules every change must keep. Read [Architecture](./docs/architecture.md)
before you change how the services relate.

## Run the checks

Run these from the repository root. They need Python 3.11 or newer, `ruff` and
`shellcheck`, but no VPN, container VM or Proton account.

```sh
python3 -m unittest discover -s tests
PYTHONPATH=tests TEST_CONTAINER_ENGINE=docker python3 -m unittest test_checker test_lifecycle test_monitor test_compose -v
ruff check .
shellcheck -s sh ./*.sh lib/*.sh qbittorrent/sync-trackers.sh
```

The second command repeats the safety tests with the fake Docker engine.
Pass all scripts to ShellCheck together so it can resolve sourced helpers.
The [CI workflow](./.github/workflows/ci.yml) runs the offline tests on macOS
with Python 3.11 and 3.13 for each push to `main` and pull request. It also
runs `ruff` (version-pinned) and `shellcheck` (from Homebrew) on Python 3.13.

For faster local runs across CPU cores, `python3 tests/run_tests.py` (or with
`TEST_CONTAINER_ENGINE=docker` and module names) runs the same `unittest`
suite in parallel.

With a configured checkout and a running container VM, also do a
[dry run](./docs/verification.md#dry-run-what-it-checks): it starts no
containers but can change local files. Only `0` and `1` are valid for
`CHECK_ONLY`; other values such as `CHECK_ONLY=true` are refused.

```sh
CHECK_ONLY=1 ./start-stack.sh
```

## How the tests are organized

The suite runs the real scripts against fake `podman`, `docker`,
`docker-compose`, `curl`, `wget`, `timeout`, `date` and `route` commands, each
test in its own temporary project; monitor and lifecycle tests also use real
processes. Shared fakes live in `tests/support.py`. Put a new test in its
subject's file; each test's comment names what it pins.

| File in `tests/` | Covers |
| --- | --- |
| `test_checker.py` | `check-connection.sh`: leak verdicts and shutdown, address comparisons, IPv6 routes, socket binding, not-ready states including parked, port forwarding, live qBittorrent settings, bounded HTTPS probes. |
| `test_monitor.py` | `monitor-stack.sh`: triggers, re-checks, verdicts, teardown, degraded grace, unreadable engines, locks, signals, private state, log bounds, alerts. |
| `test_lifecycle.py` | `start-stack.sh` and `stop-stack.sh`: dry run, rollback, monitor handoff, `.env` recording, country checks, teardown. |
| `test_compose.py` | `compose.yaml` and overlays: capabilities, hook retries, closed control server, digest pins, default countries, Docker's `restart: "no"`, the Compose wrapper. |
| `test_runtime.py` | Saved-runtime routing and switching, Docker provider selection, Podman pinning and socket forwarding, label-based and explicit-target teardown. |
| `test_runtime_helpers.py` | `.runtime.json` safety, endpoint and machine metadata, Compose versions, lifecycle guard ownership. |
| `test_helpers.py` | `lib/`: mode table, country grammar, dotenv reader, managed `.env` block, qBittorrent settings, namespace parsers. |
| `test_geoip.py` | MMDB reader, decoding budgets, bounded DB-IP download. |
| `test_trackers.py` | Tracker sync validation. |

The fast fixtures can emulate engine and Compose verification. CI also runs
`ProductionHelperTests` on both runtimes with those shortcuts disabled. These
tests exercise the production subprocesses against fake external commands,
including a full startup, endpoint changes during shutdown and timeouts.
When updating Gluetun, compare the pinned image environment on both Mac CPU
architectures with `GLUETUN_IMAGE_DEFAULTS` in `tests/support.py`. The fixture
applies service overrides from `compose.yaml` before the checker reads it.

Run the additional Docker integration cases locally with
`TEST_CONTAINER_ENGINE=docker python3 tests/run_tests.py test_runtime.ProductionHelperTests`.

Test-only variables: `TEST_CONTAINER_ENGINE=docker` routes tests through the
fake Docker engine with a saved `colima` context. `MONITOR_MAX_TICKS` makes the
monitor exit `0` after that many ticks; never set it on a real stack, which
would then go unwatched.

## If the tests fail

### Tests fail on a fresh clone

The tests build their own fixtures, so you need no first start. Check that
`python3 --version` prints 3.11 or newer (the stock macOS `/usr/bin/python3`
is older; run `brew install python`), and that the tests may run `ps`, signal
child processes and bind a loopback port.

### Monitor tests fail with `Operation not permitted` for `ps`

A sandbox blocks process inspection. Re-run the tests outside it; they need
no container VM or network.

### `ImportError: Start directory is not importable: '…/tests'`

You passed `-t .`, which unittest rejects because `tests/` has no
`__init__.py`. Run without `-t`:

```sh
python3 -m unittest discover -s tests
```

## Writing documentation

- **One home per fact:** elsewhere, one sentence and a link
  ([Where do I look for…](./docs/README.md#where-do-i-look-for)).
- **Dated live-test status** only in [Live test results](./docs/live-test-results.md)
  and the README Project status line (the country privacy ranking carries its
  own scoring date).
- **Plain style:** "you", outcome first, short sentences,
  [glossary](./docs/README.md#glossary) terms, sentence-case headings.
- **Code:** tagged fences, one command per line, shell variables instead of
  `<placeholder>`, verbatim output with `…`, and example addresses only from
  192.0.2.0/24, 198.51.100.0/24 or 203.0.113.0/24.

Keep mirrors identical: the README Quick start commands in Getting started,
the Project status month with the newest live run, and the first block under
[Run the checks](#run-the-checks) with AGENTS.md.

## Bump a pinned image

Both images in `compose.yaml` are pinned to a release tag and a
multi-architecture digest, so nothing changes on its own; the YAML-anchored
Gluetun image (`&gluetun-image`) also covers `trackers-sync`. Dependabot's
weekly pull request per changed image is a notification: verify it with a
real start before you merge. It also proposes monthly updates for the
SHA-pinned GitHub Actions.

1. Read the Gluetun or qBittorrent release notes.
2. Update the tag and digest in `compose.yaml`, or check out the Dependabot
   branch.
3. Validate and pull:

   ```sh
   ./stack-compose.sh config --quiet
   ./stack-compose.sh pull
   ```

4. Start the stack, which recreates changed services, runs the live check,
   rolls back on failure and keeps the VPN mode and countries in `.env`:

   ```sh
   ./start-stack.sh
   ```

5. Run the offline checks; `tests/test_compose.py` fails if an image loses its
   digest.

Then confirm by hand:

1. Gluetun's `CapEff` and `CapBnd` both read `0000000000001403`: only the four
   capabilities `compose.yaml` adds, `CHOWN`, `DAC_OVERRIDE`,
   `NET_BIND_SERVICE` and `NET_ADMIN`.

   ```sh
   ./stack-compose.sh exec gluetun cat /proc/1/status
   ```

2. The control server answers `401` in the response headers; its deny-all
   role relies on upstream behaviour described in
   `gluetun/control-server-auth.toml`.

   ```sh
   ./stack-compose.sh exec gluetun wget --no-config --no-proxy --max-redirect=0 -T 4 -t 1 -qS -O /dev/null http://127.0.0.1:8000/v1/vpn/status
   ```

3. `./check-connection.sh` exits `0`, which with the default IP echo service
   also shows that DNS works inside the tunnel.
4. The forwarded-port file is rewritten, not only created, across at least two
   port updates such as a VPN reconnect:

   ```sh
   ./stack-compose.sh exec gluetun cat /tmp/gluetun/forwarded_port
   ```

For a Gluetun bump, re-read at the new tag the
[public-IP](https://github.com/qdm12/gluetun/blob/v3.41.3/internal/publicip/fs.go)
and
[forwarded-port](https://github.com/qdm12/gluetun/blob/v3.41.3/internal/portforward/service/fs.go)
writers, which need `CHOWN` and `DAC_OVERRIDE`, and the
[health checker](https://github.com/qdm12/gluetun/blob/v3.41.3/internal/healthcheck/checker.go),
whose DNS fallback lets `NET_RAW` stay dropped.

Gluetun plans to deprecate `/tmp/gluetun/forwarded_port` for its
authenticated control API; `start-stack.sh` and `check-connection.sh` read
that file, so Gluetun v4 needs a code change first.

## Live runs

Only a live run on a real container VM, with your Proton key, shows file
sharing, privileges, loopback translation and containment. Follow
[How a live run is performed](./docs/live-test-results.md#how-a-live-run-is-performed),
then record the result on [Live test results](./docs/live-test-results.md).

## Pull requests

Explain the behaviour change, related issues, validation and operational
impact. Also:

- Add a regression test for security fixes and for verification, teardown or
  monitor changes.
- Update the docs in the same pull request.
- If the change affects a running stack, say whether you ran
  `./start-stack.sh`, `./check-connection.sh` and `./stop-stack.sh` on each
  live runtime, with redacted output, or that you ran none: passing fakes do
  not cover VM sharing, privileges or loopback translation.
- Start commit subjects with `feat:`, `fix:`, `docs:` or `chore:`.
