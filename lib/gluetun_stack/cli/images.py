"""`gluetun-stack images` and `prune-images`: which image versions are here.

The stack follows the `latest` tags, which leaves two questions open that these
commands answer without using the network: which versions are on this Mac and have
they been tested with this release, and which old ones only take up space.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from gluetun_stack.cli.engine import extract_image_digest, pinned_engine_cmd
from gluetun_stack.compose import (
    active_stack_services,
    resolve_stack_topology,
    resolve_trackers_sync_enabled,
)
from gluetun_stack.constants import SCHEMA_VERSION
from gluetun_stack.errors import CommandTimeout, UsageError
from gluetun_stack.process import run_bounded
from gluetun_stack.tested_images import TESTED_DIGESTS, TESTED_ON
from gluetun_stack.text_sanitize import format_bytes_human

# test_compose compares these with the Compose files.
SERVICE_IMAGES = {
    "gluetun": "docker.io/qmcgaw/gluetun:latest",
    "qbittorrent": "docker.io/qbittorrentofficial/qbittorrent-nox:latest",
    "trackers-sync": "docker.io/qmcgaw/gluetun:latest",
    "vpn-proxy": "docker.io/library/python:3-alpine",
}
IMAGE_TITLES = {
    "docker.io/qmcgaw/gluetun": "Gluetun",
    "docker.io/qbittorrentofficial/qbittorrent-nox": "qBittorrent",
    "docker.io/library/python": "Python (shared proxy)",
}
# An image that lost its tag has no name left, only the labels it was built with.
# The Python image has none, so its old versions can't be told from another
# project's and are left alone.
SOURCE_LABEL = "org.opencontainers.image.source"
SOURCE_TITLES = {
    "https://github.com/passteque/gluetun": "Gluetun",
    "https://github.com/qdm12/gluetun": "Gluetun",
    "https://github.com/qbittorrent/docker-qbittorrent-nox": "qBittorrent",
}


class _Engine:
    """Bounded calls to the saved runtime, whose endpoint was checked once."""

    def __init__(self, state_dir: Path) -> None:
        pinned = pinned_engine_cmd(state_dir)
        if pinned is None:
            raise ValueError(
                "the saved container runtime isn't available; start it and try again"
            )
        self._command, self._env = pinned

    def read(self, arguments: list[str]) -> str | None:
        """Return the output, or None when the engine reports an error."""
        try:
            status, raw = run_bounded(
                [*self._command, *arguments], 20.0, 4194304, env=self._env
            )
        except (CommandTimeout, OSError, ValueError) as exc:
            raise ValueError(f"the container runtime didn't answer: {exc}") from None
        return raw.decode("utf-8", "replace") if status == 0 else None

    def inspect_images(self, references: list[str]) -> list[dict[str, Any]]:
        """Inspect images that are known to exist."""
        text = self.read(["image", "inspect", *references]) if references else "[]"
        parsed = json.loads(text) if text else []
        return [item for item in parsed if isinstance(item, dict)]


def _labels(image: dict[str, Any]) -> dict[str, str]:
    config = image.get("Config")
    labels = config.get("Labels") if isinstance(config, dict) else None
    return labels if isinstance(labels, dict) else {}


def _version(image: dict[str, Any]) -> str | None:
    labels = _labels(image)
    for key in ("version", "ref.name"):
        value = labels.get(f"org.opencontainers.image.{key}", "latest")
        if value != "latest":
            return value
    config = image.get("Config") or {}
    for entry in config.get("Env") or []:
        if str(entry).startswith("PYTHON_VERSION="):
            return str(entry).partition("=")[2]
    revision = labels.get("org.opencontainers.image.revision", "")
    return f"build {revision[:7]}" if revision else None


def list_images(state_dir: Path) -> dict[str, Any]:
    """Describe the image of every service in the current configuration."""
    env_path = state_dir / ".env"
    source = env_path if env_path.is_file() else None
    profile, proxy_enabled, _ = resolve_stack_topology(source)
    services = active_stack_services(
        profile=profile,
        proxy_enabled=proxy_enabled,
        trackers_sync_enabled=resolve_trackers_sync_enabled(source),
    )
    engine = _Engine(state_dir)
    entries = []
    for reference in dict.fromkeys(SERVICE_IMAGES[name] for name in services):
        repository = reference.rpartition(":")[0]
        text = engine.read(["image", "inspect", reference])
        found = json.loads(text) if text else []
        image = found[0] if found else None
        digest = (
            extract_image_digest(image.get("RepoDigests"), reference) if image else None
        )
        entries.append(
            {
                "name": IMAGE_TITLES[repository],
                "image": reference,
                "downloaded": image is not None,
                "version": _version(image) if image else None,
                "created": str(image.get("Created") or "")[:10] if image else None,
                "digest": digest,
                "tested": digest is not None and digest == TESTED_DIGESTS[repository],
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "tested_on": TESTED_ON,
        "images": entries,
    }


def manage_images(state_dir: Path, argv: list[str]) -> int:
    """Show the downloaded image versions."""
    as_json = False
    for item in argv:
        if item in ("-h", "--help"):
            print(
                "Usage: gluetun-stack images [--json]\n\n"
                "Show which image versions are on this Mac and whether this release\n"
                "was tested with them. Uses no network. To get newer images, run\n"
                "gluetun-stack upgrade-images."
            )
            return 0
        if item != "--json":
            raise UsageError(f"unknown images option: {item}")
        as_json = True
    report = list_images(state_dir)
    if as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    for entry in report["images"]:
        if not entry["downloaded"]:
            print(f"{entry['name']}: not downloaded yet")
            continue
        tested = (
            f"tested with this release on {report['tested_on']}"
            if entry["tested"]
            else "newer or older than the tested version; every start still checks it"
        )
        version = f" {entry['version']}" if entry["version"] else ""
        print(f"{entry['name']}{version}, built {entry['created']}: {tested}")
    return 0


def find_superseded(state_dir: Path, *, keep_previous: bool) -> list[dict[str, Any]]:
    """Find this stack's images that no tag points to any more, newest first."""
    engine = _Engine(state_dir)
    ids: list[str] = []
    # Engines list images without a tag in one, the other, or both of these.
    for arguments in (["--filter", "dangling=true"], []):
        listed = engine.read(
            ["image", "ls", "--no-trunc", *arguments, "--format", "{{.ID}}\t{{.Tag}}"]
        )
        if listed is None:
            raise ValueError("the images could not be listed")
        for line in listed.splitlines():
            image_id, _, tag = line.partition("\t")
            if tag.strip() in ("<none>", "") and image_id not in ids:
                ids.append(image_id)
    by_title: dict[str, list[dict[str, Any]]] = {}
    for image in engine.inspect_images(ids):
        title = SOURCE_TITLES.get(_labels(image).get(SOURCE_LABEL, ""))
        if title is None or image.get("RepoTags"):
            continue
        by_title.setdefault(title, []).append(
            {
                "name": title,
                "id": str(image["Id"]),
                "version": _version(image),
                "created": str(image.get("Created") or ""),
                "size_bytes": int(image.get("Size") or 0),
            }
        )
    superseded = []
    for images in by_title.values():
        # By the exact time: two builds from one day must not swap places.
        images.sort(key=lambda entry: entry["created"], reverse=True)
        for entry in images:
            entry["created"] = entry["created"][:10]
        superseded += images[1:] if keep_previous else images
    return superseded


