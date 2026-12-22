#!/usr/bin/env python3

"""Interactive terminal checklist for Gluetun Proton VPN countries."""

from __future__ import annotations

import argparse
import curses
import locale
import sys
from contextlib import suppress
from pathlib import Path

from stack_helpers import check_python_version

check_python_version()

from gluetun_stack.catalog import (  # noqa: E402
    cities_by_country_from_catalog,
    countries_from_catalog,
    split_cities,
    split_countries,
)
from gluetun_stack.country_ranking import (  # noqa: E402
    MIXED_ROUTING_COUNTRIES,
    SMART_ROUTING_ONLY_COUNTRIES,
)
from gluetun_stack.errors import CatalogError  # noqa: E402

MODE_LABELS = {
    "port-forwarding": "Port forwarding",
    "secure-core": "Secure Core",
    "port-forwarding-off": "Port forwarding off",
}


def ordered_choices(available: list[str], configured: list[str]) -> list[str]:
    available_set = set(available)
    configured_available = [
        country for country in configured if country in available_set
    ]
    configured_set = set(configured_available)
    return configured_available + [
        country for country in available if country not in configured_set
    ]


def _draw_line(
    screen: curses.window, row: int, text: str, attr: int = 0
) -> None:
    height, width = screen.getmaxyx()
    if row < 0 or row >= height or width <= 1:
        return
    with suppress(curses.error):
        screen.addnstr(row, 0, text, width - 1, attr)


