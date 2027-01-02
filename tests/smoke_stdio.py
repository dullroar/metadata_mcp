"""Verify tool discovery and real native calls over MCP stdio."""

import asyncio
import base64
import csv
import json
import shutil
import subprocess
import struct
import sys
import zlib
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mutagen.apev2 import APEv2

# The entry point runs this file as a script from the repository root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_tool_contract import TOOLS


async def call(session, name, **arguments):
    result = await session.call_tool(name, arguments)
    if result.is_error:
        raise AssertionError(f"{name} failed: {result.content}")
    if result.structured_content is not None:
        return result.structured_content
    if len(result.content) == 1 and result.content[0].type == "text":
        return json.loads(result.content[0].text)
    raise AssertionError(f"{name} did not return metadata: {result.content}")


def png_chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png_fixture():
    pixels = b"\x00\x20\x40\x60" * 2
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 2, 8, 2, 0, 0, 0))
        + png_chunk(b"IDAT", zlib.compress(pixels))
        + png_chunk(b"IEND", b"")
    )


def png_pixels(data):
    offset = 8
    compressed = bytearray()
    while offset < len(data):
        size, kind = struct.unpack_from(">I4s", data, offset)
        if kind == b"IDAT":
            compressed.extend(data[offset + 8:offset + 8 + size])
        offset += size + 12
    return zlib.decompress(compressed)


def pdf_fixture():
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] /Contents 4 0 R >>",
        b"<< /Length 4 >>\nstream\nq Q\nendstream",
    )
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, item in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{number} 0 obj\n".encode() + item + b"\nendobj\n")
    xref = len(data)
    data.extend(b"xref\n0 5\n0000000000 65535 f \n")
    for offset in offsets:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(data)


