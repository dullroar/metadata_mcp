"""Cross-format transfer, original block verification and ambiguous input checks."""

import base64
import hashlib
import json
import os
import shutil
import sqlite3
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import server
from mcp_tools import office, native

FIXTURES = Path(__file__).parent / "fixtures"


def document(path, kind, signed=False):
    with zipfile.ZipFile(path, "w") as obj:
        if kind in office.OO:
            body, mime = office.OO[kind]
            obj.writestr("[Content_Types].xml",
                         '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                         f'<Override PartName="/{body}" ContentType="application/vnd.openxmlformats-officedocument.'
                         f'{mime}.main+xml"/></Types>')
            obj.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                         '<Relationship Id="id1" Target="docProps/core.xml" Type="http://schemas.openxmlformats.org/'
                         'package/2006/relationships/metadata/core-properties"/></Relationships>')
            obj.writestr("docProps/core.xml", f'<p:coreProperties xmlns:p="{office.CP}" xmlns:d="{office.DC}">'
                         '<d:title>Old</d:title><d:subject>Keep</d:subject></p:coreProperties>')
        else:
            body = "content.xml"
            obj.writestr("mimetype", "application/vnd.oasis.opendocument." + office.ODF[kind])
            obj.writestr("META-INF/manifest.xml", "<manifest/>")
            obj.writestr("meta.xml", f'<o:document-meta xmlns:o="{office.OD}" xmlns:d="{office.DC}">'
                         '<o:meta><d:title>Old</d:title><d:subject>Keep</d:subject></o:meta></o:document-meta>')
        obj.writestr(body, b"<document/>")
        if signed:
            obj.writestr("_xmlsignatures/sig1.xml", b"signed")


