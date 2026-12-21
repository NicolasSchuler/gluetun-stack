#!/usr/bin/env python3
"""Offline MaxMind DB (MMDB) GeoIP reader and city-database validator."""

from __future__ import annotations

import argparse
import ipaddress
import math
import mmap
import os
import stat
import struct
import sys
import time
from pathlib import Path
from typing import Any

_LIB_DIR = str(Path(__file__).resolve().parent)
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

from gluetun_stack.text_sanitize import printable  # noqa: E402

METADATA_MARKER = b"\xab\xcd\xefMaxMind.com"
# MaxMind DB spec guarantees the metadata section is at most 128 KiB.
METADATA_SEARCH_WINDOW = 128 * 1024 + len(METADATA_MARKER)
POINTER_OFFSETS = (0, 0, 2048, 526336, 0)
# A depth bound alone does not stop repeated pointers expanding exponentially.
# These limits apply independently to each metadata/record decode, with ample
# room for a city record but bounded work and allocation for hostile databases.
MAX_DECODE_VALUES = 10000
MAX_DECODE_BYTES = 1024 * 1024
MAX_DECODE_SECONDS = 1.0
MAX_DATABASE_BYTES = 256 * 1024 * 1024
UINT_MAX_BYTES = {5: 2, 6: 4, 9: 8, 10: 16}


class InvalidDatabaseError(ValueError):
    """Raised when an MMDB file is malformed, truncated, or exceeds decode bounds."""


class Decoder:
    """Bounded MaxMind DB data-section decoder defending against pointer loops."""

    def __init__(
        self,
        data: bytes | mmap.mmap,
        pointer_base: int,
        end_offset: int | None = None,
    ) -> None:
        self.data = data
        self.pointer_base = pointer_base
        self.end_offset = len(data) if end_offset is None else end_offset

    def decode(self, offset: int, depth: int = 0) -> tuple[Any, int]:
        if depth == 0:
            self.remaining_values = MAX_DECODE_VALUES
            self.remaining_bytes = MAX_DECODE_BYTES
            self.deadline = time.monotonic() + MAX_DECODE_SECONDS
        self.remaining_values -= 1
        if self.remaining_values < 0:
            raise InvalidDatabaseError("MMDB decoding budget exceeded")
        if (depth == 0 or (self.remaining_values & 63) == 0) and (
            time.monotonic() > self.deadline
        ):
            raise InvalidDatabaseError("MMDB decoding budget exceeded")
        if depth > 128 or offset < 0 or offset >= self.end_offset:
            raise InvalidDatabaseError("invalid or cyclic MMDB data pointer")

        control = self.data[offset]
        offset += 1
        data_type = control >> 5
        if data_type == 0:
            if offset >= self.end_offset:
                raise InvalidDatabaseError("truncated MMDB extended type")
            extended = self.data[offset]
            if extended == 0:
                raise InvalidDatabaseError("invalid MMDB extended type")
            data_type = extended + 7
            offset += 1

        if data_type == 1:
            return self._decode_pointer(control, offset, depth)

        size, offset = self._decode_size(control & 0x1F, offset)
        if data_type == 14:
            if size not in (0, 1):
                raise InvalidDatabaseError("invalid MMDB boolean")
            return bool(size), offset
        end = offset + size
        if end > self.end_offset:
            raise InvalidDatabaseError("truncated MMDB value")
        if data_type not in (7, 11, 14):
            self.remaining_bytes -= size
            if self.remaining_bytes < 0:
                raise InvalidDatabaseError("MMDB decoded data exceeds byte budget")

        if data_type == 2:
            try:
                return self.data[offset:end].decode("utf-8"), end
            except UnicodeDecodeError as exc:
                raise InvalidDatabaseError("invalid UTF-8 string in MMDB") from exc
        if data_type == 3:
            if size != 8:
                raise InvalidDatabaseError("invalid MMDB double size")
            return struct.unpack(">d", self.data[offset:end])[0], end
        if data_type == 4:
            return self.data[offset:end], end
        if data_type in UINT_MAX_BYTES:
            if size > UINT_MAX_BYTES[data_type]:
                raise InvalidDatabaseError("invalid MMDB unsigned integer size")
            return int.from_bytes(self.data[offset:end], "big"), end
        if data_type == 7:
            result = {}
            current = offset
            for _ in range(size):
                key, current = self.decode(current, depth + 1)
                value, current = self.decode(current, depth + 1)
                if not isinstance(key, str):
                    raise InvalidDatabaseError("MMDB map key is not text")
                result[key] = value
            return result, current
        if data_type == 8:
            if size > 4:
                raise InvalidDatabaseError("invalid MMDB signed integer size")
            raw = int.from_bytes(self.data[offset:end], "big")
            return raw - (1 << 32) if size == 4 and raw & (1 << 31) else raw, end
        if data_type == 11:
            result = []
            current = offset
            for _ in range(size):
                value, current = self.decode(current, depth + 1)
                result.append(value)
            return result, current
        if data_type == 15:
            if size != 4:
                raise InvalidDatabaseError("invalid MMDB float size")
            return struct.unpack(">f", self.data[offset:end])[0], end
        raise InvalidDatabaseError(f"unsupported MMDB data type {data_type}")

    def _decode_pointer(self, control: int, offset: int, depth: int) -> tuple[Any, int]:
        pointer_size = ((control >> 3) & 0x3) + 1
        pointer_end = offset + pointer_size
        if pointer_end > self.end_offset:
            raise InvalidDatabaseError("truncated MMDB pointer")
        if pointer_size == 4:
            pointer = int.from_bytes(self.data[offset:pointer_end], "big")
        else:
            pointer = ((control & 0x7) << (pointer_size * 8)) | int.from_bytes(
                self.data[offset:pointer_end], "big"
            )
        pointer += POINTER_OFFSETS[pointer_size]
        value, _ = self.decode(self.pointer_base + pointer, depth + 1)
        return value, pointer_end

    def _decode_size(self, size: int, offset: int) -> tuple[int, int]:
        if size < 29:
            return size, offset
        extra_bytes = size - 28
        end = offset + extra_bytes
        if end > self.end_offset:
            raise InvalidDatabaseError("truncated MMDB size")
        extra = int.from_bytes(self.data[offset:end], "big")
        base = (0, 29, 285, 65821)[extra_bytes]
        return base + extra, end


