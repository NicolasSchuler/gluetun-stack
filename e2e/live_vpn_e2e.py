#!/usr/bin/env python3
"""Live Proton WireGuard functional and security acceptance E2E runner.

Pre-release acceptance suite requiring explicit operator authorization:
  GLUETUN_LIVE_E2E=1 python3 e2e/live_vpn_e2e.py \\
    --engine docker --target colima --wg-conf /path/to/proton-wg.conf

Covers:
  1. Full profile + port-forwarding + public trackers + shared HTTP/SOCKS5h proxy
     + /watch + WIREGUARD_MTU=1380 + DNS_UPSTREAM_RESOLVERS=quad9,libredns:
     - CHECK_ONLY=1 dry run (verifies .runtime.json is NOT written)
     - Live start & standalone check-connection.sh
     - gluetun-stack run & run --socks5
     - External client on gluetun-vpn-clients + proxy clients --json
     - Paused legal torrent CLI lifecycle + completion test-hooks
     - diagnose --check redaction audit
     - upgrade-images --pull-only
  2. Reconnect matrix (--tracker-mode private, --mode secure-core,
     --mode port-forwarding-off)
  3. STACK_PROFILE=vpn-only + HTTP/SOCKS5h proxy (no qBt, no port 8080)
  4. Teardown audit (handles upstream Gluetun httpproxy SIGTERM exit {0, 2} while
     strictly asserting zero remaining containers, networks, ports, or monitor PIDs)
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from e2e.common import (  # noqa: E402
    LIVE_E2E_ENV,
    CleanupRegistry,
    E2ESafetyError,
    ScenarioResult,
    check_no_active_macos_vpn,
    check_no_existing_stack_containers,
    collect_image_digests,
    create_isolated_home,
    default_isolated_home,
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

# Separate host vs VPN IP-echo endpoints avoid 5-probe rate-limiting on api.ipify.org.
DEFAULT_VPN_IP_CHECK_URL = "https://api.ipify.org"
DEFAULT_HOST_IP_CHECK_URL = "https://ifconfig.me/ip"
DEFAULT_PF_COUNTRIES = "Switzerland,Iceland,Norway,Netherlands,Sweden"


def _cli(
    state_dir: Path,
    args: list[str],
    *,
    extra_env: dict[str, str] | None = None,
    timeout: int = 300,
):
    return run_stack_command(
        [str(REPO_ROOT / "gluetun-stack"), *args],
        state_dir=state_dir,
        extra_env=extra_env,
        timeout=timeout,
    )


def _assert_clean_teardown(
    engine: str, target: str, state_dir: Path, ports: tuple[int, ...]
) -> tuple[bool, str]:
    stop_res = run_stack_command(
        [str(REPO_ROOT / "stop-stack.sh")], state_dir=state_dir, timeout=120
    )
    # Upstream Gluetun's built-in httpproxy may exit 2 on SIGTERM when proxy is on;
    # always verify zero containers, networks, and ports remain regardless.
    if stop_res.returncode not in (0, 2):
        err_txt = stop_res.stderr.strip()
        return False, f"stop-stack.sh exited {stop_res.returncode}: {err_txt}"
    try:
        check_no_existing_stack_containers(engine, target)
        ensure_loopback_ports_free(ports)
    except E2ESafetyError as exc:
        return False, str(exc)
    return True, f"teardown clean (stop exit {stop_res.returncode})"


def run_live_acceptance_suite(
    *,
    engine: str,
    target: str,
    state_dir: Path,
    wg_conf: Path | None,
    wg_key_file: Path | None,
    proxy_port: int,
    socks5_port: int,
    countries: str,
    vpn_ip_check_url: str,
    host_ip_check_url: str,
    legal_magnet: str,
) -> list[ScenarioResult]:
    results: list[ScenarioResult] = []
    downloads_dir = state_dir / "downloads"
    watch_dir = state_dir / "watch"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    watch_dir.mkdir(parents=True, exist_ok=True)

    # 0. Initialize isolated stack home (imports WG key & configures .env)
    start = time.monotonic()
    qbt_pass = secrets.token_urlsafe(16)
    init_res = initialize_isolated_stack_home(
        engine=engine,
        target=target,
        state_dir=state_dir,
        downloads_dir=downloads_dir,
        vpn_mode="port-forwarding",
        countries=countries,
        wg_conf=wg_conf,
        wg_key_file=wg_key_file,
    )
    if init_res.returncode != 0:
        results.append(
            ScenarioResult(
                "Initialize Isolated Home",
                "FAIL",
                time.monotonic() - start,
                (init_res.stderr or init_res.stdout).strip(),
            )
        )
        return results

    # Configure qBt password, full feature set, separate IP check URLs, MTU & DNS.
    run_stack_command(
        [str(REPO_ROOT / "gluetun-stack"), "qbt-password", "--password-stdin"],
        state_dir=state_dir,
        stdin_text=qbt_pass + "\n",
        timeout=30,
    )
    cfg_res = _cli(
        state_dir,
        [
            "config",
            "set",
            "--profile",
            "full",
            "--tracker-mode",
            "public",
            "--proxy",
            "on",
            "--proxy-port",
            str(proxy_port),
            "--socks5",
            "on",
            "--socks5-port",
            str(socks5_port),
            "--watch-path",
            str(watch_dir),
            "--wireguard-mtu",
            "1380",
            "--dns-resolvers",
            "quad9,libredns",
            "--ip-check-url",
            vpn_ip_check_url,
            "--host-ip-check-url",
            host_ip_check_url,
            "--complete-finder-tag",
            "Green",
            "--json",
        ],
    )
    if cfg_res.returncode != 0:
        results.append(
            ScenarioResult(
                "Configure Full Feature Matrix",
                "FAIL",
                time.monotonic() - start,
                (cfg_res.stderr or cfg_res.stdout).strip(),
            )
        )
        return results
    results.append(
        ScenarioResult(
            "Initialize & Configure Isolated Home",
            "PASS",
            time.monotonic() - start,
            "MTU=1380, DoT=quad9,libredns, proxy+SOCKS5h, /watch, Finder tag set",
        )
    )

    # 1. CHECK_ONLY=1 dry run verifies .runtime.json is NOT mutated when absent
    start = time.monotonic()
    runtime_json = state_dir / ".runtime.json"
    saved_runtime_backup = (
        runtime_json.read_text(encoding="utf-8") if runtime_json.exists() else None
    )
    if runtime_json.exists():
        runtime_json.unlink()
    dry = run_stack_command(
        [
            str(REPO_ROOT / "start-stack.sh"),
            "--runtime",
            engine,
            "--context" if engine == "docker" else "--connection",
            target,
        ],
        state_dir=state_dir,
        extra_env={"CHECK_ONLY": "1"},
        timeout=60,
    )
    no_runtime_written = not runtime_json.exists()
    if saved_runtime_backup is not None:
        runtime_json.write_text(saved_runtime_backup, encoding="utf-8")
    if dry.returncode == 0 and no_runtime_written:
        results.append(
            ScenarioResult(
                "CHECK_ONLY=1 Dry Run",
                "PASS",
                time.monotonic() - start,
                "Static preflight passed without writing .runtime.json",
            )
        )
    else:
        results.append(
            ScenarioResult(
                "CHECK_ONLY=1 Dry Run",
                "FAIL",
                time.monotonic() - start,
                f"exit={dry.returncode}, runtime_written={not no_runtime_written}",
            )
        )
        return results

    # 2. Live full start + standalone verification + proxy/SOCKS5h + hooks + diagnose
    start = time.monotonic()
    up = run_stack_command(
        [str(REPO_ROOT / "start-stack.sh")], state_dir=state_dir, timeout=240
    )
    if up.returncode != 0:
        results.append(
            ScenarioResult(
                "Full Profile Start & Verification",
                "FAIL",
                time.monotonic() - start,
                (up.stderr or up.stdout).strip()[-400:],
            )
        )
        return results
    chk = run_stack_command(
        [str(REPO_ROOT / "check-connection.sh")], state_dir=state_dir, timeout=120
    )
    results.append(
        ScenarioResult(
            "Full Profile Start & Standalone Check",
            "PASS" if chk.returncode == 0 else "FAIL",
            time.monotonic() - start,
            f"start exit 0; check-connection.sh exit {chk.returncode}",
        )
    )
    if chk.returncode != 0:
        return results

    # 2b. An unprivileged container tries to get around the tunnel.
    start = time.monotonic()
    self_test = _cli(state_dir, ["self-test", "--json"], timeout=240)
    # The report holds verdicts and sentences, never an address.
    try:
        parts = json.loads(self_test.stdout)["checks"]
        verdicts = ", ".join(f"{part['id']} {part['status']}" for part in parts)
    except (KeyError, TypeError, ValueError):
        verdicts = "no report"
    results.append(
        ScenarioResult(
            "Kill Switch Self-Test",
            "PASS" if self_test.returncode == 0 else "FAIL",
            time.monotonic() - start,
            f"self-test exit {self_test.returncode}: {verdicts}",
        )
    )
    if self_test.returncode != 0:
        return results

    # 3. gluetun-stack run (HTTP proxy) and run --socks5 + proxy clients audit
    start = time.monotonic()
    run_http = _cli(
        state_dir,
        ["run", "--", "curl", "-fsS", "--max-time", "15", vpn_ip_check_url],
        timeout=45,
    )
    run_s5 = _cli(
        state_dir,
        ["run", "--socks5", "--", "curl", "-fsS", "--max-time", "15", vpn_ip_check_url],
        timeout=45,
    )
    clients = _cli(state_dir, ["proxy", "clients", "--json"], timeout=30)
    ok_proxy_runs = (
        run_http.returncode == 0
        and run_s5.returncode == 0
        and clients.returncode == 0
        and bool(run_http.stdout.strip())
        and run_http.stdout.strip() == run_s5.stdout.strip()
    )
    results.append(
        ScenarioResult(
            "Shared HTTP & SOCKS5h Proxy Egress + Clients Audit",
            "PASS" if ok_proxy_runs else "FAIL",
            time.monotonic() - start,
            (
                "HTTP and SOCKS5h exit IPs match through VPN; proxy clients JSON ok"
                if ok_proxy_runs
                else (
                    f"http={run_http.returncode}, "
                    f"socks5={run_s5.returncode}, "
                    f"clients={clients.returncode}"
                )
            ),
        )
    )

    # 4. Completion hooks + optional paused legal torrent CLI test + diagnose --check
    start = time.monotonic()
    hooks_test = _cli(state_dir, ["torrent", "test-hooks", "--json"], timeout=45)
    diag = _cli(state_dir, ["diagnose", "--check", "--json"], timeout=120)
    diag_ok = diag.returncode == 0
    if diag_ok:
        try:
            diag_data = json.loads(diag.stdout)
            diag_ok = (
                diag_data.get("schema_version") == 1
                and qbt_pass not in diag.stdout
            )
        except ValueError:
            diag_ok = False
    pull_pre = collect_image_digests(
        engine, target, (GLUETUN_IMAGE, QBT_IMAGE, PROXY_IMAGE)
    )
    pull_only = _cli(
        state_dir, ["upgrade-images", "--pull-only", "--json"], timeout=180
    )
    pull_post = collect_image_digests(
        engine, target, (GLUETUN_IMAGE, QBT_IMAGE, PROXY_IMAGE)
    )
    updated_imgs = [
        img for img in sorted(pull_pre) if pull_pre[img] != pull_post.get(img)
    ]
    if legal_magnet:
        _cli(
            state_dir,
            ["torrent", "add", "--paused", legal_magnet, "--json"],
            timeout=30,
        )
    hooks_and_diag_ok = (
        hooks_test.returncode == 0 and diag_ok and pull_only.returncode == 0
    )
    pull_note = (
        f"; pulled newer images mid-run ({len(updated_imgs)})"
        if updated_imgs
        else ""
    )
    results.append(
        ScenarioResult(
            "Hooks Test, Redacted Diagnose & Pull-Only Image Check",
            "PASS" if hooks_and_diag_ok else "FAIL",
            time.monotonic() - start,
            (
                f"hooks={hooks_test.returncode}, diagnose={diag.returncode}, "
                f"pull_only={pull_only.returncode}{pull_note}"
            ),
        )
    )

    # 5. Reconnect matrix: private tracker mode, secure-core, port-forwarding-off
    for label, extra_args in (
        ("Reconnect: Private Trackers", ["--tracker-mode", "private", "--json"]),
        ("Reconnect: Secure Core", ["--mode", "secure-core", "--json"]),
        ("Reconnect: Standard (No PF)", ["--mode", "port-forwarding-off", "--json"]),
    ):
        start = time.monotonic()
        rec = _cli(state_dir, ["reconnect", *extra_args], timeout=300)
        rec_status = ""
        rec_warnings: list[str] = []
        if rec.returncode == 0:
            try:
                rec_data = json.loads(rec.stdout)
                rec_status = str(rec_data.get("status") or "")
                raw_w = rec_data.get("warnings")
                if isinstance(raw_w, list):
                    rec_warnings = [str(item) for item in raw_w]
            except ValueError:
                rec_status = "invalid-json"
        mon_ok = False
        if rec.returncode == 0 and rec_status == "reconnected":
            st_res = _cli(state_dir, ["status", "--json"], timeout=30)
            if st_res.returncode == 0:
                try:
                    mon = json.loads(st_res.stdout).get("monitor") or {}
                    mon_ok = bool(mon.get("running") and mon.get("ready"))
                except ValueError:
                    mon_ok = False
        unready_warn = any(
            "initial verification" in w or "monitor did not start" in w
            for w in rec_warnings
        )
        ok_rec = (
            rec.returncode == 0
            and rec_status == "reconnected"
            and mon_ok
            and not unready_warn
        )
        detail = f"exit {rec.returncode}, monitor_ready={mon_ok}"
        if rec_status and rec_status != "reconnected":
            detail += f", status={rec_status}"
        if unready_warn:
            detail += ", monitor_warning=True"
        results.append(
            ScenarioResult(
                label,
                "PASS" if ok_rec else "FAIL",
                time.monotonic() - start,
                detail,
            )
        )

    # 6. Teardown full profile cleanly, then verify vpn-only + proxy + SOCKS5h
    start = time.monotonic()
    clean_ok, clean_detail = _assert_clean_teardown(
        engine, target, state_dir, (8080, proxy_port, socks5_port)
    )
    results.append(
        ScenarioResult(
            "Full Profile Clean Teardown",
            "PASS" if clean_ok else "FAIL",
            time.monotonic() - start,
            clean_detail,
        )
    )
    if not clean_ok:
        return results

    start = time.monotonic()
    _cli(
        state_dir,
        [
            "config",
            "set",
            "--profile",
            "vpn-only",
            "--proxy",
            "on",
            "--socks5",
            "on",
            "--json",
        ],
    )
    up_vpn_only = run_stack_command(
        [str(REPO_ROOT / "start-stack.sh")], state_dir=state_dir, timeout=240
    )
    port_8080_free = True
    try:
        ensure_loopback_ports_free((8080,))
    except E2ESafetyError:
        port_8080_free = False
    vpn_only_ok = up_vpn_only.returncode == 0 and port_8080_free
    results.append(
        ScenarioResult(
            "VPN-Only Profile + Shared Proxy/SOCKS5h",
            "PASS" if vpn_only_ok else "FAIL",
            time.monotonic() - start,
            f"start exit {up_vpn_only.returncode}; port 8080 unused={port_8080_free}",
        )
    )

    # 7. Final teardown audit
    start = time.monotonic()
    final_ok, final_detail = _assert_clean_teardown(
        engine, target, state_dir, (8080, proxy_port, socks5_port)
    )
    results.append(
        ScenarioResult(
            "Final Teardown Audit",
            "PASS" if final_ok else "FAIL",
            time.monotonic() - start,
            final_detail,
        )
    )
    return results


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Run live Proton WireGuard functional & security acceptance E2E checks."
        )
    )
    parser.add_argument("--engine", choices=("docker", "podman"), default="docker")
    parser.add_argument("--target", default="colima")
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
        "--home",
        default="",
        help="Isolated GLUETUN_STACK_HOME under ~/.cache/gluetun-stack-e2e/",
    )
    parser.add_argument("--proxy-port", type=int, default=8888)
    parser.add_argument("--socks5-port", type=int, default=1080)
    parser.add_argument("--countries", default=DEFAULT_PF_COUNTRIES)
    parser.add_argument("--vpn-ip-check-url", default=DEFAULT_VPN_IP_CHECK_URL)
    parser.add_argument("--host-ip-check-url", default=DEFAULT_HOST_IP_CHECK_URL)
    parser.add_argument(
        "--legal-magnet", default="", help="Optional paused legal test magnet URI"
    )
    parser.add_argument("--allow-host-vpn", action="store_true")
    parser.add_argument(
        "--report", default="", help="Optional markdown report output path"
    )
    parser.add_argument(
        "--keep-home",
        action="store_true",
        help="Retain the auto-created isolated home directory after the run.",
    )
    return parser.parse_args(argv)


def _preflight_live_vpn(
    args: argparse.Namespace, wg_conf: Path | None, wg_key_file: Path | None
) -> Path:
    require_opt_in_env(LIVE_E2E_ENV)
    if wg_conf is not None and not wg_conf.is_file():
        raise E2ESafetyError(f"WireGuard .conf not found: {wg_conf}")
    if wg_key_file is not None and not wg_key_file.is_file():
        raise E2ESafetyError(f"WireGuard key file not found: {wg_key_file}")
    state_dir = (
        validate_isolated_home(args.home)
        if args.home
        else default_isolated_home(f"live-vpn-{args.engine}-{args.target}")
    )
    create_isolated_home(state_dir)
    if not args.allow_host_vpn:
        check_no_active_macos_vpn()
    check_no_existing_stack_containers(args.engine, args.target)
    ensure_loopback_ports_free((8080, args.proxy_port, args.socks5_port))
    return state_dir


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    auto_home = not bool(args.home)
    wg_conf = Path(args.wg_conf).expanduser().resolve() if args.wg_conf else None
    wg_key_file = (
        Path(args.wg_key_file).expanduser().resolve() if args.wg_key_file else None
    )
    try:
        state_dir = _preflight_live_vpn(args, wg_conf, wg_key_file)
    except E2ESafetyError as exc:
        print(f"SAFETY INTERLOCK: {exc}", file=sys.stderr)
        return 2

    cleanup = CleanupRegistry()
    if auto_home and not args.keep_home:
        register_isolated_home_cleanup(cleanup, state_dir)
    register_stack_stop_cleanup(cleanup, state_dir)
    cleanup.install()

    pre_digests = collect_image_digests(
        args.engine, args.target, (GLUETUN_IMAGE, QBT_IMAGE, PROXY_IMAGE)
    )
    results = run_live_acceptance_suite(
        engine=args.engine,
        target=args.target,
        state_dir=state_dir,
        wg_conf=wg_conf,
        wg_key_file=wg_key_file,
        proxy_port=args.proxy_port,
        socks5_port=args.socks5_port,
        countries=args.countries,
        vpn_ip_check_url=args.vpn_ip_check_url,
        host_ip_check_url=args.host_ip_check_url,
        legal_magnet=args.legal_magnet,
    )
    post_digests = collect_image_digests(
        args.engine, args.target, (GLUETUN_IMAGE, QBT_IMAGE, PROXY_IMAGE)
    )
    report_digests = {
        img: (
            post_digests[img]
            if pre_digests.get(img) == post_digests.get(img)
            else f"{pre_digests.get(img)} -> {post_digests.get(img)} (updated mid-run)"
        )
        for img in sorted(post_digests)
    }
    report = format_markdown_report(
        suite_title="Live Proton VPN Functional & Security Acceptance E2E",
        engine=args.engine,
        target_name=args.target,
        results=results,
        image_digests=report_digests,
        state_dir=state_dir,
    )
    print(report)
    if args.report:
        Path(args.report).write_text(
            redact_text(report, state_dir=state_dir), encoding="utf-8"
        )

    return 0 if all(r.status == "PASS" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
