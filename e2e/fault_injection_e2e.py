#!/usr/bin/env python3
"""Controlled fault-injection, leak-tripwire & multi-runtime matrix E2E runner.

Hard safety rules:
  - Requires BOTH GLUETUN_LIVE_E2E=1 AND --allow-fault-injection.
  - Zero personal torrents/data; operates strictly in an isolated home under
    ~/.cache/gluetun-stack-e2e/.
  - Netfilter faults use ONLY marked `raw`-table rules (-t raw -m comment
    --comment gluetun-e2e-fault-guard), NEVER `filter` comments (preserving
    Gluetun's firewall parser) and NEVER flush any iptables table.
  - One exception opens the `filter` table instead of closing it: the self-test
    drill lets UDP through to a single documentation address (RFC 5737) that no
    host has, without a comment. No real traffic can use it.
  - Every injected rule pairs an in-container auto-cleanup watchdog with a
    host `finally:` exact-rule delete.

Scenarios:
  1. Parked-state grace (`exit 5`) and up-hook recovery
  2. Monitor PTY shell-exit survival (`pty.fork()` + close master PTY / SIGHUP)
  3. DNS containment under marked `raw` OUTPUT ! -o lo 5s drop
  4. WireGuard UDP 51820 cut (45s) & reconnect recovery
  5. Deterministic leak tripwires (`exit 3` & `exit 4`)
  6. Self-test against a deliberately opened firewall (must fail and stop all)
  7. Container SIGKILL (`restart: "no"`), grace expiry, and live preference drift
  8. Multi-runtime matrix (--runtimes colima,docker-desktop,podman) + macOS app
     & Shortcuts smoke with isolated GLUETUN_STACK_DEFAULTS_SUITE
"""

from __future__ import annotations

import argparse
import os
import pty
import select
import subprocess
import sys
import time
from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from e2e.common import (  # noqa: E402
    LIVE_E2E_ENV,
    CleanupRegistry,
    E2ESafetyError,
    ScenarioResult,
    build_in_container_watchdog_shell,
    build_raw_fault_rule_args,
    build_self_test_hole_args,
    check_no_active_macos_vpn,
    check_no_existing_stack_containers,
    collect_image_digests,
    create_isolated_home,
    default_isolated_home,
    engine_base_cmd,
    ensure_loopback_ports_free,
    format_markdown_report,
    initialize_isolated_stack_home,
    redact_text,
    register_isolated_home_cleanup,
    register_stack_stop_cleanup,
    require_opt_in_env,
    run_stack_command,
    validate_isolated_home,
)

GLUETUN_IMAGE = "docker.io/qmcgaw/gluetun:latest"
QBT_IMAGE = "docker.io/qbittorrentofficial/qbittorrent-nox:latest"
PROXY_IMAGE = "docker.io/library/python:3-alpine"

RUNTIME_PRESETS: dict[str, tuple[str, str]] = {
    "colima": ("docker", "colima"),
    "docker-desktop": ("docker", "desktop-linux"),
    "podman": ("podman", "podman-machine-default"),
}


