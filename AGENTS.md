# Repository Guidelines

## Project Structure & Module Organization

This repository runs Gluetun and qBittorrent over Proton WireGuard using rootless Podman on macOS. `compose.yaml` defines the services. Root-level shell scripts handle lifecycle, verification, and monitoring; Python helpers provide country selection, local GeoIP, and secure monitor-file handling. Shared shell logic lives in `vpn-mode.sh`, `env-file.sh`, `monitor-lock.sh`, and `stack-compose.sh`.

`qbittorrent/` contains tracker synchronization and configuration assets. Regression tests live in `tests/`; operational documentation lives in `docs/`. This file is the authoritative contributor guide. Read `docs/architecture.md` before changing service relationships.

## Build, Test, and Development Commands

There is no application build step. Run from the repository root:

- `python3 -m unittest discover -s tests`: run regression tests.
- `ruff check .`: lint Python helpers and tests.
- `shellcheck -s sh *.sh qbittorrent/sync-trackers.sh`: lint all shell scripts together so sourced helpers resolve.
- `CHECK_ONLY=1 ./start-stack.sh`: validate startup configuration without starting containers; may update local configuration.
- `./start-stack.sh`: start and verify the live stack.
- `./check-connection.sh`: verify a running stack; a leak verdict triggers teardown.
- `./stop-stack.sh`: stop the stack and verify teardown.

Route Compose operations through `./stack-compose.sh`, for example `./stack-compose.sh config --quiet`.

## Coding Style & Naming Conventions

Use POSIX `sh`, `set -eu`, two-space shell indentation, and quoted expansions. Python uses four-space indentation, descriptive snake_case identifiers, and only the standard library. Follow `ruff.toml` (Python 3.11 target, 88-character lines). Keep executable filenames descriptive and hyphenated. Reuse shared helpers instead of duplicating logic.

## Testing Guidelines

Use `unittest` with `test_*` methods and focused regression fixtures. Container operations and external requests are faked; tests create their own configuration and catalogs. Process lifecycle tests need local `ps` and child signalling; the HTTP timeout regression uses an ephemeral loopback listener. No numeric coverage threshold is configured. Add a regression for security fixes, run the four validation commands above, and report unavailable live checks separately.

## Commit & Pull Request Guidelines

History commonly uses `feat:`, `chore:`, and `docs:` prefixes. Write concise, descriptive subjects. Pull requests should explain behavior changes, relevant issues, validation results, and operational impact. Update affected documentation alongside flags, configuration, or verification changes.

## Security & Configuration

Preserve fail-closed verification, namespace isolation, and loopback-only published access. Keep host monitor state in `.monitor/`. Never commit `.env`, WireGuard keys, live qBittorrent configuration, or generated runtime data. Obtain explicit authorization before live lifecycle actions, pushing, or merging; preserve unrelated changes.
