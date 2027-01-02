"""Synthetic MOV and MP4 evidence. Sparse media is read only for the full source hash."""

import base64
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import server
from mcp_tools import boundary, movies, native, records

FIXTURE = Path(__file__).parent / "fixtures" / "video.mp4"
FIELDS = ["width", "height", "duration", "capture_date", "title", "description", "camera_model", "location"]
STAMP = "2026:02:02 04:12:15-06:00"


def box(tag, payload=b""):
    return (len(payload) + 8).to_bytes(4, "big") + tag + payload


def template(path, *, conflict=False):
    raw = FIXTURE.read_bytes()
    if path.suffix == ".mov":
        raw = raw[:8] + b"qt  " + raw[12:]
    path.write_bytes(raw)
    tags = ["-Keys:Title=One", "-Keys:CreationDate=" + STAMP, "-Rotation=90", "-Keys:Model=Camera"]
    if conflict:
        tags.append("-ItemList:Title=Two")
    native.exiftool(["-overwrite_original", *tags, str(path)])
    raw = path.read_bytes()
    start = raw.index(b"moov") - 4
    stop = start + int.from_bytes(raw[start:start+4], "big")
    mdat = raw.index(b"mdat") - 4
    return raw[:int.from_bytes(raw[:4], "big")], raw[start:stop], raw[mdat+8:]


def sparse(path, parts, size, first, extra=b""):
    brand, moov, samples = parts
    length = size - len(brand + moov + extra)
    start = len(brand) + (len(moov) if first else 0)
    entry = moov.index(b"stco") + 12
    moov = moov[:entry] + (start + 8).to_bytes(4, "big") + moov[entry+4:]
    with path.open("wb") as stream:
        stream.write(brand)
        if first:
            stream.write(moov)
        stream.write(length.to_bytes(4, "big") + b"mdat" + samples)
        stream.seek(start + length)
        if not first:
            stream.write(moov)
        stream.write(extra)
        stream.truncate(size)


