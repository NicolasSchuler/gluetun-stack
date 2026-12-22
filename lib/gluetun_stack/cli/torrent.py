"""`gluetun-stack torrent`: fail-closed torrent controls."""

from __future__ import annotations

import json
import os
import stat
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack import completion_hooks as hooks
from gluetun_stack.cli.status import collect_stack_status
from gluetun_stack.cli.torrent_labels import (
    label_suffix,
    manage_torrent_label,
    matches_labels,
    validate_category,
    validate_tag,
)
from gluetun_stack.cli.torrent_limits import (
    manage_torrent_limit,
    manage_torrent_schedule,
    manage_torrent_seeding_defaults,
    manage_torrent_share_limits,
    manage_torrent_throttle,
)
from gluetun_stack.cli.torrent_session import (
    TORRENT_ACTIVE_STATES,
    connect_verified_qbt,
    ending_sessions,
    require_verified_qbt_running,
    resolve_torrent_hashes,
)
from gluetun_stack.compose import resolve_tracker_mode
from gluetun_stack.constants import DEFAULT_TRACKER_MODE, SCHEMA_VERSION
from gluetun_stack.errors import UsageError
from gluetun_stack.fs_security import atomic_write_private
from gluetun_stack.monitor_state import probe_monitor_live
from gluetun_stack.qbt_client import (
    TORRENT_COMPLETED_STATES,
    TORRENT_ISSUE_STATES,
    TORRENT_MAX_STDIN_BYTES,
    TORRENT_MAX_STDIN_ITEMS,
    TORRENT_MIN_HASH_PREFIX,
    TORRENT_WEBUI_PORT,
    QbtLoopbackClient,
    read_qbt_password_secret,
    read_torrent_file_safe,
    torrent_is_private,
    validate_magnet_uri,
    validate_torrent_subfolder,
)
from gluetun_stack.status_report import load_existing_status
from gluetun_stack.text_sanitize import printable

if TYPE_CHECKING:
    from typing import Any


_TORRENT_STATE_LABELS: dict[str, str] = {
    "downloading": "Downloading",
    "forcedDL": "Downloading",
    "metaDL": "Metadata",
    "forcedMetaDL": "Metadata",
    "stalledDL": "Stalled",
    "uploading": "Seeding",
    "forcedUP": "Seeding",
    "stalledUP": "Seeding",
    "queuedDL": "Queued",
    "queuedUP": "Queued",
    "checkingDL": "Checking",
    "checkingUP": "Checking",
    "checkingResumeData": "Checking",
    "allocating": "Allocating",
    "moving": "Moving",
    "pausedDL": "Paused",
    "pausedUP": "Paused",
    "stoppedDL": "Paused",
    "stoppedUP": "Paused",
    "missingFiles": "Missing",
    "error": "Error",
}


def _torrent_matches_filter(item: dict[str, Any], filter_name: str) -> bool:
    if filter_name == "all":
        return True
    state = str(item.get("state") or "unknown")
    progress = float(item.get("progress") or 0.0)
    is_completed = progress >= 1.0 or state in TORRENT_COMPLETED_STATES
    if filter_name == "completed":
        return is_completed
    if filter_name == "active":
        return state in TORRENT_ACTIVE_STATES or not is_completed
    if filter_name == "issues":
        if state in TORRENT_ISSUE_STATES or bool(item.get("error")):
            return True
        return (
            state == "stalledDL"
            and int(item.get("num_seeds") or 0) == 0
            and int(item.get("num_complete") or 0) == 0
        )
    return True


def _format_bytes_short(raw: Any) -> str:
    size = max(int(raw or 0), 0)
    if size < 1024:
        return f"{size} B"
    value = float(size) / 1024.0
    for unit in ("KB", "MB", "GB", "TB"):
        if value < 1000.0 or unit == "TB":
            if value >= 100:
                return f"{value:.0f} {unit}"
            if value >= 10:
                return f"{value:.1f} {unit}"
            return f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{size} B"


