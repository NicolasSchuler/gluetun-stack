"""sync-trackers.sh: the boundary between an editable list and qBittorrent."""

from __future__ import annotations

import subprocess
import unittest

from support import (
    REPO,
    TrackerSyncFixture,
)


class TrackerSyncTests(TrackerSyncFixture):
    def test_lost_confirmation_after_write_leaves_the_update_uncertain(self):
        for flag, diagnostic in (
            ("FAKE_LOST_POST_RESPONSE", "update was not confirmed"),
            ("FAKE_LOST_READBACK", "list may have changed"),
        ):
            with self.subTest(flag=flag):
                result, calls = self.run_sync(
                    "https://tracker.example/announce\n", **{flag: "1"}
                )
                self.assertEqual(len(self.posted_preferences(calls)), 1)
                self.assertEqual(result.returncode, 1)
                self.assertIn(diagnostic, result.stdout)
                self.assertNotIn("synchronized and verified", result.stdout)

    def test_a_valid_list_is_applied_and_verified(self) -> None:
        result, calls = self.run_sync(
            "udp://tracker-one.example:1337/announce\n"
            "https://tracker-two.example/announce\n"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("synchronized and verified 2 trackers", result.stdout)
        self.assertEqual(len(self.posted_preferences(calls)), 1)

    def test_large_valid_list_is_posted_from_a_file(self):
        tracker_list = "".join(
            f"https://tracker{index}.example/announce?{'&' * 1990}\n"
            for index in range(32)
        )
        self.assertLess(len(tracker_list), 65536)
        result, calls = self.run_sync(tracker_list)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("synchronized and verified 32 trackers", result.stdout)
        (post_file,) = self.posted_preferences(calls)
        self.assertLess(len(post_file), 256)
        self.assertFalse(
            any(arg.startswith("--post-data") for call in calls for arg in call)
        )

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

    def test_url_filter_accepts_only_external_trackers(self) -> None:
        # The script's own awk filter, run once over the whole table. The tests
        # below prove that a rejected entry stops a real synchronization.
        script = (REPO / "qbittorrent/sync-trackers.sh").read_text()
        awk_filter = script.split("tracker_url_awk='\n", 1)[1].split("\n'\n", 1)[0]
        external = [
            "https://[2606:4700:4700::1111]:6969/announce",
            "udp://[2606:4700:4700:0:0:0:0:1111]/announce",
            "https://tracker.example./announce",
            "udp://tracker-one.example:1337/announce",
        ]
        refused = [
            "http://127.0.0.1:8080/announce",
            "http://localhost:8080/announce",
            "http://10.0.0.1/announce",
            "http://192.168.1.1/announce",
            "http://169.254.169.254/latest",
            "http://[::1]:8080/announce",
            "http://[::0:1]:8080/announce",
            "http://[0:0::1]/announce",
            "http://[::127.0.0.1]/announce",
            "http://[::ffff:127.0.0.1]/announce",
            "http://[fe80::1]/announce",
            "http://[fc00::1]/announce",
            "http://[ff02::1]/announce",
            "http://[2002:7f00:1::]/announce",
            "http://[not-ipv6]/announce",
            "http://qbittorrent:8080/announce",
            "http://gluetun:8000/v1/vpn/status",
            "https://bad$host.example/announce",
            "https://foo..bar.example/announce",
            "https://-bad.example/announce",
            "https://1.2.3.4.5/announce",
            "http://user@tracker.example/announce",
            "http:///announce",
            "http://tracker.local:8080/announce",
            "http://localhost.localdomain:8080/announce",
            "http://service.internal/announce",
            "http://router.home.arpa/announce",
            "http://198.18.0.1:6969/announce",
            "http://127.0.0.1./announce",
            "https://LOCALHOST/list.txt",
            "https://10.89.0.1/list.txt",
            "https://tracker.internal/list.txt",
        ]
        result = subprocess.run(
            ["awk", awk_filter + "\n{ print is_safe_tracker_url($0) }"],
            input="\n".join(external + refused) + "\n",
            text=True,
            capture_output=True,
            check=True,
        )
        verdicts = dict(zip(external + refused, result.stdout.split(), strict=True))
        self.assertEqual([u for u in external if verdicts[u] != "1"], [])
        self.assertEqual([u for u in refused if verdicts[u] == "1"], [])

    def test_hardened_tracker_url_and_download_boundaries(self) -> None:
        # Oversized download, NUL bytes, backslash, >2048 chars, empty list,
        # loopback/private/userinfo/empty-host URLs are all rejected.
        oversized, calls = self.run_sync(
            "udp://tracker-one.example:1337/announce\n" * 4, MAX_DOWNLOAD_BYTES="32"
        )
        self.assertEqual(oversized.returncode, 1)
        self.assertEqual(self.posted_preferences(calls), [])

        for bad_list in (
            "udp://tracker.example/announce\x00extra\n",
            "udp://tracker.example/a\\b\n",
            f"https://tracker.example/{'a' * 2040}\n",
            "\n\n",
            "http://127.0.0.1:8080/announce\n",
        ):
            with self.subTest(bad_list=bad_list[:40]):
                res, bad_calls = self.run_sync(bad_list)
                self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
                self.assertEqual(self.posted_preferences(bad_calls), [])

        # Global unicast IPv6 literal trackers and FQDN with trailing root dot work.
        ipv6_ok, ipv6_calls = self.run_sync(
            "https://[2606:4700:4700::1111]:6969/announce\n"
            "udp://[2606:4700:4700:0:0:0:0:1111]/announce\n"
            "https://tracker.example./announce\n"
        )
        self.assertEqual(ipv6_ok.returncode, 0, ipv6_ok.stdout + ipv6_ok.stderr)
        self.assertEqual(len(self.posted_preferences(ipv6_calls)), 1)

        # Non-HTTPS TRACKERS_URL is rejected at startup.
        non_https, calls = self.run_sync(
            "udp://tracker-one.example:1337/announce\n",
            TRACKERS_URL="http://trackers.example/list.txt",
        )
        self.assertEqual(non_https.returncode, 1)
        self.assertEqual(calls, [])

        # Deduplication and CRLF normalization.
        dedup, dedup_calls = self.run_sync(
            "udp://tracker-one.example:1337/announce\r\n"
            "udp://tracker-one.example:1337/announce\r\n"
        )
        self.assertEqual(dedup.returncode, 0, dedup.stdout + dedup.stderr)
        self.assertIn("synchronized and verified 1 trackers", dedup.stdout)
        self.assertEqual(len(self.posted_preferences(dedup_calls)), 1)

        # Readback mismatch or oversized preferences response fails.
        mismatch, _ = self.run_sync(
            "udp://tracker-one.example:1337/announce\n",
            FAKE_PREFERENCES_READBACK='{"add_trackers_enabled":false}',
        )
        self.assertEqual(mismatch.returncode, 1)
        self.assertIn("readback did not match", mismatch.stdout)

        # L8: Readback at exact MAX_PREFERENCES_BYTES passes; +1 byte fails.
        base_tracker = "udp://tracker-one.example:1337/announce"
        exact_prefix = (
            f'{{"add_trackers_enabled":true,"add_trackers":"{base_tracker}",'
            '"pad":"'
        )
        exact_pad = "x" * (128 - len(exact_prefix) - 2)
        exact_ok, _ = self.run_sync(
            f"{base_tracker}\n",
            MAX_PREFERENCES_BYTES="128",
            FAKE_PREFERENCES_READBACK=f'{exact_prefix}{exact_pad}"}}',
        )
        self.assertEqual(exact_ok.returncode, 0, exact_ok.stdout + exact_ok.stderr)
        over_one, _ = self.run_sync(
            f"{base_tracker}\n",
            MAX_PREFERENCES_BYTES="128",
            FAKE_PREFERENCES_READBACK=f'{exact_prefix}{exact_pad}x"}}',
        )
        self.assertEqual(over_one.returncode, 1)
        self.assertIn("exceeds 128 bytes", over_one.stdout)

        # A qBittorrent address outside this namespace fails.
        remote_qbt, qbt_calls = self.run_sync(
            "udp://tracker-one.example:1337/announce\n",
            QBITTORRENT_URL="http://198.51.100.10:8080",
        )
        self.assertEqual(remote_qbt.returncode, 1)
        self.assertEqual(qbt_calls, [])

        for bad_qbt_url in (
            "http://127.0.0.1:",
            "http://127.0.0.1:8080/extra",
            "http://127.0.0.1:70000",
            "@".join(("http://127.0.0.1:8080", "evil:80")),
        ):
            res_qbt, calls_qbt = self.run_sync(
                "udp://tracker-one.example:1337/announce\n",
                QBITTORRENT_URL=bad_qbt_url,
            )
            self.assertEqual(res_qbt.returncode, 1, bad_qbt_url)
            self.assertEqual(calls_qbt, [], bad_qbt_url)

        for bad_trackers_url in (
            "https://169.254.169.254/latest/meta-data",
        ):
            res_trk, calls_trk = self.run_sync(
                "udp://tracker-one.example:1337/announce\n",
                TRACKERS_URL=bad_trackers_url,
            )
            self.assertEqual(res_trk.returncode, 1, bad_trackers_url)
            self.assertEqual(calls_trk, [], bad_trackers_url)


if __name__ == "__main__":
    unittest.main()
