"""Single-process live safety verifier for `check-connection.sh`.

Consolidates the prepare, qBittorrent/namespace containment, IPv6 egress, and
IPv4 egress phases into one Python process with direct in-process calls to the
domain validators (`netns`, `qbt_policy`, `vpn_proxy`, `compose_checks`,
`wireguard`, `catalog`, `status_report`), removing the nested `checker-exec` and
four `checker-worker` subprocesses while preserving fail-closed exit codes:

  0  every check passed
  1  FAIL: observed unsafe state
  2  UNKNOWN: a check could not be made
  3  LEAK: traffic left outside the VPN; stack stopped and verified
  4  LEAK: stop incomplete after leak
  5  NOT READY: fail-closed or mid-transition
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack.checker_egress import (
    CheckerExit,
    CheckerSignal,
    ProcessGroupTracker,
    check_ipv4_egress,
    check_ipv6_egress,
    cleanup_vm_cidfile,
    run_tracked_bounded,
)
from gluetun_stack.checker_proxy import (
    check_proxy_live_probes,
    check_proxy_network_and_ports,
)
from gluetun_stack.checker_qbt import check_qbittorrent
from gluetun_stack.compose import (
    active_stack_services,
    load_dotenv_raw_optional,
    resolve_dns_config,
    resolve_socks5_config,
    resolve_stack_topology,
    resolve_tracker_mode,
    resolve_wireguard_mtu,
    verify_docker_loopback_version,
)
from gluetun_stack.compose_checks import compose_inventory, compose_needs_label_ids
from gluetun_stack.compose_cli import runtime_preflight
from gluetun_stack.constants import (
    DEFAULT_TRACKER_MODE,
    PROJECT_NAME,
    VPN_MODE_SWITCH_MAP,
)
from gluetun_stack.dotenv import dotenv_value
from gluetun_stack.errors import CommandTimeout
from gluetun_stack.host_paths import resolve_state_dir
from gluetun_stack.netns import (
    gluetun_env_settings,
    parse_dns_block_toggle,
    parse_dns_resolvers,
)
from gluetun_stack.process import install_signal_handlers, restore_signal_handlers
from gluetun_stack.runtime import (
    EngineAccess,
    clean_routing_env,
    prepare_compose_invocation,
    probe_compose_ready,
    resolve_runtime_init,
    verified_engine_command,
    verify_live_endpoint,
)
from gluetun_stack.status_report import record_check, write_checker_report
from gluetun_stack.verb_args import strip_separator

if TYPE_CHECKING:
    from collections.abc import Sequence

_NONNEG_INT_RE = re.compile(r"^(?:0|[1-9][0-9]*)$")
_CONTROL_HTTP_RE = re.compile(r"[ \t]*HTTP/1\.[01] ([1-5][0-9]{2})(?:\s|$)")
_FLAGS_TO_VPN_MODE: dict[tuple[str, str, str], str] = {
    flags: mode for mode, flags in VPN_MODE_SWITCH_MAP.items()
}
_LABEL_PREFIXES: tuple[str, ...] = ("com.docker.compose", "io.podman.compose")


def _usage(prog: str, *, stream: object | None = None) -> None:
    target = sys.stdout if stream is None else stream
    print(f"Usage: {prog}", file=target)  # type: ignore[arg-type]
    print(
        "\nVerify the running stack: exit address, firewall, DNS, qBittorrent's "
        "settings,\n"
        "and that nothing is reachable from outside this Mac. A leak stops the "
        "stack at\nonce.\n\n"
        "Environment\n"
        "  SHOW_IPS=1   Print the observed addresses (they are hidden by default)\n\n"
        "Exit status\n"
        "  0  every check passed\n"
        "  1  FAIL: something unsafe was observed\n"
        "  2  UNKNOWN: a check could not be made; this says nothing about safety\n"
        "  3  LEAK: traffic left outside the VPN; the stack was stopped\n"
        "  4  LEAK: as 3, but stopping was incomplete; run the stop command with\n"
        "     --timeout 0 now\n"
        "  5  NOT READY: the stack is still connecting, and traffic is blocked",
        file=target,  # type: ignore[arg-type]
    )




class CheckerSession:
    """Shared state and verified helpers across all four checker phases."""

    def __init__(
        self,
        *,
        code_dir: Path,
        state_dir: Path,
        show_ips: bool,
        listen_recheck_seconds: int,
    ) -> None:
        self.code_dir = code_dir
        self.state_dir = state_dir
        same_dir = code_dir.resolve() == state_dir.resolve()
        self.assets_dir = str(code_dir if same_dir else state_dir / "assets")
        self.env_file = state_dir / ".env"
        self.show_ips = show_ips
        self.listen_recheck_seconds = listen_recheck_seconds
        self.curl_bin = shutil.which("curl")
        self.curl_available = self.curl_bin is not None
        self.tracker = ProcessGroupTracker()
        self.access = self.make_access(ignore_cancelled=False)
        self.active_vm_cidfile: Path | None = None
        self.vpn_egress_blocked = False

        self.results: list[tuple[str, str]] = []
        self.engine = ""
        self.name = ""
        self.endpoint = ""
        self.runtime_json = ""
        self.identity = ""
        self.compose_provider = ""
        self.compose_no_trunc = False
        self.podman_machine = ""

        self.stack_profile = "full"
        self.proxy_enabled = False
        self.proxy_port = 8888
        self.socks5_enabled = False
        self.socks5_port = 1080
        self.tracker_mode = DEFAULT_TRACKER_MODE
        self.trackers_sync_enabled = True
        self.wireguard_mtu = ""
        self.active_services: tuple[str, ...] = (
            "gluetun",
            "qbittorrent",
            "trackers-sync",
        )

        self.gluetun_id = ""
        self.qbt_id = ""
        self.sync_id = ""
        self.proxy_id = ""
        self.qbt_running = False
        self.sync_running = False
        self.proxy_running = False
        self.prepare_not_ready = ""
        self.detected_vpn_mode = ""
        self.configured_countries = ""

        self.http_failed = 0
        self.http_unknown = 0
        self.proxy_failed = 0
        self.proxy_unknown = 0
        self.socks5_failed = 0
        self.socks5_unknown = 0

        self.qbt_fragment: dict[str, object] | None = None
        self.ipv4_fragment: dict[str, object] | None = None

    def make_access(self, *, ignore_cancelled: bool = False) -> EngineAccess:
        """Build an EngineAccess whose subprocesses run under tracker control."""

        def _runner(
            command: list[str],
            seconds: float,
            byte_limit: int,
            *,
            env: dict[str, str] | None = None,
            stderr: int | None = None,
        ) -> tuple[int, bytes]:
            tracker = ProcessGroupTracker() if ignore_cancelled else self.tracker
            return run_tracked_bounded(
                tracker, command, seconds, byte_limit, env=env, stderr=stderr
            )

        return EngineAccess(runner=_runner)

    def record_result(self, kind: str, text: str) -> None:
        """Record one verdict line for the final history/report writer."""
        self.results.append((kind, text))

    def report(self, kind: str, text: str) -> None:
        """Print one result line to stdout (PASS/SKIP) or stderr and record it."""
        stream = sys.stdout if kind in ("PASS", "SKIP") else sys.stderr
        print(f"{kind}: {text}", file=stream)
        self.record_result(kind, text)

    def pass_msg(self, text: str) -> None:
        """Record and emit a PASS line."""
        self.report("PASS", text)

    def fail(self, text: str) -> None:
        """Record a FAIL verdict and exit the current phase with code 1."""
        self.report("FAIL", text)
        raise CheckerExit(1)

    def unknown(self, text: str) -> None:
        """Record an UNKNOWN verdict and exit the current phase with code 2."""
        self.report("UNKNOWN", text)
        raise CheckerExit(2)

    def not_ready(self, text: str) -> None:
        """Record a NOT READY verdict and exit the current phase with code 5."""
        self.report("NOT READY", text)
        raise CheckerExit(5)

    def engine_bounded(
        self,
        seconds: float,
        byte_limit: int,
        args: Sequence[str],
        *,
        stderr: int | None = None,
    ) -> tuple[int, bytes]:
        """Run a pinned engine command under time/byte limits and signal tracking."""
        status, cmd = verified_engine_command(
            self.engine, self.name, self.endpoint, args, access=self.access
        )
        if status != 0:
            return status, b""
        try:
            return run_tracked_bounded(
                self.tracker,
                cmd,
                seconds,
                byte_limit,
                env=clean_routing_env(),
                stderr=stderr,
            )
        except (CommandTimeout, OSError, ValueError):
            return 2, b""

    def compose_bounded(
        self,
        seconds: float,
        byte_limit: int,
        args: Sequence[str],
        *,
        suppress_stderr: bool = False,
    ) -> tuple[int, bytes]:
        """Run a pinned Compose command under time/byte limits."""
        if (
            verify_live_endpoint(
                self.engine, self.name, self.endpoint, access=self.access
            )
            != 0
        ):
            return 2, b""
        try:
            prepared = prepare_compose_invocation(
                provider=self.compose_provider,
                engine=self.engine,
                name=self.name,
                expected_endpoint=self.endpoint,
                podman_machine=self.podman_machine,
                code_dir=self.code_dir,
                state_dir=self.state_dir,
                assets_dir=self.assets_dir,
                env_file=str(self.env_file),
                arguments=args,
                topology_environ=None,
                access=self.access,
            )
        except (OSError, ValueError):
            return 2, b""
        if prepared is None:
            return 2, b""
        cmd, env = prepared
        try:
            return run_tracked_bounded(
                self.tracker,
                cmd,
                seconds,
                byte_limit,
                env=env,
                stderr=subprocess.DEVNULL if suppress_stderr else None,
            )
        except (CommandTimeout, OSError, ValueError):
            return 2, b""

    def namespace_wget(
        self,
        deadline: int,
        byte_limit: int,
        wget_args: Sequence[str],
        *,
        suppress_stderr: bool = False,
    ) -> tuple[int, bytes]:
        """Run bounded GNU wget inside Gluetun's network namespace."""
        return self.engine_bounded(
            float(deadline + 5),
            byte_limit,
            [
                "exec",
                self.gluetun_id,
                "timeout",
                "-k",
                "2",
                str(deadline),
                "wget",
                "--no-config",
                "--no-proxy",
                "--no-hsts",
                "-t",
                "1",
                "--max-redirect=0",
                "-qO-",
                *wget_args,
            ],
            stderr=subprocess.DEVNULL if suppress_stderr else None,
        )

    def curl_bounded(
        self,
        args: Sequence[str],
        *,
        seconds: float = 22.0,
        byte_limit: int = 64,
        stdin_bytes: bytes | None = None,
        always_output: bool = False,
    ) -> tuple[int, str]:
        """Run a bounded curl subprocess tracked for signal cleanup."""
        curl_bin = self.curl_bin
        if curl_bin is None:
            return 2, ""
        try:
            rc, raw = run_tracked_bounded(
                self.tracker,
                [curl_bin, *args],
                seconds,
                byte_limit,
                stderr=subprocess.DEVNULL,
                stdin_bytes=stdin_bytes,
            )
        except (CommandTimeout, OSError, ValueError):
            return 2, ""
        text = (
            raw.decode("utf-8", errors="replace")
            if (rc == 0 or always_output)
            else ""
        )
        return rc, text

    def _observe_namespace(self, container_id: str) -> str:
        rc, raw = self.engine_bounded(
            10.0,
            64,
            ["exec", container_id, "readlink", "/proc/self/ns/net"],
            stderr=subprocess.DEVNULL,
        )
        if rc != 0:
            self.unknown(
                f"could not read the network namespace for container {container_id}"
            )
        ns = raw.decode("utf-8", errors="replace").strip()
        if not (ns.startswith("net:[") and ns.endswith("]")):
            self.unknown(
                f"could not interpret the network namespace for container "
                f"{container_id}"
            )
        ident = ns[5:-1]
        if not ident.isdigit():
            self.unknown(
                f"could not interpret the network namespace for container "
                f"{container_id}"
            )
        return ns

    def _read_service_ids(self) -> bool:
        ps_args = ["ps", "-a"]
        if self.compose_no_trunc:
            ps_args.append("--no-trunc")
        ps_args.extend(["--format", "json", *self.active_services])
        rc, raw = self.compose_bounded(15.0, 262144, ps_args, suppress_stderr=True)
        if rc != 0:
            return False
        raw_text = raw.decode("utf-8", errors="replace")
        try:
            needed = compose_needs_label_ids(raw_text)
        except (ValueError, TypeError):
            return False
        extra_oneoff: dict[str, bool] = {}
        if needed:
            insp_rc, insp_raw = self.engine_bounded(
                10.0,
                65536,
                [
                    "inspect",
                    "--format",
                    '{{.Id}}={{index .Config.Labels "com.docker.compose.oneoff"}}',
                    *needed,
                ],
                stderr=subprocess.DEVNULL,
            )
            if insp_rc != 0:
                return False
            for line in insp_raw.decode("utf-8", errors="replace").splitlines():
                cid, sep, value = line.partition("=")
                if sep and cid.strip():
                    extra_oneoff[cid.strip()] = value.strip().lower() == "true"
        try:
            ids = compose_inventory(raw_text, extra_oneoff, include_proxy=True)
        except (ValueError, TypeError, KeyError):
            return False
        self.gluetun_id = "" if ids[0] == "-" else ids[0]
        self.qbt_id = "" if ids[1] == "-" else ids[1]
        self.sync_id = "" if ids[2] == "-" else ids[2]
        self.proxy_id = "" if len(ids) < 4 or ids[3] == "-" else ids[3]
        return True

    def check_prepare(self) -> None:
        """Phase 1: runtime, inventory, DNS, Gluetun env, namespaces, ports, probes."""
        try:
            init_rc, selected, _, identity = resolve_runtime_init(
                str(self.state_dir), "", "", access=self.access
            )
        except (OSError, ValueError):
            self.unknown("could not resolve the selected container runtime")
            return
        if init_rc != 0 or selected is None:
            self.unknown("could not resolve the selected container runtime")
            return
        self.engine = selected["engine"]
        self.name = selected["name"]
        self.endpoint = selected["endpoint"]
        self.runtime_json = json.dumps(selected, separators=(",", ":"))
        self.identity = identity
        os.environ["STACK_RUNTIME_TARGET"] = self.runtime_json
        os.environ["STACK_RUNTIME_PROJECT"] = str(self.state_dir)

        preflight_rc = runtime_preflight(
            self.engine, self.name, self.endpoint, access=self.access
        )
        if preflight_rc == 0:
            if self.engine == "podman":
                self.record_result("PASS", "selected Podman connection is rootless")
        elif preflight_rc == 1:
            self.fail(
                "the selected container runtime violates the runtime requirements"
            )
        else:
            self.unknown("could not inspect the selected container runtime")

        if self.engine == "docker":
            ver_rc, ver_raw = self.engine_bounded(
                10.0,
                65536,
                ["version", "--format", "{{.Server.Version}}"],
                stderr=subprocess.DEVNULL,
            )
            if ver_rc != 0:
                self.unknown("could not determine Docker loopback publication support")
            ok_v, err_msg, err_rc = verify_docker_loopback_version(
                ver_raw.decode("utf-8", errors="replace").strip()
            )
            if not ok_v:
                print(f"stack-helpers: {err_msg}", file=sys.stderr)
                if err_rc == 1:
                    self.fail(
                        "the Docker server cannot guarantee loopback-only publication"
                    )
                self.unknown("could not determine Docker loopback publication support")

        ready_rc, provider, no_trunc, podman_machine = probe_compose_ready(
            self.engine,
            self.name,
            self.endpoint,
            env_file=self.env_file if self.env_file.is_file() else None,
            access=self.access,
        )
        if ready_rc != 0:
            self.unknown("could not select a supported Compose provider")
        self.compose_provider = provider
        self.compose_no_trunc = no_trunc
        self.podman_machine = podman_machine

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
            wireguard_mtu = resolve_wireguard_mtu(env_path, dotenv_raw=raw_map)
        except (OSError, ValueError):
            self.unknown(
                "could not resolve STACK_PROFILE, VPN_PROXY_ENABLED, or VPN_PROXY_PORT"
            )
            return

        self.stack_profile = profile
        self.proxy_enabled = proxy_enabled
        self.proxy_port = proxy_port
        self.socks5_enabled = socks5_enabled
        self.socks5_port = socks5_port
        self.tracker_mode = tracker_mode
        self.trackers_sync_enabled = profile == "full" and tracker_mode == "public"
        self.wireguard_mtu = "" if wireguard_mtu is None else str(wireguard_mtu)
        self.active_services = tuple(
            active_stack_services(
                profile=profile,
                proxy_enabled=proxy_enabled,
                trackers_sync_enabled=self.trackers_sync_enabled,
            )
        )

        if not self._read_service_ids():
            self.unknown("could not read the project's service inventory")
        if not self.gluetun_id:
            self.not_ready("Gluetun has no container in this Compose project")

        if self.stack_profile == "vpn-only":
            for stray_service in ("qbittorrent", "trackers-sync"):
                for prefix in _LABEL_PREFIXES:
                    rc, raw = self.engine_bounded(
                        10.0,
                        65536,
                        [
                            "ps",
                            "-a",
                            "--filter",
                            f"label={prefix}.project={PROJECT_NAME}",
                            "--filter",
                            f"label={prefix}.service={stray_service}",
                            "--format",
                            "{{.ID}}",
                        ],
                        stderr=subprocess.DEVNULL,
                    )
                    if rc != 0:
                        self.unknown(
                            f"could not inspect project labels for unexpected "
                            f"{stray_service} containers"
                        )
                    if raw.decode("utf-8", errors="replace").strip():
                        self.fail(
                            f"unexpected {stray_service} container exists while "
                            "STACK_PROFILE=vpn-only"
                        )
        elif not self.trackers_sync_enabled:
            for prefix in _LABEL_PREFIXES:
                rc, raw = self.engine_bounded(
                    10.0,
                    65536,
                    [
                        "ps",
                        "-a",
                        "--filter",
                        f"label={prefix}.project={PROJECT_NAME}",
                        "--filter",
                        f"label={prefix}.service=trackers-sync",
                        "--format",
                        "{{.ID}}",
                    ],
                    stderr=subprocess.DEVNULL,
                )
                if rc != 0:
                    self.unknown(
                        "could not inspect project labels for unexpected "
                        "trackers-sync containers"
                    )
                if raw.decode("utf-8", errors="replace").strip():
                    self.fail(
                        "unexpected trackers-sync container exists while "
                        "TRACKER_MODE=private"
                    )

        if self.stack_profile == "full":
            if not self.qbt_id:
                self.prepare_not_ready = (
                    "qBittorrent has no container in this Compose project"
                )
            elif self.trackers_sync_enabled and not self.sync_id:
                self.prepare_not_ready = (
                    "tracker synchronizer has no container in this Compose project"
                )
        if self.proxy_enabled and not self.proxy_id and not self.prepare_not_ready:
            self.prepare_not_ready = (
                "vpn-proxy has no container in this Compose project"
            )

        runtime_label = "Docker" if self.engine == "docker" else "Podman"
        dns_rc, dns_raw = self.engine_bounded(
            10.0,
            65536,
            [
                "inspect",
                "--format",
                "{{range .HostConfig.Dns}}{{println .}}{{end}}"
                "#SEARCH#{{println}}"
                "{{range .HostConfig.DnsSearch}}{{println .}}{{end}}",
                self.gluetun_id,
            ],
            stderr=subprocess.DEVNULL,
        )
        if dns_rc != 0:
            self.unknown(
                f"could not inspect {runtime_label}'s DNS upstream configuration"
            )
        container_dns = dns_raw.decode("utf-8", errors="replace").rstrip("\n")
        if container_dns != "1.1.1.1\n#SEARCH#\n.":
            self.fail(
                f"{runtime_label} DNS must use only the explicit 1.1.1.1 upstream "
                "and '.' search domain; recreate the stack with ./start-stack.sh"
            )
        self.pass_msg(
            f"{runtime_label} DNS forwarding stays inside Gluetun's network namespace"
        )

        env_rc, env_raw = self.engine_bounded(
            10.0,
            65536,
            [
                "inspect",
                "--format",
                "{{range .Config.Env}}{{println .}}{{end}}",
                self.gluetun_id,
            ],
            stderr=subprocess.DEVNULL,
        )
        if env_rc != 0:
            self.unknown("could not inspect Gluetun's environment")
        container_env = env_raw.decode("utf-8", errors="replace")

        try:
            exp_resolvers, exp_ads, exp_surv = resolve_dns_config(
                env_path, dotenv_raw=raw_map
            )
            parsed_resolvers = parse_dns_resolvers(exp_resolvers)
            parsed_ads = parse_dns_block_toggle(exp_ads, "DNS_BLOCK_ADS")
            parsed_surv = parse_dns_block_toggle(exp_surv, "DNS_BLOCK_SURVEILLANCE")
        except OSError:
            self.unknown(
                "could not read DNS_UPSTREAM_RESOLVERS, DNS_BLOCK_ADS, or "
                "DNS_BLOCK_SURVEILLANCE configuration"
            )
            return
        except ValueError:
            self.fail(
                "invalid DNS_UPSTREAM_RESOLVERS, DNS_BLOCK_ADS, or "
                "DNS_BLOCK_SURVEILLANCE configuration"
            )
            return

        try:
            fields, violations = gluetun_env_settings(
                container_env,
                proxy_enabled=self.proxy_enabled,
                expected_dns_resolvers=parsed_resolvers,
                expected_block_ads=parsed_ads,
                expected_block_surveillance=parsed_surv,
            )
        except ValueError:
            self.unknown("could not interpret Gluetun's environment")
            return

        vpn_pf, pf_only, sc_only, configured_countries = (
            fields[0] if len(fields) > 0 else "",
            fields[1] if len(fields) > 1 else "",
            fields[2] if len(fields) > 2 else "",
            fields[3] if len(fields) > 3 else "",
        )
        self.configured_countries = configured_countries
        if violations:
            for violation in violations:
                print(f"FAIL: {violation}", file=sys.stderr)
            self.fail(
                "Gluetun's firewall, DNS or control-server settings are unsafe"
            )

        detected_mode = _FLAGS_TO_VPN_MODE.get((vpn_pf, pf_only, sc_only))
        if detected_mode is None:
            self.fail(
                f"Gluetun has an unsupported VPN mode configuration: "
                f"port-forwarding={vpn_pf}, port-forward-only={pf_only}, "
                f"secure-core-only={sc_only}"
            )
            return
        self.detected_vpn_mode = detected_mode

        if self.stack_profile == "vpn-only" and detected_mode == "port-forwarding":
            self.fail(
                "Gluetun must not run in port-forwarding mode under "
                "STACK_PROFILE=vpn-only"
            )
        expected_vpn_mode = os.environ.get("VPN_MODE", "")
        if expected_vpn_mode and expected_vpn_mode != detected_mode:
            self.fail(
                f"Gluetun is running in {detected_mode} mode, "
                f"expected {expected_vpn_mode}"
            )

        if self.wireguard_mtu:
            expected_mtu_line = f"WIREGUARD_MTU={self.wireguard_mtu}"
            if expected_mtu_line in container_env.splitlines():
                self.pass_msg(
                    f"Gluetun container is configured with {expected_mtu_line}"
                )
            else:
                self.fail(
                    f"Gluetun container environment is missing expected "
                    f"{expected_mtu_line}; recreate the stack with ./start-stack.sh"
                )

        self.pass_msg(
            f"Gluetun is configured for {detected_mode} mode with firewall "
            "and DNS-over-TLS containment"
        )

        # Running state checks
        g_rc, g_raw = self.engine_bounded(
            10.0,
            65536,
            ["inspect", "--format", "{{.State.Running}}", self.gluetun_id],
            stderr=subprocess.DEVNULL,
        )
        if g_rc != 0:
            self.unknown(f"could not inspect container {self.gluetun_id}")
        if g_raw.decode("utf-8", errors="replace").strip() != "true":
            self.not_ready(f"container {self.gluetun_id} is not running")

        if self.stack_profile == "full" and self.qbt_id:
            q_rc, q_raw = self.engine_bounded(
                10.0,
                65536,
                ["inspect", "--format", "{{.State.Running}}", self.qbt_id],
                stderr=subprocess.DEVNULL,
            )
            if q_rc != 0:
                self.unknown(f"could not inspect container {self.qbt_id}")
            self.qbt_running = q_raw.decode("utf-8", errors="replace").strip() == "true"
            if not self.qbt_running and not self.prepare_not_ready:
                self.prepare_not_ready = f"container {self.qbt_id} is not running"

        if self.trackers_sync_enabled and self.sync_id:
            s_rc, s_raw = self.engine_bounded(
                10.0,
                65536,
                ["inspect", "--format", "{{.State.Running}}", self.sync_id],
                stderr=subprocess.DEVNULL,
            )
            if s_rc != 0:
                self.unknown(f"could not inspect container {self.sync_id}")
            self.sync_running = (
                s_raw.decode("utf-8", errors="replace").strip() == "true"
            )
            if not self.sync_running and not self.prepare_not_ready:
                self.prepare_not_ready = f"container {self.sync_id} is not running"

        if self.proxy_enabled and self.proxy_id:
            p_rc, p_raw = self.engine_bounded(
                10.0,
                65536,
                ["inspect", "--format", "{{.State.Running}}", self.proxy_id],
                stderr=subprocess.DEVNULL,
            )
            if p_rc != 0:
                self.unknown(f"could not inspect container {self.proxy_id}")
            self.proxy_running = (
                p_raw.decode("utf-8", errors="replace").strip() == "true"
            )
            if not self.proxy_running and not self.prepare_not_ready:
                self.prepare_not_ready = f"container {self.proxy_id} is not running"

        if self.stack_profile == "vpn-only":
            if self.proxy_running:
                self.pass_msg("Gluetun and vpn-proxy are running (VPN-only profile)")
        elif self.trackers_sync_enabled and self.qbt_running and self.sync_running:
            if self.proxy_enabled:
                if self.proxy_running:
                    self.pass_msg(
                        "Gluetun, qBittorrent, tracker synchronizer, and vpn-proxy "
                        "are running"
                    )
            else:
                self.pass_msg(
                    "Gluetun, qBittorrent, and tracker synchronizer are running"
                )
        elif not self.trackers_sync_enabled and self.qbt_running:
            if self.proxy_enabled:
                if self.proxy_running:
                    self.pass_msg(
                        "Gluetun, qBittorrent, and vpn-proxy are running "
                        "(private tracker mode)"
                    )
            else:
                self.pass_msg(
                    "Gluetun and qBittorrent are running (private tracker mode)"
                )

        # Namespace isolation checks
        gluetun_ns = self._observe_namespace(self.gluetun_id)
        if self.stack_profile == "full":
            for cid, active in (
                (self.qbt_id, self.qbt_running),
                (self.sync_id, self.trackers_sync_enabled and self.sync_running),
            ):
                if not cid or not active:
                    continue
                svc_ns = self._observe_namespace(cid)
                if svc_ns != gluetun_ns:
                    self.fail(
                        f"container {cid} does not share Gluetun's network namespace"
                    )
            if self.trackers_sync_enabled and self.qbt_running and self.sync_running:
                self.pass_msg(
                    "qBittorrent and the tracker synchronizer share Gluetun's "
                    "network namespace"
                )
            elif not self.trackers_sync_enabled and self.qbt_running:
                self.pass_msg(
                    "qBittorrent shares Gluetun's network namespace "
                    "(tracker synchronizer omitted)"
                )

        if self.proxy_enabled and self.proxy_running:
            proxy_ns = self._observe_namespace(self.proxy_id)
            if proxy_ns == gluetun_ns:
                self.fail("vpn-proxy must not share Gluetun's network namespace")
            self.pass_msg(
                "vpn-proxy runs in an isolated network namespace outside Gluetun"
            )

        # Health checks
        gh_rc, gh_raw = self.engine_bounded(
            10.0,
            65536,
            ["inspect", "--format", "{{.State.Health.Status}}", self.gluetun_id],
            stderr=subprocess.DEVNULL,
        )
        if gh_rc != 0:
            self.unknown("could not read Gluetun's health status")
        health = gh_raw.decode("utf-8", errors="replace").strip()
        if health == "healthy":
            self.pass_msg("Gluetun reports healthy")
        elif not self.prepare_not_ready:
            self.prepare_not_ready = (
                f"Gluetun health is '{health}', expected 'healthy'"
            )

        if self.proxy_enabled and self.proxy_running:
            ph_rc, ph_raw = self.engine_bounded(
                10.0,
                65536,
                ["inspect", "--format", "{{.State.Health.Status}}", self.proxy_id],
                stderr=subprocess.DEVNULL,
            )
            if ph_rc != 0:
                self.unknown("could not read vpn-proxy's health status")
            proxy_health = ph_raw.decode("utf-8", errors="replace").strip()
            if proxy_health == "healthy":
                self.pass_msg("vpn-proxy reports healthy")
            elif not self.prepare_not_ready:
                self.prepare_not_ready = (
                    f"vpn-proxy health is '{proxy_health}', expected 'healthy'"
                )

        # Published ports
        port_rc, port_raw = self.engine_bounded(
            10.0, 65536, ["port", self.gluetun_id], stderr=subprocess.DEVNULL
        )
        if port_rc != 0:
            self.unknown("could not inspect the project's published ports")
        published_ports = port_raw.decode("utf-8", errors="replace").strip()
        if self.stack_profile == "full":
            if not published_ports:
                r_rc, r_raw = self.engine_bounded(
                    10.0,
                    65536,
                    ["inspect", "--format", "{{.State.Running}}", self.gluetun_id],
                    stderr=subprocess.DEVNULL,
                )
                if r_rc != 0:
                    self.unknown(f"could not inspect container {self.gluetun_id}")
                if r_raw.decode("utf-8", errors="replace").strip() != "true":
                    self.not_ready(f"container {self.gluetun_id} is not running")
            if published_ports != "8080/tcp -> 127.0.0.1:8080":
                print(
                    f"FAIL: unexpected published-port set:\n"
                    f"{published_ports or '  (none)'}",
                    file=sys.stderr,
                )
                self.fail(
                    "qBittorrent Web UI is not published exclusively on 127.0.0.1:8080"
                )
            self.pass_msg("qBittorrent Web UI is host-loopback only")
        else:
            if published_ports:
                print(
                    f"FAIL: unexpected Gluetun published ports in vpn-only profile:\n"
                    f"{published_ports}",
                    file=sys.stderr,
                )
                self.fail("Gluetun must not publish host ports in vpn-only profile")
            self.pass_msg("Gluetun publishes no host ports in vpn-only profile")

        # Proxy ports, DNS search, and internal network isolation
        if self.proxy_enabled and self.proxy_running:
            check_proxy_network_and_ports(self)

        # Host Web UI auth probe
        if self.stack_profile == "full" and self.qbt_running:
            if not self.curl_available:
                self.report(
                    "UNKNOWN",
                    "curl is not installed; the Web UI authentication probe from "
                    "the Mac was not made",
                )
                self.http_unknown = 1
            else:
                rc, status_code = self.curl_bounded(
                    [
                        "--disable",
                        "--noproxy",
                        "*",
                        "-s",
                        "-o",
                        "/dev/null",
                        "-w",
                        "%{http_code}",
                        "--connect-timeout",
                        "10",
                        "--max-time",
                        "20",
                        "-g",
                        "--",
                        "http://127.0.0.1:8080/api/v2/app/version",
                    ]
                )
                webui_status = status_code.strip() if rc == 0 else "000"
                if webui_status == "403":
                    self.pass_msg(
                        "the Web UI refuses unauthenticated requests from the host"
                    )
                elif webui_status == "000":
                    self.report(
                        "UNKNOWN",
                        "the Web UI did not answer a probe from the Mac; "
                        "its authentication was not checked",
                    )
                    self.http_unknown = 1
                else:
                    self.report(
                        "FAIL",
                        f"an unauthenticated host request to the Web UI returned "
                        f"HTTP {webui_status}, expected 403",
                    )
                    self.http_failed = 1

        # Proxy HTTP / CONNECT / SOCKS5h security probes
        if self.proxy_enabled and self.proxy_running:
            check_proxy_live_probes(self)

        # Gluetun control-server lockout probes
        control_all_401 = True
        for control_route in ("/v1/vpn/status", "/v1/publicip/ip"):
            ctrl_rc, ctrl_raw = self.engine_bounded(
                10.0,
                16384,
                [
                    "exec",
                    self.gluetun_id,
                    "sh",
                    "-c",
                    f"timeout -k 2 5 wget --no-config --no-proxy --no-hsts -t 1 "
                    f"--max-redirect=0 -T 4 -qS -O /dev/null "
                    f'http://127.0.0.1:8000{control_route} 2>&1 || [ "$?" -eq 6 ]',
                ],
                stderr=subprocess.DEVNULL,
            )
            ctrl_status = ""
            if ctrl_rc == 0:
                m = _CONTROL_HTTP_RE.match(ctrl_raw.decode("utf-8", errors="replace"))
                if m:
                    ctrl_status = m.group(1)
            if ctrl_status == "401":
                continue
            control_all_401 = False
            if len(ctrl_status) == 3 and ctrl_status.startswith("2"):
                self.report(
                    "FAIL",
                    f"Gluetun allowed an unauthenticated control request to "
                    f"{control_route} (HTTP {ctrl_status})",
                )
                self.http_failed = 1
            else:
                self.report(
                    "UNKNOWN",
                    f"could not verify Gluetun control authentication for "
                    f"{control_route} (expected HTTP 401)",
                )
                self.http_unknown = 1
        if control_all_401:
            self.pass_msg("Gluetun refused the unauthenticated control request")

    def finish(self, code: int) -> int:
        """Write optional report and history after the verdict; never alters code."""
        trigger = os.environ.get("STACK_CHECK_TRIGGER", "")
        history_dir: Path | None = self.state_dir
        if trigger == "startup" and code in (2, 5):
            history_dir = None
        report_file_env = os.environ.get("STACK_CHECKER_REPORT_FILE", "")
        monitored = bool(report_file_env) and trigger != "startup"
        if not report_file_env and history_dir is None:
            return code
        with suppress(Exception):
            report_path = Path(report_file_env) if report_file_env else None
            report = write_checker_report(
                report_path,
                code,
                self.detected_vpn_mode,
                http_failed=self.http_failed,
                http_unknown=self.http_unknown,
                stack_profile=self.stack_profile,
                proxy_enabled=self.proxy_enabled,
                proxy_port=self.proxy_port,
                proxy_failed=self.proxy_failed,
                proxy_unknown=self.proxy_unknown,
                tracker_mode=self.tracker_mode,
                socks5_enabled=self.socks5_enabled,
                socks5_port=self.socks5_port,
                socks5_failed=self.socks5_failed,
                socks5_unknown=self.socks5_unknown,
                qbt_data=self.qbt_fragment,
                ipv4_data=self.ipv4_fragment,
                results=self.results,
            )
            if history_dir is not None:
                record_check(
                    self.code_dir,
                    history_dir,
                    report_path,
                    trigger=trigger,
                    monitored=monitored,
                    report_data=report,
                    results=self.results,
                )
        return code