def _format_eta_short(raw: Any) -> str:
    secs = int(raw or 0)
    if secs <= 0 or secs >= 8_640_000:
        return "-"
    days, rem = divmod(secs, 86_400)
    hours, rem = divmod(rem, 3_600)
    mins, seconds = divmod(rem, 60)
    if days > 0:
        return f"{days}d{hours}h"
    if hours > 0:
        return f"{hours}h{mins}m"
    if mins > 0:
        return f"{mins}m{seconds}s"
    return f"{seconds}s"


def _format_torrent_list_human(
    transfer: dict[str, Any],
    items: list[dict[str, Any]],
    *,
    filter_name: str = "all",
) -> str:
    dl_agg = _format_bytes_short(transfer.get("dl_info_speed", 0))
    up_agg = _format_bytes_short(transfer.get("up_info_speed", 0))
    if not items:
        prefix = (
            f"No {filter_name} torrents." if filter_name != "all" else "No torrents."
        )
        return f"{prefix} (↓ {dl_agg}/s  ↑ {up_agg}/s)\n"
    lines = [
        f"{'HASH':<10} {'STATE':<12} {'PROG':>6} {'SIZE':>9} "
        f"{'DOWN':>11} {'UP':>11} {'ETA':>7}  NAME"
    ]
    for item in items:
        short_hash = str(item.get("hash") or "")[:8]
        raw_state = str(item.get("state") or "unknown")
        state_lbl = _TORRENT_STATE_LABELS.get(raw_state, raw_state)[:12]
        pct = min(max(float(item.get("progress") or 0.0), 0.0), 1.0) * 100.0
        total_size = int(item.get("total_size") or item.get("size") or 0)
        dl_speed = _format_bytes_short(item.get("dlspeed", 0)) + "/s"
        up_speed = _format_bytes_short(item.get("upspeed", 0)) + "/s"
        eta = _format_eta_short(item.get("eta", 0))
        name = printable(item.get("name") or short_hash)
        lines.append(
            f"{short_hash:<10} {state_lbl:<12} {pct:5.1f}% "
            f"{_format_bytes_short(total_size):>9} {dl_speed:>11} {up_speed:>11} "
            f"{eta:>7}  {name}{label_suffix(item)}"
        )
    lines.append(f"\nTotal: {len(items)}  ↓ {dl_agg}/s  ↑ {up_agg}/s")
    return "\n".join(lines) + "\n"


