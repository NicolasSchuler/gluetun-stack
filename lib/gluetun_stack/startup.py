"""Single-process transaction and monitor handoff for `start-stack.sh`.

Runs startup preflight (`startup_preflight.py`), GeoIP refresh, loopback port
conflict checks, `.runtime.json` persistence, previous-monitor shutdown,
SIGTERM-safe Compose startup and live verification (`check-connection.sh`) with
automatic rollback via `stop-stack.sh --timeout 0`, and detached monitor
handoff releasing `lifecycle.guard` once the monitor takes its lock.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack.compose_checks import compose_inventory, compose_needs_label_ids
from gluetun_stack.constants import RESERVED_INTERNAL_PORTS
from gluetun_stack.errors import CommandTimeout
from gluetun_stack.host_paths import resolve_state_dir
from gluetun_stack.journal import append_event
from gluetun_stack.lifecycle import (
    LIFECYCLE_DESCRIPTOR,
    inherited_lifecycle_guard,
    lifecycle_check,
    lifecycle_guard,
)
from gluetun_stack.monitor_state import find_process_holder
from gluetun_stack.netns import port_in_use
from gluetun_stack.observe import observe_stack_signature, save_startup_check
from gluetun_stack.process import (
    install_signal_handlers,
    restore_signal_handlers,
    run_bounded,
    run_unbounded_group,
)
from gluetun_stack.progress import emit_progress_event
from gluetun_stack.qbt_policy import (
    PreferencesError,
    evaluate_preferences,
    qbt_sync_watched_folders,
)
from gluetun_stack.runtime import (
    clean_routing_env,
    runtime_save,
    verified_engine_command,
)
from gluetun_stack.startup_preflight import (
    StartupFail,
    StartupState,
    fail,
    pass_msg,
    run_startup_preflight,
    validate_qbt_config,
)
from gluetun_stack.teardown import stop_monitor
from gluetun_stack.verb_args import strip_separator

if TYPE_CHECKING:
    from collections.abc import Sequence

_POS_INT_RE = re.compile(r"^[1-9][0-9]*$")
_RESERVED_PORTS = frozenset(RESERVED_INTERNAL_PORTS)


def _usage(prog: str, *, stream: object | None = None) -> None:
    target = sys.stdout if stream is None else stream
    print(
        f"Usage: {prog} [--interactive] "
        "[--runtime docker --context NAME | --runtime podman [--connection NAME]]",
        file=target,  # type: ignore[arg-type]
    )
    print(
        "\nStart the stack, verify it, and start the monitor. If the checks do not "
        "pass in\ntime, the containers are stopped and removed again.\n\n"
        "  --interactive     Choose the VPN mode and exit countries first\n"
        "  --runtime ...     Container runtime to use; needed only for the first "
        "start\n\n"
        "Environment\n"
        "  CHECK_ONLY=1               Check the setup without starting any container\n"
        "  AUTO_START_VM=1            Start the saved runtime's VM first if it is "
        "stopped\n"
        "  MONITOR_DISABLE=1          Do not start the monitor\n"
        "  STARTUP_TIMEOUT_SECONDS=N  How long to wait for a verified connection "
        "(180)\n\n"
        "Exit status: 0 when the stack is verified, anything else when it is not "
        "running.",
        file=target,  # type: ignore[arg-type]
    )


def _emit_progress(stage: str, step: str, detail: str = "") -> None:
    if os.environ.get("GLUETUN_PROGRESS_EVENTS", "0") == "1":
        with suppress(OSError, ValueError):
            emit_progress_event(stage, step, detail)


def _epoch_seconds() -> int:
    """Return epoch seconds, honoring a test-installed fake `date` on PATH."""
    date_bin = shutil.which("date")
    if date_bin and date_bin not in ("/bin/date", "/usr/bin/date"):
        proc = subprocess.run(  # noqa: S603
            [date_bin, "+%s"], capture_output=True, text=True, check=False
        )
        out = proc.stdout.strip()
        if proc.returncode == 0 and out.isdigit():
            return int(out)
    return int(time.time())


def _sleep_seconds(seconds: int) -> None:
    if seconds <= 0:
        return
    sleep_bin = shutil.which("sleep")
    if sleep_bin and sleep_bin not in ("/bin/sleep", "/usr/bin/sleep"):
        subprocess.run([sleep_bin, str(seconds)], check=False)  # noqa: S603
    else:
        time.sleep(seconds)


class _LifecycleLock:
    """Manage FD 9 lifecycle.guard across rollback and monitor handoff."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self._owned = False
        self._released = False

    def acquire(self) -> None:
        inherited_valid = lifecycle_check(self.state_dir)
        guard = lifecycle_guard(self.state_dir, create=True)
        if inherited_valid and inherited_lifecycle_guard(guard):
            os.close(guard)
            os.set_inheritable(LIFECYCLE_DESCRIPTOR, True)
            self._owned = False
            return
        acquired = False
        for attempt in range(5):
            try:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if attempt < 4:
                    time.sleep(0.01)
        if not acquired:
            os.close(guard)
            raise ValueError("another stack lifecycle operation is running") from None
        if guard != LIFECYCLE_DESCRIPTOR:
            os.dup2(guard, LIFECYCLE_DESCRIPTOR)
            os.close(guard)
        os.set_inheritable(LIFECYCLE_DESCRIPTOR, True)
        self._owned = True

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        os.environ.pop("STACK_LIFECYCLE_PID", None)
        if self._owned:
            with suppress(OSError):
                os.close(LIFECYCLE_DESCRIPTOR)


