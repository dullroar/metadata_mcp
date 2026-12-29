"""Verify the public tool boundary and local command limits."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server
from mcp_tools import boundary, native

TOOLS = {
    "read_date_manifest", "capabilities", "inspect_file", "read_document_attributes", "read_metadata", "write_metadata",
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
        import json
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

    async def test_discovery_has_exact_names_and_closed_schemas(self):
        catalog = {tool.name: tool.inputSchema for tool in await server.mcp.list_tools()}
        self.assertEqual(set(catalog), TOOLS)
        self.assertTrue(all(schema["additionalProperties"] is False for schema in catalog.values()))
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
        if isinstance(result, tuple):
            _, result = result
        self.assertEqual(result["code"], code, result)
        server_native.assert_not_called()
        exif_native.assert_not_called()

    async def test_rejects_extras_raw_options_types_and_out_of_range_values(self):
        write = {"source": "image.jpg", "destination": "output.jpg"}
        operation = {"op": "set", "field": "title", "value": "Example"}
        record = {**write, "operations": [operation]}
        cases = [
            ("inspect_file", {"path": "image.jpg", "recursive": True}),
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
            # FastMCP returns unstructured and structured forms for successful tools.
            _, preview = preview
            result = await server.mcp.call_tool("set_copyright", {
                **arguments, "preview": False, "expected_preview": preview["preview_token"],
            })
            _, result = result
        self.assertEqual(result["code"], "native_failure")
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertEqual((self.input / "image.jpg").read_bytes(), b"dummy")

    async def test_apply_rejects_a_changed_source(self):
        arguments = {"source": "image.jpg", "destination": "new.jpg", "copyright": "Sample"}
        with patch.object(native, "exiftool", return_value=('[{"File:FileType": "JPEG"}]', "")) as backend:
            _, preview = await server.mcp.call_tool("set_copyright", arguments)
            (self.input / "image.jpg").write_bytes(b"updated")
            _, result = await server.mcp.call_tool("set_copyright", {
                **arguments, "preview": False, "expected_preview": preview["preview_token"],
            })
        self.assertEqual(result["code"], "conflict")
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertTrue(all("-overwrite_original" not in call.args[0] for call in backend.call_args_list))


class ProcessLimitTests(unittest.TestCase):
    def test_output_limit_applies_during_capture(self):
        command = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'x' * (2 * 1024 * 1024))"]
        with self.assertRaises(boundary.BoundaryError) as caught:
            boundary.run_command(command)
        self.assertEqual(caught.exception.code, "limit_exceeded")