def _torrent_usage(subcmd: str = "") -> str:
    if subcmd == "add":
        return (
            "Usage: gluetun-stack torrent add [--paused] [--subfolder RELPATH] "
            "[--category NAME] [--tag NAME...] [--check] [--json] "
            "TARGET [TARGET...]\n\n"
            "Add magnet URIs, local .torrent files, or '-' to read "
            "newline-delimited targets from stdin."
        )
    if subcmd == "list":
        return (
            "Usage: gluetun-stack torrent list "
            "[--filter active|all|completed|issues] [--category NAME] "
            "[--tag NAME...] [--check] [--json]\n\n"
            "List transfers from the verified local qBittorrent instance."
        )
    if subcmd == "label":
        return (
            "Usage: gluetun-stack torrent label [--category NAME | --no-category] "
            "[--tag NAME...] [--untag NAME...] [--check] [--json] "
            "HASH_OR_PREFIX [HASH_OR_PREFIX...]\n\n"
            "Set or clear the category and tags of matching torrents. Labels "
            "never move files."
        )
    if subcmd in ("pause", "resume", "reannounce", "recheck"):
        return (
            f"Usage: gluetun-stack torrent {subcmd} [--all] [--check] [--json] "
            "[HASH_OR_PREFIX...]\n\n"
            f"{subcmd.capitalize()} matching torrents by full hash, unique prefix "
            f"(>= {TORRENT_MIN_HASH_PREFIX} hex chars), or --all."
        )
    if subcmd == "throttle":
        return (
            "Usage: gluetun-stack torrent throttle [on|off|toggle|status] "
            "[--check] [--json]\n\n"
            "Inspect or toggle global Alternative Speed Limits (Turtle Mode)."
        )
    if subcmd == "limit":
        return (
            "Usage: gluetun-stack torrent limit [--down KIB] [--up KIB] [--alt] "
            "[--hash PREFIX...] [--check] [--json]\n\n"
            "Inspect or set global normal/alternative speed caps (KiB/s; 0 = "
            "unlimited) or per-torrent limits with --hash."
        )
    if subcmd == "schedule":
        return (
            "Usage: gluetun-stack torrent schedule [on|off|status] "
            "[--from HH:MM] [--to HH:MM] "
            "[--days everyday|weekdays|weekends|mon|tue|wed|thu|fri|sat|sun] "
            "[--check] [--json]\n\n"
            "Inspect or configure qBittorrent's Alternative Speed Limits schedule."
        )
    if subcmd == "share-limits":
        return (
            "Usage: gluetun-stack torrent share-limits "
            "[--ratio R|global|unlimited] [--time MIN|global|unlimited] "
            "[--inactive-time MIN|global|unlimited] "
            "[--action default|stop|remove|super-seeding|remove-with-content] "
            "[--mode default|match-any|match-all] [--confirm-delete] "
            "[--check] [--json] HASH [HASH...]\n\n"
            "Inspect or set per-torrent share-ratio and seeding-time limits."
        )
    if subcmd == "seeding-defaults":
        return (
            "Usage: gluetun-stack torrent seeding-defaults "
            "[--ratio R|off] [--time MIN|off] [--inactive-time MIN|off] "
            "[--action stop|remove|super-seeding|remove-with-content] "
            "[--mode match-any|match-all] [--confirm-delete] "
            "[--check] [--json]\n\n"
            "Inspect or update global seeding limits via qBittorrent's Web API."
        )
    if subcmd == "export":
        return (
            "Usage: gluetun-stack torrent export HASH --output PATH [--force] "
            "[--check] [--json]\n\n"
            "Export a torrent's .torrent metadata file safely to PATH."
        )
    if subcmd == "remove":
        return (
            "Usage: gluetun-stack torrent remove [--delete-files] [--check] "
            "[--json] HASH_OR_PREFIX [HASH_OR_PREFIX...]\n\n"
            "Remove matching torrents (keeps downloaded files unless "
            "--delete-files is passed; --all is refused)."
        )
    if subcmd == "watch-events":
        return (
            "Usage: gluetun-stack torrent watch-events [--interval N] [--once] "
            "[--dry-run] [--check] [--json]\n\n"
            "Watch the verified local qBittorrent instance on the host and run\n"
            "configured host-side completion hooks (Finder tags, webhooks, or\n"
            "TORRENT_COMPLETE_COMMAND) when downloads finish."
        )
    if subcmd == "dispatch-completion":
        return (
            "Usage: gluetun-stack torrent dispatch-completion --hash HASH --name NAME "
            "[--category CAT] [--size BYTES] [--content-path PATH] [--save-path PATH] "
            "[--force] [--dry-run] [--json]\n\n"
            "Run configured host-side completion hooks for a single completed torrent."
        )
    if subcmd == "test-hooks":
        return (
            "Usage: gluetun-stack torrent test-hooks [--json]\n\n"
            "Test configured host-side completion hooks with a synthetic payload."
        )
    return (
        "Usage: gluetun-stack torrent <subcommand> [OPTIONS]\n\n"
        "Subcommands:\n"
        "  add                  Add magnet URIs or .torrent files (or stdin '-')\n"
        "  list                 List transfers (--filter active|all|completed|issues)\n"
        "  label                Set or clear a category and tags\n"
        "  pause                Pause torrents by hash prefix or --all\n"
        "  resume               Resume torrents by hash prefix or --all\n"
        "  remove               Remove torrents by hash prefix (keeps files)\n"
        "  throttle             Inspect or toggle Turtle Mode (on|off|toggle|status)\n"
        "  limit                Inspect or set normal/alt/per-torrent speed caps\n"
        "  schedule             Inspect or configure speed schedule (HH:MM, days)\n"
        "  share-limits         Inspect or set per-torrent share ratio & seed time\n"
        "  seeding-defaults     Inspect or set global seeding defaults\n"
        "  reannounce           Force tracker reannounce (--all or hash prefixes)\n"
        "  recheck              Force local piece recheck (--all or hash prefixes)\n"
        "  export               Export .torrent metadata file safely to --output\n"
        "  watch-events         Watch downloads and run host completion hooks\n"
        "  dispatch-completion  Run host completion hooks for one torrent\n"
        "  test-hooks           Test configured host completion hooks"
    )


