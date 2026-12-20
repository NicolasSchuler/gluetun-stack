# Torrent CLI, Watch Folder & Third-Party Clients

[Docs](README.md) / **Clients & Automation** · [Commands](commands.md) · [Configuration](configuration.md) · [Architecture](architecture.md)

Use `gluetun-stack torrent` for scriptable fail-closed control, the opt-in
`TORRENT_WATCH_PATH` folder for drop-in `.torrent` ingestion, or any
compatible Web API client / alternative Web UI against the loopback-only
`http://127.0.0.1:8080` endpoint.

---

## CLI Torrent Controls (`gluetun-stack torrent`)

Every `gluetun-stack torrent` command refuses to connect unless:

1. `STACK_PROFILE=full` (rejected in `vpn-only`).
2. The stack is live-monitored, `state == "running"`, and `monitor.ready == true`.
3. `127.0.0.1:8080` is listening.
4. `secrets/qbt_webui_password` exists with mode `0600` (shared with `Gluetun Stack.app`).

Pass `--check` to run `./check-connection.sh` live before executing the command.
Connections are pinned directly to `http://127.0.0.1:8080` (ignoring proxy
environment variables and refusing redirects), send `Origin`/`Referer`, and
**stop after a single authentication failure** so qBittorrent's 5-attempt IP ban
is never triggered.

### Setup credentials

```sh
gluetun-stack qbt-password
```

This updates both qBittorrent's PBKDF2 hash and `secrets/qbt_webui_password`
(mode `0600`). Signing in through `Gluetun Stack.app` saves the same secret
file.

### Subcommands

```sh
# Add magnet URIs or .torrent files (with optional --paused and --subfolder)
gluetun-stack torrent add 'magnet:?xt=urn:btih:...'
gluetun-stack torrent add --paused --subfolder Linux ./ubuntu.torrent

# Pipe newline-delimited targets from stdin
pbpaste | gluetun-stack torrent add -

# List transfers (filters: active, all, completed)
gluetun-stack torrent list
gluetun-stack torrent list --filter active --json

# Pause or resume by full hash, unique prefix (>= 4 hex chars), or --all
gluetun-stack torrent pause abcd1234
gluetun-stack torrent resume --all

# Remove by explicit hash/prefix (keeps downloaded files by default)
gluetun-stack torrent remove abcd1234
gluetun-stack torrent remove --delete-files abcd1234
```