def _engine_bounded(
    state: StartupState,
    seconds: float,
    byte_limit: int,
    args: Sequence[str],
    *,
    suppress_stderr: bool = True,
) -> tuple[int, bytes]:
    status, cmd = verified_engine_command(
        state.engine, state.name, state.endpoint, args
    )
    if status != 0:
        return status, b""
    try:
        return run_bounded(
            cmd,
            seconds,
            byte_limit,
            env=clean_routing_env(),
            stderr=subprocess.DEVNULL if suppress_stderr else None,
        )
    except (CommandTimeout, OSError, ValueError):
        return 2, b""


def _tail_file_indented(path: Path, lines: int = 5) -> None:
    if not path.is_file():
        return
    with suppress(OSError):
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in content[-lines:]:
            print(f"  {line}", file=sys.stderr)


def _read_service_ids(state: StartupState) -> tuple[bool, str, str, str, str]:
    ps_args = ["ps", "-a"]
    if state.compose_no_trunc:
        ps_args.append("--no-trunc")
    ps_args.extend(["--format", "json", *state.active_services])
    rc, raw = state.run_compose(
        ps_args, bounded_seconds=15.0, bounded_bytes=262144, suppress_stderr=True
    )
    if rc != 0:
        return False, "", "", "", ""
    raw_text = raw.decode("utf-8", errors="replace")
    try:
        needed = compose_needs_label_ids(raw_text)
    except (ValueError, TypeError):
        return False, "", "", "", ""
    extra_oneoff: dict[str, bool] = {}
    if needed:
        irc, iraw = _engine_bounded(
            state,
            10.0,
            65536,
            [
                "inspect",
                "--format",
                '{{.Id}}={{index .Config.Labels "com.docker.compose.oneoff"}}',
                *needed,
            ],
        )
        if irc != 0:
            return False, "", "", "", ""
        for line in iraw.decode("utf-8", errors="replace").splitlines():
            cid, sep, val = line.partition("=")
            if sep and cid.strip():
                extra_oneoff[cid.strip()] = val.strip().lower() == "true"
    try:
        ids = compose_inventory(raw_text, extra_oneoff, include_proxy=True)
    except (ValueError, TypeError):
        return False, "", "", "", ""
    return (
        True,
        "" if ids[0] == "-" else ids[0],
        "" if ids[1] == "-" else ids[1],
        "" if ids[2] == "-" else ids[2],
        "" if len(ids) < 4 or ids[3] == "-" else ids[3],
    )


def _stack_mode_env(state: StartupState) -> dict[str, str]:
    return {
        "VPN_MODE": state.vpn_mode,
        "STACK_PROFILE": state.stack_profile,
        "VPN_PROXY_ENABLED": "1" if state.proxy_enabled else "0",
        "VPN_PROXY_PORT": str(state.proxy_port),
        "VPN_SOCKS5_ENABLED": "1" if state.socks5_enabled else "0",
        "VPN_SOCKS5_PORT": str(state.socks5_port),
        "WIREGUARD_MTU": state.wireguard_mtu,
        "TRACKER_MODE": state.tracker_mode,
    }