def _manage_torrent_hooks(
    code_dir: Path,
    state_dir: Path,
    subcmd: str,
    rest: list[str],
    *,
    qbt_port: int,
) -> int:
    as_json = False
    dry_run = False
    force = False
    once = False
    run_live_check = False
    interval = 5
    ev_hash = ""
    ev_name = ""
    ev_category = ""
    ev_size = 0
    ev_content_path = ""
    ev_save_path = ""

    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg == "--json":
            as_json = True
        elif arg == "--dry-run":
            dry_run = True
        elif arg == "--force" and subcmd == "dispatch-completion":
            force = True
        elif arg == "--once" and subcmd == "watch-events":
            once = True
        elif arg == "--check" and subcmd == "watch-events":
            run_live_check = True
        elif subcmd == "watch-events" and (
            arg == "--interval" or arg.startswith("--interval=")
        ):
            raw_i = arg.split("=", 1)[1] if "=" in arg else rest[idx + 1]
            if "=" not in arg:
                idx += 1
            if not raw_i.isdigit() or int(raw_i) < 1 or int(raw_i) > 300:
                raise ValueError("--interval must be an integer from 1 to 300")
            interval = int(raw_i)
        elif subcmd == "dispatch-completion" and (
            arg
            in (
                "--hash",
                "--name",
                "--category",
                "--size",
                "--content-path",
                "--save-path",
            )
            or arg.startswith(
                (
                    "--hash=",
                    "--name=",
                    "--category=",
                    "--size=",
                    "--content-path=",
                    "--save-path=",
                )
            )
        ):
            flag, sep, val = arg.partition("=")
            if not sep:
                idx += 1
                if idx >= len(rest):
                    raise UsageError(f"{flag} requires a value")
                val = rest[idx]
            if flag == "--hash":
                ev_hash = val
            elif flag == "--name":
                ev_name = val
            elif flag == "--category":
                ev_category = val
            elif flag == "--size":
                if not val.isdigit():
                    raise ValueError("--size must be a non-negative integer")
                ev_size = int(val)
            elif flag == "--content-path":
                ev_content_path = val
            elif flag == "--save-path":
                ev_save_path = val
        else:
            raise UsageError(f"unknown torrent {subcmd} option: {arg}")
        idx += 1

    if subcmd == "test-hooks":
        event = {
            "event": "torrent.test",
            "hash": "0" * 40,
            "name": "Gluetun Stack Hook Test",
            "category": "test",
            "size_bytes": 1048576,
            "content_path": "",
            "save_path": "",
        }
        report = hooks.dispatch_completion(
            state_dir, event, force=True, dry_run=dry_run
        )
        if as_json:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            if not report["dispatched"]:
                print(f"NOTE: {report.get('reason', 'no hooks configured')}")
            else:
                for ch_name, ch_res in report["channels"].items():
                    print(f"{ch_name}: {ch_res.get('status')}")
        return 0 if report.get("ok", True) else 1

    if subcmd == "dispatch-completion":
        if not ev_hash or not ev_name:
            raise UsageError("dispatch-completion requires --hash and --name")
        status = collect_stack_status(code_dir, state_dir, probe=False)
        if status.get("state") == "leak":
            raise ValueError("refusing completion hooks while stack is in leak state")
        event = {
            "event": "torrent.completed",
            "hash": ev_hash,
            "name": ev_name,
            "category": ev_category,
            "size_bytes": ev_size,
            "content_path": ev_content_path,
            "save_path": ev_save_path,
        }
        report = hooks.dispatch_completion(
            state_dir, event, force=force, dry_run=dry_run
        )
        if as_json:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            if report.get("deduplicated"):
                print(f"SKIP: {ev_hash[:8]} already dispatched")
            elif not report.get("dispatched"):
                print(f"NOTE: {report.get('reason', 'no hooks configured')}")
            else:
                print(f"DISPATCHED: {printable(ev_name)} ({ev_hash[:8]})")
        return 0 if report.get("ok", True) else 1

    # watch-events
    require_verified_qbt_running(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    password = read_qbt_password_secret(state_dir)
    seen_incomplete: set[str] = set()
    dispatched_events: list[dict[str, Any]] = []
    first_poll = True
    with QbtLoopbackClient(port=qbt_port) as client:
        client.login(password)
        while True:
            mon_live, _, _ = probe_monitor_live(state_dir)
            saved_state = str(load_existing_status(state_dir).get("state") or "")
            if saved_state in ("stopped", "leak") or (
                not mon_live and saved_state != "running"
            ):
                break
            items = client.fetch_torrents()
            current_hashes: set[str] = set()
            for item in items:
                t_hash = str(item.get("hash") or "").strip().lower()
                if not t_hash:
                    continue
                current_hashes.add(t_hash)
                state_str = str(item.get("state") or "")
                progress = float(item.get("progress") or 0.0)
                is_done = progress >= 1.0 or state_str in TORRENT_COMPLETED_STATES
                if not is_done:
                    seen_incomplete.add(t_hash)
                elif (t_hash in seen_incomplete) or (
                    once and first_poll and is_done
                ):
                    seen_incomplete.discard(t_hash)
                    ev = {
                        "event": "torrent.completed",
                        "hash": t_hash,
                        "name": str(item.get("name") or ""),
                        "category": str(item.get("category") or ""),
                        "size_bytes": int(item.get("size") or 0),
                        "content_path": str(item.get("content_path") or ""),
                        "save_path": str(item.get("save_path") or ""),
                    }
                    res = hooks.dispatch_completion(state_dir, ev, dry_run=dry_run)
                    dispatched_events.append(res)
                    if not as_json and res.get("dispatched"):
                        print(f"HOOK: {printable(ev['name'])} ({t_hash[:8]})")
            seen_incomplete.intersection_update(current_hashes)
            first_poll = False
            if once:
                break
            time.sleep(interval)

    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "dispatched": dispatched_events,
                    "count": len(dispatched_events),
                },
                indent=2,
                sort_keys=True,
            )
        )
    return 0


