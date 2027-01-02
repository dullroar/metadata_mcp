"""Verify the public tool boundary and local command limits."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server
from mcp_tools import boundary, native

TOOLS = {
    "transfer_webp_metadata",
    "inventory_webp_source", "verify_webp_metadata",
    "inventory_suffixes", "preserve_metadata", "verify_metadata_record",
    "read_burst_manifest", "compare_photo_metadata",
    "query_sqlite", "largest_files", "inspect_container", "list_roots", "search_landmarks", "read_date_manifest", "capabilities", "inspect_file", "read_document_attributes", "read_metadata", "write_metadata",
    "set_copyright", "set_author", "set_description", "copy_metadata", "set_gps",
    "strip_metadata", "version", "find_missing_metadata", "audit_metadata",
    "compare_metadata", "export_metadata_csv",
    "find_inconsistent_metadata", "audit_sensitive_metadata", "normalize_metadata_dates",
    "apply_metadata_manifest", "inventory_document_metadata",
}


class ToolContractTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.input = self.root / "input"
        self.output = self.root / "output"
        self.input.mkdir()
        self.output.mkdir()
        root_env = patch.dict(os.environ, {
            "METADATA_INPUT_ROOT": str(self.input), "METADATA_OUTPUT_ROOT": str(self.output),
        })
        root_env.start()
        self.addCleanup(root_env.stop)
        (self.input / "image.jpg").write_bytes(b"dummy")
        (self.input / "doc.md").write_bytes(b"dummy")

    async def test_mcp_01_large_stat_without_probes(self):
        with (self.input / "large.bin").open("wb") as stream:
            stream.truncate(299_212_800)
        with patch.object(server, "_git_info") as git, patch.object(server, "_content_type_info") as mime:
            result = server.inspect_file("large.bin")
        git.assert_not_called()
        mime.assert_not_called()
        self.assertEqual(result["filesystem"]["size_bytes"], 299_212_800)
        self.assertIn("modified_at", result["filesystem"]["timestamps"])
        self.assertEqual(result["content_type"]["reason"], "limit_exceeded")
        self.assertEqual(result["git"]["limit_bytes"], boundary.MAX_FILE_BYTES)
        self.assertEqual(server.read_metadata("large.bin")["code"], "limit_exceeded")

    async def test_mcp_02_named_roots(self):
        env = {"METADATA_READ_ROOTS": json.dumps({"external": str(self.output)})}
        with patch.dict(os.environ, env):
            (self.output / "item").write_bytes(b"sample")
            self.assertEqual(server.capabilities()["input_roots"], ["default", "external"])
            self.assertNotIn(str(self.output), str(server.capabilities()))
            self.assertEqual(server.inspect_file("item", root_id="external")["filesystem"]["size_bytes"], 6)
            self.assertEqual(server.inspect_file("absent", root_id="external")["filesystem"]["status"], "missing")
            self.assertEqual(server.inspect_file("item", root_id="other")["code"], "unknown_root")
            self.assertEqual(server.inspect_file("../item", root_id="external")["code"], "invalid_argument")
            with self.assertRaises(boundary.BoundaryError) as denied:
                boundary.local_path("new.png", output=True)
            self.assertEqual(denied.exception.code, "permission_denied")
            link = self.output / "outside"
            try:
                link.symlink_to(self.input / "doc.md")
            except OSError as exc:
                self.skipTest(str(exc))
            self.assertEqual(server.inspect_file("outside", root_id="external")["code"], "invalid_argument")

    async def test_mcp_14_fixed_date_manifest(self):
        items = [server.DateInput(path="image.jpg", source_id="one"),
                 server.DateInput(path="absent.jpg", source_id="two")]
        raw = {"QuickTime:CreateDate": "0000:00:00 00:00:00", "IFD0:Model": "scan",
               "GPS:GPSLatitude": "never return"}
        with patch.object(server, "query", return_value=raw):
            result = server.read_date_manifest(items)
        self.assertNotIn("never return", str(result))
        self.assertIn("0000:00:00", str(result))
        self.assertEqual([r["status"] for r in result["results"]], ["ok", "error"])
        self.assertEqual(server.read_date_manifest(items[:1] * 2)["code"], "invalid_argument")

    async def test_date_warnings_preserve_valid_fields_and_precision(self):
        items = [server.DateInput(path="image.jpg", source_id="one")]
        for raw in (961, "004", "00120", 0):
            row = {"File:FileType": "JPEG", "ExifTool:Warning": "private warning text",
                   "SourceFile": "private file", "IFD0:Model": "Example model",
                   "ExifIFD:DateTimeOriginal": "2026:01:02 00:04:05", "ExifIFD:OffsetTimeOriginal": "+02:00",
                   "ExifIFD:SubSecTimeOriginal": raw}
            with patch.object(native, "exiftool", return_value=(json.dumps([row]), "private stderr")):
                result = server.read_date_manifest(items)["results"][0]
            self.assertNotIn("private", str(result))
            self.assertEqual(result["status"], "incomplete")
            self.assertEqual(result["reason_codes"], ["native_warning"])
            self.assertEqual(result["unavailable_fields"]["XMP-exif:DateTimeOriginal"], "incomplete_read")
            self.assertNotIn("ExifIFD:DateTimeOriginal", result["unavailable_fields"])
            self.assertEqual(len(result["observations"]), 4)
            self.assertTrue(all(v["status"] == "accepted" for v in result["observations"]))
            fraction, = (v for v in result["observations"] if v["role"] == "fraction")
            self.assertEqual((fraction["raw"], fraction["digits"], fraction["precision"]),
                             (raw, str(raw), len(str(raw))))

    async def test_date_diagnostics_distinguish_alternatives_and_duplicate_native_values(self):
        items = [server.DateInput(path="image.jpg", source_id="one")]
        raw = {"ExifIFD:DateTimeOriginal": "2026:01:02 00:04:05", "XMP-exif:DateTimeOriginal": "2026-02-30",
               "ExifIFD:OffsetTimeOriginal": "+14:30", "IFD0:Model": " ",
               "ExifIFD:SubSecTimeOriginal": True, "ExifIFD:CreateDate": "2020:01:01 10:00:00",
               "ExifIFD:Copy1:CreateDate": "2020:01:02 10:00:00",
               "Track1:TrackCreateDate": "2020:01:01 10:00:00", "Track2:TrackCreateDate": "2020-01-01T10:00Z"}
        with patch.object(server, "query", return_value=raw):
            result = server.read_date_manifest(items)["results"][0]
        self.assertEqual(result["reason_codes"], ["invalid_date", "invalid_fraction", "invalid_model",
                                                  "invalid_offset", "multiple_values"])
        self.assertEqual(result["unavailable_fields"]["XMP-tiff:Model"], "not_observed")
        self.assertNotIn("XMP-exif:DateTimeOriginal", result["unavailable_fields"])
        self.assertNotIn("TrackCreateDate", result["unavailable_fields"])
        observations = {v["source"]: v for v in result["observations"]}
        self.assertEqual(set(observations), set(raw))
        for key in ("ExifIFD:DateTimeOriginal", "Track1:TrackCreateDate", "Track2:TrackCreateDate"):
            self.assertEqual(observations[key]["status"], "accepted")
        self.assertEqual(observations["XMP-exif:DateTimeOriginal"]["status"], "unavailable")
        self.assertEqual(observations["XMP-exif:DateTimeOriginal"]["code"], "invalid_date")
        for key in ("ExifIFD:CreateDate", "ExifIFD:Copy1:CreateDate"):
            self.assertEqual(observations[key]["code"], "multiple_values")

    async def test_mcp_30_location_is_optional_private_and_conflict_aware(self):
        cache = self.root / "cities.txt"
        records = [server.DateInput(path="image.jpg", source_id="item")]
        tags = {"GPS:GPSLatitude": 11.5, "GPS:GPSLongitude": 42.25,
                "GPS:GPSLatitudeRef": "S", "GPS:GPSLongitudeRef": "E"}
        first = "1\tAlpha\tAlpha\t\t-11.5\t42.25\tP\tPPL\tXX\t\t\t\t\t\t1\t\t0\tUTC\t2026-01-01\n"

        def place():
            result = server.read_date_manifest(records, include_place=True)["results"][0]
            self.assertEqual(result["source_id"], "item")
            self.assertEqual(result["observations"], [])
            self.assertNotIn("11.5", str(result))
            self.assertNotIn("42.25", str(result))
            return result["place"]

        with patch.object(server, "query", return_value=tags) as query, \
                patch.dict(os.environ, METADATA_GEONAMES_FILE=str(cache)):
            server.read_date_manifest(records)
            self.assertNotIn("GPS", str(query.call_args.args[2]))
            self.assertEqual(place()["status"], "unavailable")
            cache.write_text(first, encoding="utf-8")
            self.assertEqual(place()["label"], "Alpha")
            cache.write_text(first + first.replace("1\tAlpha", "2\tBeta").replace("-11.5", "-11.504"), encoding="utf-8")
            self.assertEqual(place(), {"status": "ambiguous"})
            tags.update({"XMP-exif:GPSLatitude": -11.504, "XMP-exif:GPSLongitude": 42.25})
            self.assertEqual(place(), {"status": "conflicting"})
            tags.clear()
            self.assertEqual(place(), {"status": "missing"})

    async def test_landmark_bounds_before_probes(self):
        reference = {"source_id": "r", "path": "image.jpg"}
        candidate = {"source_id": "c", "path": "image.jpg"}
        valid = dict(references=[reference], candidates=[candidate])
        for change in (dict(candidates=[]), dict(references=[]), dict(candidates=[reference]),
                       dict(candidates=[candidate] * 26), dict(references=[reference] * 11),
                       dict(radius_m=0), dict(radius_m=50001), dict(window_seconds=-1),
                       dict(window_seconds=86401), dict(candidates=[dict(candidate, camera_id=" ")]),
                       dict(candidates=[dict(candidate, latitude=1)])):
            await self.assert_rejected("search_landmarks", {**valid, **change})

    async def test_landmarks_compare_positions_and_cameras_independently(self):
        for directory in ("walk", "field"):
            folder = self.input / directory
            folder.mkdir()
            (folder / "photo.jpg").write_bytes(b"dummy")
        position = {"GPS:GPSLatitude": 11.245, "GPS:GPSLongitude": 42.25,
                    "GPS:GPSLatitudeRef": "N", "GPS:GPSLongitudeRef": "E"}
        times = {"ExifIFD:DateTimeOriginal": "2026:01:01 12:30:12", "ExifIFD:OffsetTimeOriginal": "+02:00",
                 "ExifIFD:SubSecTimeOriginal": "004"}
        neighbor = {"ExifIFD:DateTimeOriginal": "2026:01:01 10:30:11", "ExifIFD:OffsetTimeOriginal": "+00:00",
                    "ExifIFD:SubSecTimeOriginal": 961}
        references = [dict(source_id="a", path="walk/photo.jpg"), dict(source_id="b", path="field/photo.jpg"),
                      dict(source_id="c", path="image.jpg", camera_id="hidden-camera")]
        candidates = [dict(source_id="marker", path=str(self.input / "image.jpg")),
                      dict(source_id="unrelated", path="walk/photo.jpg", camera_id="other"),
                      dict(source_id="stale", path="field/photo.jpg", camera_id="hidden-camera", stale_position=True),
                      dict(source_id="absent", path="image.jpg", camera_id="hidden-camera"),
                      dict(source_id="denied", path="../outside.jpg")]
        # Two references 64 m apart. A marker lies about 647 m beyond the second.
        reads = [position, {**position, "GPS:GPSLatitude": 11.245576}, times,
                 {**position, "GPS:GPSLatitude": 11.251395}, {**position, **neighbor},
                 {**position, **neighbor}, neighbor]
        for radius in (500, 750):
            with patch.object(server, "query", side_effect=reads) as probe:
                report = (await server.mcp.call_tool("search_landmarks", dict(
                    references=references, candidates=candidates, radius_m=radius, window_seconds=1,
                ))).structured_content
                self.assertEqual(probe.call_count, len(reads))
            for private in ("GPS", "11.245", "42.25", "hidden-camera", ".jpg", "2026:"):
                self.assertNotIn(private, str(report))
            self.assertEqual(report["coverage"], dict(references=3, located_references=2, timed_references=1,
                                                      candidates=5, located_candidates=2, timed_candidates=3))
            self.assertEqual(report["unknown_position"], ["stale", "absent", "denied"])
            marker, other, stale, absent, denied = report["results"]
            self.assertEqual(marker["nearest_reference_id"], "b")
            self.assertEqual(marker["distance_band"], "le_750m")
            self.assertEqual(marker["within_radius"], radius == 750)
            self.assertFalse(marker["repeated_position"])
            self.assertTrue(other["repeated_position"])
            self.assertEqual(other["time_status"], "no_reference")
            self.assertFalse(other["within_window"])
            self.assertEqual(denied["position_status"], "invalid_argument")
            self.assertEqual(stale["position_status"], "stale")
            self.assertEqual(absent["position_status"], "missing")
            for row in (stale, absent):
                self.assertIsNone(row["nearest_reference_id"])
                self.assertFalse(row["within_radius"])
                self.assertTrue(row["within_window"])
                self.assertEqual(row["time_reference_id"], "c")
                self.assertEqual(row["time_delta_seconds"], -0.043)

    async def test_landmarks_abstain_on_bad_evidence_and_incompatible_clocks(self):
        date = {"ExifIFD:DateTimeOriginal": "2026:01:01 12:30:12", "IFD0:Model": "common"}
        point = {"XMP-exif:GPSLatitude": 1, "XMP-exif:GPSLongitude": 2}
        records = [server.LandmarkInput(source_id=str(i), path="image.jpg", camera_id="camera" if i < 5 else None)
                   for i in range(6)]
        data = [date, {**date, **point}, {**date, "ExifIFD:OffsetTimeOriginal": "+00:00"},
                {**date, "ExifIFD:Copy1:DateTimeOriginal": "bad", "GPS:GPSLatitude": 1},
                {**point, "XMP-exif:Copy1:GPSLatitude": 2, "ExifIFD:DateTimeOriginal": "bad"}, date]
        with patch.object(server, "query", side_effect=data):
            result = server.search_landmarks(records[:1], records[1:], window_seconds=0)
        self.assertEqual(result["unknown_position"], ["2", "3", "4", "5"])
        same, aware, duplicate, malformed, unknown = result["results"]
        self.assertEqual(same["position_status"], "no_reference")
        self.assertEqual(same["time_status"], "floating")
        self.assertTrue(same["within_window"])
        self.assertEqual(aware["time_status"], "incompatible_clock")
        self.assertEqual(duplicate["time_status"], "conflicting")
        self.assertEqual(duplicate["position_status"], "incomplete")
        self.assertEqual(malformed["time_status"], "incomplete")
        self.assertEqual(malformed["position_status"], "conflicting")
        self.assertEqual(unknown["time_status"], "unknown_camera")
        self.assertTrue(all(row["time_delta_seconds"] is None for row in result["results"][1:]))

    async def test_discovery_has_exact_names_and_closed_schemas(self):
        catalog = {tool.name: tool.input_schema for tool in await server.mcp.list_tools()}
        self.assertEqual(set(catalog), TOOLS)
        self.assertTrue(all(schema["additionalProperties"] is False for schema in catalog.values()))
        for tool in TOOLS - {"version", "capabilities", "list_roots"}:
            self.assertLessEqual(
                {"input_root", "output_root", "include_hidden", "allow_hydration", "allow_appdata_write"},
                set(catalog[tool]["properties"]), tool,
            )
        operation = catalog["write_metadata"]["$defs"]["SetOperation"]
        self.assertIs(operation["additionalProperties"], False)
        self.assertEqual(operation["properties"]["field"]["enum"], ["copyright", "creator", "description", "title"])
        manifest = catalog["apply_metadata_manifest"]
        self.assertEqual(manifest["properties"]["records"]["maxItems"], 25)
        self.assertIs(manifest["$defs"]["ManifestRecord"]["additionalProperties"], False)
        self.assertIs(manifest["$defs"]["SetOperation"]["additionalProperties"], False)

    async def assert_rejected(self, name, arguments, code="invalid_argument"):
        with (
            patch.object(server, "run_command") as server_native,
            patch.object(native, "run_command") as exif_native,
        ):
            result = await server.mcp.call_tool(name, arguments)
        result = result.structured_content
        self.assertEqual(result["code"], code, result)
        server_native.assert_not_called()
        exif_native.assert_not_called()

    async def test_call_scope_narrows_roots_and_does_not_leak(self):
        subdir = self.input / "inbox"
        subdir.mkdir()
        (subdir / "doc.md").write_bytes(b"new")
        response = (await server.mcp.call_tool("inspect_file", {"input_root": str(subdir), "path": "doc.md"})).structured_content
        self.assertEqual(response["filesystem"]["size_bytes"], 3)
        self.assertEqual(server.inspect_file("doc.md")["filesystem"]["size_bytes"], 5)
        self.assertEqual(server.inspect_file(str(subdir / "doc.md"))["filesystem"]["size_bytes"], 3)
        await self.assert_rejected("read_metadata", {
            "input_root": str(subdir), "path": str(self.input / "image.jpg"),
        })
        await self.assert_rejected("read_metadata", {"input_root": str(self.output), "path": "image.jpg"})

    async def test_scans_skip_hidden_and_protected_paths(self):
        subdir = self.input / "inbox"
        subdir.mkdir()
        for name in ("public.bin", ".draft.bin", ".env"):
            (subdir / name).write_bytes(b"item")
        for name in (".ssh", ".notes"):
            (subdir / name).mkdir()
            (subdir / name / "nested.bin").write_bytes(b"nested")
        result = server.inventory_document_metadata(".", depth=1, input_root=str(subdir))
        self.assertEqual([entry["path"] for entry in result["files"]], ["public.bin"])
        self.assertEqual(server.inspect_file(".draft.bin", input_root=str(subdir))["status"], "error")
        self.assertEqual(server.inspect_file(".draft.bin", include_hidden=True, input_root=str(subdir))
                         ["filesystem"]["size_bytes"], 4)
        self.assertEqual(server.inspect_file(".env", include_hidden=True, input_root=str(subdir))["status"], "error")
        result = server.inventory_document_metadata(".", depth=1, input_root=str(subdir), include_hidden=True)
        self.assertNotIn(".ssh", str(result))
        self.assertNotIn(".env", str(result))

    async def test_discovery_does_not_silently_report_offline_files_as_complete(self):
        check = server.fs.check

        def offline(path, **kwargs):
            if path.name == "image.jpg":
                raise server.fs.Denied("hydration_required")
            check(path, **kwargs)

        with patch.object(server.fs, "check", side_effect=offline):
            report = server.inventory_document_metadata(".", allow_hydration=True)
            self.assertEqual(report["status"], "incomplete")
            self.assertIn("hydration_required", report["limits"])
            self.assertNotIn("image.jpg", str(report["files"]))

    async def test_previews_cannot_be_redirected_to_another_output_root(self):
        folders = [self.output / name for name in ("first", "second")]
        for path in folders:
            path.mkdir()
        with patch.object(native, "exiftool", return_value=('[{"File:FileType": "JPEG"}]', "")):
            for tool, args in [
                (server.set_copyright, {"source": "image.jpg", "destination": "new.jpg", "copyright": "Example"}),
                (server.export_metadata_csv, {"directory": ".", "destination": "review.csv"}),
            ]:
                with self.subTest(tool=tool.__name__):
                    preview = tool(**args, output_root=str(folders[0]))
                    self.assertEqual(preview["status"], "preview", preview)
                    apply = tool(**args, preview=False, expected_preview=preview["preview_token"],
                                 output_root=str(folders[1]))
                    self.assertEqual(apply["code"], "conflict", apply)
                    self.assertEqual(list(folders[1].iterdir()), [])

    async def test_read_only_alias_cannot_be_bypassed_through_a_wider_root(self):
        env = {"METADATA_READ_ROOTS": json.dumps({"external": str(self.input)}),
               "METADATA_INPUT_ROOT": str(self.root), "METADATA_OUTPUT_ROOT": str(self.root)}
        with patch.dict(os.environ, env):
            item = str(self.input / "doc.md")
            await self.assert_rejected("inspect_file", {"path": item}, "permission_denied")
            await self.assert_rejected("export_metadata_csv", {
                "directory": "output", "output_root": str(self.input), "destination": "review.csv",
            }, "permission_denied")
            self.assertEqual(server.inspect_file("doc.md", root_id="external")["git"]["reason"], "read_only_root")

    async def test_rejects_extras_raw_options_types_and_out_of_range_values(self):
        write = {"source": "image.jpg", "destination": "output.jpg"}
        operation = {"op": "set", "field": "title", "value": "Example"}
        record = {**write, "operations": [operation]}
        cases = [
            ("inspect_file", {"path": "image.jpg", "recursive": True}),
            ("inspect_file", {"path": "image.jpg", "input_root": ""}),
            ("inspect_file", {"path": "image.jpg", "include_hidden": "false"}),
            ("inspect_file", {"path": "image.jpg", "blame_start_line": 1, "blame_end_line": 101}),
            ("read_metadata", {"path": "image.jpg", "fields": '["title"]'}),
            ("read_metadata", {"path": "image.jpg", "fields": ["XMP:all"]}),
            ("read_metadata", {"path": "image.jpg", "fields": ["title", "title"]}),
            ("read_document_attributes", {"path": "doc.md", "source_format": "markdown+raw_html"}),
            ("read_document_attributes", {"path": "doc.md", "source_format": "html"}),
            ("read_document_attributes", {"path": "doc.md", "include_full_metadata": True}),
            ("write_metadata", {**write, "operations": [{**operation, "native_option": "-r"}]}),
            ("write_metadata", {**write, "operations": [{**operation, "field": "all"}]}),
            ("write_metadata", {**write, "operations": [operation, operation]}),
            ("write_metadata", {**write, "operations": [{**operation, "value": "bad\u0000value"}]}),
            ("write_metadata", {**write, "operations": [operation], "preview": False}),
            ("set_gps", {**write, "latitude": 91, "longitude": 1}),
            ("set_gps", {**write, "latitude": 0, "longitude": 1, "longitudeRef": "E"}),
            ("strip_metadata", {**write, "profile": "all"}),
            ("copy_metadata", {**write, "donor": "image.jpg", "fields": ["all"]}),
            ("find_missing_metadata", {"directory": ".", "depth": 3}),
            ("audit_metadata", {"directory": ".", "fields": ["title", "title"]}),
            ("compare_metadata", {"left": "image.jpg", "right": "../outside.jpg"}),
            ("export_metadata_csv", {"directory": ".", "destination": "review.txt"}),
            ("export_metadata_csv", {"directory": ".", "destination": "review.csv", "preview": False}),
            ("find_inconsistent_metadata", {"directory": ".", "fields": ["title"]}),
            ("audit_sensitive_metadata", {"directory": ".", "include_values": "true"}),
            ("audit_sensitive_metadata", {"directory": ".", "fields": ["location", "location"]}),
            ("normalize_metadata_dates", {**write, "source_offset": "+14:01"}),
            ("normalize_metadata_dates", {**write, "source_offset": "-00:00"}),
            ("normalize_metadata_dates", {**write, "target_timezone": "local"}),
            ("copy_metadata", {**write, "donor": "image.jpg", "fields": ["title"], "overwrite": "replace_expected"}),
            ("apply_metadata_manifest", {"records": [record] * 26}),
            ("apply_metadata_manifest", {"records": [{**record, "extra": True}]}),
            ("apply_metadata_manifest", {"records": [record, {**record, "operations": [operation, operation]}]}),
            ("apply_metadata_manifest", {"records": [record], "preview": False}),
            ("inventory_document_metadata", {"directory": ".", "fields": ["location"]}),
        ]
        for name, arguments in cases:
            with self.subTest(name=name, arguments=arguments):
                await self.assert_rejected(name, arguments)

    async def test_manifest_rejects_duplicate_output_and_input_overlap_before_dispatch(self):
        record = {
            "source": "image.jpg", "destination": "new.jpg",
            "operations": [{"op": "set", "field": "title", "value": "Example"}],
        }
        await self.assert_rejected("apply_metadata_manifest", {
            "records": [record, {**record, "destination": "./new.jpg"}],
        }, "conflict")
        with patch.dict(os.environ, {"METADATA_OUTPUT_ROOT": str(self.input)}):
            await self.assert_rejected("apply_metadata_manifest", {
                "records": [{**record, "destination": "image.jpg"}],
            }, "conflict")

    async def test_manifest_rejects_an_oversize_response_before_dispatch(self):
        prefix = ("é" * 100 + "/") * 4 + "é" * 90
        records = [
            {"source": prefix + "source.jpg", "destination": prefix + f"{index}.jpg",
             "operations": [{"op": "set", "field": "title", "value": "Example"}],
             "expected_preview": "0" * 64}
            for index in range(25)
        ]
        await self.assert_rejected("apply_metadata_manifest", {"records": records, "preview": False}, "limit_exceeded")

    async def test_rejects_path_options_escapes_and_symlink_targets(self):
        outside = self.root / "outside.jpg"
        outside.write_bytes(b"dummy")
        (self.input / "link.jpg").symlink_to(outside)
        (self.input / "@option.jpg").write_bytes(b"dummy")
        (self.input / "option-link.jpg").symlink_to(self.input / "@option.jpg")
        (self.output / "escape").symlink_to(self.root, target_is_directory=True)
        for name in ("../outside.jpg", str(outside), "-r", "@list", "image.jpg|", "https://example.invalid/a",
                     "image*.jpg", "link.jpg", "option-link.jpg"):
            with self.subTest(name=name):
                await self.assert_rejected("read_metadata", {"path": name})
        await self.assert_rejected("set_copyright", {
            "source": "image.jpg", "destination": "escape/new.jpg", "copyright": "Sample",
        })

    async def test_rejects_size_limits_and_destination_collisions(self):
        with (self.input / "doc.md").open("wb") as document:
            document.truncate(boundary.MAX_DOCUMENT_BYTES + 1)
        await self.assert_rejected("read_document_attributes", {"path": "doc.md"}, "limit_exceeded")
        destination = self.output / "existing.jpg"
        destination.write_bytes(b"keep")
        await self.assert_rejected("set_author", {
            "source": "image.jpg", "destination": destination.name, "author": "Sample Creator",
        }, "conflict")
        self.assertEqual(destination.read_bytes(), b"keep")

    async def test_failed_native_write_does_not_publish(self):
        def fake_exiftool(arguments):
            if "-overwrite_original" in arguments:
                Path(arguments[-1]).write_bytes(b"changed stage")
                raise boundary.BoundaryError("native_failure", "Synthetic backend failure.")
            return '[{"File:FileType": "JPEG"}]', ""

        arguments = {"source": "image.jpg", "destination": "new.jpg", "copyright": "Sample"}
        with patch.object(native, "exiftool", side_effect=fake_exiftool):
            preview = await server.mcp.call_tool("set_copyright", arguments)
            preview = preview.structured_content
            result = await server.mcp.call_tool("set_copyright", {
                **arguments, "preview": False, "expected_preview": preview["preview_token"],
            })
            result = result.structured_content
        self.assertEqual(result["code"], "native_failure")
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertEqual((self.input / "image.jpg").read_bytes(), b"dummy")

    async def test_apply_rejects_a_changed_source(self):
        arguments = {"source": "image.jpg", "destination": "new.jpg", "copyright": "Sample"}
        with patch.object(native, "exiftool", return_value=('[{"File:FileType": "JPEG"}]', "")) as backend:
            preview = (await server.mcp.call_tool("set_copyright", arguments)).structured_content
            (self.input / "image.jpg").write_bytes(b"updated")
            result = (await server.mcp.call_tool("set_copyright", {
                **arguments, "preview": False, "expected_preview": preview["preview_token"],
            })).structured_content
        self.assertEqual(result["code"], "conflict")
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertTrue(all("-overwrite_original" not in call.args[0] for call in backend.call_args_list))


class ProcessLimitTests(unittest.TestCase):
    def test_output_limit_applies_during_capture(self):
        command = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'x' * (2 * 1024 * 1024))"]
        with self.assertRaises(boundary.BoundaryError) as caught:
            boundary.run_command(command)
        self.assertEqual(caught.exception.code, "limit_exceeded")