async def main():
    server = Path(__file__).resolve().parents[1] / "server.py"
    with TemporaryDirectory(prefix="metadata-mcp-smoke-") as tmp:
        root = Path(tmp)
        (root / "example.md").write_text(
            "---\ntitle: Pandoc fixture\n---\n\n# Example\n", encoding="utf-8",
        )
        (root / "example.html").write_text(
            "<!doctype html><html><head><title>ExifTool fixture</title></head></html>\n", encoding="utf-8",
        )
        original = png_fixture()
        (root / "original.png").write_bytes(original)
        # Synthetic 16 by 16 blue JPEG generated with FFmpeg's color source.
        (root / "sample.jpg").write_bytes(base64.b64decode(
            "/9j/4AAQSkZJRgABAgAAAQABAAD//gAQTGF2YzYwLjMxLjEwMgD/2wBDAAgEBAQEBAUFBQUFBQYG"
            "BgYGBgYGBgYGBgYHBwcICAgHBwcGBgcHCAgICAkJCQgICAgJCQoKCgwMCwsODg4RERT/xABMAAEB"
            "AAAAAAAAAAAAAAAAAAAABwEBAQAAAAAAAAAAAAAAAAAABQcQAQAAAAAAAAAAAAAAAAAAAAARAQAA"
            "AAAAAAAAAAAAAAAAAAD/wAARCAAQABADASIAAhEAAxEA/9oADAMBAAIRAxEAPwCOAL+Lf//Z"
        ))

        cache = root / "cities.txt"
        cache.write_text("1\tTest City\tTest City\t\t1.25\t-2.5\tP\tPPL\tXX\t\t\t\t\t\t1\t\t0\tUTC\t2026-01-01\n",
                         encoding="utf-8")
        params = StdioServerParameters(
            command=sys.executable, args=[str(server)],
            env={"METADATA_INPUT_ROOT": tmp, "METADATA_OUTPUT_ROOT": tmp, "METADATA_GEONAMES_FILE": str(cache)},
        )
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer, read_timeout_seconds=30) as session:
                info = await session.initialize()
                assert info.server_info.version, "Missing implementation version"
                catalog = await session.list_tools()
                assert {tool.name for tool in catalog.tools} == TOOLS
                assert all(tool.input_schema.get("additionalProperties") is False for tool in catalog.tools)
                roots = await call(session, "list_roots")
                assert tmp in str(roots), roots
                (root / "scoped").mkdir()
                (root / "scoped" / "input.txt").write_bytes(b"scoped")
                inspected = await call(session, "inspect_file", input_root=str(root / "scoped"), path="input.txt")
                assert inspected["filesystem"]["size_bytes"] == 6, inspected
                ranking = dict(directory="scoped", destination="folders.json", explorer=True)
                draft = await call(session, "largest_files", **ranking)
                applied = await call(session, "largest_files", preview=False,
                                     expected_preview=draft["preview_token"], **ranking)
                manifest = (root / "folders.json").read_bytes()
                assert applied["manifest_sha256"] == sha256(manifest).hexdigest()
                assert json.loads(manifest)["rows"][0]["folder"] == "."
                caps = await call(session, "capabilities")
                assert caps["inspect_file"]["content_bytes"] == 64 * 1024**2, caps
                with (Path(tmp) / "index.bin").open("wb") as stream:
                    stream.truncate(299_212_800)
                large = await call(session, "inspect_file", path="index.bin")
                assert large["filesystem"]["size_bytes"] == 299_212_800, large
                assert large["git"]["reason"] == "limit_exceeded", large
                invalid = await call(session, "read_metadata", path="example.html", recursive=True)
                assert invalid["code"] == "invalid_argument", invalid

                document = await call(session, "read_document_attributes", path="example.md")
                assert document.get("status") == "ok" and document["attributes"]["title"] == "Pandoc fixture", document
                embedded = await call(session, "read_metadata", path="example.html", fields=["title"])
                assert embedded["fields"]["title"]["observations"][0]["value"] == "ExifTool fixture", embedded
                inspected = await call(session, "inspect_file", path="original.png")
                assert inspected["content_type"]["mime_type"] == "image/png", inspected

                patch = {"source": "original.png", "destination": "review.png", "copyright": "Sample notice"}
                preview = await call(session, "set_copyright", **patch)
                assert preview["status"] == "preview" and not (root / "review.png").exists(), preview
                applied = await call(session, "set_copyright", **patch, preview=False, expected_preview=preview["preview_token"])
                assert applied["status"] == "ok", applied
                derivative = await call(session, "read_metadata", path="review.png", fields=["copyright", "width", "height"])
                assert derivative["fields"]["copyright"]["observations"][0]["value"] == "Sample notice", derivative
                assert derivative["fields"]["width"]["observations"][0]["value"] == 1, derivative
                assert derivative["fields"]["height"]["observations"][0]["value"] == 2, derivative
                assert (root / "original.png").read_bytes() == original
                assert png_pixels((root / "review.png").read_bytes()) == png_pixels(original)

                gps = {
                    "source": "sample.jpg", "destination": "geo.jpg",
                    "latitude": 1.25, "longitude": -2.5, "altitude": -3.5,
                }
                await apply_preview(session, "set_gps", **gps)
                source = [{"path": "geo.jpg", "source_id": "synthetic"}]
                default = await call(session, "read_date_manifest", records=source)
                assert "place" not in default["results"][0], default
                result = await call(session, "read_date_manifest", records=source, include_place=True)
                place = result["results"][0]["place"]
                assert place == {"status": "approximate", "geoname_id": "1", "label": "Test City",
                                 "country": "XX", "timezone": "UTC"}, result
                assert not any(s in json.dumps(result) for s in ("GPS", "Latitude", "Longitude", "1.25", "-2.5")), result
                location = await call(session, "read_metadata", path="geo.jpg", fields=["location"])
                assert location["fields"]["location"]["status"] == "present", location
                assert all("value" not in item for item in location["fields"]["location"]["observations"]), location
                await apply_preview(
                    session, "strip_metadata", source="geo.jpg", destination="share.jpg",
                    profile="photo_location_and_serials",
                )
                search = await call(session, "search_landmarks", references=source, candidates=[
                    {"source_id": "copy", "path": "geo.jpg"}, {"source_id": "clean", "path": "share.jpg"},
                ])
                assert search["unknown_position"] == ["clean"], search
                assert search["results"][0]["nearest_reference_id"] == "synthetic", search
                assert search["results"][0]["repeated_position"], search
                assert not any(s in json.dumps(search) for s in ("GPS", ".jpg", "1.25", "-2.5")), search
                stripped = await call(session, "read_metadata", path="share.jpg", fields=["location"])
                assert stripped["fields"]["location"]["status"] == "missing", stripped
                await apply_preview(
                    session, "strip_metadata", source="share.jpg", destination="clean.jpg",
                    profile="photo_location_and_serials",
                )

                await check_photo_warnings(root, session)
                await check_core_workflows(root, session)
                await check_copy_and_manifest(root, session)
                await check_privacy_and_gps(root, session)
                await check_inconsistency_and_dates(root, session)
                await check_document_inventory(root, session)

    print("MCP stdio checks passed for discovery, rejection, core and expanded workflows, and native read-back.")