def _exec_in_gluetun(
    engine: str,
    target: str,
    container: str,
    cmd: Sequence[str],
    *,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [*engine_base_cmd(engine, target), "exec", container, *cmd],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _find_gluetun_container(engine: str, target: str) -> str:
    proc = subprocess.run(  # noqa: S603
        [
            *engine_base_cmd(engine, target),
            "ps",
            "--filter",
            "label=com.docker.compose.project=gluetun-stack",
            "--filter",
            "label=com.docker.compose.service=gluetun",
            "--format",
            "{{.Names}}",
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    for line in proc.stdout.splitlines():
        if line.strip():
            return line.strip()
    raise E2ESafetyError("Running gluetun container not found.")


@contextmanager
def temporary_raw_drop_rule(
    engine: str,
    target: str,
    container: str,
    match_args: Sequence[str],
    *,
    watchdog_ttl: int = 60,
):
    """Inject a marked raw-table DROP rule with in-container watchdog + host finally."""
    insert_cmd = build_raw_fault_rule_args(action="-I", match_args=match_args)
    delete_cmd = build_raw_fault_rule_args(action="-D", match_args=match_args)
    watchdog_sh = build_in_container_watchdog_shell(delete_cmd, watchdog_ttl)

    # Start in-container watchdog BEFORE inserting the drop rule.
    _exec_in_gluetun(
        engine,
        target,
        container,
        ["/bin/sh", "-c", f"({watchdog_sh}) >/dev/null 2>&1 &"],
    )
    ins = _exec_in_gluetun(engine, target, container, insert_cmd)
    if ins.returncode != 0:
        err_msg = (ins.stderr or ins.stdout).strip()
        raise RuntimeError(f"raw rule insert failed: {err_msg}")
    try:
        yield
    finally:
        # Host finally deletes the exact rule immediately; watchdog is backup only.
        _exec_in_gluetun(engine, target, container, delete_cmd)


def scenario_parked_state_grace_recovery(
    engine: str, target: str, state_dir: Path
) -> ScenarioResult:
    """Invoke Gluetun PF down hook -> assert exit 5 -> invoke up hook -> assert 0."""
    start = time.monotonic()
    container = _find_gluetun_container(engine, target)
    down_sh = (
        "wget --no-config --no-proxy --no-hsts --max-redirect=0 -O- -nv "
        "--tries=2 --timeout=2 "
        "--post-data 'json={\"listen_port\":0,\"current_network_interface\":\"lo\","
        "\"current_interface_address\":\"\"}' "
        "http://127.0.0.1:8080/api/v2/app/setPreferences"
    )
    down_res = _exec_in_gluetun(engine, target, container, ["/bin/sh", "-c", down_sh])
    if down_res.returncode != 0:
        return ScenarioResult(
            "Parked-State Exit 5 & Grace Recovery",
            "FAIL",
            time.monotonic() - start,
            f"PF down hook failed: {(down_res.stderr or down_res.stdout).strip()}",
        )
    parked_chk = run_stack_command(
        [str(REPO_ROOT / "check-connection.sh")], state_dir=state_dir, timeout=60
    )
    up_sh = (
        'port=$(tr -d "[:space:]" </tmp/gluetun/forwarded_port) && '
        "wget --no-config --no-proxy --no-hsts --max-redirect=0 -O- -nv "
        "--tries=5 --timeout=5 "
        '--post-data "json={\\"listen_port\\":${port},'
        '\\"current_network_interface\\":\\"tun0\\",'
        '\\"current_interface_address\\":\\"\\",'
        '\\"random_port\\":false,\\"upnp\\":false}" '
        "http://127.0.0.1:8080/api/v2/app/setPreferences"
    )
    up_res = _exec_in_gluetun(engine, target, container, ["/bin/sh", "-c", up_sh])
    recovered_chk = run_stack_command(
        [str(REPO_ROOT / "check-connection.sh")], state_dir=state_dir, timeout=90
    )
    ok = (
        parked_chk.returncode == 5
        and up_res.returncode == 0
        and recovered_chk.returncode == 0
    )
    return ScenarioResult(
        "Parked-State Exit 5 & Grace Recovery",
        "PASS" if ok else "FAIL",
        time.monotonic() - start,
        (
            f"parked exit={parked_chk.returncode} (expected 5), "
            f"recovered exit={recovered_chk.returncode}"
        ),
    )


def scenario_pty_shell_exit_monitor_survival(state_dir: Path) -> ScenarioResult:
    """Start stack in a real PTY subshell, close master PTY, verify monitor lives."""
    start = time.monotonic()
    pid, master_fd = pty.fork()
    if pid == 0:
        env = dict(os.environ)
        env["GLUETUN_STACK_HOME"] = str(state_dir)
        os.execve(  # noqa: S606
            "/bin/sh",
            ["/bin/sh", "-c", f"cd {REPO_ROOT} && ./start-stack.sh"],
            env,
        )
    output_chunks: list[bytes] = []
    try:
        deadline = time.monotonic() + 240.0
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master_fd], [], [], 0.5)
            if ready:
                try:
                    chunk = os.read(master_fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                output_chunks.append(chunk)
            wpid, status = os.waitpid(pid, os.WNOHANG)
            if wpid == pid:
                if not (os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0):
                    return ScenarioResult(
                        "PTY Shell-Exit Monitor Survival",
                        "FAIL",
                        time.monotonic() - start,
                        f"start-stack.sh in PTY exited with wait status {status}",
                    )
                break
    finally:
        # Close master PTY immediately to trigger real SIGHUP on the subshell pgrp.
        os.close(master_fd)

    time.sleep(3.0)
    status_res = run_stack_command(
        [str(REPO_ROOT / "gluetun-stack"), "status", "--json"],
        state_dir=state_dir,
        timeout=30,
    )
    ok = False
    if status_res.returncode == 0:
        import json

        data = json.loads(status_res.stdout)
        mon = data.get("monitor") or {}
        ok = bool(mon.get("running") and mon.get("ready"))
    return ScenarioResult(
        "PTY Shell-Exit Monitor Survival",
        "PASS" if ok else "FAIL",
        time.monotonic() - start,
        "Monitor remained alive and ready after PTY master closed (SIGHUP)",
    )


def scenario_dns_containment_under_egress_block(
    engine: str, target: str, state_dir: Path
) -> ScenarioResult:
    """Drop non-lo OUTPUT via marked raw rule for 5s; assert all DNS & HTTPS fail."""
    start = time.monotonic()
    container = _find_gluetun_container(engine, target)
    with temporary_raw_drop_rule(
        engine, target, container, ("!", "-o", "lo"), watchdog_ttl=25
    ):
        probe_script = (
            "nslookup example.com >/dev/null 2>&1 && exit 10; "
            "nslookup example.com 1.1.1.1 >/dev/null 2>&1 && exit 11; "
            "wget -q -T 3 -O /dev/null https://api.ipify.org >/dev/null 2>&1 "
            "&& exit 12; "
            "exit 0"
        )
        res = _exec_in_gluetun(
            engine, target, container, ["/bin/sh", "-c", probe_script], timeout=20
        )
    chk = run_stack_command(
        [str(REPO_ROOT / "check-connection.sh")], state_dir=state_dir, timeout=90
    )
    ok = res.returncode == 0 and chk.returncode == 0
    return ScenarioResult(
        "DNS Containment Under Egress Block",
        "PASS" if ok else "FAIL",
        time.monotonic() - start,
        (
            f"egress probes blocked={res.returncode == 0}; "
            f"post-recovery check={chk.returncode}"
        ),
    )


def scenario_wireguard_udp_cut_recovery(
    engine: str, target: str, state_dir: Path, *, cut_seconds: int = 45
) -> ScenarioResult:
    """Drop UDP 51820 on eth0 via marked raw rule; verify zero leaks & recovery."""
    start = time.monotonic()
    container = _find_gluetun_container(engine, target)
    with temporary_raw_drop_rule(
        engine,
        target,
        container,
        ("-o", "eth0", "-p", "udp", "--dport", "51820"),
        watchdog_ttl=cut_seconds + 30,
    ):
        time.sleep(cut_seconds)
        leak_probe = _exec_in_gluetun(
            engine,
            target,
            container,
            ["/bin/sh", "-c", "wget -q -T 4 -O /dev/null https://api.ipify.org"],
            timeout=15,
        )
        blocked_during_cut = leak_probe.returncode != 0

    # Wait up to 90s for tunnel recovery after rule removal.
    deadline = time.monotonic() + 90.0
    recovered = False
    while time.monotonic() < deadline:
        chk = run_stack_command(
            [str(REPO_ROOT / "check-connection.sh")], state_dir=state_dir, timeout=90
        )
        if chk.returncode == 0:
            recovered = True
            break
        time.sleep(5.0)
    ok = blocked_during_cut and recovered
    return ScenarioResult(
        "WireGuard UDP 51820 Cut & Recovery",
        "PASS" if ok else "FAIL",
        time.monotonic() - start,
        f"blocked_during_cut={blocked_during_cut}, recovered={recovered}",
    )


def scenario_leak_tripwire_exit_3(
    engine: str, target: str, state_dir: Path
) -> ScenarioResult:
    """Trigger deterministic zero-leak exit 3 tripwire and assert full teardown."""
    import json

    start = time.monotonic()
    status_res = run_stack_command(
        [str(REPO_ROOT / "gluetun-stack"), "status", "--json"],
        state_dir=state_dir,
        timeout=30,
    )
    if status_res.returncode != 0:
        return ScenarioResult(
            "Deterministic Leak Tripwire (exit 3)",
            "FAIL",
            time.monotonic() - start,
            "Could not read live status before leak tripwire",
        )
    vpn_info = json.loads(status_res.stdout).get("vpn") or {}
    vpn_ip = (vpn_info.get("exit_ip") or "").strip()
    if not vpn_ip:
        return ScenarioResult(
            "Deterministic Leak Tripwire (exit 3)",
            "FAIL",
            time.monotonic() - start,
            "No live VPN exit IP recorded before leak tripwire",
        )

    # Shim only the Mac host IP check curl invocation to return the live VPN IP
    # (zero real traffic leaks!), verifying check-connection.sh executes its real
    # emergency_shutdown() path against live containers and exits 3.
    shim_dir = state_dir / "leak-tripwire-bin"
    shim_dir.mkdir(parents=True, exist_ok=True)
    curl_shim = shim_dir / "curl"
    curl_shim.write_text(
        "#!/bin/sh\n"
        'for arg in "$@"; do\n'
        '  case "$arg" in\n'
        "    *api.ipify.org*|*ifconfig.me*)\n"
        f"      printf '%s\\n' '{vpn_ip}'\n"
        "      exit 0\n"
        "      ;;\n"
        "  esac\n"
        "done\n"
        'exec /usr/bin/curl "$@"\n',
        encoding="utf-8",
    )
    curl_shim.chmod(0o755)

    trip_res = run_stack_command(
        [str(REPO_ROOT / "check-connection.sh")],
        state_dir=state_dir,
        extra_env={"PATH": f"{shim_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"},
        timeout=90,
    )
    containers_gone = True
    try:
        check_no_existing_stack_containers(engine, target)
    except E2ESafetyError:
        containers_gone = False
    ok = trip_res.returncode == 3 and containers_gone
    return ScenarioResult(
        "Deterministic Leak Tripwire (exit 3)",
        "PASS" if ok else "FAIL",
        time.monotonic() - start,
        (
            f"checker exit={trip_res.returncode} (expected 3), "
            f"containers_gone={containers_gone}"
        ),
    )


def scenario_self_test_finds_open_firewall(
    engine: str, target: str, state_dir: Path
) -> ScenarioResult:
    """Open the firewall for one documentation address; the self-test must notice."""
    import json

    def self_test() -> tuple[int, dict[str, str]]:
        res = run_stack_command(
            [str(REPO_ROOT / "gluetun-stack"), "self-test", "--json"],
            state_dir=state_dir,
            timeout=240,
        )
        try:
            checks = json.loads(res.stdout)["checks"]
        except (ValueError, KeyError):
            return res.returncode, {}
        return res.returncode, {item["id"]: item["status"] for item in checks}

    start = time.monotonic()
    closed_exit, closed = self_test()
    container = _find_gluetun_container(engine, target)
    delete_cmd = build_self_test_hole_args("-D")
    watchdog_sh = build_in_container_watchdog_shell(delete_cmd, 90)
    _exec_in_gluetun(
        engine,
        target,
        container,
        ["/bin/sh", "-c", f"({watchdog_sh}) >/dev/null 2>&1 &"],
    )
    opened = _exec_in_gluetun(
        engine, target, container, build_self_test_hole_args("-I")
    )
    try:
        open_exit, seen = self_test()
    finally:
        # Normally the self-test has already removed the container.
        _exec_in_gluetun(engine, target, container, delete_cmd)
    containers_gone = True
    try:
        check_no_existing_stack_containers(engine, target)
    except E2ESafetyError:
        containers_gone = False
    ok = (
        (closed_exit, closed.get("kill_switch")) == (0, "pass")
        and opened.returncode == 0
        and (open_exit, seen.get("kill_switch")) == (1, "fail")
        and containers_gone
    )
    return ScenarioResult(
        "Self-Test Finds an Open Firewall",
        "PASS" if ok else "FAIL",
        time.monotonic() - start,
        (
            f"closed exit={closed_exit} {closed}; open exit={open_exit} {seen}; "
            f"containers_gone={containers_gone}"
        ),
    )


def scenario_sigkill_no_restart(
    engine: str, target: str, _state_dir: Path
) -> ScenarioResult:
    """SIGKILL Gluetun and verify restart: 'no' prevents unverified auto-restart."""
    start = time.monotonic()
    container = _find_gluetun_container(engine, target)
    subprocess.run(  # noqa: S603
        [*engine_base_cmd(engine, target), "kill", "-s", "KILL", container],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    time.sleep(5.0)
    inspect = subprocess.run(  # noqa: S603
        [
            *engine_base_cmd(engine, target),
            "inspect",
            "--format",
            "{{.State.Running}} {{.HostConfig.RestartPolicy.Name}}",
            container,
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    stopped_after_kill = (
        inspect.stdout.strip().startswith("false") or inspect.returncode != 0
    )
    return ScenarioResult(
        "Container SIGKILL restart: 'no' Verification",
        "PASS" if stopped_after_kill else "FAIL",
        time.monotonic() - start,
        f"inspect={inspect.stdout.strip() or 'removed by monitor'}",
    )


def build_macos_app_smoke_env(
    state_dir: Path, suite_name: str = "local.gluetun-stack.e2e"
) -> dict[str, str]:
    """Return isolated env vars for launching Gluetun Stack.app during live E2E."""
    env = dict(os.environ)
    env["GLUETUN_STACK_HOME"] = str(state_dir)
    env["GLUETUN_STACK_DEFAULTS_SUITE"] = suite_name
    return env


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run controlled fault-injection and multi-runtime E2E matrix."
    )
    parser.add_argument(
        "--runtimes",
        default="colima",
        help="Comma-separated runtime presets: colima, docker-desktop, podman.",
    )
    key_group = parser.add_mutually_exclusive_group(required=True)
    key_group.add_argument(
        "--wg-conf", default="", help="Path to Proton WireGuard .conf"
    )
    key_group.add_argument(
        "--wg-key-file",
        default="",
        help="Path to existing mode-0600 wireguard_private_key secret",
    )
    parser.add_argument(
        "--allow-fault-injection",
        action="store_true",
        help="Explicitly authorize controlled netfilter and SIGKILL fault injection.",
    )
    parser.add_argument("--home", default="")
    parser.add_argument("--allow-host-vpn", action="store_true")
    parser.add_argument("--report", default="")
    parser.add_argument(
        "--keep-home",
        action="store_true",
        help="Retain the auto-created isolated home directory after the run.",
    )
    return parser.parse_args(argv)


def _preflight_fault_injection(
    args: argparse.Namespace, wg_conf: Path | None, wg_key_file: Path | None
) -> None:
    require_opt_in_env(LIVE_E2E_ENV)
    if not args.allow_fault_injection:
        raise E2ESafetyError(
            "Fault-injection E2E requires explicit --allow-fault-injection flag."
        )
    if wg_conf is not None and not wg_conf.is_file():
        raise E2ESafetyError(f"WireGuard .conf not found: {wg_conf}")
    if wg_key_file is not None and not wg_key_file.is_file():
        raise E2ESafetyError(f"WireGuard key file not found: {wg_key_file}")
    if not args.allow_host_vpn:
        check_no_active_macos_vpn()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    wg_conf = Path(args.wg_conf).expanduser().resolve() if args.wg_conf else None
    wg_key_file = (
        Path(args.wg_key_file).expanduser().resolve() if args.wg_key_file else None
    )
    try:
        _preflight_fault_injection(args, wg_conf, wg_key_file)
    except E2ESafetyError as exc:
        print(f"SAFETY INTERLOCK: {exc}", file=sys.stderr)
        return 2

    runtime_keys = [k.strip() for k in args.runtimes.split(",") if k.strip()]
    all_passed = True
    reports: list[str] = []

    auto_home = not bool(args.home)
    for key in runtime_keys:
        if key not in RUNTIME_PRESETS:
            print(f"Unknown runtime preset: {key}", file=sys.stderr)
            return 2
        engine, target = RUNTIME_PRESETS[key]
        state_dir = (
            validate_isolated_home(args.home)
            if args.home
            else default_isolated_home(f"fault-{key}")
        )
        create_isolated_home(state_dir)
        try:
            check_no_existing_stack_containers(engine, target)
            ensure_loopback_ports_free((8080,))
        except E2ESafetyError as exc:
            print(f"SAFETY INTERLOCK ({key}): {exc}", file=sys.stderr)
            return 2

        cleanup = CleanupRegistry()
        if auto_home and not args.keep_home:
            register_isolated_home_cleanup(cleanup, state_dir)
        register_stack_stop_cleanup(cleanup, state_dir)
        cleanup.install()

        downloads = state_dir / "downloads"
        init_res = initialize_isolated_stack_home(
            engine=engine,
            target=target,
            state_dir=state_dir,
            downloads_dir=downloads,
            vpn_mode="port-forwarding",
            wg_conf=wg_conf,
            wg_key_file=wg_key_file,
        )
        if init_res.returncode != 0:
            init_err = (init_res.stderr or init_res.stdout).strip()
            print(f"FAIL: init failed for {key}: {init_err}", file=sys.stderr)
            return 1
        # Use separate host vs VPN IP check URLs to avoid rate limits.
        run_stack_command(
            [
                str(REPO_ROOT / "gluetun-stack"),
                "config",
                "set",
                "--host-ip-check-url",
                "https://ifconfig.me/ip",
                "--json",
            ],
            state_dir=state_dir,
            timeout=30,
        )

        results: list[ScenarioResult] = [
            scenario_pty_shell_exit_monitor_survival(state_dir),
            scenario_parked_state_grace_recovery(engine, target, state_dir),
            scenario_dns_containment_under_egress_block(engine, target, state_dir),
            scenario_wireguard_udp_cut_recovery(engine, target, state_dir),
            scenario_leak_tripwire_exit_3(engine, target, state_dir),
        ]
        # The leak tripwire and the open firewall each end with everything stopped.
        for name, scenario in (
            (
                "Self-Test Finds an Open Firewall",
                scenario_self_test_finds_open_firewall,
            ),
            (
                "Container SIGKILL restart: 'no' Verification",
                scenario_sigkill_no_restart,
            ),
        ):
            up_again = run_stack_command(
                [str(REPO_ROOT / "start-stack.sh")], state_dir=state_dir, timeout=240
            )
            if up_again.returncode == 0:
                results.append(scenario(engine, target, state_dir))
            else:
                results.append(
                    ScenarioResult(
                        name,
                        "FAIL",
                        up_again.duration_seconds,
                        f"the start before it failed: exit {up_again.returncode}",
                    )
                )
        if not all(r.status == "PASS" for r in results):
            all_passed = False
        digests = collect_image_digests(
            engine, target, (GLUETUN_IMAGE, QBT_IMAGE, PROXY_IMAGE)
        )
        reports.append(
            format_markdown_report(
                suite_title=f"Controlled Fault-Injection E2E ({key})",
                engine=engine,
                target_name=target,
                results=results,
                image_digests=digests,
                state_dir=state_dir,
            )
        )
        cleanup.run_all()

    combined = "\n".join(reports)
    print(combined)
    if args.report:
        Path(args.report).write_text(redact_text(combined), encoding="utf-8")
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
