"""The image versions that this release was tested with on a real stack.

The stack follows each image's `latest` tag, so a newer image can arrive at any
time. These digests are what `gluetun-stack images` compares against to say
whether the downloaded versions are the tested ones. They are information, never
a gate: whether a stack is safe is decided by the live check on every start.

Update them only after a passed live run (`e2e/live_vpn_e2e.py`), together with
`docs/live-test-results.md`.
"""

from __future__ import annotations

TESTED_ON = "2026-12-26"
TESTED_DIGESTS: dict[str, str] = {
    "docker.io/qmcgaw/gluetun": (
        "sha256:c6e5137f3e678c597131bcd48b49d57c06427daeadc0381d9f2f2ed2d262fbf3"
    ),
    "docker.io/qbittorrentofficial/qbittorrent-nox": (
        "sha256:6b5e82f11632e54ac0392b666f5592cdedfe2d4372eb55a02dcf35f906a12643"
    ),
    "docker.io/library/python": (
        "sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b"
    ),
}
