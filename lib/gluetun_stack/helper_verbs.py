"""The shell helper verbs and their dispatcher.

`VERBS` is the single list of verbs the shell scripts may call. Each entry
names the module and handler that implement it, and the module is imported
only when its verb runs, so a helper call pays for one domain module rather
than for all of them. A handler receives the arguments after the verb and
returns the exit status its shell caller relies on; `main` maps the exceptions
a handler may raise to the statuses below.
"""

from __future__ import annotations

import importlib
import sys

from gluetun_stack.errors import CatalogError, CommandTimeout
from gluetun_stack.verb_args import fail

VERBS: dict[str, tuple[str, str]] = {
    "runtime-record": ("runtime", "verb_runtime_record"),
    "runtime-fields": ("runtime", "verb_runtime_fields"),
    "runtime-save": ("runtime", "verb_runtime_save"),
    "runtime-resolve-endpoint": ("runtime", "verb_runtime_resolve_endpoint"),
    "runtime-init": ("runtime", "verb_runtime_init"),
    "runtime-wake-vm": ("vm_wake", "verb_runtime_wake_vm"),
    "runtime-wake-saved-colima": ("vm_wake", "verb_runtime_wake_saved_colima"),
    "compose-ready": ("runtime", "verb_compose_ready"),
    "verified-engine": ("runtime", "verb_verified_engine"),
    "verified-compose": ("runtime", "verb_verified_compose"),
    "compose-files": ("compose", "verb_compose_files"),
    "monitor-inspect-batch": ("compose_checks", "verb_monitor_inspect_batch"),
    "exported-overrides": ("config_schema", "verb_exported_overrides"),
    "monitor-observe": ("observe", "verb_monitor_observe"),
    "signature-changes": ("observe", "verb_signature_changes"),
    "startup-check-save": ("observe", "verb_startup_check_save"),
    "startup-check-take": ("observe", "verb_startup_check_take"),
    "safety-alert": ("safety_alerts", "verb_safety_alert"),
    "emit-progress": ("progress", "verb_emit_progress"),
    "checker-state-write": ("status_report", "verb_checker_state_write"),
    "checker-state-read": ("status_report", "verb_checker_state_read"),
    "checker-exec": ("lifecycle", "verb_checker_exec"),
    "checker-worker": ("lifecycle", "verb_checker_worker"),
    "docker-loopback-version": ("compose", "verb_docker_loopback_version"),
    "runtime-note": ("runtime_notes", "verb_runtime_note"),
    "bounded-output": ("process", "verb_bounded_output"),
    "lifecycle-check": ("lifecycle", "verb_lifecycle_check"),
    "lifecycle-exec": ("lifecycle", "verb_lifecycle_exec"),
    "resolve-state-dir": ("host_paths", "verb_resolve_state_dir"),
    "stage-assets": ("host_paths", "verb_stage_assets"),
    "stack-topology": ("compose", "verb_stack_topology"),
    "stack-dns-config": ("compose", "verb_stack_dns_config"),
    "ensure-proxy-secrets": ("vpn_proxy", "verb_ensure_proxy_secrets"),
    "curl-proxy-config": ("vpn_proxy", "verb_curl_proxy_config"),
    "socks5-probe": ("vpn_proxy", "verb_socks5_probe"),
    "validate-network-internal": ("vpn_proxy", "verb_validate_network_internal"),
    "check-python-syntax": ("host_paths", "verb_check_python_syntax"),
    "validate-compose-mounts": ("compose_checks", "verb_validate_compose_mounts"),
    "compose-settings": ("compose_checks", "verb_compose_settings"),
    "compose-countries": ("compose_checks", "verb_compose_countries"),
    "compose-inventory": ("compose_checks", "verb_compose_inventory"),
    "validate-countries": ("catalog", "verb_validate_countries"),
    "validate-cities": ("catalog", "verb_validate_cities"),
    "validate-hostnames": ("catalog", "verb_validate_hostnames"),
    "validate-wireguard-mtu": ("wireguard", "verb_validate_wireguard_mtu"),
    "parse-link-mtu": ("wireguard", "verb_parse_link_mtu"),
    "servers-for-selection": ("catalog", "verb_servers_for_selection"),
    "countries-for-mode": ("catalog", "verb_countries_for_mode"),
    "write-env": ("dotenv", "verb_write_env"),
    "env-value": ("dotenv", "verb_env_value"),
    "validate-host-paths": ("host_paths", "verb_validate_host_paths"),
    "qbt-config": ("qbt_policy", "verb_qbt_config"),
    "qbt-prepare-config": ("qbt_policy", "verb_qbt_prepare_config"),
    "qbt-sync-watched-folders": ("qbt_policy", "verb_qbt_sync_watched_folders"),
    "qbt-preferences": ("qbt_policy", "verb_qbt_preferences"),
    "canonical-ipv4": ("netns", "verb_canonical_ipv4"),
    "canonical-ipv6": ("netns", "verb_canonical_ipv6"),
    "validate-https-url": ("netns", "verb_validate_https_url"),
    "validate-secret-file": ("host_paths", "verb_validate_secret_file"),
    "sanitize-lines": ("text_sanitize", "verb_sanitize_lines"),
    "ipv6-global-routes": ("netns", "verb_ipv6_global_routes"),
    "control-status": ("netns", "verb_control_status"),
    "gluetun-settings": ("netns", "verb_gluetun_settings"),
    "namespace-snapshot": ("netns", "verb_namespace_snapshot"),
    "proton-server": ("catalog", "verb_proton_server"),
    "port-in-use": ("netns", "verb_port_in_use"),
    "geoip-fresh": ("geoip", "verb_geoip_fresh"),
    "geoip-releases": ("geoip", "verb_geoip_releases"),
    "geoip-install": ("geoip", "verb_geoip_install"),
    "gunzip-bounded": ("geoip", "verb_gunzip_bounded"),
    "write-checker-fragment": ("status_report", "verb_write_checker_fragment"),
    "write-checker-report": ("status_report", "verb_write_checker_report"),
    "checker-report-reason": ("status_report", "verb_checker_report_reason"),
    "confirm-leak-stopped": ("status_report", "verb_confirm_leak_stopped"),
    "journal-append": ("journal", "verb_journal_append"),
    "save-container-log": ("monitor_state", "verb_save_container_log"),
    "write-monitor-status": ("status_report", "verb_write_monitor_status"),
}