class _StartupTransaction:
    """Manage container bring-up, health waits, live check, and rollback."""

    def __init__(self, state: StartupState, lock: _LifecycleLock) -> None:
        self.state = state
        self.lock = lock
        self.active = False
        self.gluetun_id = ""
        self.deadline = 0
        self.check_proc: subprocess.Popen[bytes] | None = None
        self.startup_report: Path | None = None

    def _deadline_reached(self) -> bool:
        return _epoch_seconds() >= self.deadline

    def _wait_for_health(self, service: str, cid: str, step: str) -> None:
        _emit_progress("start", step, f"Waiting for {service} to report healthy")
        print(f"Waiting for {service} to report healthy...")
        poll = 0
        while True:
            rc, raw = _engine_bounded(
                self.state,
                10.0,
                65536,
                ["inspect", "--format", "{{.State.Health.Status}}", cid],
            )
            health = (
                raw.decode("utf-8", errors="replace").strip() if rc == 0 else ""
            ) or "unknown"
            if health == "healthy":
                break
            if self._deadline_reached():
                if service == "Gluetun":
                    print(
                        "NOTE: Proton WireGuard configurations expire after one year "
                        "unless you extend them at account.protonvpn.com",
                        file=sys.stderr,
                    )
                fail(
                    f"{service} did not report healthy within "
                    f"{self.state.startup_timeout_seconds}s (last status: {health})"
                )
            poll += 1
            _sleep_seconds(1 if poll <= 4 else 2)
        pass_msg(f"{service} reports healthy")

    def _configure_unforwarded_qbittorrent(self) -> None:
        print("Waiting for qBittorrent to apply the non-forwarded VPN binding...")
        payload = (
            f'json={{"listen_port":{self.state.torrent_port},'
            '"current_network_interface":"tun0",'
            '"current_interface_address":"",'
            '"random_port":false,"upnp":false}'
        )
        while True:
            rc, _ = _engine_bounded(
                self.state,
                17.0,
                4096,
                [
                    "exec",
                    self.gluetun_id,
                    "timeout",
                    "-k",
                    "2",
                    "12",
                    "wget",
                    "--no-config",
                    "--no-proxy",
                    "--no-hsts",
                    "--max-redirect=0",
                    "-t",
                    "1",
                    "-qO-",
                    "-T",
                    "10",
                    "--post-data",
                    payload,
                    "http://127.0.0.1:8080/api/v2/app/setPreferences",
                ],
            )
            if rc == 0:
                break
            if self._deadline_reached():
                fail(
                    "qBittorrent did not accept its non-forwarded VPN binding "
                    f"within {self.state.startup_timeout_seconds}s"
                )
            _sleep_seconds(2)
        pass_msg(
            f"qBittorrent is configured on tun0 without port forwarding "
            f"(listen port {self.state.torrent_port})"
        )

    def _reconcile_forwarded_qbittorrent(self) -> None:
        rc, raw = _engine_bounded(
            self.state,
            10.0,
            64,
            [
                "exec",
                self.gluetun_id,
                "sh",
                "-c",
                "set -e\n"
                "[ ! -e /tmp/gluetun/forwarded_port ] || "
                "cat /tmp/gluetun/forwarded_port\n",
            ],
        )
        if rc != 0:
            return
        forwarded_port = "".join(raw.decode("utf-8", errors="replace").split())
        if not _POS_INT_RE.fullmatch(forwarded_port):
            return
        fp_int = int(forwarded_port)
        if fp_int in _RESERVED_PORTS or fp_int > 65535:
            return

        prc, praw = _engine_bounded(
            self.state,
            10.0,
            1048576,
            [
                "exec",
                self.gluetun_id,
                "timeout",
                "-k",
                "2",
                "5",
                "wget",
                "--no-config",
                "--no-proxy",
                "--no-hsts",
                "-t",
                "1",
                "--max-redirect=0",
                "-qO-",
                "-T",
                "5",
                "http://127.0.0.1:8080/api/v2/app/preferences",
            ],
        )
        if prc != 0:
            return
        try:
            fields, violations = evaluate_preferences(
                json.loads(praw.decode("utf-8")),
                tracker_mode=self.state.tracker_mode,
            )
        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
            PreferencesError,
            ValueError,
            RecursionError,
        ):
            return
        cur_iface = fields[0] if len(fields) > 0 else ""
        cur_port = fields[1] if len(fields) > 1 else ""
        if cur_iface == "tun0" and cur_port == forwarded_port and not violations:
            return

        payload = (
            f'json={{"listen_port":{forwarded_port},'
            '"current_network_interface":"tun0",'
            '"current_interface_address":"",'
            '"random_port":false,"upnp":false}'
        )
        set_rc, _ = _engine_bounded(
            self.state,
            10.0,
            4096,
            [
                "exec",
                self.gluetun_id,
                "timeout",
                "-k",
                "2",
                "5",
                "wget",
                "--no-config",
                "--no-proxy",
                "--no-hsts",
                "--max-redirect=0",
                "-t",
                "1",
                "-qO-",
                "-T",
                "5",
                "--post-data",
                payload,
                "http://127.0.0.1:8080/api/v2/app/setPreferences",
            ],
        )
        if set_rc == 0:
            pass_msg(
                f"reconciled qBittorrent forwarded port ({forwarded_port}) on tun0"
            )

    def _run_connection_check(self) -> None:
        _emit_progress("start", "verify", "Running live connection check")
        print("Running the live connection check...")

        mon_dir = self.state.state_dir / ".monitor"
        prep = subprocess.run(  # noqa: S603
            [
                sys.executable,
                "-S",
                str(self.state.code_dir / "lib/monitor-files.py"),
                ".monitor",
                "prepare",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if prep.returncode == 0 and mon_dir.is_dir():
            with suppress(OSError):
                fd, path_str = tempfile.mkstemp(
                    prefix=".checker-report.", dir=str(mon_dir)
                )
                os.close(fd)
                self.startup_report = Path(path_str)

        check_attempt = 0
        last_output = b""
        signature_before = ""
        while True:
            signature_before = (
                observe_stack_signature(
                    self.state.engine,
                    self.state.name,
                    self.state.endpoint,
                    self.state.state_dir,
                    self.state.active_services,
                )
                if self.startup_report is not None
                else ""
            )
            check_env = {
                **os.environ,
                **_stack_mode_env(self.state),
                "STACK_CHECK_TRIGGER": "startup",
                "STACK_CHECKER_REPORT_FILE": (
                    str(self.startup_report) if self.startup_report else ""
                ),
                "STACK_CHECK_FAIL_FAST": "1",
            }
            proc = subprocess.Popen(  # noqa: S603
                [str(self.state.code_dir / "check-connection.sh")],
                cwd=self.state.state_dir,
                env=check_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            self.check_proc = proc
            last_output, _ = proc.communicate()
            check_status = proc.returncode
            self.check_proc = None

            if check_status == 0:
                break
            if check_status == 1:
                sys.stderr.buffer.write(last_output)
                sys.stderr.buffer.flush()
                fail(
                    "the live connection check detected an unsafe stack configuration"
                )
            if check_status == 3:
                sys.stderr.buffer.write(last_output)
                sys.stderr.buffer.flush()
                fail(
                    "the live connection check detected a public-IP leak and "
                    "stopped the stack"
                )
            if check_status == 4:
                sys.stderr.buffer.write(last_output)
                sys.stderr.buffer.flush()
                fail(
                    "the live connection check detected a public-IP leak but its "
                    "emergency shutdown was incomplete"
                )
            if self._deadline_reached():
                sys.stderr.buffer.write(last_output)
                sys.stderr.buffer.flush()
                if check_status == 2:
                    fail(
                        "the live connection check could not be completed within "
                        f"{self.state.startup_timeout_seconds}s"
                    )
                if check_status == 5:
                    fail(
                        "the stack did not become ready within "
                        f"{self.state.startup_timeout_seconds}s"
                    )
                fail(
                    "stack did not pass the live connection check within "
                    f"{self.state.startup_timeout_seconds}s"
                )
            if (
                check_status == 5
                and self.state.stack_profile == "full"
                and self.state.vpn_mode == "port-forwarding"
            ):
                self._reconcile_forwarded_qbittorrent()
            check_attempt += 1
            _sleep_seconds(2 if check_attempt <= 2 else 5)

        if self.startup_report is not None:
            if signature_before:
                sig_after = observe_stack_signature(
                    self.state.engine,
                    self.state.name,
                    self.state.endpoint,
                    self.state.state_dir,
                    self.state.active_services,
                )
                if sig_after == signature_before:
                    old_env = dict(os.environ)
                    os.environ.update(_stack_mode_env(self.state))
                    try:
                        with suppress(OSError, ValueError):
                            save_startup_check(
                                self.state.state_dir,
                                signature_before,
                                str(self.startup_report),
                            )
                    finally:
                        os.environ.clear()
                        os.environ.update(old_env)
            self.startup_report.unlink(missing_ok=True)
            self.startup_report = None
        sys.stdout.flush()
        sys.stdout.buffer.write(last_output)
        sys.stdout.buffer.flush()

    def rollback(self, status: int) -> int:
        """Roll back containers cleanly on any startup failure or signal."""
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        if self.check_proc is not None:
            if self.check_proc.stdout is not None:
                with suppress(OSError):
                    self.check_proc.stdout.close()
            with suppress(OSError):
                self.check_proc.terminate()
            try:
                self.check_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError, PermissionError, OSError):
                    os.killpg(self.check_proc.pid, signal.SIGKILL)
                with suppress(OSError, subprocess.SubprocessError):
                    self.check_proc.wait(timeout=5)
            except OSError:
                pass
            with suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(self.check_proc.pid, signal.SIGKILL)
            self.check_proc = None
        if self.startup_report is not None:
            self.startup_report.unlink(missing_ok=True)
            self.startup_report = None
        if not self.active:
            return status
        self.active = False
        final_status = status if status != 0 else 1
        print(
            "\nStartup did not complete verification; stopping the stack...",
            file=sys.stderr,
        )
        rollback_env = {**os.environ, "STACK_STOP_REASON": "startup rollback"}
        stop_proc = subprocess.run(  # noqa: S603
            [str(self.state.code_dir / "stop-stack.sh"), "--timeout", "0"],
            cwd=self.state.state_dir,
            env=rollback_env,
            pass_fds=(LIFECYCLE_DESCRIPTOR,),
            check=False,
        )
        if stop_proc.returncode not in (0, 2):
            print(
                "WARN: verified teardown failed; retrying Compose removal directly",
                file=sys.stderr,
            )
            try:
                down_rc, _ = self.state.run_compose(
                    ["down", "--timeout", "0", "--remove-orphans"],
                    bounded_seconds=15.0,
                    bounded_bytes=262144,
                )
            except (OSError, ValueError):
                down_rc = 2
            if down_rc != 0:
                print(
                    "FAIL: automatic rollback was incomplete; "
                    "run ./stop-stack.sh --timeout 0 now",
                    file=sys.stderr,
                )
            final_status = 1
        with suppress(OSError, ValueError):
            append_event(self.state.state_dir, "start", {"exit": final_status})
        return final_status

    def execute(self) -> None:
        """Run the full transactional bring-up and live verification."""
        self.active = True
        if self.state.stack_profile == "full":
            q_rc, q_raw = self.state.run_compose(
                ["ps", "-q", "--status", "running", "qbittorrent"], capture=True
            )
            if q_rc != 0:
                fail("could not inspect qBittorrent before validating configuration")
            if q_raw.decode("utf-8", errors="replace").strip():
                s_rc, _ = self.state.run_compose(
                    ["stop", "qbittorrent"], capture=True
                )
                if s_rc != 0:
                    fail(
                        "could not stop running qBittorrent before validating "
                        "configuration"
                    )
            validate_qbt_config(self.state, backfill_missing=True)
            qbt_root = self.state.state_dir / "qbittorrent/config"
            try:
                sync_out = qbt_sync_watched_folders(qbt_root, self.state.watch_enabled)
            except (OSError, ValueError, TypeError):
                fail("could not update qBittorrent watched_folders.json")
                sync_out = ""
            if self.state.watch_enabled and sync_out == "updated":
                pass_msg("configured qBittorrent watch folder at /watch")

        state_sub = self.state.state_dir / "state"
        state_sub.mkdir(parents=True, exist_ok=True)
        state_sub.chmod(0o700)

        _emit_progress("start", "compose_up", "Starting stack containers")
        sys.stdout.flush()
        up_rc, _ = self.state.run_compose(["up", "-d"])
        if up_rc != 0:
            fail("Compose up failed")
        sys.stdout.flush()
        ps_rc, _ = self.state.run_compose(["ps"])
        if ps_rc != 0:
            fail("Compose ps failed")

        g_rc, g_raw = self.state.run_compose(
            ["ps", "-q", "gluetun"], capture=True, suppress_stderr=True
        )
        self.gluetun_id = (
            g_raw.decode("utf-8", errors="replace").strip() if g_rc == 0 else ""
        )
        if not self.gluetun_id:
            fail("Gluetun did not start")

        print(
            f"\nAllowing up to {self.state.startup_timeout_seconds} seconds "
            "for the stack to settle..."
        )
        self.deadline = _epoch_seconds() + self.state.startup_timeout_seconds

        self._wait_for_health("Gluetun", self.gluetun_id, "gluetun_health")
        if self.state.proxy_enabled:
            p_rc, p_raw = self.state.run_compose(
                ["ps", "-q", "vpn-proxy"], capture=True, suppress_stderr=True
            )
            proxy_id = (
                p_raw.decode("utf-8", errors="replace").strip() if p_rc == 0 else ""
            )
            if not proxy_id:
                fail("vpn-proxy did not start")
            self._wait_for_health("vpn-proxy", proxy_id, "proxy_health")

        if self.state.stack_profile == "full":
            if self.state.vpn_mode != "port-forwarding":
                self._configure_unforwarded_qbittorrent()
            else:
                self._reconcile_forwarded_qbittorrent()

        self._run_connection_check()
        self.active = False


def _start_stack_monitor(state: StartupState, lock: _LifecycleLock) -> None:
    prep = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-S",
            str(state.code_dir / "lib/monitor-files.py"),
            ".monitor",
            "prepare",
        ],
        check=False,
    )
    if prep.returncode != 0:
        print(
            "WARN: the stack monitor did not start; its private state is unsafe "
            "or unavailable",
            file=sys.stderr,
        )
        return

    mon_env = {**os.environ, **_stack_mode_env(state)}
    launched = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            "-S",
            str(state.code_dir / "lib/monitor-files.py"),
            ".monitor",
            "run",
            "--detach",
        ],
        cwd=state.state_dir,
        env=mon_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        start_new_session=True,
    )
    launched_pid = launched.pid

    lock_dir = state.state_dir / ".monitor/lock"
    ready_file = lock_dir / "ready"
    log_file = state.state_dir / ".monitor/monitor.log"
    lifecycle_released = False

    sleep_bin = shutil.which("sleep")
    use_fake_sleep = bool(
        sleep_bin and sleep_bin not in ("/bin/sleep", "/usr/bin/sleep")
    )
    if use_fake_sleep:
        for _ in range(45):
            mon_pid = find_process_holder(
                lock_dir / "pid", lock_dir / "started", "monitor-stack.sh"
            )
            if mon_pid == launched_pid:
                if not lifecycle_released:
                    lock.release()
                    lifecycle_released = True
                if ready_file.is_file():
                    pass_msg(
                        f"stack monitor is watching (pid {mon_pid}, "
                        "log: .monitor/monitor.log)"
                    )
                    return
            if launched.poll() is not None:
                break
            _sleep_seconds(1)
    else:
        deadline = time.monotonic() + 45.0
        while time.monotonic() < deadline:
            mon_pid = find_process_holder(
                lock_dir / "pid", lock_dir / "started", "monitor-stack.sh"
            )
            if mon_pid == launched_pid:
                if not lifecycle_released:
                    lock.release()
                    lifecycle_released = True
                if ready_file.is_file():
                    pass_msg(
                        f"stack monitor is watching (pid {mon_pid}, "
                        "log: .monitor/monitor.log)"
                    )
                    return
            if launched.poll() is not None:
                break
            time.sleep(0.15)

    mon_pid = find_process_holder(
        lock_dir / "pid", lock_dir / "started", "monitor-stack.sh"
    )
    if mon_pid == launched_pid:
        if not lifecycle_released:
            lock.release()
            lifecycle_released = True
        if ready_file.is_file():
            pass_msg(
                f"stack monitor is watching (pid {mon_pid}, "
                "log: .monitor/monitor.log)"
            )
            return
    if mon_pid is not None:
        print(
            f"WARN: the stack monitor is running (pid {mon_pid}) but did not "
            "complete initial verification; the stack remains continuously unverified",
            file=sys.stderr,
        )
        _tail_file_indented(log_file)
        return

    ok_ids, gid, qid, sid, pid = _read_service_ids(state)
    if not ok_ids:
        print(
            "WARN: the stack monitor did not start and container state could not "
            "be read",
            file=sys.stderr,
        )
        _tail_file_indented(log_file)
        return
    if not gid and not qid and not sid and not pid:
        _tail_file_indented(log_file)
        fail("the stack monitor exited and the stack is no longer running")
    if (
        not gid
        or (state.stack_profile == "full" and not qid)
        or (state.trackers_sync_enabled and not sid)
        or (state.proxy_enabled and not pid)
    ):
        _tail_file_indented(log_file)
        fail("the stack monitor exited leaving an incomplete stack")
    print(
        "WARN: the stack monitor did not start; the stack is running without "
        "continuous monitoring",
        file=sys.stderr,
    )
    _tail_file_indented(log_file)


