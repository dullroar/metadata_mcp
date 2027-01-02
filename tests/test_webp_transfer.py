"""Private transfer approval, exact byte checks and native stdio read-back."""

import json
import os
import struct
import sys
import tempfile
import unittest
import zlib
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import server
from mcp_tools import native, webp_transfer
from test_suite_discovery import PROOF, WEBP, digest, setUpModule
from test_webp_inventory import APP_EXIF, APP_XMP, XMP, app, chunk, exif, jpeg, png, webp


def simple_stage():
    image = webp(None, None)[30:]
    return b"RIFF" + struct.pack("<I", 4 + len(image)) + b"WEBP" + image


def arguments(record_sha256):
    peers = WEBP["tagged_still"]["preview"]["tools"]
    return dict(source="private.jpg", staged="stage.webp", destination="result.webp",
                record_sha256=record_sha256, encoder=peers["encoder"], pixel_reader=peers["pixel_reader"])


def approval(result):
    return dict(preview=False, expected_preview=result["preview_token"], preview_sha256=digest(result["preview"]))


class TransferTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.inputs = self.root / "inputs"
        self.outputs = self.root / "outputs"
        self.inputs.mkdir()
        self.outputs.mkdir()
        self.enterContext(patch.dict(os.environ, dict(METADATA_INPUT_ROOT=directory.name,
                                                     METADATA_OUTPUT_ROOT=directory.name,
                                                     METADATA_READ_ROOTS="{}")))
        self.source = self.inputs / "private.jpg"
        self.stage = self.inputs / "stage.webp"
        self.output = self.outputs / "result.webp"
        self.source.write_bytes(jpeg())
        self.stage.write_bytes(simple_stage())
        self.scope = dict(input_root=str(self.inputs), output_root=str(self.outputs))
        self.args = dict(arguments(self.record(self.source)), **self.scope)

    def record(self, path):
        return server.preserve_metadata(path.name, "sample.metadata.json", **self.scope)["record_sha256"]

    def call(self, **changes):
        return server.transfer_webp_metadata(**{**self.args, **changes})

    def reject(self, **changes):
        with patch.object(webp_transfer.fs, "publish") as publish:
            result = self.call(**changes)
            publish.assert_not_called()
        self.assertEqual(result["status"], "error", result)
        self.assertEqual(set(result), {"status", "code", "error"})
        self.assertFalse(list(self.outputs.iterdir()))
        for private in ("private.jpg", "result.webp", "PrivateTitle", "backend_detail", str(self.root),
                        self.args["record_sha256"]):
            self.assertNotIn(private, str(result))
        return result["code"]

    def test_extended_stage_png_and_single_block_sources(self):
        for index, (name, data, expected) in enumerate((
            ("still.png", png(), webp()),
            ("still.jpg", jpeg().replace(app(APP_XMP + XMP), b""), webp(xmp=None)),
            ("still.jpg", jpeg().replace(app(APP_EXIF + exif()), b""), webp(tiff=None)),
        )):
            with self.subTest(index=index):
                source = self.inputs / name
                source.write_bytes(data)
                self.stage.write_bytes(webp(None, None))
                dest = f"copy{index}.webp"
                args = dict(source=name, record_sha256=self.record(source), destination=dest)
                preview = self.call(**args)
                self.assertEqual(preview["status"], "preview", preview)
                self.assertFalse((self.outputs / dest).exists())
                result = self.call(**args, **approval(preview))
                self.assertEqual(result["status"], "ok", result)
                self.assertEqual((self.outputs / dest).read_bytes(), expected)
                self.assertEqual(source.read_bytes(), data)
                self.assertEqual(self.stage.read_bytes(), webp(None, None))

    def test_missing_wrong_and_changed_approval(self):
        approved = approval(self.call())
        with patch.object(webp_transfer.tempfile, "TemporaryDirectory") as scratch:
            for field in ("expected_preview", "preview_sha256"):
                self.reject(**{field: approved[field]})
                self.reject(**{k: v for k, v in approved.items() if k != field})
                self.reject(**dict(approved, **{field: "e" * 64}))
            self.reject(preview=False)
            self.reject(record_sha256="f" * 64)
            self.reject(**approved, destination="changed.webp")
            self.reject(**approved, record_sha256="f" * 64)
            for role in ("encoder", "pixel_reader"):
                self.reject(**approved, **{role: dict(self.args[role], version="2")})
            with patch.object(webp_transfer, "POLICY", "changed"):
                self.reject(**approved)
            with patch.dict(webp_transfer.WRITER, version="2"):
                self.reject(**approved)
            real = native.exiftool
            with patch.object(native, "exiftool", side_effect=lambda args: ("99.0", "") if args == ["-ver"] else real(args)):
                self.reject(**approved)
            scratch.assert_not_called()

    def test_changed_paths_scope_or_inputs(self):
        approved = approval(self.call())
        for key in ("input_root", "output_root"):
            # Even a new spelling of the same grant needs a new approval.
            self.reject(**approved, **{key: self.args[key] + "/"})
        alternate = self.root / "alternate"
        alternate.mkdir()
        for path in (self.source, self.stage):
            (alternate / path.name).write_bytes(path.read_bytes())
        self.reject(**approved, input_root=str(alternate))
        self.reject(**approved, output_root=str(alternate))
        self.assertEqual(len(list(alternate.iterdir())), 2)
        self.stage.write_bytes(webp(None, None))
        self.reject(**approved)
        approved = approval(self.call())
        self.source.write_bytes(jpeg(exif(gps=False)))
        self.reject(**approved, record_sha256=self.record(self.source))
        self.source.write_bytes(jpeg())
        self.reject(**approved)

    def test_no_alias_or_privileged_access(self):
        for flag in ("allow_appdata_write", "include_hidden", "allow_hydration"):
            self.reject(**{flag: True})
        for name in ("../result.webp", "./result.webp", "~/result.webp", "*.webp", str(self.output), "result.png"):
            self.reject(destination=name)
        (self.inputs / "link.webp").symlink_to(self.stage)
        self.reject(staged="link.webp")
        (self.inputs / "alias.webp").hardlink_to(self.stage)
        self.reject()
        self.reject(staged="alias.webp")

    def test_output_conflict_before_and_during_publish(self):
        approved = approval(self.call())
        publish = webp_transfer.fs.publish

        def race(path, dest):
            dest.write_bytes(b"other")
            publish(path, dest)

        with patch.object(webp_transfer.fs, "publish", side_effect=race):
            self.assertEqual(self.call(**approved)["code"], "conflict")
        self.assertEqual(self.call()["code"], "conflict")
        self.assertEqual(self.call(**approved)["code"], "conflict")
        self.assertEqual(self.output.read_bytes(), b"other")

    def test_bad_stage_never_offers_transfer(self):
        bare = webp(None, None)
        for data in (
            webp(), webp(None), webp(xmp=None), bare[:-1], bare + b"x", bare[:-1] + b"x",
            bare.replace(b"VP8L", b"VP8 "), bare.replace(b"VP8X", b"ANIM"),
            bare[:20] + b"\x12" + bare[21:], bare[:21] + b"\1" + bare[22:],
            bare[:24] + b"\1" + bare[25:], bare[:42] + b"\xe0" + bare[43:],
            bare[:30] + chunk(b"VP8L", b"bad"), bare[:12] + bare[30:] + bare[12:30],
            *(webp(None, None, chunk(tag, b"x")) for tag in
              (b"VP8L", b"VP8X", b"ALPH", b"ANIM", b"ANMF", b"IPTC", b"ICCP", b"JUNK")),
        ):
            with self.subTest(size=len(data)):
                self.stage.write_bytes(data)
                self.reject()

    def test_derivative_size_and_canvas(self):
        with patch.object(webp_transfer, "MAX_FILE_BYTES", len(webp()) - 1):
            self.assertEqual(self.reject(), "limit_exceeded")
        # The VP8L header stores width and height minus one in two 14-bit fields.
        bits = 17 | (413 << 14)
        stage = simple_stage()
        self.stage.write_bytes(stage[:21] + struct.pack("<I", bits) + stage[25:])
        with server.fs.scope(**self.scope):
            _, (header, image, _) = webp_transfer.layout(
                self.stage, {"exif": exif(), "xmp": XMP}, server.request_deadline(),
            )
        self.assertEqual(header[20:30], b"\x0c\0\0\0\x11\0\0\x9d\x01\0")
        self.assertEqual(image, self.stage.read_bytes()[12:])

    def test_blocking_source_never_offers_transfer(self):
        for data in (
            jpeg(exif(orientation=6)), jpeg(exif(thumbnail=True)), jpeg(b"bad"), jpeg(xmp=b"bad"),
            jpeg(exif(extra=[(274, 3, b"\x01\0")])),
            jpeg(exif(extra=[(33432, 2, b"Conflict\0")])), jpeg(exif(extra=[(315, 2, b"Extra\0")])),
            *(jpeg(xmp=XMP.replace(b"</rdf:Description>", extra + b"</rdf:Description>"))
              for extra in (b"<dc:creator>Extra</dc:creator>", b"<dc:MotionPhoto>1</dc:MotionPhoto>",
                            b"<dc:title>Conflict</dc:title>")),
            *(jpeg(extra=app(payload, marker)) for marker, payload in (
                (0xe1, APP_XMP + XMP), (0xe1, APP_EXIF + exif()), (0xed, b"Photoshop 3.0\0"),
                (0xe2, b"ICC_PROFILE\0"), (0xe2, b"MPF\0"), (0xe0, b"JFXX\0"),
                (0xe5, b"unknown"), (0xfe, b"comment"),
            )),
        ):
            self.source.write_bytes(data)
            self.reject(record_sha256=self.record(self.source))
        for tag in (b"acTL", b"iCCP", b"tEXt", b"abcd"):
            path = self.inputs / "still.png"
            path.write_bytes(png(struct.pack(">I4sI", 0, tag, zlib.crc32(tag))))
            self.reject(source=path.name, record_sha256=self.record(path) if tag != b"acTL" else self.args["record_sha256"])

    def test_independent_reader_must_match_even_if_writer_proposes_wrong_metadata(self):
        approved = approval(self.call())
        real = webp_transfer.layout
        for data in (
            webp(exif(fraction=None)), webp(exif(offset=b"-05:30")), webp(exif(gps=False)),
            webp(xmp=XMP.replace(b"red</rdf:li><rdf:li>blue", b"blue</rdf:li><rdf:li>red")),
            webp(xmp=XMP + b"\n"), webp(extra=chunk(b"XMP ", XMP)), webp(None, None),
        ):
            def altered(*args):
                stage, _ = real(*args)
                return stage, (data,)

            with patch.object(webp_transfer, "layout", side_effect=altered):
                self.assertEqual(self.reject(**approved), "readback_mismatch")

    def test_failures_deadline_and_changed_input_before_publication(self):
        approved = approval(self.call())
        with patch.object(server, "request_deadline", return_value=0):
            self.assertEqual(self.reject(**approved), "limit_exceeded")
        with patch.object(webp_transfer.tempfile, "NamedTemporaryFile", side_effect=OSError("backend_detail")):
            self.reject(**approved)
        with patch.object(native, "query", side_effect=native.BoundaryError("native_failure", "backend_detail")):
            self.reject()
        real = native.query

        def fail_read(path, *args):
            if path.suffix == ".webp":
                raise native.BoundaryError("native_failure", "backend_detail")
            return real(path, *args)

        with patch.object(native, "query", side_effect=fail_read):
            self.assertEqual(self.reject(**approved), "readback_mismatch")

        def change_stage(path, *args):
            if path.suffix == ".webp":
                self.stage.write_bytes(webp(None, None))
            return real(path, *args)

        with patch.object(native, "query", side_effect=change_stage):
            self.assertEqual(self.reject(**approved), "conflict")

    def test_changes_during_input_recheck_cannot_promote_a_copy(self):
        approved = approval(self.call())
        real = native.file_digest

        def change_copy(path):
            for copy in self.outputs.rglob("*.webp"):
                copy.write_bytes(webp(exif(gps=False)))
            return real(path)

        with patch.object(native, "file_digest", side_effect=change_copy):
            self.assertEqual(self.reject(**approved), "conflict")

    def test_published_reader_failure_cannot_return_a_receipt(self):
        approved = approval(self.call())
        real = native.query

        def fail_published(path, *args):
            if path == self.output:
                raise native.BoundaryError("backend_unavailable", "backend_detail")
            return real(path, *args)

        with patch.object(native, "query", side_effect=fail_published):
            result = self.call(**approved)
        self.assertEqual(set(result), {"status", "code", "error"})
        self.assertEqual(result["code"], "readback_mismatch")
        self.assertNotIn("backend_detail", str(result))
        self.assertEqual(self.output.read_bytes(), webp())
        self.assertEqual(self.call(**approved)["code"], "conflict")

    def test_tampering_after_publication_leaves_private_file_without_receipt(self):
        approved = approval(self.call())
        publish = webp_transfer.fs.publish

        def tamper(path, dest):
            publish(path, dest)
            dest.write_bytes(webp(exif(gps=False)))

        with patch.object(webp_transfer.fs, "publish", side_effect=tamper):
            result = self.call(**approved)
        self.assertEqual(set(result), {"status", "code", "error"})
        self.assertEqual(result["status"], "error")
        self.assertEqual(self.output.read_bytes(), webp(exif(gps=False)))
        self.assertEqual(self.call(**approved)["code"], "conflict")
        self.assertEqual(self.source.read_bytes(), jpeg())
        self.assertEqual(self.stage.read_bytes(), simple_stage())


class WireTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_preview_apply_and_fresh_readback(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        source, stage, output = root / "private.jpg", root / "stage.webp", root / "result.webp"
        source.write_bytes(jpeg())
        stage.write_bytes(simple_stage())
        params = StdioServerParameters(
            command=sys.executable, args=[str(Path(server.__file__).resolve())], cwd=root,
            env=dict(METADATA_INPUT_ROOT=str(root), METADATA_OUTPUT_ROOT=str(root)),
        )
        async with stdio_client(params, errlog=sys.stderr) as streams, ClientSession(*streams) as client:
            await client.initialize()

            async def call(name, **args):
                reply = await client.call_tool(name, args)
                self.assertFalse(reply.is_error)
                result = reply.structured_content
                self.assertEqual(json.loads(reply.content[0].text), result)
                for secret in (str(root), "PrivateTitle", "PrivateRights", "Camera", "123456789", "2020:", "secret"):
                    self.assertNotIn(secret, str(reply))
                return result

            record = dict(source=source.name, destination="source.metadata.json")
            first = await call("preserve_metadata", **record)
            saved = await call("preserve_metadata", **record, preview=False, expected_preview=first["preview_token"])
            verified = await call("verify_metadata_record", source=source.name, record=record["destination"])
            self.assertTrue(saved["verified"] and verified["verified"])
            args = arguments(verified["record_sha256"])
            name = "transfer_webp_metadata"
            before = set(root.iterdir())
            preview = await call(name, **args)
            self.assertEqual(set(preview), {"status", "preview_token", "preview"})
            self.assertEqual(preview["status"], "preview")
            plan = preview["preview"]
            self.assertTrue(plan["private"])
            self.assertEqual(plan["policy"], "webp-preserve-v1")
            self.assertEqual(plan["token_sha256"], sha256(preview["preview_token"].encode()).hexdigest())
            self.assertEqual(plan["record_sha256"], verified["record_sha256"])
            self.assertEqual(plan["source"]["sha256"], verified["source_sha256"])
            self.assertEqual(plan["staged"], dict(size=stage.stat().st_size, sha256=sha256(simple_stage()).hexdigest()))
            original = await call("inventory_webp_source", source=source.name)
            self.assertEqual(plan["inventory"], original["inventory"])
            self.assertEqual(plan["inventory"]["fields"]["gps"]["mode"], "typed")
            for key in ("encoder", "pixel_reader"):
                self.assertEqual(plan["tools"][key], args[key])
            approved = approval(preview)
            for changes in (
                dict(expected_preview=None), dict(preview_sha256=None), dict(preview=1),
                dict(source={"status": "error"}), dict(staged={"status": "error"}),
                dict(encoder=dict(args["encoder"], extra="secret")), dict(pixel_reader={"status": "failed"}),
                dict(encoder=args["pixel_reader"]), dict(encoder=dict(id="secret/", version="1")),
                dict(private=False), dict(policy="secret"), dict(preview=False),
                dict(approved, expected_preview="b" * 64), dict(approved, preview_sha256="c" * 64),
                dict(approved, destination="secret.webp"), dict(approved, expected_preview={"status": "error"}),
            ):
                denied = await call(name, **{**args, **changes})
                self.assertEqual(denied["status"], "error")
                self.assertEqual(set(denied), {"status", "code", "error"})
                for value in (*args.values(), approved["expected_preview"], approved["preview_sha256"]):
                    self.assertNotIn(str(value), str(denied))
            self.assertEqual(set(root.iterdir()), before)
            result = await call(name, **args, **approved)
            self.assertEqual(set(result), {"status", "destination", "transfer"})
            self.assertEqual((result["status"], result["destination"]), ("ok", output.name))
            self.assertNotIn(preview["preview_token"], str(result))
            self.assertEqual(set(root.iterdir()), before | {output})
            self.assertEqual(source.read_bytes(), jpeg())
            self.assertEqual(stage.read_bytes(), simple_stage())
            self.assertEqual(output.read_bytes(), webp())
            transfer = result["transfer"]
            self.assertEqual(transfer, dict(
                status="verified", preview_sha256=approved["preview_sha256"], redacted=False,
                encoder=args["encoder"], writer=plan["tools"]["writer"],
                final=dict(size=output.stat().st_size, sha256=sha256(output.read_bytes()).hexdigest()),
            ))
            pair = dict(source=source.name, final=output.name, source_sha256=verified["source_sha256"],
                        final_sha256=transfer["final"]["sha256"], preview_sha256=approved["preview_sha256"])
            receipt = (await call("verify_webp_metadata", **pair))["embedded"]
            self.assertEqual(receipt["status"], "verified")
            self.assertEqual(receipt["inventory"], plan["inventory"])
            self.assertEqual(receipt["reader"], plan["tools"]["metadata_reader"])
            # Validate the local members. The pixel peer has its own proof.
            PROOF.validate(dict(WEBP["tagged_still"], preview=plan, transfer=transfer, embedded=receipt))
            self.assertEqual((await call(name, **args, **approved))["code"], "conflict")
            output.write_bytes(webp(exif(gps=False)))
            self.assertEqual((await call("verify_webp_metadata", **pair))["code"], "conflict")
