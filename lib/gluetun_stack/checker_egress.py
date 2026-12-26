"""Egress verification phases and emergency leak shutdown for `check-connection.sh`.

Runs IPv6 route/egress verification, concurrent IPv4 baseline/tunnel/VM/proxy
probes, Proton catalog and GeoIP identification, and immediate fail-closed leak
shutdown while tracking child process groups so SIGTERM/SIGINT/SIGHUP cleanly
reap all descendant workers.
"""

from __future__ import annotations

import json
import os
import re
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack.catalog import proton_server, resolve_proton_catalog_path
from gluetun_stack.constants import PROJECT_NAME
from gluetun_stack.dotenv import dotenv_value
from gluetun_stack.errors import CatalogError, CommandTimeout
from gluetun_stack.monitor_state import save_container_log
from gluetun_stack.netns import (
    canonical_ipv4,
    canonical_ipv6,
    ipv6_global_routes,
    is_safe_https_echo_url,
)
from gluetun_stack.runtime import (
    clean_routing_env,
    verified_engine_command,
)
from gluetun_stack.text_sanitize import annotate_benign_container_log_line
from gluetun_stack.vpn_proxy import curl_proxy_config

if TYPE_CHECKING:
    from collections.abc import Sequence

    from gluetun_stack.checker import CheckerSession

_SAFE_CID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
_PROJECT_LABEL_KEYS: tuple[str, ...] = (
    "com.docker.compose.project",
    "io.podman.compose.project",
)


class CheckerExit(Exception):
    """Internal control-flow exception carrying a documented checker exit code."""

    def __init__(self, code: int) -> None:
        super().__init__(str(code))
        self.code = code


class CheckerSignal(BaseException):
    """Internal control-flow exception raised on SIGTERM/SIGINT/SIGHUP."""

    def __init__(self, signum: int) -> None:
        super().__init__(str(signum))
        self.signum = signum


