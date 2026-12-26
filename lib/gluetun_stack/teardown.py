"""Single-process implementation for `stop-stack.sh`.

Consolidates lifecycle locking, runtime resolution/preflight, monitor shutdown,
ordered container stopping, Gluetun log preservation, Compose removal with
label-based fallback sweeps, post-teardown verification (containers, networks,
and published loopback ports), journaling, and leak-stop confirmation into one
Python process.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack.compose import (
    load_dotenv_raw_optional,
    resolve_socks5_config,
    resolve_stack_topology,
    resolve_tracker_mode,
    resolve_wireguard_mtu,
)
from gluetun_stack.compose_cli import hold_lifecycle_guard, runtime_preflight
from gluetun_stack.constants import PROJECT_NAME
from gluetun_stack.errors import CommandTimeout
from gluetun_stack.host_paths import resolve_state_dir
from gluetun_stack.journal import append_event
from gluetun_stack.monitor_state import (
    CHECKER_COMMAND_MARKERS,
    find_process_holder,
    save_container_log,
)
from gluetun_stack.process import (
    install_signal_handlers,
    restore_signal_handlers,
    run_bounded,
    run_unbounded_group,
)
from gluetun_stack.runtime import (
    RUNTIME_NAME,
    clean_routing_env,
    prepare_compose_invocation,
    probe_compose_ready,
    resolve_runtime_init,
    runtime_error,
    verified_engine_command,
    verify_live_endpoint,
)
from gluetun_stack.status_report import confirm_leak_stopped
from gluetun_stack.text_sanitize import annotate_benign_container_log_line
from gluetun_stack.verb_args import strip_separator

if TYPE_CHECKING:
    from collections.abc import Sequence

WEBUI_ADDRESS = "127.0.0.1:8080"
ALL_SERVICES: tuple[str, ...] = ("vpn-proxy", "trackers-sync", "qbittorrent", "gluetun")
PROJECT_LABEL_KEYS: tuple[str, ...] = (
    "com.docker.compose.project",
    "io.podman.compose.project",
)
_TIMEOUT_RE = re.compile(r"^(?:0|[1-9][0-9]*)$")
_POSITIVE_INT_RE = re.compile(r"^[1-9][0-9]*$")


def _fail(message: str) -> int:
    print(f"FAIL: {message}", file=sys.stderr)
    return 1


def _pass(message: str) -> None:
    print(f"PASS: {message}")


def _warn(message: str) -> None:
    print(f"WARN: {message}", file=sys.stderr)


def _usage(prog: str, *, stream: object | None = None) -> None:
    target = sys.stdout if stream is None else stream
    print(
        f"Usage: {prog} [--timeout SECONDS] "
        "[--runtime docker --context NAME | --runtime podman [--connection NAME]]",
        file=target,  # type: ignore[arg-type]
    )
    print(
        "\nStop the stack and verify that nothing is left running. "
        "qBittorrent gets up to\n"
        "30 minutes to finish cleanly; --timeout 0 stops everything at once.\n",
        file=target,  # type: ignore[arg-type]
    )
    print(
        "  --timeout SECONDS  graceful window per service, overriding the\n"
        "                     stop_grace_period in compose.yaml",
        file=target,  # type: ignore[arg-type]
    )
    print(
        "  --runtime ...      only when .runtime.json is missing: the target the\n"
        "                     stack was started on; must match a saved record",
        file=target,  # type: ignore[arg-type]
    )
    print(
        "\nExit status: 0 stopped and verified, 2 stopped but a service did not exit\n"
        "cleanly, 1 not verified as stopped.",
        file=target,  # type: ignore[arg-type]
    )


def resolve_request_name(
    requested_runtime: str, requested_context: str, requested_connection: str
) -> tuple[int, str]:
    """Validate --runtime/--context/--connection and return (rc, target_name)."""
    if not requested_runtime:
        if requested_context or requested_connection:
            return (
                runtime_error("--context and --connection require --runtime"),
                "",
            )
        return 0, ""
    if requested_runtime == "docker":
        if not requested_context or requested_connection:
            return (
                runtime_error(
                    "Docker requires --context NAME and does not accept --connection"
                ),
                "",
            )
        name = requested_context
    elif requested_runtime == "podman":
        if requested_context:
            return runtime_error("Podman does not accept --context"), ""
        name = requested_connection or "podman-machine-default"
    else:
        return runtime_error("--runtime must be podman or docker"), ""
    if RUNTIME_NAME.fullmatch(name) is None:
        return runtime_error("invalid runtime target name"), ""
    return 0, name


def _sleep_one_second() -> None:
    """Sleep 1s, honoring a test-installed fake `sleep` on PATH."""
    sleep_bin = shutil.which("sleep")
    if sleep_bin and sleep_bin not in ("/bin/sleep", "/usr/bin/sleep"):
        subprocess.run([sleep_bin, "1"], check=False)  # noqa: S603
    else:
        time.sleep(1)


class _StopSignal(BaseException):
    def __init__(self, signum: int) -> None:
        self.signum = signum


def _run_monitor_files(code_dir: Path, state_dir: Path, action: str) -> bool:
    script = code_dir / "lib/monitor-files.py"
    proc = subprocess.run(  # noqa: S603
        [sys.executable, "-S", str(script), str(state_dir / ".monitor"), action],
        check=False,
    )
    return proc.returncode == 0


def _monitor_holders(state_dir: Path) -> tuple[int | None, int | None]:
    lock_dir = state_dir / ".monitor/lock"
    mon_pid = find_process_holder(
        lock_dir / "pid", lock_dir / "started", "monitor-stack.sh"
    )
    chk_pid = find_process_holder(
        lock_dir / "checker-pid",
        lock_dir / "checker-started",
        CHECKER_COMMAND_MARKERS,
    )
    return mon_pid, chk_pid


def stop_monitor(code_dir: Path, state_dir: Path) -> bool:
    """Stop a verified monitor and orphaned checker before lifecycle mutations."""
    monitor_dir = state_dir / ".monitor"
    if monitor_dir.is_symlink():
        print("FAIL: monitor state must not be a symbolic link", file=sys.stderr)
        return False
    if not monitor_dir.is_dir():
        return True
    if not _run_monitor_files(code_dir, state_dir, "inspect-lock"):
        return False

    mon_pid, chk_pid = _monitor_holders(state_dir)
    caller_monitor = os.environ.get("STACK_MONITOR_PID", "")
    if mon_pid is not None and str(mon_pid) == caller_monitor:
        print(
            f"The stack monitor started this teardown (pid {mon_pid}); it stops itself"
        )
        return True

    pid_file = monitor_dir / "lock/pid"
    if mon_pid is not None:
        print(f"Stopping the stack monitor (pid {mon_pid})...")
        with suppress(OSError):
            os.kill(mon_pid, signal.SIGTERM)
    elif pid_file.exists() or pid_file.is_symlink():
        print(
            "WARN: .monitor/lock/pid does not name a running stack monitor; "
            "leaving it alone",
            file=sys.stderr,
        )

    if chk_pid is not None:
        with suppress(OSError):
            os.kill(chk_pid, signal.SIGTERM)

    sleep_bin = shutil.which("sleep")
    use_fake_sleep = bool(
        sleep_bin and sleep_bin not in ("/bin/sleep", "/usr/bin/sleep")
    )
    if use_fake_sleep:
        for _ in range(10):
            cur_mon, cur_chk = _monitor_holders(state_dir)
            if cur_mon is None and cur_chk is None:
                break
            _sleep_one_second()
    else:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            cur_mon, cur_chk = _monitor_holders(state_dir)
            if cur_mon is None and cur_chk is None:
                break
            time.sleep(0.05)

    cur_mon, cur_chk = _monitor_holders(state_dir)
    if cur_mon is not None or cur_chk is not None:
        if cur_mon is not None:
            with suppress(OSError):
                os.kill(cur_mon, signal.SIGKILL)
        if cur_chk is not None:
            with suppress(OSError):
                os.kill(cur_chk, signal.SIGKILL)
        if use_fake_sleep:
            _sleep_one_second()
        else:
            kill_deadline = time.monotonic() + 1.0
            while time.monotonic() < kill_deadline:
                cur_mon, cur_chk = _monitor_holders(state_dir)
                if cur_mon is None and cur_chk is None:
                    break
                time.sleep(0.05)

    cur_mon, cur_chk = _monitor_holders(state_dir)
    if cur_mon is not None or cur_chk is not None:
        print(
            "FAIL: could not stop the stack monitor and its active checker",
            file=sys.stderr,
        )
        return False

    if not _run_monitor_files(code_dir, state_dir, "clear-lock"):
        return False
    if mon_pid is not None:
        _pass("the stack monitor is stopped")
    return True


class _TeardownRunner:
    """State and verified engine/Compose operations for one stop invocation."""

    def __init__(
        self,
        *,
        code_dir: Path,
        state_dir: Path,
        engine: str,
        name: str,
        endpoint: str,
        stop_timeout: str,
    ) -> None:
        self.code_dir = code_dir
        self.state_dir = state_dir
        same_dir = code_dir.resolve() == state_dir.resolve()
        self.assets_dir = str(code_dir if same_dir else state_dir / "assets")
        self.env_file = state_dir / ".env"
        self.engine = engine
        self.name = name
        self.endpoint = endpoint
        self.stop_timeout = stop_timeout
        self.teardown_failed = False
        self.unclean_exit = False
        self.compose_usable = True
        self._compose_ready: tuple[str, bool, str] | None = None
        self.stack_profile = "full"
        self.stack_proxy_enabled = False
        self.stack_proxy_port = 8888
        self.stack_socks5_enabled = False
        self.stack_socks5_port = 1080
        self.stack_trackers_sync_enabled = True

    def check_failed(self, message: str) -> None:
        print(f"FAIL: {message}", file=sys.stderr)
        self.teardown_failed = True

    def unclean(self, message: str) -> None:
        print(f"WARN: {message}", file=sys.stderr)
        self.unclean_exit = True

    def _engine_bounded(
        self,
        seconds: float,
        byte_limit: int,
        args: Sequence[str],
        *,
        stderr: int | None = None,
    ) -> tuple[int, bytes]:
        status, cmd = verified_engine_command(
            self.engine, self.name, self.endpoint, args
        )
        if status != 0:
            return status, b""
        try:
            return run_bounded(
                cmd, seconds, byte_limit, env=clean_routing_env(), stderr=stderr
            )
        except (CommandTimeout, OSError, ValueError):
            return 2, b""

    def _engine_unbounded(self, args: Sequence[str]) -> int:
        status, cmd = verified_engine_command(
            self.engine, self.name, self.endpoint, args
        )
        if status != 0:
            return status
        try:
            rc, _ = run_unbounded_group(
                cmd, env=clean_routing_env(), suppress_stdout=True
            )
        except OSError:
            return 2
        return rc

    def _ensure_compose_ready(self) -> tuple[str, bool, str] | None:
        if self._compose_ready is not None:
            return self._compose_ready
        rc, provider, no_trunc, machine = probe_compose_ready(
            self.engine,
            self.name,
            self.endpoint,
            env_file=self.env_file if self.env_file.is_file() else None,
        )
        if rc != 0:
            return None
        self._compose_ready = (provider, no_trunc, machine)
        return self._compose_ready

    def _compose_bounded(
        self, args: Sequence[str], *, suppress_stderr: bool = False
    ) -> tuple[int, bytes]:
        ready = self._ensure_compose_ready()
        if ready is None:
            return 1, b""
        provider, _, machine = ready
        if verify_live_endpoint(self.engine, self.name, self.endpoint) != 0:
            return 2, b""
        try:
            prepared = prepare_compose_invocation(
                provider=provider,
                engine=self.engine,
                name=self.name,
                expected_endpoint=self.endpoint,
                podman_machine=machine,
                code_dir=self.code_dir,
                state_dir=self.state_dir,
                assets_dir=self.assets_dir,
                env_file=str(self.env_file),
                arguments=args,
                topology_environ=None,
            )
        except (OSError, ValueError):
            return 2, b""
        if prepared is None:
            return 2, b""
        cmd, env = prepared
        try:
            return run_bounded(
                cmd,
                15.0,
                262144,
                env=env,
                stderr=subprocess.DEVNULL if suppress_stderr else None,
            )
        except (CommandTimeout, OSError, ValueError):
            return 2, b""

    def _compose_unbounded(self, args: Sequence[str]) -> int:
        ready = self._ensure_compose_ready()
        if ready is None:
            return 1
        provider, _, machine = ready
        if verify_live_endpoint(self.engine, self.name, self.endpoint) != 0:
            return 2
        try:
            prepared = prepare_compose_invocation(
                provider=provider,
                engine=self.engine,
                name=self.name,
                expected_endpoint=self.endpoint,
                podman_machine=machine,
                code_dir=self.code_dir,
                state_dir=self.state_dir,
                assets_dir=self.assets_dir,
                env_file=str(self.env_file),
                arguments=args,
                topology_environ=None,
            )
        except (OSError, ValueError):
            return 2
        if prepared is None:
            return 2
        cmd, env = prepared
        try:
            rc, _ = run_unbounded_group(cmd, cwd=self.state_dir, env=env)
        except OSError:
            return 2
        return rc

    def compose_ids(self, *service: str) -> tuple[bool, list[str]]:
        rc, raw = self._compose_bounded(["ps", "-aq", *service], suppress_stderr=True)
        if rc != 0:
            return False, []
        lines = [
            line.strip()
            for line in raw.decode("utf-8", errors="replace").splitlines()
            if line.strip()
        ]
        return True, lines

    def labelled_service_containers(self, service: str) -> tuple[bool, list[str]]:
        found: set[str] = set()
        for key in PROJECT_LABEL_KEYS:
            prefix = key.removesuffix(".project")
            rc, raw = self._engine_bounded(
                10.0,
                262144,
                [
                    "ps",
                    "-a",
                    "--filter",
                    f"label={prefix}.project={PROJECT_NAME}",
                    "--filter",
                    f"label={prefix}.service={service}",
                    "--format",
                    "{{.ID}}",
                ],
                stderr=subprocess.DEVNULL,
            )
            if rc != 0:
                return False, []
            for line in raw.decode("utf-8", errors="replace").splitlines():
                if line.strip():
                    found.add(line.strip())
        return True, sorted(found)

    def labelled_containers(self) -> tuple[bool, list[str]]:
        found: set[str] = set()
        for key in PROJECT_LABEL_KEYS:
            rc, raw = self._engine_bounded(
                10.0,
                262144,
                [
                    "ps",
                    "-a",
                    "--filter",
                    f"label={key}={PROJECT_NAME}",
                    "--format",
                    "{{.ID}}",
                ],
                stderr=subprocess.DEVNULL,
            )
            if rc != 0:
                return False, []
            for line in raw.decode("utf-8", errors="replace").splitlines():
                if line.strip():
                    found.add(line.strip())
        return True, sorted(found)

    def labelled_networks(self) -> tuple[bool, list[str]]:
        found: set[str] = set()
        for key in PROJECT_LABEL_KEYS:
            rc, raw = self._engine_bounded(
                10.0,
                262144,
                [
                    "network",
                    "ls",
                    "--filter",
                    f"label={key}={PROJECT_NAME}",
                    "--format",
                    "{{.Name}}",
                ],
                stderr=subprocess.DEVNULL,
            )
            if rc != 0:
                return False, []
            for line in raw.decode("utf-8", errors="replace").splitlines():
                if line.strip():
                    found.add(line.strip())
        return True, sorted(found)

    def show_final_logs(self, service: str, cid: str) -> None:
        rc, raw = self._engine_bounded(
            5.0, 16384, ["logs", "--tail", "20", cid], stderr=subprocess.STDOUT
        )
        if rc != 0 or not raw:
            return
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            return
        sanitized = [
            annotate_benign_container_log_line(line) for line in text.splitlines()
        ]
        if not any(sanitized):
            return
        print(f"Last log lines from {service}:", file=sys.stderr)
        for line in sanitized:
            print(f"  {line}", file=sys.stderr)

    def stop_service(self, service: str, cid: str) -> None:
        rc, raw = self._engine_bounded(
            10.0,
            262144,
            [
                "inspect",
                "--format",
                "{{.State.Status}}|{{.State.ExitCode}}|{{.Config.StopTimeout}}",
                cid,
            ],
            stderr=subprocess.DEVNULL,
        )
        inspect_line = (
            raw.decode("utf-8", errors="replace").splitlines()[0]
            if rc == 0 and raw.strip()
            else "unknown||"
        )
        parts = inspect_line.split("|", 2)
        state = (parts[0] if len(parts) > 0 else "") or "unknown"
        initial_exit = parts[1] if len(parts) > 1 else ""
        detected_grace = parts[2] if len(parts) > 2 else ""

        if state in ("exited", "stopped", "created", "dead"):
            _pass(f"{service} was already stopped")
            if initial_exit not in ("", "0", "143"):
                self.show_final_logs(service, cid)
            return

        grace = self.stop_timeout
        if not grace:
            grace = (
                detected_grace
                if _POSITIVE_INT_RE.fullmatch(detected_grace)
                else "10"
            )

        print(f"Stopping {service} (up to {grace}s for a graceful exit)...")
        if grace == "0":
            stop_rc, _ = self._engine_bounded(10.0, 65536, ["stop", "-t", "0", cid])
        else:
            stop_rc = self._engine_unbounded(["stop", "-t", grace, cid])
        if stop_rc != 0:
            self.check_failed(
                f"could not stop {service}; retry with `./stop-stack.sh --timeout 0`"
            )
            return

        exit_rc, exit_raw = self._engine_bounded(
            10.0,
            262144,
            ["inspect", "--format", "{{.State.ExitCode}}", cid],
            stderr=subprocess.DEVNULL,
        )
        status = (
            exit_raw.decode("utf-8", errors="replace").strip() if exit_rc == 0 else ""
        )
        if status in ("0", "143"):
            _pass(f"{service} exited cleanly (status {status})")
        elif status == "137":
            message = f"{service} ignored SIGTERM for {grace}s and had to be killed"
            if service == "qbittorrent":
                message = f"{message}; its session state may not have been written"
            self.unclean(message)
            self.show_final_logs(service, cid)
        else:
            self.unclean(f"{service} exited with status {status or 'unknown'}")
            self.show_final_logs(service, cid)

    def save_gluetun_log(self, cid: str) -> None:
        _, raw = self._engine_bounded(
            5.0, 262144, ["logs", "--tail", "300", cid], stderr=subprocess.STDOUT
        )
        with suppress(OSError, ValueError):
            save_container_log(
                self.state_dir, raw.decode("utf-8", errors="replace")
            )

    def force_remove_container(self, fail_message: str, cid: str) -> None:
        rm_rc, _ = self._engine_bounded(
            10.0, 65536, ["rm", "--force", cid], stderr=subprocess.DEVNULL
        )
        if rm_rc != 0:
            insp_rc, _ = self._engine_bounded(
                10.0, 262144, ["inspect", cid], stderr=subprocess.DEVNULL
            )
            if insp_rc == 0:
                self.check_failed(fail_message)

    def remove_project(self) -> bool:
        down_args = ["down", "--remove-orphans"]
        if self.stop_timeout:
            down_args.extend(["--timeout", self.stop_timeout])
        if self.stop_timeout == "0":
            rc, _ = self._compose_bounded(down_args)
            return rc == 0
        return self._compose_unbounded(down_args) == 0

    def verify_containers_removed(self) -> None:
        remaining: list[str] = []
        if self.compose_usable:
            ok, remaining = self.compose_ids()
            if not ok:
                self.check_failed(
                    "Compose could not confirm the teardown; "
                    "inspect `./stack-compose.sh ps -a`"
                )
                remaining = []
        ok_labels, stragglers = self.labelled_containers()
        if not ok_labels:
            self.check_failed(
                "could not enumerate project-labelled containers; "
                "teardown is unverified"
            )
            return
        leftovers = sorted(set(remaining) | set(stragglers))
        if leftovers:
            self.check_failed(
                "containers from this project still exist; "
                "retry `./stop-stack.sh --timeout 0`"
            )
            for item in leftovers:
                print(f"  {item}", file=sys.stderr)
            return
        _pass("no container from this project remains")

    def verify_network_removed(self) -> None:
        ok, networks = self.labelled_networks()
        if not ok:
            self.check_failed(
                "could not enumerate project-labelled networks; teardown is unverified"
            )
            return
        if networks:
            _warn("this project's network was not removed")
            for net in networks:
                print(f"  {net}", file=sys.stderr)
            if any("gluetun-vpn-clients" in net for net in networks):
                print(
                    "NOTE: gluetun-vpn-clients is an internal-only network; external "
                    "containers still attached to it have no internet route while the "
                    "stack is down",
                    file=sys.stderr,
                )
            return
        _pass("the project network is gone")

    def verify_port_released(self, probe_address: str) -> None:
        curl_bin = shutil.which("curl")
        if not curl_bin:
            self.check_failed(
                f"curl is not installed, so {probe_address} could not be probed"
            )
            return
        probe_status = 0
        for attempt in range(1, 6):
            proc = subprocess.run(  # noqa: S603
                [
                    curl_bin,
                    "--disable",
                    "--noproxy",
                    "*",
                    "-s",
                    "-o",
                    "/dev/null",
                    "--connect-timeout",
                    "5",
                    "--max-time",
                    "5",
                    f"http://{probe_address}/",
                ],
                check=False,
            )
            probe_status = proc.returncode
            if probe_status == 7:
                _pass(f"nothing is listening on {probe_address}")
                return
            if probe_status in (0, 52, 56):
                if attempt >= 5:
                    break
                _sleep_one_second()
            else:
                self.check_failed(
                    f"could not probe {probe_address} (curl exit status {probe_status})"
                )
                return
        if probe_status == 0:
            self.check_failed(f"something still answers on {probe_address}")
        else:
            self.check_failed(
                f"could not probe {probe_address} (curl exit status {probe_status})"
            )

    def verify_published_ports_released(self) -> None:
        if self.stack_profile == "full":
            self.verify_port_released(WEBUI_ADDRESS)
        if self.stack_proxy_enabled:
            self.verify_port_released(f"127.0.0.1:{self.stack_proxy_port}")
            if self.stack_socks5_enabled:
                self.verify_port_released(f"127.0.0.1:{self.stack_socks5_port}")

    def resolve_services(self) -> list[str]:
        try:
            env_path = self.env_file if self.env_file.exists() else None
            raw_map = load_dotenv_raw_optional(env_path)
            profile, proxy_enabled, proxy_port = resolve_stack_topology(
                env_path, dotenv_raw=raw_map
            )
            socks5_enabled, socks5_port = resolve_socks5_config(
                env_path,
                proxy_enabled=proxy_enabled,
                proxy_port=proxy_port,
                dotenv_raw=raw_map,
            )
            tracker_mode = resolve_tracker_mode(env_path, dotenv_raw=raw_map)
            resolve_wireguard_mtu(env_path, dotenv_raw=raw_map)
        except (OSError, ValueError):
            _warn(
                "Compose could not render this project (check compose.yaml and .env); "
                "finding its containers by label instead"
            )
            self.compose_usable = False
            return list(ALL_SERVICES)

        self.stack_profile = profile
        self.stack_proxy_enabled = proxy_enabled
        self.stack_proxy_port = proxy_port
        self.stack_socks5_enabled = socks5_enabled
        self.stack_socks5_port = socks5_port
        self.stack_trackers_sync_enabled = (
            profile == "full" and tracker_mode == "public"
        )
        if profile == "vpn-only":
            return ["vpn-proxy", "gluetun"]
        ordered = ["gluetun"]
        ordered.insert(0, "qbittorrent")
        if self.stack_trackers_sync_enabled:
            ordered.insert(0, "trackers-sync")
        if proxy_enabled:
            ordered.insert(0, "vpn-proxy")
        return ordered

    def run(self) -> int:
        services = self.resolve_services()
        captured: list[tuple[str, str]] = []
        for service in services:
            ids: list[str] = []
            if self.compose_usable:
                ok_c, ids = self.compose_ids(service)
                if not ok_c:
                    _warn(
                        "Compose could not render this project (check compose.yaml "
                        "and .env); finding its containers by label instead"
                    )
                    self.compose_usable = False
            if not self.compose_usable:
                ok_l, ids = self.labelled_service_containers(service)
                if not ok_l:
                    return _fail(
                        "neither Compose nor the project labels could be read; "
                        "is the selected container runtime running?"
                    )
            if not ids:
                _pass(f"{service} has no container")
                continue
            for cid in ids:
                captured.append((service, cid))

        if self.compose_usable:
            extra_captured: list[tuple[str, str]] = []
            for extra_service in ALL_SERVICES:
                if extra_service in services:
                    continue
                ok_extra, extra_ids = self.labelled_service_containers(extra_service)
                if ok_extra:
                    for cid in extra_ids:
                        extra_captured.append((extra_service, cid))
            if extra_captured:
                captured = extra_captured + captured

        if not stop_monitor(self.code_dir, self.state_dir):
            return _fail("could not stop the stack monitor before teardown")

        for service, cid in captured:
            self.stop_service(service, cid)

        for service, cid in captured:
            if service == "gluetun":
                self.save_gluetun_log(cid)

        print("\nRemoving the stack containers and network...")
        if not self.compose_usable or not self.remove_project():
            _warn(
                "Compose removal is unavailable or did not complete; "
                "removing the stopped containers directly"
            )
            for service, cid in captured:
                self.force_remove_container(
                    f"could not remove the {service} container", cid
                )
            ok_orphans, orphan_ids = self.labelled_containers()
            if ok_orphans:
                for orphan_id in orphan_ids:
                    self.force_remove_container(
                        f"could not remove leftover project container {orphan_id}",
                        orphan_id,
                    )
            else:
                self.check_failed(
                    "could not enumerate project-labelled containers for fallback "
                    "removal"
                )
            ok_nets, orphan_nets = self.labelled_networks()
            if ok_nets:
                for net in orphan_nets:
                    self._engine_bounded(
                        10.0,
                        262144,
                        ["network", "rm", net],
                        stderr=subprocess.DEVNULL,
                    )

        print("\nVerifying the shutdown...")
        self.verify_containers_removed()
        self.verify_network_removed()
        self.verify_published_ports_released()

        stop_requester = (
            "monitor"
            if os.environ.get("STACK_MONITOR_PID")
            else (os.environ.get("STACK_STOP_REASON") or "command")
        )
        if self.teardown_failed:
            with suppress(OSError, ValueError):
                append_event(
                    self.state_dir, "stop", {"exit": 1, "by": stop_requester}
                )
            return _fail("the stack is not fully torn down")

        exit_val = 2 if self.unclean_exit else 0
        with suppress(OSError, ValueError):
            append_event(
                self.state_dir, "stop", {"exit": exit_val, "by": stop_requester}
            )
        with suppress(OSError, ValueError):
            confirm_leak_stopped(self.state_dir)
        if self.unclean_exit:
            print(
                "WARN: the stack is stopped and removed, but not every service "
                "exited cleanly",
                file=sys.stderr,
            )
            return 2
        _pass("stack stopped, removed, and verified")
        return 0


def _parse_stop_args(
    args: Sequence[str], prog: str
) -> tuple[int | None, str, str, str, str]:
    """Parse stop-stack.sh flags; returns (early_rc, timeout, rt, ctx, conn)."""
    stop_timeout = ""
    requested_runtime = ""
    requested_context = ""
    requested_connection = ""
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == "--timeout":
            if idx + 1 >= len(args) or not _TIMEOUT_RE.fullmatch(args[idx + 1]):
                return (
                    _fail("--timeout takes a whole number of seconds"),
                    "",
                    "",
                    "",
                    "",
                )
            stop_timeout = args[idx + 1]
            idx += 2
        elif arg.startswith("--timeout="):
            val = arg.removeprefix("--timeout=")
            if not _TIMEOUT_RE.fullmatch(val):
                return (
                    _fail("--timeout takes a whole number of seconds"),
                    "",
                    "",
                    "",
                    "",
                )
            stop_timeout = val
            idx += 1
        elif arg in ("--runtime", "--context", "--connection"):
            if idx + 1 >= len(args) or not args[idx + 1]:
                return _fail(f"{arg} requires a value"), "", "", "", ""
            val = args[idx + 1]
            if arg == "--runtime":
                if requested_runtime:
                    return _fail("--runtime may only be specified once"), "", "", "", ""
                requested_runtime = val
            elif arg == "--context":
                if requested_context:
                    return _fail("--context may only be specified once"), "", "", "", ""
                requested_context = val
            else:
                if requested_connection:
                    return (
                        _fail("--connection may only be specified once"),
                        "",
                        "",
                        "",
                        "",
                    )
                requested_connection = val
            idx += 2
        elif arg in ("-h", "--help"):
            _usage(prog)
            return 0, "", "", "", ""
        else:
            _usage(prog, stream=sys.stderr)
            return _fail(f"unknown argument: {arg}"), "", "", "", ""
    return (
        None,
        stop_timeout,
        requested_runtime,
        requested_context,
        requested_connection,
    )


def verb_stop_cli(raw: list[str]) -> int:
    """`stop-cli -- CODE_DIR [ARGS...]`: stop the stack and verify teardown."""
    clean = strip_separator(raw)
    if not clean:
        raise ValueError("stop-cli requires a code directory")
    code_dir = Path(clean[0])
    args = clean[1:]
    prog = os.environ.get("GLUETUN_STACK_PROG") or "stop-stack.sh"

    home_raw = os.environ.get("GLUETUN_STACK_HOME")
    state_dir = resolve_state_dir(home_raw, create=True) if home_raw else code_dir
    os.chdir(state_dir)

    saved_signals: dict[int, object] = {}

    def _on_signal(signum: int, _frame: object) -> None:
        for sig in saved_signals:
            signal.signal(sig, signal.SIG_IGN)
        raise _StopSignal(signum)

    saved_signals = install_signal_handlers(_on_signal)
    try:
        with hold_lifecycle_guard(state_dir):
            early_rc, stop_timeout, req_rt, req_ctx, req_conn = _parse_stop_args(
                args, prog
            )
            if early_rc is not None:
                return early_rc

            req_rc, req_name = resolve_request_name(req_rt, req_ctx, req_conn)
            if req_rc != 0:
                return _fail("invalid runtime selection")

            try:
                init_rc, selected, previous_json, _ = resolve_runtime_init(
                    str(state_dir), req_rt, req_name
                )
            except OSError:
                print(
                    "stack-helpers: runtime-init: could not access safe runtime state",
                    file=sys.stderr,
                )
                return _fail("could not resolve the saved container runtime")
            except ValueError as exc:
                print(f"stack-helpers: runtime-init: {exc}", file=sys.stderr)
                return _fail("could not resolve the saved container runtime")
            if init_rc != 0 or selected is None:
                return _fail("could not resolve the saved container runtime")

            selected_json = json.dumps(selected, separators=(",", ":"))
            if req_rt:
                if previous_json and previous_json != selected_json:
                    return _fail(
                        "the explicit target differs from the saved .runtime.json; "
                        "omit --runtime to stop the saved target"
                    )
                if not previous_json:
                    _warn(
                        f"no saved runtime record; stopping the explicitly selected "
                        f"{selected['engine']} target {selected['name']}"
                    )

            os.environ["STACK_RUNTIME_TARGET"] = selected_json
            os.environ["STACK_RUNTIME_PROJECT"] = str(state_dir)

            engine = selected["engine"]
            name = selected["name"]
            endpoint = selected["endpoint"]
            if runtime_preflight(engine, name, endpoint) != 0:
                return _fail("could not validate the selected container runtime")

            runner = _TeardownRunner(
                code_dir=code_dir,
                state_dir=state_dir,
                engine=engine,
                name=name,
                endpoint=endpoint,
                stop_timeout=stop_timeout,
            )
            return runner.run()
    except _StopSignal as exc:
        return 128 + exc.signum
    finally:
        restore_signal_handlers(saved_signals)
