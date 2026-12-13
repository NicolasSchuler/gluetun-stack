"""Exercise the documented first-time key import with disposable files."""

from __future__ import annotations

import re
import subprocess

from support import REPO, ScriptTestCase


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