async def check_photo_warnings(root, session):
    jpeg = (root / "sample.jpg").read_bytes()
    # Declare two ICC chunks but include only the first.
    minor = jpeg[:2] + b"\xff\xe2\x00\x12ICC_PROFILE\0\x01\x02ab" + jpeg[2:]
    records = []
    for name, contents in (("café 日.jpg", jpeg), ("minor.jpg", minor), ("broken.jpg", jpeg[:30])):
        (root / name).write_bytes(contents)
        records.append(dict(source_id=str(len(records)), path=name))
    selected = dict(records[0], selection=dict(origin="library", sha256=sha256(jpeg).hexdigest(), picked=True))
    manifest = await call(session, "read_burst_manifest", records=[selected, *records[1:]])
    clean, warned, broken = manifest["results"]
    assert clean["status"] == "ok" and clean["picks"] == {"library": True}
    pairs = [dict(left=records[0], right=r) for r in records[1:]]
    page = await call(session, "compare_photo_metadata", pairs=pairs)
    for row, pair, code in zip((warned, broken), page["results"], ("embedded_minor", "embedded_structure"), strict=True):
        assert pair["left"]["status"] == "ok" and not pair["removal_authorized"]
        assert row["status"] == pair["right"]["status"] == "incomplete"
        assert "native_warning" in row["reasons"] and "native_warning" in pair["reasons"]
        assert row["diagnostics"] == pair["right"]["diagnostics"] == [
            dict(source="embedded", code=code, affects=["tag_coverage", "selection"])]
    for token in ("ICC_PROFILE", "JPEG format error", "café", "minor.jpg", "broken.jpg"):
        assert token not in str((manifest, page))


