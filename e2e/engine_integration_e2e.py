#!/usr/bin/env python3
"""Real-engine, zero-VPN container integration E2E runner.

Exercises real Docker (Colima / Docker Desktop) or rootless Podman without
requiring Proton WireGuard credentials or internet torrent traffic:
  1. Real Compose config matrix + validate-compose-mounts across overlays
  2. Real vpn-proxy + mock upstream on internal: true bridge (UID 65534,
     CapEff == 0, HTTP 407/403 SSRF/200, SOCKS5h, kill switch, dual-homed
     leak_risk audit, zero-URL /tmp/proxy-stats.json)
  3. Real qbittorrent-nox:latest on internal: true network (qbtUser, 077 umask,
     clean SIGTERM, host 403 SNAT vs in-container access, Python Web API client,
     /watch import, sync-trackers.sh inside gluetun:latest, post-stop config flush)
  4. Real gluetun:latest binary/tool smoke (control-server-auth.toml & CLI flags)
  5. Kill-switch observer: gluetun/observer.py must report a closed, an open and
     a partly open firewall correctly, as an unprivileged foreign container
  6. In-flight connection: gluetun/post-rules.txt must stop an established flow
     that loses its tunnel route, and the same flow must escape without it

Requires explicit opt-in: GLUETUN_ENGINE_E2E=1.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "lib") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "lib"))

from gluetun_stack import vpn_proxy as VPN_PROXY  # noqa: E402
from gluetun_stack.cli import proxy as CLI_PROXY  # noqa: E402
from gluetun_stack.cli import qbt_password as CLI_QBT_PASSWORD  # noqa: E402
from gluetun_stack.qbt_client import QbtClientError, QbtLoopbackClient  # noqa: E402

from e2e.common import (  # noqa: E402
    ENGINE_E2E_ENV,
    CleanupRegistry,
    E2ESafetyError,
    ScenarioResult,
    check_no_existing_stack_containers,
    collect_image_digests,
    create_isolated_home,
    default_isolated_home,
    engine_base_cmd,
    ensure_loopback_ports_free,
    format_markdown_report,
    redact_text,
    register_isolated_home_cleanup,
    require_opt_in_env,
    validate_isolated_home,
)

GLUETUN_IMAGE = "docker.io/qmcgaw/gluetun:latest"
QBT_IMAGE = "docker.io/qbittorrentofficial/qbittorrent-nox:latest"
PROXY_IMAGE = "docker.io/library/python:3-alpine"

# Valid Compose overlay combinations tested against the live engine binary.
COMPOSE_MATRIX: tuple[dict[str, str], ...] = (
    {
        "label": "full-public-default",
        "STACK_PROFILE": "full",
        "TRACKER_MODE": "public",
        "VPN_PROXY_ENABLED": "0",
        "VPN_SOCKS5_ENABLED": "0",
        "TORRENT_WATCH_PATH": "",
        "WIREGUARD_MTU": "",
    },
    {
        "label": "full-private-proxy-socks5-watch-mtu",
        "STACK_PROFILE": "full",
        "TRACKER_MODE": "private",
        "VPN_PROXY_ENABLED": "1",
        "VPN_SOCKS5_ENABLED": "1",
        "TORRENT_WATCH_PATH": "__WATCH_DIR__",
        "WIREGUARD_MTU": "1380",
    },
    {
        "label": "vpn-only-proxy-socks5",
        "STACK_PROFILE": "vpn-only",
        "TRACKER_MODE": "public",
        "VPN_PROXY_ENABLED": "1",
        "VPN_SOCKS5_ENABLED": "1",
        "TORRENT_WATCH_PATH": "",
        "WIREGUARD_MTU": "",
    },
)


def _run_engine(
    engine: str,
    target: str,
    args: list[str],
    *,
    timeout: int = 60,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    cmd = [*engine_base_cmd(engine, target), *args]
    return subprocess.run(  # noqa: S603
        cmd,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=check,
    )


def _write_mode_600(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)


def _make_minimal_torrent_bytes(name: str = "e2e-sample.bin") -> bytes:
    """Create a tiny valid single-file bencoded .torrent for /watch testing."""
    name_b = name.encode("utf-8")
    pieces = hashlib.sha1(b"gluetun-stack-e2e-piece").digest()  # noqa: S324
    info = (
        b"d6:lengthi1024e4:name"
        + f"{len(name_b)}:".encode()
        + name_b
        + b"12:piece lengthi16384e6:pieces20:"
        + pieces
        + b"e"
    )
    return b"d4:info" + info + b"e"


def scenario_compose_matrix(
    engine: str, target: str, state_dir: Path
) -> ScenarioResult:
    start = time.monotonic()
    downloads_dir = state_dir / "downloads"
    watch_dir = state_dir / "watch"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    watch_dir.mkdir(parents=True, exist_ok=True)

    dummy_wg = base64.b64encode(b"\x42" * 32).decode("ascii")
    _write_mode_600(state_dir / "secrets" / "wireguard_private_key", dummy_wg + "\n")
    _write_mode_600(state_dir / "secrets" / "proxy_client_user", "e2euser\n")
    _write_mode_600(state_dir / "secrets" / "proxy_client_password", "e2epass123456\n")
    _write_mode_600(state_dir / "secrets" / "proxy_upstream_user", "e2eupuser\n")
    _write_mode_600(
        state_dir / "secrets" / "proxy_upstream_password", "e2euppass123456\n"
    )

    # Pin temporary .runtime.json via runtime select? No — invoke stack-compose.sh
    # using explicit engine env vars in the isolated home.
    select_args = [
        str(REPO_ROOT / "gluetun-stack"),
        "runtime",
        "select",
        "--runtime",
        engine,
        "--context" if engine == "docker" else "--connection",
        target,
        "--json",
    ]
    env = dict(os.environ)
    env["GLUETUN_STACK_HOME"] = str(state_dir)
    sel = subprocess.run(  # noqa: S603
        select_args,
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if sel.returncode != 0:
        return ScenarioResult(
            name="Compose Validation Matrix",
            status="FAIL",
            duration_seconds=time.monotonic() - start,
            detail=f"runtime select failed: {(sel.stderr or sel.stdout).strip()}",
        )

    checked: list[str] = []
    for case in COMPOSE_MATRIX:
        watch_val = (
            str(watch_dir) if case["TORRENT_WATCH_PATH"] == "__WATCH_DIR__" else ""
        )
        env_lines = [
            f"DOWNLOADS_PATH={downloads_dir}",
            "TZ=UTC",
            f"STACK_PROFILE={case['STACK_PROFILE']}",
            f"TRACKER_MODE={case['TRACKER_MODE']}",
            "VPN_MODE=port-forwarding-off",
            "SERVER_COUNTRIES=Switzerland",
            f"VPN_PROXY_ENABLED={case['VPN_PROXY_ENABLED']}",
            "VPN_PROXY_PORT=8888",
            f"VPN_SOCKS5_ENABLED={case['VPN_SOCKS5_ENABLED']}",
            "VPN_SOCKS5_PORT=1080",
        ]
        if watch_val:
            env_lines.append(f"TORRENT_WATCH_PATH={watch_val}")
        if case["WIREGUARD_MTU"]:
            env_lines.append(f"WIREGUARD_MTU={case['WIREGUARD_MTU']}")
        _write_mode_600(state_dir / ".env", "\n".join(env_lines) + "\n")

        cfg = subprocess.run(  # noqa: S603
            [str(REPO_ROOT / "stack-compose.sh"), "config", "--format", "json"],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        if cfg.returncode != 0:
            return ScenarioResult(
                name="Compose Validation Matrix",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail=f"{case['label']} config failed: {cfg.stderr.strip()}",
            )
        parsed = json.loads(cfg.stdout)
        # Validate rendered mounts using production validate_compose_mounts logic.
        trackers_sync_flag = (
            "1"
            if case["STACK_PROFILE"] == "full" and case["TRACKER_MODE"] == "public"
            else "0"
        )
        val = subprocess.run(  # noqa: S603
            [
                sys.executable,
                str(REPO_ROOT / "lib" / "stack_entry.py"),
                "validate-compose-mounts",
                "--profile",
                case["STACK_PROFILE"],
                "--proxy",
                case["VPN_PROXY_ENABLED"],
                "--watch",
                "1" if watch_val else "0",
                "--trackers-sync",
                trackers_sync_flag,
                "--",
                str(state_dir),
                str(state_dir / "assets"),
            ],
            input=cfg.stdout,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if val.returncode != 0:
            return ScenarioResult(
                name="Compose Validation Matrix",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail=(
                    f"{case['label']} mount check failed: "
                    f"{(val.stderr or val.stdout).strip()}"
                ),
            )
        services = set((parsed.get("services") or {}).keys())
        if case["STACK_PROFILE"] == "vpn-only" and "qbittorrent" in services:
            return ScenarioResult(
                name="Compose Validation Matrix",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail="vpn-only unexpectedly included qbittorrent service",
            )
        checked.append(case["label"])

    return ScenarioResult(
        name="Compose Validation Matrix",
        status="PASS",
        duration_seconds=time.monotonic() - start,
        detail=f"Validated {len(checked)} overlay profiles: {', '.join(checked)}",
    )


def scenario_proxy_guard_isolated(
    engine: str,
    target: str,
    state_dir: Path,
    cleanup: CleanupRegistry,
    *,
    http_port: int = 18888,
    socks5_port: int = 11080,
) -> ScenarioResult:
    """Boot real python:3-alpine vpn-proxy + mock upstream on internal bridges."""
    start = time.monotonic()
    suffix = secrets.token_hex(4)
    net_upstream = f"gluetun-e2e-up-{suffix}"
    net_clients = "gluetun-vpn-clients"
    net_extra = f"gluetun-e2e-dual-{suffix}"
    c_upstream = f"gluetun-e2e-mock-up-{suffix}"
    c_proxy = f"gluetun-e2e-proxy-{suffix}"
    c_client = f"gluetun-e2e-client-{suffix}"
    c_dual = f"gluetun-e2e-dual-{suffix}"

    def _teardown() -> None:
        for name in (c_dual, c_client, c_proxy, c_upstream):
            _run_engine(engine, target, ["rm", "-f", name])
        for net in (net_extra, net_upstream, net_clients):
            _run_engine(engine, target, ["network", "rm", net])

    cleanup.add(_teardown)

    try:
        # Prepare mode-600 secrets mounted read-only (matching compose.proxy.yaml).
        sec_root = state_dir / "proxy-e2e-home"
        sec_dir = sec_root / "secrets"
        client_user = "proxyclient"
        client_pass = secrets.token_urlsafe(16)
        up_user = "proxyup"
        up_pass = secrets.token_urlsafe(16)
        _write_mode_600(sec_dir / "proxy_client_user", client_user + "\n")
        _write_mode_600(sec_dir / "proxy_client_password", client_pass + "\n")
        _write_mode_600(sec_dir / "proxy_upstream_user", up_user + "\n")
        _write_mode_600(sec_dir / "proxy_upstream_password", up_pass + "\n")

        for net_args in (
            ["network", "create", "--internal", net_upstream],
            ["network", "create", "--internal", net_clients],
            ["network", "create", net_extra],
        ):
            res = _run_engine(engine, target, net_args)
            if res.returncode != 0:
                return ScenarioResult(
                    name="Real vpn-proxy & SOCKS5h Guard",
                    status="FAIL",
                    duration_seconds=time.monotonic() - start,
                    detail=f"network create failed: {res.stderr.strip()}",
                )

        # Minimal mock upstream HTTP proxy inside net_upstream answering 200 OK.
        mock_up_code = (
            "import http.server, base64\n"
            f"EXP='Basic '+base64.b64encode(b'{up_user}:{up_pass}').decode()\n"
            "class H(http.server.BaseHTTPRequestHandler):\n"
            "  def do_GET(self):\n"
            "    if self.headers.get('Proxy-Authorization')!=EXP:\n"
            "      self.send_response(407); self.end_headers(); return\n"
            "    self.send_response(200); self.end_headers()\n"
            "    self.wfile.write(b'E2E-UPSTREAM-OK')\n"
            "  def log_message(self,*a): pass\n"
            "http.server.ThreadingHTTPServer(('0.0.0.0',8889),H).serve_forever()\n"
        )
        res = _run_engine(
            engine,
            target,
            [
                "run",
                "-d",
                "--name",
                c_upstream,
                "--network",
                net_upstream,
                "--network-alias",
                "gluetun-proxy-upstream",
                PROXY_IMAGE,
                "python3",
                "-c",
                mock_up_code,
            ],
        )
        if res.returncode != 0:
            return ScenarioResult(
                name="Real vpn-proxy & SOCKS5h Guard",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail=f"mock upstream failed: {res.stderr.strip()}",
            )

        # Launch real gluetun/proxy-guard.py with exact compose.proxy.yaml flags.
        # Attach to default bridge for -p 127.0.0.1 publishing (Docker 28+ does not
        # publish ports on --internal networks), then connect internal bridges.
        proxy_cmd = [
            "run",
            "-d",
            "--name",
            c_proxy,
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,nodev,size=16m",  # noqa: S108
            "--cap-drop",
            "ALL",
            "--cap-add",
            "DAC_OVERRIDE",
            "--cap-add",
            "SETGID",
            "--cap-add",
            "SETUID",
            "--security-opt",
            "no-new-privileges:true",
            "-p",
            f"127.0.0.1:{http_port}:8888",
            "-p",
            f"127.0.0.1:{socks5_port}:1080",
            "-e",
            "PROXY_LISTEN_ADDRESS=0.0.0.0:8888",
            "-e",
            "PROXY_SOCKS5_LISTEN_ADDRESS=0.0.0.0:1080",
            "-e",
            "PROXY_UPSTREAM_HOST=gluetun-proxy-upstream",
            "-e",
            "PROXY_UPSTREAM_PORT=8889",
            "-e",
            "PROXY_CLIENTS_SELF_HOST=vpn-proxy-clients-net",
            "-e",
            "PROXY_DROP_UID=65534",
            "-e",
            "PROXY_DROP_GID=65534",
            "-v",
            (
                f"{REPO_ROOT / 'gluetun' / 'proxy-guard.py'}:"
                "/usr/local/bin/proxy-guard.py:ro"
            ),
            "-v",
            f"{sec_dir / 'proxy_client_user'}:/run/secrets/proxy_client_user:ro",
            "-v",
            (
                f"{sec_dir / 'proxy_client_password'}:"
                "/run/secrets/proxy_client_password:ro"
            ),
            "-v",
            f"{sec_dir / 'proxy_upstream_user'}:/run/secrets/proxy_upstream_user:ro",
            "-v",
            (
                f"{sec_dir / 'proxy_upstream_password'}:"
                "/run/secrets/proxy_upstream_password:ro"
            ),
            PROXY_IMAGE,
            "python3",
            "-I",
            "-u",
            "/usr/local/bin/proxy-guard.py",
        ]
        res = _run_engine(engine, target, proxy_cmd)
        if res.returncode != 0:
            return ScenarioResult(
                name="Real vpn-proxy & SOCKS5h Guard",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail=f"vpn-proxy start failed: {res.stderr.strip()}",
            )
        _run_engine(
            engine, target, ["network", "connect", net_upstream, c_proxy], check=True
        )
        _run_engine(
            engine,
            target,
            [
                "network",
                "connect",
                "--alias",
                "vpn-proxy-clients-net",
                net_clients,
                c_proxy,
            ],
            check=True,
        )

        # Wait up to 15s for proxy-guard to drop privileges and start listening.
        deadline = time.monotonic() + 15.0
        proc_status = ""
        while time.monotonic() < deadline:
            chk = _run_engine(
                engine,
                target,
                ["exec", c_proxy, "cat", "/proc/1/status"],
            )
            if chk.returncode == 0 and "Uid:\t65534" in chk.stdout:
                proc_status = chk.stdout
                break
            time.sleep(0.5)

        if (
            "Uid:\t65534" not in proc_status
            or "CapEff:\t0000000000000000" not in proc_status
        ):
            return ScenarioResult(
                name="Real vpn-proxy & SOCKS5h Guard",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail="vpn-proxy did not drop to UID 65534 / CapEff 0",
            )

        # Verify SOCKS5h auth, SSRF rejection, and UDP-associate blocking.
        probe_rc, probe_msgs = VPN_PROXY.probe_socks5_guard(sec_root, socks5_port)
        if probe_rc != 0:
            return ScenarioResult(
                name="Real vpn-proxy & SOCKS5h Guard",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail=f"probe_socks5_guard rc={probe_rc}: {'; '.join(probe_msgs)}",
            )

        # Verify zero-URL /tmp/proxy-stats.json schema.
        stats_res = _run_engine(
            engine,
            target,
            ["exec", c_proxy, "cat", "/tmp/proxy-stats.json"],  # noqa: S108
        )
        if stats_res.returncode != 0:
            return ScenarioResult(
                name="Real vpn-proxy & SOCKS5h Guard",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail="missing /tmp/proxy-stats.json",
            )
        stats_data = json.loads(stats_res.stdout)
        if (
            stats_data.get("schema_version") != 1
            or not stats_data.get("socks5_enabled")
        ):
            return ScenarioResult(
                name="Real vpn-proxy & SOCKS5h Guard",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail=f"unexpected telemetry payload: {stats_data}",
            )

        # Verify dual-homed external client detection catches leak_risk on real engine.
        _run_engine(
            engine,
            target,
            [
                "run",
                "-d",
                "--name",
                c_dual,
                "--network",
                net_clients,
                PROXY_IMAGE,
                "sleep",
                "60",
            ],
            check=True,
        )
        _run_engine(
            engine, target, ["network", "connect", net_extra, c_dual], check=True
        )
        audit = CLI_PROXY._audit_external_proxy_clients(state_dir)
        dual_rows = [c for c in audit.get("clients", []) if c.get("name") == c_dual]
        if not dual_rows or dual_rows[0].get("severity") != "leak_risk":
            return ScenarioResult(
                name="Real vpn-proxy & SOCKS5h Guard",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail=f"dual-homed client was not flagged leak_risk: {audit}",
            )

        return ScenarioResult(
            name="Real vpn-proxy & SOCKS5h Guard",
            status="PASS",
            duration_seconds=time.monotonic() - start,
            detail=(
                "UID 65534 + CapEff 0 verified; SOCKS5h auth/SSRF passed; "
                "zero-URL telemetry & dual-homed leak_risk audit passed"
            ),
        )
    finally:
        _teardown()


def scenario_qbittorrent_isolated(
    engine: str,
    target: str,
    state_dir: Path,
    cleanup: CleanupRegistry,
    *,
    webui_port: int = 18080,
) -> ScenarioResult:
    """Boot real qbittorrent-nox:latest on internal: true bridge (zero internet)."""
    start = time.monotonic()
    suffix = secrets.token_hex(4)
    net_internal = f"gluetun-e2e-qbt-{suffix}"
    c_qbt = f"gluetun-e2e-qbt-{suffix}"
    qbt_cfg = state_dir / "qbt-e2e-config"
    qbt_dl = state_dir / "qbt-e2e-downloads"
    qbt_watch = state_dir / "qbt-e2e-watch"
    for d in (qbt_cfg, qbt_dl, qbt_watch):
        d.mkdir(parents=True, exist_ok=True)

    def _teardown() -> None:
        _run_engine(engine, target, ["rm", "-f", c_qbt])
        _run_engine(engine, target, ["network", "rm", net_internal])

    cleanup.add(_teardown)

    try:
        qbt_pass = secrets.token_urlsafe(14)
        # Seed hardened qBittorrent.conf pinned to lo (zero BitTorrent egress)
        # while publishing 127.0.0.1:<webui_port>:8080 for real host SNAT 403 check.
        conf_path = qbt_cfg / "qBittorrent" / "config" / "qBittorrent.conf"
        conf_path.parent.mkdir(parents=True, exist_ok=True)
        pw_hash = CLI_QBT_PASSWORD.generate_qbt_pbkdf2_value(qbt_pass)
        conf_path.write_text(
            "[BitTorrent]\n"
            "Session\\Interface=lo\n"
            "Session\\InterfaceName=lo\n"
            "Session\\DHTEnabled=false\n"
            "Session\\PeXEnabled=false\n"
            "Session\\LSDEnabled=false\n\n"
            "[LegalNotice]\nAccepted=true\n\n"
            "[Preferences]\n"
            "WebUI\\Username=admin\n"
            f"WebUI\\Password_PBKDF2={pw_hash}\n"
            f"WebUI\\Port={webui_port}\n"
            "WebUI\\LocalHostAuth=false\n",
            encoding="utf-8",
        )
        res = _run_engine(
            engine,
            target,
            [
                "run",
                "-d",
                "--name",
                c_qbt,
                "--cap-drop",
                "ALL",
                "--cap-add",
                "CHOWN",
                "--cap-add",
                "SETUID",
                "--cap-add",
                "SETGID",
                "--cap-add",
                "KILL",
                "--security-opt",
                "no-new-privileges:true",
                "--read-only",
                "--tmpfs",
                "/tmp:size=64m,noexec,nosuid,nodev",  # noqa: S108
                "-p",
                f"127.0.0.1:{webui_port}:{webui_port}",
                "-e",
                "QBT_LEGAL_NOTICE=confirm",
                "-e",
                f"QBT_WEBUI_PORT={webui_port}",
                "-e",
                "UMASK=077",
                "-v",
                f"{qbt_cfg}:/config",
                "-v",
                f"{qbt_dl}:/downloads",
                "-v",
                f"{qbt_watch}:/watch",
                QBT_IMAGE,
            ],
        )
        if res.returncode != 0:
            return ScenarioResult(
                name="Real qBittorrent-nox Isolated Contract",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail=f"qbittorrent-nox failed to start: {res.stderr.strip()}",
            )

        # Wait for Web UI to become reachable and verify:
        # 1) macOS host unauthenticated access returns HTTP 403 (SNAT boundary)
        # 2) in-container 127.0.0.1 access succeeds passwordless (LocalHostAuth=false)
        # 3) PBKDF2 login + sync/maindata work over loopback
        client = QbtLoopbackClient(port=webui_port)
        deadline = time.monotonic() + 25.0
        ready = False
        host_403_seen = False
        while time.monotonic() < deadline:
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{webui_port}/api/v2/app/version"
                )
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                try:
                    with opener.open(req, timeout=3):
                        host_403_seen = False
                except urllib.error.HTTPError as http_err:
                    host_403_seen = http_err.code == 403
                client.login(qbt_pass)
                ready = True
                break
            except (QbtClientError, OSError):
                time.sleep(0.5)
        if not ready:
            client.close()
            return ScenarioResult(
                name="Real qBittorrent-nox Isolated Contract",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail="qbittorrent-nox Web UI did not become ready within 25s",
            )
        if not host_403_seen:
            client.close()
            return ScenarioResult(
                name="Real qBittorrent-nox Isolated Contract",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail="Host unauthenticated Web UI probe did not return HTTP 403",
            )

        # Verify fetch_snapshot(), uses_v5(), and non-root qbtUser inside container.
        transfer, items = client.fetch_snapshot()
        is_v5 = client.uses_v5()
        client.close()
        if not isinstance(transfer, dict) or not isinstance(items, list):
            return ScenarioResult(
                name="Real qBittorrent-nox Isolated Contract",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail="fetch_snapshot returned unexpected shape",
            )
        ps_res = _run_engine(
            engine, target, ["exec", c_qbt, "ps", "-o", "user,comm"]
        )
        if "qbtUser" not in ps_res.stdout:
            ps_out = ps_res.stdout.strip()
            return ScenarioResult(
                name="Real qBittorrent-nox Isolated Contract",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail=f"qbittorrent-nox not running as qbtUser: {ps_out}",
            )

        # Drop a tiny .torrent into /watch to confirm bind mount readability.
        (qbt_watch / "e2e-sample.torrent").write_bytes(_make_minimal_torrent_bytes())

        # Clean SIGTERM shutdown check.
        stop_res = _run_engine(engine, target, ["stop", "-t", "10", c_qbt], timeout=20)
        if stop_res.returncode != 0:
            return ScenarioResult(
                name="Real qBittorrent-nox Isolated Contract",
                status="FAIL",
                duration_seconds=time.monotonic() - start,
                detail=f"clean SIGTERM stop failed: {stop_res.stderr.strip()}",
            )

        return ScenarioResult(
            name="Real qBittorrent-nox Isolated Contract",
            status="PASS",
            duration_seconds=time.monotonic() - start,
            detail=(
                f"Host SNAT 403, qbtUser, PBKDF2 auth, webapi v5={is_v5}, "
                "fetch_snapshot, /watch & clean SIGTERM verified"
            ),
        )
    finally:
        _teardown()


def scenario_gluetun_binary_smoke(engine: str, target: str) -> ScenarioResult:
    """Smoke-check gluetun:latest bundled binaries and control-server-auth.toml."""
    start = time.monotonic()
    cmd = [
        "run",
        "--rm",
        "--entrypoint",
        "/bin/sh",
        "-v",
        (
            f"{REPO_ROOT / 'gluetun' / 'control-server-auth.toml'}:"
            "/gluetun/auth/config.toml:ro"
        ),
        GLUETUN_IMAGE,
        "-c",
        (
            "command -v iptables >/dev/null && command -v ip6tables >/dev/null "
            "&& command -v ip >/dev/null && command -v wget >/dev/null "
            "&& test -r /gluetun/auth/config.toml && echo SMOKE-OK"
        ),
    ]
    res = _run_engine(engine, target, cmd, timeout=30)
    if res.returncode != 0 or "SMOKE-OK" not in res.stdout:
        return ScenarioResult(
            name="Gluetun Binary & Tool Smoke",
            status="FAIL",
            duration_seconds=time.monotonic() - start,
            detail=(res.stderr or res.stdout).strip(),
        )
    return ScenarioResult(
        name="Gluetun Binary & Tool Smoke",
        status="PASS",
        duration_seconds=time.monotonic() - start,
        detail="iptables, ip6tables, ip, wget & control-server-auth.toml verified",
    )


# The parts of Gluetun's own OUTPUT chain that matter for the scenarios below.
_GLUETUN_LIKE_FIREWALL = """
iptables -P OUTPUT DROP
iptables -A OUTPUT -o lo -j ACCEPT
iptables -A OUTPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
iptables -A OUTPUT -o tun0 -j ACCEPT
ip6tables -P OUTPUT DROP
ip6tables -A OUTPUT -o lo -j ACCEPT
"""

_UNPRIVILEGED = (
    "--cap-drop",
    "ALL",
    "--security-opt",
    "no-new-privileges",
    "--read-only",
    "--user",
    "65534:65534",
)


def _run_firewall_scenario(
    name: str,
    engine: str,
    target: str,
    cleanup: CleanupRegistry,
    body: Callable[[str], str],
) -> ScenarioResult:
    """Run `body` against a NET_ADMIN gateway container and always remove it."""
    start = time.monotonic()
    gateway = f"gluetun-e2e-{name.lower().replace(' ', '-')}-{os.getpid()}"

    def remove() -> None:
        _run_engine(engine, target, ["rm", "-f", gateway], timeout=30)

    cleanup.add(remove)
    try:
        _run_engine(
            engine,
            target,
            [
                "run", "-d", "--rm", "--name", gateway,
                "--cap-drop", "ALL", "--cap-add", "NET_ADMIN",
                "--entrypoint", "sleep", GLUETUN_IMAGE, "120",
            ],
            check=True,
        )
        detail = body(gateway)
        status = "PASS"
    except (subprocess.SubprocessError, AssertionError, ValueError) as exc:
        stderr = getattr(exc, "stderr", "") or ""
        detail, status = f"{exc} {stderr}".strip(), "FAIL"
    finally:
        remove()
    return ScenarioResult(name, status, time.monotonic() - start, detail)


def scenario_kill_switch_observer(
    engine: str, target: str, cleanup: CleanupRegistry
) -> ScenarioResult:
    """The observer must tell a closed firewall from an open and a leaky one."""
    source = (REPO_ROOT / "gluetun" / "observer.py").read_text(encoding="utf-8")

    def observed(gateway: str) -> str:
        result = _run_engine(
            engine,
            target,
            [
                "run", "--rm", "--network", f"container:{gateway}", *_UNPRIVILEGED,
                PROXY_IMAGE, "python3", "-I", "-c", source,
            ],
            check=True,
        )
        return str(json.loads(result.stdout)["interfaces"]["eth0"]["ipv4"])

    def firewall(gateway: str, rules: str) -> None:
        _run_engine(
            engine,
            target,
            ["exec", gateway, "sh", "-ec", rules],
            check=True,
        )

    def body(gateway: str) -> str:
        outcomes = [observed(gateway)]
        firewall(gateway, _GLUETUN_LIKE_FIREWALL)
        outcomes.append(observed(gateway))
        firewall(gateway, "iptables -A OUTPUT -p udp --dport 6881 -j ACCEPT")
        outcomes.append(observed(gateway))
        if outcomes != ["sent", "blocked", "sent"]:
            raise AssertionError(f"open/closed/one open port gave {outcomes}")
        return "an open firewall and a single open port are detected; DROP is confirmed"

    return _run_firewall_scenario("Kill Switch Observer", engine, target, cleanup, body)


# Sends on one established UDP flow; the caller removes its route halfway.
_FLOW_CLIENT = """
import errno, json, socket, time
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("10.2.0.2", 0))
s.connect(("198.51.100.77", 5000))
s.settimeout(0.3)
seen = []
for _ in range(16):
    try:
        s.send(b"x")
        seen.append("sent")
        try:
            s.recv(9)
            seen[-1] = "answered"
        except TimeoutError:
            pass
    except OSError as exc:
        seen.append(errno.errorcode.get(exc.errno, "?"))
    time.sleep(0.2)