def manage_prune_images(state_dir: Path, argv: list[str]) -> int:
    """Remove image versions that this stack has replaced."""
    options = {"--json": False, "--yes": False, "--all": False}
    for item in argv:
        if item in ("-h", "--help"):
            print(
                "Usage: gluetun-stack prune-images [--all] [--yes] [--json]\n\n"
                "Remove old Gluetun and qBittorrent images that newer ones replaced.\n"
                "Shows them and asks first. Images in use, the current ones, volumes\n"
                "and your downloads are never touched.\n\n"
                "  --all   Also remove the previous version, normally kept\n"
                "  --yes   Don't ask\n"
                "  --json  Print the result as JSON; removes nothing without --yes"
            )
            return 0
        if item not in options:
            raise UsageError(f"unknown prune-images option: {item}")
        options[item] = True
    images = find_superseded(state_dir, keep_previous=not options["--all"])
    confirmed = options["--yes"]
    if not options["--json"]:
        if not images:
            print("There are no old images to remove.")
            return 0
        for image in images:
            print(
                f"{image['name']} {image['version'] or ''}, built {image['created']}, "
                f"{format_bytes_human(image['size_bytes'])}"
            )
        if not confirmed:
            if not sys.stdin.isatty():
                raise ValueError("pass --yes to remove these images")
            confirmed = input("Remove these images? [y/N] ").strip().lower() == "y"
            if not confirmed:
                print("Nothing was removed.")
                return 0
    failed = False
    if confirmed:
        engine = _Engine(state_dir)
        for image in images:
            # Without --force the engine refuses to remove an image in use.
            image["removed"] = engine.read(["image", "rm", image["id"]]) is not None
            failed |= not image["removed"]
    if options["--json"]:
        payload = {"schema_version": SCHEMA_VERSION, "images": images}
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for image in images:
            if not image["removed"]:
                print(f"WARN: {image['name']} {image['created']} is still in use")
        print(f"PASS: removed {sum(image['removed'] for image in images)} old images")
    return 1 if failed else 0