def _parse_start_args(
    args: Sequence[str], prog: str
) -> tuple[int | None, bool, str, str, str]:
    interactive = False
    requested_runtime = ""
    requested_context = ""
    requested_connection = ""
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == "--interactive":
            if interactive:
                print("FAIL: --interactive may only be specified once", file=sys.stderr)
                return 1, False, "", "", ""
            interactive = True
            idx += 1
        elif arg in ("--runtime", "--context", "--connection"):
            if idx + 1 >= len(args) or not args[idx + 1]:
                print(f"FAIL: {arg} requires a value", file=sys.stderr)
                return 1, False, "", "", ""
            val = args[idx + 1]
            if arg == "--runtime":
                if requested_runtime:
                    print(
                        "FAIL: --runtime may only be specified once", file=sys.stderr
                    )
                    return 1, False, "", "", ""
                requested_runtime = val
            elif arg == "--context":
                if requested_context:
                    print(
                        "FAIL: --context may only be specified once", file=sys.stderr
                    )
                    return 1, False, "", "", ""
                requested_context = val
            else:
                if requested_connection:
                    print(
                        "FAIL: --connection may only be specified once",
                        file=sys.stderr,
                    )
                    return 1, False, "", "", ""
                requested_connection = val
            idx += 2
        elif arg in ("-h", "--help"):
            _usage(prog)
            return 0, False, "", "", ""
        else:
            _usage(prog, stream=sys.stderr)
            print(f"FAIL: unknown argument: {arg}", file=sys.stderr)
            return 1, False, "", "", ""
    return (
        None,
        interactive,
        requested_runtime,
        requested_context,
        requested_connection,
    )