def dispatch(command: str, raw: list[str]) -> int:
    """Run one verb's handler; unknown verbs exit 2."""
    entry = VERBS.get(command)
    if entry is None:
        return fail(f"unknown command: {command}", 2)
    module_name, handler_name = entry
    module = importlib.import_module(f"gluetun_stack.{module_name}")
    return getattr(module, handler_name)(raw)


def failure_report(command: str, exc: BaseException) -> tuple[str, int] | None:
    """The message and exit status `main` reports for a handler's exception.

    None means the exception is not an expected failure and must propagate.
    """
    if isinstance(exc, CatalogError):
        return str(exc), 1
    if isinstance(exc, CommandTimeout):
        return str(exc), 2
    if not (
        isinstance(
            exc,
            (EOFError, OSError, ValueError, KeyError, TypeError, RecursionError),
        )
        or (type(exc).__module__ == "zlib" and type(exc).__name__ == "error")
    ):
        return None
    # Messages name the problem without echoing input values back. The
    # dotenv reader keeps its old contract: 1 is an absent key, 2 is input
    # that could not be read.
    runtime_command = command.startswith("runtime-")
    # In the checker, 1 means "observed unsafe". Failing to launch it is not.
    checker_command = command in ("checker-exec", "checker-worker")
    # OSError contains paths and JSON errors contain input offsets; runtime
    # errors stay bounded and never echo an invalid target or record body.
    detail = (
        "could not access safe runtime state"
        if runtime_command and isinstance(exc, OSError)
        else str(exc)
    )
    unmade = command == "env-value" or runtime_command or checker_command
    return f"{command}: {detail}", (2 if unmade else 1)


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point: `stack_helpers.py VERB [ARGS...]`."""
    arguments = sys.argv[1:] if argv is None else argv
    if not arguments or arguments[0] in ("-h", "--help"):
        print(
            "Usage: stack_helpers.py <command> [args...]",
            file=sys.stdout if arguments else sys.stderr,
        )
        return 0 if arguments else 2
    command, rest = arguments[0], arguments[1:]
    try:
        return dispatch(command, rest)
    except Exception as exc:
        report = failure_report(command, exc)
        if report is None:
            raise
        message, status = report
        return fail(message, status)
