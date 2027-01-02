"""Exercise sample relocation with small, synthetic ISO box layouts."""
import os
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
from time import monotonic
from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace

import mcp_fs_policy as fs
from mcp_tools.movie_transfer import (Movie, box, make_table, movies, parse, presentation,
                                      transfer, handler, unregistered, prefixes)
from mcp_tools.boundary import BoundaryError
from mcp_tools.native import track_projection


def sample(codec, payload, *, count=3):
    source = codec == b"avc1"
    brand = box(b"ftyp", b"isom"+bytes(4)+b"isom")
    data = box(b"mdat", payload)
    config = box(b"avcC" if source else b"hvcC", bytes(4)+b"\x03" if source else bytes(21)+b"\x03\0")
    desc = box(codec, bytes(78)+config+(bytes(4) if source else b""))
    table = (box(b"stsd", pack(">II", 0, 1)+desc)
             + make_table(b"stts", "II", [(count, 10)])
             + make_table(b"stsc", "III", [(1, count, 1)])
             + box(b"stsz", pack(">III", 0, len(payload)//count, count))
             + make_table(b"stco", "I", [(len(brand)+8,)]))
    if source:
        table += make_table(b"ctts", "II", [(1, 20), (1, 0), (1, 10)])
    media = box(b"hdlr", bytes(8)+b"vide") + box(b"minf", box(b"stbl", table))
    track = box(b"trak", box(b"mdia", media)+box(b"uuid", bytes(16)+b"opaque"))
    return brand+data+box(b"moov", track+box(b"udta", b"date"))


class Transfer(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, METADATA_INPUT_ROOT=str(self.root),
                                     METADATA_OUTPUT_ROOT=str(self.root)))
        self.enterContext(fs.scope())
        self.original = sample(b"avc1", (pack(">I", 8)+b"\x65"+bytes(7))*3)
        self.stage = sample(b"hvc1", b"xyz"*2)
        (self.root/"input.mov").write_bytes(self.original)
        (self.root/"stage.mp4").write_bytes(self.stage)
        self.args = ("input.mov", "stage.mp4", "review.mp4")

    def test_opaque_bytes_and_presentation(self):
        plan = transfer(*self.args, True, None)
        self.assertEqual(len(plan["private_boxes"]), 1)
        final = self.root/"review.mp4"
        self.assertFalse(final.exists())
        receipt = transfer(*self.args, False, plan["preview_token"])
        self.assertFalse(receipt["retire_allowed"])
        self.assertEqual(receipt["context"], receipt["verified_context"])
        self.assertEqual(receipt["context"]["vendor"]["count"], 1)
        self.assertEqual(receipt["context"]["handler"]["count"], 1)
        with final.open("rb") as f:
            out = Movie(f, monotonic()+30)
            self.assertEqual(presentation(out)[1], [10, 20, 30])
            self.assertEqual(out.codec, b"hvc1")
            f.seek(out.start)
            self.assertEqual(f.read(out.stop-out.start), b"xyz"*2)
        self.assertIn(b"opaque", final.read_bytes())
        with self.assertRaises(BoundaryError):
            transfer(*self.args, False, plan["preview_token"])
        self.assertEqual((self.root/"input.mov").read_bytes(), self.original)

    def test_reference_handler_cannot_override_media_kind(self):
        tags = {"Track1:HandlerType":"vide", "Track1:Copy1:HandlerType":"alis",
                "Track2:HandlerType":"soun"}
        self.assertEqual(track_projection(tags,["vide","soun"]), {"Track1":"vide","Track2":"soun"})
        self.assertFalse(track_projection(tags,["soun","vide"]))
        tags["Track1:Copy1:HandlerType"] = "meta"
        self.assertFalse(track_projection(tags,["vide","soun"]))

    def test_binding_and_missing_frame(self):
        token = transfer(*self.args, True, None)["preview_token"]
        (self.root/"stage.mp4").write_bytes(sample(b"hvc1", b"uvw"*2))
        with self.assertRaises(movies.MovieError) as error:
            transfer(*self.args, False, token)
        self.assertEqual(error.exception.reason, "preview_mismatch")
        (self.root/"stage.mp4").write_bytes(sample(b"hvc1", b"uvw"*2, count=2))
        with self.assertRaises(movies.MovieError) as error:
            transfer(*self.args, True, None)
        self.assertEqual(error.exception.reason, "frame_count")
        self.assertFalse((self.root/"review.mp4").exists())

    def test_padding_only_for_quicktime_sample_descriptions(self):
        self.assertEqual(parse(bytes(4), quicktime=True), [])
        with self.assertRaises(movies.MovieError):
            parse(bytes(4))
        with self.assertRaises(movies.MovieError):
            parse(bytes(8), quicktime=True)

    def test_negative_version_zero_offset_requires_exact_quicktime_grid(self):
        def layout(last, quicktime=True):
            video = parse(make_table(b"stts", "II", [(3,20)]) +
                          make_table(b"ctts", "Ii", [(1,0),(1,20),(1,last)]) + box(b"cslg",bytes(24)))
            return SimpleNamespace(video=video, sizes=[1]*3, qt=quicktime)
        src = layout(-20)
        self.assertEqual(presentation(src), ([0,20,40], [0,40,20]))
        self.assertTrue(src.signed_legacy)
        for invalid in (layout(-20,False),layout(-21)):
            with self.assertRaises(movies.MovieError) as exc:
                presentation(invalid)
            self.assertEqual(exc.exception.reason, "ambiguous_ctts")

    def test_name_translation_only_for_length_prefixed_quicktime(self):
        value = bytes(24)+b"\x03Cam"
        self.assertEqual(handler(value,True), bytes(24)+b"Cam\0")
        self.assertEqual(handler(value,False), value)
        with self.assertRaises(movies.MovieError):
            handler(bytes(24)+b"\x03C\0m",True)

    def test_supplemental_data_follows_presentation_order(self):
        body = b"\x05\x10"+b"u"*16+b"\x80"
        self.assertTrue(unregistered(body))
        self.assertFalse(unregistered(body[:-1]))
        self.assertFalse(unregistered(b"\x01"+body[1:]))
        nal = pack(">I",len(body)+1)+b"\x06"+body
        video = pack(">I",1)+b"\x65"
        other = pack(">I",len(nal)+1)+b"\x65"+bytes(len(nal))
        p = self.root/"test.mp4"
        p.write_bytes(sample(b"avc1",nal+video+other+other))
        with p.open("rb") as source, (self.root/"stage.mp4").open("rb") as stage:
            limit = monotonic()+20
            result = prefixes(Movie(source,limit),Movie(stage,limit),limit)
        self.assertEqual(result, {1:pack(">I",len(body)+2)+b"\x4e\x01"+body})
