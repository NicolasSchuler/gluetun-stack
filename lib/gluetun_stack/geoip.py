"""GeoIP database download support."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from gluetun_stack.fs_security import open_runtime_directory, read_safe_bytes
from gluetun_stack.verb_args import expect_args

if TYPE_CHECKING:
    from datetime import date
    from typing import Any


def geoip_is_fresh(path: Path, max_age_days: int) -> bool:
    """True if path was modified within max_age_days; non-positive limits mean stale."""
    import time

    if max_age_days <= 0:
        return False
    age_seconds = max(0.0, time.time() - path.stat().st_mtime)
    return age_seconds <= max_age_days * 86400


def geoip_release_candidates(today: date) -> list[str]:
    """DB-IP publishes monthly; the previous release covers the first days."""
    from datetime import date as _date

    previous = (
        _date(today.year - 1, 12, 1)
        if today.month == 1
        else _date(today.year, today.month - 1, 1)
    )
    return [f"{today:%Y-%m}", f"{previous:%Y-%m}"]


def _copy_compressed(compressed: Any, output: Any, limit: int) -> None:
    written = 0
    while chunk := compressed.read(1024 * 1024):
        written += len(chunk)
        if written > limit:
            raise ValueError(f"expanded database exceeds {limit} bytes")
        output.write(chunk)


def gunzip_bounded(source: Path, destination: Path, limit: int) -> None:
    """Streams a gzip archive out, aborting past LIMIT expanded bytes."""
    import gzip
    import zlib

    created = False
    try:
        with gzip.open(source, "rb") as compressed, destination.open("xb") as output:
            created = True
            _copy_compressed(compressed, output, limit)
    except FileExistsError:
        raise
    except (EOFError, OSError, ValueError, zlib.error):
        if created:
            destination.unlink(missing_ok=True)
        raise


def geoip_install(source: Path, destination: Path) -> None:
    """Atomically install a validated database to exact non-dir/non-symlink path."""
    import secrets
    import stat
    from contextlib import suppress

    data = read_safe_bytes(source, max_bytes=1024 * 1024 * 1024)
    directory = open_runtime_directory(destination.parent)
    leaf = destination.name
    if not leaf or leaf in (".", ".."):
        os.close(directory)
        raise ValueError("expected a regular destination file")
    temp_name = f".{leaf}.tmp-{secrets.token_hex(16)}"
    try:
        try:
            info = os.lstat(leaf, dir_fd=directory)
        except FileNotFoundError:
            pass
        else:
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise ValueError(f"{destination} must be a regular file")
        descriptor = os.open(
            temp_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o644,
            dir_fd=directory,
        )
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(handle.fileno(), 0o644)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, leaf, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temp_name, dir_fd=directory)
        os.close(directory)


def verb_geoip_fresh(raw: list[str]) -> int:
    """`geoip-fresh DB DAYS`: exit 0 when DB is at most DAYS old."""
    db_arg, days_arg = expect_args("geoip-fresh", raw, 2)
    return 0 if geoip_is_fresh(Path(db_arg), int(days_arg)) else 1


def verb_geoip_releases(raw: list[str]) -> int:
    """`geoip-releases`: print the candidate release months."""
    from datetime import date as _date

    expect_args("geoip-releases", raw, 0)
    print("\n".join(geoip_release_candidates(_date.today())))
    return 0


def verb_geoip_install(raw: list[str]) -> int:
    """`geoip-install SOURCE DEST`: install the database atomically."""
    src_arg, dst_arg = expect_args("geoip-install", raw, 2)
    geoip_install(Path(src_arg), Path(dst_arg))
    return 0


def verb_gunzip_bounded(raw: list[str]) -> int:
    """`gunzip-bounded SOURCE DEST LIMIT`: decompress within LIMIT."""
    src_arg, dst_arg, limit_arg = expect_args("gunzip-bounded", raw, 3)
    gunzip_bounded(Path(src_arg), Path(dst_arg), int(limit_arg))
    return 0
