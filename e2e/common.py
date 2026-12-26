"""Shared safety interlocks, isolation guards, redaction, and reporting for E2E runs."""

from __future__ import annotations

import atexit
import dataclasses
import datetime as dt
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB_DIR = REPO_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from gluetun_stack.diagnose_redact import (  # noqa: E402
    build_diagnostic_path_replacements,
    collect_local_secret_scrub_values,
    redact_diagnostic_text,
)
from gluetun_stack.fs_security import (  # noqa: E402
    ensure_owned_subdir,
    open_dir_fd,
    read_safe_text,
    write_secret_atomically,
)

ENGINE_E2E_ENV = "GLUETUN_ENGINE_E2E"
LIVE_E2E_ENV = "GLUETUN_LIVE_E2E"
DEFAULT_PROJECT_NAME = "gluetun-stack"
HARDWARE_INTERFACE_RE = re.compile(r"(en|bridge)[0-9]+")
E2E_CACHE_SUBDIR = Path(".cache") / "gluetun-stack-e2e"
RAW_FAULT_RULE_COMMENT = "gluetun-e2e-fault-guard"


class E2ESafetyError(RuntimeError):
    """Raised when a pre-flight safety interlock or isolation boundary fails."""


@dataclasses.dataclass(slots=True)
class ScenarioResult:
    name: str
    status: str  # "PASS", "FAIL", "SKIP"
    duration_seconds: float
    detail: str = ""


@dataclasses.dataclass(slots=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    duration_seconds: float


def require_opt_in_env(
    env_var: str, *, environ: Mapping[str, str] | None = None
) -> None:
    """Require explicit operator opt-in (`=1`) before touching live runtimes."""
    env = os.environ if environ is None else environ
    if env.get(env_var, "").strip() != "1":
        raise E2ESafetyError(
            f"Refusing to run live E2E checks without explicit {env_var}=1 opt-in."
        )


def validate_isolated_home(
    candidate: str | Path,
    *,
    home_dir: Path | None = None,
    repo_root: Path = REPO_ROOT,
) -> Path:
    """Verify GLUETUN_STACK_HOME lives strictly inside $HOME/.cache/gluetun-stack-e2e/.

    Refuses the repository checkout, the default ~/.local/share/gluetun-stack
    production state directory, and /tmp (not mounted by default in macOS VMs).
    """
    home = (Path.home() if home_dir is None else home_dir).resolve()
    repo = repo_root.resolve()
    raw_path = Path(candidate).expanduser()
    resolved = raw_path.resolve(strict=False)

    # Reject /tmp and /private/tmp explicitly (macOS VMs typically mount $HOME only).
    for forbidden_tmp in (Path("/tmp"), Path("/private/tmp")):  # noqa: S108
        if resolved == forbidden_tmp or forbidden_tmp in resolved.parents:
            raise E2ESafetyError(
                f"Isolated E2E home must not live under /tmp ({resolved}); "
                "use a directory under ~/.cache/gluetun-stack-e2e/ so macOS VMs "
                "can bind-mount it."
            )

    # Reject repository root and anything inside it.
    if resolved == repo or repo in resolved.parents:
        raise E2ESafetyError(
            f"Isolated E2E home must not be inside the repository checkout ({repo})."
        )

    # Reject production default state directory.
    prod_default = (home / ".local" / "share" / "gluetun-stack").resolve()
    if resolved == prod_default or prod_default in resolved.parents:
        raise E2ESafetyError(
            "Refusing to run E2E against the production state directory "
            f"({prod_default})."
        )

    # Enforce containment strictly inside $HOME/.cache/gluetun-stack-e2e/.
    allowed_root = (home / E2E_CACHE_SUBDIR).resolve(strict=False)
    if resolved == allowed_root or allowed_root not in resolved.parents:
        raise E2ESafetyError(
            "Isolated E2E home must be a dedicated subdirectory inside "
            f"{allowed_root} (got {resolved})."
        )

    return resolved


def default_isolated_home(run_label: str, *, home_dir: Path | None = None) -> Path:
    """Build a fresh validated isolated E2E home directory path."""
    home = (Path.home() if home_dir is None else home_dir).resolve()
    safe_label = re.sub(r"[^A-Za-z0-9_.-]+", "-", run_label).strip("-") or "run"
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%d-%H%M%S")
    candidate = home / E2E_CACHE_SUBDIR / f"{safe_label}-{stamp}-{os.getpid()}"
    return validate_isolated_home(candidate, home_dir=home)


def ensure_loopback_ports_free(ports: Sequence[int]) -> None:
    """Verify none of the required 127.0.0.1 TCP ports are already listening."""
    busy: list[int] = []
    for port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.4)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                busy.append(port)
    if busy:
        port_list = ", ".join(str(p) for p in busy)
        raise E2ESafetyError(
            f"Loopback port(s) already in use on 127.0.0.1: {port_list}. "
            "Stop any existing stack or service before running E2E."
        )


