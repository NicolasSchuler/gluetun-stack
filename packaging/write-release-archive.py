#!/usr/bin/env python3

"""Write a directory as a .tar.gz whose bytes depend only on its contents.

Anyone can then rebuild a release from its tag and compare it with the
published file. Owners, order, timestamps and permission bits are normalized,
because a checkout sets all of them differently on every machine.

Usage: write-release-archive.py SOURCE_DIR OUTPUT.tar.gz UNIX_TIMESTAMP
"""

from __future__ import annotations

import gzip
import sys
import tarfile
from pathlib import Path


def write_archive(source: Path, output: Path, timestamp: int) -> None:
    """Archive `source` under its own name, normalizing everything but content."""

    def normalized(info: tarfile.TarInfo) -> tarfile.TarInfo:
        if not (info.isfile() or info.isdir()):
            raise ValueError(f"unexpected file type in the release: {info.name}")
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        info.mtime = timestamp
        info.mode = 0o755 if info.isdir() or info.mode & 0o100 else 0o644
        return info

    members = [source, *sorted(source.rglob("*"))]
    with (
        output.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=timestamp) as packed,
        tarfile.open(fileobj=packed, mode="w", format=tarfile.USTAR_FORMAT) as archive,
    ):
        for member in members:
            name = str(member.relative_to(source.parent))
            archive.add(member, arcname=name, recursive=False, filter=normalized)


def main(argv: list[str]) -> int:
    """Run the command line described in the module docstring."""
    if len(argv) != 3 or not argv[2].isdigit():
        sys.stderr.write(f"{__doc__}\n")
        return 2
    write_archive(Path(argv[0]).resolve(), Path(argv[1]), int(argv[2]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
