"""Speed caps, schedules and share limits for `torrent`."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

from gluetun_stack.cli.torrent_session import (
    active_tracker_mode,
    connect_verified_qbt,
    resolve_torrent_hashes,
)
from gluetun_stack.constants import SCHEMA_VERSION
from gluetun_stack.dotenv import dotenv_value
from gluetun_stack.errors import UsageError
from gluetun_stack.text_sanitize import printable

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any


_SCHEDULER_DAYS_BY_NAME: dict[str, int] = {
    "everyday": 0,
    "weekdays": 1,
    "weekends": 2,
    "mon": 3,
    "tue": 4,
    "wed": 5,
    "thu": 6,
    "fri": 7,
    "sat": 8,
    "sun": 9,
}


_SCHEDULER_DAYS_LABELS: dict[int, str] = {
    v: k for k, v in _SCHEDULER_DAYS_BY_NAME.items()
}


_SHARE_ACTION_TO_API: dict[str, str] = {
    "default": "Default",
    "stop": "Stop",
    "remove": "Remove",
    "super-seeding": "EnableSuperSeeding",
    "remove-with-content": "RemoveWithContent",
}


# Verified against upstream qBittorrent src/webui/api/appcontroller.cpp:
# 0=Stop, 1=Remove, 2=EnableSuperSeeding, 3=RemoveWithContent.
_SHARE_ACTION_TO_MAX_RATIO_ACT: dict[str, int] = {
    "stop": 0,
    "remove": 1,
    "super-seeding": 2,
    "remove-with-content": 3,
}


_MAX_RATIO_ACT_TO_NAME: dict[int, str] = {
    v: k for k, v in _SHARE_ACTION_TO_MAX_RATIO_ACT.items()
}


_SHARE_MODE_TO_API: dict[str, str] = {
    "default": "Default",
    "match-any": "MatchAny",
    "match-all": "MatchAll",
}


def _parse_nonneg_kib(raw: str, flag: str) -> int:
    trimmed = raw.strip()
    if not trimmed.isdigit():
        raise ValueError(f"{flag} must be a non-negative integer KiB/s (0 = unlimited)")
    value = int(trimmed)
    if value > 10_000_000:
        raise ValueError(f"{flag} exceeds safety upper bound (10,000,000 KiB/s)")
    return value * 1024


def _parse_hhmm(raw: str, flag: str) -> tuple[int, int]:
    parts = raw.strip().split(":")
    if len(parts) != 2 or not (parts[0].isdigit() and parts[1].isdigit()):
        raise ValueError(f"{flag} must use HH:MM format (00:00-23:59)")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"{flag} must be a valid 24-hour time (00:00-23:59)")
    return hour, minute


def _parse_per_torrent_ratio(raw: str) -> float:
    low = raw.strip().lower()
    if low == "global":
        return -2.0
    if low == "unlimited":
        return -1.0
    try:
        val = float(low)
    except ValueError as exc:
        raise ValueError(
            "--ratio must be a non-negative number, 'global', or 'unlimited'"
        ) from exc
    if val < 0 or val > 10_000:
        raise ValueError("--ratio must be between 0 and 10000")
    return val


def _parse_per_torrent_minutes(raw: str, flag: str) -> int:
    low = raw.strip().lower()
    if low == "global":
        return -2
    if low == "unlimited":
        return -1
    if not low.isdigit():
        raise ValueError(
            f"{flag} must be a non-negative integer (minutes), 'global', or 'unlimited'"
        )
    val = int(low)
    if val > 525_600:
        raise ValueError(f"{flag} exceeds 1-year (525600 minutes) upper bound")
    return val


def _format_speed_cap(bytes_per_sec: int) -> str:
    if bytes_per_sec <= 0:
        return "Unlimited"
    return f"{bytes_per_sec // 1024} KiB/s"


def _format_limit_sentinel(value: float | int, *, unit: str = "") -> str:
    if value == -2:
        return "global"
    if value == -1:
        return "unlimited"
    if isinstance(value, float):
        return f"{value:.2f}{unit}"
    return f"{value}{unit}"


def manage_torrent_throttle(
    code_dir: Path, state_dir: Path, rest: list[str], *, qbt_port: int
) -> int:
    """`torrent throttle on|off|toggle|status`: switch alternative speed limits."""
    as_json = False
    run_live_check = False
    positionals: list[str] = []
    for arg in rest:
        if arg == "--json":
            as_json = True
        elif arg == "--check":
            run_live_check = True
        elif arg.startswith("-"):
            raise UsageError(f"unknown torrent throttle option: {arg}")
        else:
            positionals.append(arg)
    if len(positionals) > 1:
        raise UsageError(f"unexpected torrent throttle argument: {positionals[1]}")
    action = positionals[0].lower() if positionals else "status"
    if action not in ("on", "off", "toggle", "status"):
        raise UsageError("torrent throttle expects one of: on, off, toggle, status")

    client = connect_verified_qbt(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    before = client.speed_limits_mode()
    should_toggle = (
        (action == "on" and not before)
        or (action == "off" and before)
        or action == "toggle"
    )
    changed = False
    if should_toggle:
        client.toggle_speed_limits_mode()
        changed = True
    after = client.speed_limits_mode() if changed else before
    prefs = client.fetch_preferences()
    alt_dl = max(int(prefs.get("alt_dl_limit") or 0), 0)
    alt_up = max(int(prefs.get("alt_up_limit") or 0), 0)

    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "action": action,
                    "turtle_mode": after,
                    "changed": changed,
                    "alt_dl_limit_bytes": alt_dl,
                    "alt_up_limit_bytes": alt_up,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        state_lbl = "ON" if after else "OFF"
        print(
            f"Turtle Mode: {state_lbl} "
            f"(alt caps: ↓ {_format_speed_cap(alt_dl)}, "
            f"↑ {_format_speed_cap(alt_up)})"
        )
    return 0


def manage_torrent_limit(
    code_dir: Path, state_dir: Path, rest: list[str], *, qbt_port: int
) -> int:
    """`torrent limit`: show or set global, alternative, or per-torrent speed caps."""
    as_json = False
    run_live_check = False
    is_alt = False
    down_bytes: int | None = None
    up_bytes: int | None = None
    hash_queries: list[str] = []

    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg == "--json":
            as_json = True
        elif arg == "--check":
            run_live_check = True
        elif arg == "--alt":
            is_alt = True
        elif arg in ("--down", "--up", "--hash") or arg.startswith(
            ("--down=", "--up=", "--hash=")
        ):
            flag, sep, val = arg.partition("=")
            if not sep:
                idx += 1
                if idx >= len(rest):
                    raise UsageError(f"{flag} requires a value")
                val = rest[idx]
            if flag == "--down":
                down_bytes = _parse_nonneg_kib(val, "--down")
            elif flag == "--up":
                up_bytes = _parse_nonneg_kib(val, "--up")
            else:
                hash_queries.append(val)
        else:
            raise UsageError(f"unknown torrent limit option: {arg}")
        idx += 1

    if is_alt and hash_queries:
        raise ValueError("--alt cannot be combined with --hash")

    client = connect_verified_qbt(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )

    if hash_queries:
        items = client.fetch_torrents()
        resolved = resolve_torrent_hashes(items, hash_queries)
        hashes = [str(item.get("hash") or "").lower() for item in resolved]
        if down_bytes is not None or up_bytes is not None:
            client.set_torrent_limits(hashes, dl_bytes=down_bytes, ul_bytes=up_bytes)
            items = client.fetch_torrents()
            resolved = resolve_torrent_hashes(items, hashes)
        out_items = [
            {
                "hash": str(item.get("hash") or "").lower(),
                "name": str(item.get("name") or ""),
                "dl_limit_bytes": max(int(item.get("dl_limit") or 0), 0),
                "up_limit_bytes": max(int(item.get("up_limit") or 0), 0),
            }
            for item in resolved
        ]
        if as_json:
            print(
                json.dumps(
                    {
                        "schema_version": SCHEMA_VERSION,
                        "scope": "torrent",
                        "updated": down_bytes is not None or up_bytes is not None,
                        "torrents": out_items,
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            for entry in out_items:
                dl_txt = _format_speed_cap(entry["dl_limit_bytes"])
                ul_txt = _format_speed_cap(entry["up_limit_bytes"])
                print(
                    f"{entry['hash'][:8]}  ↓ {dl_txt}  ↑ {ul_txt}  "
                    f"{printable(entry['name'])}"
                )
        return 0

    patch: dict[str, Any] = {}
    if down_bytes is not None:
        patch["alt_dl_limit" if is_alt else "dl_limit"] = down_bytes
    if up_bytes is not None:
        patch["alt_up_limit" if is_alt else "up_limit"] = up_bytes
    if patch:
        client.set_preferences(patch)

    prefs = client.fetch_preferences()
    turtle = client.speed_limits_mode()
    dl_lim = max(int(prefs.get("dl_limit") or 0), 0)
    up_lim = max(int(prefs.get("up_limit") or 0), 0)
    alt_dl = max(int(prefs.get("alt_dl_limit") or 0), 0)
    alt_up = max(int(prefs.get("alt_up_limit") or 0), 0)
    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "scope": "alt" if is_alt else "global",
                    "updated": bool(patch),
                    "turtle_mode": turtle,
                    "dl_limit_bytes": dl_lim,
                    "up_limit_bytes": up_lim,
                    "alt_dl_limit_bytes": alt_dl,
                    "alt_up_limit_bytes": alt_up,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(
            f"Normal limits: ↓ {_format_speed_cap(dl_lim)}  "
            f"↑ {_format_speed_cap(up_lim)}"
        )
        print(
            f"Turtle limits: ↓ {_format_speed_cap(alt_dl)}  "
            f"↑ {_format_speed_cap(alt_up)} "
            f"(Turtle Mode: {'ON' if turtle else 'OFF'})"
        )
    return 0


def manage_torrent_schedule(
    code_dir: Path, state_dir: Path, rest: list[str], *, qbt_port: int
) -> int:
    """`torrent schedule`: show or set the alternative-speed scheduler window."""
    as_json = False
    run_live_check = False
    enable_toggle: bool | None = None
    from_hm: tuple[int, int] | None = None
    to_hm: tuple[int, int] | None = None
    days_code: int | None = None

    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg == "--json":
            as_json = True
        elif arg == "--check":
            run_live_check = True
        elif arg in ("on", "off", "status"):
            if arg == "on":
                enable_toggle = True
            elif arg == "off":
                enable_toggle = False
        elif arg in ("--from", "--to", "--days") or arg.startswith(
            ("--from=", "--to=", "--days=")
        ):
            flag, sep, val = arg.partition("=")
            if not sep:
                idx += 1
                if idx >= len(rest):
                    raise UsageError(f"{flag} requires a value")
                val = rest[idx]
            if flag == "--from":
                from_hm = _parse_hhmm(val, "--from")
            elif flag == "--to":
                to_hm = _parse_hhmm(val, "--to")
            else:
                key = val.strip().lower()
                if key not in _SCHEDULER_DAYS_BY_NAME:
                    valid = ", ".join(_SCHEDULER_DAYS_BY_NAME)
                    raise ValueError(f"--days must be one of: {valid}")
                days_code = _SCHEDULER_DAYS_BY_NAME[key]
        else:
            raise UsageError(f"unknown torrent schedule option: {arg}")
        idx += 1

    patch: dict[str, Any] = {}
    if enable_toggle is not None:
        patch["scheduler_enabled"] = enable_toggle
    if from_hm is not None:
        # Upstream qBittorrent ignores schedule_from_hour unless paired with min.
        patch["schedule_from_hour"] = from_hm[0]
        patch["schedule_from_min"] = from_hm[1]
    if to_hm is not None:
        patch["schedule_to_hour"] = to_hm[0]
        patch["schedule_to_min"] = to_hm[1]
    if days_code is not None:
        patch["scheduler_days"] = days_code

    client = connect_verified_qbt(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    if patch:
        client.set_preferences(patch)

    prefs = client.fetch_preferences()
    tz_label = dotenv_value(state_dir / ".env", "TZ") or "UTC"
    enabled = bool(prefs.get("scheduler_enabled", False))
    fh = int(prefs.get("schedule_from_hour") or 0)
    fm = int(prefs.get("schedule_from_min") or 0)
    th = int(prefs.get("schedule_to_hour") or 0)
    tm = int(prefs.get("schedule_to_min") or 0)
    dcode = int(prefs.get("scheduler_days") or 0)
    dname = _SCHEDULER_DAYS_LABELS.get(dcode, str(dcode))

    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "updated": bool(patch),
                    "enabled": enabled,
                    "from": f"{fh:02d}:{fm:02d}",
                    "to": f"{th:02d}:{tm:02d}",
                    "days": dname,
                    "scheduler_days": dcode,
                    "tz": tz_label,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(
            f"Speed Schedule: {'ON' if enabled else 'OFF'} "
            f"({fh:02d}:{fm:02d}-{th:02d}:{tm:02d}, {dname}, TZ={tz_label})"
        )
    return 0


def manage_torrent_share_limits(
    code_dir: Path, state_dir: Path, rest: list[str], *, qbt_port: int
) -> int:
    """`torrent share-limits`: show or set per-torrent ratio and seeding limits.

    Unset fields keep current values; remove-with-content needs --confirm-delete.
    """
    as_json = False
    run_live_check = False
    confirm_delete = False
    ratio_opt: float | None = None
    time_opt: int | None = None
    inactive_opt: int | None = None
    action_opt: str | None = None
    mode_opt: str | None = None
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
        elif arg == "--confirm-delete":
            confirm_delete = True
        elif arg in (
            "--ratio",
            "--time",
            "--inactive-time",
            "--action",
            "--mode",
        ) or arg.startswith(
            ("--ratio=", "--time=", "--inactive-time=", "--action=", "--mode=")
        ):
            flag, sep, val = arg.partition("=")
            if not sep:
                idx += 1
                if idx >= len(rest):
                    raise UsageError(f"{flag} requires a value")
                val = rest[idx]
            if flag == "--ratio":
                ratio_opt = _parse_per_torrent_ratio(val)
            elif flag == "--time":
                time_opt = _parse_per_torrent_minutes(val, "--time")
            elif flag == "--inactive-time":
                inactive_opt = _parse_per_torrent_minutes(val, "--inactive-time")
            elif flag == "--action":
                key = val.strip().lower()
                if key not in _SHARE_ACTION_TO_API:
                    valid = ", ".join(_SHARE_ACTION_TO_API)
                    raise ValueError(f"--action must be one of: {valid}")
                action_opt = _SHARE_ACTION_TO_API[key]
            else:
                key = val.strip().lower()
                if key not in _SHARE_MODE_TO_API:
                    valid = ", ".join(_SHARE_MODE_TO_API)
                    raise ValueError(f"--mode must be one of: {valid}")
                mode_opt = _SHARE_MODE_TO_API[key]
        elif arg.startswith("-"):
            raise UsageError(f"unknown torrent share-limits option: {arg}")
        else:
            positionals.append(arg)
        idx += 1

    if not positionals:
        raise UsageError("torrent share-limits requires at least one hash prefix")
    if action_opt == "RemoveWithContent" and not confirm_delete:
        raise ValueError(
            "refusing --action remove-with-content without --confirm-delete "
            "(deletes downloaded files automatically once limits are reached)"
        )

    is_write = any(
        x is not None
        for x in (ratio_opt, time_opt, inactive_opt, action_opt, mode_opt)
    )
    client = connect_verified_qbt(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    items = client.fetch_torrents()
    resolved = resolve_torrent_hashes(items, positionals)

    warnings: list[str] = []
    tracker_mode = active_tracker_mode(state_dir)
    if is_write:
        if tracker_mode == "private" and (
            (ratio_opt is not None and ratio_opt >= 0)
            or (time_opt is not None and time_opt >= 0)
            or (inactive_opt is not None and inactive_opt >= 0)
        ):
            warnings.append(
                "Private-tracker mode is active: verify these share limits "
                "satisfy your tracker's minimum ratio and seed-time rules to "
                "avoid Hit-and-Run warnings."
            )
        for item in resolved:
            t_hash = str(item.get("hash") or "").lower()
            cur_ratio = float(item.get("ratio_limit", -2))
            cur_time = int(item.get("seeding_time_limit", -2))
            cur_inactive = int(item.get("inactive_seeding_time_limit", -2))
            cur_action = str(item.get("share_limit_action") or "Default")
            cur_mode = str(item.get("share_limits_mode") or "Default")
            client.set_share_limits(
                [t_hash],
                ratio_limit=cur_ratio if ratio_opt is None else ratio_opt,
                seeding_time_limit=cur_time if time_opt is None else time_opt,
                inactive_seeding_time_limit=(
                    cur_inactive if inactive_opt is None else inactive_opt
                ),
                share_limit_action=cur_action if action_opt is None else action_opt,
                share_limits_mode=cur_mode if mode_opt is None else mode_opt,
            )

    out_rows: list[dict[str, Any]] = []
    for item in resolved:
        eff_ratio = (
            float(item.get("ratio_limit", -2)) if ratio_opt is None else ratio_opt
        )
        eff_time = (
            int(item.get("seeding_time_limit", -2)) if time_opt is None else time_opt
        )
        eff_inactive = (
            int(item.get("inactive_seeding_time_limit", -2))
            if inactive_opt is None
            else inactive_opt
        )
        eff_action = (
            str(item.get("share_limit_action") or "Default")
            if action_opt is None
            else action_opt
        )
        eff_mode = (
            str(item.get("share_limits_mode") or "Default")
            if mode_opt is None
            else mode_opt
        )
        out_rows.append(
            {
                "hash": str(item.get("hash") or "").lower(),
                "name": str(item.get("name") or ""),
                "ratio_limit": eff_ratio,
                "seeding_time_limit": eff_time,
                "inactive_seeding_time_limit": eff_inactive,
                "share_limit_action": eff_action,
                "share_limits_mode": eff_mode,
            }
        )

    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "updated": is_write,
                    "count": len(out_rows),
                    "torrents": out_rows,
                    "warnings": warnings,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        for warn_msg in warnings:
            print(f"WARN: {warn_msg}", file=sys.stderr)
        for row in out_rows:
            r_txt = _format_limit_sentinel(row["ratio_limit"])
            t_txt = _format_limit_sentinel(row["seeding_time_limit"], unit="m")
            in_txt = _format_limit_sentinel(
                row["inactive_seeding_time_limit"], unit="m"
            )
            print(
                f"{row['hash'][:8]}  ratio={r_txt}  time={t_txt}  inactive={in_txt}"
                f"  action={row['share_limit_action']}  mode={row['share_limits_mode']}"
                f"  {printable(row['name'])}"
            )
    return 0


def manage_torrent_seeding_defaults(
    code_dir: Path, state_dir: Path, rest: list[str], *, qbt_port: int
) -> int:
    """`torrent seeding-defaults`: show or set global seeding limits.

    remove-with-content needs --confirm-delete; refusals exit 1.
    """
    as_json = False
    run_live_check = False
    confirm_delete = False
    patch: dict[str, Any] = {}
    action_key: str | None = None

    idx = 0
    while idx < len(rest):
        arg = rest[idx]
        if arg == "--json":
            as_json = True
        elif arg == "--check":
            run_live_check = True
        elif arg == "--confirm-delete":
            confirm_delete = True
        elif arg in (
            "--ratio",
            "--time",
            "--inactive-time",
            "--action",
            "--mode",
        ) or arg.startswith(
            ("--ratio=", "--time=", "--inactive-time=", "--action=", "--mode=")
        ):
            flag, sep, val = arg.partition("=")
            if not sep:
                idx += 1
                if idx >= len(rest):
                    raise UsageError(f"{flag} requires a value")
                val = rest[idx]
            low = val.strip().lower()
            if flag == "--ratio":
                if low == "off":
                    patch["max_ratio_enabled"] = False
                else:
                    try:
                        ratio_val = float(low)
                    except ValueError as exc:
                        raise ValueError(
                            "--ratio must be a non-negative number or 'off'"
                        ) from exc
                    if ratio_val < 0 or ratio_val > 10_000:
                        raise ValueError("--ratio must be between 0 and 10000")
                    patch["max_ratio_enabled"] = True
                    patch["max_ratio"] = ratio_val
            elif flag == "--time":
                if low == "off":
                    patch["max_seeding_time_enabled"] = False
                elif low.isdigit() and int(low) <= 525_600:
                    patch["max_seeding_time_enabled"] = True
                    patch["max_seeding_time"] = int(low)
                else:
                    raise ValueError(
                        "--time must be a non-negative integer (minutes) or 'off'"
                    )
            elif flag == "--inactive-time":
                if low == "off":
                    patch["max_inactive_seeding_time_enabled"] = False
                elif low.isdigit() and int(low) <= 525_600:
                    patch["max_inactive_seeding_time_enabled"] = True
                    patch["max_inactive_seeding_time"] = int(low)
                else:
                    raise ValueError(
                        "--inactive-time must be a non-negative integer "
                        "(minutes) or 'off'"
                    )
            elif flag == "--action":
                if low not in _SHARE_ACTION_TO_MAX_RATIO_ACT:
                    valid = ", ".join(_SHARE_ACTION_TO_MAX_RATIO_ACT)
                    raise ValueError(f"--action must be one of: {valid}")
                action_key = low
                patch["max_ratio_act"] = _SHARE_ACTION_TO_MAX_RATIO_ACT[low]
            else:
                if low not in ("match-any", "match-all"):
                    raise ValueError("--mode must be one of: match-any, match-all")
                patch["share_limits_mode"] = _SHARE_MODE_TO_API[low]
        else:
            raise UsageError(f"unknown torrent seeding-defaults option: {arg}")
        idx += 1

    if action_key == "remove-with-content" and not confirm_delete:
        raise ValueError(
            "refusing --action remove-with-content without --confirm-delete "
            "(deletes downloaded files automatically once limits are reached)"
        )

    client = connect_verified_qbt(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    if patch:
        client.set_preferences(patch)

    prefs = client.fetch_preferences()
    warnings: list[str] = []
    if patch and active_tracker_mode(state_dir) == "private" and (
        patch.get("max_ratio_enabled")
        or patch.get("max_seeding_time_enabled")
        or patch.get("max_inactive_seeding_time_enabled")
    ):
        warnings.append(
            "Private-tracker mode is active: ensure global seeding limits "
            "comply with your private trackers' Hit-and-Run rules."
        )

    act_code = int(prefs.get("max_ratio_act") or 0)
    act_name = _MAX_RATIO_ACT_TO_NAME.get(act_code, str(act_code))
    summary = {
        "schema_version": SCHEMA_VERSION,
        "updated": bool(patch),
        "max_ratio_enabled": bool(prefs.get("max_ratio_enabled", False)),
        "max_ratio": float(prefs.get("max_ratio", -1)),
        "max_seeding_time_enabled": bool(prefs.get("max_seeding_time_enabled", False)),
        "max_seeding_time": int(prefs.get("max_seeding_time", -1)),
        "max_inactive_seeding_time_enabled": bool(
            prefs.get("max_inactive_seeding_time_enabled", False)
        ),
        "max_inactive_seeding_time": int(prefs.get("max_inactive_seeding_time", -1)),
        "max_ratio_act": act_code,
        "action": act_name,
        "share_limits_mode": str(prefs.get("share_limits_mode") or "MatchAny"),
        "warnings": warnings,
    }

    if as_json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        for warn_msg in warnings:
            print(f"WARN: {warn_msg}", file=sys.stderr)
        ratio_txt = (
            f"{summary['max_ratio']:.2f}" if summary["max_ratio_enabled"] else "off"
        )
        time_txt = (
            f"{summary['max_seeding_time']}m"
            if summary["max_seeding_time_enabled"]
            else "off"
        )
        inactive_txt = (
            f"{summary['max_inactive_seeding_time']}m"
            if summary["max_inactive_seeding_time_enabled"]
            else "off"
        )
        print(
            f"Global Seeding Defaults: ratio={ratio_txt}  time={time_txt}  "
            f"inactive={inactive_txt}  action={act_name}  "
            f"mode={summary['share_limits_mode']}"
        )
    return 0
