"""Categories and tags for `torrent`: qBittorrent's own way to group torrents.

They only label. A category can carry a folder of its own in qBittorrent, but
`torrent add` always names the folder, so a label never moves a download.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from gluetun_stack.cli.torrent_session import (
    connect_verified_qbt,
    resolve_torrent_hashes,
)
from gluetun_stack.constants import SCHEMA_VERSION
from gluetun_stack.errors import UsageError
from gluetun_stack.text_sanitize import printable

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any

MAX_LABEL_LENGTH = 64


def validate_category(raw: str) -> str:
    """A category name qBittorrent accepts: `films`, or `films/old` when nested."""
    name = _validate_label("category", raw)
    if "\\" in name or not all(part.strip() for part in name.split("/")):
        raise ValueError("a category must not contain '\\' or an empty part around '/'")
    return name


def validate_tag(raw: str) -> str:
    """A tag name; a comma separates tags in qBittorrent, so none may contain one."""
    name = _validate_label("tag", raw)
    if "," in name:
        raise ValueError("a tag must not contain a comma; repeat --tag instead")
    return name


def _validate_label(kind: str, raw: str) -> str:
    name = raw.strip()
    if not name or len(name) > MAX_LABEL_LENGTH:
        raise ValueError(f"a {kind} must have 1 to {MAX_LABEL_LENGTH} characters")
    if name != printable(name):
        raise ValueError(f"a {kind} must not contain control characters")
    return name


def torrent_tags(item: dict[str, Any]) -> list[str]:
    """A listed torrent's tags; the Web API joins them with commas."""
    tags = (tag.strip() for tag in str(item.get("tags") or "").split(","))
    return [tag for tag in tags if tag]


def matches_labels(item: dict[str, Any], category: str, tags: list[str]) -> bool:
    """Whether a listed torrent has this category (if any) and all of these tags."""
    if category and str(item.get("category") or "") != category:
        return False
    return set(tags) <= set(torrent_tags(item))


def label_suffix(item: dict[str, Any]) -> str:
    """` [category; tag, tag]` for the list, or nothing for an unlabelled torrent."""
    category = str(item.get("category") or "")
    parts = [part for part in (category, ", ".join(torrent_tags(item))) if part]
    return f"  [{printable('; '.join(parts))}]" if parts else ""


def manage_torrent_label(
    code_dir: Path, state_dir: Path, argv: list[str], *, qbt_port: int
) -> int:
    """`torrent label`: set or clear the category and tags of some torrents."""
    category: str | None = None
    added: list[str] = []
    removed: list[str] = []
    prefixes: list[str] = []
    as_json = False
    run_live_check = False
    idx = 0
    while idx < len(argv):
        name, equals, value = argv[idx].partition("=")
        if name in ("--category", "--tag", "--untag"):
            if not equals:
                idx += 1
                if idx >= len(argv):
                    raise UsageError(f"{name} requires a value")
                value = argv[idx]
            if name == "--category":
                category = validate_category(value)
            else:
                (added if name == "--tag" else removed).append(validate_tag(value))
        elif argv[idx] == "--no-category":
            category = ""
        elif argv[idx] == "--json":
            as_json = True
        elif argv[idx] == "--check":
            run_live_check = True
        elif name.startswith("-"):
            raise UsageError(f"unknown torrent label option: {name}")
        else:
            prefixes.append(argv[idx])
        idx += 1
    if category is None and not added and not removed:
        raise UsageError(
            "torrent label requires a --category, --no-category, --tag or --untag"
        )
    if not prefixes:
        raise UsageError("torrent label requires at least one hash prefix")

    client = connect_verified_qbt(
        code_dir, state_dir, run_live_check=run_live_check, qbt_port=qbt_port
    )
    targets = resolve_torrent_hashes(client.fetch_torrents(), prefixes)
    hashes = [str(item.get("hash") or "").lower() for item in targets]
    if category is not None:
        client.set_category(hashes, category)
    client.change_tags(hashes, add=added, remove=removed)
    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "action": "label",
                    "count": len(hashes),
                    "hashes": hashes,
                    "category": category,
                    "tags_added": added,
                    "tags_removed": removed,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(f"PASS: label applied to {len(hashes)} torrent(s)")
    return 0
