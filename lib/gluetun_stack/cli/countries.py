"""`gluetun-stack countries`: Proton exit countries with ranking."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from gluetun_stack import country_ranking as ranking
from gluetun_stack.catalog import (
    cities_by_country_from_servers,
    countries_from_servers,
    is_compatible,
    load_proton_catalog,
    resolve_proton_catalog_path,
    split_countries,
)
from gluetun_stack.cli.settings import get_config_snapshot
from gluetun_stack.constants import SCHEMA_VERSION, VPN_MODE_SWITCH_MAP
from gluetun_stack.errors import CatalogError, UsageError

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any


def build_countries_response(
    state_dir: Path, mode: str | None = None
) -> dict[str, Any]:
    """Country picker payload for mode, from the live catalog or built-in defaults.

    Smart-routing-only countries are never selectable; ValueError on bad mode.
    """
    snap = get_config_snapshot(state_dir)["settings"]
    effective_mode = mode or snap["VPN_MODE"]["value"] or "port-forwarding"
    if effective_mode not in VPN_MODE_SWITCH_MAP:
        raise ValueError(f"unsupported VPN mode: {effective_mode}")
    selected = split_countries(snap["SERVER_COUNTRIES"]["value"])
    selected_set = set(selected)

    catalog_path = resolve_proton_catalog_path(
        state_dir / "state/servers.json"
    )
    catalog_available = False
    catalog_timestamp: int | None = None
    counts: dict[str, int] = {}
    cities_by_country: dict[str, list[dict[str, Any]]] = {}

    if catalog_path.is_file():
        try:
            catalog_timestamp, servers = load_proton_catalog(catalog_path)
            offered = countries_from_servers(
                servers, effective_mode, catalog_label=str(catalog_path)
            )
            cities_by_country = cities_by_country_from_servers(
                servers, effective_mode
            )
            for srv in servers:
                if isinstance(srv, dict) and is_compatible(srv, effective_mode):
                    cname = srv.get("country")
                    if isinstance(cname, str) and cname:
                        counts[cname] = counts.get(cname, 0) + 1
            catalog_available = True
        except (OSError, ValueError, CatalogError):
            offered = []
    else:
        offered = []

    if catalog_available:
        offered_set = set(offered)
        selectable = [
            c for c in offered if c not in ranking.SMART_ROUTING_ONLY_COUNTRIES
        ]
        selectable_set = set(selectable)
        defaults = [c for c in ranking.DEFAULT_COUNTRIES if c in selectable_set]
        smart_routing_selected = [
            c
            for c in selected
            if c in offered_set and c in ranking.SMART_ROUTING_ONLY_COUNTRIES
        ]
        incompatible_selected = [c for c in selected if c not in selectable_set]
        names_list = selectable
    else:
        base_defaults = (
            ranking.SECURE_CORE_DEFAULT_COUNTRIES
            if effective_mode == "secure-core"
            else ranking.DEFAULT_COUNTRIES
        )
        defaults = list(base_defaults)
        offered_set = set(defaults)
        smart_routing_selected = []
        incompatible_selected = [c for c in selected if c not in offered_set]
        names_list = defaults

    entries: list[dict[str, Any]] = []
    for name in names_list:
        info = ranking.RANKING_BY_COUNTRY.get(name)
        routing, smart_routing_via = ranking.routing_info(name)
        entries.append(
            {
                "name": name,
                "compatible": True,
                "selected": name in selected_set,
                "recommended": name in ranking.DEFAULT_COUNTRY_SET,
                "server_count": counts.get(name) if catalog_available else None,
                "privacy_rank": info.rank if info else None,
                "privacy_score": info.score if info else None,
                "privacy_tier": info.tier if info else None,
                "intelligence_sharing": info.intelligence_sharing if info else None,
                "routing": routing,
                "smart_routing_via": smart_routing_via,
                "cities": cities_by_country.get(name, []) if catalog_available else [],
            }
        )
    entries.sort(
        key=lambda e: (
            0 if e["selected"] else 1,
            0 if e["recommended"] else 1,
            e["privacy_rank"] if e["privacy_rank"] is not None else 9999,
            e["name"],
        )
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": effective_mode,
        "catalog_available": catalog_available,
        "catalog_timestamp": catalog_timestamp,
        "selected": selected,
        "incompatible_selected": incompatible_selected,
        "smart_routing_selected": smart_routing_selected,
        "defaults": defaults,
        "countries": entries,
    }


def manage_countries(state_dir: Path, argv: list[str]) -> int:
    """`gluetun-stack countries`: list selectable exit countries; bad options exit 1."""
    mode: str | None = None
    as_json = False
    idx = 0
    while idx < len(argv):
        item = argv[idx]
        if item in ("-h", "--help"):
            print(
                "Usage: gluetun-stack countries "
                "[--mode port-forwarding|secure-core|port-forwarding-off] [--json]"
            )
            return 0
        if item == "--json":
            as_json = True
            idx += 1
            continue
        if item == "--mode":
            idx += 1
            if idx >= len(argv):
                raise UsageError("--mode requires a value")
            mode = argv[idx]
            idx += 1
            continue
        if item.startswith("--mode="):
            mode = item.split("=", 1)[1]
            idx += 1
            continue
        raise UsageError(f"unknown countries option: {item}")

    payload = build_countries_response(state_dir, mode=mode)
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        src = "live catalog" if payload["catalog_available"] else "built-in defaults"
        count = len(payload["countries"])
        print(f"Mode: {payload['mode']} ({count} countries from {src})")
        print(f"Selected: {', '.join(payload['selected'])}")
        if payload["incompatible_selected"]:
            print(
                f"Incompatible with {payload['mode']}: "
                f"{', '.join(payload['incompatible_selected'])}"
            )
    return 0