async def check_core_workflows(root, session):
    assets = root / "exports"
    assets.mkdir()
    for name in ("blank.jpg", "conflict.jpg", "iptc.jpg", "native.jpg"):
        shutil.copyfile(root / "sample.jpg", assets / name)
    a = {"source_id": "one", "path": "exports/blank.jpg"}
    b = {"source_id": "two", "path": "exports/native.jpg"}
    burst = await call(session, "read_burst_manifest", records=[a, b], limit=1)
    assert burst["next_offset"] == 1 and burst["results"][0]["format"] == "JPEG"
    pair = await call(session, "compare_photo_metadata", pairs=[{"left": a, "right": b}])
    assert pair["results"][0]["differences"] == [] and pair["results"][0]["left"]["status"] == "ok"
    fixtures = Path(__file__).with_name("fixtures")
    shutil.copyfile(fixtures / "tone.mp3", assets / "tune.mp3")
    ape = APEv2()
    ape["Copyright"] = "APE notice"
    ape.save(assets / "tune.mp3")
    (assets / "lost.jpg").write_text("The content has the wrong signature.", encoding="utf-8")
    (assets / "unknown.dat").write_bytes(b"unmapped")
    (assets / "blocked.docx").write_bytes(b"PK\x03\x04")
    (assets / "empty.md").write_text('---\ncopyright: " " \n---\n\nBody.\n', encoding="utf-8")
    (assets / "duplicate.md").write_text(
        "---\ncopyright: Earlier\ncopyright: Later\n---\n\nBody.\n", encoding="utf-8",
    )
    (assets / "web.html").write_text(
        '<!doctype html><html><head><meta name="copyright" content="One">'
        '<meta name="copyright" content="Two"></head><body>Body.</body></html>\n',
        encoding="utf-8",
    )
    nested = assets / "nested"
    nested.mkdir()
    (nested / "missing.md").write_text("Body only.\n", encoding="utf-8")
    (nested / "numeric.md").write_text("---\ncopyright: 123\n---\n\nBody.\n", encoding="utf-8-sig")

    def native_edit(name, *tags):
        subprocess.run(["exiftool", "-overwrite_original", *tags, str(assets / name)],
                       check=True, capture_output=True)

    native_edit("conflict.jpg", "-IFD0:Copyright=Notice A", "-IPTC:CopyrightNotice=Notice B",
                "-XMP-dc:Rights-fr=Avis", "-XMP-dc:Rights-x-default=Notice A")
    native_edit("iptc.jpg", "-IPTC:CopyrightNotice=IPTC notice")
    native_edit("native.jpg", "-IFD0:Copyright==2+3", "-IPTC:Caption-Abstract=Example")
    change = await call(session, "compare_photo_metadata", pairs=[{"left": a, "right": b}])
    assert {"field": "IPTC:Caption-Abstract", "category": "authored", "presence": "right"} in (
        change["results"][0]["differences"])

    missing = await call(session, "find_missing_metadata", directory="exports", depth=1)
    statuses = missing["paths_by_status"]
    assert statuses == {
        "missing": ["exports/blank.jpg", "exports/empty.md", "exports/nested/missing.md",
                    "exports/nested/numeric.md"],
        "incomplete": ["exports/blocked.docx", "exports/duplicate.md"],
        "conflicting": ["exports/conflict.jpg", "exports/web.html"],
        "present": ["exports/iptc.jpg", "exports/native.jpg", "exports/tune.mp3"],
        "unreadable": ["exports/lost.jpg"],
        "unsupported": ["exports/unknown.dat"],
    }, missing
    assert [row["path"] for row in missing["files"]] == sorted(row["path"] for row in missing["files"])
    jpeg_conflict = next(row for row in missing["files"] if row["path"] == "exports/conflict.jpg")
    assert jpeg_conflict["present"], jpeg_conflict
    assert {"IFD0", "IPTC", "XMP-dc"} == {item["native_group"] for item in jpeg_conflict["observations"]}
    assert "Rights-fr" in {item["native_field"] for item in jpeg_conflict["observations"]}
    assert all("original_type" in item for item in jpeg_conflict["observations"])
    assert (await call(session, "find_missing_metadata", directory="exports/blank.jpg"))["code"] == "invalid_argument"

    audit = await call(session, "audit_metadata", directory="exports", fields=["copyright", "creator"], depth=1)
    assert audit["counts"]["copyright"]["missing"] == 4, audit
    assert audit["counts"]["copyright"]["with_values"] == 6, audit
    assert audit["by_format"]["JPEG"]["copyright"]["conflicting"] == 1, audit
    assert (await call(session, "audit_metadata", directory="exports", fields=["title", "title"]))["code"] == "invalid_argument"
    comparison = await call(session, "compare_metadata", left="exports/blank.jpg",
                            right="exports/conflict.jpg", fields=["copyright"])
    difference = comparison["differences"]["copyright"]
    assert difference["canonical_changed"] and difference["before"]["status"] == "missing", comparison
    assert difference["after"]["status"] == "conflicting" and "container_offsets" in comparison["ignored"], comparison
    reverse = await call(session, "compare_metadata", left="exports/blank.jpg", right="exports/lost.jpg")
    assert reverse["code"] == "unreadable", reverse

    request = {"directory": "exports", "destination": "review.csv", "fields": ["copyright"], "depth": 1}
    old = await call(session, "export_metadata_csv", **request)
    assert old["status"] == "preview" and not (root / "review.csv").exists(), old
    native_edit("iptc.jpg", "-IPTC:CopyrightNotice=New notice")
    stale = await call(session, "export_metadata_csv", **request, preview=False, expected_preview=old["preview_token"])
    assert stale["code"] == "conflict" and not (root / "review.csv").exists(), stale
    await apply_preview(session, "export_metadata_csv", **request)
    with (root / "review.csv").open(encoding="utf-8", newline="") as stream:
        table = csv.DictReader(stream)
        assert table.fieldnames == [
            "path", "format", "field", "status", "backend", "native_group", "native_field", "original_type", "value",
        ]
        rows = list(table)
    formula = next(row for row in rows if row["path"] == "exports/native.jpg")
    assert formula["value"] == "'=2+3" and formula["native_group"] == "IFD0", formula
    assert next(row for row in rows if row["path"] == "exports/lost.jpg")["status"] == "unreadable"
    assert (await call(session, "export_metadata_csv", **request))["code"] == "conflict"

    scoped = await apply_preview(
        session, "set_copyright", source="exports/conflict.jpg", destination="resolved.jpg",
        copyright="New default notice",
    )
    after = scoped["after"]["copyright"]
    assert after["status"] == "conflicting", scoped
    assert {item["native_field"]: item["value"] for item in after["observations"]} == {
        "Copyright": "Notice A", "CopyrightNotice": "Notice B", "Rights": "New default notice",
        "Rights-fr": "Avis",
    }, scoped

    bad = await call(session, "read_metadata", path="exports/unknown.dat")
    assert bad["code"] == "unsupported_format", bad
    bad = await call(session, "read_document_attributes", path="original.png")
    assert bad["code"] == "unsupported_format", bad
    bad = await call(session, "inspect_file", path="../sample.jpg")
    assert bad["code"] == "invalid_argument", bad
    bad = await call(session, "set_copyright", source="exports/tune.mp3", destination="blocked.mp3", copyright="Notice")
    assert bad["code"] == "unsupported_format", bad
    (root / "many.md").write_text("---\nauthor: [One, Two]\n---\n\nBody\n", encoding="utf-8")
    bad = await call(session, "set_author", source="many.md", destination="blocked.md", author="Creator")
    assert bad["code"] == "unsupported_field", bad
    (root / "many.html").write_text('<html><head><meta name="description" content="One">'
                                    '<meta name="description" content="Two"></head></html>', encoding="utf-8")
    bad = await call(session, "set_description", source="many.html", destination="blocked.html", description="Caption")
    assert bad["code"] == "unsupported_field", bad
    await apply_preview(session, "set_author", source="example.md", destination="author.md", author="Creator")
    await apply_preview(session, "set_description", source="example.html", destination="description.html",
                        description="Caption")
    copied = await apply_preview(session, "copy_metadata", donor="author.md", source="description.html",
                                 destination="site.html", fields=["title", "creator"])
    assert copied["after"]["creator"]["status"] == "present", copied
    report = await call(session, "compare_metadata", left="author.md", right="site.html", fields=["title", "creator"])
    assert report["validation"] == {"title": "matches", "creator": "matches"}, report
    record = await apply_preview(session, "preserve_metadata", source="original.png",
                                 destination="sample.metadata.json")
    proof = await call(session, "verify_metadata_record", source="original.png", record="sample.metadata.json")
    assert proof["verified"] and proof["record_sha256"] == record["record_sha256"]
    assert (await call(session, "inventory_suffixes", directory="exports"))["suffixes"][".mp3"]["files"] == 1
    bad = await call(session, "write_metadata", source="original.png", destination="blocked.jpg",
                     operations=[{"op": "set", "field": "title", "value": "Title"}])
    assert bad["code"] == "invalid_argument", bad

    for name in ("tone.mp3", "tone.ogg", "tone.opus", "tone.flac"):
        shutil.copyfile(fixtures / name, root / name)
        baseline = (root / name).read_bytes()
        before = await call(session, "read_metadata", path=name, fields=["duration"])
        output = "review-" + name
        await apply_preview(session, "set_author", source=name, destination=output, author="Sample creator")
        after = await call(session, "read_metadata", path=output, fields=["creator", "duration"])
        assert after["fields"]["creator"]["observations"][0]["value"] == ["Sample creator"], after
        assert after["fields"]["duration"] == before["fields"]["duration"], after
        assert 0.10 < after["fields"]["duration"]["observations"][0]["value"] < 0.2, after
        assert (root / name).read_bytes() == baseline

    for name, property_name, measured in (
        ("image.tif", "width", 16), ("image.webp", "width", 16),
        ("video.mp4", "width", 16), ("page.pdf", "page_count", 1),
    ):
        baseline = pdf_fixture() if name == "page.pdf" else (fixtures / name).read_bytes()
        (root / name).write_bytes(baseline)
        output = "review-" + name
        patch = {"source": name, "destination": output, "operations": [
            {"op": "set", "field": "copyright", "value": "Sample notice"},
            {"op": "set", "field": "title", "value": "Sample title"},
        ]}
        change = await apply_preview(session, "write_metadata", **patch)
        assert change["after"]["copyright"]["status"] == "present", change
        after = await call(session, "read_metadata", path=output, fields=["copyright", "title", property_name])
        assert after["fields"][property_name]["observations"][0]["value"] == measured, after
        if name == "video.mp4":
            limits = (await call(session, "capabilities"))["movie_metadata"]
            assert limits["field_source_bytes"] > limits["record_source_bytes"] > (1 << 30)
            assert after["movie"]["issues"] == [] and after["movie"]["in_band"] == "not_scanned"
            await apply_preview(session, "preserve_metadata", source=output, destination="movie.metadata.json")
            proof = await call(session, "verify_metadata_record", source=output, record="movie.metadata.json")
            assert proof["verified"] and proof["source_bytes"] == after["source_bytes"]
            assert proof["source_sha256"] == after["source_sha256"]
        assert (root / name).read_bytes() == baseline
    change = await apply_preview(
        session, "set_description", source="original.png", destination="caption.png", description="Sample caption",
    )
    assert change["after"]["description"]["observations"][0]["value"] == "Sample caption", change
    assert png_pixels((root / "caption.png").read_bytes()) == png_pixels((root / "original.png").read_bytes())

    for name, data in (
        ("rights.md", b'---\r\ncopyright: Old notice # keep\r\n---\r\n\r\nKeep **body**.\r\n'),
        ("rights.html", b'<!doctype html><html><head><meta name="copyright" content="Old notice">'
                        b'</head><body><p>Keep body.</p></body></html>\n'),
    ):
        (root / name).write_bytes(data)
        output = "review-" + name
        changed = await apply_preview(session, "set_copyright", source=name, destination=output, copyright="A & B: *C*")
        assert changed["after"]["copyright"]["status"] == "present", changed
        updated = (root / output).read_bytes()
        new_scalar = updated[len(data.split(b"Old notice")[0]):-len(data.split(b"Old notice")[1])]
        assert new_scalar and updated.replace(new_scalar, b"Old notice", 1) == data
        assert (root / name).read_bytes() == data


