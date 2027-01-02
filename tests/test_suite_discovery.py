"""Check opt-in discovery over the wire and the private WebP handoff fixtures."""

import json
import os
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager, redirect_stderr
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import server
from mcp_tools import native, suite_advertise


FIXTURES = Path(__file__).resolve().with_name("fixtures")
EXAMPLE = json.loads((FIXTURES / "discovery.json").read_bytes())
DESCRIPTORS = json.loads(Path(suite_advertise.__file__).with_name("descriptors.json").read_bytes())
WEBP = json.loads((FIXTURES / "webp.json").read_bytes())
PROOF = Draft202012Validator(json.loads((FIXTURES / "webp-proof.schema.json").read_bytes()))
V1 = {"contract_version": 1}


def setUpModule():
    # unittest already has its own result stream. Replay client and server
    # diagnostics after the module so a log line cannot split a test ID.
    log = unittest.enterModuleContext(tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace"))

    def replay():
        log.seek(0)
        for line in log:
            sys.stderr.write(line)

    unittest.addModuleCleanup(replay)
    unittest.enterModuleContext(redirect_stderr(log))


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.alias = self.root / "restricted"
        self.alias.mkdir()
        self.env = {
            "METADATA_INPUT_ROOT": str(self.root),
            "METADATA_OUTPUT_ROOT": str(self.root),
            "METADATA_READ_ROOTS": json.dumps({"private_alias": str(self.alias)}),
        }
        self.enterContext(patch.dict(os.environ, self.env))

    @asynccontextmanager
    async def session(self):
        params = StdioServerParameters(
            command=sys.executable, args=[str(Path(server.__file__).resolve())],
            cwd=self.root, env={**self.env, "PATH": str(self.root)},
        )
        async with stdio_client(params, errlog=sys.stderr) as streams, ClientSession(*streams) as session:
            initialized = await session.initialize()
            yield session, initialized.protocol_version

    async def discover(self, client, query):
        response = await client.call_tool("capabilities", query)
        self.assertFalse(response.is_error)
        result = response.structured_content
        self.assertEqual(json.loads(response.content[0].text), result)
        for secret in (str(self.root), "private_alias", "private_value", "private_credential"):
            self.assertNotIn(secret, str(response))
        return result

    async def test_stdio_native_and_reviewed_pages(self):
        # Pin all fields of the original roster even after new tools register.
        original = """
            apply_metadata_manifest audit_metadata audit_sensitive_metadata capabilities
            compare_metadata compare_photo_metadata copy_metadata export_metadata_csv
            find_inconsistent_metadata find_missing_metadata inspect_container inspect_file
            inventory_document_metadata inventory_suffixes largest_files list_roots
            normalize_metadata_dates preserve_metadata query_sqlite read_burst_manifest
            read_date_manifest read_document_attributes read_metadata search_landmarks
            set_author set_copyright set_description set_gps strip_metadata
            verify_metadata_record version write_metadata
        """.split()
        self.assertEqual(digest({name: DESCRIPTORS[name] for name in original}),
                         "6d77f36d376124a18bfd791f17490f25e38fcc6dc5d9f08dff9aa1591de21133")
        async with self.session() as (client, protocol):
            native_result = (await client.call_tool("capabilities", {})).structured_content
            self.assertEqual(native_result, server.capabilities())
            self.assertEqual(native_result["input_roots"], ["default", "private_alias"])
            self.assertEqual(native_result["record_coverage"], server.records.COVERAGE)
            self.assertEqual(native_result["named_inputs"],
                             ["inspect_file", "read_metadata", "read_date_manifest", "search_landmarks"])
            self.assertEqual(native_result["manifest_records"], 25)
            self.assertEqual(native_result["extensions"], server.FORMATS)

            tools = (await client.list_tools()).tools
            self.assertCountEqual([t.name for t in tools], list(DESCRIPTORS))
            catalog = {t.name: t for t in tools}
            self.assertEqual(catalog["capabilities"].input_schema, EXAMPLE["input_schema"])
            self.assertEqual(catalog["capabilities"].output_schema, EXAMPLE["output_schema"])
            self.assertEqual(protocol, EXAMPLE["protocol"])
            self.assertEqual(await self.discover(client, EXAMPLE["request"]), EXAMPLE["response"])
            self.assertEqual(await self.discover(client, EXAMPLE["stale_request"]), EXAMPLE["stale_response"])

            query = dict(V1, limit=7)
            names = sorted(catalog)
            for offset in range(0, len(names), 7):
                page = await self.discover(client, query)
                expected = [DESCRIPTORS[name] for name in names[offset:offset + 7]]
                self.assertEqual(page["operations"], expected)
                self.assertEqual(page["status"], "ok")
                self.assertEqual(page["warnings"], [])
                for row in page["operations"]:
                    tool = catalog[row["tool"]]
                    self.assertEqual(row["schema_digest"], digest([tool.input_schema, tool.output_schema, protocol]))
                    self.assertEqual((row["availability"], row["reason"]), ("unknown", "not_probed"))
                self.assertEqual(page["next_cursor"] is None, offset + 7 >= len(names))
                query["cursor"] = page["next_cursor"]

            unknown = await self.discover(client, dict(V1, tool="private_alias"))
            self.assertEqual(unknown, dict(EXAMPLE["response"], operations=[]))
            untested = await self.discover(client, dict(V1, tool="read_metadata"))
            self.assertEqual(untested["operations"], [DESCRIPTORS["read_metadata"]])

    async def test_private_webp_read_descriptors(self):
        reads = ("inventory_webp_source", "verify_webp_metadata")
        self.assertEqual(digest({k: DESCRIPTORS[k] for k in reads}),
                         "e26b1cab66b7333a54ae1c935167ba6f8f47d8037fec767c6d64b76e0b523c01")
        async with self.session() as (client, _):
            for name in reads:
                page = await self.discover(client, dict(V1, tool=name))
                self.assertEqual(page["operations"], [DESCRIPTORS[name]])
                row, = page["operations"]
                self.assertEqual((row["private"], row["effect"], row["approval"]), (True, "read", "none"))
                self.assertEqual(row["limits"]["timeout_seconds"], 1800)
                roles = ["source"] if name == reads[0] else ["source", "final"]
                self.assertEqual([entry["field"] for entry in row["inputs"]], roles)
                self.assertEqual([entry["role"] for entry in row["inputs"]], roles)

    async def test_private_webp_transfer_descriptor(self):
        name = "transfer_webp_metadata"
        self.assertEqual(digest(DESCRIPTORS[name]),
                         "c32a552f8d1b2b94c9a2354f5c23cb0e9853eb913bb09b3bc67eb74fea794b93")
        async with self.session() as (client, _):
            page = await self.discover(client, dict(V1, tool=name))
            self.assertEqual(page["operations"], [DESCRIPTORS[name]])
            row, = page["operations"]
            self.assertEqual((row["private"], row["effect"], row["approval"]), (True, "preview", "preview_token"))
            self.assertEqual(row["limits"]["timeout_seconds"], 7200)
            for group, roles in (("inputs", ["source", "staged"]), ("outputs", ["destination"])):
                self.assertEqual([entry["field"] for entry in row[group]], roles)
                self.assertEqual([entry["role"] for entry in row[group]], roles)

    async def test_stdio_negotiated_digest(self):
        with patch("mcp.client.session.LATEST_HANDSHAKE_VERSION", "2025-06-18"):
            async with self.session() as (client, protocol):
                self.assertEqual(protocol, "2025-06-18")
                page = await self.discover(client, EXAMPLE["request"])
                row, = page["operations"]
                self.assertEqual(row["schema_digest"],
                                 digest([EXAMPLE["input_schema"], EXAMPLE["output_schema"], protocol]))
                self.assertNotEqual(row["schema_digest"], DESCRIPTORS["capabilities"]["schema_digest"])

    async def test_stdio_raw_queries_fail_closed(self):
        async with self.session() as (client, _):
            for query in (
                {"limit": 1}, {"tool": "version"}, {"cursor": "private_value"},
                {"contract_version": True}, {"contract_version": 1.0}, {"contract_version": "1"},
                {"contract_version": 2}, dict(V1, limit=True), dict(V1, limit=1.0),
                dict(V1, limit=0), dict(V1, limit=101), dict(V1, cursor=""),
                dict(V1, tool=str(self.root)), dict(V1, private_credential="private_value"),
                *({**V1, name: None} for name in EXAMPLE["input_schema"]["properties"]),
            ):
                with self.subTest(fields=list(query)):
                    result = await self.discover(client, query)
                    self.assertEqual(result, dict(EXAMPLE["stale_response"], warnings=["invalid_request"]))

    async def test_drift_in_either_schema_or_name_stops_discovery(self):
        self.assertEqual(await self.discover(server.mcp, EXAMPLE["request"]), EXAMPLE["response"])
        for change in ("input_schema", "output_schema", "swap", "missing"):
            with self.subTest(change=change):
                tools = deepcopy(await server.mcp.list_tools())
                first, second = tools[:2]
                if change == "swap":
                    first.name, second.name = second.name, first.name
                elif change == "missing":
                    tools.pop()
                else:
                    getattr(first, change)["description"] = "private_value"
                with patch.object(server.mcp, "list_tools", return_value=tools):
                    result = await self.discover(server.mcp, V1)
                warning = "listing_changed" if change == "missing" else "contract_changed"
                self.assertEqual(result, dict(EXAMPLE["stale_response"], warnings=[warning]))
        # A descriptor cannot claim another name even with the correct digest.
        swapped = dict(DESCRIPTORS["capabilities"], tool="version")
        with patch.dict("mcp_tools.boundary._DESCRIPTORS", capabilities=swapped):
            result = await self.discover(server.mcp, EXAMPLE["request"])
        self.assertEqual(result, dict(EXAMPLE["stale_response"], warnings=["contract_changed"]))

    async def test_cursor_binds_query_and_expires(self):
        query = dict(V1, limit=1)
        with patch("mcp_tools.suite_advertise.time", monotonic=lambda: 100):
            first = await self.discover(server.mcp, query)
        query["cursor"] = first["next_cursor"]
        with patch("mcp_tools.suite_advertise.time", monotonic=lambda: 399):
            second = await self.discover(server.mcp, query)
            self.assertEqual(second["operations"], [DESCRIPTORS[sorted(DESCRIPTORS)[1]]])
            for changed in (dict(query, limit=2), dict(query, tool="version"), dict(query, cursor="private_value")):
                self.assertEqual(await self.discover(server.mcp, changed), EXAMPLE["stale_response"])
        with patch("mcp_tools.suite_advertise.time", monotonic=lambda: 400):
            self.assertEqual(await self.discover(server.mcp, query), EXAMPLE["stale_response"])

    async def test_native_partial_items_keep_order_warnings_and_errors(self):
        (self.root / "photo.jpg").write_bytes(b"fixture")
        items = [{"source_id": "first", "path": "photo.jpg"}, {"source_id": "second", "path": "missing.jpg"}]
        data = [{"File:FileType": "JPEG", "ExifTool:Warning": "private_value", "IFD0:Model": "Example"}]
        with patch.object(native, "exiftool", return_value=(json.dumps(data), "")):
            result = await server.mcp.call_tool("read_date_manifest", {"records": items})
        self.assertNotIn("private_value", str(result))
        first, second = result.structured_content["results"]
        self.assertEqual((first["source_id"], first["status"], first["reason_codes"]),
                         ("first", "incomplete", ["native_warning"]))
        self.assertEqual(second, dict(source_id="second", status="error", code="invalid_argument"))
        for fields in (["title"] * 2, ["title", "creator", "description", "copyright", "title"]):
            args = dict(source="photo.jpg", donor="other.jpg", destination="copy.jpg", fields=fields)
            with patch.object(server, "local_path") as resolve:
                rejected = await server.mcp.call_tool("copy_metadata", args)
                resolve.assert_not_called()
            self.assertEqual(rejected.structured_content["code"], "invalid_argument")

    async def test_record_pair_requires_one_input_scope(self):
        source = self.root / "source"
        records = self.root / "records"
        source.mkdir()
        records.mkdir()
        (source / "photo.jpg").write_bytes(b"\xff\xd8\xff\xe1\0\x08Exif\0\0\xff\xda\0\x02\x01\xff\xd9")
        args = dict(source="source/photo.jpg", destination="records/photo.metadata.json")
        preview = server.preserve_metadata(**args)
        saved = server.preserve_metadata(**args, preview=False, expected_preview=preview["preview_token"])
        self.assertTrue(saved["verified"])
        pair = dict(source=args["source"], record=args["destination"])
        checked = (await server.mcp.call_tool("verify_metadata_record", pair)).structured_content
        self.assertTrue(checked["verified"])
        for key in ("source_sha256", "record_sha256"):
            self.assertEqual(checked[key], saved[key])
        split = dict(source="photo.jpg", input_root=str(source), record=str(self.root / pair["record"]))
        denied = (await server.mcp.call_tool("verify_metadata_record", split)).structured_content
        self.assertEqual(denied["code"], "invalid_argument")
        self.assertNotIn("verified", denied)
        failed_input = await server.mcp.call_tool("verify_metadata_record", dict(pair, record=denied))
        self.assertEqual(failed_input.structured_content["code"], "invalid_argument")


class HandoffFixtureTests(unittest.TestCase):
    """Check the supplied evidence only. The host owns workflow decisions."""

    def test_private_receipts_bind_both_readers_to_the_approved_pair(self):
        data, host = WEBP["tagged_still"], WEBP["host"]
        PROOF.validate(data)
        preview, transfer = data["preview"], data["transfer"]
        self.assertTrue(preview["private"])
        self.assertFalse(transfer["redacted"])
        self.assertEqual(digest(preview), host["approved_preview_sha256"])
        self.assertEqual(preview["source"], host["current_source"])
        self.assertEqual(transfer["final"], host["published"])
        self.assertEqual(data["source_record"], dict(
            status="verified", source_sha256=preview["source"]["sha256"], record_sha256=preview["record_sha256"],
        ))
        self.assertEqual(transfer["status"], "verified")
        self.assertEqual(transfer["preview_sha256"], host["approved_preview_sha256"])
        for tool in ("encoder", "writer"):
            self.assertEqual(transfer[tool], preview["tools"][tool])
        for key, reader in (("pixels", "pixel_reader"), ("embedded", "metadata_reader")):
            receipt = data[key]
            self.assertEqual(receipt["status"], "verified")
            self.assertEqual(receipt["source_sha256"], host["current_source"]["sha256"])
            self.assertEqual(receipt["final_sha256"], host["published"]["sha256"])
            self.assertEqual(receipt["preview_sha256"], host["approved_preview_sha256"])
            self.assertEqual(receipt["reader"], preview["tools"][reader])
            self.assertNotIn(receipt["reader"]["id"], (transfer["encoder"]["id"], transfer["writer"]["id"]))
            missing = deepcopy(data)
            del missing[key]["reader"]
            self.assertFalse(PROOF.is_valid(missing))
            self.assertFalse(PROOF.is_valid({k: v for k, v in data.items() if k != key}))
        pixels = data["pixels"]
        self.assertTrue(pixels["lossless"])
        self.assertEqual(pixels["coverage"], "full_rgba8_including_transparent_rgb")
        self.assertEqual(pixels["final"], dict(pixels["source"], layout="webp"))
        self.assertEqual(data["embedded"]["origin"], "final_webp")
        self.assertEqual(data["embedded"]["inventory"], preview["inventory"])
        self.assertFalse(PROOF.is_valid(dict(data, embedded=data["source_record"])))

    def test_public_examples_have_only_bounded_proofs(self):
        scopes = ("source_record", "embedded", "pixels", "color", "privacy", "provenance", "policy")
        # Negative observations are valid evidence. They must still hold the item.
        cases = {
            "tagged_still": {},
            "missing_readback": dict.fromkeys(scopes, ("unknown", "invalid_evidence")),
            "pixel_only": dict.fromkeys(("source_record", "embedded", "color"), ("unavailable", "unavailable")),
            "sidecar_only": dict.fromkeys(("embedded", "color"), ("failed", "final_embedded_required")),
            "title_only": {"embedded": ("failed", "changed")},
        }
        self.assertEqual(WEBP["public"].keys(), cases.keys())
        for name, failures in cases.items():
            with self.subTest(example=name):
                proofs = []
                for scope in scopes:
                    if scope in failures:
                        status, code = failures[scope]
                        proofs.append(dict(scope=scope, status=status, evidence=[], limits=[code]))
                    else:
                        proofs.append(dict(scope=scope, status="verified", evidence=[scope], limits=[]))
                self.assertEqual(WEBP["public"][name], dict(
                    decision="hold" if failures else "eligible_for_review", proofs=proofs,
                ))
