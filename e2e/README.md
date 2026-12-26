# End-to-End (E2E) Verification Suite

This directory provides tiered, safety-interlocked live verification runners for `gluetun-stack` across Colima, Docker Desktop, and rootless Podman, complementing the offline regression suite (`tests/`) and the CI real-host contract tests (`macos-app/Tests/GluetunStackCoreTests/CLIContractTests.swift`, `HostIntegrationTests.swift`, and `tests/test_macos_host_integration.py`).

## Safety Interlocks (Enforced Automatically)

All runners enforce the following pre-flight interlocks via `e2e/common.py`:

1. **Explicit opt-in required:**
   - `GLUETUN_ENGINE_E2E=1` for `e2e/engine_integration_e2e.py` (no VPN credentials, no internet egress).
   - `GLUETUN_LIVE_E2E=1` for `e2e/live_vpn_e2e.py` and `e2e/fault_injection_e2e.py` (plus `--allow-fault-injection`).
2. **Strict isolated state directory:**
   - Refuses the repository checkout, `~/.local/share/gluetun-stack` (production state), and `/tmp` (not bind-mounted by default in macOS VMs).
   - Creates/requires an isolated `GLUETUN_STACK_HOME` strictly under `~/.cache/gluetun-stack-e2e/`.
3. **Target daemon & port isolation:**
   - Aborts if any existing `gluetun-stack` containers exist on the target engine or if required loopback ports (`127.0.0.1:8080`, proxy/SOCKS5h ports) are already in use.
   - Aborts if the Mac’s internet traffic goes through anything but a hardware
     interface (`en*`, `bridge*`), which means that a VPN app is connected.
4. **Automatic redaction & cleanup:**
   - All reports are scrubbed through `gluetun_stack.diagnose_redact.redact_diagnostic_text` and formatted ready for `docs/live-test-results.md`.
   - `atexit` and `SIGINT`/`SIGTERM` handlers always run `./stop-stack.sh --timeout 0` and clean up temporary containers/networks.
5. **Safe netfilter faults:**
   - `fault_injection_e2e.py` uses **only** marked `raw`-table rules (`iptables -t raw ... -m comment --comment gluetun-e2e-fault-guard`), never `filter`-table comments and never table flushes, paired with both an in-container auto-cleanup watchdog and a host `finally:` exact-rule delete.
   - The self-test drill is the one exception. It opens the `filter` table for UDP to `198.51.100.77`, an address reserved for documentation that no host has, to prove that `gluetun-stack self-test` notices a hole and stops the stack.

## Commands

### Quick Start (`just`)

Disconnect any active Mac VPN app first, ensure your container VM is running (for example `colima start`), and run all three tiers in one command:

```sh
just e2e
# Optional: pick another runtime or pass an explicit Proton .conf / key file:
just e2e colima /path/to/isolated-proton-wg.conf
just e2e podman
# Tier 1 only (real engine, no VPN credentials or internet egress needed):
just e2e-engine
```

### 1. Real-Engine, No-VPN Integration Suite (~2–3 min)

Tests real Compose overlay rendering + mount validation, real `vpn-proxy` (UID `65534`, `CapEff == 0`, HTTP/SOCKS5h auth & SSRF, zero-URL telemetry, dual-homed `leak_risk` audit), real `qbittorrent-nox:latest` on an `internal: true` bridge, and `gluetun:latest` tool smoke:

```sh
GLUETUN_ENGINE_E2E=1 python3 e2e/engine_integration_e2e.py \
  --engine docker --target colima
```

### 2. Live Proton VPN Acceptance Suite

Runs the full feature matrix (`full` + PF + public + HTTP/SOCKS5h proxy + `/watch` + `WIREGUARD_MTU=1380` + `DNS_UPSTREAM_RESOLVERS=quad9,libredns` + `run` + `test-hooks` + redacted `diagnose --check` + `upgrade-images --pull-only`), `reconnect` matrix (`private`, `secure-core`, `port-forwarding-off`), `vpn-only` profile, and teardown audit:

```sh
GLUETUN_LIVE_E2E=1 python3 e2e/live_vpn_e2e.py \
  --engine docker --target colima \
  --wg-conf /path/to/isolated-proton-wg.conf
# Or reuse an existing mode-0600 wireguard_private_key secret directly:
GLUETUN_LIVE_E2E=1 python3 e2e/live_vpn_e2e.py \
  --engine docker --target colima \
  --wg-key-file "$HOME/.local/share/gluetun-stack/secrets/wireguard_private_key"
```

### 3. Controlled Fault-Injection & Multi-Runtime Matrix

Tests parked-state `exit 5` + grace recovery, real PTY shell-exit monitor survival (`SIGHUP`), DNS containment under marked `raw`-table egress block, WireGuard UDP `51820` cut & recovery, deterministic zero-leak `exit 3` tripwire, and `SIGKILL` `restart: "no"` verification across runtimes:

```sh
GLUETUN_LIVE_E2E=1 python3 e2e/fault_injection_e2e.py \
  --allow-fault-injection \
  --runtimes colima,docker-desktop,podman \
  --wg-conf /path/to/isolated-proton-wg.conf
# Or pass --wg-key-file "$HOME/.local/share/gluetun-stack/secrets/wireguard_private_key"
```

### 4. Isolated macOS App Smoke

To launch the signed `.app` against an isolated E2E home without touching production `UserDefaults`:

```sh
GLUETUN_STACK_HOME="$HOME/.cache/gluetun-stack-e2e/app-smoke" \
GLUETUN_STACK_DEFAULTS_SUITE="local.gluetun-stack.e2e" \
  open -n "/Applications/Gluetun Stack.app"
```