def edit_fixture(path, *tags):
    subprocess.run(["exiftool", "-overwrite_original", *tags, str(path)], check=True, capture_output=True)


def native_tags(path, *tags):
    result = subprocess.run(["exiftool", "-j", "-G1", "-s", "-n", *tags, str(path)],
                            check=True, capture_output=True)
    return json.loads(result.stdout)[0]


async def check_copy_and_manifest(root, session):
    donor = root / "donor.jpg"
    source = root / "copy-source.webp"
    shutil.copyfile(root / "sample.jpg", donor)
    shutil.copyfile(Path(__file__).with_name("fixtures") / "image.webp", source)
    edit_fixture(donor, "-XMP-dc:Title=Fixture title", "-IFD0:Copyright=Fixture notice")
    original = source.read_bytes()
    request = {
        "donor": donor.name, "source": source.name, "destination": "copied.webp",
        "fields": ["title", "copyright"],
    }
    preview = await call(session, "copy_metadata", **request)
    assert preview["status"] == "preview" and not (root / "copied.webp").exists(), preview
    assert preview == await call(session, "copy_metadata", **request)
    edit_fixture(donor, "-IFD0:Model=Fixture model")
    stale = await call(session, "copy_metadata", **request, preview=False, expected_preview=preview["preview_token"])
    assert stale["code"] == "conflict" and not (root / "copied.webp").exists(), stale
    await apply_preview(session, "copy_metadata", **request)
    output = root / "copied.webp"
    tags = native_tags(output, "-XMP-dc:Title", "-XMP-dc:Rights", "-ImageWidth")
    assert tags["XMP-dc:Title"] == "Fixture title" and tags["XMP-dc:Rights"] == "Fixture notice", tags
    assert tags["RIFF:ImageWidth"] == 16 and source.read_bytes() == original, tags
    assert (await call(session, "copy_metadata", **request))["code"] == "conflict"
    request.update(overwrite="replace_expected", expected_destination_sha256=sha256(output.read_bytes()).hexdigest())
    edit_fixture(donor, "-XMP-dc:Title=Second fixture title")
    preview = await call(session, "copy_metadata", **request)
    edit_fixture(output, "-XMP-dc:Description=Concurrent change")
    changed = output.read_bytes()
    stale = await call(session, "copy_metadata", **request, preview=False, expected_preview=preview["preview_token"])
    assert stale["code"] == "conflict" and output.read_bytes() == changed, stale
    request["expected_destination_sha256"] = sha256(changed).hexdigest()
    await apply_preview(session, "copy_metadata", **request)
    assert native_tags(output, "-XMP-dc:Title")["XMP-dc:Title"] == "Second fixture title"
    edit_fixture(donor, "-XMP-dc:Rights=Different notice")
    bad = await call(session, "copy_metadata", donor=donor.name, source=source.name, destination="bad.webp",
                     fields=["copyright"])
    assert bad["code"] == "conflict" and not (root / "bad.webp").exists(), bad
    bad = await call(session, "copy_metadata", donor=donor.name, source=source.name, destination="bad.webp",
                     fields=["description"])
    assert bad["code"] == "conflict", bad

    records = [
        {"source": donor.name, "destination": "z-manifest.jpg",
         "operations": [{"op": "set", "field": "title", "value": "Manifest title"}]},
        {"source": source.name, "destination": "a-manifest.webp",
         "operations": [{"op": "set", "field": "copyright", "value": "Manifest notice"}]},
    ]
    preview = await call(session, "apply_metadata_manifest", records=records)
    assert preview["status"] == "preview" and preview == await call(session, "apply_metadata_manifest", records=records)
    assert [row["destination"] for row in preview["files"]] == [record["destination"] for record in records]
    assert all(not (root / record["destination"]).exists() for record in records), preview
    apply = [{**record, "expected_preview": row["preview_token"]} for record, row in zip(records, preview["files"])]
    edit_fixture(donor, "-IFD0:Model=Changed fixture model")
    result = await call(session, "apply_metadata_manifest", records=apply, preview=False)
    assert result["status"] == "incomplete" and result["counts"] == {"error": 1, "ok": 1}, result
    assert result["files"][0]["code"] == "conflict" and not (root / records[0]["destination"]).exists(), result
    assert native_tags(root / records[1]["destination"], "-XMP-dc:Rights")["XMP-dc:Rights"] == "Manifest notice"
    assert source.read_bytes() == original


