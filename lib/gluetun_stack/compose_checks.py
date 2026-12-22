"""Checks over rendered Compose configuration and `compose ps`."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack.compose import summarize_batched_inspect
from gluetun_stack.constants import ALL_STACK_SERVICES, PROXY_SECRET_FILES
from gluetun_stack.verb_args import expect_args, strip_separator

if TYPE_CHECKING:
    from typing import Any


MODE_SWITCHES = ("VPN_PORT_FORWARDING", "PORT_FORWARD_ONLY", "SECURE_CORE_ONLY")


def compose_settings(
    config: dict[str, Any],
    *,
    profile: str = "full",
    watch_enabled: bool | None = None,
    include_extra_vpn: bool = False,
) -> list[str]:
    """The Gluetun selection and the downloads (and optional watch) bind source."""
    services = config["services"]
    environment = services["gluetun"]["environment"]
    lines = [
        str("" if environment.get(key) is None else environment.get(key))
        for key in MODE_SWITCHES
    ]
    countries = environment.get("SERVER_COUNTRIES")
    lines.append(str("" if countries is None else countries))
    if profile == "vpn-only":
        lines.append("")
    else:
        downloads = [
            volume["source"]
            for volume in services["qbittorrent"]["volumes"]
            if volume.get("type") == "bind" and volume.get("target") == "/downloads"
        ]
        if len(downloads) != 1 or "\n" in downloads[0]:
            raise ValueError("expected one line-oriented downloads bind mount")
        lines.append(downloads[0])
    if watch_enabled is not None:
        if profile == "vpn-only" or not watch_enabled:
            lines.append("")
        else:
            watches = [
                volume["source"]
                for volume in services["qbittorrent"]["volumes"]
                if volume.get("type") == "bind" and volume.get("target") == "/watch"
            ]
            if len(watches) != 1 or "\n" in watches[0]:
                raise ValueError("expected one line-oriented watch bind mount")
            lines.append(watches[0])
    if include_extra_vpn:
        for extra_key in ("SERVER_CITIES", "SERVER_HOSTNAMES", "WIREGUARD_MTU"):
            val = environment.get(extra_key)
            lines.append(str("" if val is None else val))
    if any("\n" in line for line in lines):
        raise ValueError("a resolved Gluetun setting spans several lines")
    return lines


STACK_SERVICES = ("gluetun", "qbittorrent", "trackers-sync")


def validate_compose_mounts(
    config: dict[str, Any],
    *,
    state_dir: Path,
    assets_dir: Path,
    profile: str = "full",
    proxy_enabled: bool = False,
    watch_enabled: bool = False,
    trackers_sync_enabled: bool = True,
) -> None:
    """Verify resolved Compose bind mounts and secret paths against expected roots."""
    from pathlib import Path as _Path

    state_root = state_dir.resolve(strict=False)
    assets_root = assets_dir.resolve(strict=False)
    services = config.get("services")
    if not isinstance(services, dict):
        raise TypeError("Compose configuration is missing services")

    def _resolve_src(raw_src: str) -> Path:
        candidate = _Path(raw_src)
        if not candidate.is_absolute():
            candidate = state_root / candidate
        return candidate.resolve(strict=False)

    expected_mounts: list[tuple[str, str, Path, bool]] = [
        ("gluetun", "/gluetun", (state_root / "state").resolve(strict=False), False),
        (
            "gluetun",
            "/gluetun-control",
            (assets_root / "gluetun").resolve(strict=False),
            True,
        ),
        (
            "gluetun",
            "/iptables/post-rules.txt",
            (assets_root / "gluetun/post-rules.txt").resolve(strict=False),
            True,
        ),
    ]
    if profile == "full":
        expected_mounts.append(
            (
                "qbittorrent",
                "/config",
                (state_root / "qbittorrent/config").resolve(strict=False),
                False,
            )
        )
        if trackers_sync_enabled:
            expected_mounts.append(
                (
                    "trackers-sync",
                    "/usr/local/bin/sync-qbittorrent-trackers.sh",
                    (assets_root / "qbittorrent/sync-trackers.sh").resolve(
                        strict=False
                    ),
                    True,
                )
            )
        elif "trackers-sync" in services:
            raise ValueError(
                "service trackers-sync must be omitted when TRACKER_MODE=private"
            )
    elif profile == "vpn-only":
        for forbidden_svc in ("qbittorrent", "trackers-sync"):
            if forbidden_svc in services:
                raise ValueError(
                    f"service {forbidden_svc} must be omitted when "
                    "STACK_PROFILE=vpn-only"
                )
    if proxy_enabled:
        expected_mounts.append(
            (
                "vpn-proxy",
                "/usr/local/bin/proxy-guard.py",
                (assets_root / "gluetun/proxy-guard.py").resolve(strict=False),
                True,
            )
        )

    for service_name, target, expected_source, require_ro in expected_mounts:
        service = services.get(service_name)
        if not isinstance(service, dict):
            raise TypeError(f"Compose configuration is missing service {service_name}")
        volumes = service.get("volumes")
        if not isinstance(volumes, list):
            raise TypeError(f"service {service_name} has no resolved volume mounts")
        matches = [
            vol
            for vol in volumes
            if isinstance(vol, dict)
            and vol.get("type") == "bind"
            and vol.get("target") == target
        ]
        if len(matches) != 1:
            raise ValueError(
                f"service {service_name} must define one bind mount for {target}"
            )
        mount = matches[0]
        source = mount.get("source")
        if not isinstance(source, str) or _resolve_src(source) != expected_source:
            raise ValueError(
                f"service {service_name} mount {target} uses an unexpected host path"
            )
        if require_ro and mount.get("read_only") is not True:
            raise ValueError(f"service {service_name} mount {target} must be read-only")

    if profile == "full":
        qbt_service = services.get("qbittorrent")
        if isinstance(qbt_service, dict) and isinstance(
            qbt_service.get("volumes"), list
        ):
            watch_matches = [
                vol
                for vol in qbt_service["volumes"]
                if isinstance(vol, dict)
                and vol.get("type") == "bind"
                and vol.get("target") == "/watch"
            ]
            if watch_enabled:
                if len(watch_matches) != 1:
                    raise ValueError(
                        "service qbittorrent must define one bind mount for /watch"
                    )
                watch_mount = watch_matches[0]
                watch_src = watch_mount.get("source")
                if not isinstance(watch_src, str) or not watch_src.strip():
                    raise ValueError(
                        "service qbittorrent mount /watch must use a host directory"
                    )
                if watch_mount.get("read_only") is True:
                    raise ValueError(
                        "service qbittorrent mount /watch must be read-write"
                    )
            elif watch_matches:
                raise ValueError(
                    "service qbittorrent must not mount /watch when "
                    "TORRENT_WATCH_PATH is unset"
                )

    secrets_cfg = config.get("secrets")
    if not isinstance(secrets_cfg, dict):
        raise TypeError("Compose configuration is missing secrets")
    required_secrets = ["wireguard_private_key"]
    if proxy_enabled:
        required_secrets.extend(PROXY_SECRET_FILES)
    for secret_name in required_secrets:
        secret_obj = secrets_cfg.get(secret_name)
        if not isinstance(secret_obj, dict) or not isinstance(
            secret_obj.get("file"), str
        ):
            raise TypeError(f"Compose secret {secret_name} must use a host file")
        expected_secret = (state_root / "secrets" / secret_name).resolve(strict=False)
        if _resolve_src(secret_obj["file"]) != expected_secret:
            raise ValueError(f"Compose secret {secret_name} escapes state_dir")

    if proxy_enabled:
        networks_cfg = config.get("networks")
        if not isinstance(networks_cfg, dict):
            raise TypeError("Compose configuration is missing proxy networks")
        for net_name in ("proxy-upstream", "vpn-clients"):
            net_obj = networks_cfg.get(net_name)
            if not isinstance(net_obj, dict) or net_obj.get("internal") is not True:
                raise ValueError(
                    f"Compose network {net_name} must set internal: true"
                )


def parse_compose_rows(text: str) -> list[dict[str, Any]]:
    """Parse `compose ps` JSON (array, object, or one per line) into rows.

    Raises ValueError on bad JSON and TypeError when a row is not an object.
    """
    try:
        rows = json.loads(text)
    except json.JSONDecodeError:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        raise TypeError("expected a Compose container listing")
    for row in rows:
        if not isinstance(row, dict):
            raise TypeError("expected a Compose container object")
    return rows


def oneoff_label(row: dict[str, Any]) -> bool | None:
    """True for a `compose run` one-off container; None when the row has no labels."""
    if "Labels" not in row or row["Labels"] is None:
        return None
    labels = row["Labels"]
    if isinstance(labels, str):
        for item in labels.split(","):
            key, sep, value = item.partition("=")
            if (
                sep
                and key.strip() == "com.docker.compose.oneoff"
                and value.strip().lower() == "true"
            ):
                return True
        return False
    if isinstance(labels, dict):
        return (
            str(labels.get("com.docker.compose.oneoff", "")).strip().lower() == "true"
        )
    return False


def compose_needs_label_ids(text: str) -> list[str]:
    """Return IDs from Compose 2.20-style rows that carry State but no Labels."""
    rows = parse_compose_rows(text)
    missing: list[str] = []
    for row in rows:
        if oneoff_label(row) is not None or not row.get("State"):
            continue
        identifier = row.get("ID")
        if (
            isinstance(identifier, str)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", identifier)
            and identifier not in missing
        ):
            missing.append(identifier)
    return missing


def _lookup_oneoff(
    identifier: str, extra_oneoff: dict[str, bool] | None
) -> bool | None:
    if not extra_oneoff:
        return None
    if identifier in extra_oneoff:
        return extra_oneoff[identifier]
    for full_id, is_oneoff in extra_oneoff.items():
        if full_id.startswith(identifier) or identifier.startswith(full_id):
            return is_oneoff
    return None


def compose_inventory(
    text: str,
    extra_oneoff: dict[str, bool] | None = None,
    *,
    include_proxy: bool = False,
) -> list[str]:
    """Extract one container ID per service from Compose JSON or JSON Lines."""
    expected_services = ALL_STACK_SERVICES if include_proxy else STACK_SERVICES
    rows = parse_compose_rows(text)
    ids: dict[str, str] = {}
    for row in rows:
        service = row["Service"]
        identifier = row["ID"]
        if (
            service not in expected_services
            or not isinstance(identifier, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", identifier)
        ):
            raise ValueError("unexpected container inventory; expected one per service")
        oneoff = oneoff_label(row)
        if oneoff is None:
            oneoff = _lookup_oneoff(identifier, extra_oneoff)
        if oneoff is True:
            state = str(row.get("State", "")).strip().lower()
            if state in ("exited", "dead", "created"):
                continue
            raise ValueError("unexpected running one-off container in inventory")
        if service in ids:
            raise ValueError("unexpected container inventory; expected one per service")
        ids[service] = identifier
    return [ids.get(service, "-") for service in expected_services]


def verb_monitor_inspect_batch(raw: list[str]) -> int:
    """`monitor-inspect-batch ID...`: one tab-separated summary line per container."""
    # Reads batched `docker/podman inspect <ids...>` JSON from stdin and
    # prints one tab-separated summary line per requested ID in order:
    # running \t health \t restart_count \t started_at \t ports_csv
    clean = strip_separator(raw)
    if not clean:
        raise ValueError("monitor-inspect-batch requires at least one container id")
    by_id = summarize_batched_inspect(sys.stdin.read())
    for cid in clean:
        item = by_id.get(cid) or by_id.get(cid[:12])
        if item is None:
            print("missing\tmissing\t0\t\t")
        else:
            running_str = "true" if item["running"] else "false"
            ports_str = "; ".join(item["ports"])
            print(
                f"{running_str}\t{item['health']}\t{item['restart_count']}\t"
                f"{item['started_at']}\t{ports_str}"
            )
    return 0


def verb_validate_compose_mounts(raw: list[str]) -> int:
    """`validate-compose-mounts [OPTIONS] STATE_DIR ASSETS_DIR`: check mounts."""
    clean = list(raw)
    profile_opt = "full"
    proxy_opt = False
    watch_opt = False
    trackers_sync_opt = True
    while clean and clean[0] in (
        "--profile",
        "--proxy",
        "--watch",
        "--trackers-sync",
    ):
        opt = clean.pop(0)
        if not clean:
            raise ValueError(f"{opt} requires a value")
        val = clean.pop(0)
        if opt == "--profile":
            profile_opt = val
        elif opt == "--proxy":
            proxy_opt = val == "1"
        elif opt == "--watch":
            watch_opt = val == "1"
        else:
            trackers_sync_opt = val == "1"
    state_arg, assets_arg = expect_args("validate-compose-mounts", clean, 2)
    validate_compose_mounts(
        json.load(sys.stdin),
        state_dir=Path(state_arg),
        assets_dir=Path(assets_arg),
        profile=profile_opt,
        proxy_enabled=proxy_opt,
        watch_enabled=watch_opt,
        trackers_sync_enabled=trackers_sync_opt,
    )
    return 0


def verb_compose_settings(raw: list[str]) -> int:
    """`compose-settings [OPTIONS]`: print stdin's safety settings."""
    clean = list(raw)
    profile_opt = "full"
    watch_opt: bool | None = None
    extra_vpn = False
    while clean and clean[0] in ("--profile", "--watch", "--extra-vpn"):
        opt = clean.pop(0)
        if opt == "--extra-vpn":
            extra_vpn = True
            continue
        if not clean:
            raise ValueError(f"{opt} requires a value")
        val = clean.pop(0)
        if opt == "--profile":
            profile_opt = val
        else:
            watch_opt = val == "1"
    expect_args("compose-settings", clean, 0)
    print(
        "\n".join(
            compose_settings(
                json.load(sys.stdin),
                profile=profile_opt,
                watch_enabled=watch_opt,
                include_extra_vpn=extra_vpn,
            )
        )
    )
    return 0