def verb_start_cli(raw: list[str]) -> int:
    """`start-cli -- CODE_DIR [ARGS...]`: preflight, start, verify, and monitor."""
    clean = strip_separator(raw)
    if not clean:
        raise ValueError("start-cli requires a code directory")
    code_dir = Path(clean[0])
    args = clean[1:]
    prog = os.environ.get("GLUETUN_STACK_PROG") or "start-stack.sh"

    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        with suppress(OSError, ValueError):
            reconfigure(line_buffering=True)

    home_raw = os.environ.get("GLUETUN_STACK_HOME")
    state_dir = resolve_state_dir(home_raw, create=True) if home_raw else code_dir
    os.chdir(state_dir)

    lock = _LifecycleLock(state_dir)
    lock.acquire()
    txn_holder: list[_StartupTransaction | None] = [None]
    saved_signals: dict[int, object] = {}

    def _abort_on_signal(signum: int, _frame: object) -> None:
        for sig in saved_signals:
            signal.signal(sig, signal.SIG_IGN)
        active_txn = txn_holder[0]
        if active_txn is not None and active_txn.check_proc is not None:
            with suppress(OSError):
                active_txn.check_proc.terminate()
        raise StartupFail("", code=128 + signum, already_printed=True)

    saved_signals = install_signal_handlers(_abort_on_signal)
    try:
        try:
            early_rc, interactive, req_rt, req_ctx, req_conn = _parse_start_args(
                args, prog
            )
            if early_rc is not None:
                return early_rc

            if interactive and not sys.stdin.isatty():
                print(
                    "FAIL: --interactive requires an interactive terminal",
                    file=sys.stderr,
                )
                return 1
            check_only_raw = os.environ.get("CHECK_ONLY") or "0"
            if check_only_raw not in ("0", "1"):
                print("FAIL: CHECK_ONLY must be 0 or 1", file=sys.stderr)
                return 1
            monitor_disable_raw = os.environ.get("MONITOR_DISABLE") or "0"
            if monitor_disable_raw not in ("0", "1"):
                print("FAIL: MONITOR_DISABLE must be 0 or 1", file=sys.stderr)
                return 1
            check_only = check_only_raw == "1"
            monitor_disable = monitor_disable_raw == "1"

            state = run_startup_preflight(
                code_dir=code_dir,
                state_dir=state_dir,
                interactive=interactive,
                requested_runtime=req_rt,
                requested_context=req_ctx,
                requested_connection=req_conn,
                check_only=check_only,
            )

            if check_only:
                pass_msg("static preflight completed without starting containers")
                return 0

            geoip_script = code_dir / "update-geoip.sh"
            if not (geoip_script.is_file() and os.access(geoip_script, os.X_OK)):
                fail(f"{geoip_script} is missing or not executable")
            sys.stdout.flush()
            geo_rc, _ = run_unbounded_group([str(geoip_script)], cwd=state_dir)
            if geo_rc != 0:
                print(
                    "WARN: GeoIP database is unavailable; the stack will start "
                    "without an approximate location",
                    file=sys.stderr,
                )

            stop_script = code_dir / "stop-stack.sh"
            if not (stop_script.is_file() and os.access(stop_script, os.X_OK)):
                fail(f"{stop_script} is missing or not executable")

            eg_rc, eg_raw = state.run_compose(
                ["ps", "-q", "--status", "running", "gluetun"], capture=True
            )
            if eg_rc != 0:
                fail("could not inspect the project before replacing its monitor")
            existing_gluetun = eg_raw.decode("utf-8", errors="replace").strip()
            if (
                not existing_gluetun
                and state.stack_profile == "full"
                and port_in_use(8080)
            ):
                fail(
                    "127.0.0.1:8080 is already in use by another program; "
                    "stop it before starting the stack"
                )
            if state.proxy_enabled:
                ep_rc, ep_raw = state.run_compose(
                    ["ps", "-q", "--status", "running", "vpn-proxy"], capture=True
                )
                if ep_rc != 0:
                    fail(
                        "could not inspect vpn-proxy before checking port availability"
                    )
                existing_proxy = ep_raw.decode("utf-8", errors="replace").strip()
                if not existing_proxy and port_in_use(state.proxy_port):
                    fail(
                        f"127.0.0.1:{state.proxy_port} is already in use by another "
                        "program; stop it before starting the stack"
                    )
                if (
                    state.socks5_enabled
                    and not existing_proxy
                    and port_in_use(state.socks5_port)
                ):
                    fail(
                        f"127.0.0.1:{state.socks5_port} is already in use by another "
                        "program; stop it before starting the stack"
                    )

            try:
                runtime_save(state_dir / ".runtime.json", state.selected_record)
            except (OSError, ValueError):
                fail("could not save the container runtime selection")

            if not stop_monitor(code_dir, state_dir):
                fail("could not stop the previous monitor before startup")
        except StartupFail as exc:
            if not exc.already_printed:
                print(f"FAIL: {exc.message}", file=sys.stderr)
            return exc.code

        txn = _StartupTransaction(state, lock)
        txn_holder[0] = txn
        try:
            txn.execute()
        except StartupFail as exc:
            if not exc.already_printed:
                print(f"FAIL: {exc.message}", file=sys.stderr)
            return txn.rollback(exc.code)
        except BaseException:
            txn.rollback(1)
            raise
        finally:
            txn_holder[0] = None
            restore_signal_handlers(saved_signals)

        with suppress(OSError, ValueError):
            append_event(state_dir, "start", {"exit": 0})
        pass_msg("stack started and passed the live connection check")

        if not monitor_disable:
            mon_script = code_dir / "monitor-stack.sh"
            if mon_script.is_file() and os.access(mon_script, os.X_OK):
                _emit_progress("start", "monitor", "Starting host monitor")
                try:
                    _start_stack_monitor(state, lock)
                except StartupFail as exc:
                    if not exc.already_printed:
                        print(f"FAIL: {exc.message}", file=sys.stderr)
                    return exc.code
            else:
                print(
                    f"WARN: {mon_script} is missing; the stack runs without "
                    "continuous monitoring",
                    file=sys.stderr,
                )
        return 0
    finally:
        restore_signal_handlers(saved_signals)
        lock.release()