async def check_privacy_and_gps(root, session):
    directory = root / "privacy"
    directory.mkdir()
    path = directory / "b-tagged.jpg"
    shutil.copyfile(root / "geo.jpg", path)
    (directory / "a-page.pdf").write_bytes(pdf_fixture())
    edit_fixture(path, "-IFD0:Copyright=Synthetic notice", "-ExifIFD:SerialNumber=FixtureSerial",
                 "-ExifIFD:LensSerialNumber=FixtureLens", "-XMP-aux:SerialNumber=FixtureAux",
                 "-XMP-aux:LensSerialNumber=FixtureAuxLens", "-XMP-exifEX:SerialNumber=FixtureBody",
                 "-XMP-exif:GPSLatitude=1.25N", "-XMP-exif:GPSLongitude=2.5W",
                 "-XMP-exif:GPSAltitude=3.5", "-XMP-exif:GPSAltitudeRef#=1")
    original = path.read_bytes()
    request = {"directory": "privacy"}
    audit = await call(session, "audit_sensitive_metadata", **request)
    assert audit == await call(session, "audit_sensitive_metadata", **request)
    assert [row["path"] for row in audit["files"]] == ["privacy/a-page.pdf", "privacy/b-tagged.jpg"], audit
    assert audit["files"][0]["status"] == "unsupported" and "JPEG" in audit["coverage"], audit
    for field in ("location", "device_identifier"):
        details = audit["files"][1]["fields"][field]
        assert details["status"] == "present" and all("value" not in item for item in details["observations"]), audit
    assert "FixtureSerial" not in json.dumps(audit), audit
    values = await call(session, "audit_sensitive_metadata", **request, include_values=True)
    details = values["files"][1]["fields"]
    assert any(item["value"] == "FixtureSerial" for item in details["device_identifier"]["observations"]), details
    assert any(item["value"] == -2.5 for item in details["location"]["observations"]), details
    edited = await apply_preview(
        session, "set_gps", source="privacy/b-tagged.jpg", destination="new-gps.jpg", latitude=-1, longitude=2,
    )
    assert "GPS:GPSAltitude" not in edited["verified_tags"], edited
    gps = native_tags(root / "new-gps.jpg", "-GPS:all")
    assert gps["GPS:GPSLatitude"] == 1 and gps["GPS:GPSLatitudeRef"] == "S", gps
    assert gps["GPS:GPSLongitude"] == 2 and gps["GPS:GPSLongitudeRef"] == "E", gps
    assert gps["GPS:GPSAltitude"] == 3.5 and gps["GPS:GPSAltitudeRef"] == 1, gps
    stripped = await apply_preview(
        session, "strip_metadata", source="privacy/b-tagged.jpg", destination="privacy/stripped.jpg",
        profile="photo_location_and_serials",
    )
    assert stripped["remaining_selected_tags"] == [] and "ExifIFD:SerialNumber" in stripped["checked_tags"], stripped
    audit = await call(session, "audit_sensitive_metadata", **request)
    assert audit["counts"]["location"]["missing"] == audit["counts"]["device_identifier"]["missing"] == 1, audit
    assert native_tags(directory / "stripped.jpg", "-IFD0:Copyright")["IFD0:Copyright"] == "Synthetic notice"
    # Compare the JPEG scan payload after its Start of Scan marker.
    for output in (root / "new-gps.jpg", directory / "stripped.jpg"):
        assert original.split(b"\xff\xda", 1)[1] == output.read_bytes().split(b"\xff\xda", 1)[1]
    assert path.read_bytes() == original