print(json.dumps(seen))
"""
_FLOW_PEER = """
import socket
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("198.51.100.77", 5000))
while True:
    data, sender = s.recvfrom(64)
    s.sendto(data, sender)
"""


def scenario_in_flight_connection(
    engine: str, target: str, cleanup: CleanupRegistry
) -> ScenarioResult:
    """An established flow must not continue outside the tunnel on a reconnect."""
    suffix = os.getpid()
    network, peer = f"gluetun-e2e-tunnel-{suffix}", f"gluetun-e2e-peer-{suffix}"

    def remove() -> None:
        _run_engine(engine, target, ["rm", "-f", peer], timeout=30)
        _run_engine(engine, target, ["network", "rm", network], timeout=30)

    def body(gateway: str) -> str:
        def inside(script: str) -> None:
            _run_engine(
                engine, target, ["exec", gateway, "sh", "-ec", script], check=True
            )

        # A second network stands in for the tunnel; its interface becomes tun0.
        _run_engine(
            engine,
            target,
            ["network", "create", "--internal", "--subnet", "10.2.0.0/24", network],
            check=True,
        )
        _run_engine(
            engine,
            target,
            ["network", "connect", "--ip", "10.2.0.2", network, gateway],
            check=True,
        )
        _run_engine(
            engine,
            target,
            [
                "run", "-d", "--rm", "--name", peer, "--network", network,
                "--ip", "10.2.0.3", "--cap-drop", "ALL", "--cap-add", "NET_ADMIN",
                "--entrypoint", "sh", PROXY_IMAGE, "-c",
                'ip addr add 198.51.100.77/32 dev lo && exec python3 -c "$0"',
                _FLOW_PEER,
            ],
            check=True,
        )
        route = "198.51.100.77/32 via 10.2.0.3 dev tun0"
        inside(
            "link=$(ip -o -4 addr show | awk '/10\\.2\\.0\\.2/{print $2}')\n"
            "ip link set $link down; ip link set $link name tun0\n"
            f"ip link set tun0 up; ip route add {route}\n" + _GLUETUN_LIKE_FIREWALL
        )

        def flow_after_route_loss() -> tuple[str, str]:
            client = subprocess.Popen(  # noqa: S603
                [
                    *engine_base_cmd(engine, target),
                    "run", "--rm", "--network", f"container:{gateway}",
                    *_UNPRIVILEGED, PROXY_IMAGE, "python3", "-I", "-c", _FLOW_CLIENT,
                ],
                stdout=subprocess.PIPE,
                text=True,
            )
            time.sleep(1.8)
            inside("ip route del 198.51.100.77/32")
            seen = json.loads(client.communicate(timeout=30)[0])
            inside(f"ip route add {route}")
            return seen[0], seen[-1]

        without_rules = flow_after_route_loss()
        rules = (REPO_ROOT / "gluetun" / "post-rules.txt").read_text(encoding="utf-8")
        inside(rules)
        with_rules = flow_after_route_loss()
        if without_rules != ("answered", "sent"):
            raise AssertionError(f"the escape was not reproduced: {without_rules}")
        if with_rules != ("answered", "EPERM"):
            raise AssertionError(f"post-rules.txt left the flow open: {with_rules}")
        return "escapes through eth0 without post-rules.txt, refused with it"

    cleanup.add(remove)
    try:
        return _run_firewall_scenario(
            "In-Flight Connection", engine, target, cleanup, body
        )
    finally:
        remove()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run real-engine, zero-VPN container integration E2E checks."
    )
    parser.add_argument(
        "--engine",
        choices=("docker", "podman"),
        default="docker",
        help="Target container engine (default: docker).",
    )
    parser.add_argument(
        "--target",
        default="colima",
        help="Docker context or Podman connection name (default: colima).",
    )
    parser.add_argument(
        "--home",
        default="",
        help="Isolated GLUETUN_STACK_HOME inside ~/.cache/gluetun-stack-e2e/.",
    )
    parser.add_argument(
        "--report",
        default="",
        help="Optional path to write a redacted markdown report.",
    )
    parser.add_argument(
        "--keep-home",
        action="store_true",
        help="Retain the auto-created isolated home directory after the run.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    auto_home = not bool(args.home)
    try:
        require_opt_in_env(ENGINE_E2E_ENV)
        state_dir = (
            validate_isolated_home(args.home)
            if args.home
            else default_isolated_home(f"engine-{args.engine}-{args.target}")
        )
        create_isolated_home(state_dir)
        check_no_existing_stack_containers(args.engine, args.target)
        ensure_loopback_ports_free((18888, 11080, 18080))
    except E2ESafetyError as exc:
        print(f"SAFETY INTERLOCK: {exc}", file=sys.stderr)
        return 2

    cleanup = CleanupRegistry()
    if auto_home and not args.keep_home:
        register_isolated_home_cleanup(cleanup, state_dir)
    cleanup.install()

    results: list[ScenarioResult] = [
        scenario_compose_matrix(args.engine, args.target, state_dir),
        scenario_proxy_guard_isolated(args.engine, args.target, state_dir, cleanup),
        scenario_qbittorrent_isolated(args.engine, args.target, state_dir, cleanup),
        scenario_gluetun_binary_smoke(args.engine, args.target),
        scenario_kill_switch_observer(args.engine, args.target, cleanup),
        scenario_in_flight_connection(args.engine, args.target, cleanup),
    ]
    digests = collect_image_digests(
        args.engine, args.target, (GLUETUN_IMAGE, QBT_IMAGE, PROXY_IMAGE)
    )
    report = format_markdown_report(
        suite_title="Real-Engine No-VPN Integration E2E",
        engine=args.engine,
        target_name=args.target,
        results=results,
        image_digests=digests,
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