def check_no_active_macos_vpn(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    platform_name: str | None = None,
) -> None:
    """Abort if this Mac's internet traffic goes through a VPN app.

    Only hardware interfaces count as direct. VPN apps use `utun*` or, like
    Viscosity, a virtual Ethernet pair (`feth*`), so a list of known tunnel
    names would miss some. Both halves of IPv4 are asked because such apps
    replace the default route with 0.0.0.0/1 and 128.0.0.0/1.
    """
    plat = sys.platform if platform_name is None else platform_name
    if plat != "darwin":
        return
    for destination in ("1.1.1.1", "128.0.0.1"):
        proc = runner(
            ["/sbin/route", "-n", "get", destination],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0:
            continue
        for line in proc.stdout.splitlines():
            key, _, value = line.strip().partition(":")
            iface = value.strip()
            if key == "interface" and not HARDWARE_INTERFACE_RE.fullmatch(iface):
                raise E2ESafetyError(
                    f"This Mac's internet traffic goes through {iface}, which looks "
                    "like a VPN app. Disconnect it before running live E2E tests."
                )


def engine_base_cmd(engine: str, target_name: str = "") -> list[str]:
    """Return engine CLI prefix pinned to a specific context or Podman connection."""
    if engine == "docker":
        return ["docker", "--context", target_name] if target_name else ["docker"]
    if engine == "podman":
        return ["podman", "--connection", target_name] if target_name else ["podman"]
    raise E2ESafetyError(f"Unsupported container engine: {engine!r}")


def check_no_existing_stack_containers(
    engine: str,
    target_name: str = "",
    *,
    project_name: str = DEFAULT_PROJECT_NAME,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    """Abort if the target engine already has any gluetun-stack containers."""
    cmd = [
        *engine_base_cmd(engine, target_name),
        "ps",
        "-a",
        "--filter",
        f"label=com.docker.compose.project={project_name}",
        "--format",
        "{{.Names}}",
    ]
    proc = runner(cmd, capture_output=True, text=True, timeout=15, check=False)
    if proc.returncode != 0:
        raise E2ESafetyError(
            f"Could not query {engine} ({target_name or 'default'}): "
            f"{(proc.stderr or proc.stdout).strip()}"
        )
    names = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if names:
        raise E2ESafetyError(
            f"Existing {project_name} container(s) found on {engine} "
            f"({target_name or 'default'}): {', '.join(names)}. "
            "Stop the existing stack or use a dedicated VM profile before E2E."
        )


def collect_image_digests(
    engine: str,
    target_name: str,
    images: Sequence[str],
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, str]:
    """Record RepoDigests for pulled container images for reproducible reports."""
    digests: dict[str, str] = {}
    base = engine_base_cmd(engine, target_name)
    for image in images:
        proc = runner(
            [*base, "image", "inspect", "--format", "{{json .RepoDigests}}", image],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            digests[image] = proc.stdout.strip()
        else:
            digests[image] = "unavailable"
    return digests


def build_raw_fault_rule_args(
    *,
    action: str,
    chain: str = "OUTPUT",
    match_args: Sequence[str],
    comment: str = RAW_FAULT_RULE_COMMENT,
) -> list[str]:
    """Build a strictly marked `raw`-table iptables command (never filter/flush).

    Uses `-t raw` + `-m comment --comment ...` so Gluetun's `filter` table
    firewall parser is never disturbed and exact-rule deletion is guaranteed.
    """
    if action not in ("-I", "-D", "-C"):
        raise ValueError(f"Unsupported iptables action: {action!r} (never flush)")
    if chain not in ("OUTPUT", "PREROUTING"):
        raise ValueError(f"Unsupported raw-table chain: {chain!r}")
    for token in match_args:
        if token in ("-F", "--flush", "-X", "--delete-chain", "-P", "--policy"):
            raise ValueError(f"Forbidden destructive iptables flag: {token!r}")
    return [
        "iptables",
        "-t",
        "raw",
        action,
        chain,
        *match_args,
        "-m",
        "comment",
        "--comment",
        comment,
        "-j",
        "DROP",
    ]


def build_self_test_hole_args(action: str) -> list[str]:
    """Open or close the firewall for UDP to one documentation address (RFC 5737).

    No host has this address, so the hole proves something without leaking.
    `gluetun/observer.py` sends its test packets there.
    """
    if action not in ("-I", "-D"):
        raise ValueError("The self-test hole can only be inserted or deleted.")
    return [
        "iptables",
        action,
        "OUTPUT",
        *("-d", "198.51.100.77", "-p", "udp", "-j", "ACCEPT"),
    ]


def build_in_container_watchdog_shell(
    delete_cmd: Sequence[str], ttl_seconds: int
) -> str:
    """Build a self-cleaning shell watchdog that removes an injected rule."""
    if ttl_seconds < 1 or ttl_seconds > 300:
        raise ValueError("Fault watchdog TTL must be between 1 and 300 seconds.")
    if list(delete_cmd) != build_self_test_hole_args("-D") and (
        "-t" not in delete_cmd or "raw" not in delete_cmd or "-D" not in delete_cmd
    ):
        raise ValueError("Watchdog command must delete a specific raw-table rule.")
    quoted = " ".join(_sh_quote(part) for part in delete_cmd)
    return f"sleep {ttl_seconds}; {quoted} >/dev/null 2>&1 || true"


def _sh_quote(token: str) -> str:
    return "'" + token.replace("'", "'\"'\"'") + "'"


def redact_text(
    text: str,
    *,
    extra_secrets: Sequence[str] = (),
    state_dir: Path | None = None,
) -> str:
    """Redact all secrets, credentials, private paths, and public IPs."""
    secrets_set = {s for s in extra_secrets if s}
    path_replacements: list[tuple[str, str]] = []
    if state_dir is not None:
        if state_dir.exists():
            secrets_set.update(collect_local_secret_scrub_values(state_dir))
        path_replacements = build_diagnostic_path_replacements(REPO_ROOT, state_dir)
    return redact_diagnostic_text(
        text,
        redact_ips=True,
        path_replacements=path_replacements,
        secret_literals=secrets_set,
    )


def run_stack_command(
    argv: Sequence[str],
    *,
    state_dir: Path,
    extra_env: Mapping[str, str] | None = None,
    stdin_text: str | None = None,
    timeout: int = 300,
) -> CommandResult:
    """Execute a command against the isolated GLUETUN_STACK_HOME."""
    env = dict(os.environ)
    env["GLUETUN_STACK_HOME"] = str(state_dir)
    if extra_env:
        env.update(extra_env)
    start = time.monotonic()
    proc = subprocess.run(  # noqa: S603
        list(argv),
        cwd=str(REPO_ROOT),
        env=env,
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return CommandResult(
        returncode=proc.returncode,
        stdout=proc.stdout,
        stderr=proc.stderr,
        duration_seconds=time.monotonic() - start,
    )


class CleanupRegistry:
    """Registers atexit + SIGINT/SIGTERM cleanup callbacks (e.g. stop-stack.sh)."""

    def __init__(self) -> None:
        self._callbacks: list[Callable[[], None]] = []
        self._ran = False
        self._installed = False

    def add(self, callback: Callable[[], None]) -> None:
        self._callbacks.append(callback)

    def install(self) -> None:
        if self._installed:
            return
        self._installed = True
        atexit.register(self.run_all)
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, self._handle_signal)

    def _handle_signal(self, signum: int, _frame: Any) -> None:
        self.run_all()
        raise SystemExit(128 + signum)

    def run_all(self) -> None:
        if self._ran:
            return
        self._ran = True
        for callback in reversed(self._callbacks):
            with suppress(Exception):
                callback()


def initialize_isolated_stack_home(
    *,
    engine: str,
    target: str,
    state_dir: Path,
    downloads_dir: Path,
    vpn_mode: str = "port-forwarding",
    countries: str = "Switzerland,Iceland,Norway,Netherlands,Sweden",
    wg_conf: Path | None = None,
    wg_key_file: Path | None = None,
) -> CommandResult:
    """Initialize an isolated E2E home using either --wg-conf or --wg-key-file."""
    downloads_dir.mkdir(parents=True, exist_ok=True)
    if wg_conf is not None:
        return run_stack_command(
            [
                str(REPO_ROOT / "gluetun-stack"),
                "init",
                "--non-interactive",
                "--runtime",
                engine,
                "--context" if engine == "docker" else "--connection",
                target,
                "--downloads",
                str(downloads_dir),
                "--wg-conf",
                str(wg_conf),
                "--mode",
                vpn_mode,
                "--countries",
                countries,
                "--skip-qbt-password",
                "--skip-dry-run",
                "--force",
            ],
            state_dir=state_dir,
            timeout=60,
        )

    if wg_key_file is None:
        raise E2ESafetyError("Supply either --wg-conf or --wg-key-file.")

    # Copy the existing mode-0600 key directly into the isolated home's mode-0700
    # secrets/ directory without ever logging or printing its value.
    key_text = read_safe_text(wg_key_file, max_bytes=4096).strip()
    state_fd = open_dir_fd(state_dir)
    try:
        secrets_fd = ensure_owned_subdir(state_fd, "secrets", 0o700)
        try:
            write_secret_atomically(secrets_fd, "wireguard_private_key", key_text)
        finally:
            os.close(secrets_fd)
    finally:
        os.close(state_fd)

    # Pin runtime and write base .env in the isolated home.
    sel = run_stack_command(
        [
            str(REPO_ROOT / "gluetun-stack"),
            "runtime",
            "select",
            "--runtime",
            engine,
            "--context" if engine == "docker" else "--connection",
            target,
            "--json",
        ],
        state_dir=state_dir,
        timeout=30,
    )
    if sel.returncode != 0:
        return sel
    return run_stack_command(
        [
            str(REPO_ROOT / "gluetun-stack"),
            "config",
            "set",
            "--downloads",
            str(downloads_dir),
            "--tz",
            "UTC",
            "--vpn-mode",
            vpn_mode,
            "--countries",
            countries,
            "--json",
        ],
        state_dir=state_dir,
        timeout=30,
    )


def create_isolated_home(state_dir: Path) -> Path:
    """Create a validated isolated E2E home directory with owner-only mode 0700."""
    validated = validate_isolated_home(state_dir)
    validated.mkdir(mode=0o700, parents=True, exist_ok=True)
    with suppress(OSError):
        validated.chmod(0o700)
    return validated


def register_isolated_home_cleanup(
    registry: CleanupRegistry, state_dir: Path
) -> None:
    """Remove an auto-created isolated E2E home after stack teardown finishes.

    Register BEFORE `register_stack_stop_cleanup` because CleanupRegistry runs
    callbacks in LIFO order.
    """
    validated = validate_isolated_home(state_dir)

    def _remove_home() -> None:
        if validated.exists():
            shutil.rmtree(validated, ignore_errors=True)

    registry.add(_remove_home)


def register_stack_stop_cleanup(
    registry: CleanupRegistry, state_dir: Path
) -> None:
    """Always run `./stop-stack.sh --timeout 0` on exit or interruption."""

    def _stop() -> None:
        stop_script = REPO_ROOT / "stop-stack.sh"
        if not stop_script.is_file():
            return
        env = dict(os.environ)
        env["GLUETUN_STACK_HOME"] = str(state_dir)
        subprocess.run(  # noqa: S603
            [str(stop_script), "--timeout", "0"],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )

    registry.add(_stop)


def format_markdown_report(
    *,
    suite_title: str,
    engine: str,
    target_name: str,
    results: Sequence[ScenarioResult],
    image_digests: Mapping[str, str] | None = None,
    state_dir: Path | None = None,
    extra_secrets: Sequence[str] = (),
    run_date: str | None = None,
) -> str:
    """Format a redacted docs/live-test-results.md-compatible markdown summary."""
    date_label = run_date or dt.datetime.now(dt.UTC).strftime("%Y-%m-%d")
    passed = sum(1 for r in results if r.status == "PASS")
    failed = sum(1 for r in results if r.status == "FAIL")
    skipped = sum(1 for r in results if r.status == "SKIP")

    lines = [
        f"## {suite_title} ({date_label})",
        "",
        f"- **Runtime:** `{engine}` ({target_name or 'default'})",
        f"- **Summary:** {passed} passed, {failed} failed, {skipped} skipped",
    ]
    if image_digests:
        lines.append("- **Image RepoDigests:**")
        for image, digest in sorted(image_digests.items()):
            lines.append(f"  - `{image}`: `{digest}`")
    lines.extend(
        [
            "",
            "| Scenario | Status | Duration | Notes |",
            "| --- | --- | --- | --- |",
        ]
    )
    for item in results:
        safe_detail = redact_text(
            item.detail.replace("\n", " ").replace("|", "\\|"),
            extra_secrets=extra_secrets,
            state_dir=state_dir,
        )
        lines.append(
            f"| {item.name} | **{item.status}** | {item.duration_seconds:.1f}s "
            f"| {safe_detail} |"
        )
    lines.append("")
    return redact_text(
        "\n".join(lines),
        extra_secrets=extra_secrets,
        state_dir=state_dir,
    )
