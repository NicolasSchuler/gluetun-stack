#!/usr/bin/env python3

"""Interactive terminal checklist for Gluetun Proton VPN countries."""

from __future__ import annotations

import argparse
import curses
import json
import re
import sys
from pathlib import Path

MODE_LABELS = {
    "port-forwarding": "Port forwarding",
    "secure-core": "Secure Core",
    "port-forwarding-off": "Port forwarding off",
}
COUNTRY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .()'&-]{0,79}\Z")


class CatalogError(Exception):
    """The Gluetun server catalog is missing or unusable."""


def is_safe_country_name(value: str) -> bool:
    """Accepts country labels that are safe in the comma-separated dotenv value."""
    return value == value.strip() and COUNTRY_NAME.fullmatch(value) is not None


def is_compatible(server: dict[str, object], mode: str) -> bool:
    if server.get("vpn") != "wireguard":
        return False
    if mode == "port-forwarding":
        return server.get("port_forward") is True
    if mode == "secure-core":
        return server.get("secure_core") is True
    return True


def countries_from_catalog(catalog_path: Path, mode: str) -> list[str]:
    """Reads the countries Gluetun can currently reach in the requested mode.

    The catalog is the only source of truth here on purpose: a hardcoded copy
    silently goes stale as Proton's fleet changes, and offering a country that
    Gluetun cannot match produces a stack that never connects.
    """
    try:
        raw = catalog_path.read_text()
    except FileNotFoundError:
        raise CatalogError(
            f"{catalog_path} does not exist yet. Gluetun writes it on startup; "
            "run ./start-stack.sh once without --interactive, then retry."
        ) from None
    except OSError as exc:
        raise CatalogError(f"{catalog_path} could not be read: {exc}") from None

    try:
        servers = json.loads(raw)["servers"]
    except (KeyError, TypeError, ValueError) as exc:
        raise CatalogError(
            f"{catalog_path} is not a Gluetun server catalog: {exc}"
        ) from None
    if not isinstance(servers, list):
        raise CatalogError(f"{catalog_path} contains no server list")

    countries = set()
    for server in servers:
        if not isinstance(server, dict) or not is_compatible(server, mode):
            continue
        country = server.get("country")
        if not isinstance(country, str) or not country:
            continue
        if not is_safe_country_name(country):
            raise CatalogError(f"{catalog_path} contains an invalid country name")
        countries.add(country)

    if not countries:
        raise CatalogError(
            f"{catalog_path} lists no WireGuard server compatible with "
            f"{MODE_LABELS[mode]} mode"
        )
    return sorted(countries)


def ordered_choices(available: list[str], configured: list[str]) -> list[str]:
    available_set = set(available)
    configured_available = [
        country for country in configured if country in available_set
    ]
    configured_set = set(configured_available)
    return configured_available + [
        country for country in available if country not in configured_set
    ]


def checklist(
    screen: curses.window,
    choices: list[str],
    initially_selected: set[str],
    mode: str,
    recommended: list[str],
) -> list[str] | None:
    curses.curs_set(0)
    screen.keypad(True)
    selected = set(initially_selected)
    recommended_set = set(recommended)
    offered_recommended = [
        country for country in choices if country in recommended_set
    ]
    current = 0
    top = 0
    message = ""

    controls = ["↑/↓ move", "Space toggle", "A all", "N none"]
    if offered_recommended:
        controls.append("D defaults")
    controls += ["Enter confirm", "Q cancel"]
    controls = "  ".join(controls)

    while True:
        screen.erase()
        height, width = screen.getmaxyx()
        list_height = max(1, height - 4)

        if current < top:
            top = current
        elif current >= top + list_height:
            top = current - list_height + 1
        top = min(top, max(0, len(choices) - list_height))

        header = f"Proton VPN exit countries — {MODE_LABELS[mode]}"
        screen.addnstr(0, 0, header, max(0, width - 1), curses.A_BOLD)
        screen.addnstr(1, 0, controls, max(0, width - 1))
        screen.addnstr(
            2,
            0,
            f"Selected {len(selected)} of {len(choices)} compatible countries",
            max(0, width - 1),
        )

        for row, index in enumerate(range(top, min(len(choices), top + list_height))):
            marker = "[x]" if choices[index] in selected else "[ ]"
            prefix = ">" if index == current else " "
            attribute = curses.A_REVERSE if index == current else curses.A_NORMAL
            screen.addnstr(
                row + 3,
                0,
                f"{prefix} {marker} {choices[index]}",
                max(0, width - 1),
                attribute,
            )

        footer = message or "Preselected countries are listed first."
        screen.addnstr(height - 1, 0, footer, max(0, width - 1), curses.A_BOLD)
        screen.refresh()
        message = ""

        key = screen.getch()
        if key in (curses.KEY_UP, ord("k")):
            current = max(0, current - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            current = min(len(choices) - 1, current + 1)
        elif key == curses.KEY_PPAGE:
            current = max(0, current - list_height)
        elif key == curses.KEY_NPAGE:
            current = min(len(choices) - 1, current + list_height)
        elif key == curses.KEY_HOME:
            current = 0
        elif key == curses.KEY_END:
            current = len(choices) - 1
        elif key == ord(" "):
            country = choices[current]
            if country in selected:
                selected.remove(country)
            else:
                selected.add(country)
        elif key in (ord("a"), ord("A")):
            selected = set(choices)
        elif key in (ord("n"), ord("N")):
            selected.clear()
        elif key in (ord("d"), ord("D")) and offered_recommended:
            selected = set(offered_recommended)
            withheld = len(recommended) - len(offered_recommended)
            message = f"Selected the {len(offered_recommended)} default countries"
            message += (
                f"; {withheld} are not offered in this mode."
                if withheld
                else "."
            )
        elif key in (curses.KEY_ENTER, 10, 13):
            if selected:
                return [country for country in choices if country in selected]
            message = "Select at least one country before confirming."
        elif key in (ord("q"), ord("Q"), 27):
            return None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=MODE_LABELS, required=True)
    parser.add_argument("--selected", default="")
    parser.add_argument("--recommended", default="")
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args()


def split_countries(value: str) -> list[str]:
    return list(
        dict.fromkeys(
            country.strip() for country in value.split(",") if country.strip()
        )
    )


def main() -> int:
    args = parse_args()
    configured = split_countries(args.selected)
    recommended = split_countries(args.recommended)
    try:
        available = countries_from_catalog(args.catalog, args.mode)
    except CatalogError as exc:
        print(f"select-countries: {exc}", file=sys.stderr)
        return 1

    choices = ordered_choices(available, configured)
    initial = set(configured) & set(available)
    result = curses.wrapper(checklist, choices, initial, args.mode, recommended)
    if result is None:
        return 130
    args.output.write_text(",".join(result) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