class Movies(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            cls.parts = {ext: template(Path(tmp) / ("seed" + ext)) for ext in (".mp4", ".mov")}

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, METADATA_INPUT_ROOT=str(self.root),
                                     METADATA_OUTPUT_ROOT=str(self.root)))
        self.path = self.root / "sample.mp4"

    def apply(self, path, record):
        preview = server.preserve_metadata(path.name, record)
        self.assertEqual(preview["status"], "preview", preview)
        result = server.preserve_metadata(path.name, record, False, preview["preview_token"])
        self.assertTrue(result.get("verified"), result)
        return result

    def test_thresholds_header_order_and_independent_record(self):
        for ext, parts in self.parts.items():
            path = self.path.with_suffix(ext)
            sparse(path, parts, 4096, True)
            small = server.read_metadata(path.name, FIELDS)
            self.assertEqual(small["status"], "ok", small)
            self.assertEqual(small["source_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(small["movie"]["rotation_degrees"], 90)
            self.assertEqual(small["movie"]["issues"], [])
            self.assertEqual(small["movie"]["timed_metadata"], "not_detected")
            self.assertEqual(small["movie"]["in_band"], "not_scanned")
            self.assertEqual(small["fields"]["capture_date"]["observations"][0]["value"], STAMP)
            self.assertEqual(small["fields"]["description"]["status"], "missing")
            self.assertEqual(small["fields"]["camera_model"]["observations"][0]["value"], "Camera")
            for edge in (64 << 20, 1 << 30):
                for size in (edge - 1, edge + 1):
                    for first in (True, False):
                        with self.subTest(ext=ext, size=size, first=first):
                            sparse(path, parts, size, first)
                            fields = server.read_metadata(path.name, FIELDS)
                            self.assertEqual(fields["status"], "ok", fields)
                            self.assertEqual(fields["fields"], small["fields"])
                            self.assertEqual(fields["movie"], small["movie"])
                            self.assertEqual(fields["source_bytes"], size)
                            self.assertNotEqual(fields["source_sha256"], small["source_sha256"])
                            # Check a real publication and readback above each old threshold.
                            if size == edge + 1 and not first:
                                name = f"{edge}{ext}.metadata.json"
                                saved = self.apply(path, name)
                                verified = server.verify_metadata_record(path.name, name)
                                self.assertTrue(verified.get("verified"), verified)
                                for key in ("source_sha256", "source_bytes"):
                                    self.assertEqual(fields[key], saved[key])
                                    self.assertEqual(fields[key], verified[key])
                                self.assertEqual(saved["record_sha256"], verified["record_sha256"])
                                self.assertEqual(verified["raw_bytes"], fields["movie"]["header_bytes"])
                                self.assertLess(verified["record_bytes"], 4096)

    def test_bounded_headers_and_backend(self):
        class Trace(io.BytesIO):
            def read(self, size=-1):
                sizes.append((self.tell(), size))
                return super().read(size)
        sizes = []
        sparse(self.path, self.parts[".mp4"], 1 << 20, False)
        data = self.path.read_bytes()
        stream = Trace(data)
        blocks, info = movies.headers(stream, len(data), movies.request_deadline())
        self.assertEqual(sum(n for _, n in sizes), info["header_bytes"] + 8)
        self.assertTrue(all(n >= 0 for _, n in sizes))
        self.assertEqual([b[0] for b in blocks], [b"ftyp".hex(), b"moov".hex()])
        sizes.clear()
        with patch.object(movies, "CHUNK", 16384):
            self.assertEqual(movies.hash_source(stream, len(data), movies.request_deadline()),
                             hashlib.sha256(data).hexdigest())
        self.assertEqual(sum(n for _, n in sizes), len(data))
        self.assertEqual(max(n for _, n in sizes), 16384)
        query = native.query

        def bounded(path, *args, **kwargs):
            self.assertNotEqual(path, self.path)
            self.assertEqual(path.stat().st_size, info["header_bytes"] + 8)
            return query(path, *args, **kwargs)

        with patch.object(native, "query", bounded):
            result = server.read_metadata(self.path.name, FIELDS)
            self.assertEqual(result["source_sha256"], hashlib.sha256(data).hexdigest())

    def test_conflicts_timed_and_unknown_boxes(self):
        parts = template(self.path, conflict=True)
        sparse(self.path, parts, 4096, True)
        fields = server.read_metadata(self.path.name, ["title"])
        self.assertEqual(fields["fields"]["title"]["status"], "conflicting")
        brand, moov, payload = self.parts[".mp4"]
        start = moov.index(b"trak") - 4
        track = moov[start:start+int.from_bytes(moov[start:start+4], "big")]
        meta = track.replace(b"vide", b"meta")
        for header, extra, reason in (
            (box(b"moov", moov[8:] + meta), b"", "timed_metadata"),
            (moov, box(b"zzzz", b"private"), "unknown_box"),
            (box(b"moov", moov[8:] + box(b"zzzz")), b"", "unknown_box"),
        ):
            sparse(self.path, (brand, header, payload), 4096, False, extra)
            result = server.read_metadata(self.path.name, ["width"])
            self.assertEqual(result["status"], "ok", result)
            self.assertIn(reason, result["movie"]["issues"])
            self.assertEqual(result["fields"]["width"]["status"], "incomplete")
            saved = server.preserve_metadata(self.path.name, "sample.metadata.json")
            self.assertIn(reason, saved["movie"]["issues"])
            if reason == "timed_metadata":
                self.assertEqual(result["movie"]["timed_metadata"], "detected")
            self.assertNotIn("private", json.dumps(result))

    def test_windows_exiftool_locale_is_child_only_and_warnings_still_hold(self):
        env = dict(LANG="C.UTF-8", LC_ALL="C.UTF-8", LC_CTYPE="C.UTF-8", EXIFTOOL="reader.exe")
        with patch.dict(os.environ, env, clear=True), patch.object(os, "name", "nt"):
            self.assertEqual(boundary._native_environment("reader.exe"),
                             dict(LANG="C", LC_ALL="C", LC_CTYPE="C", EXIFTOOL="reader.exe"))
            self.assertIsNone(boundary._native_environment("pandoc.exe"))
            self.assertEqual(dict(os.environ), env)
            os.environ.update(LANG="en_US", LC_ALL="C", LC_CTYPE="C")
            self.assertIsNone(boundary._native_environment("reader.exe"))
        sparse(self.path, self.parts[".mp4"], 4096, True)
        with patch.object(native, "query", return_value={"Composite:Rotation": 90, "Warning": True}):
            result = server.read_metadata(self.path.name, ["title"])
        self.assertEqual(result["movie"]["issues"], ["native_warning"])
        self.assertEqual(result["fields"]["title"]["status"], "incomplete")

    def test_path_and_handle_clocks_are_checked_separately(self):
        sparse(self.path, self.parts[".mp4"], 4096, False)
        info = self.path.stat()
        values = {k: getattr(info, k) for k in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")}
        values["st_ctime_ns"] += 100
        handle = SimpleNamespace(**values)
        with patch.object(os, "fstat", return_value=handle):
            _, result, _, _ = movies.snapshot(self.path.name, movies.request_deadline())
        self.assertEqual(result["source_sha256"], hashlib.sha256(self.path.read_bytes()).hexdigest())
        for name in values:
            changed = SimpleNamespace(**{**values, name: values[name] + 1})
            checks = [(handle, changed)]
            if name != "st_ctime_ns":
                checks.append((changed, changed))
            for stamps in checks:
                with self.subTest(name=name), patch.object(os, "fstat", side_effect=stamps):
                    with self.assertRaises(movies.MovieError) as failure:
                        movies.snapshot(self.path.name, movies.request_deadline())
                    self.assertEqual(failure.exception.reason, "source_changed")

    def test_extended_sizes_and_change_during_hash(self):
        brand, moov, media = self.parts[".mp4"]
        self.path.write_bytes(brand + b"\0\0\0\x01mdat" + (16 + len(media)).to_bytes(8, "big") + media + moov)
        original = self.path.read_bytes()
        read = server.read_metadata(self.path.name, ["duration"])
        self.assertEqual(read["source_sha256"], hashlib.sha256(original).hexdigest())
        hash_source = movies.hash_source

        def change(stream, length, deadline):
            digest = hash_source(stream, length, deadline)
            with self.path.open("r+b") as update:
                update.seek(len(brand) + 16)
                update.write(b"X")
            info = self.path.stat()
            os.utime(self.path, ns=(info.st_atime_ns, info.st_mtime_ns + 2000000000))
            return digest

        with patch.object(movies, "hash_source", change):
            result = server.read_metadata(self.path.name)
        self.assertEqual((result["code"], result["reason"]), ("conflict", "source_changed"))

    def test_exact_refusals(self):
        for data, reason in (
            (b"short", "truncated_box"), (b"\0\0\0\x01moov\0", "truncated_box"),
            (b"\0\0\0\x10moov", "truncated_box"), (b"\0\0\0\x02moov", "invalid_box_size"),
            (box(b"moof"), "fragmented_movie"), (box(b"mdat", b"x"), "movie_layout"),
            (box(b"free") * (movies.MAX_BOXES + 1), "box_limit"),
            (box(b"moov", bytes(movies.MAX_HEADER)), "header_limit"),
        ):
            self.path.write_bytes(data)
            for result in (server.read_metadata(self.path.name),
                           server.preserve_metadata(self.path.name, "sample.metadata.json")):
                self.assertEqual(result["reason"], reason, result)
                self.assertEqual(result["code"], "limit_exceeded" if reason.endswith("_limit")
                                 else "unsupported_format")
        with patch.object(movies, "request_deadline", return_value=0):
            self.assertEqual(server.read_metadata(self.path.name)["reason"], "deadline")

    def test_capabilities_and_local_only(self):
        limits = server.capabilities()["movie_metadata"]
        self.assertEqual(limits["formats"], ["MOV", "MP4"])
        self.assertEqual(limits["field_source_bytes"], 8 << 30)
        self.assertEqual(limits["record_source_bytes"], 4 << 30)
        self.assertIs(limits["hydration"], False)
        for ext in (".3gp", ".jpg", ".avi"):
            with self.path.with_suffix(ext).open("wb") as stream:
                stream.truncate((64 << 20) + 1)
            self.assertEqual(server.read_metadata(self.path.with_suffix(ext).name)["code"], "limit_exceeded")
        for key in ("record", "field"):
            with self.path.open("wb") as stream:
                stream.truncate(limits[key + "_source_bytes"] + 1)
            result = (server.preserve_metadata(self.path.name, "sample.metadata.json") if key == "record"
                      else server.read_metadata(self.path.name))
            self.assertEqual(result["reason"], key + "_source_limit")
        self.assertEqual(server.read_metadata("../sample.mp4")["code"], "invalid_argument")
        self.assertEqual(server.read_metadata("sample.mp4", root_id="absent")["code"], "unknown_root")
        for result in (server.read_metadata("sample.mp4", allow_hydration=True),
                       server.preserve_metadata("sample.mp4", "x.metadata.json", allow_hydration=True),
                       server.verify_metadata_record("sample.mp4", "x.metadata.json", allow_hydration=True)):
            self.assertEqual(result["reason"], "hydration_disabled")

    def test_v1_record_and_same_size_media_change(self):
        parts = self.parts[".mp4"]
        sparse(self.path, parts, 4096, True)
        record = "sample.metadata.json"
        saved = self.apply(self.path, record)
        data = self.path.read_bytes()
        brand, moov, _ = parts
        # Independently rebuild the v1 receipt, including the offset-corrected movie header.
        blocks = [[tag.hex(), pos, base64.b64encode(data[pos:pos+size]).decode()]
                  for tag, pos, size in ((b"ftyp", 0, len(brand)), (b"moov", len(brand), len(moov)))]
        expected = dict(schema="metadata-blocks-v1", blocks=blocks, format="MP4", block_count=2,
                        raw_bytes=len(brand + moov), coverage=records.COVERAGE["MP4"], excluded=records.EXCLUDED,
                        source_sha256=hashlib.sha256(data).hexdigest(), source_bytes=len(data))
        raw = json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual((self.root / record).read_bytes(), raw)
        other = "other.metadata.json"
        preview = server.preserve_metadata(self.path.name, other)
        self.path.write_bytes(data[:-1] + b"X")
        changed = server.read_metadata(self.path.name, FIELDS)
        self.assertNotEqual(changed["source_sha256"], saved["source_sha256"])
        self.assertEqual(server.verify_metadata_record(self.path.name, record)["code"], "readback_mismatch")
        result = server.preserve_metadata(self.path.name, other, False, preview["preview_token"])
        self.assertEqual(result["code"], "conflict")
        self.assertFalse((self.root / other).exists())
        self.path.write_bytes(data)
        (self.root / record).write_bytes(raw + b"X")
        self.assertEqual(server.verify_metadata_record(self.path.name, record)["code"], "readback_mismatch")
