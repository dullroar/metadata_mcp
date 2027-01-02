"""Exercise independent metadata reads on synthetic, private files."""

import base64
import json
import os
import struct
import sys
import tempfile
import unittest
import zlib
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import server
from mcp_tools import native
from test_suite_discovery import PROOF, WEBP, setUpModule

# The 16 by 16 JPEG in smoke_stdio, without the encoder comment.
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAgAAAQABAAD//gAQTGF2YzYwLjMxLjEwMgD/2wBDAAgEBAQEBAUFBQUFBQYG"
    "BgYGBgYGBgYGBgYHBwcICAgHBwcGBgcHCAgICAkJCQgICAgJCQoKCgwMCwsODg4RERT/xABMAAEB"
    "AAAAAAAAAAAAAAAAAAAABwEBAQAAAAAAAAAAAAAAAAAABQcQAQAAAAAAAAAAAAAAAAAAAAARAQAA"
    "AAAAAAAAAAAAAAAAAAD/wAARCAAQABADASIAAhEAAxEA/9oADAMBAAIRAxEAPwCOAL+Lf//Z"
)
JPEG = JPEG[:20] + JPEG[38:]
XMP = b"""<x:xmpmeta xmlns:x="adobe:ns:meta/">
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:title><rdf:Alt><rdf:li xml:lang="x-default">PrivateTitle</rdf:li></rdf:Alt></dc:title>
<dc:rights>PrivateRights</dc:rights>
<dc:subject><rdf:Bag><rdf:li>red</rdf:li><rdf:li>blue</rdf:li></rdf:Bag></dc:subject>
</rdf:Description></rdf:RDF></x:xmpmeta>"""
APP_XMP = b"http://ns.adobe.com/xap/1.0/\0"
APP_EXIF = b"Exif\0\0"
APPROVAL = sha256(b"sample private preview").hexdigest()


