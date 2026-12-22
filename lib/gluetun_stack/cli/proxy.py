"""`gluetun-stack proxy` and `run`: the shared VPN proxy."""

from __future__ import annotations

import fcntl
import json
import os
import shlex
import subprocess
from typing import TYPE_CHECKING

from gluetun_stack.cli.engine import (
    ensure_qbt_not_running,
    find_service_container_id,
    pinned_engine_cmd,
)
from gluetun_stack.cli.status import collect_stack_status
from gluetun_stack.compose import resolve_socks5_config, resolve_stack_topology
from gluetun_stack.constants import SCHEMA_VERSION, VPN_CLIENTS_NETWORK
from gluetun_stack.errors import CommandTimeout, UsageError
from gluetun_stack.lifecycle import acquire_lifecycle_flock, lifecycle_guard
from gluetun_stack.netns import port_in_use
from gluetun_stack.process import run_bounded
from gluetun_stack.text_sanitize import format_bytes_human
from gluetun_stack.vpn_proxy import (
    audit_proxy_clients,
    ensure_proxy_secrets,
    read_proxy_client_credentials,
    validate_network_internal,
)

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any


def _build_proxy_url(state_dir: Path, port: int, *, scheme: str = "http") -> str:
    from urllib.parse import quote

    if scheme not in ("http", "socks5h"):
        raise ValueError("scheme must be 'http' or 'socks5h'")
    user, password = read_proxy_client_credentials(state_dir)
    return (
        f"{scheme}://{quote(user, safe='')}:{quote(password, safe='')}"
        f"@127.0.0.1:{port}"
    )


def _proxy_env_dict(
    proxy_url: str, *, socks5_url: str | None = None
) -> dict[str, str]:
    all_proxy = socks5_url if socks5_url is not None else proxy_url
    return {
        "HTTP_PROXY": proxy_url,
        "HTTPS_PROXY": proxy_url,
        "ALL_PROXY": all_proxy,
        "http_proxy": proxy_url,
        "https_proxy": proxy_url,
        "all_proxy": all_proxy,
        "NO_PROXY": "",
        "no_proxy": "",
    }


def _network_is_absent(cmd: list[str], env: dict[str, str], name: str) -> bool:
    """Tell a missing network from an engine that doesn't answer."""
    try:
        status, raw = run_bounded(
            [*cmd, "network", "ls", "--format", "{{.Name}}"], 5.0, 262144, env=env
        )
    except (OSError, ValueError, CommandTimeout):
        return False
    return status == 0 and name not in raw.decode("utf-8", errors="replace").split()


