# Contributing

[Project](README.md) / **Contributing** · [Run the checks](#run-the-checks) · [Write docs](#writing-documentation) · [Check a new image](#check-a-new-image)

Issues and pull requests are welcome. Please [report security problems
privately](SECURITY.md#reporting-a-vulnerability).

[`AGENTS.md`](AGENTS.md) is the authoritative contributor guide. Read
[Architecture](docs/architecture.md) before changing service relationships.

## Run the checks

Run these from the repository root. They need Python 3.11 or newer, `ruff`,
`pyright` and `shellcheck` (`brew install ruff pyright shellcheck`), but no VPN,
container VM or Proton account.

```sh
python3 -m unittest discover -s tests
PYTHONPATH=tests TEST_CONTAINER_ENGINE=docker python3 -m unittest test_checker test_lifecycle test_monitor test_compose test_runtime.ProductionHelperTests test_packaging_cli test_proxy_guard test_torrent_cli test_dns_and_socks5 test_wireguard_tuning test_completion_hooks -v
ruff check .
pyright
shellcheck -s sh ./*.sh gluetun-stack lib/*.sh qbittorrent/sync-trackers.sh packaging/*.sh
```

The second command repeats the safety tests with the fake Docker engine.
Pass all scripts to ShellCheck together so it can resolve sourced helpers.
With [`just`](https://just.systems) installed, `just check` runs every linter
and test, including the Mac app’s, and `just install-hooks` adds the fast ones
to `git commit`.

The [CI workflow](.github/workflows/ci.yml) runs the offline tests on macOS
with Python 3.11, 3.13 and latest 3.x (plus Swift unit tests) for each push to
`main` and pull request. It also runs `ruff`, `shellcheck`,
`actionlint`, `zizmor`, `hadolint` and `betterleaks` on Ubuntu.

For faster local runs across CPU cores, `python3 tests/run_tests.py` (or with
`TEST_CONTAINER_ENGINE=docker` and module names) runs the same `unittest`
suite in parallel.

### Work on the Mac app

The app is a Swift package in `macos-app/`. Building it needs Xcode, or
Apple’s command line tools.

| Command | What it does |
| --- | --- |
| `just test-swift` | Builds the app’s code and runs its tests. Warnings count as errors. |
| `just install` | Builds the app and replaces `/Applications/Gluetun Stack.app`. Stop the VPN and quit the app first. |
| `just docs-images` | Draws the [screenshots](docs/artwork.md#screenshots) again from sample data. |
| `just lint-swift-deadcode` | Looks for unused Swift code. Needs `brew install periphery`. |
| `just clean` | Deletes build output and Python caches, and keeps your settings and state. |

### Check a configured installation

This separate [preflight](docs/verification.md#dry-run-what-it-checks)
needs a configured checkout and a running container VM. It can write
local files. Use `CHECK_ONLY=1` exactly to avoid starting containers.
Include the [runtime flags](docs/getting-started.md#do-a-dry-run) for
a first run.

```sh
CHECK_ONLY=1 ./start-stack.sh
```

## How the tests are organized

The suite runs the real scripts against fake `podman`, `docker`,
`docker-compose`, `curl`, `wget`, `timeout`, `date` and `route` commands, each
test in its own temporary project. Monitor and lifecycle tests also use real
processes. [Shared fakes](tests/support.py) keep setups consistent. Put a new
test in its subject’s file and explain which behavior it protects.

| File in `tests/` | Covers |
| --- | --- |
| `test_checker.py` | `check-connection.sh`: leak verdicts and shutdown, address comparisons, IPv6 routes, socket binding, not-ready states including parked, port forwarding, live qBittorrent settings, bounded HTTPS probes. |
| `test_monitor.py` | `monitor-stack.sh`: triggers, re-checks, verdicts, teardown, degraded grace, unreadable engines, locks, signals, private state, log bounds, alerts. |
| `test_lifecycle.py` | `start-stack.sh` and `stop-stack.sh`: dry run, rollback, monitor handoff, `.env` recording, country checks, teardown. |
| `test_compose.py` | `compose.yaml` and overlays: capabilities, hook retries, closed control server, DNS and search-domain pinning, `post-rules.txt`, `:latest` image tags, default countries, `restart: "no"` on both runtimes, the Compose wrapper. |
| `test_runtime.py` | Saved-runtime routing and switching, Docker provider selection, Podman pinning and socket forwarding, label-based and explicit-target teardown. |
| `test_runtime_helpers.py` | `.runtime.json` safety, endpoint and machine metadata, Compose versions, lifecycle guard ownership. |
| `test_helpers.py` | `lib/`: mode table, country grammar, dotenv reader, managed `.env` block, qBittorrent settings, namespace parsers. |
| `test_geoip.py` | MMDB reader, decoding budgets, bounded DB-IP download. |
| `test_trackers.py` | `sync-trackers.sh`: which tracker addresses are accepted, download limits, writing the list. |
| `test_proxy_guard.py` | `proxy-guard.py`: sign-in, blocked destinations, connection limits, HTTP and SOCKS5h. |
| `test_dns_and_socks5.py` | DNS presets and blocking, the SOCKS5h overlay, the audit of attached containers. |
| `test_wireguard_tuning.py` | Reading a Proton `.conf` file, cities, hostnames and packet size. |
| `test_torrent_cli.py` | `gluetun-stack torrent` and its loopback client. |
| `test_completion_hooks.py` | Commands and webhooks that run when a download finishes. |
| `test_observe.py` | The monitor’s single reading, its signature, and when startup’s check counts. |
| `test_self_test.py` | `gluetun-stack self-test`: what counts as an escape, and what as no answer. |
| `test_safety_alerts.py` | Leak and shutdown alerts to a webhook, and what they reveal. |
| `test_images.py` | `images` and `prune-images`: tested versions, and which images are never removed. |
| `test_journal.py` | The local history: what is recorded, tamper evidence, retention. |
| `test_packaging_cli.py` | The release archive, separate code and state folders, the unified CLI. |
| `test_e2e_harness.py` | The interlocks that keep live tests away from your own stack. |
| `test_macos_host_integration.py` | File and process behavior on a real Mac. Skipped elsewhere. |
| `test_dead_code.py` | Unused helpers, drift between `justfile` and CI, broken documentation links. |
| [`test_documentation.py`](tests/test_documentation.py) | The key import from the setup guide, the emergency stop, the app guide and its images. |

The app’s tests are in `macos-app/Tests/`. The tests that need a real
container VM are in `e2e/` and never run by themselves. See
[Live runs](#live-runs).

The fast fixtures can emulate engine and Compose verification. CI also runs
`ProductionHelperTests` on both runtimes with those shortcuts disabled. These
tests exercise the production subprocesses against fake external commands,
including a full startup, endpoint changes during shutdown and timeouts.
When updating Gluetun, compare the image environment on both Mac CPU
architectures with `GLUETUN_IMAGE_DEFAULTS` in `tests/support.py`. The fixture
applies service overrides from `compose.yaml` before the checker reads it.

Run only the Docker integration cases locally with
`TEST_CONTAINER_ENGINE=docker python3 tests/run_tests.py test_runtime.ProductionHelperTests`.

Use `TEST_CONTAINER_ENGINE=docker` to run tests with the fake Docker engine
and a saved `colima` context. Keep `MONITOR_MAX_TICKS` in tests only. It
ends the monitor after a fixed number of polls, leaving a real stack unwatched.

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

Give each procedure one home. Keep the [README](README.md) short and
link to the [task index](docs/README.md) or directly to the relevant step.
Use repository-relative links so the docs work in a checkout.

| Change | Update |
| --- | --- |
| First installation or sign-in | [Getting started](docs/getting-started.md) |
| Options, defaults or exit codes | [Commands](docs/commands.md) and [Configuration](docs/configuration.md) |
| The Mac app’s wording, layout or screenshots | [Use the Mac app](docs/app.md) and [Screenshots](docs/artwork.md#screenshots) |
| An operator task or failure | [Maintenance](docs/maintenance.md) or [Troubleshooting](docs/troubleshooting.md) |
| Safety guarantees, checks or limits | [Verification](docs/verification.md) and [Architecture](docs/architecture.md) |
| Application scope or key guidance for assistants | [`llms.txt`](llms.txt) |
| A real runtime test | [Live test results](docs/live-test-results.md). Mirror only the summary month in [Project status](README.md#project-status). |

Write to “you” and lead with the outcome. Use short sentences, sentence-case
headings and [glossary terms](docs/README.md#glossary). State side effects
before a command and describe what success looks like afterwards.

- Use language-tagged fences, one command per line and shell variables
  for values users supply. Mark omissions in example output with `…`.
- Use example addresses from `192.0.2.0/24`, `198.51.100.0/24` or
  `203.0.113.0/24`. Keep real logs, secrets and personal paths private.
- Check links and preserve incoming anchors when renaming sections.
  Preview wide tables and diagrams on small screens in light and dark mode.
- Test edited snippets with disposable data. Run
  `PYTHONPATH=tests python3 -m unittest test_documentation` after changing
  the key import. Keep the first block in [Run the checks](#run-the-checks)
  consistent with [`AGENTS.md`](AGENTS.md).

<a id="bump-a-pinned-image"></a>

## Check a new image

The stack follows the `latest` tag of both images, `qmcgaw/gluetun` and
`qbittorrentofficial/qbittorrent-nox`. The tracker sync uses the same Gluetun
image, and the proxy uses `python:3-alpine`. Nothing in the repository changes
when a new image is released, so check each one on a real stack.

1. Read the [Gluetun](https://github.com/qdm12/gluetun/releases) or
   [qBittorrent](https://www.qbittorrent.org/news) release notes.
2. Download the images and restart on them. If the new images don’t pass the
   live check, this goes back to the previous ones.

   ```sh
   ./gluetun-stack upgrade-images
   ```

3. Confirm the image behavior below, then run the offline checks.

Dependabot updates the GitHub Actions, which are pinned by commit.

### Confirm the image behavior

1. Gluetun’s `CapEff` and `CapBnd` should both read `0000000000001403`.
   The [four capabilities](docs/architecture.md#linux-capabilities) are
   `CHOWN`, `DAC_OVERRIDE`, `NET_BIND_SERVICE` and `NET_ADMIN`.

   ```sh
   ./stack-compose.sh exec gluetun cat /proc/1/status
   ```

2. Run the [control API spot check](docs/verification.md#manual-spot-checks).
   Look for `401` in the response headers. The [deny-all role](gluetun/control-server-auth.toml)
   depends on how the image handles an empty route list.

3. `./check-connection.sh` exits `0`, which with the default IP echo service
   also shows that DNS works inside the tunnel.
4. In forwarding mode, confirm that Gluetun rewrites the forwarded-port
   file across at least two port updates, such as a VPN reconnect.

   ```sh
   ./stack-compose.sh exec gluetun cat /tmp/gluetun/forwarded_port
   ```

For a Gluetun bump, re-read at the new tag the
[public-IP](https://github.com/qdm12/gluetun/blob/v3.41.3/internal/publicip/fs.go)
and
[forwarded-port](https://github.com/qdm12/gluetun/blob/v3.41.3/internal/portforward/service/fs.go)
writers, which need `CHOWN` and `DAC_OVERRIDE`, and the
[health checker](https://github.com/qdm12/gluetun/blob/v3.41.3/internal/healthcheck/checker.go),
whose DNS fallback lets `NET_RAW` stay dropped. Also confirm that Gluetun still
places `-A OUTPUT -o lo -j ACCEPT` at rule 1 and loads and deletes
[`gluetun/post-rules.txt`](gluetun/post-rules.txt) (`/iptables/post-rules.txt`)
cleanly across reconnects.

Both `start-stack.sh` and `check-connection.sh` depend on
`/tmp/gluetun/forwarded_port`. Check its availability before upgrading
Gluetun. If an upgrade removes it, adapt both scripts while preserving
the closed control server.

## Live runs

Only a live run on a real container VM, with your Proton key, shows file
sharing, privileges, loopback translation and containment. Follow
[How a live run is performed](docs/live-test-results.md#how-a-live-run-is-performed),
then record the result on [Live test results](docs/live-test-results.md).

## Pull requests

Describe the change, related issues, validation and operational impact.

- Add a regression test for security fixes and for verification, teardown or
  monitor changes.
- Update the docs in the same pull request.
- If the change affects a running stack, say whether you ran
  `./start-stack.sh`, `./check-connection.sh` and `./stop-stack.sh` on each
  live runtime. Include redacted observations and identify any unrun checks.
- Start commit subjects with `feat:`, `fix:`, `docs:` or `chore:`.
