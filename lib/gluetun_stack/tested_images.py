"""The image versions that this release was tested with on a real stack.

The stack follows each image's `latest` tag, so a newer image can arrive at any
time. These digests are what `gluetun-stack images` compares against to say
whether the downloaded versions are the tested ones. They are information, never
a gate: whether a stack is safe is decided by the live check on every start.

Update them only after a passed live run (`e2e/live_vpn_e2e.py`), together with
`docs/live-test-results.md`.
"""

from __future__ import annotations

TESTED_ON = "2026-12-22"
TESTED_DIGESTS: dict[str, str] = {
    "docker.io/qmcgaw/gluetun": (
        "sha256:6de0e8b9654e44b83eb74b78777b5d8acd05d157362bdd990086745a7412a468"
    ),
    "docker.io/qbittorrentofficial/qbittorrent-nox": (
        "sha256:e1f616788e97894585e831da5a104aa09c6d91526fd00d5d931fff047dc3d8bf"
    ),
    "docker.io/library/python": (
        "sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b"
    ),
}