class Transfer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, METADATA_INPUT_ROOT=tmp.name, METADATA_OUTPUT_ROOT=tmp.name)
        env.start()
        self.addCleanup(env.stop)

    def apply(self, tool, **kwargs):
        preview = tool(**kwargs)
        self.assertEqual(preview["status"], "preview", preview)
        self.assertFalse((self.root / kwargs["destination"]).exists())
        applied = tool(**kwargs, preview=False, expected_preview=preview["preview_token"])
        self.assertEqual(applied["status"], "ok", applied)
        return applied

    def test_office_metadata_and_independent_parts(self):
        (self.root / "donor.rtf").write_bytes(br"{\rtf1\ansi{\info{\author Archive}{\title Test & co}}Body}")
        for kind in sorted(office.WRITABLE):
            source, dest = "source." + kind, "copy." + kind
            document(self.root / source, kind)
            before = (self.root / source).read_bytes()
            with self.subTest(kind=kind):
                self.apply(server.copy_metadata, donor="donor.rtf", source=source, destination=dest,
                           fields=["creator", "title"])
                self.assertEqual((self.root / source).read_bytes(), before)
                with zipfile.ZipFile(self.root / source) as a, zipfile.ZipFile(self.root / dest) as b:
                    self.assertEqual(a.namelist(), b.namelist())
                    for name in a.namelist():
                        if name != office.part_for(kind):
                            self.assertEqual(a.read(name), b.read(name))
                result = server.read_metadata(dest, fields=["subject", "title", "creator"])
                for field, expected in (("title", "Test & co"), ("creator", "Archive"), ("subject", "Keep")):
                    self.assertEqual(result["fields"][field]["observations"][0]["value"], expected)
                error = server.set_copyright(source, "rights." + kind, "Example")
                self.assertEqual(error["code"], "unsupported_field")
        self.assertEqual(server.set_author("donor.rtf", "output.rtf", "Someone")["code"], "unsupported_format")

    def test_insert_missing_properties_without_changing_workbook(self):
        path = self.root / "book.xlsx"
        with zipfile.ZipFile(path, "w") as obj:
            obj.writestr("xl/workbook.xml", b"unchanged")
            obj.writestr("[Content_Types].xml", f'<Types xmlns="{office.TYPES}"><Override '
                         'PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                         'spreadsheetml.sheet.main+xml"/></Types>')
            obj.writestr("_rels/.rels", f'<Relationships xmlns="{office.REL}"/>')
        self.assertEqual(server.read_metadata("book.xlsx")["fields"]["creator"]["status"], "missing")
        self.apply(server.set_author, source="book.xlsx", destination="tagged.xlsx", author="Author")
        with zipfile.ZipFile(self.root / "tagged.xlsx") as obj:
            self.assertIn(b"core-properties", obj.read("_rels/.rels"))
            self.assertIn(b"/docProps/core.xml", obj.read("[Content_Types].xml"))
            self.assertIn(b"Author", obj.read("docProps/core.xml"))
            self.assertEqual(obj.read("xl/workbook.xml"), b"unchanged")

    def test_refuse_signed_or_wrong_package(self):
        document(self.root / "signed.docx", "DOCX", True)
        document(self.root / "other.xlsx", "PPTX")
        for item in ("signed.docx", "other.xlsx"):
            self.assertEqual(server.set_author(item, "new-" + item, "Example")["status"], "error")
            self.assertFalse((self.root / ("new-" + item)).exists())
        with self.assertRaises(native.BoundaryError):
            office.xml(b'<!DOCTYPE foo [<!ENTITY illegal "x">]><foo/>')

    def test_header_scope_and_input_only(self):
        path = self.root / "letter.wps"
        path.write_bytes(b"not a compound file")
        self.assertEqual(server.read_metadata(path.name)["code"], "unsupported_format")
        path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(128))
        with patch.object(native, "query", return_value={"FlashPix:Author": "Test"}):
            result = server.read_metadata(path.name)
            self.assertTrue(result["read_only"])
            self.assertEqual(result["format"], "OLE")
            self.assertEqual(result["fields"]["creator"]["observations"][0]["value"], "Test")
            self.assertEqual(result["fields"]["title"]["status"], "incomplete")
        self.assertEqual(server.set_author(path.name, "new.wps", "Name")["code"], "unsupported_format")
        (self.root / "test.ps").write_bytes(b"%!PS-Adobe-3.0\n%%Title: Document\n%%EndComments\n%%Title: Ignore")
        self.assertEqual(server.read_metadata("test.ps")["fields"]["title"]["observations"][0]["value"], "Document")
        self.assertEqual(server.inventory_suffixes(".")["suffixes"][".wps"]["files"], 1)

    def test_id3v1_and_v2(self):
        data = (FIXTURES / "tone.mp3").read_bytes()
        trailer = b"TAG" + b"Name".ljust(30) + b"Original".ljust(30) + b"Album".ljust(30) + b"1998" + bytes(31)
        (self.root / "song.mp3").write_bytes(data + trailer)
        self.apply(server.set_author, source="song.mp3", destination="tagged.mp3", author="Renée")
        updated = (self.root / "tagged.mp3").read_bytes()
        self.assertEqual(updated[-128:-95], trailer[:33])
        self.assertEqual(updated[-65:], trailer[63:])
        self.assertEqual(updated[-95:-65].rstrip(b"\0"), b"Ren\xe9e")
        read = server.read_metadata("tagged.mp3")["fields"]["creator"]["observations"]
        self.assertEqual([item["value"] for item in read], [["Renée"], "Renée"])
        self.assertEqual(server.set_author("song.mp3", "bad.mp3", "A" * 31)["code"], "limit_exceeded")
        self.assertEqual(server.set_author("song.mp3", "bad.mp3", "東京")["code"], "unsupported_field")
        self.assertEqual((self.root / "song.mp3").read_bytes(), data + trailer)
        from mutagen.id3 import delete
        only = self.root / "old.mp3"
        only.write_bytes(data)
        delete(only)
        only.write_bytes(only.read_bytes() + trailer)
        self.assertEqual(server.read_metadata(only.name)["fields"]["creator"]["observations"][0]["value"],
                         "Original")
        self.apply(server.set_author, source=only.name, destination="from-v1.mp3", author="New")
        self.assertEqual((self.root / "from-v1.mp3").read_bytes()[-95:-65].rstrip(b"\0"), b"New")

    def test_ordered_records_byte_verification_and_stale_preview(self):
        source, output = "image.jpg", "image.metadata.json"
        app = b"\xff\xe1\0\x08Exif\0\0"
        scan = b"\xff\xda\0\x02\x01\xff\0\xe0"
        photo = b"\xff\xd8" + app * 2 + scan + b"\xff\xfe\0\x05abc" + scan + b"\xff\xd9"
        (self.root / source).write_bytes(photo)
        preview = server.preserve_metadata(source, output)
        self.assertNotIn("Exif", str(preview))
        (self.root / source).write_bytes(photo.replace(b"abc", b"xyz"))
        self.assertEqual(server.preserve_metadata(source, output, False, preview["preview_token"])["code"], "conflict")
        (self.root / source).write_bytes(photo)
        result = self.apply(server.preserve_metadata, source=source, destination=output)
        self.assertTrue(result["verified"])
        self.assertEqual(server.preserve_metadata(source, output)["code"], "conflict")
        self.assertEqual(server.verify_metadata_record(source, output)["record_sha256"], result["record_sha256"])
        content = json.loads((self.root / output).read_bytes())
        self.assertEqual([row[0] for row in content["blocks"]], ["APP1", "APP1", "COM"])
        self.assertEqual(base64.b64decode(content["blocks"][0][-1]), app)
        content["blocks"].pop(0)
        (self.root / output).write_text(json.dumps(content))
        self.assertEqual(server.verify_metadata_record(source, output)["code"], "readback_mismatch")
        (self.root / source).write_bytes(photo + b"other media")
        self.assertEqual(server.preserve_metadata(source, "other.metadata.json")["code"], "unsupported_format")

    def test_existing_closed_marker_ledger(self):
        photo = b"\xff\xd8" + b"\xff\xe1\0\x08Exif\0\0" * 2 + b"\xff\xda\0\x02\x01\xff\xd9"
        (self.root / "source.jpg").write_bytes(photo)
        sha = hashlib.sha256(photo).hexdigest()
        ledger = self.root / "record.sqlite"

        def write(entries):
            db = sqlite3.connect(ledger)
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS metadata(sha text,seq integer,marker text,payload blob)")
                db.execute("DELETE FROM metadata")
                db.executemany("INSERT INTO metadata VALUES(?,?,?,?)", entries)
            db.close()

        def verify():
            return server.verify_metadata_record("source.jpg", ledger.name)

        valid = [(sha, i, "APP1", b"Exif\0\0") for i in range(2)]
        write(valid)
        self.assertTrue(verify()["verified"])
        for entries in (valid[:1], valid + valid[:1], valid[:1] + [(sha, 1, "APP1", b"Exif\0x")],
                        valid[:1] + [(sha, 2, "APP1", b"Exif\0\0")], []):
            write(entries)
            self.assertEqual(verify()["code"], "readback_mismatch")
        (self.root / "record.sqlite-wal").touch()
        self.assertEqual(verify()["code"], "conflict")

    def test_tiff_non_strip_bytes(self):
        for sig, order in ((b"II", "<"), (b"MM", ">")):
            prefix = sig + struct.pack(order + "HIH", 42, 8, 4)
            prefix += b"".join(struct.pack(order + "HHII", tag, 4, 1, value)
                               for tag, value in [(256, 1), (257, 1), (273, 62), (279, 1)])
            prefix += bytes(4)
            source = self.root / "photo.tif"
            source.write_bytes(prefix + b"\x93tail")
            name = sig.decode() + ".metadata.json"
            self.apply(server.preserve_metadata, source=source.name, destination=name)
            blocks = json.loads((self.root / name).read_bytes())["blocks"]
            self.assertEqual([base64.b64decode(i[2]) for i in blocks], [prefix, b"tail"])
            source.write_bytes(prefix[:-4] + struct.pack(order + "I", 63) + b"\x93tail")
            self.assertEqual(server.preserve_metadata(source.name, "bad.metadata.json")["code"], "unsupported_format")

    def test_static_gif_and_video(self):
        frame = b",\0\0\0\0\1\0\1\0\0\2\2D\1\0"
        header = b"GIF89a\1\0\1\0\0\0\0!\xfe\3abc\0"
        (self.root / "still.gif").write_bytes(header + frame + b";")
        self.apply(server.preserve_metadata, source="still.gif", destination="still.metadata.json")
        (self.root / "animation.gif").write_bytes(header + frame * 2 + b";")
        self.assertEqual(server.preserve_metadata("animation.gif", "other.metadata.json")["status"], "error")
        shutil.copyfile(FIXTURES / "video.mp4", self.root / "clip.mp4")
        self.apply(server.preserve_metadata, source="clip.mp4", destination="clip.metadata.json")
        blocks = json.loads((self.root / "clip.metadata.json").read_bytes())["blocks"]
        self.assertIn(b"moov".hex(), [item[0] for item in blocks])
        self.assertNotIn(b"mdat".hex(), [item[0] for item in blocks])

    def test_webp_label(self):
        for label in ("Extended WEBP (lossless)", "WEBP (lossless)"):
            response = json.dumps([{"File:FileType": label}])
            with patch.object(native, "exiftool", return_value=(response, "")):
                self.assertEqual(native.query(self.root / "file.webp", "WEBP", ()), {})
