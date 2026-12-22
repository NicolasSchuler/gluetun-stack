# Torrent CLI, Watch Folder & Third-Party Clients

[Docs](README.md) / **Clients & Automation** · [Commands](commands.md) · [Configuration](configuration.md) · [Architecture](architecture.md)

Use `gluetun-stack torrent` for scriptable fail-closed control, the opt-in
`TORRENT_WATCH_PATH` folder for drop-in `.torrent` ingestion, or any
compatible Web API client / alternative Web UI against the loopback-only
`http://127.0.0.1:8080` endpoint.

The examples use `gluetun-stack`, the program that Homebrew installs. In a
downloaded or cloned project folder, type `./gluetun-stack` instead. If you only
have the Mac app, run
`"/Applications/Gluetun Stack.app/Contents/Resources/stack/gluetun-stack"`.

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

# List transfers (filters: active, all, completed, issues)
gluetun-stack torrent list
gluetun-stack torrent list --filter active --json
gluetun-stack torrent list --filter issues

# Group torrents with a category and tags. Labels never move files
gluetun-stack torrent add --category films --tag 4k ./film.torrent
gluetun-stack torrent label --category films --untag 4k abcd1234
gluetun-stack torrent list --category films

# Pause, resume, reannounce, or recheck by full hash, unique prefix (>= 4 hex chars), or --all
gluetun-stack torrent pause abcd1234
gluetun-stack torrent resume --all
gluetun-stack torrent reannounce --all
gluetun-stack torrent recheck abcd1234

# Global bandwidth caps, Turtle Mode (Alternative Speed Limits), and speed scheduler
gluetun-stack torrent throttle status
gluetun-stack torrent throttle on       # idempotent (on|off|toggle|status)
gluetun-stack torrent limit --down 5000 --up 500        # normal caps (KiB/s; 0 = unlimited)
gluetun-stack torrent limit --alt --down 1000 --up 200  # Turtle Mode caps
gluetun-stack torrent limit --hash abcd1234 --down 2000 # per-torrent cap
gluetun-stack torrent schedule on --from 09:00 --to 18:00 --days weekdays

# Seeding governance (per-torrent overrides and global defaults)
gluetun-stack torrent share-limits abcd1234 --ratio 2.0 --time 4320 --action stop --mode match-all
gluetun-stack torrent seeding-defaults --ratio 2.0 --time 10080 --inactive-time off --action stop --mode match-any

# Export a torrent's .torrent metadata file safely (mode 0600, symlink-safe)
gluetun-stack torrent export abcd1234 --output ./backup.torrent

# Remove by explicit hash/prefix (keeps downloaded files by default)
gluetun-stack torrent remove abcd1234
gluetun-stack torrent remove --delete-files abcd1234
```

Safety guardrails enforced across every subcommand:
- `torrent remove` always refuses `--all` to prevent accidental bulk deletion.
- `--subfolder` accepts relative paths only (no leading `/`, `\`, `.`, `..`, or
  control characters) and maps to `/downloads/<subfolder>`.
- Global bandwidth, scheduler, and seeding-default mutations go strictly through
  qBittorrent's live Web API (`app/setPreferences`) with an allowlisted minimal
  patch — never overwriting `qBittorrent.conf` offline or weakening `QBT_SETTINGS`.
- `--action remove-with-content` (deleting downloaded files automatically once
  share limits are reached) is refused on both `share-limits` and
  `seeding-defaults` unless `--confirm-delete` is explicitly passed.
- `torrent export` refuses symlinks and existing files (unless `--force`), writes
  atomically with mode `0600`, caps payloads at 20 MiB, and emits a privacy
  warning when an exported torrent has `info.private=1` (may contain personal
  tracker passkeys).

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

### Add a torrent from your phone

The stack only listens on your Mac, and there is no remote access. Use what
your iPhone and Mac already share instead:

- **Copy and paste:** Copy a magnet link on the iPhone, then press **⌘V** in the
  app’s window on the Mac. This uses Apple’s
  [Universal Clipboard](https://support.apple.com/102430). Both devices need the
  same Apple Account and have to be near each other.
- **AirDrop:** Send the `.torrent` file to your Mac and open it from the
  Downloads folder. It opens in Gluetun Stack if you made it the
  [default torrent app](app.md).
- **From anywhere:** Save `.torrent` files to an iCloud Drive folder. In the
  Mac’s **Shortcuts** app (macOS 26 or newer), add a **Folder** automation for
  that folder that runs **Add Magnet or Torrent** with the new file. Don’t use
  the iCloud folder itself as the watch folder below: qBittorrent deletes what it
  imports, and iCloud files may not be on the Mac yet.

While the VPN is off, the app keeps new torrents waiting until the connection
is verified.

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

You can also set the **Watch Folder** in `Gluetun Stack.app` under
**Settings → Transfers → Folders**.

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

### Sonarr, Radarr and Prowlarr

Install them as Mac apps. The Web UI listens on `127.0.0.1` only, so apps in
other containers or on other computers can’t reach it. The steps below follow
the apps’ own settings pages. They have not been tested with this stack.

1. In Sonarr or Radarr, open **Settings → Download Clients**, add
   **qBittorrent** and enter:

   | Field | Value |
   | --- | --- |
   | Host | `127.0.0.1` |
   | Port | `8080` |
   | Username | `admin` |
   | Password | Your `admin` password |
   | Category | `tv-sonarr` or `radarr`, one per app |

2. On the same page, add a **Remote Path Mapping**, because qBittorrent
   calls your downloads folder `/downloads`:

   | Field | Value |
   | --- | --- |
   | Host | `127.0.0.1` |
   | Remote Path | `/downloads/` |
   | Local Path | The folder that `gluetun-stack config get` shows as `DOWNLOADS_PATH` |

3. These apps search from your Mac, outside the VPN. To send indexer searches
   through the VPN, turn on the proxy with `gluetun-stack config set --proxy on`,
   start the stack, and copy the address and credentials that
   `gluetun-stack proxy url` prints to **Settings → Indexers → Indexer Proxies**
   in Prowlarr. A proxy there covers only the indexers that share its tag.

`gluetun-stack torrent list --category tv-sonarr` shows what one app has added.

### `QBT_SETTINGS` safety checklist

Do **not** disable these settings to make a third-party client connect. Startup
and the live checker enforce them via `QBT_SETTINGS` in
[`lib/gluetun_stack/qbt_policy.py`](../lib/gluetun_stack/qbt_policy.py) and will fail closed if any
are weakened:

- `WebUI\CSRFProtection=true`
- `WebUI\ClickjackingProtection=true`
- `WebUI\HostHeaderValidation=true`, with `WebUI\ServerDomains` naming hosts and
  never `*`. The default is `127.0.0.1;localhost`. It stops a website that points
  its own name at your Mac from talking to the Web UI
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

---

## Leak-Proof IRC & XDCC Clients (Guarded SOCKS5h)

When `VPN_PROXY_ENABLED=1` and `VPN_SOCKS5_ENABLED=1` are enabled, `vpn-proxy`
exposes an RFC 1929 username/password-authenticated **SOCKS5h** (`CONNECT`-only)
listener on `127.0.0.1:${VPN_SOCKS5_PORT:-1080}` (and `vpn-proxy:1080` on
`gluetun-vpn-clients`). All targets pass the exact same SSRF blocklist as HTTP
`CONNECT`, `BIND` and `UDP ASSOCIATE` are rejected, and DNS resolves strictly
through Gluetun's DoT server inside the WireGuard tunnel.

### Enable SOCKS5h & inspect credentials

```sh
gluetun-stack config set --proxy on --socks5 on --socks5-port 1080
gluetun-stack start
gluetun-stack proxy url --socks5
```

### Mandatory leak-prevention rules for IRC & XDCC

1. **Always use SOCKS5h (remote DNS):** Ensure your client sends domain names
   to the proxy (`ATYP=0x03`, `socks5h://`) rather than resolving IRC/bot
   hostnames locally on macOS.
