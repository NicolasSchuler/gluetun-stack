# How verification works

[Docs](README.md) / **Verification** · [Troubleshooting](troubleshooting.md) · [Architecture](architecture.md)

Gluetun’s firewall restricts where qBittorrent can send traffic. The
stack checks that protection at startup and again when the host monitor
detects changes. A passing check tells you what the checker observed
at that moment.

[Results](#what-the-results-mean) · [Monitor](#continuous-watch) · [Live checks](#what-the-live-check-looks-at) · [Limits](#what-it-cannot-do) · [Privacy](#trust-boundaries) · [Dry run](#dry-run-what-it-checks)

## What the results mean

These codes belong to `./check-connection.sh`. Use the final exit code
even if several different messages appear. [Start and stop have their
own codes](commands.md).

> [!CAUTION]
> A **manual** live check can stop containers on a leak. **Exit 4** means
> the stop failed or couldn’t be confirmed. [Stop the stack now](troubleshooting.md#emergency-stop)
> and [verify removal](troubleshooting.md#exit-3-4-leak).

| Checker result | When you run it | When the monitor runs it |
| --- | --- | --- |
| `0` · Passed | Required checks passed. | Records a baseline if the observed state stayed stable. |
| [`1` · Failed](troubleshooting.md#exit-1-fail) | Observed an unsafe condition. Leaves the stack running. | Stops the containers as soon as the check returns. |
| [`2` · Unknown](troubleshooting.md#exit-2-unknown) | Couldn’t complete a check. No verdict. | Retries and alerts after four in a row. |
| [`3` · Leak](troubleshooting.md#exit-3-4-leak) | Emergency stop confirmed. Stopped containers may remain. | Alerts and exits. |
| [`4` · Leak](troubleshooting.md#exit-3-4-leak) | Emergency stop incomplete or unconfirmed. Act now. | Stops the containers again and verifies their removal. Retries until that succeeds. |
| [`5` · Not ready](troubleshooting.md#exit-5-not-ready) | A service is unavailable or still connecting. Leaves the stack alone. | Allows 180 seconds by default, then initiates teardown if the problem persists. |

`FAIL:` means the checker observed a problem, such as an unexpected
published port. `UNKNOWN:` means it lacked evidence, for example when
an IP echo service didn’t respond. `NOT READY:` includes qBittorrent
waiting for the VPN on loopback. An interrupted check has no verdict.

## Four layers of protection

### Kill switch by design

qBittorrent and tracker sync share [Gluetun’s network](architecture.md#the-shape-of-it).
They have no separate network connection. Gluetun’s firewall restricts
traffic even between checks. One extra rule covers reconnects: a packet
that carries the tunnel’s own address may only leave through `tun0`, so
an open connection can’t continue over the normal network while the
tunnel restarts. The checker inspects the shared network, firewall rules
and qBittorrent’s actual listening sockets. It leaves the tunnel up.

> [!CAUTION]
> Keep other containers out of this network. Anything on its loopback
> interface can administer qBittorrent without a password, including
> settings that run programs inside its container.

### A verified start or a rollback

1. `./start-stack.sh` runs the [preflight](#dry-run-what-it-checks).
   Compose waits for a healthy Gluetun before starting qBittorrent.
2. Startup checks the connection and retries after five seconds if needed.
   The default settling budget of 180 seconds starts after Compose brings
   up the services. A blocking operation can run past that deadline.
3. A passing check commits the start. A leak ends retries immediately.
   If verification cannot finish, startup tries to stop and remove the
   containers. [An incomplete rollback needs attention](troubleshooting.md#the-stack-wont-start).

Startup and monitoring are separate. A problem launching the monitor can
leave a verified stack running without anyone watching it.

### Leak tripwires

The checker compares the public IPv4 address seen through Gluetun with
those of your Mac and container VM. It triggers an emergency stop if
any of the following occurs.

- **Mac match** · The VPN exit matches the Mac’s public address.
  A [VPN app on your Mac](troubleshooting.md#vpn-app-on-mac) can also
  produce this result if both paths use the same exit.
- **VM match** · The VPN exit matches the container VM’s own public
  address. A VM bridged onto your network can take a different path
  from the Mac.
- **Proxy egress match** (when `VPN_PROXY_ENABLED=1`) · An HTTPS IPv4
  request sent through `127.0.0.1:${VPN_PROXY_PORT}` exits via the Mac’s
  or container VM’s public address. (A mismatched non-host public address
  fails with exit `1` rather than a leak.)
- **IPv6 egress** · The shared network obtains an IPv6 address from the
  IPv6 echo service. This tunnel is configured for IPv4.

A missing address is inconclusive. Another successful comparison can
still establish a leak. [How the checker decides](architecture.md#leak-shutdown)

### Continuous watch

The monitor runs on your Mac. It takes over the live check that startup has
just made if nothing has changed since: no restart, no other firewall rule,
address, port, DNS server or saved setting, and the same way out of the Mac.
If anything differs, it makes its own check first. Startup waits up to
45 seconds for this.

- **`PASS: stack monitor is watching`** · The running stack is the one that
  was checked.
- **`WARN:`** · Startup can return `0` even if the monitor is still
  checking or never started. [Check readiness](maintenance.md#check-that-the-monitor-is-running).
- **`FAIL:`** · If the monitor exits and startup finds containers missing,
  startup returns `1`. [Read the latest log](troubleshooting.md#monitor-alerts).

Every 20 seconds the monitor polls local state. A restart, recovery,
changed port, tunnel, firewall rule, DNS server, saved qBittorrent
configuration or Mac route triggers a live check, and the log names what
changed. A periodic check is due after a day plus up to
30 minutes of random delay. Checks start at least 60 seconds apart.
A check usually finishes within seconds. If every network probe times
out, it can take about three minutes before the monitor sees the result.

**What happens between checks?**

- If a service stops or disappears, or Gluetun becomes unhealthy, the
  monitor allows 180 seconds to recover; while Gluetun itself is running,
  the monitor still probes its firewall and egress so a failure or leak
  tears down immediately instead of waiting out the grace window. A
  persistent problem triggers teardown. If all project containers are gone,
  the monitor exits.
- If the engine is unreadable, the monitor alerts after four consecutive
  unsuccessful polls. That alone doesn’t cause shutdown.
- Three things aren’t part of the 20-second poll, so only the next live
  check re-verifies them: which networks Gluetun and `vpn-proxy` are
  attached to, whether the proxy still reaches Gluetun, and the container
  VM’s own public address.
- Once shutdown is necessary, the monitor tries an immediate stop and
  [verified removal](commands.md#stop-stacksh). It retries failed removal
  and alerts you to intervene.

Alerts appear in `.monitor/monitor.log` and use macOS notifications or
your configured command. They can also go to [your phone or
chat](commands.md#gluetun-stack-alerts). [Monitor settings](configuration.md#monitor-stacksh)
control these defaults. `MONITOR_DISABLE=1` skips the monitor at startup.

## What the live check looks at

A successful run ends with a summary like this. The example uses a
fictional IP address.

```console
VPN exit IP:       203.0.113.7
Proton server:     … (Switzerland)
Approx. location:  Zurich, Switzerland [47.37, 8.55] (DB-IP Lite)
```

The server name appears only if the local catalog contains the exit IP.
The location is an estimate. Neither label determines whether you pass.

<details>
<summary>Runtime, containers and access checks</summary>

- The target meets the [runtime requirements](#rootless-podman-and-docker).
  In `full` profile, `gluetun`, `qbittorrent`, and `trackers-sync` share one
  network namespace; in `vpn-only` profile, no `qbittorrent` or `trackers-sync`
  container may exist. When `VPN_PROXY_ENABLED=1`, `vpn-proxy` must be running,
  healthy, and in a **different** network namespace outside Gluetun.
- Gluetun has a [supported VPN mode](vpn-modes.md#under-the-hood) (and is
  not in `port-forwarding` mode under `STACK_PROFILE=vpn-only`).
  If supplied to the checker, `VPN_MODE` must match.
- Gluetun publishes exclusively `127.0.0.1:8080` in `full` (and no host ports
  in `vpn-only`). In `full`, the qBittorrent API must answer an unauthenticated
  request from your Mac with HTTP `403`.
- Gluetun’s control server uses the configured loopback address and
  auth file path. Startup checks the deny-all file. The live check
  expects HTTP `401` for an unauthenticated `GET /v1/vpn/status`.
  A `2xx` response fails. Other responses are inconclusive.

</details>

<details>
<summary>Shared VPN proxy checks (when VPN_PROXY_ENABLED=1)</summary>

- `vpn-proxy` publishes exclusively `8888/tcp -> 127.0.0.1:${VPN_PROXY_PORT}`
  (plus `1080/tcp -> 127.0.0.1:${VPN_SOCKS5_PORT}` when `VPN_SOCKS5_ENABLED=1`).
- Both `proxy-upstream` and `gluetun-vpn-clients` are verified `Internal: true`.
  `gluetun` must be attached to `proxy-upstream` and must not be attached to
  `gluetun-vpn-clients`, `proxy-upstream` may contain only `gluetun` and
  `vpn-proxy`, and no external container on `gluetun-vpn-clients` may claim
  the reserved `gluetun-proxy-upstream` name or alias.
- `vpn-proxy` suppresses inherited search domains (`dns_search: [.]`),
  excludes both its default-route bridge and its own locally verified
  `gluetun-vpn-clients` interface (`PROXY_CLIENTS_SELF_HOST=vpn-proxy-clients-net`),
  looks up Gluetun’s address once, accepts it only if it resolves uniquely to
  one private address on `proxy-upstream`, and keeps it. While it has no
  accepted address, it answers `502` instead of forwarding anything.
- Gluetun’s environment pins `HTTPPROXY=on`, `HTTPPROXY_LISTENING_ADDRESS=:8889`,
  `HTTPPROXY_STEALTH=on`, `HTTPPROXY_LOG=off`, empty inline credentials, mounted
  secret files, `SOCKS5_ENABLED=off`, `SHADOWSOCKS=off`, and empty
  `DNS_REBINDING_PROTECTION_EXEMPT_HOSTNAMES` / `DNS_PUBLIC_NAMES_AS_LOCAL`.
- An unauthenticated request through `127.0.0.1:${VPN_PROXY_PORT}` must return
  HTTP `407`.
- Authenticated HTTP and `CONNECT` probes (credentials passed over stdin via
  `curl --config -`, never in process arguments) targeting `127.0.0.1:8080`,
  `127.0.0.1:8000`, and `gluetun:8889` must all return HTTP `403`.
- An authenticated HTTPS IPv4 echo request through the proxy must match
  Gluetun’s VPN exit IP (a match to the Mac or VM public IP triggers emergency
  shutdown stopping `vpn-proxy` first).

</details>

<details>
<summary>DNS, firewall and network checks</summary>

- The engine specifies `1.1.1.1` for DNS with `.` as its search setting.
  Gluetun’s DNS and firewall settings must match the expected values.
- After bootstrap, `/etc/resolv.conf` must use only `127.0.0.1` without
  search domains. Both TCP and UDP must serve loopback port `53`.
  If only IPv6 wildcard sockets are visible for either transport, the
  checker tries a local TCP connection and UDP lookup of `example.org.`.
- The checker reads the default `DROP` policies and the rules blocking
  non-tunnel DNS traffic in `iptables` and `ip6tables`. It also requires
  the rule that keeps tunnel-addressed packets on `tun0`.
- Outside the tunnel, the rules may allow WireGuard traffic to one VPN
  server, a single address and UDP port. A second server, a wider address
  range or another protocol fails.
- It checks IPv6 routing tables for global or NAT64 routes. If present,
  it needs a working IPv6 probe. Leaving `IPV6_CHECK_URL` empty cannot
  turn an untested route into a pass.
- It makes the [public address comparisons](#leak-tripwires).

</details>

<details>
<summary>qBittorrent settings, sockets and ports</summary>

- The [enforced preferences](configuration.md#qbittorrent-settings-the-stack-enforces)
  include required encryption, anonymous mode, no UPnP, no external
  programs, no proxy and empty announce and interface addresses.
- qBittorrent must use `tun0` with a valid port. At least one TCP or UDP
  listener must exist on that port. Every such socket must belong to a
  `tun0` address.
- In port-forwarding mode the port must match Proton’s forwarded port.
  A missing port, a missing tunnel, no listener or qBittorrent parked on
  `lo` gives `NOT READY:`.
- An empty automatic tracker list and a catalog match outside the chosen
  countries are informational. Secure Core can identify the entry hop.

</details>

[Check order and combined results](architecture.md#checker-design-notes)

## What’s locked down

The only published host ports are the local Web UI (`127.0.0.1:8080` in `full`)
and, when opted in, the authenticated HTTP/HTTPS `CONNECT` proxy guard
(`127.0.0.1:${VPN_PROXY_PORT:-8888}`) plus the optional SOCKS5h listener
(`127.0.0.1:${VPN_SOCKS5_PORT:-1080}` when `VPN_SOCKS5_ENABLED=1`). Proton’s
forwarded port exists on the VPN side. The Gluetun control API has a deny-all
policy.

Compose tracks `:latest` for all images (`gluetun`, `qbittorrent-nox`, and
`python:3-alpine` when `VPN_PROXY_ENABLED=1`), and every pull or start is
gated by live firewall, DNS, control-API, proxy-isolation, and preference
checks. Each service has a limited set of Linux capabilities and
`no-new-privileges`. qBittorrent, tracker sync, and `vpn-proxy` have read-only
root filesystems. Tracker sync runs unprivileged with no capabilities;
`vpn-proxy` drops privileges to `65534:65534` immediately after reading its
mode-600 secret files. Gluetun reads its WireGuard key (and optional internal
proxy credentials) from mounted secret files, keeping secrets out of container
environments.

[Service privileges](architecture.md#services-and-privileges) · [Security model](architecture.md#security-model)

## Rootless Podman and Docker

The stack targets local Linux VMs on macOS. Remote engines and Linux hosts
are out of scope. After the first start, commands use the
[recorded runtime](configuration.md#runtime-selection) in `.runtime.json`.

- **Rootless Podman** runs the engine as an unprivileged user in the VM.
- **Docker** in Colima or Docker Desktop may run as root in its VM.
  The stack requires Docker Engine 28 or newer for loopback publication.

Share only the folders the VM needs. On both engines, qBittorrent starts
as root to prepare its profile, then runs as an unprivileged user.
[Compare the runtime overlays](architecture.md#runtime-overlays)

## What it cannot do

- **Guarantee anonymity or prove the provider.** A passing comparison
  means the observed VPN exit differed from the Mac and VM baselines.
  It cannot identify every path a packet took.
- **Watch every packet.** The checker samples DNS settings, firewall
  rules and BitTorrent listeners. It doesn’t capture all outbound
  connections or drop the tunnel to test DNS leakage.
- **Check itself from the outside.** The firewall and DNS checks run tools
  from the Gluetun image, the same image they inspect. A malicious image
  could report a safe state. The public address comparisons also run
  requests from your Mac, which that image doesn’t control.
  [`gluetun-stack self-test`](#try-to-break-out) tries from a separate
  `python:3-alpine` image on demand, testing UDP (ports 443, 53, 80, 51820,
  6881) bypass attempts alongside the live `iptables`/`ip6tables` check (which
  covers TCP rules); it does not cover arbitrary ports, ICMP, `vpn-proxy`, or
  tunnel reconnect windows.
- **Catch every change.** A short-lived event can fall between polls.
  A live check can also be delayed by rate limiting.
- **Guarantee monitoring across sessions.** The monitor outlives the terminal
  that started it ([tested live](live-test-results.md#run-colima-december-2026-22)).
  After a logout, [check that it still runs](maintenance.md#check-that-the-monitor-is-running).
  After a reboot, [restart the VM and stack](maintenance.md#after-a-reboot-or-vm-restart).
- **Automatically whitelist new qBittorrent releases on private trackers.**
  In `TRACKER_MODE=private`, check your tracker's client allowlist after
  explicit image updates (`gluetun-stack upgrade-images`).
- **Pinpoint a server’s physical location.** GeoIP may show the address
  holder’s registered location.

## Trust boundaries

### Who sees your public address?

- **Proton VPN** sees the source address of your VPN connection and
  traffic destinations.
- **IP echo services** see the address of each request they receive.
  By default ipify receives all three IPv4 requests. Use
  [`HOST_IP_CHECK_URL`](configuration.md#your-own-ip-echo-service) to
  separate Mac and VM requests from the VPN request.
- **Public trackers** can learn which torrents you’re sharing and your
  VPN exit address. [ngosang/trackerslist](https://github.com/ngosang/trackerslist)
  chooses the default list. HTTPS and format checks don’t establish
  whether a tracker is trustworthy.

### What else leaves the Mac?

- **DNS resolvers** (`cloudflare` and `quad9` over DNS-over-TLS inside
  the tunnel) can see the names that Gluetun asks them to resolve. This
  may include `example.org.` during the local DNS check.
- **In-tunnel service traffic** leaves through the Proton VPN exit IP:
  Gluetun's built-in public-IP lookups (`ipinfo`, `ifconfig.co`,
  `ip2location`, `cloudflare`), tunnel health targets
  (`cloudflare.com:443`, `github.com:443`, `1.1.1.1`, `8.8.8.8`), and
  `BLOCK_MALICIOUS` blocklist refreshes (`raw.githubusercontent.com`),
  plus qBittorrent's `ResolvePeerCountries` GeoIP database fetch and
  `trackers-sync`'s HTTPS tracker-list fetch.
- **Your completion webhook (opt-in)** is sent from the Mac outside the
  tunnel, with your real address. By default it contains the torrent’s
  name and hash. [What it sends](configuration.md#shared-vpn-proxy--stack-profile)
- **Your safety alerts (opt-in)** go to the same webhook when the stack finds a
  leak or stops itself, without IP addresses. With
  `TORRENT_COMPLETE_WEBHOOK_VIA_PROXY=1` they only go through the VPN. After a
  leak the VPN is stopped, so such an alert can't be delivered. To be told
  about leaks on your phone, leave that setting off and accept that the
  webhook's operator sees your real address.
- **DB-IP** sees database downloads from the Mac outside the tunnel.
  [Location lookups](maintenance.md#refresh-the-geoip-database) use the
  downloaded file locally. The checker sends no lookup requests to DB-IP.
- **GitHub Releases API (opt-in, desktop app only)** · `Gluetun Stack.app`
  keeps automatic update checks disabled by default. When enabled or
  triggered manually in **Settings → General → Updates**, it queries
  `api.github.com` directly from the Mac outside the VPN without
  following redirects or proxies. The CLI and `monitor-stack.sh` never
  make update requests.

## Check it yourself

### Try to break out

`gluetun-stack self-test` tries to send UDP (ports 443, 53, 80, 51820, 6881)
packets around the running VPN and runs the live firewall check (covering TCP
rules) to report whether every path stays blocked. As an explicit on-demand
exception to the normal namespace boundary, it temporarily joins an
unprivileged, read-only, capability-free `python:3-alpine` container (an
unpinned `:latest` upstream tag) to Gluetun’s network namespace for the
duration of the check; it does not probe arbitrary ports, ICMP, `vpn-proxy`, or
reconnect windows.
[What it does](commands.md#gluetun-stack-self-test)

### Look back at what happened

Every check, start, stop and alert leaves a record on your Mac.

```sh
./gluetun-stack history
```

Add `--details` to see each individual result of a check, or `--days 30`
to look further back. The records name the exit country and Proton server
but contain no IP addresses or torrent names. They stay on this Mac for
12 months. When a check fails or the stack stops, a redacted copy of the
end of Gluetun’s log is kept in `.monitor/gluetun-last.log`, because
removing the container deletes the original.

**What the history can prove.** Each record contains a fingerprint of the
record before it. `./gluetun-stack history --verify` therefore finds
entries that were edited, removed or damaged. It can’t prove anything to
another person: whoever controls this Mac could rewrite the whole file.
It also shows only when checks ran, so read it together with the gaps
between them.

**What a release can prove.** Downloads are built on GitHub, and each one
has a signed statement that names the commit and workflow it came from.
[Verify a download](packaging.md#verify-a-download)

### Dry run: what it checks

On an existing setup with a running VM, use the command below. For your
first dry run, [include the runtime flags](getting-started.md#do-a-dry-run).

```sh
CHECK_ONLY=1 ./start-stack.sh
```

Look for `PASS: static preflight completed without starting containers`.

> [!IMPORTANT]
> Use `CHECK_ONLY=1` exactly. A dry run can install the initial qBittorrent
> profile, correct its file permissions, update the managed block in `.env`
> if you change the selection, and create `.monitor/` for locking. It
> starts no containers and saves no runtime selection.

#### What it checks

- Python, the local engine, Docker Compose 2.20.2 or newer and the safety
  of any requested runtime switch.
- File types and permissions for `.env` and the WireGuard key, plus the
  nonempty key file, downloads directory and deny-all control policy.
- Tracker script syntax, qBittorrent’s saved settings, unforwarded port,
  timeout, VPN mode and country labels. With a usable server catalog,
  at least one selected country must support the mode.
- The final Compose configuration.

#### What still needs a real start

The dry run cannot validate the key with Proton, confirm NAT-PMP, verify
VM access to your downloads or test the running services. It skips GeoIP
refresh, the port 8080 availability check and monitor startup.

### Manual spot checks

With the stack running, these optional probes inspect individual settings.
They give less information than a [full live check](commands.md#check-connectionsh).

**Published ports** · Look for only `127.0.0.1:8080` on Gluetun.

```sh
./stack-compose.sh ps
```

**Web UI** · An unauthenticated request from your Mac should return `403`.

```sh
curl --disable --noproxy '*' --max-time 20 \
  -sS -o /dev/null -w '%{http_code}\n' \
  http://127.0.0.1:8080/api/v2/app/version
```

**Control API** · Look for `401` in the response headers. A nonzero
`wget` exit is expected when the server refuses access.

```sh
./stack-compose.sh exec gluetun wget \
  --no-config --no-proxy --no-hsts --max-redirect=0 \
  -T 4 -t 1 -qS -O /dev/null \
  http://127.0.0.1:8000/v1/vpn/status
```

## Go deeper

[Architecture](architecture.md) · [Live test results](live-test-results.md) · [Offline tests](../CONTRIBUTING.md#how-the-tests-are-organized) · [Report a security issue](../SECURITY.md)