def _audit_external_proxy_clients(state_dir: Path) -> dict[str, Any]:
    pinned = pinned_engine_cmd(state_dir)
    if pinned is None:
        raise ValueError(
            "could not verify saved container runtime; run `gluetun-stack start` "
            "or start your container VM first"
        )
    cmd, clean_env = pinned
    clients_network = VPN_CLIENTS_NETWORK
    try:
        net_rc, net_raw = run_bounded(
            [*cmd, "network", "inspect", clients_network],
            5.0,
            262144,
            env=clean_env,
        )
    except (OSError, ValueError, CommandTimeout) as exc:
        raise ValueError(f"could not inspect {clients_network}: {exc}") from None

    if net_rc != 0:
        if not _network_is_absent(cmd, clean_env, clients_network):
            raise ValueError(f"could not inspect {clients_network}")
        return {
            "schema_version": SCHEMA_VERSION,
            "network_present": False,
            "clients_network": clients_network,
            "network_internal": None,
            "gluetun_attached": False,
            "network_issues": [],
            "client_count": 0,
            "clients": [],
            "issues_found": False,
        }

    net_text = net_raw.decode("utf-8", errors="replace")
    network_internal = validate_network_internal(net_text)
    container_ids: set[str] = set()
    try:
        net_parsed = json.loads(net_text)
        net_obj = (
            net_parsed[0]
            if isinstance(net_parsed, list) and net_parsed
            else net_parsed
        )
        if isinstance(net_obj, dict) and isinstance(net_obj.get("Containers"), dict):
            container_ids.update(str(k) for k in net_obj["Containers"])
    except json.JSONDecodeError:
        pass

    try:
        ps_rc, ps_raw = run_bounded(
            [
                *cmd,
                "ps",
                "-a",
                "--no-trunc",
                "--filter",
                f"network={clients_network}",
                "--format",
                "{{.ID}}",
            ],
            5.0,
            65536,
            env=clean_env,
        )
    except (OSError, ValueError, CommandTimeout) as exc:
        raise ValueError(f"could not list attached containers: {exc}") from None
    if ps_rc != 0:
        raise ValueError("could not list attached containers")
    container_ids.update(ps_raw.decode("utf-8", errors="replace").split())

    gluetun_id = find_service_container_id(cmd, clean_env, "gluetun", include_all=True)

    containers: list[dict[str, object]] = []
    if container_ids:
        try:
            ins_rc, ins_raw = run_bounded(
                [*cmd, "inspect", *sorted(container_ids)],
                10.0,
                1048576,
                env=clean_env,
            )
        except (OSError, ValueError, CommandTimeout) as exc:
            raise ValueError(f"could not inspect attached containers: {exc}") from None
        parsed_ins = (
            json.loads(ins_raw.decode("utf-8", errors="replace")) if ins_rc == 0 else []
        )
        containers = [item for item in parsed_ins if isinstance(item, dict)]
        # A container that can't be read must not look like one that isn't there.
        if len(containers) != len(container_ids):
            raise ValueError(
                "could not inspect every attached container; "
                "one may have just stopped, so try again"
            )

    extra_networks: set[str] = set()
    for item in containers:
        raw_net_settings = item.get("NetworkSettings")
        net_settings: dict[str, Any] = (
            raw_net_settings if isinstance(raw_net_settings, dict) else {}
        )
        raw_nets_map = net_settings.get("Networks")
        nets_map: dict[str, Any] = (
            raw_nets_map if isinstance(raw_nets_map, dict) else {}
        )
        for net_name in nets_map:
            if net_name != clients_network:
                extra_networks.add(str(net_name))

    extra_network_internal: dict[str, bool] = {}
    for net_name in sorted(extra_networks):
        try:
            rc, raw = run_bounded(
                [*cmd, "network", "inspect", net_name],
                5.0,
                131072,
                env=clean_env,
            )
            if rc == 0:
                extra_network_internal[net_name] = validate_network_internal(
                    raw.decode("utf-8", errors="replace")
                )
        except (OSError, ValueError, CommandTimeout):
            pass

    report = audit_proxy_clients(
        network_internal,
        containers,
        extra_network_internal=extra_network_internal,
        gluetun_id=gluetun_id,
        clients_network=clients_network,
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "network_present": True,
        **report,
    }


def _format_container_example(
    port: int, *, socks5_enabled: bool = False, socks5_port: int = 1080
) -> str:
    socks5_compose = (
        "      ALL_PROXY: socks5h://<PROXY_USER>:<PROXY_PASS>@vpn-proxy:1080\n"
        if socks5_enabled
        else ""
    )
    body = (
        "# Attach another container exclusively to `gluetun-vpn-clients` "
        "(internal: true).\n"
        "# That network has no default internet route, so the container fails closed\n"
        "# if the VPN stack stops and can reach only `vpn-proxy:8888`"
        + (" and `vpn-proxy:1080`.\n" if socks5_enabled else ".\n")
        + "# Use PROXY_USER and PROXY_PASS stored in "
        "secrets/proxy_client_{user,password}.\n\n"
        "# Docker Compose example:\n"
        "services:\n"
        "  my-client:\n"
        "    image: alpine:latest\n"
        "    networks:\n"
        "      - gluetun-vpn-clients\n"
        "    environment:\n"
        "      HTTP_PROXY: http://<PROXY_USER>:<PROXY_PASS>@vpn-proxy:8888\n"
        "      HTTPS_PROXY: http://<PROXY_USER>:<PROXY_PASS>@vpn-proxy:8888\n"
        + socks5_compose
        + "      NO_PROXY: \"\"\n\n"
        "networks:\n"
        "  gluetun-vpn-clients:\n"
        "    external: true\n\n"
        "# One-off CLI container example (Docker or Podman):\n"
        "#   docker run --rm --network gluetun-vpn-clients \\\n"
        "#     -e HTTP_PROXY='http://<PROXY_USER>:<PROXY_PASS>@vpn-proxy:8888' \\\n"
        "#     -e HTTPS_PROXY='http://<PROXY_USER>:<PROXY_PASS>@vpn-proxy:8888' \\\n"
        "#     curlimages/curl -4 -sS https://api.ipify.org\n"
    )
    socks5_host = (
        f"\n# Host SOCKS5h endpoint: socks5h://127.0.0.1:{socks5_port} "
        "(use `gluetun-stack run --socks5 -- <cmd>` on macOS)"
        if socks5_enabled
        else ""
    )
    return (
        body
        + f"# Host proxy endpoint: http://127.0.0.1:{port} "
        + "(use `gluetun-stack run -- <cmd>` on macOS)"
        + socks5_host
    )