def _open_database_view(path: Path) -> tuple[bytes | mmap.mmap, mmap.mmap | None]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise InvalidDatabaseError("MMDB database must be a regular file")
        if info.st_size > MAX_DATABASE_BYTES:
            raise InvalidDatabaseError("MMDB database exceeds maximum allowed size")
        if info.st_size == 0:
            return b"", None
        mm = mmap.mmap(descriptor, 0, access=mmap.ACCESS_READ)
        return mm, mm
    finally:
        os.close(descriptor)


class MmdbReader:
    """Read-only, symlink-safe memory-mapped MaxMind DB lookup reader."""

    def __init__(self, path: Path) -> None:
        self._mmap: mmap.mmap | None = None
        self.data, self._mmap = _open_database_view(path)
        try:
            self._init_from_data()
        except BaseException:
            self.close()
            raise

    def _init_from_data(self) -> None:
        search_start = max(0, len(self.data) - METADATA_SEARCH_WINDOW)
        marker_offset = self.data.rfind(METADATA_MARKER, search_start)
        if marker_offset < 0:
            raise InvalidDatabaseError("MMDB metadata marker is missing")
        metadata_offset = marker_offset + len(METADATA_MARKER)
        metadata, _ = Decoder(self.data, metadata_offset).decode(metadata_offset)
        if not isinstance(metadata, dict):
            raise InvalidDatabaseError("MMDB metadata is not a map")
        self.metadata = metadata
        self.node_count = self._metadata_integer("node_count")
        self.record_size = self._metadata_integer("record_size")
        self.ip_version = self._metadata_integer("ip_version")
        if (
            self.node_count <= 0
            or self.record_size not in (24, 28, 32)
            or self.ip_version not in (4, 6)
        ):
            raise InvalidDatabaseError("unsupported MMDB search-tree metadata")
        self.node_byte_size = self.record_size // 4
        self.search_tree_size = self.node_count * self.node_byte_size
        self.data_section_start = self.search_tree_size + 16
        if self.data_section_start > marker_offset:
            raise InvalidDatabaseError("MMDB search tree overlaps metadata")
        separator = self.data[self.search_tree_size : self.data_section_start]
        if separator != b"\x00" * 16:
            raise InvalidDatabaseError("MMDB search-tree separator is invalid")
        self.decoder = Decoder(
            self.data, self.data_section_start, end_offset=marker_offset
        )
        self._ipv4_start_node: int | None = None

    def close(self) -> None:
        if self._mmap is not None:
            self._mmap.close()
            self._mmap = None

    def __enter__(self) -> MmdbReader:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()

    def _metadata_integer(self, key: str) -> int:
        value = self.metadata.get(key)
        if type(value) is not int:
            raise InvalidDatabaseError(f"MMDB metadata {key!r} is missing")
        return value

    def _resolve_ipv4_start_node(self) -> int:
        if self._ipv4_start_node is None:
            node = 0
            for _ in range(96):
                if node >= self.node_count:
                    break
                node = self._read_node(node, 0)
            self._ipv4_start_node = node
        return self._ipv4_start_node

    def lookup(self, address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> Any:
        if address.version == 6 and self.ip_version == 4:
            raise ValueError("IPv6 address cannot be queried in an IPv4 database")

        node = (
            self._resolve_ipv4_start_node()
            if address.version == 4 and self.ip_version == 6
            else 0
        )

        for byte in address.packed:
            for bit_index in range(7, -1, -1):
                if node >= self.node_count:
                    break
                node = self._read_node(node, (byte >> bit_index) & 1)
            if node >= self.node_count:
                break

        if node == self.node_count:
            return None
        if node < self.node_count:
            raise InvalidDatabaseError("MMDB search ended inside the tree")
        record_offset = node - self.node_count + self.search_tree_size
        record, _ = self.decoder.decode(record_offset)
        return record

    def _read_node(self, node: int, branch: int) -> int:
        offset = node * self.node_byte_size
        raw = self.data[offset : offset + self.node_byte_size]
        if len(raw) != self.node_byte_size:
            raise InvalidDatabaseError("truncated MMDB search tree")
        if self.record_size == 24:
            start = branch * 3
            return int.from_bytes(raw[start : start + 3], "big")
        if self.record_size == 28:
            # The shared middle byte holds the most significant nibble of each
            # record: its high nibble extends the left one, its low nibble the
            # right one.
            if branch == 0:
                return ((raw[3] >> 4) << 24) | int.from_bytes(raw[:3], "big")
            return ((raw[3] & 0x0F) << 24) | int.from_bytes(raw[4:], "big")
        start = branch * 4
        return int.from_bytes(raw[start : start + 4], "big")


def english_name(value: Any) -> str:
    """Extract and sanitize the English display name from an MMDB name map."""
    if not isinstance(value, dict):
        return ""
    names = value.get("names")
    if not isinstance(names, dict):
        return ""
    name = names.get("en")
    # Downloaded text reaches the terminal; control characters do not.
    return printable(name) if isinstance(name, str) else ""


def subdivision_name(record: dict[str, Any]) -> str:
    """Extract the primary subdivision (state/province) English name."""
    subdivisions = record.get("subdivisions")
    if isinstance(subdivisions, list) and subdivisions:
        return english_name(subdivisions[0])
    if isinstance(subdivisions, dict):
        return english_name(subdivisions)
    return ""


def format_location(record: dict[str, Any]) -> str:
    """Format an MMDB city record into a sanitized human-readable label."""
    candidates = [
        english_name(record.get("city")),
        subdivision_name(record),
        english_name(record.get("country")),
    ]
    names = []
    for candidate in candidates:
        if candidate and candidate not in names:
            names.append(candidate)

    location = record.get("location")
    coordinates = ""
    if isinstance(location, dict):
        latitude = location.get("latitude")
        longitude = location.get("longitude")
        if (
            isinstance(latitude, (int, float))
            and not isinstance(latitude, bool)
            and isinstance(longitude, (int, float))
            and not isinstance(longitude, bool)
            and math.isfinite(latitude)
            and math.isfinite(longitude)
            and -90.0 <= latitude <= 90.0
            and -180.0 <= longitude <= 180.0
        ):
            coordinates = f"{latitude:.2f}, {longitude:.2f}"

    if names and coordinates:
        return f"{', '.join(names)} [{coordinates}]"
    if names:
        return ", ".join(names)
    if coordinates:
        return f"coordinates [{coordinates}]"
    raise ValueError("the database record contains no displayable location")


def validate_city_database(reader: MmdbReader) -> None:
    """Raises unless the database identifies itself as city-level."""
    database_type = reader.metadata.get("database_type")
    if not isinstance(database_type, str) or "City" not in database_type:
        raise InvalidDatabaseError(f"expected a city database, found {database_type!r}")


def describe_address_structured(
    reader: MmdbReader, address_text: str
) -> dict[str, str]:
    """Returns structured location fields alongside the display label."""
    record = reader.lookup(ipaddress.ip_address(address_text))
    if record is None:
        raise ValueError(f"no GeoIP record found for {address_text}")
    if not isinstance(record, dict):
        raise InvalidDatabaseError("the located database record is not a map")
    return {
        "city": english_name(record.get("city")),
        "subdivision": subdivision_name(record),
        "country": english_name(record.get("country")),
        "label": format_location(record),
    }


def describe_address(reader: MmdbReader, address_text: str) -> str:
    """Formats the located address, distinguishing a miss from a corrupt record."""
    return describe_address_structured(reader, address_text)["label"]


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments for MMDB validation or single-IP lookup."""
    parser = argparse.ArgumentParser(
        description="Look up an IP in a local MMDB GeoIP database"
    )
    parser.add_argument("database", type=Path)
    parser.add_argument("ip", nargs="?")
    parser.add_argument("--validate", action="store_true")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument(
        "--label-and-json", action="store_true", dest="label_and_json"
    )
    args = parser.parse_args()
    if not args.validate and args.ip is None:
        parser.error("ip is required unless --validate is used")
    return args


def main() -> int:
    """CLI entry point for offline GeoIP lookups and database validation."""
    import json

    args = parse_args()
    try:
        with MmdbReader(args.database) as reader:
            if args.validate:
                validate_city_database(reader)
                return 0
            if args.label_and_json:
                info = describe_address_structured(reader, args.ip)
                print(info["label"])
                print(json.dumps(info))
            elif args.as_json:
                print(json.dumps(describe_address_structured(reader, args.ip)))
            else:
                print(describe_address(reader, args.ip))
    except (OSError, ValueError) as exc:
        print(f"geoip-lookup: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