2. **Require TLS (`6697`) and certificate verification:** Never send IRC
   credentials or NickServ passwords in plaintext.
3. **Proxy both IRC control and Active DCC sockets; disable Passive/Reverse DCC:**
   Passive DCC asks your client to open an inbound listening port and advertise
   your Mac's LAN IP (`CTCP DCC SEND`). Disable passive/reverse DCC so every
   XDCC transfer uses outbound Active DCC connections through SOCKS5h.
4. **Keep IRC `PING` keepalives under 300s:** `vpn-proxy` enforces a 300-second
   idle relay timeout (`RELAY_IDLE_TIMEOUT_SECONDS=300`). Set your client's
   server ping / lag-check interval to **60–120 seconds** so idle channels do
   not disconnect.

### Client recipes

- **WeeChat** (run inside `gluetun-stack run --socks5 -- weechat` or configure directly):
  ```text
  /proxy add gluetun socks5 127.0.0.1 1080
  /set proxy.gluetun.username "<PROXY_USER>"
  /set proxy.gluetun.password "<PROXY_PASS>"
  /set irc.server_default.proxy "gluetun"
  /set irc.server_default.ssl on
  /set irc.server_default.ssl_verify on
  /set irc.network.lag_check 60
  /set xfer.network.own_ip ""
  ```
- **Irssi:** Use `socks5` proxy settings (`set use_proxy ON`, `set proxy_address 127.0.0.1`, `set proxy_port 1080`, `set proxy_string` / `torsocks`-free native SOCKS5h auth) with `-tls -tls_verify` on port `6697`, and keep `dcc_autoget_max_size` / passive DCC disabled.
- **Halloy (`config.toml`):**
  ```toml
  [proxy.socks5]
  host = "127.0.0.1"
  port = 1080
  username = "<PROXY_USER>"
  password = "<PROXY_PASS>"
  ```
  Enable `use_tls = true` and `ping_time = 60` on every server entry.
- **Textual (macOS):** Under **Server Properties → Proxy Server**, choose
  **SOCKS5**, host `127.0.0.1`, port `1080`, enter your `proxy_client_user` /
  `proxy_client_password`, enable **Connect using SSL/TLS** on port `6697`, and
  disable Passive DCC in **Preferences → Transfers**.
- **`xdcc-dl` / CLI tools:** Launch fail-closed via:
  ```sh
  gluetun-stack run --socks5 --check -- xdcc-dl ...
  ```
- **SSH over SOCKS5h:** macOS `nc -X 5` does not support RFC 1929 username/password
  auth; use `ncat` (from `nmap`) instead:
  ```sh
  ssh -o "ProxyCommand=ncat --proxy 127.0.0.1:1080 --proxy-type socks5 --proxy-auth <USER>:<PASS> %h %p" user@host
  ```

### Auditing external containers on `gluetun-vpn-clients`

If you run external IRC/XDCC or indexer containers on `gluetun-vpn-clients`,
verify that none of them accidentally attach to a second non-internal bridge
network (which would provide a direct internet leak path) or share Gluetun's
network namespace:

```sh
gluetun-stack proxy clients
gluetun-stack proxy clients --json
```

Exits `0` when all attached containers are isolated on internal-only networks
and `1` if any leak risk or critical isolation violation is detected.
