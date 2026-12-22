"""Which container images are here, and which are only taking up space."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from support import REPO, compose_service

# support puts lib/ on sys.path, so the package imports must follow it.
# isort: split
from gluetun_stack.cli import images
from gluetun_stack.tested_images import TESTED_DIGESTS

GLUETUN = "docker.io/qmcgaw/gluetun"
GLUETUN_SOURCE = "https://github.com/qdm12/gluetun"


def image(identifier: str, created: str, **changes: object) -> dict[str, object]:
    """Describe an image the way both engines report it."""
    return {
        "Id": identifier,
        "Created": created if "T" in created else f"{created}T00:00:00Z",
        "Size": 50_000_000,
        "RepoTags": changes.get("tags", []),
        "RepoDigests": changes.get("digests", []),
        "Config": {
            "Labels": {
                images.SOURCE_LABEL: changes.get("source", GLUETUN_SOURCE),
                "org.opencontainers.image.revision": "0123456789abcdef",
            }
        },
    }


class FakeEngine:
    """An engine whose images are a dictionary of ID to description."""

    def __init__(self, *found: dict[str, object], in_use: str = "") -> None:
        self.found = {str(item["Id"]): item for item in found}
        self.in_use = in_use
        self.removed: list[str] = []

    def read(self, arguments: list[str]) -> str | None:
        if arguments[:2] == ["image", "ls"]:
            return "\n".join(f"{identifier}\t<none>" for identifier in self.found)
        if arguments[:2] == ["image", "rm"]:
            if arguments[2] == self.in_use:
                return None
            self.removed.append(arguments[2])
            return ""
        matches = [
            item
            for item in self.found.values()
            if arguments[2] in item["RepoTags"]  # type: ignore[operator]
        ]
        return json.dumps(matches) if matches else None

    def inspect_images(self, references: list[str]) -> list[dict[str, object]]:
        return [self.found[reference] for reference in references]


class ImageTests(unittest.TestCase):
    def use(self, engine: FakeEngine) -> FakeEngine:
        patch = mock.patch.object(images, "_Engine", return_value=engine)
        patch.start()
        self.addCleanup(patch.stop)
        return engine

    def run_command(self, command: object, *arguments: str) -> tuple[int, str]:
        with redirect_stdout(io.StringIO()) as shown:
            status = command(Path("/nonexistent"), list(arguments))  # type: ignore[operator]
        return status, shown.getvalue()

    def test_the_image_names_are_the_ones_compose_uses(self) -> None:
        for service, reference in images.SERVICE_IMAGES.items():
            overlay = {
                "gluetun": "compose.yaml",
                "qbittorrent": "compose.qbittorrent.yaml",
                "trackers-sync": "compose.trackers.yaml",
                "vpn-proxy": "compose.proxy.yaml",
            }[service]
            with self.subTest(service=service):
                self.assertEqual(
                    compose_service(REPO / overlay, service)["image"], reference
                )
        self.assertEqual(set(images.IMAGE_TITLES), set(TESTED_DIGESTS))

    def test_a_tested_version_is_told_from_another_one(self) -> None:
        tested = f"{GLUETUN}@{TESTED_DIGESTS[GLUETUN]}"
        other = f"{GLUETUN}@sha256:{'0' * 64}"
        for digest, expected in ((tested, True), (other, False)):
            with self.subTest(digest=digest):
                self.use(
                    FakeEngine(
                        image(
                            "a",
                            "2026-12-01",
                            tags=[f"{GLUETUN}:latest"],
                            digests=[digest],
                        )
                    )
                )
                status, shown = self.run_command(images.manage_images, "--json")
                found = {item["name"]: item for item in json.loads(shown)["images"]}
                self.assertEqual(status, 0)
                self.assertIs(found["Gluetun"]["tested"], expected)
                self.assertEqual(found["Gluetun"]["version"], "build 0123456")
                self.assertFalse(found["qBittorrent"]["downloaded"])

    def test_only_replaced_images_of_this_stack_are_removed(self) -> None:
        engine = self.use(
            FakeEngine(
                image("current", "2026-12-20", tags=[f"{GLUETUN}:latest"]),
                image("previous", "2026-12-10"),
                image("older", "2026-11-10"),
                image("oldest", "2026-10-10"),
                image("other-project", "2026-01-01", source="https://example.com/x"),
            )
        )
        status, shown = self.run_command(images.manage_prune_images, "--yes")
        self.assertEqual(status, 0)
        self.assertEqual(engine.removed, ["older", "oldest"])
        self.assertIn("removed 2 old images", shown)
        engine.removed.clear()
        self.run_command(images.manage_prune_images, "--yes", "--all")
        self.assertEqual(engine.removed, ["previous", "older", "oldest"])

    def test_two_builds_from_one_day_keep_the_newer_one(self) -> None:
        engine = self.use(
            FakeEngine(
                image("morning", "2026-12-10T08:00:00Z"),
                image("evening", "2026-12-10T20:00:00Z"),
            )
        )
        _, shown = self.run_command(images.manage_prune_images, "--yes")
        self.assertEqual(engine.removed, ["morning"])
        self.assertIn("built 2026-12-10,", shown)

    def test_nothing_is_removed_without_an_answer(self) -> None:
        engine = self.use(
            FakeEngine(image("previous", "2026-12-10"), image("older", "2026-11-10"))
        )
        status, shown = self.run_command(images.manage_prune_images, "--json")
        self.assertEqual((status, len(json.loads(shown)["images"])), (0, 1))
        with mock.patch.object(images.sys, "stdin") as terminal:
            terminal.isatty.return_value = False
            with self.assertRaisesRegex(ValueError, "--yes"):
                self.run_command(images.manage_prune_images)
            terminal.isatty.return_value = True
            with mock.patch("builtins.input", return_value=""):
                self.run_command(images.manage_prune_images)
        self.assertEqual(engine.removed, [])

    def test_an_image_in_use_is_reported_and_kept(self) -> None:
        engine = self.use(
            FakeEngine(
                image("previous", "2026-12-10"),
                image("older", "2026-11-10"),
                in_use="older",
            )
        )
        status, shown = self.run_command(images.manage_prune_images, "--yes")
        self.assertEqual((status, engine.removed), (1, []))
        self.assertIn("still in use", shown)


if __name__ == "__main__":
    unittest.main()
