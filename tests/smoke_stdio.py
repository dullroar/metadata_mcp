"""Verify tool discovery and real native calls over MCP stdio."""

import asyncio
import base64
import json
import struct
import sys
import zlib
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# The entry point runs this file as a script from the repository root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_tool_contract import TOOLS


async def call(session, name, **arguments):
    result = await session.call_tool(name, arguments)
    if result.isError:
        raise AssertionError(f"{name} failed: {result.content}")
    if result.structuredContent is not None:
        return result.structuredContent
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

        params = StdioServerParameters(
            command=sys.executable, args=[str(server)],
            env={"METADATA_INPUT_ROOT": tmp, "METADATA_OUTPUT_ROOT": tmp},
        )
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=30)) as session:
                await session.initialize()
                catalog = await session.list_tools()
                assert {tool.name for tool in catalog.tools} == TOOLS
                assert all(tool.inputSchema.get("additionalProperties") is False for tool in catalog.tools)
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
                location = await call(session, "read_metadata", path="geo.jpg", fields=["location"])
                assert location["fields"]["location"]["status"] == "present", location
                assert all("value" not in item for item in location["fields"]["location"]["observations"]), location
                await apply_preview(
                    session, "strip_metadata", source="geo.jpg", destination="share.jpg",
                    profile="photo_location_and_serials",
                )
                stripped = await call(session, "read_metadata", path="share.jpg", fields=["location"])
                assert stripped["fields"]["location"]["status"] == "missing", stripped
                await apply_preview(
                    session, "strip_metadata", source="share.jpg", destination="clean.jpg",
                    profile="photo_location_and_serials",
                )

    print("MCP stdio checks passed for discovery, rejection, Pandoc, ExifTool and PNG/JPEG read-back.")


async def apply_preview(session, name, **arguments):
    preview = await call(session, name, **arguments)
    assert preview["status"] == "preview", preview
    applied = await call(session, name, **arguments, preview=False, expected_preview=preview["preview_token"])
    assert applied["status"] == "ok", applied


if __name__ == "__main__":
    asyncio.run(main())