def _manage_torrent_export(
    code_dir: Path, state_dir: Path, rest: list[str], *, qbt_port: int
) -> int:
    as_json = False
    run_live_check = False
    force = False
    output_raw = ""
    positionals: list[str] = []

    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg == "--":
            positionals.extend(rest[idx + 1 :])
            break
        if arg == "--json":
            as_json = True
        elif arg == "--check":
            run_live_check = True
        elif arg == "--force":
            force = True
        elif arg in ("--output", "-o") or arg.startswith("--output="):
            if arg.startswith("--output="):
                output_raw = arg.split("=", 1)[1]
            else:
                idx += 1
                if idx >= len(rest):
                    raise UsageError(f"{arg} requires a file path")
                output_raw = rest[idx]
        elif arg.startswith("-"):
            raise UsageError(f"unknown torrent export option: {arg}")
        else:
            positionals.append(arg)
        idx += 1

    if len(positionals) != 1:
        raise UsageError("torrent export requires exactly one torrent hash prefix")
    if not output_raw:
        raise UsageError("torrent export requires --output PATH")

    out_path = Path(output_raw).expanduser()
    if not out_path.name or out_path.name in (".", ".."):
        raise ValueError("invalid --output file path")
    with suppress(FileNotFoundError):
        existing_stat = os.lstat(out_path)
        if stat.S_ISLNK(existing_stat.st_mode):
            raise ValueError(f"refusing to write through symbolic link: {out_path}")
        if stat.S_ISDIR(existing_stat.st_mode):
            raise ValueError(f"--output path is a directory: {out_path}")
        if not force:
            raise ValueError(
                f"output file already exists (pass --force to overwrite): {out_path}"
            )
    if not out_path.parent.is_dir():
        raise ValueError(f"output parent directory does not exist: {out_path.parent}")

    client = connect_verified_qbt(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    items = client.fetch_torrents()
    resolved = resolve_torrent_hashes(items, positionals)
    target = resolved[0]
    target_hash = str(target.get("hash") or "").lower()
    payload = client.export_torrent(target_hash)
    atomic_write_private(out_path, payload, mode=0o600)

    is_private = torrent_is_private(payload)
    warnings: list[str] = []
    if is_private is True:
        warnings.append(
            "Exported .torrent is marked private and may contain your personal "
            "tracker passkey; do not share it publicly."
        )

    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "hash": target_hash,
                    "output": str(out_path),
                    "bytes": len(payload),
                    "is_private": is_private,
                    "warnings": warnings,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        for warn_msg in warnings:
            print(f"WARN: {warn_msg}", file=sys.stderr)
        print(
            f"PASS: exported {target_hash[:8]} ({len(payload)} bytes) to {out_path}"
        )
    return 0


def manage_torrent(
    code_dir: Path,
    state_dir: Path,
    argv: list[str],
    *,
    qbt_port: int = TORRENT_WEBUI_PORT,
    stdin: Any = None,
) -> int:
    """`gluetun-stack torrent`: dispatch a qBittorrent subcommand; 0 on success.

    Most subcommands need a verified running stack; arguments are checked before
    qBittorrent is contacted, and refusals or API errors exit 1.
    """
    with ending_sessions():
        return _dispatch(code_dir, state_dir, argv, qbt_port=qbt_port, stdin=stdin)


def _dispatch(
    code_dir: Path,
    state_dir: Path,
    argv: list[str],
    *,
    qbt_port: int,
    stdin: Any,
) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(_torrent_usage())
        return 0
    subcmd, rest = argv[0], argv[1:]
    valid_subcmds = (
        "add",
        "list",
        "label",
        "pause",
        "resume",
        "remove",
        "throttle",
        "limit",
        "schedule",
        "share-limits",
        "seeding-defaults",
        "reannounce",
        "recheck",
        "export",
        "watch-events",
        "dispatch-completion",
        "test-hooks",
    )
    if subcmd not in valid_subcmds:
        raise UsageError(f"unknown torrent subcommand: {subcmd}")
    if any(arg in ("-h", "--help") for arg in rest):
        print(_torrent_usage(subcmd))
        return 0
    if subcmd in ("watch-events", "dispatch-completion", "test-hooks"):
        return _manage_torrent_hooks(
            code_dir, state_dir, subcmd, rest, qbt_port=qbt_port
        )
    if subcmd == "throttle":
        return manage_torrent_throttle(code_dir, state_dir, rest, qbt_port=qbt_port)
    if subcmd == "label":
        return manage_torrent_label(code_dir, state_dir, rest, qbt_port=qbt_port)
    if subcmd == "limit":
        return manage_torrent_limit(code_dir, state_dir, rest, qbt_port=qbt_port)
    if subcmd == "schedule":
        return manage_torrent_schedule(code_dir, state_dir, rest, qbt_port=qbt_port)
    if subcmd == "share-limits":
        return manage_torrent_share_limits(
            code_dir, state_dir, rest, qbt_port=qbt_port
        )
    if subcmd == "seeding-defaults":
        return manage_torrent_seeding_defaults(
            code_dir, state_dir, rest, qbt_port=qbt_port
        )
    if subcmd == "export":
        return _manage_torrent_export(code_dir, state_dir, rest, qbt_port=qbt_port)

    as_json = False
    run_live_check = False
    paused = False
    subfolder = ""
    filter_name = "all"
    category = ""
    tags: list[str] = []
    all_flag = False
    delete_files = False
    positionals: list[str] = []

    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg == "--":
            positionals.extend(rest[idx + 1 :])
            break
        if arg == "--json":
            as_json = True
        elif arg == "--check":
            run_live_check = True
        elif subcmd == "add" and arg == "--paused":
            paused = True
        elif subcmd == "add" and (
            arg == "--subfolder" or arg.startswith("--subfolder=")
        ):
            if arg == "--subfolder":
                idx += 1
                if idx >= len(rest):
                    raise UsageError("--subfolder requires a value")
                subfolder = rest[idx]
            else:
                subfolder = arg.split("=", 1)[1]
        elif subcmd in ("add", "list") and (
            arg.partition("=")[0] in ("--category", "--tag")
        ):
            option, equals, value = arg.partition("=")
            if not equals:
                idx += 1
                if idx >= len(rest):
                    raise UsageError(f"{option} requires a value")
                value = rest[idx]
            if option == "--category":
                category = validate_category(value)
            else:
                tags.append(validate_tag(value))
        elif subcmd == "list" and (arg == "--filter" or arg.startswith("--filter=")):
            if arg == "--filter":
                idx += 1
                if idx >= len(rest):
                    raise UsageError("--filter requires a value")
                filter_name = rest[idx]
            else:
                filter_name = arg.split("=", 1)[1]
        elif subcmd in ("pause", "resume", "reannounce", "recheck") and arg == "--all":
            all_flag = True
        elif subcmd == "remove" and arg == "--all":
            raise ValueError(
                "refusing --all on torrent remove; pass explicit hash prefixes"
            )
        elif subcmd == "remove" and arg == "--delete-files":
            delete_files = True
        elif arg.startswith("-") and arg != "-":
            raise UsageError(f"unknown torrent {subcmd} option: {arg}")
        else:
            positionals.append(arg)
        idx += 1

    prepared: list[tuple[str, Any]] = []
    save_path = "/downloads"

    # Validate arguments before connecting so malformed inputs never hit the API.
    if subcmd == "list":
        if positionals:
            raise UsageError(f"unexpected torrent list arguments: {positionals[0]}")
        if filter_name not in ("active", "all", "completed", "issues"):
            raise ValueError("--filter must be one of: active, all, completed, issues")
    elif subcmd == "add":
        if not positionals:
            raise UsageError(
                "torrent add requires at least one magnet URI, .torrent path, or '-'"
            )
        clean_subfolder = validate_torrent_subfolder(subfolder)
        save_path = (
            f"/downloads/{clean_subfolder}" if clean_subfolder else "/downloads"
        )
        raw_targets: list[str] = []
        used_stdin = False
        stream = sys.stdin if stdin is None else stdin
        for target in positionals:
            if target == "-":
                if used_stdin:
                    raise ValueError("'-' may only be specified once")
                used_stdin = True
                raw_text = stream.read(TORRENT_MAX_STDIN_BYTES + 1)
                if len(raw_text.encode("utf-8")) > TORRENT_MAX_STDIN_BYTES:
                    raise ValueError("stdin input exceeds 64 KiB safety limit")
                lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
                if len(lines) > TORRENT_MAX_STDIN_ITEMS:
                    raise ValueError(
                        f"stdin input exceeds {TORRENT_MAX_STDIN_ITEMS} items limit"
                    )
                raw_targets.extend(lines)
            else:
                raw_targets.append(target)
        if not raw_targets:
            raise ValueError("no torrent targets supplied")
        prepared: list[tuple[str, Any]] = []
        for target in raw_targets:
            if target.lower().startswith("magnet:?"):
                uri, info_hash = validate_magnet_uri(target)
                prepared.append(("magnet", (uri, info_hash)))
            else:
                file_path = Path(target).expanduser()
                filename, payload = read_torrent_file_safe(file_path)
                prepared.append(("file", (filename, payload)))
    elif subcmd in ("pause", "resume", "reannounce", "recheck"):
        if all_flag and positionals:
            raise UsageError(f"cannot combine --all with hash arguments on {subcmd}")
        if not all_flag and not positionals:
            raise UsageError(
                f"torrent {subcmd} requires --all or at least one hash prefix"
            )
    elif subcmd == "remove" and not positionals:
        raise UsageError("torrent remove requires at least one hash prefix")

    client = connect_verified_qbt(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )

    if subcmd == "list":
        transfer, items = client.fetch_snapshot()
        filtered = [
            item
            for item in items
            if _torrent_matches_filter(item, filter_name)
            and matches_labels(item, category, tags)
        ]
        if as_json:
            print(
                json.dumps(
                    {
                        "schema_version": SCHEMA_VERSION,
                        "filter": filter_name,
                        "transfer": transfer,
                        "count": len(filtered),
                        "torrents": filtered,
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            sys.stdout.write(
                _format_torrent_list_human(transfer, filtered, filter_name=filter_name)
            )
        return 0

    if subcmd == "add":
        env_path = state_dir / ".env"
        try:
            active_tracker_mode = resolve_tracker_mode(env_path, environ={})
        except (OSError, ValueError):
            active_tracker_mode = DEFAULT_TRACKER_MODE
        added: list[dict[str, Any]] = []
        add_warnings: list[str] = []
        for kind, data in prepared:
            if kind == "magnet":
                uri, info_hash = data
                if active_tracker_mode == "private":
                    add_warnings.append(
                        f"Magnet link [{info_hash[:8]}] added in private-tracker "
                        "mode: DHT and PeX are disabled, so metadata retrieval may "
                        "stall unless the magnet includes a working tracker."
                    )
                client.add_magnet(
                    uri,
                    save_path=save_path,
                    paused=paused,
                    category=category,
                    tags=tags,
                )
                added.append({"kind": "magnet", "info_hash": info_hash})
            else:
                filename, payload = data
                is_private = torrent_is_private(payload)
                if active_tracker_mode == "public" and is_private is True:
                    add_warnings.append(
                        f"Private torrent '{printable(filename)}' added "
                        "in public-tracker mode: global DHT, PeX, and public "
                        "tracker sync are active. Many private trackers require "
                        "Private Trackers mode."
                    )
                elif active_tracker_mode == "private" and is_private is False:
                    add_warnings.append(
                        f"Public torrent '{printable(filename)}' added "
                        "in private-tracker mode: DHT, PeX, and automatic public "
                        "tracker injection are disabled."
                    )
                client.add_torrent_file(
                    filename,
                    payload,
                    save_path=save_path,
                    paused=paused,
                    category=category,
                    tags=tags,
                )
                entry: dict[str, Any] = {"kind": "file", "filename": filename}
                if is_private is not None:
                    entry["is_private"] = is_private
                added.append(entry)
        if as_json:
            print(
                json.dumps(
                    {
                        "schema_version": SCHEMA_VERSION,
                        "added": added,
                        "category": category,
                        "paused": paused,
                        "save_path": save_path,
                        "tags": tags,
                        "tracker_mode": active_tracker_mode,
                        "warnings": add_warnings,
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            for warn_msg in add_warnings:
                print(f"WARN: {warn_msg}", file=sys.stderr)
            state_note = " (paused)" if paused else ""
            labels = [
                item["info_hash"][:8]
                if item["kind"] == "magnet"
                else printable(item["filename"])
                for item in added
            ]
            if len(labels) == 1:
                print(
                    f"PASS: added 1 torrent to {save_path}{state_note} [{labels[0]}]"
                )
            else:
                print(f"PASS: added {len(added)} torrent(s) to {save_path}{state_note}")
                for label in labels:
                    print(f"  - {label}")
        return 0

    items = client.fetch_torrents()
    targets_resolved = (
        items if all_flag else resolve_torrent_hashes(items, positionals)
    )
    hashes = [str(item.get("hash") or "").lower() for item in targets_resolved]

    if subcmd == "pause":
        client.pause(hashes)
    elif subcmd == "resume":
        client.resume(hashes)
    elif subcmd == "reannounce":
        client.reannounce(hashes)
    elif subcmd == "recheck":
        client.recheck(hashes)
    elif subcmd == "remove":
        client.remove(hashes, delete_files=delete_files)

    if as_json:
        payload_out: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "action": subcmd,
            "count": len(hashes),
            "hashes": hashes,
        }
        if subcmd == "remove":
            payload_out["delete_files"] = delete_files
        print(json.dumps(payload_out, indent=2, sort_keys=True))
    else:
        suffix = " (files deleted)" if subcmd == "remove" and delete_files else ""
        print(f"PASS: {subcmd} applied to {len(hashes)} torrent(s){suffix}")
    return 0