class ProcessGroupTracker:
    """Track active child process groups so signals cleanly reap all descendants."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pgids: set[int] = set()
        self._pgids_snapshot: tuple[int, ...] = ()
        self.cancelled = threading.Event()
        self.signal_number: int | None = None

    def register(self, pgid: int) -> bool:
        """Register a child PGID; returns False if shutdown is already active."""
        with self._lock:
            if self.cancelled.is_set():
                return False
            self._pgids.add(pgid)
            self._pgids_snapshot = tuple(self._pgids)
            return True

    def unregister(self, pgid: int) -> None:
        """Remove a completed child PGID from active tracking."""
        with self._lock:
            self._pgids.discard(pgid)
            self._pgids_snapshot = tuple(self._pgids)

    def kill_all_signal_safe(self, signum: int) -> None:
        """Lock-free signal-handler cleanup of tracked child process groups."""
        if self.signal_number is None:
            self.signal_number = signum
        self.cancelled.set()
        for pgid in self._pgids_snapshot:
            with suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(pgid, signal.SIGKILL)

    def kill_all(self, signum: int | None = None) -> None:
        """Immediately terminate all tracked child process groups."""
        with self._lock:
            if signum is not None and self.signal_number is None:
                self.signal_number = signum
            self.cancelled.set()
            pgids = list(self._pgids)
        for pgid in pgids:
            with suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(pgid, signal.SIGKILL)


def run_tracked_bounded(
    tracker: ProcessGroupTracker,
    command: Sequence[str],
    seconds: float,
    byte_limit: int,
    *,
    env: dict[str, str] | None = None,
    stderr: int | None = None,
    stdin_bytes: bytes | None = None,
) -> tuple[int, bytes]:
    """Run a child in its own process group with time/size bounds and signal cleanup."""
    if tracker.cancelled.is_set():
        sig = tracker.signal_number or signal.SIGTERM
        return 128 + sig, b""
    deadline = time.monotonic() + seconds
    process: subprocess.Popen[bytes] | None = None
    completed = False
    registered = False
    try:
        process = subprocess.Popen(  # noqa: S603
            list(command),
            stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=stderr,
            env=env,
            start_new_session=True,
        )
        registered = tracker.register(process.pid)
        if not registered:
            with suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(process.pid, signal.SIGKILL)
            with suppress(OSError, subprocess.TimeoutExpired):
                process.wait(timeout=2)
            sig = tracker.signal_number or signal.SIGTERM
            return 128 + sig, b""

        if stdin_bytes is not None and process.stdin is not None:
            try:
                process.stdin.write(stdin_bytes)
                process.stdin.close()
            except BrokenPipeError:
                with suppress(OSError):
                    process.stdin.close()

        if process.stdout is None:
            raise OSError("could not capture command output")
        descriptor = process.stdout.fileno()
        output = bytearray()
        while True:
            if tracker.cancelled.is_set():
                sig = tracker.signal_number or signal.SIGTERM
                return 128 + sig, b""
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CommandTimeout(seconds)
            readable, _, _ = select.select([descriptor], [], [], min(remaining, 0.2))
            if not readable:
                continue
            chunk = os.read(descriptor, min(65536, byte_limit + 1 - len(output)))
            if not chunk:
                break
            output.extend(chunk)
            if len(output) > byte_limit:
                raise ValueError(f"command output exceeds {byte_limit} bytes")

        while True:
            if tracker.cancelled.is_set():
                sig = tracker.signal_number or signal.SIGTERM
                return 128 + sig, b""
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CommandTimeout(seconds)
            try:
                status = process.wait(timeout=min(remaining, 0.2))
                break
            except subprocess.TimeoutExpired:
                continue
        completed = True
        if status == 0 and b"\0" in output:
            raise ValueError("command output contains a NUL byte")
        return (128 + abs(status) if status < 0 else status), bytes(output)
    finally:
        if process is not None:
            if not completed:
                with suppress(ProcessLookupError, PermissionError, OSError):
                    os.killpg(process.pid, signal.SIGKILL)
                with suppress(OSError, subprocess.TimeoutExpired):
                    process.wait(timeout=5)
            if process.stdout is not None:
                with suppress(OSError):
                    process.stdout.close()
            if process.stdin is not None:
                with suppress(OSError):
                    process.stdin.close()
            if registered:
                tracker.unregister(process.pid)


def emergency_engine(
    session: CheckerSession,
    args: Sequence[str],
    *,
    stderr: int | None = None,
    ignore_cancelled: bool = False,
) -> tuple[int, bytes]:
    """Run an engine command pinned to the original verified local endpoint."""
    engine = session.engine
    endpoint = session.endpoint
    tracker = ProcessGroupTracker() if ignore_cancelled else session.tracker
    if engine == "docker" and endpoint.startswith("unix://"):
        cmd = ["docker", "--host", endpoint, *args]
    elif engine == "podman" and endpoint.startswith("unix://"):
        cmd = ["podman", "--url", endpoint, *args]
    elif engine == "podman" and endpoint.startswith("ssh://"):
        if not session.identity:
            status, verified_cmd = verified_engine_command(
                engine,
                session.name,
                endpoint,
                args,
                access=session.make_access(ignore_cancelled=ignore_cancelled),
            )
            if status != 0:
                return status, b""
            cmd = verified_cmd
        else:
            cmd = [
                "podman",
                "--url",
                endpoint,
                "--identity",
                session.identity,
                *args,
            ]
    else:
        print(
            "Runtime: no verified local endpoint for emergency operation",
            file=sys.stderr,
        )
        return 2, b""
    try:
        return run_tracked_bounded(
            tracker,
            cmd,
            5.0,
            65536,
            env=clean_routing_env(),
            stderr=stderr,
        )
    except (CommandTimeout, OSError, ValueError):
        return 2, b""


def cleanup_vm_cidfile(session: CheckerSession, vm_cidfile: Path) -> None:
    """Force-remove a throwaway VM probe container if its cidfile was written."""
    if not vm_cidfile.is_file() or not session.engine:
        return
    try:
        cid = vm_cidfile.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return
    if _SAFE_CID_RE.fullmatch(cid):
        emergency_engine(
            session,
            ["rm", "-f", cid],
            stderr=subprocess.DEVNULL,
            ignore_cancelled=True,
        )


def emergency_shutdown(session: CheckerSession, leak_reason: str) -> None:
    """Stop every project service immediately on a confirmed leak (exits 3 or 4)."""
    print(f"LEAK: {leak_reason}", file=sys.stderr)
    print("Stopping every service in this Compose project...", file=sys.stderr)
    stop_ids = [
        cid
        for cid in (
            session.proxy_id,
            session.qbt_id,
            session.sync_id,
            session.gluetun_id,
        )
        if cid
    ]
    leak_stop_status = 0
    if stop_ids:
        rc, _ = emergency_engine(
            session, ["stop", "-t", "0", *stop_ids], stderr=subprocess.DEVNULL
        )
        if rc != 0:
            rc, _ = emergency_engine(
                session, ["stop", "-t", "0", *stop_ids], stderr=subprocess.DEVNULL
            )
        leak_stop_status = rc
    # Recorded only now: nothing may delay the stop above.
    session.record_result("LEAK", leak_reason)
    if leak_stop_status != 0:
        print(
            "FAIL: could not stop every container; "
            "run ./stop-stack.sh --timeout 0 now",
            file=sys.stderr,
        )
        raise CheckerExit(4)

    if session.proxy_id:
        print(
            "STOPPED: vpn-proxy, qBittorrent, the tracker synchronizer, and Gluetun",
            file=sys.stderr,
        )
    else:
        print(
            "STOPPED: qBittorrent, the tracker synchronizer, and Gluetun",
            file=sys.stderr,
        )

    if session.gluetun_id:
        _, full_logs = session.engine_bounded(
            5.0,
            262144,
            ["logs", "--tail", "300", session.gluetun_id],
            stderr=subprocess.STDOUT,
        )
        with suppress(OSError, ValueError):
            save_container_log(
                session.state_dir, full_logs.decode("utf-8", errors="replace")
            )
        tail_rc, tail_raw = session.engine_bounded(
            5.0,
            16384,
            ["logs", "--tail", "20", session.gluetun_id],
            stderr=subprocess.DEVNULL,
        )
        if tail_rc == 0 and tail_raw:
            sanitized = "\n".join(
                annotate_benign_container_log_line(line)
                for line in tail_raw.decode("utf-8", errors="replace").splitlines()
            ).strip()
            if sanitized:
                print(
                    f"Last Gluetun logs before removal:\n{sanitized}",
                    file=sys.stderr,
                )

    down_rc, _ = session.compose_bounded(
        15.0,
        65536,
        ["down", "--timeout", "0", "--remove-orphans"],
        suppress_stderr=True,
    )
    if down_rc != 0:
        print(
            "WARN: the containers are stopped but Compose removal did not complete",
            file=sys.stderr,
        )

    for label in _PROJECT_LABEL_KEYS:
        rc, running_raw = emergency_engine(
            session,
            [
                "ps",
                "-q",
                "--filter",
                f"label={label}={PROJECT_NAME}",
                "--filter",
                "status=running",
            ],
            stderr=subprocess.DEVNULL,
        )
        if rc != 0:
            print(
                "FAIL: could not verify whether project containers are still running; "
                "run ./stop-stack.sh --timeout 0 now",
                file=sys.stderr,
            )
            raise CheckerExit(4)
        if running_raw.decode("utf-8", errors="replace").strip():
            print(
                "FAIL: running project containers remain after emergency stop; "
                "run ./stop-stack.sh --timeout 0 now",
                file=sys.stderr,
            )
            raise CheckerExit(4)
    raise CheckerExit(3)


def _require_https_url(session: CheckerSession, var_name: str, url: str) -> None:
    if not is_safe_https_echo_url(url):
        session.unknown(
            f"{var_name} must be an https:// URL pointing to a public host; "
            "the public-IP comparison was not made"
        )


def _read_url_setting(
    session: CheckerSession, var_name: str, default_value: str
) -> str:
    if var_name in os.environ:
        value = os.environ[var_name]
    else:
        env_path = session.state_dir / ".env"
        if not env_path.exists() and not env_path.is_symlink():
            value = default_value
        else:
            try:
                found = dotenv_value(env_path, var_name)
            except (OSError, ValueError):
                session.unknown(f"could not read {var_name} configuration")
                return ""
            value = default_value if found is None else found
    if not value:
        session.unknown(f"{var_name} is explicitly empty")
    _require_https_url(session, var_name, value)
    return value


def check_ipv6_egress(session: CheckerSession) -> None:
    """Verify no global IPv6 route exists, or probe and stop on IPv6 leak."""
    ipv6_check_url = os.environ.get("IPV6_CHECK_URL", "https://api6.ipify.org")
    if ipv6_check_url:
        _require_https_url(session, "IPV6_CHECK_URL", ipv6_check_url)

    rc, raw_routes = session.engine_bounded(
        10.0,
        65536,
        ["exec", session.gluetun_id, "ip", "-6", "route", "show", "table", "all"],
        stderr=subprocess.DEVNULL,
    )
    if rc != 0:
        session.unknown(
            "could not inspect the namespace's IPv6 routes; "
            "IPv6 egress was not checked"
        )
    try:
        global_routes = ipv6_global_routes(raw_routes.decode("utf-8", errors="replace"))
    except ValueError:
        session.unknown(
            "could not interpret the namespace's IPv6 routes; "
            "IPv6 egress was not checked"
        )
        return

    if not global_routes:
        session.pass_msg("the namespace has no IPv6 route to the global internet")
        if not ipv6_check_url:
            session.report(
                "SKIP", "IPv6 egress check disabled by an empty IPV6_CHECK_URL"
            )
        return

    print(
        "NOTE: the namespace has IPv6 routes covering global unicast or NAT64 space:\n"
        + "\n".join(global_routes),
        file=sys.stderr,
    )
    if not ipv6_check_url:
        session.unknown(
            "IPV6_CHECK_URL is empty despite an IPv6 route to the global internet; "
            "IPv6 egress was not checked"
        )

    probe_rc, ipv6_raw = session.namespace_wget(
        20, 64, ["-6", "-T", "15", ipv6_check_url], suppress_stderr=True
    )
    if probe_rc != 0:
        session.unknown(
            f"could not reach {ipv6_check_url} despite an IPv6 route to the global "
            "internet; IPv6 egress was not checked"
        )
    ipv6_exit = canonical_ipv6(ipv6_raw.decode("utf-8", errors="replace"))
    if ipv6_exit is not None:
        if session.show_ips:
            emergency_shutdown(
                session,
                f"the namespace reached the IPv6 internet outside the tunnel "
                f"({ipv6_exit})",
            )
        else:
            emergency_shutdown(
                session,
                "the namespace reached the IPv6 internet outside the tunnel",
            )
    session.unknown(
        f"{ipv6_check_url} returned an unexpected body; IPv6 egress was not checked"
    )


def _country_is_configured(configured_countries: str, country: str) -> bool:
    return any(
        item.strip() == country for item in configured_countries.split(",") if item
    )


def _run_geoip_lookup(
    session: CheckerSession, db_path: Path, vpn_ip: str
) -> tuple[bool, str]:
    try:
        rc, raw = run_tracked_bounded(
            session.tracker,
            [
                sys.executable,
                "-S",
                str(session.code_dir / "lib/geoip-lookup.py"),
                "--label-and-json",
                "--",
                str(db_path),
                vpn_ip,
            ],
            10.0,
            65536,
            stderr=subprocess.STDOUT,
        )
    except (CommandTimeout, OSError, ValueError) as exc:
        return False, str(exc)
    return rc == 0, raw.decode("utf-8", errors="replace")


def check_ipv4_egress(session: CheckerSession) -> None:
    """Run all IPv4 egress legs concurrently and evaluate leak verdicts in order."""
    ip_check_url = _read_url_setting(session, "IP_CHECK_URL", "https://api.ipify.org")
    host_ip_check_url = _read_url_setting(session, "HOST_IP_CHECK_URL", ip_check_url)

    engine_problem = ""
    gluetun_image = ""
    img_rc, img_raw = session.engine_bounded(
        10.0,
        65536,
        ["inspect", "--format", "{{.Image}}", session.gluetun_id],
        stderr=subprocess.DEVNULL,
    )
    if img_rc != 0:
        engine_problem = "could not identify Gluetun's image"
    else:
        gluetun_image = img_raw.decode("utf-8", errors="replace").strip()
        if not gluetun_image or gluetun_image.startswith("-"):
            engine_problem = "Gluetun reported an invalid image"

    proxy_problem = ""
    socks5_problem = ""
    proxy_curl_cfg = ""
    socks5_curl_cfg = ""
    check_proxy = session.proxy_enabled and session.proxy_running
    if check_proxy:
        if not session.curl_available:
            proxy_problem = (
                "curl is not installed; the shared VPN proxy egress check was not made"
            )
        else:
            try:
                proxy_curl_cfg = curl_proxy_config(
                    session.state_dir, session.proxy_port, scheme="http"
                )
            except (OSError, ValueError):
                proxy_problem = (
                    "could not load shared VPN proxy credentials; "
                    "proxy egress was not checked"
                )
        if session.socks5_enabled:
            if not session.curl_available:
                socks5_problem = (
                    "curl is not installed; the SOCKS5h egress check was not made"
                )
            else:
                try:
                    socks5_curl_cfg = curl_proxy_config(
                        session.state_dir, session.socks5_port, scheme="socks5h"
                    )
                except (OSError, ValueError):
                    socks5_problem = (
                        "could not load SOCKS5h proxy credentials; "
                        "SOCKS5h egress was not checked"
                    )

    try:
        egress_tmp = Path(
            tempfile.mkdtemp(
                prefix="gluetun-egress-", dir=os.environ.get("TMPDIR") or None
            )
        )
    except OSError:
        session.unknown("could not create a temporary checker state directory")
        return
    vm_cidfile = egress_tmp / "vm.cid"
    session.active_vm_cidfile = vm_cidfile

    def _leg_host() -> tuple[int, bytes]:
        curl_bin = session.curl_bin
        if curl_bin is None:
            return 2, b""
        try:
            return run_tracked_bounded(
                session.tracker,
                [
                    curl_bin,
                    "--disable",
                    "--noproxy",
                    "*",
                    "-4",
                    "-fsS",
                    "--proto",
                    "=https",
                    "--proto-redir",
                    "=https",
                    "--connect-timeout",
                    "10",
                    "--max-time",
                    "20",
                    "-g",
                    "--",
                    host_ip_check_url,
                ],
                22.0,
                64,
                stderr=subprocess.DEVNULL,
            )
        except (CommandTimeout, OSError, ValueError):
            return 2, b""

    def _leg_vpn() -> tuple[int, bytes]:
        return session.engine_bounded(
            30.0,
            64,
            [
                "exec",
                session.gluetun_id,
                "timeout",
                "-k",
                "2",
                "25",
                "wget",
                "--no-config",
                "--no-proxy",
                "--no-hsts",
                "-t",
                "1",
                "--max-redirect=0",
                "-qO-",
                "-4",
                "-T",
                "20",
                ip_check_url,
            ],
            stderr=subprocess.DEVNULL,
        )

    def _leg_vm() -> tuple[int, bytes]:
        return session.engine_bounded(
            30.0,
            64,
            [
                "run",
                "--rm",
                "--init",
                "--cidfile",
                str(vm_cidfile),
                "--pull=never",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--read-only",
                "--user",
                "65534:65534",
                "--entrypoint",
                "timeout",
                gluetun_image,
                "-k",
                "2",
                "25",
                "wget",
                "--no-config",
                "--no-proxy",
                "-4",
                "-t",
                "1",
                "--max-redirect=0",
                "--no-hsts",
                "-T",
                "20",
                "-qO-",
                host_ip_check_url,
            ],
            stderr=subprocess.DEVNULL,
        )

    def _leg_curl_proxy(cfg: str) -> tuple[int, bytes]:
        curl_bin = session.curl_bin
        if curl_bin is None:
            return 2, b""
        try:
            return run_tracked_bounded(
                session.tracker,
                [
                    curl_bin,
                    "--disable",
                    "--noproxy",
                    "",
                    "--config",
                    "-",
                    "-4",
                    "-fsS",
                    "--proto",
                    "=https",
                    "--proto-redir",
                    "=https",
                    "--max-redirs",
                    "0",
                    "--connect-timeout",
                    "10",
                    "--max-time",
                    "20",
                    "-g",
                    "--",
                    ip_check_url,
                ],
                27.0,
                64,
                stderr=subprocess.DEVNULL,
                stdin_bytes=cfg.encode("utf-8"),
            )
        except (CommandTimeout, OSError, ValueError):
            return 2, b""

    pool = ThreadPoolExecutor(max_workers=5)
    try:
        host_fut: Future[tuple[int, bytes]] | None = (
            pool.submit(_leg_host) if session.curl_available else None
        )
        vpn_fut: Future[tuple[int, bytes]] = pool.submit(_leg_vpn)
        vm_fut: Future[tuple[int, bytes]] | None = (
            pool.submit(_leg_vm) if not engine_problem else None
        )
        proxy_fut: Future[tuple[int, bytes]] | None = (
            pool.submit(_leg_curl_proxy, proxy_curl_cfg)
            if (check_proxy and not proxy_problem)
            else None
        )
        socks5_fut: Future[tuple[int, bytes]] | None = (
            pool.submit(_leg_curl_proxy, socks5_curl_cfg)
            if (check_proxy and session.socks5_enabled and not socks5_problem)
            else None
        )

        host_unknown = False
        host_ip = ""
        if host_fut is None:
            session.report(
                "UNKNOWN",
                "curl is not installed; the host public-IP comparison was not made",
            )
            host_unknown = True
        else:
            h_rc, h_raw = host_fut.result()
            if h_rc != 0:
                session.report(
                    "UNKNOWN",
                    "could not complete the IPv4 request from the Mac; "
                    "the host public-IP comparison was not made",
                )
                host_unknown = True
            else:
                parsed_host = canonical_ipv4(h_raw.decode("utf-8", errors="replace"))
                if parsed_host is None:
                    session.report(
                        "UNKNOWN",
                        f"{host_ip_check_url} did not answer the Mac with an "
                        "unambiguous IPv4 address; the host public-IP comparison "
                        "was not made",
                    )
                    host_unknown = True
                else:
                    host_ip = parsed_host

        vpn_unknown = False
        vpn_ip = ""
        v_rc, v_raw = vpn_fut.result()
        vpn_blocked = v_rc != 0
        if v_rc != 0:
            session.report(
                "UNKNOWN",
                "could not complete the IPv4 request through Gluetun; "
                "the public-IP comparison was not made",
            )
            vpn_unknown = True
        else:
            parsed_vpn = canonical_ipv4(v_raw.decode("utf-8", errors="replace"))
            if parsed_vpn is None:
                session.report(
                    "UNKNOWN",
                    f"{ip_check_url} answered Gluetun with an ambiguous or non-IPv4 "
                    "address; the public-IP comparison was not made",
                )
                vpn_unknown = True
            else:
                vpn_ip = parsed_vpn

        if not host_unknown and not vpn_unknown:
            if host_ip == vpn_ip:
                msg = (
                    f"the VPN exit address equals the Mac's public address ({vpn_ip})"
                    if session.show_ips
                    else "the VPN exit address equals the Mac's public address"
                )
                emergency_shutdown(session, msg)
            session.pass_msg(
                "DNS and HTTPS work through Gluetun and the VPN exit differs "
                "from the host"
            )

        engine_unknown = False
        engine_ip = ""
        if engine_problem:
            session.report(
                "UNKNOWN",
                f"{engine_problem}; the container VM's own public address "
                "was not compared",
            )
            engine_unknown = True
        elif vm_fut is not None:
            vm_rc, vm_raw = vm_fut.result()
            if vm_rc != 0:
                cleanup_vm_cidfile(session, vm_cidfile)
                session.report(
                    "UNKNOWN",
                    "could not complete the IPv4 request from the container VM "
                    "outside the tunnel; its own public address was not compared",
                )
                engine_unknown = True
            else:
                parsed_vm = canonical_ipv4(vm_raw.decode("utf-8", errors="replace"))
                if parsed_vm is None:
                    session.report(
                        "UNKNOWN",
                        f"{host_ip_check_url} did not answer the container VM with an "
                        "unambiguous IPv4 address; its own public address "
                        "was not compared",
                    )
                    engine_unknown = True
                else:
                    engine_ip = parsed_vm
            vm_cidfile.unlink(missing_ok=True)

        if not engine_unknown and not vpn_unknown:
            if engine_ip == vpn_ip:
                msg = (
                    "the VPN exit address equals the container VM's own public "
                    f"address ({vpn_ip})"
                    if session.show_ips
                    else "the VPN exit address equals the container VM's own "
                    "public address"
                )
                emergency_shutdown(session, msg)
            session.pass_msg(
                "the VPN exit also differs from the container VM's own public address"
            )

        proxy_egress_failed = False
        proxy_egress_unknown = False
        proxy_egress_ok = 0
        socks5_egress_ok = 0
        proxy_blocked = False
        socks5_blocked = False
        if check_proxy:
            if proxy_problem:
                session.report("UNKNOWN", proxy_problem)
                proxy_egress_unknown = True
            elif proxy_fut is not None:
                p_rc, p_raw = proxy_fut.result()
                proxy_blocked = p_rc != 0
                if p_rc != 0:
                    session.report(
                        "UNKNOWN",
                        "could not complete the HTTPS IPv4 request through the "
                        "shared VPN proxy",
                    )
                    proxy_egress_unknown = True
                else:
                    proxy_ip = canonical_ipv4(p_raw.decode("utf-8", errors="replace"))
                    if proxy_ip is None:
                        session.report(
                            "UNKNOWN",
                            f"{ip_check_url} did not answer through the shared VPN "
                            "proxy with an unambiguous IPv4 address",
                        )
                        proxy_egress_unknown = True
                    else:
                        if not host_unknown and proxy_ip == host_ip:
                            msg = (
                                "the shared VPN proxy exit address equals the Mac's "
                                f"public address ({proxy_ip})"
                                if session.show_ips
                                else "the shared VPN proxy exit address equals the "
                                "Mac's public address"
                            )
                            emergency_shutdown(session, msg)
                        if not engine_unknown and proxy_ip == engine_ip:
                            msg = (
                                "the shared VPN proxy exit address equals the "
                                f"container VM's own public address ({proxy_ip})"
                                if session.show_ips
                                else "the shared VPN proxy exit address equals the "
                                "container VM's own public address"
                            )
                            emergency_shutdown(session, msg)
                        if not vpn_unknown:
                            if proxy_ip != vpn_ip:
                                session.report(
                                    "FAIL",
                                    "the shared VPN proxy exited via a different "
                                    "public address than Gluetun",
                                )
                                proxy_egress_failed = True
                            else:
                                proxy_egress_ok = 1
                                session.pass_msg(
                                    "the shared VPN proxy routes HTTPS traffic through "
                                    "Gluetun's VPN exit"
                                )

            if session.socks5_enabled:
                if socks5_problem:
                    session.report("UNKNOWN", socks5_problem)
                    proxy_egress_unknown = True
                elif socks5_fut is not None:
                    s_rc, s_raw = socks5_fut.result()
                    socks5_blocked = s_rc != 0
                    if s_rc != 0:
                        session.report(
                            "UNKNOWN",
                            "could not complete the HTTPS IPv4 request through the "
                            "SOCKS5h listener",
                        )
                        proxy_egress_unknown = True
                    else:
                        socks5_ip = canonical_ipv4(
                            s_raw.decode("utf-8", errors="replace")
                        )
                        if socks5_ip is None:
                            session.report(
                                "UNKNOWN",
                                f"{ip_check_url} did not answer through the SOCKS5h "
                                "listener with an unambiguous IPv4 address",
                            )
                            proxy_egress_unknown = True
                        else:
                            if not host_unknown and socks5_ip == host_ip:
                                msg = (
                                    "the SOCKS5h exit address equals the Mac's "
                                    f"public address ({socks5_ip})"
                                    if session.show_ips
                                    else "the SOCKS5h exit address equals the "
                                    "Mac's public address"
                                )
                                emergency_shutdown(session, msg)
                            if not engine_unknown and socks5_ip == engine_ip:
                                msg = (
                                    "the SOCKS5h exit address equals the container "
                                    f"VM's own public address ({socks5_ip})"
                                    if session.show_ips
                                    else "the SOCKS5h exit address equals the "
                                    "container VM's own public address"
                                )
                                emergency_shutdown(session, msg)
                            if not vpn_unknown:
                                if socks5_ip != vpn_ip:
                                    session.report(
                                        "FAIL",
                                        "the SOCKS5h listener exited via a different "
                                        "public address than Gluetun",
                                    )
                                    proxy_egress_failed = True
                                else:
                                    socks5_egress_ok = 1
                                    session.pass_msg(
                                        "the SOCKS5h listener routes HTTPS traffic "
                                        "through Gluetun's VPN exit"
                                    )

        session.vpn_egress_blocked = vpn_blocked and (
            not check_proxy
            or (proxy_blocked and (not session.socks5_enabled or socks5_blocked))
        )
        if proxy_egress_failed:
            raise CheckerExit(1)
        if host_unknown or vpn_unknown or engine_unknown or proxy_egress_unknown:
            raise CheckerExit(2)

        proton_country = ""
        proton_server_name = ""
        catalog_path = Path(
            os.environ.get("PROTON_CATALOG_PATH") or "state/servers.json"
        )
        resolved_catalog = resolve_proton_catalog_path(catalog_path)
        if resolved_catalog.is_file() and os.access(resolved_catalog, os.R_OK):
            try:
                match = proton_server(catalog_path, vpn_ip)
            except (OSError, ValueError, CatalogError):
                print(
                    f"NOTE: {resolved_catalog} could not be read, "
                    "so the exit address was not identified"
                )
            else:
                if match is None:
                    print(
                        f"NOTE: {resolved_catalog} does not list the exit address, "
                        "which is expected when the exit differs from the address "
                        "Gluetun connects to"
                    )
                else:
                    proton_country, proton_server_name = match
                    session.pass_msg(
                        f"the exit address is Proton server "
                        f"{proton_server_name or '(unnamed)'} in "
                        f"{proton_country or '(no country)'}"
                    )

        if proton_country and session.configured_countries:
            if _country_is_configured(session.configured_countries, proton_country):
                session.pass_msg(
                    "the exit server's country is one of the configured "
                    "SERVER_COUNTRIES"
                )
            elif session.detected_vpn_mode == "secure-core":
                print(
                    f"NOTE: the matched server is in {proton_country}, outside "
                    "SERVER_COUNTRIES — expected in Secure Core, where the match "
                    "is the entry hop",
                    file=sys.stderr,
                )
            else:
                session.report(
                    "WARN",
                    f"the exit server is in {proton_country}, which is not in "
                    f"SERVER_COUNTRIES ({session.configured_countries})",
                )

        print(f"\nVPN exit IP:       {vpn_ip}")
        if proton_server_name:
            print(f"Proton server:     {proton_server_name} ({proton_country})")

        geoip_country = ""
        geoip_city = ""
        geoip_db_path = Path(
            os.environ.get("GEOIP_DB_PATH") or "geoip/dbip-city-lite.mmdb"
        )
        if not (geoip_db_path.is_file() and os.access(geoip_db_path, os.R_OK)):
            print(
                "Approx. location:  unavailable (no database; run ./update-geoip.sh)"
            )
        else:
            ok_geo, geo_out = _run_geoip_lookup(session, geoip_db_path, vpn_ip)
            if ok_geo:
                geo_lines = geo_out.splitlines()
                vpn_location = geo_lines[0] if len(geo_lines) > 0 else ""
                geoip_json = geo_lines[1] if len(geo_lines) > 1 else ""
                if geoip_json:
                    try:
                        geoip_obj = json.loads(geoip_json)
                    except ValueError:
                        geoip_obj = {}
                    if isinstance(geoip_obj, dict):
                        geoip_country = str(geoip_obj.get("country", ""))
                        geoip_city = str(geoip_obj.get("city", ""))
                print(f"Approx. location:  {vpn_location} (DB-IP Lite)")
            else:
                print(f"Approx. location:  unavailable ({geo_out.strip()})")

        session.ipv4_fragment = {
            "exit_ip": vpn_ip,
            "proton_country": proton_country,
            "proton_server_name": proton_server_name,
            "geoip_country": geoip_country,
            "geoip_city": geoip_city,
            "proxy_reachable": str(proxy_egress_ok),
            "socks5_reachable": str(socks5_egress_ok),
        }
        if session.show_ips:
            print(f"Mac IP (no VPN):   {host_ip}")
            print(f"VM IP (no VPN):    {engine_ip}")
    finally:
        # Cancel any still-running background legs if an early leak/fail exited.
        session.tracker.kill_all()
        pool.shutdown(wait=True, cancel_futures=True)
        cleanup_vm_cidfile(session, vm_cidfile)
        session.active_vm_cidfile = None
        with suppress(OSError):
            for child in egress_tmp.iterdir():
                child.unlink(missing_ok=True)
            egress_tmp.rmdir()
