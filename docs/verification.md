# How it stays safe

gluetun-stack gives qBittorrent one way out: Proton's WireGuard tunnel. It checks that this holds when the stack starts, whenever an observable local change happens, and once a day.

Read this to see why you can trust the stack, what a check result means, and where its protection ends. Looking for options and exit-code tables? See [Commands](commands.md).

## Four layers of protection

The first layer contains traffic on its own. The other three check that it holds, and stop the stack when it does not.

### Kill switch by design

qBittorrent and the tracker sync have no network of their own. They share Gluetun's [network namespace](README.md#glossary), where Gluetun runs the tunnel and a firewall, so if the tunnel is down their traffic has nowhere to go. This needs no check or [monitor](#continuous-watch), though every [live check](README.md#glossary) confirms the shared network namespace and `tun0` binding (without dropping the tunnel to test traffic blocking).

> [!CAUTION]
> Do not add other containers to Gluetun's network. Anything there can control qBittorrent without a password, including settings that run programs inside its container.

### A verified start or a rollback

`./start-stack.sh` runs the [dry-run checks](#dry-run-what-it-checks) and starts the containers; qBittorrent starts as soon as Gluetun is healthy. Then it retries the [live check](#what-the-live-check-looks-at) every 5 seconds until the startup deadline. A start only counts once the live check passes; otherwise, or at once on a leak, everything is rolled back, which stops and removes the containers.

If the rollback fails, the script tells you to run `./stop-stack.sh --timeout 0`. The monitor starts only after a passing start; see [Transactional startup](architecture.md#transactional-startup).

### Leak tripwires

Every live check asks an [IP echo service](#trust-boundaries) for your VPN exit and for the public addresses of your Mac and the [container VM](README.md#glossary). Each of these is a leak:

- **Your Mac's address.** The VPN exit equals your Mac's public address. A [VPN app on your Mac](troubleshooting.md#vpn-app-on-mac) that exits through the same address trips this too.
- **The VM's address.** The VPN exit equals the VM's own public address. This catches a VM attached directly to your network, such as Colima's bridged mode, which can bypass a VPN on your Mac.
- **IPv6.** The tunnel carries no IPv6, so reaching an IPv6-only echo service from the shared network is a leak.

On a leak, the checker prints a `LEAK:` line and stops every container at once. An address that cannot be measured gives [could not check](#what-the-results-mean) instead. For details, see [Leak shutdown](architecture.md#leak-shutdown).

### Continuous watch

The monitor, `monitor-stack.sh`, is a small background process on your Mac, not a fourth container. It is launched detached with `nohup`, though its lifetime after a launching shell exits is still an open item in [Live test results](live-test-results.md#run-colima-october-2026).

After a passing start, `./start-stack.sh` launches the monitor and waits up to 45 seconds for its first live check:

- if ready in time, it prints `PASS: stack monitor is watching (pid …, log: …)` and exits `0`;
- if still starting or if it exited while all three containers remain, it prints `WARN:` and exits `0` (the stack keeps running, unwatched if the monitor exited);
- if it exited and the stack is gone or incomplete, it prints `FAIL:` and exits `1`.

Then the monitor polls for changes every 20 seconds, using only local state, and sends no traffic between checks. It runs the live check when:

- a container restarts or recovers, or Gluetun's health changes;
- the published ports or your Mac's default route change, for example on a new Wi-Fi network or when a VPN app connects;
- a day has passed since the last passing check, plus up to 30 minutes of random delay.

It checks at most once per 60 seconds; a sooner change waits for the next slot.

For check results, see the [results table](#what-the-results-mean). Between checks, the monitor watches the container state:

- if a container stops or disappears, or Gluetun turns unhealthy, it tears down once this lasts 180 seconds, the grace window;
- if it cannot read the container state, for example while the VM restarts, it never tears down and alerts you after 4 in a row;
- if all three containers are gone, it exits quietly.

A teardown stops the containers at once, removes them with `./stop-stack.sh --timeout 0`, alerts you, and exits. If removal fails, the monitor keeps retrying, and the alert tells you to run that command yourself.

Alerts go to `.monitor/monitor.log` and a macOS notification or your `MONITOR_ALERT_COMMAND`; see [Monitor alerts](troubleshooting.md#monitor-alerts). `MONITOR_DISABLE=1` starts the stack without a monitor; see [Configuration](configuration.md#start-stacksh).

## What the results mean

Every live check ends in one of six results, and each problem line starts with its label. Only an unsafe state the check actually saw is a failed check.

| Result | What it means | By hand | Under the monitor |
| --- | --- | --- | --- |
| **Passed** (exit `0`) | Every check passed. | Nothing to do. | Becomes the baseline if nothing changed meanwhile. |
| **Failed check** (`1`, `FAIL:`) | An unsafe state, such as an extra published port. | Nothing stops. | Tears down at once. |
| **Could not check** (`2`, `UNKNOWN:`) | No verdict, such as when the echo service does not answer. | Nothing stops. | Never tears down; alerts after 4 in a row. |
| **Leak** (`3`, `LEAK:`) | A tripwire fired. | Already stopped. | Alerts and exits. |
| **Leak, stop incomplete** (`4`, `LEAK:`) | A tripwire fired, but a container could not be stopped. | Run `./stop-stack.sh --timeout 0` now. | Tears down at once. |
| **Not ready** (`5`, `NOT READY:`) | A safe in-between state, such as qBittorrent [parked](README.md#glossary) during a VPN reconnect. | Nothing stops. | Tears down if it outlasts the grace window. |

For what to do about each result, see [Look up an exit code](troubleshooting.md#look-up-an-exit-code). An interrupted check exits with a signal status; see [Commands](commands.md#check-connectionsh).

## What the live check looks at

`./check-connection.sh` reads the running stack: the containers, qBittorrent's live settings and listening socket, the routes in the shared network, and the public addresses. A passing check ends with a short report:

```console
$ ./check-connection.sh
…
VPN exit IP:       203.0.113.7
Proton server:     … (Switzerland)
Approx. location:  Zurich, Switzerland [47.37, 8.55] (DB-IP Lite)
```

The `Proton server` line appears only when Gluetun's server list contains the exit address. For why each check exists and how results combine, see [Checker design notes](architecture.md#checker-design-notes).

<details>
<summary>Every check, grouped by what a failure gives</summary>

A **failed check** if one of these does not hold:

- the saved runtime is local rootless Podman, or Linux Docker with Docker Engine 28.0.0 or newer;
- Gluetun's container DNS upstream is `1.1.1.1` with `dns_search` `.` on both Podman and Docker, and its firewall and DNS environment settings are intact;
- Gluetun's `/etc/resolv.conf` points exclusively to `127.0.0.1` without search domains, and live `iptables`/`ip6tables` enforce default `DROP` policies and non-tunnel port-`53` `DROP` rules;
- if only a wildcard IPv6 listener is visible for either DNS transport, a TCP connection and UDP lookup of `example.org.` succeed through `127.0.0.1:53` (an inconclusive probe gives Could not check);
- Gluetun's settings match a known VPN mode, and `VPN_MODE` if set;
- all three containers share one network namespace;
- the only published port is `127.0.0.1:8080`;
- Gluetun uses its loopback control address and mounted deny-all policy, and an unauthenticated `GET /v1/vpn/status` returns HTTP 401 (a `2xx` response fails the check; other responses or transport failures give Could not check);
- the Web UI answers your Mac with HTTP 403 without a password (no answer gives Could not check);
- qBittorrent's [running safety settings](configuration.md#qbittorrent-settings-the-stack-enforces) hold: encryption required, no UPnP, no autorun, anonymous mode, empty announce and interface addresses, and proxy disabled;
- qBittorrent is set to `tun0`, the tunnel interface, with a valid port, unless it is parked on `lo`;
- qBittorrent's TCP and UDP listening sockets are bound only to `tun0` addresses.

**Not ready** if a container is down, Gluetun is unhealthy, Gluetun's DNS-over-TLS loopback listener is still bootstrapping (`1.1.1.1` in `/etc/resolv.conf` or nothing listening on `127.0.0.1:53`), qBittorrent is parked on `lo`, nothing listens, `tun0` is missing, or, in port-forwarding mode, qBittorrent does not listen on Proton's forwarded port.

A **leak** if a [tripwire](#leak-tripwires) fires.

**Could not check** if checker state cannot be created or read, the VM or Web UI does not answer, the control response is inconclusive, a qBittorrent setting is missing, `IPV6_CHECK_URL` is empty when a global or NAT64 IPv6 route exists, the IPv6 probe fails, or an address cannot be measured.
Two checks never fail and only warn: a missing automatic tracker list in qBittorrent, and a Proton exit server outside your selected countries, except in Secure Core.

</details>

## What's locked down

Beyond the checks, the stack limits access and privileges:

- **Loopback-only Web UI.** `127.0.0.1:8080` is the only published port; Proton's forwarded port exists only on the VPN side.
- **Closed control server.** Gluetun's control API listens only inside the shared network and refuses every request.
- **Least privilege.** Containers keep only the Linux capabilities they need and cannot gain new privileges. qBittorrent and the tracker sync have read-only root filesystems, and the tracker sync runs unprivileged with no capabilities.
- **Pinned images.** Each image is pinned to a release tag and digest, so it changes only with a commit to this repository.
- **Key as a Compose secret.** Gluetun reads your WireGuard key from a mounted file that `inspect` does not show.

For details, see [Services and privileges](architecture.md#services-and-privileges) and [Security model](architecture.md#security-model).

## Rootless Podman and Docker

The stack supports rootless Podman and Linux Docker in Colima or Docker Desktop, with the containers inside the container VM on your Mac. Remote engines and Linux hosts are out of scope. Every command uses the runtime saved in `.runtime.json`, never your global Docker context or Podman connection; see [Runtime selection](configuration.md#runtime-selection).

- **Privilege.** Docker may run as root inside its VM. Rootless Podman maps root inside a container to an unprivileged user. A process that escaped a container would have those rights inside the VM, including access to folders you share with it.
- **After a VM restart or Mac reboot.** Both Docker and Podman set `restart: "no"` and leave the stack down until you run `./start-stack.sh`.

On both, qBittorrent starts as root only to set up its profile folder, then talks to peers as an unprivileged user. For the other differences, including SELinux, see [Runtime overlays](architecture.md#runtime-overlays).

## What it cannot do

- **It checks DNS configuration and firewall rules, not live DNS packets.** It verifies `/etc/resolv.conf`, loopback port `53`, and `iptables`/`ip6tables` `DROP` rules, rather than sending synthetic leak queries while the tunnel drops.
- **It catches changes late.** The monitor polls for changes every 20 seconds, so a brief change that reverts in between can go unseen.
- **It watches the TCP and UDP listening sockets, not each outgoing connection.**
- **It cannot prove that your traffic leaves through Proton.** It shows that the exit differs from your Mac's and the VM's addresses.
- **Private trackers are not supported.** The tracker sync adds public trackers to new torrents, and without it every check reports `NOT READY`. See [Tracker synchronization](maintenance.md#tracker-synchronization).
- **Reboots end the watch.** The monitor does not come back by itself. See [After a reboot or VM restart](maintenance.md#after-a-reboot-or-vm-restart) and [Start the monitor at login](maintenance.md#monitor-at-login).
- **The location is an estimate.** GeoIP data often places a VPN exit at its provider's registered location.

## Trust boundaries

The stack relies on several outside services. Each sees different information.

- **Proton VPN** sees your real address, as the other end of the tunnel, and where your traffic goes. In the live check, its server list feeds only the informational server lookup.
- **The configured DNS resolvers** can see the names Gluetun asks them to resolve. When an IPv6 wildcard leaves IPv4 support uncertain, the checker asks Gluetun for `example.org.` over loopback. That query can reach the same upstream resolvers.
- **The ngosang tracker list.** At start and every 24 hours, the tracker sync downloads `trackers_best.txt` from [ngosang/trackerslist](https://github.com/ngosang/trackerslist) through the tunnel as the tracker list for new torrents. HTTPS and format checks cannot vouch for it: that project decides which trackers learn your torrents and VPN exit address.
- **The IP echo service**, ipify unless you set `IP_CHECK_URL` or split the untunneled legs with `HOST_IP_CHECK_URL`, sees every leg routed to it. Setting `HOST_IP_CHECK_URL` to your own server keeps your real address off third-party logs while ipify sees only Proton's shared exit address; see [Your own IP echo service](configuration.md#your-own-ip-echo-service).
- **DB-IP.** When your DB-IP Lite copy is over a month old, `./start-stack.sh` downloads a new one from your Mac, outside the tunnel. Lookups are local, so DB-IP sees the download, not your lookups.

## Check it yourself

### Dry run: what it checks

A dry run makes the checks `./start-stack.sh` makes before creating containers, then stops. Your container VM must be running.

```sh
CHECK_ONLY=1 ./start-stack.sh
```

Done when it prints `PASS: static preflight completed without starting containers`.

> [!IMPORTANT]
> Only `0` and `1` are valid for `CHECK_ONLY`; values such as `CHECK_ONLY=true` or `CHECK_ONLY=yes` are refused.

It checks that:

- `python3`, the engine, and Docker Compose 2.20 or newer are installed;
- the runtime is local and meets the [runtime rules](#rootless-podman-and-docker);
- a runtime switch leaves no stack or monitor on the old runtime;
- `.env` exists, is not a symbolic link, and has mode 600;
- `secrets/` has mode 700, and `secrets/wireguard_private_key` is non-empty, not a symbolic link, and mode 600;
- `DOWNLOADS_PATH` points to an existing, writable directory separate from the checkout's code, secrets and runtime state. See [downloads configuration](configuration.md#the-env-file).
- `gluetun/control-server-auth.toml` is a regular, user-owned file containing the deny-all role alone.
- `qbittorrent/sync-trackers.sh` passes a shell syntax check;
- qBittorrent's configuration file has the [enforced settings](configuration.md#qbittorrent-settings-the-stack-enforces);
- `QBT_UNFORWARDED_PORT` and `STARTUP_TIMEOUT_SECONDS` are valid, and `VPN_MODE` names a known mode;
- the countries are well formed, and at least one has a server in the selected mode; until Gluetun's first start creates the server list, a `NOTE` skips this;
- Compose accepts the final configuration.

It skips:

- the live check, and anything else that needs running containers;
- whether your WireGuard key is valid and NAT-PMP is on in your Proton configuration;
- whether the container VM can see your downloads folder;
- the GeoIP refresh, the check that `127.0.0.1:8080` is free, and the monitor.

It may:

- install qBittorrent's starting configuration on a fresh install;
- reset the live qBittorrent configuration file to mode 600;
- rewrite the [managed block](configuration.md#the-managed-block) in `.env` if you change the mode or countries with `VPN_MODE=…` or `--interactive`;
- create `.monitor/` for the lifecycle lock.

It does not save `.runtime.json`, so a dry run with `--runtime` tests a runtime without switching to it.

### Manual spot checks

With the stack running, these commands show the key facts without changing anything.

```sh
# Only 127.0.0.1:8080 should be published
./stack-compose.sh ps

# Expect 403: the Web UI refuses your Mac without a password
curl -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/api/v2/app/version

# Expect 401: Gluetun's control server refuses every request
./stack-compose.sh exec gluetun wget --no-config --no-proxy --max-redirect=0 -T 4 -t 1 -qS -O /dev/null http://127.0.0.1:8000/v1/vpn/status
```

## Go deeper

- [Architecture](architecture.md): how the pieces fit and why each check exists.
- [Live test results](live-test-results.md): what has run on a real runtime.
- [How the tests are organized](../CONTRIBUTING.md#how-the-tests-are-organized): the offline suite.
- [Security policy](../SECURITY.md): report a flaw privately.
