"""Synthetic native evidence and request boundaries."""
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server
from mcp_tools import photos, native


class PhotoTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, METADATA_INPUT_ROOT=temp.name, METADATA_OUTPUT_ROOT=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.a = self.root / "renamed.tif"
        self.b = self.root / "copy.tif"
        shutil.copyfile(Path(__file__).parent / "fixtures/image.tif", self.a)
        shutil.copyfile(self.a, self.b)
        self.records = [server.BurstInput(source_id=str(i), path=p.name)
                        for i, p in enumerate((self.a, self.b))]

    def test_native(self):
        native.exiftool(["-overwrite_original", "-XMP-GCamera:BurstID=sample",
                         "-XMP-GCreations:CameraBurstID=sample", "-XMP-GCamera:BurstPrimary=1",
                         "-IPTC:Caption-Abstract=private caption", "-IPTC:DateCreated=2025:02:02",
                         "-EXIF:SubSecTimeOriginal=004", str(self.a)])
        before = self.a.read_bytes()
        first = server.read_burst_manifest(self.records, limit=1)
        row = first["results"][0]
        self.assertEqual(first["next_offset"], 1)
        self.assertEqual(len(row["group_fields"]), 2, row)
        self.assertIsNotNone(row["group_id"])
        self.assertEqual(row["primary"], {"XMP-GCamera:BurstPrimary": True})
        self.assertNotIn("sample", str(row))
        self.assertEqual(row["sha256"], hashlib.sha256(before).hexdigest())
        pairs = [server.PhotoPair(left=x, right=y) for x, y in (self.records, self.records[::-1])]
        page = server.compare_photo_metadata(pairs, limit=1)
        diff = page["results"][0]
        self.assertEqual(diff["left"]["capture"]["ExifIFD:SubSecTimeOriginal"], "004")
        self.assertTrue({"authored_difference", "generated_difference"} <= set(diff["reasons"]), diff)
        self.assertNotIn("private caption", str(diff))
        self.assertEqual(server.compare_photo_metadata(pairs, offset=1)["results"],
                         server.compare_photo_metadata(pairs)["results"][1:])
        self.assertEqual(before, self.a.read_bytes())

    def test_apple_selection_and_conflicts(self):
        raw = {"File:FileType": "TIFF", "Apple:BurstUUID": "private"}
        with patch.object(photos, "exiftool", side_effect=lambda args: (json.dumps([raw]), "")):
            def frame():
                return server.read_burst_manifest(self.records)["results"][0]
            row = frame()
            self.assertFalse(row["selection_origins"])
            self.assertNotIn("private", str(row))
            self.records[0].selection = server.Selection(sha256=row["sha256"], origin="library",
                                                       picked=False, sequence=3, favorite=True)
            self.assertEqual(frame()["picks"], {"library": False})
            self.assertEqual(frame()["sequence"], {"library": 3})
            raw.update({"XMP-GCamera:BurstID": "other", "XMP-GCamera:BurstPrimary": "1",
                        "XMP-GCamera:Copy1:BurstPrimary": "0"})
            self.a.write_bytes(b"changed")
            self.assertEqual(set(frame()["reasons"]), {"conflicting_group", "conflicting_primary",
                                                       "stale_selection"})
            self.assertIsNone(frame()["group_id"])

    def test_precision_and_private_differences(self):
        left = {"File:FileType": "TIFF", "GPS:GPSHPositioningError": "0.123454321",
                "ExifIFD:DateTimeOriginal": "2026:01:01 01:01:01", "IPTC:DateCreated": "2025:01:01"}
        right = {**left, "GPS:GPSHPositioningError": "0.123454322",
                 "ExifIFD:DateTimeOriginal": "2024:01:01 01:01:01"}
        del right["IPTC:DateCreated"]
        pair = server.PhotoPair(left=self.records[0], right=self.records[1])
        with patch.object(photos, "exiftool", side_effect=[(json.dumps([x]), "") for x in (left, right)]):
            result = server.compare_photo_metadata([pair])["results"][0]
        self.assertEqual(result["reasons"], ["capture_difference", "generated_difference", "rounding_difference"])
        self.assertNotIn("0.123", str(result))
        self.assertFalse(result["removal_authorized"])
        self.records[0].path = "../denied"
        self.assertEqual(server.read_burst_manifest(self.records)["results"][0]["status"], "error")
