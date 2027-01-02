"""Bind a private preview to a single new WebP. The host checks pixels and grants."""

import json
import re
import struct
import tempfile
from hashlib import sha256
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

import mcp_fs_policy as fs

from . import native, records, webp_inventory as reader
from .boundary import BoundaryError, MAX_FILE_BYTES, local_path, response_within_limit

POLICY = "webp-preserve-v1"
WRITER = {"id": "metadata_mcp.webp_transfer", "version": "1.0"}


class Tool(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$", max_length=64)
    version: str = Field(pattern=r"^[0-9a-zA-Z][0-9a-zA-Z.+_-]{0,127}$", max_length=128)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")).hexdigest()


def output_path(name, *, published=False):
    if (not isinstance(name, str) or Path(name).anchor or Path(name).as_posix() != name
            or name.startswith("~") or ".." in Path(name).parts or Path(name).suffix.lower() != ".webp"):
        raise BoundaryError("invalid_argument", "Use a new relative WebP path.")
    submitted, path = local_path(name, output=True, allow_existing=published)
    if submitted != path or (published and path.stat().st_nlink != 1):
        raise BoundaryError("conflict", "The private output path changed.")
    return path


def chunk(name, payload):
    return struct.pack("<4sI", name, len(payload)) + payload + bytes(len(payload) % 2)


def layout(stage, payloads, deadline):
    """Keep the complete VP8L chunk, including its original padding."""
    if stage.suffix.lower() != ".webp":
        raise BoundaryError("unsupported_format", "Use a lossless WebP stage.")
    with stage.open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise BoundaryError("limit_exceeded", "The stage exceeds the file limit.")
    inv = reader.Inventory()
    try:
        reader.read_webp(data, inv, deadline)
    except (ValueError, struct.error) as exc:
        raise BoundaryError("unsupported_format", "Invalid lossless WebP layout.") from exc
    if inv.exclusions or inv.payloads:
        raise BoundaryError("unsupported_format", "Use a static, untagged lossless stage.")

    # The reader permits only an optional 10-byte VP8X header before VP8L here.
    image = memoryview(data)[30 if data[12:16] == b"VP8X" else 12:]
    bits = int.from_bytes(image[9:13], "little")
    flags = (bits >> 28) << 4
    metadata = b""
    for key, name, flag in (("exif", b"EXIF", 8), ("xmp", b"XMP ", 4)):
        if key in payloads:
            flags |= flag
            metadata += chunk(name, payloads[key])
    canvas = (bits & 16383).to_bytes(3, "little") + ((bits >> 14) & 16383).to_bytes(3, "little")
    header = b"WEBP" + chunk(b"VP8X", bytes([flags, 0, 0, 0]) + canvas)
    size = len(header) + len(image) + len(metadata)
    if size + 8 > MAX_FILE_BYTES:
        raise BoundaryError("limit_exceeded", "The derivative exceeds the file limit.")
    return dict(size=len(data), sha256=sha256(data).hexdigest()), (
        struct.pack("<4sI", b"RIFF", size) + header, image, metadata,
    )


def check_copy(path, expected, inventory, metadata_reader, deadline):
    actual, observed, backend, _ = reader.snapshot(path, deadline, final=True, expected=expected["sha256"])
    if actual != expected or observed != inventory or backend != metadata_reader:
        raise BoundaryError("readback_mismatch", "Cannot confirm the full private transfer.")
    return actual


def transfer(source, staged, destination, record_sha256, encoder, pixel_reader,
             preview, expected_preview, preview_sha256, deadline):
    reader.budget(deadline)
    if type(preview) is not bool or (preview and (expected_preview is not None or preview_sha256 is not None)):
        raise BoundaryError("invalid_argument", "Do not send apply arguments with a preview.")
    hashes = [record_sha256] if preview else [record_sha256, expected_preview, preview_sha256]
    if not all(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) for value in hashes):
        raise BoundaryError("invalid_argument", "Supply the required private digests.")
    encoder = Tool.model_validate(encoder).model_dump()
    pixel_reader = Tool.model_validate(pixel_reader).model_dump()
    original, stage = reader.private_path(source), reader.private_path(staged)
    output = output_path(destination)
    before = reader.identity(original), reader.identity(stage)
    parent = reader.identity(output.parent)[:2]
    measured, inventory, backend, payloads = reader.snapshot(original, deadline)
    if not backend or inventory["conflicts"] or inventory["exclusions"]:
        raise BoundaryError("unsupported_field", "Cannot transfer the source inventory.")
    if {encoder["id"], WRITER["id"]} & {pixel_reader["id"], backend["id"]}:
        raise BoundaryError("invalid_argument", "Use independent readers.")
    path, record, _ = records.snapshot(source, deadline)
    if path != original or record["source_sha256"] != measured["sha256"] or record["record_sha256"] != record_sha256:
        raise BoundaryError("conflict", "The source record does not match.")
    stripped, parts = layout(stage, payloads, deadline)
    tools = dict(encoder=encoder, pixel_reader=pixel_reader, writer=WRITER.copy(), metadata_reader=backend)
    plan = dict(policy=POLICY, private=True, source=measured, staged=stripped,
                record_sha256=record_sha256, inventory=inventory, tools=tools)
    token = digest([plan, fs.VERSION, fs.selection_options(), source, staged, destination,
                    str(original), str(stage), str(output), before, parent])
    plan["token_sha256"] = sha256(token.encode("ascii")).hexdigest()

    def recheck(*, published=False):
        reader.budget(deadline)
        if (reader.private_path(source) != original or reader.private_path(staged) != stage
                or native.file_digest(original) != measured["sha256"]
                or native.file_digest(stage) != stripped["sha256"]
                or before != (reader.identity(original), reader.identity(stage))
                or output_path(destination, published=published) != output
                or reader.identity(output.parent)[:2] != parent):
            raise BoundaryError("conflict", "The private files or scope changed.")
        reader.budget(deadline)

    if preview:
        recheck()
        return response_within_limit(dict(status="preview", preview_token=token, preview=plan))
    if expected_preview != token or preview_sha256 != digest(plan):
        raise BoundaryError("conflict", "Preview the exact private transfer first.")

    checksum = sha256()
    for part in parts:
        checksum.update(part)
    expected = dict(size=sum(map(len, parts)), sha256=checksum.hexdigest())
    reader.budget(deadline)
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        with tempfile.NamedTemporaryFile(dir=scratch, suffix=".webp", delete=False) as stream:
            copy = Path(stream.name)
            stream.writelines(parts)
        written = reader.identity(copy)
        check_copy(copy, expected, inventory, backend, deadline)
        recheck()
        if reader.identity(copy) != written or copy.is_symlink() or copy.stat().st_nlink != 1:
            raise BoundaryError("conflict", "The private copy changed before publication.")
        reader.budget(deadline)
        try:
            fs.publish(copy, output)
        except FileExistsError as exc:
            raise BoundaryError("conflict", "The destination exists.") from exc

    # Publication can use a hard link. Check the single remaining name after cleanup.
    # Never remove or retry an uncertain output in the host's private directory.
    if output_path(destination, published=True) != output:
        raise BoundaryError("conflict", "The published path changed.")
    published = reader.identity(output)
    final = check_copy(output, expected, inventory, backend, deadline)
    recheck(published=True)
    if reader.identity(output) != published:
        raise BoundaryError("conflict", "The published file changed.")
    return response_within_limit(dict(status="ok", destination=destination, transfer=dict(
        status="verified", preview_sha256=preview_sha256, encoder=encoder,
        writer=tools["writer"], final=final, redacted=False,
    )))