`torrent remove` always refuses `--all` to prevent accidental bulk deletion.
`--subfolder` accepts relative paths only (no leading `/`, `\`, `.`, `..`, or
control characters) and maps to `/downloads/<subfolder>`.

### `--json` output schema (`list`)

```json
{
  "schema_version": 1,
  "filter": "active",
  "count": 1,
  "transfer": {
    "dl_info_speed": 1048576,
    "up_info_speed": 65536,
    "dl_info_data": 52428800,
    "up_info_data": 4194304,
    "connection_status": "connected"
  },
  "torrents": [
    {
      "hash": "0123456789abcdef0123456789abcdef01234567",
      "name": "Example ISO",
      "state": "downloading",
      "progress": 0.42,
      "dlspeed": 1048576,
      "upspeed": 65536,
      "eta": 120,
      "save_path": "/downloads"
    }
  ]
}
```

### macOS automation recipes

- **Raycast / Alfred / shell quick-add:**
  ```sh
  pbpaste | gluetun-stack torrent add --check -
  ```
- **Shortcuts / `jq` status summary:**
  ```sh
  gluetun-stack torrent list --filter active --json | jq -r '.torrents[] | "\(.hash[0:8]) \((.progress * 100 | floor))% \(.name)"'
  ```

---

## Opt-In Watch Folder (`TORRENT_WATCH_PATH`)

When `STACK_PROFILE=full` and `TORRENT_WATCH_PATH` is set, `stack-compose.sh`
layers [`compose.watch.yaml`](../compose.watch.yaml) to mount that directory
read-write at `/watch` inside qBittorrent, and `start-stack.sh` syncs `/watch`
into `qbittorrent/config/qBittorrent/config/watched_folders.json` after
stopping any running qBittorrent instance.

### Enable or clear

```sh
# Stop the stack first, then configure:
gluetun-stack config set --watch-path /Users/you/Torrents-Watch

# Remove the watch folder mount and /watch entry:
gluetun-stack config reset TORRENT_WATCH_PATH
```

You can also configure **Watch Folder (Optional)** in `Gluetun Stack.app`
under **Settings → General**.

### Path rules

`TORRENT_WATCH_PATH` must be:
- An absolute path to an existing, writable directory shared with your VM.
- Separate from the stack code, state, and protected directories (`secrets/`,
  `.monitor/`, `qbittorrent/`, `state/`, etc.).
- **Completely separate from `DOWNLOADS_PATH`** (neither may be equal to, an
  ancestor of, or inside the other).

`TORRENT_WATCH_PATH` is ignored in `STACK_PROFILE=vpn-only` and redacted as
`<TORRENT_WATCH_PATH>` in `gluetun-stack diagnose`.

> [!WARNING]
> **qBittorrent always deletes imported `.torrent` files from `/watch`.**
> Its native `FolderScanner` ignores `Core\AutoDeleteAddedTorrentFile` and
> removes every `.torrent` file immediately after importing it.

### Keeping copies of `.torrent` files

- **Copy/staging workflow (recommended):** Drop `.torrent` files into a normal
  archive folder, then use Hazel, macOS Folder Actions, or a Shortcut to
  **copy** (not move) them into `TORRENT_WATCH_PATH`.
- **qBittorrent backup:** Enable **Options → Downloads → Store backup of
  torrent files** inside the Web UI so qBittorrent keeps copies under
  `qbittorrent/config/qBittorrent/data/BT_backup`.

---

## Third-Party Web API Clients & Browser Extensions

Any qBittorrent Web API client can connect when the stack is running in `full`
profile:

| Setting | Value |
| --- | --- |
| **URL** | `http://127.0.0.1:8080` |
| **Username** | `admin` |
| **Password** | Your `admin` password (`gluetun-stack qbt-password`) |
| **Auth** | Session cookie (`SID`) from `POST /api/v2/auth/login` |
| **CSRF headers** | Send `Origin: http://127.0.0.1:8080` and `Referer: http://127.0.0.1:8080/` |

### qBittorrent v4 vs v5 endpoint note

qBittorrent Web API **v2.11+ (qBittorrent 5.x)** renamed pause/resume endpoints:

| Action | v4 (Web API `< 2.11`) | v5 (Web API `>= 2.11`) |
| --- | --- | --- |
| Pause | `POST /api/v2/torrents/pause` | `POST /api/v2/torrents/stop` |
| Resume | `POST /api/v2/torrents/resume` | `POST /api/v2/torrents/start` |
| Add paused | form field `paused=true` | form field `stopped=true` (and `paused=true` accepted) |

Query `GET /api/v2/app/webapiVersion` once per session to pick the right form.

### Client compatibility notes

- **Browser extensions (e.g., Torrent Control):** Configure the host as
  `http://127.0.0.1:8080` with username `admin` and your password. Extensions
  that send requests from the browser origin work with `CSRFProtection=true`
  when configured to match `127.0.0.1:8080`.
- **Native remote apps & CLI tools:** Must run on your Mac (loopback only) and
  send `Origin` / `Referer` matching `http://127.0.0.1:8080`. Avoid tools that
  retry failed logins in a loop, which can trigger qBittorrent's 1-hour IP ban
  (`WebUI\MaxAuthenticationFailCount=5`, `WebUI\BanDuration=3600`).

### `QBT_SETTINGS` safety checklist

Do **not** disable these settings to make a third-party client connect. Startup
and the live checker enforce them via `QBT_SETTINGS` in
[`lib/stack_helpers.py`](../lib/stack_helpers.py) and will fail closed if any
are weakened:

- `WebUI\CSRFProtection=true`
- `WebUI\ClickjackingProtection=true`
- `WebUI\HostHeaderValidation=true`
- `WebUI\AuthSubnetWhitelistEnabled=false`
- `WebUI\ReverseProxySupportEnabled=false`
- `WebUI\UseUPnP=false`
- `AutoRun\enabled=false` and `AutoRun\OnTorrentAdded\Enabled=false`
- `Session\AnonymousModeEnabled=true`, `Session\Encryption=1`, `Session\LSDEnabled=false`

If a client requires disabling `CSRFProtection`, `HostHeaderValidation`, or
enabling `AuthSubnetWhitelistEnabled`, do not use it with this stack.

---

## Alternative Web UIs (VueTorrent)

Alternative Web UIs like **VueTorrent** are served directly by qBittorrent from
`http://127.0.0.1:8080` and work cleanly with every `QBT_SETTINGS` invariant
enabled.

### Setup

1. Stop the stack:
   ```sh
   gluetun-stack stop
   ```
2. Download and extract a VueTorrent release into your state directory's
   qBittorrent config folder so it is mounted at `/config/vuetorrent`:
   ```sh
   # Adjust path if you use a custom GLUETUN_STACK_HOME
   mkdir -p ~/.local/share/gluetun-stack/qbittorrent/config/vuetorrent
   # Extract release contents so index.html is inside .../vuetorrent/public/
   # (or .../vuetorrent/ depending on the release layout)
   ```
3. Add these two keys to `qbittorrent/config/qBittorrent/config/qBittorrent.conf`
   under `[WebUI]` (qBittorrent 5.3+, `MigrationVersion >= 11`) or
   `[Preferences]` (older profiles):
   ```ini
   # qBittorrent 5.3+ ([WebUI] section)
   [WebUI]
   AlternativeUIEnabled=true
   RootFolder=/config/vuetorrent

   # Older profiles ([Preferences] section)
   [Preferences]
   WebUI\AlternativeUIEnabled=true
   WebUI\RootFolder=/config/vuetorrent
   ```
   Keep `CSRFProtection=true`, `ClickjackingProtection=true`, and
   `HostHeaderValidation=true` untouched.
4. Start and verify the stack:
   ```sh
   gluetun-stack start
   ```
5. Open `http://127.0.0.1:8080`.

### Recovery

If a broken or wrong `RootFolder` makes the Web UI unreadable:

1. Stop the stack (`gluetun-stack stop`).
2. Set `AlternativeUIEnabled=false` (or `WebUI\AlternativeUIEnabled=false`) in
   `qbittorrent/config/qBittorrent/config/qBittorrent.conf`.
3. Run `gluetun-stack start` to restore the built-in qBittorrent Web UI.