def verb_compose_countries(raw: list[str]) -> int:
    """`compose-countries`: print SERVER_COUNTRIES from stdin's config."""
    expect_args("compose-countries", raw, 0)
    environment = json.load(sys.stdin)["services"]["gluetun"]["environment"]
    countries = environment.get("SERVER_COUNTRIES")
    print("" if countries is None else countries)
    return 0


def verb_compose_inventory(raw: list[str]) -> int:
    """`compose-inventory [OPTIONS]`: print the stack's containers.

    Exits 3 with the IDs whose one-off label must be looked up first.
    """
    labels_file: str | None = None
    check_labels = False
    include_proxy = False
    idx = 0
    while idx < len(raw):
        item = raw[idx]
        if item == "--check-labels":
            check_labels = True
        elif item == "--include-proxy":
            include_proxy = True
        elif item == "--labels-file":
            idx += 1
            if idx >= len(raw):
                raise ValueError("--labels-file requires a path")
            labels_file = raw[idx]
        elif item.startswith("--labels-file="):
            labels_file = item.split("=", 1)[1]
        else:
            raise ValueError(f"unexpected argument: {item}")
        idx += 1
    raw_text = sys.stdin.read()
    if check_labels:
        needed = compose_needs_label_ids(raw_text)
        if needed:
            print("\n".join(needed))
            return 3
    extra_oneoff: dict[str, bool] = {}
    if labels_file is not None:

        for line in Path(labels_file).read_text().splitlines():
            cid, sep, value = line.partition("=")
            if sep and cid.strip():
                extra_oneoff[cid.strip()] = value.strip().lower() == "true"
    print(
        " ".join(
            compose_inventory(
                raw_text, extra_oneoff, include_proxy=include_proxy
            )
        )
    )
    return 0