async def check_inconsistency_and_dates(root, session):
    directory = root / "dates"
    directory.mkdir()
    for name in ("match.jpg", "different.jpg", "unknown.jpg"):
        shutil.copyfile(root / "sample.jpg", directory / name)
    common = ("-ExifIFD:DateTimeOriginal=2026:01:02 00:04:05", "-ExifIFD:SubSecTimeOriginal=00120",
              "-IFD0:Copyright=Fixture notice")
    for name in ("match.jpg", "different.jpg"):
        edit_fixture(directory / name, *common, "-ExifIFD:OffsetTimeOriginal=+02:00")
    edit_fixture(directory / "match.jpg", "-XMP-exif:DateTimeOriginal=2026:01:01 22:04:05.0012Z")
    edit_fixture(directory / "different.jpg", "-XMP-exif:DateTimeOriginal=2026:01:01 23:04:05.0012Z")
    edit_fixture(directory / "unknown.jpg", *common)
    (directory / "owners.html").write_text(
        '<!doctype html><html><head><meta name="author" content="First fixture">'
        '<meta name="author" content="Second fixture"></head><body></body></html>\n', encoding="utf-8",
    )
    # MCP-14 preserves exact values and per-source failures.
    evidence = await call(session, "read_date_manifest", records=[
        {"path": "dates/match.jpg", "source_id": "asset-1"},
        {"path": "absent.jpg", "source_id": "asset-2"},
    ])
    good, bad = evidence["results"]
    assert good["source_id"] == "asset-1" and bad["status"] == "error", evidence
    raw = {item["source"]: item["raw"] for item in good["observations"]}
    assert raw["ExifIFD:OffsetTimeOriginal"] == "+02:00", evidence
    assert raw["ExifIFD:SubSecTimeOriginal"] == "00120", evidence
    # MCP-37 checks ExifTool numeric and zero-prefixed representations on disk.
    samples = []
    for digits in ("961", "004"):
        path = root / f"fraction-{digits}.jpg"
        shutil.copyfile(root / "sample.jpg", path)
        edit_fixture(path, common[0], f"-ExifIFD:SubSecTimeOriginal={digits}", "-IFD0:Model=Sample camera",
                     "-ExifIFD:OffsetTimeOriginal=+02:00")
        samples.append({"source_id": digits, "path": path.name})
    evidence = await call(session, "read_date_manifest", records=samples)
    for digits, row in zip(("961", "004"), evidence["results"], strict=True):
        fields = {v["source"]: v for v in row["observations"]}
        for tag in ("ExifIFD:DateTimeOriginal", "ExifIFD:OffsetTimeOriginal", "IFD0:Model",
                    "ExifIFD:SubSecTimeOriginal"):
            assert fields[tag]["status"] == "accepted", row
        fraction = fields["ExifIFD:SubSecTimeOriginal"]
        assert fraction["digits"] == digits and fraction["precision"] == 3, row
        assert str(fraction["raw"]) == digits, row
    request = {"directory": "dates", "fields": ["capture_date", "creator"]}
    audit = await call(session, "find_inconsistent_metadata", **request)
    assert audit == await call(session, "find_inconsistent_metadata", **request)
    rows = {row["path"]: row["fields"] for row in audit["files"]}
    assert rows["dates/different.jpg"]["capture_date"]["status"] == "conflicting", rows
    assert rows["dates/match.jpg"]["capture_date"]["status"] == "consistent", rows
    assert rows["dates/unknown.jpg"]["capture_date"]["status"] == "ambiguous", rows
    creators = rows["dates/owners.html"]["creator"]
    assert creators["status"] == "conflicting", creators
    assert {item["backend"] for item in creators["observations"]} == {"exiftool", "pandoc"}, creators

    original = (directory / "match.jpg").read_bytes()
    change = await apply_preview(session, "normalize_metadata_dates",
                                 source="dates/match.jpg", destination="utc.jpg")
    assert change["original"]["date"] == "2026:01:02 00:04:05", change
    assert change["original"]["offset"] == "+02:00", change
    assert change["normalized"] == {"date": "2026:01:01 22:04:05", "offset": "+00:00", "subseconds": "00120"}, change
    actual = native_tags(root / "utc.jpg", "-ExifIFD:DateTimeOriginal", "-ExifIFD:OffsetTimeOriginal",
                         "-ExifIFD:SubSecTimeOriginal", "-IFD0:Copyright")
    assert actual["ExifIFD:DateTimeOriginal"] == change["normalized"]["date"], actual
    assert actual["ExifIFD:OffsetTimeOriginal"] == "+00:00" and actual["ExifIFD:SubSecTimeOriginal"] == "00120", actual
    assert actual["IFD0:Copyright"] == "Fixture notice" and (directory / "match.jpg").read_bytes() == original, actual
    conflict = await call(session, "normalize_metadata_dates", source="dates/match.jpg", destination="bad-date.jpg",
                          source_offset="+03:00")
    assert conflict["code"] == "conflict", conflict
    request = {"source": "dates/unknown.jpg", "destination": "explicit.jpg"}
    bad = await call(session, "normalize_metadata_dates", **request)
    assert bad["code"] == "conflict" and not (root / "explicit.jpg").exists(), bad
    changed = await apply_preview(session, "normalize_metadata_dates", **request, source_offset="-01:00")
    assert changed["original"]["offset"] is None and changed["original"]["effective_offset"] == "-01:00", changed
    assert changed["normalized"]["date"] == "2026:01:02 01:04:05", changed


