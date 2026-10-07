"""sync-trackers.sh: the boundary between an editable list and qBittorrent."""

from __future__ import annotations

import unittest

from support import (
    TrackerSyncFixture,
)


class TrackerSyncTests(TrackerSyncFixture):
    def test_a_valid_list_is_applied_and_verified(self) -> None:
        result, calls = self.run_sync(
            "udp://tracker-one.example:1337/announce\n"
            "https://tracker-two.example/announce\n"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("synchronized and verified 2 trackers", result.stdout)
        self.assertEqual(len(self.posted_preferences(calls)), 1)

    def test_a_quote_bearing_entry_never_reaches_qbittorrent(self) -> None:
        # The list is interpolated into a JSON body. An unescaped quote would
        # close the string and let the rest of the line set other preferences.
        result, calls = self.run_sync(
            'udp://tracker-one.example:1337/announce\n'
            'udp://evil.example","add_trackers_enabled":false\n'
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("invalid tracker URL", result.stdout)
        self.assertEqual(self.posted_preferences(calls), [])

    def test_a_non_url_entry_never_reaches_qbittorrent(self) -> None:
        result, calls = self.run_sync(
            "udp://tracker-one.example:1337/announce\njavascript:alert(1)\n"
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("invalid tracker URL", result.stdout)
        self.assertEqual(self.posted_preferences(calls), [])

    def test_an_oversized_list_never_reaches_qbittorrent(self) -> None:
        result, calls = self.run_sync(
            "udp://tracker-one.example:1337/announce\n"
            "udp://tracker-two.example:1337/announce\n",
            MAX_TRACKERS="1",
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("unexpected tracker count", result.stdout)
        self.assertEqual(self.posted_preferences(calls), [])


if __name__ == "__main__":
    unittest.main()