def manage_proxy(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    """`gluetun-stack proxy`: status, URLs, client audit, and credential rotation.

    `clients` returns 1 when an attached container is not isolated;
    `rotate-credentials` holds lifecycle.guard and needs the stack stopped.
    """
    if not argv or argv[0] in ("-h", "--help"):
        print(
            "Usage: gluetun-stack proxy <subcommand> [OPTIONS]\n\n"
            "Subcommands:\n"
            "  status [--json]             Show shared proxy status & telemetry\n"
            "  url [--socks5]              Print authenticated host proxy URL\n"
            "  env [--socks5]              Print POSIX shell export statements\n"
            "  clients [--json]            Audit containers on gluetun-vpn-clients\n"
            "  rotate-credentials [--json] Regenerate mode-600 proxy secrets\n"
            "  container-example           Print internal-network container snippet"
        )
        return 0
    subcmd, rest = argv[0], argv[1:]
    as_json = "--json" in rest
    use_socks5 = "--socks5" in rest
    rest = [item for item in rest if item not in ("--json", "--socks5")]
    if rest:
        raise UsageError(f"unexpected proxy arguments: {' '.join(rest)}")
    if use_socks5 and subcmd not in ("url", "env"):
        raise ValueError("--socks5 is only supported with `proxy url` and `proxy env`")

    env_path = state_dir / ".env" if (state_dir / ".env").is_file() else None
    profile, proxy_enabled, proxy_port = resolve_stack_topology(
        env_path, environ={}
    )
    socks5_enabled, socks5_port = resolve_socks5_config(
        env_path,
        proxy_enabled=proxy_enabled,
        proxy_port=proxy_port,
        environ={},
    )

    if subcmd == "status":
        status = collect_stack_status(
            code_dir, state_dir, probe=False, include_telemetry=True
        )
        payload = {
            "schema_version": SCHEMA_VERSION,
            "profile": profile,
            **status["proxy"],
        }
        if as_json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(f"Enabled:     {'yes' if payload['enabled'] else 'no'}")
            print(f"Profile:     {profile}")
            print(f"Host URL:    {payload['url_redacted']} (authenticated)")
            if payload.get("socks5_enabled"):
                print(
                    f"SOCKS5h URL: {payload['socks5_url_redacted']} (authenticated)"
                )
            else:
                print("SOCKS5h:     disabled")
            container_target = (
                "http://vpn-proxy:8888, socks5h://vpn-proxy:1080"
                if payload.get("socks5_enabled")
                else "http://vpn-proxy:8888"
            )
            print(
                f"Container:   {container_target} "
                f"(network: {payload['clients_network']})"
            )
            creds_label = (
                "present" if payload["credentials_configured"] else "not generated"
            )
            print(f"Credentials: {creds_label}")
            print(f"Reachable:   {'yes' if payload['reachable'] else 'no'}")
            telemetry = payload.get("telemetry")
            if isinstance(telemetry, dict):
                print(
                    f"Telemetry:   {telemetry['active_connections']} active "
                    f"(HTTP {telemetry['active_http_connections']}, "
                    f"SOCKS5h {telemetry['active_socks5_connections']}) · "
                    f"{telemetry['total_connections']} total · "
                    f"↑ {format_bytes_human(telemetry['bytes_sent'])} "
                    f"↓ {format_bytes_human(telemetry['bytes_received'])} · "
                    f"SSRF blocked: {telemetry['ssrf_blocked']} · "
                    f"auth failures: {telemetry['auth_failures']}"
                )
        return 0

    if subcmd == "clients":
        audit = _audit_external_proxy_clients(state_dir)
        if as_json:
            print(json.dumps(audit, indent=2, sort_keys=True))
        else:
            if not audit["network_present"]:
                print(
                    f"Network {audit['clients_network']} is not present "
                    "(start the stack with VPN_PROXY_ENABLED=1 first)."
                )
                return 0
            internal_label = (
                "internal: true" if audit["network_internal"] else "NOT INTERNAL"
            )
            print(
                f"Network: {audit['clients_network']} ({internal_label}) · "
                f"{audit['client_count']} external container(s)"
            )
            for issue in audit["network_issues"]:
                print(f"CRITICAL: {issue}")
            for client in audit["clients"]:
                badge = {
                    "ok": "OK (isolated)",
                    "leak_risk": "LEAK RISK",
                    "critical": "CRITICAL",
                }.get(client["severity"], str(client["severity"]).upper())
                nets = ", ".join(client["networks"]) or "(none)"
                print(
                    f"  - {client['name']} ({client['id']}, {client['status']}): "
                    f"{badge} · networks: {nets}"
                )
                for issue in client["issues"]:
                    print(f"      ! {issue}")
            if not audit["clients"] and not audit["network_issues"]:
                print("  No external containers attached.")
        return 1 if audit["issues_found"] else 0

    if subcmd == "container-example":
        print(
            _format_container_example(
                proxy_port,
                socks5_enabled=socks5_enabled,
                socks5_port=socks5_port,
            )
        )
        return 0

    if subcmd == "rotate-credentials":
        state_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
        guard = lifecycle_guard(state_dir, create=True)
        try:
            acquire_lifecycle_flock(guard)
            try:
                ensure_qbt_not_running(state_dir, code_dir=code_dir)
                ensure_proxy_secrets(state_dir, rotate=True)
            finally:
                fcntl.flock(guard, fcntl.LOCK_UN)
        finally:
            os.close(guard)
        if as_json:
            print(
                json.dumps(
                    {"schema_version": SCHEMA_VERSION, "rotated": True},
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            print("PASS: rotated shared VPN proxy credentials under secrets/")
        return 0

    if subcmd in ("url", "env"):
        if not proxy_enabled:
            raise ValueError(
                "shared VPN proxy is disabled; enable it with "
                "`gluetun-stack config set --proxy on`"
            )
        if use_socks5 and not socks5_enabled:
            raise ValueError(
                "SOCKS5h listener is disabled; enable it with "
                "`gluetun-stack config set --socks5 on`"
            )
        if subcmd == "url":
            if use_socks5:
                print(_build_proxy_url(state_dir, socks5_port, scheme="socks5h"))
            else:
                print(_build_proxy_url(state_dir, proxy_port))
            return 0
        http_url = _build_proxy_url(state_dir, proxy_port)
        socks5_url = (
            _build_proxy_url(state_dir, socks5_port, scheme="socks5h")
            if use_socks5
            else None
        )
        for key, val in _proxy_env_dict(http_url, socks5_url=socks5_url).items():
            print(f"export {key}={shlex.quote(val)}")
        return 0

    raise UsageError(f"unknown proxy subcommand: {subcmd}")


def run_via_proxy(code_dir: Path, state_dir: Path, argv: list[str]) -> int:
    """`gluetun-stack run`: exec COMMAND with proxy variables; replaces this process.

    Refuses (exit 1) unless the monitored stack is ready and the configured proxy
    listens; --check additionally requires a passing check-connection.sh.
    """
    if not argv or argv[0] in ("-h", "--help"):
        print(
            "Usage: gluetun-stack run [--socks5] [--check] [--] COMMAND [ARGS...]\n\n"
            "Run a command with HTTP_PROXY/HTTPS_PROXY/ALL_PROXY pointed at the\n"
            "verified local shared VPN proxy (or ALL_PROXY=socks5h:// with --socks5).\n"
            "Refuses to launch unless the VPN stack and proxy are verified and running."
        )
        return 0

    run_live_check = False
    use_socks5 = False
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--":
            idx += 1
            break
        if arg == "--check":
            run_live_check = True
            idx += 1
            continue
        if arg == "--socks5":
            use_socks5 = True
            idx += 1
            continue
        if arg.startswith("-"):
            raise UsageError(
                f"unknown run option: {arg} (pass `--` before command flags)"
            )
        break
    command = argv[idx:]
    if not command:
        raise UsageError("run requires a COMMAND after options")

    env_path = state_dir / ".env" if (state_dir / ".env").is_file() else None
    _, proxy_enabled, proxy_port = resolve_stack_topology(
        env_path, environ={}
    )
    socks5_enabled, socks5_port = resolve_socks5_config(
        env_path,
        proxy_enabled=proxy_enabled,
        proxy_port=proxy_port,
        environ={},
    )
    if not proxy_enabled:
        raise ValueError(
            "shared VPN proxy is disabled; enable it with "
            "`gluetun-stack config set --proxy on` and restart the stack"
        )
    if use_socks5 and not socks5_enabled:
        raise ValueError(
            "SOCKS5h listener is disabled; enable it with "
            "`gluetun-stack config set --socks5 on` and restart the stack"
        )

    status = collect_stack_status(
        code_dir, state_dir, probe=False, include_telemetry=False
    )
    if (
        status["state"] != "running"
        or not status["monitor"]["running"]
        or not status["monitor"]["ready"]
    ):
        raise ValueError(
            f"refusing to run command: stack is not verified and running "
            f"(state: {status['state']})"
        )
    if not status["proxy"]["enabled"]:
        raise ValueError(
            "refusing to run command: the running stack does not have the "
            "shared VPN proxy enabled"
        )
    running_proxy_port = status["proxy"].get("port")
    if isinstance(running_proxy_port, int) and running_proxy_port != proxy_port:
        raise ValueError(
            f"refusing to run command: configured VPN_PROXY_PORT ({proxy_port}) "
            f"differs from running proxy port ({running_proxy_port}); restart "
            "the stack first"
        )
    if not port_in_use(proxy_port):
        raise ValueError(
            f"refusing to run command: shared VPN proxy is not listening on "
            f"127.0.0.1:{proxy_port}"
        )
    if use_socks5:
        if not status["proxy"].get("socks5_enabled"):
            raise ValueError(
                "refusing to run command: the running stack does not have the "
                "SOCKS5h listener enabled; restart the stack first"
            )
        running_socks5_port = status["proxy"].get("socks5_port")
        if (
            isinstance(running_socks5_port, int)
            and running_socks5_port != socks5_port
        ):
            raise ValueError(
                f"refusing to run command: configured VPN_SOCKS5_PORT ({socks5_port}) "
                f"differs from running SOCKS5h port ({running_socks5_port}); restart "
                "the stack first"
            )
        if not port_in_use(socks5_port):
            raise ValueError(
                f"refusing to run command: SOCKS5h listener is not listening on "
                f"127.0.0.1:{socks5_port}"
            )

    if run_live_check:
        check_env = os.environ.copy()
        if code_dir.resolve() != state_dir.resolve():
            check_env["GLUETUN_STACK_HOME"] = str(state_dir)
        check_res = subprocess.run(  # noqa: S603
            [str(code_dir / "check-connection.sh")],
            cwd=state_dir,
            env=check_env,
            check=False,
        )
        if check_res.returncode != 0:
            raise ValueError(
                f"refusing to run command: live verification failed "
                f"(exit {check_res.returncode})"
            )

    proxy_url = _build_proxy_url(state_dir, proxy_port)
    socks5_url = (
        _build_proxy_url(state_dir, socks5_port, scheme="socks5h")
        if use_socks5
        else None
    )
    child_env = os.environ.copy()
    child_env.update(_proxy_env_dict(proxy_url, socks5_url=socks5_url))
    os.execvpe(command[0], command, child_env)  # noqa: S606
    return 0