async def check_document_inventory(root, session):
    docs = root / "inventory"
    docs.mkdir()
    (docs / "z.md").write_text(
        "---\ntitle: Fixture title\nauthor: [Fixture A, Fixture B]\n---\n\nPrivate body marker.\n", encoding="utf-8",
    )
    (docs / "b.html").write_text(
        "<html><head><title>HTML fixture</title></head><body>Private body marker.</body></html>", encoding="utf-8",
    )
    (docs / "a.pdf").write_bytes(pdf_fixture())
    (docs / "large.md").write_text("---\ntitle: " + "a" * 1100 + "\n---\n", encoding="utf-8")
    request = {"directory": "inventory", "fields": ["title", "creator"]}
    report = await call(session, "inventory_document_metadata", **request)
    assert report == await call(session, "inventory_document_metadata", **request)
    pdf, html, large, markdown = report["files"]
    assert [row["path"] for row in report["files"]] == [
        "inventory/a.pdf", "inventory/b.html", "inventory/large.md", "inventory/z.md",
    ], report
    assert pdf["status"] == "unsupported" and large["code"] == "limit_exceeded", report
    assert html["source_format"] == "html" and html["attributes"]["title"] == "HTML fixture", html
    assert markdown["source_format"] == "markdown" and markdown["attributes"]["creator"] == ["Fixture A", "Fixture B"]
    assert "Private body marker" not in json.dumps(report), report

    for index in reversed(range(101)):
        (docs / f"extra{index:03}.dat").touch()
    limited = await call(session, "inventory_document_metadata", **request)
    assert limited["status"] == "incomplete" and limited["limits"] == ["file_count"], limited
    assert len(limited["files"]) == 100 and limited["unprocessed"][0] == "inventory/extra098.dat", limited


async def apply_preview(session, name, **arguments):
    preview = await call(session, name, **arguments)
    assert preview["status"] == "preview", preview
    applied = await call(session, name, **arguments, preview=False, expected_preview=preview["preview_token"])
    assert applied["status"] == "ok", applied
    return applied


if __name__ == "__main__":
    asyncio.run(main())
