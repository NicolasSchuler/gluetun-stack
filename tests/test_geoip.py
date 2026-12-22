"""The stdlib MMDB reader and the bounded DB-IP download."""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from support import (
    GEOIP,
    MMDB_METADATA_MARKER,
    REPO,
    GeoIpFixture,
    ScriptTestCase,
    build_mmdb,
    copy_project_files,
    mmdb_control,
    mmdb_encode,
    read_json_lines,
    write_executable,
)

# support puts lib/ on sys.path, so the package imports must follow it.
# isort: split
from gluetun_stack import geoip as GEOIP_FILES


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

    def test_mmdb_spec_and_bounds_hardening(self) -> None:
        # 28-bit IPv6 database resolves IPv4-mapped address properly.
        node_count = 1
        left = node_count + 16
        right = node_count
        # 28-bit node: left high nibble in byte 3 high nibble, right in low nibble.
        node = (
            (left & 0xFFFFFF).to_bytes(3, "big")
            + bytes([((left >> 24) << 4) | (right >> 24)])
            + (right & 0xFFFFFF).to_bytes(3, "big")
        )
        meta = {
            "binary_format_major_version": 2,
            "binary_format_minor_version": 0,
            "build_epoch": 1700000000,
            "database_type": "DB-IP-City-Lite",
            "ip_version": 6,
            "node_count": node_count,
            "record_size": 28,
        }
        v6_db = (
            node
            + b"\x00" * 16
            + mmdb_encode(self.CITY_RECORD)
            + MMDB_METADATA_MARKER
            + mmdb_encode(meta)
        )
        res = self.run_lookup(self.write_database(v6_db), "198.51.100.7")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Testville", res.stdout)

        # node_count <= 0 and bool metadata rejected.
        for bad_meta in (
            {**meta, "node_count": 0},
            {**meta, "node_count": True},
        ):
            bad_db = (
                b"\x00" * 16
                + mmdb_encode(self.CITY_RECORD)
                + MMDB_METADATA_MARKER
                + mmdb_encode(bad_meta)
            )
            with self.assertRaises(GEOIP.InvalidDatabaseError):
                GEOIP.MmdbReader(self.write_database(bad_db))

        # Extended type 0, oversized uint, non-UTF-8 string rejected.
        for raw in (b"\x00\x00", b"\xc5" + b"\x01" * 5, b"\x42\xff\xfe"):
            with self.assertRaises(GEOIP.InvalidDatabaseError):
                GEOIP.Decoder(raw, 0).decode(0)

        # Bad 16-byte separator rejected.
        bad_sep = (
            node
            + b"\x01" * 16
            + mmdb_encode(self.CITY_RECORD)
            + MMDB_METADATA_MARKER
            + mmdb_encode(meta)
        )
        with self.assertRaises(GEOIP.InvalidDatabaseError):
            GEOIP.MmdbReader(self.write_database(bad_sep))

        # Out-of-range / NaN / bool coordinates are ignored rather than formatting.
        for lat, lon in ((91.0, 0.0), (float("nan"), 0.0), (True, 1.0)):
            loc = GEOIP.format_location(
                {
                    "country": {"names": {"en": "X"}},
                    "location": {"latitude": lat, "longitude": lon},
                }
            )
            self.assertEqual(loc, "X")

        # FIFO database rejected.
        fifo = self.temporary_directory() / "fifo.mmdb"
        os.mkfifo(fifo)
        res_fifo = self.run_lookup(fifo, "--validate")
        self.assertEqual(res_fifo.returncode, 1)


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

    def test_update_geoip_fresh_fallback_stale_and_validation(self) -> None:
        root = self.temporary_directory()
        project = root / "project"
        fake_bin = root / "bin"
        project.mkdir()
        fake_bin.mkdir()
        copy_project_files(project, "update-geoip.sh")
        valid_db = build_mmdb(
            {
                "city": {"names": {"en": "Zurich"}},
                "country": {"names": {"en": "Switzerland"}},
            }
        )
        valid_gz = root / "valid.mmdb.gz"
        with gzip.open(valid_gz, "wb") as handle:
            handle.write(valid_db)
        curl_log = root / "curl.jsonl"
        write_executable(
            fake_bin / "curl",
            r"""
            #!/usr/bin/env python3
            import json, os, shutil, sys
            from pathlib import Path
            args = sys.argv[1:]
            with open(os.environ["CURL_LOG"], "a") as handle:
                handle.write(json.dumps(args) + "\n")
            count_file = Path(os.environ["CURL_COUNT"])
            n = int(count_file.read_text()) if count_file.exists() else 0
            count_file.write_text(str(n + 1))
            if os.environ.get("FAIL_FIRST_ONLY") and n == 0:
                raise SystemExit(22)
            if os.environ.get("FAIL_ALL"):
                raise SystemExit(22)
            shutil.copyfile(os.environ["FAKE_ARCHIVE"], args[args.index("-o") + 1])
            """,
        )
        base_env = {
            **os.environ,
            "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
            "CURL_LOG": str(curl_log),
            "CURL_COUNT": str(root / "curl.count"),
            "FAKE_ARCHIVE": str(valid_gz),
            "GEOIP_DB_PATH": "geoip/test.mmdb",
        }
        # Leading zero age rejected.
        bad_age = subprocess.run(
            [str(project / "update-geoip.sh")],
            cwd=project,
            env={**base_env, "GEOIP_DB_MAX_AGE_DAYS": "07"},
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(bad_age.returncode, 1)

        # Fallback to second release succeeds and installs DB.
        fb = subprocess.run(
            [str(project / "update-geoip.sh")],
            cwd=project,
            env={**base_env, "FAIL_FIRST_ONLY": "1"},
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(fb.returncode, 0, fb.stderr)
        self.assertTrue((project / "geoip/test.mmdb").is_file())

        # Fresh DB skips curl completely.
        curl_log.unlink()
        fresh = subprocess.run(
            [str(project / "update-geoip.sh")],
            cwd=project,
            env=base_env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(fresh.returncode, 0, fresh.stderr)
        self.assertEqual(read_json_lines(curl_log), [])

        # Stale DB with failed download warns and keeps stale copy (exit 0).
        stale = subprocess.run(
            [str(project / "update-geoip.sh")],
            cwd=project,
            env={**base_env, "GEOIP_DB_MAX_AGE_DAYS": "0", "FAIL_ALL": "1"},
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(stale.returncode, 0, stale.stderr)
        self.assertIn("using the existing stale database", stale.stderr)

        # L5: Symlink or directory destination is rejected without traversing.
        victim = root / "victim.txt"
        victim.write_text("keep")
        sym_db = project / "geoip/symlink.mmdb"
        sym_db.symlink_to(victim)
        sym_res = subprocess.run(
            [str(project / "update-geoip.sh")],
            cwd=project,
            env={**base_env, "GEOIP_DB_PATH": "geoip/symlink.mmdb"},
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(sym_res.returncode, 1)
        self.assertIn("must be a regular file", sym_res.stderr)
        self.assertEqual(victim.read_text(), "keep")

        dir_db = project / "geoip/dir.mmdb"
        dir_db.mkdir()
        dir_res = subprocess.run(
            [str(project / "update-geoip.sh")],
            cwd=project,
            env={**base_env, "GEOIP_DB_PATH": "geoip/dir.mmdb"},
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(dir_res.returncode, 1)
        self.assertIn("must be a regular file", dir_res.stderr)
        self.assertTrue(dir_db.is_dir())

        # L2: geoip-install refuses to replace a directory or symlink directly.
        src_file = root / "fresh.mmdb"
        src_file.write_bytes(valid_db)
        with self.assertRaisesRegex(ValueError, "must be a regular file"):
            GEOIP_FILES.geoip_install(src_file, dir_db)
        self.assertFalse((dir_db / dir_db.name).exists())
        with self.assertRaisesRegex(ValueError, "must be a regular file"):
            GEOIP_FILES.geoip_install(src_file, sym_db)
        self.assertEqual(victim.read_text(), "keep")

        help_res = subprocess.run(
            ["/bin/sh", str(project / "update-geoip.sh"), "--help"],
            cwd=project,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(help_res.returncode, 0, help_res.stderr)
        self.assertIn("Usage: update-geoip.sh", help_res.stdout)

        bad_res = subprocess.run(
            ["/bin/sh", str(project / "update-geoip.sh"), "--bogus"],
            cwd=project,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(bad_res.returncode, 1, bad_res.stderr)
        self.assertIn("FAIL: unknown argument: --bogus", bad_res.stderr)

    def test_label_and_json_returns_both_outputs_in_single_mmap_lookup(self) -> None:
        valid_db = build_mmdb(
            {
                "city": {"names": {"en": "Zurich"}},
                "country": {"names": {"en": "Switzerland"}},
            }
        )
        db_path = self.temporary_directory() / "city.mmdb"
        db_path.write_bytes(valid_db)
        res = subprocess.run(
            [
                sys.executable,
                str(REPO / "lib/geoip-lookup.py"),
                "--label-and-json",
                str(db_path),
                "198.51.100.7",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = res.stdout.splitlines()
        self.assertEqual(len(lines), 2, res.stdout)
        self.assertEqual(lines[0], "Zurich, Switzerland")
        payload = json.loads(lines[1])
        self.assertEqual(payload["label"], "Zurich, Switzerland")
        self.assertEqual(payload["city"], "Zurich")
        self.assertEqual(payload["country"], "Switzerland")


if __name__ == "__main__":
    unittest.main()
