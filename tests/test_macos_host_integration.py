"""Real macOS host integration tests (no container VM or VPN required)."""

from __future__ import annotations

import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "lib") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "lib"))

from gluetun_stack import completion_hooks  # noqa: E402


@unittest.skipUnless(sys.platform == "darwin", "macOS-only real xattr integration")
class MacOSHostIntegrationTests(unittest.TestCase):
    def test_apply_finder_tag_roundtrip_with_real_xattr(self) -> None:
        with tempfile.TemporaryDirectory(prefix="gluetun-xattr-") as tmp:
            target = Path(tmp) / "ubuntu.iso"
            target.write_bytes(b"iso-data")

            first = completion_hooks.apply_finder_tag(target, "Green")
            self.assertEqual(first["status"], "ok")
            self.assertEqual(first["tag"], "Green")

            proc = subprocess.run(
                [
                    "/usr/bin/xattr",
                    "-px",
                    completion_hooks.FINDER_TAGS_XATTR,
                    "--",
                    str(target),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            tags = plistlib.loads(bytes.fromhex("".join(proc.stdout.split())))
            self.assertIn("Green", tags)

            # Second call with same tag is idempotent.
            second = completion_hooks.apply_finder_tag(target, "Green")
            self.assertEqual(second["status"], "ok")
            self.assertTrue(second.get("unchanged"))

            # Adding a second tag preserves the first tag.
            third = completion_hooks.apply_finder_tag(target, "Blue")
            self.assertEqual(third["status"], "ok")
            proc2 = subprocess.run(
                [
                    "/usr/bin/xattr",
                    "-px",
                    completion_hooks.FINDER_TAGS_XATTR,
                    "--",
                    str(target),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            tags2 = plistlib.loads(bytes.fromhex("".join(proc2.stdout.split())))
            self.assertEqual(tags2, ["Green", "Blue"])

            # Empty tag is skipped cleanly.
            skipped = completion_hooks.apply_finder_tag(target, "")
            self.assertEqual(skipped["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
