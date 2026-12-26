"""Country, city and hostname labels, and the Gluetun Proton catalog."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack.constants import VPN_MODE_SWITCH_MAP
from gluetun_stack.errors import CatalogError
from gluetun_stack.fs_security import read_safe_text
from gluetun_stack.text_sanitize import printable
from gluetun_stack.verb_args import expect_args, fail

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import Any


# Labels end up unquoted in .env and in Gluetun's SERVER_COUNTRIES, so the
# grammar excludes everything dotenv or a comma-separated list would interpret.
COUNTRY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .()'&-]{0,79}\Z")


# Comma-containing ISO country labels (such as Gluetun's "Palestine, State of")
# cannot be represented inside Gluetun's comma-separated SERVER_COUNTRIES list,
# so catalog loading skips them instead of rejecting the entire catalog. Any
# other character outside COUNTRY_NAME still fails closed.
CATALOG_SKIPPABLE_COUNTRY = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .()'&,-]{0,79}\Z")


HOSTNAME_RE = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+\Z"
)


_CITY_SAFE_PUNCT = frozenset(" .()'&-")


def is_safe_country_name(value: str) -> bool:
    """Accepts country labels that are safe in the comma-separated dotenv value."""
    return value == value.strip() and COUNTRY_NAME.fullmatch(value) is not None


def split_countries(value: str) -> list[str]:
    """Splits a SERVER_COUNTRIES value, tolerating spaces around each label."""
    return list(
        dict.fromkeys(
            country.strip() for country in value.split(",") if country.strip()
        )
    )


def is_safe_city_name(value: str) -> bool:
    """Accepts Proton city labels (including Latin accents) safe for dotenv CSV."""
    if not value or value != value.strip() or len(value) > 80:
        return False
    if not value[0].isalnum():
        return False
    return all(
        (ch.isalnum() or ch in _CITY_SAFE_PUNCT) and ord(ch) >= 32 and ord(ch) != 127
        for ch in value
    )


def split_cities(value: str) -> list[str]:
    """Splits a SERVER_CITIES CSV value, deduplicating in order."""
    return list(
        dict.fromkeys(city.strip() for city in value.split(",") if city.strip())
    )


def is_safe_hostname(value: str) -> bool:
    """Accepts lowercase RFC hostnames safe for SERVER_HOSTNAMES."""
    return (
        bool(value)
        and value == value.strip()
        and len(value) <= 128
        and HOSTNAME_RE.fullmatch(value) is not None
    )


def split_hostnames(value: str) -> list[str]:
    """Splits a SERVER_HOSTNAMES CSV value, normalizing to lowercase."""
    return list(
        dict.fromkeys(
            host.strip().lower() for host in value.split(",") if host.strip()
        )
    )


def is_compatible(server: dict[str, Any], mode: str) -> bool:
    """True for a WireGuard server offering what mode needs (forwarding/Secure Core)."""
    if server.get("vpn") != "wireguard":
        return False
    if mode == "port-forwarding":
        return server.get("port_forward") is True
    if mode == "secure-core":
        return server.get("secure_core") is True
    return True


MAX_CATALOG_BYTES = 32 * 1024 * 1024


def resolve_proton_catalog_path(catalog_path: Path) -> Path:
    """Resolve the active Proton server catalog, supporting Gluetun's split layout.

    Gluetun v3.41+ writes per-provider files under ``state/servers/protonvpn.json``
    instead of the legacy combined ``state/servers.json``. When callers pass the
    default ``.../servers.json`` path, transparently select the sibling split file
    if ``servers.json`` is absent or older than ``servers/protonvpn.json``.
    """
    if catalog_path.name != "servers.json":
        return catalog_path
    split_path = catalog_path.parent / "servers" / "protonvpn.json"
    if not split_path.is_file() or split_path.is_symlink():
        return catalog_path
    if not catalog_path.exists():
        return split_path
    try:
        if split_path.stat().st_mtime > catalog_path.stat().st_mtime:
            return split_path
    except OSError:
        return catalog_path
    return catalog_path


def _load_proton_catalog_object(catalog_path: Path) -> dict[str, Any]:
    resolved = resolve_proton_catalog_path(catalog_path)
    try:
        raw = read_safe_text(resolved, max_bytes=MAX_CATALOG_BYTES)
    except FileNotFoundError:
        raise CatalogError(
            f"{catalog_path} does not exist yet. Gluetun writes it on startup; "
            "run ./start-stack.sh once without --interactive, then retry."
        ) from None
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise CatalogError(f"{resolved} could not be read: {exc}") from None
    try:
        catalog = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise CatalogError(
            f"{resolved} is not a Gluetun server catalog: {exc}"
        ) from None
    if not isinstance(catalog, dict):
        raise CatalogError(f"{resolved} is not a Gluetun server catalog")
    if resolved.name == "protonvpn.json" and isinstance(catalog.get("servers"), list):
        return catalog
    provider = catalog.get("protonvpn")
    if isinstance(provider, dict) and isinstance(provider.get("servers"), list):
        return provider
    raise CatalogError(f"{resolved} contains no Proton VPN server catalog")


def catalog_timestamp(catalog_path: Path) -> int | None:
    """Return the integer catalog timestamp from split or legacy Gluetun storage."""
    provider = _load_proton_catalog_object(catalog_path)
    return catalog_timestamp_from_provider(provider)


def catalog_timestamp_from_provider(provider: Mapping[str, Any]) -> int | None:
    """Integer catalog timestamp, or None when missing or not a true int."""
    ts = provider.get("timestamp")
    return ts if isinstance(ts, int) and not isinstance(ts, bool) else None


def load_proton_catalog(catalog_path: Path) -> tuple[int | None, list[Any]]:
    """Parse the Proton catalog once and return (timestamp, servers)."""
    provider = _load_proton_catalog_object(catalog_path)
    servers = provider.get("servers")
    if not isinstance(servers, list):
        raise CatalogError(f"{catalog_path} contains no server list")
    return catalog_timestamp_from_provider(provider), servers


def load_servers(catalog_path: Path) -> list[Any]:
    """Server list of the resolved Proton catalog; CatalogError if unusable."""
    _, servers = load_proton_catalog(catalog_path)
    return servers


def countries_from_servers(
    servers: list[Any], mode: str, *, catalog_label: str = "catalog"
) -> list[str]:
    """Sorted countries that have a server compatible with mode.

    Raises CatalogError on an unsafe country name or when none is compatible;
    catalog names that merely contain a comma are skipped.
    """
    countries = set()
    for server in servers:
        if not isinstance(server, dict) or not is_compatible(server, mode):
            continue
        country = server.get("country")
        if not isinstance(country, str) or not country:
            continue
        if not is_safe_country_name(country):
            if (
                country == country.strip()
                and "," in country
                and CATALOG_SKIPPABLE_COUNTRY.fullmatch(country) is not None
            ):
                continue
            raise CatalogError(f"{catalog_label} contains an invalid country name")
        countries.add(country)
    if not countries:
        raise CatalogError(
            f"{catalog_label} lists no WireGuard server compatible with {mode} mode"
        )
    return sorted(countries)


def countries_from_catalog(catalog_path: Path, mode: str) -> list[str]:
    """Reads the countries Gluetun can currently reach in the requested mode."""
    return countries_from_servers(
        load_servers(catalog_path), mode, catalog_label=str(catalog_path)
    )


def cities_by_country_from_servers(
    servers: list[Any], mode: str
) -> dict[str, list[dict[str, Any]]]:
    """Map each country to sorted cities with their safe hostnames and counts.

    Unsafe country, city, or hostname values are dropped rather than raised.
    """
    by_country: dict[str, dict[str, set[str]]] = {}
    for server in servers:
        if not isinstance(server, dict) or not is_compatible(server, mode):
            continue
        country = server.get("country")
        city = server.get("city")
        hostname = server.get("hostname")
        if not isinstance(country, str) or not is_safe_country_name(country):
            continue
        if not isinstance(city, str) or not is_safe_city_name(city):
            continue
        city_hosts = by_country.setdefault(country, {}).setdefault(city, set())
        if isinstance(hostname, str) and is_safe_hostname(hostname.lower()):
            city_hosts.add(hostname.lower())
    result: dict[str, list[dict[str, Any]]] = {}
    for country, cities_map in by_country.items():
        result[country] = [
            {
                "name": city_name,
                "server_count": len(hosts),
                "hostnames": sorted(hosts),
            }
            for city_name, hosts in sorted(cities_map.items())
        ]
    return result


def cities_by_country_from_catalog(
    catalog_path: Path, mode: str
) -> dict[str, list[dict[str, Any]]]:
    """Return compatible cities (with server counts and hostnames) per country."""
    return cities_by_country_from_servers(load_servers(catalog_path), mode)


def servers_for_selection_from_servers(
    servers: list[Any],
    mode: str,
    countries: list[str],
    cities: list[str] | None = None,
    hostnames: list[str] | None = None,
) -> dict[str, Any]:
    """Count mode-compatible servers matching the filters and list unmatched ones.

    City and hostname filters are case-insensitive; empty filters match all.
    """
    country_set = set(countries)
    city_set = {c.lower() for c in (cities or [])}
    host_set = {h.lower() for h in (hostnames or [])}
    matched_servers: list[dict[str, Any]] = []
    seen_countries: set[str] = set()
    seen_cities: set[str] = set()
    seen_hosts: set[str] = set()

    for server in servers:
        if not isinstance(server, dict) or not is_compatible(server, mode):
            continue
        country = server.get("country")
        if not isinstance(country, str) or country not in country_set:
            continue
        city = str(server.get("city") or "")
        host = str(server.get("hostname") or "").lower()
        if city_set and city.lower() not in city_set:
            continue
        if host_set and host not in host_set:
            continue
        matched_servers.append(server)
        seen_countries.add(country)
        if city:
            seen_cities.add(city.lower())
        if host:
            seen_hosts.add(host)

    return {
        "matched_count": len(matched_servers),
        "matched_hostnames": sorted(
            {
                str(s.get("hostname") or "").lower()
                for s in matched_servers
                if isinstance(s.get("hostname"), str) and s.get("hostname")
            }
        ),
        "missing_countries": [c for c in countries if c not in seen_countries],
        "missing_cities": [c for c in (cities or []) if c.lower() not in seen_cities],
        "missing_hostnames": [
            h for h in (hostnames or []) if h.lower() not in seen_hosts
        ],
    }


def servers_for_selection(
    catalog_path: Path,
    mode: str,
    countries: list[str],
    cities: list[str] | None = None,
    hostnames: list[str] | None = None,
) -> dict[str, Any]:
    """Check how many catalog servers match (mode, countries, cities, hostnames)."""
    return servers_for_selection_from_servers(
        load_servers(catalog_path), mode, countries, cities, hostnames
    )


def proton_server_from_servers(
    servers: list[Any], address: str
) -> tuple[str, str] | None:
    """Printable (country, server name) of the server listing address, else None."""
    for server in servers:
        if not isinstance(server, dict):
            continue
        addresses = server.get("ips")
        if isinstance(addresses, list) and address in addresses:
            country = server.get("country")
            server_name = server.get("server_name")
            return (
                printable("" if country is None else country),
                printable("" if server_name is None else server_name),
            )
    return None


def proton_server(catalog_path: Path, address: str) -> tuple[str, str] | None:
    """Country and server name for an address in the catalog, if listed."""
    return proton_server_from_servers(load_servers(catalog_path), address)


def _parse_countries_for_mode(raw: list[str]) -> tuple[str, str, str]:
    values: dict[str, str] = {}
    index = 0
    while index < len(raw):
        item = raw[index]
        if item.startswith("--"):
            key, sep, val = item.partition("=")
            if key not in ("--catalog", "--mode", "--selected"):
                raise ValueError(f"unknown option: {key}")
            if not sep:
                index += 1
                if index >= len(raw):
                    raise ValueError(f"{key} requires a value")
                val = raw[index]
            values[key[2:]] = val
        else:
            raise ValueError(f"unexpected argument: {item}")
        index += 1
    if not all(k in values for k in ("catalog", "mode", "selected")):
        raise ValueError(
            "countries-for-mode requires --catalog, --mode, and --selected"
        )
    if values["mode"] not in VPN_MODE_SWITCH_MAP:
        raise ValueError(f"unsupported mode: {values['mode']}")
    return values["catalog"], values["mode"], values["selected"]


def validate_countries_csv(value: str) -> bool:
    """Return True when every comma-separated country label is non-empty and safe."""
    countries = [item.strip(" \t") for item in value.split(",")]
    return bool(countries) and not any(
        not item or not is_safe_country_name(item) for item in countries
    )


def validate_cities_csv(value: str) -> bool:
    """Return True when optional comma-separated city labels are empty or all safe."""
    if not value.strip():
        return True
    cities = [item.strip(" \t") for item in value.split(",")]
    return not any(not item or not is_safe_city_name(item) for item in cities)


def validate_hostnames_csv(value: str) -> bool:
    """Return True when optional comma-separated hostnames are empty or all safe."""
    if not value.strip():
        return True
    hosts = [item.strip(" \t").lower() for item in value.split(",")]
    return not any(not item or not is_safe_hostname(item) for item in hosts)


def verb_validate_countries(raw: list[str]) -> int:
    """`validate-countries LIST`: exit 1 unless every label is safe."""
    (value,) = expect_args("validate-countries", raw, 1)
    return 0 if validate_countries_csv(value) else 1


def verb_validate_cities(raw: list[str]) -> int:
    """`validate-cities LIST`: exit 1 unless every city label is safe."""
    (value,) = expect_args("validate-cities", raw, 1)
    return 0 if validate_cities_csv(value) else 1


def verb_validate_hostnames(raw: list[str]) -> int:
    """`validate-hostnames LIST`: exit 1 unless every name is safe."""
    (value,) = expect_args("validate-hostnames", raw, 1)
    return 0 if validate_hostnames_csv(value) else 1


def verb_servers_for_selection(raw: list[str]) -> int:
    """`servers-for-selection --catalog=F --mode=M --countries=L [...]`.

    Fails when no server matches; missing cities or hostnames are a warning.
    """
    catalog_arg = ""
    mode_arg = ""
    countries_arg = ""
    cities_arg = ""
    hostnames_arg = ""
    for item in raw:
        if item.startswith("--catalog="):
            catalog_arg = item.split("=", 1)[1]
        elif item.startswith("--mode="):
            mode_arg = item.split("=", 1)[1]
        elif item.startswith("--countries="):
            countries_arg = item.split("=", 1)[1]
        elif item.startswith("--cities="):
            cities_arg = item.split("=", 1)[1]
        elif item.startswith("--hostnames="):
            hostnames_arg = item.split("=", 1)[1]
        else:
            raise ValueError(f"unexpected argument: {item}")
    if not catalog_arg or not mode_arg or not countries_arg:
        raise ValueError(
            "servers-for-selection requires --catalog, --mode, and --countries"
        )
    try:
        report = servers_for_selection(
            Path(catalog_arg),
            mode_arg,
            split_countries(countries_arg),
            split_cities(cities_arg),
            split_hostnames(hostnames_arg),
        )
    except CatalogError as exc:
        return fail(str(exc), 3)
    if report["matched_count"] == 0:
        return fail(
            f"no {mode_arg} server matches the selected countries/cities/hostnames"
        )
    warnings_out: list[str] = []
    if report["missing_cities"]:
        missing_cities = ", ".join(report["missing_cities"])
        warnings_out.append(
            f"cities without {mode_arg} servers: {missing_cities}"
        )
    if report["missing_hostnames"]:
        missing_hosts = ", ".join(report["missing_hostnames"])
        warnings_out.append(
            f"hostnames without {mode_arg} servers: {missing_hosts}"
        )
    if warnings_out:
        print("; ".join(warnings_out))
    return 0


def verb_countries_for_mode(raw: list[str]) -> int:
    """`countries-for-mode --catalog F --mode M --selected L`: print the misses."""
    catalog_arg, mode_arg, selected_arg = _parse_countries_for_mode(raw)
    # 3 means "no answer": the preflight is advisory until Gluetun has
    # written a usable catalog, so a missing or unusable one is skipped.
    try:
        offered = set(countries_from_catalog(Path(catalog_arg), mode_arg))
    except CatalogError as exc:
        return fail(str(exc), 3)
    selected = split_countries(selected_arg)
    missing = [country for country in selected if country not in offered]
    if len(missing) == len(selected):
        return fail(
            f"none of the selected countries offers a {mode_arg} server: "
            f"{', '.join(selected)}"
        )
    if missing:
        print(", ".join(missing))
    return 0


def verb_proton_server(raw: list[str]) -> int:
    """`proton-server CATALOG ADDRESS`: print its country and server."""
    catalog_arg, addr_arg = expect_args("proton-server", raw, 2)
    match = proton_server(Path(catalog_arg), addr_arg)
    if match is None:
        return 2
    print("\n".join(match))
    return 0