def _resolve_listen_recheck(state_dir: Path) -> int | None:
    if "LISTEN_RECHECK_SECONDS" in os.environ:
        raw_val = os.environ["LISTEN_RECHECK_SECONDS"]
    else:
        env_path = state_dir / ".env"
        raw_val = ""
        if env_path.is_file() and os.access(env_path, os.R_OK):
            with suppress(OSError, ValueError):
                found = dotenv_value(env_path, "LISTEN_RECHECK_SECONDS")
                if found is not None:
                    raw_val = found
    if not raw_val:
        raw_val = "2"
    if not _NONNEG_INT_RE.fullmatch(raw_val):
        return None
    return int(raw_val)


def _run_phase(fn: object) -> int:
    try:
        fn()  # type: ignore[operator]
    except CheckerExit as exc:
        return exc.code
    return 0


def verb_check_cli(raw: list[str]) -> int:
    """`check-cli -- CODE_DIR [ARGS...]`: run the full live connection check."""
    clean = strip_separator(raw)
    if not clean:
        raise ValueError("check-cli requires a code directory")
    code_dir = Path(clean[0])
    args = clean[1:]
    prog = os.environ.get("GLUETUN_STACK_PROG") or "check-connection.sh"

    for arg in args:
        if arg in ("-h", "--help"):
            _usage(prog)
            return 0
        _usage(prog, stream=sys.stderr)
        print(f"UNKNOWN: unknown argument: {arg}", file=sys.stderr)
        return 2

    show_ips_raw = os.environ.get("SHOW_IPS") or "0"
    if show_ips_raw not in ("0", "1"):
        print("UNKNOWN: SHOW_IPS must be 0 or 1", file=sys.stderr)
        return 2
    show_ips = show_ips_raw == "1"

    home_raw = os.environ.get("GLUETUN_STACK_HOME")
    try:
        state_dir = resolve_state_dir(home_raw, create=False) if home_raw else code_dir
    except (OSError, ValueError):
        print("UNKNOWN: could not resolve stack state directory", file=sys.stderr)
        return 2
    if not state_dir.is_dir():
        print(
            f"UNKNOWN: stack state directory does not exist: {state_dir}",
            file=sys.stderr,
        )
        return 2
    try:
        os.chdir(state_dir)
    except OSError:
        print(
            f"UNKNOWN: could not enter stack state directory: {state_dir}",
            file=sys.stderr,
        )
        return 2

    listen_recheck = _resolve_listen_recheck(state_dir)
    if listen_recheck is None:
        print(
            "UNKNOWN: LISTEN_RECHECK_SECONDS must be a non-negative integer",
            file=sys.stderr,
        )
        return 2

    session = CheckerSession(
        code_dir=code_dir,
        state_dir=state_dir,
        show_ips=show_ips,
        listen_recheck_seconds=listen_recheck,
    )

    saved_signals: dict[int, object] = {}

    def _handle_signal(signum: int, _frame: object) -> None:
        for sig in saved_signals:
            signal.signal(sig, signal.SIG_IGN)
        session.tracker.kill_all_signal_safe(signum)
        raise CheckerSignal(signum)

    saved_signals = install_signal_handlers(_handle_signal)

    fail_fast = os.environ.get("STACK_CHECK_FAIL_FAST", "0") == "1"

    try:
        prepare_status = _run_phase(session.check_prepare)
        if prepare_status != 0:
            return session.finish(prepare_status)

        if fail_fast and (session.http_failed or session.proxy_failed):
            return session.finish(1)

        qbt_status = _run_phase(lambda: check_qbittorrent(session))
        if fail_fast and qbt_status == 1:
            return session.finish(1)

        ipv6_status = _run_phase(lambda: check_ipv6_egress(session))
        if ipv6_status in (3, 4):
            return session.finish(ipv6_status)

        ipv4_status = _run_phase(lambda: check_ipv4_egress(session))
        if ipv4_status in (3, 4):
            return session.finish(ipv4_status)

        if (
            session.http_failed
            or session.proxy_failed
            or qbt_status == 1
            or ipv4_status == 1
        ):
            return session.finish(1)
        containment_unverified = (
            qbt_status == 2
            or ipv6_status == 2
            or session.http_unknown != 0
            or session.proxy_unknown != 0
            or (ipv4_status == 2 and not session.vpn_egress_blocked)
        )
        if session.prepare_not_ready:
            session.report("NOT READY", session.prepare_not_ready)
            if containment_unverified:
                return session.finish(2)
            return session.finish(5)
        if qbt_status == 5:
            if containment_unverified:
                return session.finish(2)
            return session.finish(5)
        if (
            qbt_status != 0
            or session.http_unknown
            or session.proxy_unknown
            or ipv6_status != 0
            or ipv4_status != 0
        ):
            return session.finish(2)
        return session.finish(0)
    except CheckerSignal as exc:
        session.tracker.kill_all(exc.signum)
        if session.active_vm_cidfile is not None:
            cleanup_vm_cidfile(session, session.active_vm_cidfile)
        return 128 + exc.signum
    except Exception as exc:
        session.report("UNKNOWN", f"checker failed unexpectedly: {exc}")
        return session.finish(2)
    finally:
        restore_signal_handlers(saved_signals)