def city_checklist(
    screen: curses.window,
    country: str,
    cities: list[str],
    selected_cities: set[str],
) -> set[str]:
    if not cities:
        return selected_cities
    working = set(selected_cities)
    current = 0
    top = 0
    controls = "↑/↓ move  Space toggle  A all  N clear  Enter done  Q back"
    while True:
        screen.erase()
        height, width = screen.getmaxyx()
        if height < 5 or width < 10:
            _draw_line(screen, 0, "Terminal too small; press Q", curses.A_BOLD)
            screen.refresh()
            key = screen.getch()
            if key in (-1, ord("q"), ord("Q"), 27):
                return selected_cities
            continue
        list_height = max(1, height - 4)
        if current < top:
            top = current
        elif current >= top + list_height:
            top = current - list_height + 1
        top = min(top, max(0, len(cities) - list_height))
        _draw_line(
            screen, 0, f"Cities in {country} (leave empty for all)", curses.A_BOLD
        )
        _draw_line(screen, 1, controls)
        selected_in_country = sum(1 for c in cities if c in working)
        _draw_line(
            screen,
            2,
            f"Pinned {selected_in_country} of {len(cities)} cities",
        )
        for row, index in enumerate(range(top, min(len(cities), top + list_height))):
            marker = "[x]" if cities[index] in working else "[ ]"
            prefix = ">" if index == current else " "
            attr = curses.A_REVERSE if index == current else curses.A_NORMAL
            _draw_line(screen, row + 3, f"{prefix} {marker} {cities[index]}", attr)
        _draw_line(
            screen, height - 1, "Empty city filter allows all cities.", curses.A_BOLD
        )
        screen.refresh()
        key = screen.getch()
        if key in (-1, ord("q"), ord("Q"), 27):
            return selected_cities
        if key in (curses.KEY_UP, ord("k")):
            current = max(0, current - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            current = min(len(cities) - 1, current + 1)
        elif key == ord(" "):
            city = cities[current]
            if city in working:
                working.remove(city)
            else:
                working.add(city)
        elif key in (ord("a"), ord("A")):
            working.update(cities)
        elif key in (ord("n"), ord("N")):
            working.difference_update(cities)
        elif key in (curses.KEY_ENTER, 10, 13):
            return working


def checklist(
    screen: curses.window,
    choices: list[str],
    initially_selected: set[str],
    mode: str,
    recommended: list[str],
    cities_by_country: dict[str, list[str]] | None = None,
    selected_cities: set[str] | None = None,
) -> list[str] | None:
    if not choices:
        return None
    with suppress(curses.error):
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
    if cities_by_country:
        controls.append("C cities")
    if offered_recommended:
        controls.append("D defaults")
    controls += ["Enter confirm", "Q cancel"]
    controls = "  ".join(controls)

    while True:
        screen.erase()
        height, width = screen.getmaxyx()
        if height < 5 or width < 10:
            _draw_line(
                screen, 0, "Terminal too small; resize or press Q", curses.A_BOLD
            )
            screen.refresh()
            key = screen.getch()
            if key in (-1, ord("q"), ord("Q"), 27):
                return None
            continue

        list_height = max(1, height - 4)

        if current < top:
            top = current
        elif current >= top + list_height:
            top = current - list_height + 1
        top = min(top, max(0, len(choices) - list_height))

        header = f"Proton VPN exit countries — {MODE_LABELS[mode]}"
        _draw_line(screen, 0, header, curses.A_BOLD)
        _draw_line(screen, 1, controls)
        _draw_line(
            screen,
            2,
            f"Selected {len(selected)} of {len(choices)} compatible countries",
        )

        for row, index in enumerate(range(top, min(len(choices), top + list_height))):
            marker = "[x]" if choices[index] in selected else "[ ]"
            prefix = ">" if index == current else " "
            attribute = curses.A_REVERSE if index == current else curses.A_NORMAL
            label = choices[index]
            if label in MIXED_ROUTING_COUNTRIES:
                label = f"{label} [mixed]"
            _draw_line(
                screen,
                row + 3,
                f"{prefix} {marker} {label}",
                attribute,
            )

        footer = (
            message
            or "Preselected countries come first; [mixed] also uses Smart Routing."
        )
        _draw_line(screen, height - 1, footer, curses.A_BOLD)
        screen.refresh()
        message = ""

        key = screen.getch()
        if key == -1:
            return None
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
        elif (
            key in (ord("c"), ord("C"))
            and cities_by_country
            and selected_cities is not None
        ):
            country = choices[current]
            country_cities = cities_by_country.get(country, [])
            if country_cities:
                updated = city_checklist(
                    screen, country, country_cities, selected_cities
                )
                selected_cities.clear()
                selected_cities.update(updated)
                if any(c in selected_cities for c in country_cities):
                    selected.add(country)
            else:
                message = f"No city metadata available for {country}."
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
    parser.add_argument("--cities", default="")
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--output-cities", type=Path, default=None)
    return parser.parse_args()


def main() -> int:
    with suppress(locale.Error):
        locale.setlocale(locale.LC_ALL, "")
    args = parse_args()
    configured = split_countries(args.selected)
    recommended = split_countries(args.recommended)
    try:
        available = countries_from_catalog(args.catalog, args.mode)
    except CatalogError as exc:
        print(f"select-countries: {exc}", file=sys.stderr)
        return 1

    cities_map: dict[str, list[str]] = {}
    if args.output_cities is not None:
        with suppress(CatalogError):
            raw_cities = cities_by_country_from_catalog(args.catalog, args.mode)
            cities_map = {
                country: [item["name"] for item in items]
                for country, items in raw_cities.items()
            }
    selected_cities = set(split_cities(args.cities))

    non_virtual = [
        country
        for country in available
        if country not in SMART_ROUTING_ONLY_COUNTRIES
    ]
    if non_virtual:
        available = non_virtual

    choices = ordered_choices(available, configured)
    initial = set(configured) & set(available)
    try:
        result = curses.wrapper(
            checklist,
            choices,
            initial,
            args.mode,
            recommended,
            cities_map if args.output_cities is not None else None,
            selected_cities if args.output_cities is not None else None,
        )
    except KeyboardInterrupt:
        return 130
    except (curses.error, OSError) as exc:
        print(f"select-countries: {exc}", file=sys.stderr)
        return 1
    if result is None:
        return 130
    args.output.write_text(",".join(result) + "\n")
    if args.output_cities is not None:
        allowed_cities = {
            city
            for country in result
            for city in cities_map.get(country, [])
        }
        filtered_cities = sorted(selected_cities & allowed_cities)
        args.output_cities.write_text(",".join(filtered_cities) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
