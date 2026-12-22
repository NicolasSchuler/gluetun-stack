"""Check the documented key import, emergency stop, app guide, and images."""

from __future__ import annotations

import ipaddress
import re
import struct
import subprocess
from pathlib import Path

from support import REPO, ScriptTestCase

# support puts lib/ on sys.path, so the package imports must follow it.
# isort: split
from gluetun_stack import country_ranking as RANKING

SCREENS = REPO / "docs/assets/screens"
SWIFT = REPO / "macos-app/Sources"
IMAGE_PAGES = (REPO / "README.md", *sorted((REPO / "docs").glob("*.md")))
# A page has to stay quick to load on a phone, and a clone small.
STILL_LIMIT_BYTES = 250_000
ANIMATION_LIMIT_BYTES = 2_500_000
SCREENS_LIMIT_BYTES = 6_000_000


def _webp_chunks(path: Path) -> list[bytes]:
    data = path.read_bytes()
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise AssertionError(f"{path.name} is not a WebP file")
    names, offset = [], 12
    while offset + 8 <= len(data):
        name, size = struct.unpack("<4sI", data[offset : offset + 8])
        names.append(name)
        offset += 8 + size + (size & 1)
    return names


class KeyImportTests(ScriptTestCase):
    def setUp(self) -> None:
        guide = (REPO / "docs/getting-started.md").read_text()
        section = guide.split("## Add your Proton WireGuard key\n", 1)[1]
        section = section.partition("\n## ")[0]
        (self.example,) = re.findall(r"```sh\n(.*?)\n```", section, re.DOTALL)
        self.home = self.temporary_directory()
        self.download = self.home / "Downloads/proton-wg.conf"
        self.download.parent.mkdir()
        self.destination = self.home / "secrets/wireguard_private_key"
        self.destination.parent.mkdir()

    def import_key(self, contents: str) -> int:
        self.download.write_bytes(contents.encode())
        result = subprocess.run(
            ["/bin/sh", "-c", self.example],
            cwd=self.home,
            env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        self.assertEqual(self.download.read_bytes(), contents.encode())
        self.assertNotIn("A" * 43, result.stdout + result.stderr)
        return result.returncode

    def test_import_is_private_and_never_replaces_an_existing_key(self) -> None:
        # A valid download survives import. Retrying cannot erase a working key.
        key = "A" * 43 + "="
        self.assertEqual(self.import_key(f"[Interface]\r\nPrivateKey = {key}\r\n"), 0)
        self.assertEqual(self.destination.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.destination.parent.stat().st_mode & 0o777, 0o700)
        self.assertNotEqual(self.import_key("PrivateKey = " + "B" * 43 + "=\n"), 0)
        self.assertEqual(self.destination.read_text(), key)

    def test_bad_download_never_creates_a_key(self) -> None:
        # A nonempty match alone used to allow a malformed or duplicate key.
        valid_line = "PrivateKey = " + "A" * 43 + "=\n"
        for contents in ("[Interface]\n", "PrivateKey = short\n", valid_line * 2):
            with self.subTest(contents=contents):
                self.assertNotEqual(self.import_key(contents), 0)
                self.assertFalse(self.destination.exists())

    def test_import_refuses_a_dangling_symlink(self) -> None:
        # No file should be created outside the secrets directory.
        target = self.home / "other-file"
        self.destination.symlink_to(target)
        self.assertNotEqual(self.import_key("PrivateKey = " + "A" * 43 + "=\n"), 0)
        self.assertFalse(target.exists())


class EmergencyStopTests(ScriptTestCase):
    def test_every_install_has_a_working_emergency_command(self) -> None:
        # Both spellings must reach the same script with the same arguments.
        guide = (REPO / "docs/troubleshooting.md").read_text()
        section = guide.split('<a id="emergency-stop"></a>', 1)[1]
        section = section.partition("\n## ")[0]
        self.assertIn("`gluetun-stack stop --timeout 0`", section)
        self.assertIn("`./stop-stack.sh --timeout 0`", section)
        self.assertIn("**Stop VPN**", section)

        root = self.temporary_directory()
        (root / "gluetun-stack").write_text((REPO / "gluetun-stack").read_text())
        (root / "lib").symlink_to(REPO / "lib")
        (root / "stop-stack.sh").write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n')
        for name in ("gluetun-stack", "stop-stack.sh"):
            (root / name).chmod(0o755)
        result = subprocess.run(
            ["./gluetun-stack", "stop", "--timeout", "0"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(result.stdout, "--timeout 0\n", result.stderr)

    def test_every_safety_page_leads_to_the_emergency_stop(self) -> None:
        for name in (
            "README.md",
            "docs/README.md",
            "docs/getting-started.md",
            "docs/verification.md",
        ):
            with self.subTest(name):
                self.assertIn(
                    "troubleshooting.md#emergency-stop", (REPO / name).read_text()
                )


class AppGuideTests(ScriptTestCase):
    def setUp(self) -> None:
        self.guide = (REPO / "docs/app.md").read_text()

    def test_status_table_names_every_status_of_the_app(self) -> None:
        source = (SWIFT / "GluetunStackUI/StatusVisuals.swift").read_text()
        body = source.split("func forStatus", 1)[1].partition("\npublic ")[0]
        titles = set(re.findall(r'\btitle: "([^"]+)"', body))
        self.assertGreater(len(titles), 8)
        documented = set(re.findall(r"^\| \*\*(.+?)\*\* \|", self.guide, re.MULTILINE))
        self.assertEqual(titles - documented - {"Stopping…"}, set())

    def test_safety_docs_match_cli_and_proxy_behavior(self) -> None:
        commands = (REPO / "docs/commands.md").read_text()
        alerts_section = commands.split("## `gluetun-stack alerts`", 1)[1].partition(
            "\n## "
        )[0]
        self.assertNotIn("Ctrl-D", alerts_section)

        self.assertIn("TORRENT_COMPLETE_WEBHOOK_VIA_PROXY=1", self.guide)
        self.assertIn("Send Through the VPN", self.guide)

        verification = (REPO / "docs/verification.md").read_text()
        self.assertIn("python:3-alpine", verification)
        self.assertIn("TCP", verification)

    def test_shortcut_table_matches_the_menus(self) -> None:
        symbols = {".command": "⌘", ".shift": "⇧"}
        source = (SWIFT / "GluetunStack/GluetunStackApp.swift").read_text()
        actual = set()
        for key, modifiers in re.findall(
            r'keyboardShortcut\("(\w)", modifiers: \[?([^\])]+)', source
        ):
            parts = {symbols[item.strip()] for item in modifiers.split(",")}
            actual.add("".join(s for s in "⇧⌘" if s in parts) + key.upper())
        documented = set(
            re.findall(r"^\| \*\*([⇧⌘]+\w)\*\* \|", self.guide, re.MULTILINE)
        )
        self.assertGreater(len(actual), 5)
        self.assertEqual(actual - documented, set())

    def test_settings_table_names_every_pane(self) -> None:
        source = (SWIFT / "GluetunStackUI/SettingsView.swift").read_text()
        titles = source.split("var title: String", 1)[1].partition("var ")[0]
        for pane in re.findall(r'return "([^"]+)"', titles):
            with self.subTest(pane):
                self.assertIn(f"| **{pane}** |", self.guide)


class DocumentationImageTests(ScriptTestCase):
    def references(self) -> list[tuple[Path, str, Path]]:
        found = []
        for page in IMAGE_PAGES:
            text = page.read_text()
            for target in re.findall(r'(?:src|srcset)="([^"]+)"', text) + re.findall(
                r"!\[[^\]]*\]\(([^)\s]+)", text
            ):
                if "://" not in target:
                    found.append((page, target, (page.parent / target).resolve()))
        return found

    def test_every_image_exists_and_every_screen_is_used(self) -> None:
        references = self.references()
        missing = [f"{p.name}: {t}" for p, t, path in references if not path.is_file()]
        self.assertEqual(missing, [])
        used = {path for _, _, path in references}
        unused = {p.name for p in SCREENS.glob("*.webp") if p.resolve() not in used}
        self.assertEqual(unused, set())

    def test_screens_have_alt_text_and_a_dark_variant(self) -> None:
        for page in IMAGE_PAGES:
            for picture in re.findall(
                r"<picture>.*?</picture>", page.read_text(), re.DOTALL
            ):
                with self.subTest(page=page.name, picture=picture[:80]):
                    alt = re.search(r'<img[^>]*\balt="([^"]*)"', picture)
                    assert alt is not None
                    self.assertGreater(len(alt.group(1)), 20)
                    dark = re.search(
                        r'prefers-color-scheme: dark[^>]*srcset="([^"]+)"', picture
                    )
                    light = re.search(r'<img[^>]*\bsrc="([^"]+)"', picture)
                    assert dark is not None and light is not None
                    self.assertEqual(
                        dark.group(1), light.group(1).replace("-light", "-dark")
                    )

    def test_screens_stay_small_and_carry_no_metadata(self) -> None:
        total = 0
        images = sorted(SCREENS.glob("*.webp"))
        self.assertTrue(images)
        for image in images:
            with self.subTest(image.name):
                chunks = _webp_chunks(image)
                # EXIF or XMP could name the Mac or the person who took it.
                self.assertFalse({b"EXIF", b"XMP "} & set(chunks))
                size = image.stat().st_size
                total += size
                limit = (
                    ANIMATION_LIMIT_BYTES if b"ANMF" in chunks else STILL_LIMIT_BYTES
                )
                self.assertLessEqual(size, limit)
        self.assertLessEqual(total, SCREENS_LIMIT_BYTES)

    def test_sample_data_is_fictional_and_matches_the_defaults(self) -> None:
        sources = (SWIFT / "GluetunStackSnapshotter").glob("*.swift")
        text = "\n".join(path.read_text() for path in sorted(sources))
        example = [
            ipaddress.ip_network(net)
            for net in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
        ]
        for found in set(re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text)):
            address = ipaddress.ip_address(found)
            with self.subTest(found):
                self.assertTrue(
                    address.is_loopback or any(address in net for net in example)
                )
        self.assertEqual(set(re.findall(r"/Users/(\w+)", text)), {"alex"})
        block = text.split("let sampleDefaultCountries = [", 1)[1].partition("]")[0]
        self.assertEqual(
            tuple(re.findall(r'"([^"]+)"', block)), RANKING.DEFAULT_COUNTRIES
        )