def exif(*, orientation=1, fraction=b"0040", offset=b"+05:30", gps=True, numerator=123456789,
         extra=(), thumbnail=False):
    """Build a small little-endian TIFF with separate Exif and GPS directories."""
    primary = [(271, 2, b"Example\0"), (272, 2, b"Camera\0"),
               (274, 3, struct.pack("<H", orientation)), *extra]
    dates = [(36867, 2, b"2020:01:02 03:04:05\0"), (36881, 2, offset + b"\0")]
    if fraction is not None:
        dates.append((37521, 2, fraction + b"\0"))
    coords = [(1, 2, b"N\0"), (2, 5, struct.pack("<6I", 10, 1, 20, 1, numerator, 10000000)),
              (3, 2, b"W\0"), (4, 5, struct.pack("<6I", 30, 1, 40, 1, 5, 1))]
    start = 8 + 6 + (len(primary) + 1 + gps) * 12
    primary.append((34665, 4, struct.pack("<I", start)))
    start += 6 + len(dates) * 12
    if gps:
        primary.append((34853, 4, struct.pack("<I", start)))
        start += 6 + len(coords) * 12
    result = bytearray(b"II*\0\x08\0\0\0")
    values = bytearray()
    for tags in ([primary, dates, coords] if gps else [primary, dates]):
        result.extend(struct.pack("<H", len(tags)))
        for tag, kind, data in sorted(tags):
            result.extend(struct.pack("<HHI", tag, kind, len(data) // {2: 1, 3: 2, 4: 4, 5: 8}[kind]))
            if len(data) <= 4:
                result.extend(data.ljust(4, b"\0"))
            else:
                result.extend(struct.pack("<I", start + len(values)))
                values.extend(data + bytes(len(data) % 2))
        result.extend(struct.pack("<I", start if thumbnail and tags is primary else 0))
    return bytes(result + values)


def app(data, marker=0xe1):
    return struct.pack(">BBH", 255, marker, len(data) + 2) + data


def jpeg(tiff=exif(), xmp=XMP, extra=b""):
    return JPEG[:20] + app(APP_EXIF + tiff) + app(APP_XMP + xmp) + extra + JPEG[20:]


def chunk(tag, data):
    return tag + struct.pack("<I", len(data)) + data + bytes(len(data) % 2)


def webp(tiff=exif(), xmp=XMP, extra=b""):
    # Assemble the RIFF independently. The pixel peer owns the decode.
    flags = 16 | (8 if tiff else 0) | (4 if xmp else 0)
    body = b"WEBP" + chunk(b"VP8X", bytes([flags]) + bytes(9))
    body += chunk(b"VP8L", bytes.fromhex("2f00000010071011118888fe07"))
    if tiff:
        body += chunk(b"EXIF", tiff)
    if xmp:
        body += chunk(b"XMP ", xmp)
    body += extra
    return b"RIFF" + struct.pack("<I", len(body)) + body


def png(extra=b""):
    def part(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + part(b"eXIf", exif()) + part(b"iTXt", b"XML:com.adobe.xmp\0\0\0\0\0" + XMP)
            + extra + part(b"IDAT", zlib.compress(bytes(4))) + part(b"IEND", b""))


class InventoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.env = dict(METADATA_INPUT_ROOT=directory.name, METADATA_OUTPUT_ROOT=directory.name,
                        METADATA_READ_ROOTS="{}")
        self.enterContext(patch.dict(os.environ, self.env))
        self.source = self.root / "private.jpg"
        self.final = self.root / "final.webp"
        self.png = self.root / "still.png"
        self.source.write_bytes(jpeg())
        self.final.write_bytes(webp())
        self.png.write_bytes(png())

    def pair(self, source=None):
        source = source or self.source
        return dict(source=source.name, final=self.final.name, source_sha256=sha256(source.read_bytes()).hexdigest(),
                    final_sha256=sha256(self.final.read_bytes()).hexdigest(), preview_sha256=APPROVAL)

    def test_full_inventory_and_embedded_receipt(self):
        for source in (self.source, self.png):
            with self.subTest(kind=source.suffix):
                pair = self.pair(source)
                original = server.inventory_webp_source(source.name)
                self.assertEqual(original["source"], dict(size=source.stat().st_size, sha256=pair["source_sha256"]))
                inv = original["inventory"]
                self.assertFalse(inv["conflicts"])
                self.assertEqual(inv["exclusions"], [])
                for name, data in (("exif", exif()), ("xmp", XMP)):
                    self.assertEqual(inv["blocks"][name], dict(mode="bytes", count=1, sha256=sha256(data).hexdigest()))
                for name in ("motion", "unknown", "iptc", "icc", "thumbnail", "ancillary"):
                    self.assertEqual(inv["blocks"][name], "absent")
                expected = {
                    "capture_time": ["2020:01:02 03:04:05"], "subseconds": ["0040"], "offset": ["+05:30"],
                    "orientation": ["1"], "camera_make": ["Example"], "camera_model": ["Camera"],
                    "title": ["PrivateTitle"], "rights": ["PrivateRights"], "keywords": ["red", "blue"],
                    "gps": ['["N",[10,1],[20,1],[123456789,10000000]]', '["W",[30,1],[40,1],[5,1]]'],
                }
                for name, values in expected.items():
                    field = inv["fields"][name]
                    reference = WEBP["tagged_still"]["preview"]["inventory"]["fields"][name]
                    self.assertEqual(field, dict(
                        reference, precision={"subseconds": 4, "gps": 7}.get(name, 0),
                        values_sha256=[sha256(v.encode()).hexdigest() for v in values],
                    ))
                result = server.verify_webp_metadata(**pair)
                self.assertEqual(result["status"], "ok")
                embedded = result["embedded"]
                self.assertEqual(embedded, dict(
                    status="verified", origin="final_webp", inventory=inv,
                    source_sha256=pair["source_sha256"], final_sha256=pair["final_sha256"],
                    preview_sha256=APPROVAL, reader=dict(id="exiftool", version=native.exiftool(["-ver"])[0].strip()),
                ))
                data = deepcopy(WEBP["tagged_still"])
                data["preview"]["inventory"] = inv
                data["embedded"] = embedded
                PROOF.validate(data)
                self.assertEqual(self.pair(source), pair)
        self.assertEqual(len(list(self.root.iterdir())), 3)

    def reject_final(self, content):
        self.final.write_bytes(content)
        pair = self.pair()
        result = server.verify_webp_metadata(**pair)
        self.assertEqual(self.pair(), pair)
        if result["status"] == "error":
            self.assertEqual(result["code"], "unreadable")
            return None
        receipt = result["embedded"]
        self.assertIn(receipt["status"], ("unsupported", "changed"))
        self.assertTrue(receipt["inventory"]["exclusions"])
        PROOF.validate(dict(WEBP["tagged_still"], embedded=receipt))
        return receipt["inventory"]

    def test_field_and_byte_changes(self):
        for key, data in (
            ("subseconds", webp(exif(fraction=None))),
            ("subseconds", webp(exif(fraction=b"004"))),
            ("offset", webp(exif(offset=b"-05:30"))),
            ("gps", webp(exif(gps=False))),
            ("gps", webp(exif(numerator=123456788))),
            ("camera_model", webp(exif().replace(b"Camera", b"Other1"))),
            ("camera_make", webp(exif().replace(b"Example", b"Changed"))),
            ("capture_time", webp(exif().replace(b"2020:", b"2021:"))),
            ("rights", webp(xmp=XMP.replace(b"PrivateRights", b"New"))),
            ("title", webp(xmp=XMP.replace(b"PrivateTitle", b"New"))),
            ("keywords", webp(xmp=XMP.replace(b"red", b"green").replace(b"blue", b"red").replace(b"green", b"blue"))),
            ("keywords", webp(xmp=XMP.replace(b"</rdf:Bag>", b"<rdf:li>red</rdf:li></rdf:Bag>"))),
            ("xmp", webp(xmp=XMP + b"\n")),
            ("exif", webp(exif() + b"\0\0")),
        ):
            with self.subTest(field=key):
                inv = self.reject_final(data)
                self.assertIn(key + "_changed", inv["exclusions"])

    def test_blocking_tags_in_both_files(self):
        def extra(tag):
            return XMP.replace(b"</rdf:Description>", tag + b"</rdf:Description>")

        for key, tiff, xmp in (
            ("orientation", exif(orientation=6), XMP),
            ("unknown", exif(extra=[(315, 2, b"PrivateArtist\0")]), XMP),
            ("thumbnail", exif(thumbnail=True), XMP),
            ("exif", exif(extra=[(274, 3, b"\x01\0")]), XMP),
            ("exif", b"bad", XMP),
            ("unknown", exif(), extra(b"<dc:creator>Extra</dc:creator>")),
            ("motion", exif(), extra(b"<dc:MotionPhoto>1</dc:MotionPhoto>")),
            ("title", exif(), extra(b"<dc:title>Different</dc:title>")),
            ("rights", exif(extra=[(33432, 2, b"Conflict\0")]), XMP),
            ("xmp", exif(), b"<bad"),
            ("xmp", exif(), b'<!DOCTYPE a [<!ENTITY x "bad">]>' + XMP),
        ):
            with self.subTest(blocker=key):
                self.source.write_bytes(jpeg(tiff, xmp))
                inv = server.inventory_webp_source(self.source.name)["inventory"]
                self.assertTrue(any(code.startswith(key + "_") for code in inv["exclusions"]), inv["exclusions"])
                if key in ("title", "rights"):
                    self.assertTrue(inv["conflicts"])
                self.reject_final(webp(tiff, xmp))
                self.source.write_bytes(jpeg())
                self.reject_final(webp(tiff, xmp))

    def test_container_blockers(self):
        for key, marker in (
            ("iptc", app(b"Photoshop 3.0\0", 0xed)), ("icc", app(b"ICC_PROFILE\0", 0xe2)),
            ("motion", app(b"MPF\0", 0xe2)), ("thumbnail", app(b"JFXX\0", 0xe0)),
            ("unknown", app(b"extra", 0xe5)), ("ancillary", app(b"comment", 0xfe)),
            ("unknown", app(b"unexpected", 0xf1)), ("unknown", app(b"bad", 0xc8)),
            ("unknown", app(b"bad", 0xdc)),
            ("xmp", app(APP_XMP + XMP)), ("exif", app(APP_EXIF + exif())),
        ):
            with self.subTest(marker=key):
                self.source.write_bytes(jpeg(extra=marker))
                inv = server.inventory_webp_source(self.source.name)["inventory"]
                self.assertEqual(inv["blocks"][key], "unsupported")
                self.assertTrue(inv["exclusions"])
        self.source.write_bytes(jpeg() + b"movie")
        inv = server.inventory_webp_source(self.source.name)["inventory"]
        self.assertIn("reader_unreadable", inv["exclusions"])
        self.assertEqual(inv["blocks"]["motion"], "unsupported")
        self.source.write_bytes(jpeg(extra=app(b"bad", 0xc0)))
        self.assertIn("reader_unreadable", server.inventory_webp_source(self.source.name)["inventory"]["exclusions"])
        self.source.write_bytes(jpeg())
        for tag in (b"acTL", b"iCCP", b"tEXt", b"abcd", b"eXIf"):
            with self.subTest(png=tag):
                self.png.write_bytes(png(struct.pack(">I4sI", 0, tag, zlib.crc32(tag))))
                self.assertTrue(server.inventory_webp_source(self.png.name)["inventory"]["exclusions"])
        for name in (b"IPTC", b"ICCP", b"ANIM", b"ANMF", b"ALPH", b"JUNK", b"VP8L", b"EXIF", b"XMP "):
            with self.subTest(chunk=name):
                self.reject_final(webp(extra=chunk(name, XMP if name == b"XMP " else exif())))
        for malformed in (webp()[:-1], webp() + b"x", webp().replace(b"VP8X", b"BAD!"),
                          webp().replace(b"\x1c\0\0\0", bytes(4), 1), webp()[:51] + b"\1" + webp()[52:]):
            self.reject_final(malformed)

    def test_sidecar_and_pixel_receipts_do_not_supply_omissions(self):
        record = "source.metadata.json"
        preview = server.preserve_metadata(self.source.name, record)
        saved = server.preserve_metadata(self.source.name, record, False, preview["preview_token"])
        checked = server.verify_metadata_record(self.source.name, record)
        self.assertTrue(saved["verified"] and checked["verified"])
        self.assertEqual(checked["source_sha256"], self.pair()["source_sha256"])
        self.assertEqual(checked["record_sha256"], sha256((self.root / record).read_bytes()).hexdigest())
        stripped = self.reject_final(webp(None, None))
        self.assertTrue(all(value == "absent" for value in stripped["fields"].values()))
        title_only = XMP[:XMP.index(b"<dc:rights>")] + XMP[XMP.index(b"</rdf:Description>"):]
        partial = self.reject_final(webp(None, title_only))
        self.assertEqual(partial["fields"]["title"],
                         server.inventory_webp_source(self.source.name)["inventory"]["fields"]["title"])
        self.assertIn("gps_changed", partial["exclusions"])
        # The other peer's fixed receipt supplies full pixel evidence only.
        proof = deepcopy(WEBP["tagged_still"])
        proof["source_record"] = dict(status="verified", source_sha256=checked["source_sha256"],
                                      record_sha256=checked["record_sha256"])
        proof["embedded"] = server.verify_webp_metadata(**self.pair())["embedded"]
        for key in ("preview_sha256", "source_sha256", "final_sha256"):
            proof["pixels"][key] = proof["embedded"][key]
        PROOF.validate(proof)
        self.assertEqual(proof["pixels"]["coverage"], "full_rgba8_including_transparent_rgb")
        self.assertEqual(proof["pixels"]["status"], "verified")
        self.assertEqual(proof["embedded"]["status"], "changed")

    def test_stale_hashes_and_restricted_paths(self):
        for key in ("source_sha256", "final_sha256"):
            self.assertEqual(server.verify_webp_metadata(**dict(self.pair(), **{key: "e" * 64}))["code"], "conflict")
        pair = self.pair()
        self.final.write_bytes(webp(None, None))
        self.assertEqual(server.verify_webp_metadata(**pair)["code"], "conflict")
        for flag in ("allow_hydration", "allow_appdata_write", "include_hidden"):
            self.assertEqual(server.inventory_webp_source(self.source.name, **{flag: True})["code"], "invalid_argument")
        (self.root / "alias.jpg").symlink_to(self.source)
        for name in (str(self.source), "alias.jpg", "*.jpg", "./private.jpg", "../private.jpg", "missing.jpg"):
            self.assertEqual(server.inventory_webp_source(name)["code"], "invalid_argument")
        subdir = self.root / "scope"
        subdir.mkdir()
        (subdir / self.source.name).write_bytes(jpeg())
        self.assertEqual(server.verify_webp_metadata(**self.pair(), input_root=str(subdir))["code"], "invalid_argument")
        self.assertEqual(server.verify_webp_metadata(**dict(pair, preview_sha256=""))["code"], "invalid_argument")

    def test_failed_backend_or_changed_input_cannot_verify(self):
        for code, reason in (("backend_unavailable", "unavailable"), ("native_failure", "unreadable")):
            with patch.object(native, "query", side_effect=native.BoundaryError(code, "private_error")):
                result = server.inventory_webp_source(self.source.name)
                self.assertEqual(result["inventory"]["fields"]["gps"], reason)
                self.assertEqual(result["inventory"]["blocks"]["xmp"], reason)
                denied = server.verify_webp_metadata(**self.pair())
                self.assertEqual(denied["status"], "error")
                self.assertNotIn("private_error", str((result, denied)))
        original = native.query

        def replace_source(path, *args):
            if path == self.final:
                self.source.write_bytes(jpeg(exif(gps=False)))
            return original(path, *args)

        with patch.object(native, "query", side_effect=replace_source):
            self.assertEqual(server.verify_webp_metadata(**self.pair())["code"], "conflict")

    def test_missing_native_tag_or_expired_deadline(self):
        original = native.query

        def omit(path, *args):
            data = original(path, *args)
            if path == self.final:
                del data["XMP-dc:Title"]
            return data

        with patch.object(native, "query", side_effect=omit):
            self.assertEqual(server.verify_webp_metadata(**self.pair())["code"], "unreadable")
        with patch.object(server, "request_deadline", return_value=0):
            self.assertEqual(server.inventory_webp_source(self.source.name)["code"], "limit_exceeded")
            self.assertEqual(server.verify_webp_metadata(**self.pair())["code"], "limit_exceeded")

    def test_absent_fields_stay_distinct_from_failed_reads(self):
        self.source.write_bytes(jpeg(exif(gps=False, fraction=None)))
        inv = server.inventory_webp_source(self.source.name)["inventory"]
        self.assertEqual(inv["fields"]["gps"], "absent")
        self.assertEqual(inv["fields"]["subseconds"], "absent")
        self.assertEqual(inv["exclusions"], [])
        self.source.write_bytes(jpeg(exif(numerator=123456789).replace(struct.pack("<I", 10000000), bytes(4))))
        inv = server.inventory_webp_source(self.source.name)["inventory"]
        self.assertIn("exif_unreadable", inv["exclusions"])
        self.assertNotEqual(inv["fields"]["gps"], "absent")


class PrivateWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_private_reads_and_errors(self):
        with tempfile.TemporaryDirectory() as root:
            source, final = "private.jpg", "private.webp"
            Path(root, source).write_bytes(jpeg())
            Path(root, final).write_bytes(webp())
            params = StdioServerParameters(command=sys.executable, args=[str(Path(server.__file__).resolve())],
                                           cwd=root, env=dict(METADATA_INPUT_ROOT=root, METADATA_OUTPUT_ROOT=root))
            async with stdio_client(params, errlog=sys.stderr) as streams, ClientSession(*streams) as session:
                await session.initialize()
                pair = dict(source=source, final=final, source_sha256=sha256(jpeg()).hexdigest(),
                            final_sha256=sha256(webp()).hexdigest(), preview_sha256=APPROVAL)
                for name, args, status in (
                    ("inventory_webp_source", dict(source=source), "ok"),
                    ("verify_webp_metadata", pair, "ok"),
                    ("verify_webp_metadata", dict(pair, final={"status": "error"}), "error"),
                    ("verify_webp_metadata", dict(pair, preview_sha256="secret"), "error"),
                    ("verify_webp_metadata", dict(pair, source_sha256="0" * 64), "error"),
                    ("inventory_webp_source", dict(source=source, include_hidden=True), "error"),
                    ("inventory_webp_source", dict(source="secret.jpg"), "error"),
                ):
                    result = await session.call_tool(name, args)
                    self.assertFalse(result.is_error)
                    data = result.structured_content
                    self.assertEqual(data["status"], status)
                    if status == "error":
                        self.assertEqual(set(data), {"status", "code", "error"})
                        self.assertNotIn(APPROVAL, str(result))
                    elif name == "verify_webp_metadata":
                        self.assertEqual(data["embedded"]["status"], "verified")
                    for value in (root, source, final, "PrivateTitle", "PrivateRights", "Camera", "2020:", "secret"):
                        self.assertNotIn(value, str(result))
