"""The stdlib MMDB reader and the bounded DB-IP download."""

from __future__ import annotations

import gzip
import os
import subprocess
import unittest
from unittest.mock import patch

from support import (
    GEOIP,
    MMDB_METADATA_MARKER,
    GeoIpFixture,
    ScriptTestCase,
    build_mmdb,
    copy_project_files,
    mmdb_control,
    mmdb_encode,
    read_json_lines,
    write_executable,
)


class GeoIpReaderTests(GeoIpFixture):
    def test_repeated_pointers_cannot_expand_past_the_decoding_budget(self):
        data = bytearray(mmdb_encode("x"))
        previous = 0
        for _ in range(16):
            offset = len(data)
            pointer = bytes([0x20 | (previous >> 8), previous & 255])
            data.extend(mmdb_control(11, 2) + pointer + pointer)
            previous = offset
        record_offset = len(data)
        data.extend(mmdb_control(7, 1) + mmdb_encode("unused")
                    + bytes([0x20 | (previous >> 8), previous & 255]))
        metadata = {"node_count": 1, "record_size": 24, "ip_version": 4,
                    "database_type": "DB-IP-City-Lite"}
        blob = ((17 + record_offset).to_bytes(3, "big") * 2 + b"\0" * 16
                + data + MMDB_METADATA_MARKER + mmdb_encode(metadata))
        self.assertLess(len(blob), 300)
        result = self.run_lookup(self.write_database(blob), "198.51.100.7")
        self.assertEqual(result.returncode, 1)
        self.assertIn("decoding budget exceeded", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_metadata_and_scalar_decoding_are_also_bounded(self):
        with (
            patch.object(GEOIP, "MAX_DECODE_VALUES", 5),
            self.assertRaisesRegex(GEOIP.InvalidDatabaseError, "decoding budget"),
        ):
            GEOIP.MmdbReader(self.write_database(build_mmdb(self.CITY_RECORD)))
        with (
            patch.object(GEOIP, "MAX_DECODE_BYTES", 10),
            self.assertRaisesRegex(GEOIP.InvalidDatabaseError, "byte budget"),
        ):
            GEOIP.Decoder(mmdb_encode(["123456", "123456"]), 0).decode(0)

    def test_decoding_deadline_reports_a_database_error(self):
        with (
            patch.object(GEOIP.time, "monotonic", side_effect=[0, 2]),
            self.assertRaisesRegex(GEOIP.InvalidDatabaseError, "decoding budget"),
        ):
            GEOIP.Decoder(mmdb_encode("x"), 0).decode(0)

    def test_reader_formats_the_located_record(self) -> None:
        database = self.write_database(build_mmdb(self.CITY_RECORD))
        result = self.run_lookup(database, "198.51.100.7")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(),
            "Testville, Test Province, Testland [1.50, 2.50]",
        )

    def test_repeated_place_names_are_collapsed(self) -> None:
        record = {
            "city": {"names": {"en": "Zurich"}},
            "subdivisions": [{"names": {"en": "Zurich"}}],
            "country": {"names": {"en": "Switzerland"}},
        }
        database = self.write_database(build_mmdb(record))
        result = self.run_lookup(database, "198.51.100.7")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "Zurich, Switzerland")

    def test_validation_accepts_a_city_database(self) -> None:
        database = self.write_database(build_mmdb(self.CITY_RECORD))
        result = self.run_lookup(database, "--validate")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_validation_rejects_a_non_city_database(self) -> None:
        database = self.write_database(
            build_mmdb(self.CITY_RECORD, database_type="DB-IP-Country-Lite")
        )
        result = self.run_lookup(database, "--validate")
        self.assertEqual(result.returncode, 1)
        self.assertIn("expected a city database", result.stderr)

    def test_corrupt_database_is_rejected_without_a_traceback(self) -> None:
        # update-geoip.sh reads this exit status to decide whether to install a
        # download, so a malformed file has to fail as a message, not a crash.
        database = self.write_database(build_mmdb(self.CITY_RECORD)[:24])
        result = self.run_lookup(database, "--validate")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
        self.assertTrue(result.stderr.startswith("geoip-lookup:"), result.stderr)

    def test_missing_record_is_distinguished_from_a_corrupt_one(self) -> None:
        empty_tree = (
            (1).to_bytes(3, "big") * 2
            + b"\x00" * 16
            + mmdb_encode({"unused": True})
            + MMDB_METADATA_MARKER
            + mmdb_encode(
                {
                    "binary_format_major_version": 2,
                    "binary_format_minor_version": 0,
                    "build_epoch": 1700000000,
                    "database_type": "DB-IP-City-Lite",
                    "description": {"en": "no records"},
                    "ip_version": 4,
                    "languages": ["en"],
                    "node_count": 1,
                    "record_size": 24,
                }
            )
        )
        result = self.run_lookup(self.write_database(empty_tree), "198.51.100.7")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no GeoIP record found", result.stderr)

    def test_signed_integers_use_only_the_four_byte_sign_bit(self):
        # Independent bytes, not the suite's unsigned-integer encoder.
        for encoded, expected in (("010180", 128), ("02018000", 32768),
                                  ("0301800000", 8388608),
                                  ("0401ffffffff", -1)):
            with self.subTest(encoded=encoded):
                data = bytes.fromhex(encoded)
                self.assertEqual(GEOIP.Decoder(data, 0).decode(0),
                                 (expected, len(data)))

    def test_boolean_at_end_has_no_payload(self):
        for encoded, expected in (("0007", False), ("0107", True)):
            data = bytes.fromhex(encoded)
            self.assertEqual(GEOIP.Decoder(data, 0).decode(0),
                             (expected, len(data)))


class GeoIpUpdateTests(ScriptTestCase):
    def test_geoip_expansion_limit_prevents_installation(self) -> None:
        root = self.temporary_directory()
        project = root / "project"
        fake_bin = root / "bin"
        project.mkdir()
        fake_bin.mkdir()
        copy_project_files(project, "update-geoip.sh")
        archive = root / "oversized.mmdb.gz"
        with gzip.open(archive, "wb") as output:
            output.write(b"A" * 2048)
        curl_log = root / "curl.jsonl"
        write_executable(
            fake_bin / "curl",
            r'''
            #!/usr/bin/env python3
            import json
            import os
            import shutil
            import sys
            from pathlib import Path

            args = sys.argv[1:]
            with open(os.environ["CURL_LOG"], "a") as handle:
                handle.write(json.dumps(args) + "\n")
            destination = Path(args[args.index("-o") + 1])
            shutil.copyfile(os.environ["FAKE_ARCHIVE"], destination)
            ''',
        )
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
                "CURL_LOG": str(curl_log),
                "FAKE_ARCHIVE": str(archive),
                "GEOIP_DB_PATH": "geoip/test.mmdb",
                "GEOIP_ARCHIVE_MAX_BYTES": "4096",
                "GEOIP_DATABASE_MAX_BYTES": "1024",
            }
        )

        result = subprocess.run(
            [str(project / "update-geoip.sh")],
            cwd=project,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("expanded database exceeds 1024 bytes", result.stderr)
        self.assertFalse((project / "geoip/test.mmdb").exists())
        curl_calls = read_json_lines(curl_log)
        self.assertEqual(len(curl_calls), 2)
        for args in curl_calls:
            self.assertEqual(args[0], "--disable")
            self.assertEqual(args[args.index("--proto") + 1], "=https")
            self.assertEqual(args[args.index("--proto-redir") + 1], "=https")
            self.assertEqual(args[args.index("--max-filesize") + 1], "4096")


if __name__ == "__main__":
    unittest.main()
