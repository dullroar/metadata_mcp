"""Private metadata receipts. Archive exact ordered blocks, never expose payloads over MCP."""

import base64
import hashlib
import json
import re
import tempfile
import zlib
from pathlib import Path
from time import monotonic

import mcp_fs_policy as fs

from .boundary import BoundaryError, MAX_FILE_BYTES, local_path, request_deadline

MAX_BLOCKS = 4096
MAX_RAW = 12 << 20
MAX_RECORD = 18 << 20
COVERAGE = {
    "JPEG": "APP0-APP15 and COM, including repeated markers between scans",
    "PNG": "static PNG chunks except IDAT",
    "TIFF": "classic single-image TIFF bytes outside declared pixel strips",
    "GIF": "single-image GIF header, palettes, descriptors, extensions and trailer",
    "WEBP": "static WebP chunks except VP8, VP8L and ALPH",
    "MP3": "leading ID3v2 and trailing ID3v1 only",
    "MOV": "top-level atoms except mdat; excludes timed and in-band data",
    "MP4": "top-level boxes except mdat; excludes timed and in-band data",
}
KINDS = {"." + name.lower(): name for name in COVERAGE} | {".jpg": "JPEG", ".tif": "TIFF"}
EXCLUDED = "Media streams, filesystem attributes, external sidecars, unlisted metadata and cloud state"


def require(ok):
    if not ok:
        raise BoundaryError("unsupported_format", "Truncated, ambiguous or unsupported metadata layout.")


def jpeg(data):
    require(data.startswith(b"\xff\xd8"))
    pos, scans = 2, 0
    while pos < len(data):
        start = pos
        require(data[pos] == 255)
        while pos < len(data) and data[pos] == 255:
            pos += 1
        require(pos < len(data))
        marker = data[pos]
        pos += 1
        if marker == 0xd9:
            require(scans and pos == len(data))
            return
        require(marker >= 0xc0 and not 0xd0 <= marker <= 0xd8 and pos + 2 <= len(data))
        size = int.from_bytes(data[pos:pos+2], "big")
        require(size >= 2 and pos + size <= len(data))
        pos += size
        if marker == 0xfe or 0xe0 <= marker <= 0xef:
            name = "COM" if marker == 0xfe else "APP" + str(marker - 0xe0)
            yield name, start, pos
        if marker == 0xda:
            scans += 1
            match = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]").search(data, pos)
            require(match is not None)
            pos = match.start()
    require(False)


def chunks(data, kind):
    png = kind == "PNG"
    if png:
        require(data.startswith(b"\x89PNG\r\n\x1a\n"))
        pos = 8
    else:
        require(data[:4] == b"RIFF" and data[8:12] == b"WEBP"
                and int.from_bytes(data[4:8], "little") + 8 == len(data))
        pos = 12
    pixels = 0
    while pos < len(data):
        require(pos + 8 <= len(data))
        if png:
            size = int.from_bytes(data[pos:pos+4], "big")
            name = data[pos+4:pos+8]
            stop = pos + 12 + size
            require(stop <= len(data) and name not in (b"acTL", b"fcTL", b"fdAT"))
            require(zlib.crc32(data[pos+4:stop-4]) == int.from_bytes(data[stop-4:stop], "big"))
            require((pos == 8) == (name == b"IHDR"))
            if name == b"IDAT":
                pixels += 1
            else:
                yield name.hex(), pos, stop
            if name == b"IEND":
                require(size == 0 and stop == len(data) and pixels)
                return
        else:
            name = data[pos:pos+4]
            size = int.from_bytes(data[pos+4:pos+8], "little")
            stop = pos + 8 + size + size % 2
            require(stop <= len(data) and name not in (b"ANIM", b"ANMF"))
            if name in (b"VP8 ", b"VP8L"):
                pixels += 1
            elif name != b"ALPH":
                yield name.hex(), pos, stop
        pos = stop
    require(not png and pixels == 1)


def gif(data):
    def palette(flags):
        return 6 << (flags & 7) if flags & 128 else 0

    require(len(data) >= 14 and data[:6] in (b"GIF87a", b"GIF89a"))
    pos = 13 + palette(data[10])
    require(pos < len(data))
    yield "header", 0, pos
    image = False
    while pos < len(data):
        start = pos
        code = data[pos]
        if code == 0x3b:
            require(image and pos + 1 == len(data))
            yield "trailer", pos, pos + 1
            return
        if code == 0x2c:
            require(not image and pos + 10 < len(data))
            image = True
            pos += 10 + palette(data[pos+9])
            require(pos < len(data))
            yield "descriptor", start, pos
            pos += 1
        else:
            require(code == 0x21 and pos + 2 < len(data))
            pos += 2
        while pos < len(data) and data[pos]:
            pos += 1 + data[pos]
        require(pos < len(data))
        pos += 1
        if code == 0x21:
            yield "extension", start, pos
    require(False)


def tiff(data):
    """Keep every non-strip range, including private fields, padding and the directory."""
    require(data[:4] in (b"II*\0", b"MM\0*"))
    order = "little" if data[:2] == b"II" else "big"

    def number(pos, length):
        require(pos + length <= len(data))
        return int.from_bytes(data[pos:pos + length], order)

    directory = number(4, 4)
    count = number(directory, 2)
    end = directory + 2 + 12 * count
    require(directory >= 8 and 0 < count <= 1024 and number(end, 4) == 0)
    reserved = [(0, 8), (directory, end + 4)]
    fields, strips = set(), {}
    widths = (0, 1, 1, 2, 4, 8, 1, 1, 2, 4, 8, 4, 8)
    for pos in range(directory + 2, end, 12):
        tag, kind, n = number(pos, 2), number(pos + 2, 2), number(pos + 4, 4)
        require(tag not in fields and tag not in {322, 323, 324, 325, 330} and 0 < kind < len(widths))
        fields.add(tag)
        size = n * widths[kind]
        offset = pos + 8
        if size > 4:
            offset = number(offset, 4)
            require(offset >= 8 and offset + size <= len(data))
            reserved.append((offset, offset + size))
        if tag in (273, 279):
            require(kind in (3, 4) and 0 < n <= MAX_BLOCKS)
            strips[tag] = [number(i, widths[kind]) for i in range(offset, offset + size, widths[kind])]
    require({256, 257, 273, 279} <= fields and len(strips[273]) == len(strips[279]))
    cursor = 0
    for start, size in sorted(zip(strips[273], strips[279])):
        stop = start + size
        require(cursor <= start < stop <= len(data))
        require(all(stop <= left or start >= right for left, right in reserved))
        if start > cursor:
            yield "outside-strips", cursor, start
        cursor = stop
    if cursor < len(data):
        yield "outside-strips", cursor, len(data)


def mp3(data):
    if data.startswith(b"ID3"):
        require(len(data) >= 10 and data[3] in (2, 3, 4) and max(data[6:10]) < 128)
        size = sum(x << (7 * i) for i, x in enumerate(reversed(data[6:10])))
        end = 10 + size + (10 if data[3] == 4 and data[5] & 16 else 0)
        require(end < len(data) and not data.startswith(b"ID3", end))
        yield "ID3v2", 0, end
    if data[-128:-125] == b"TAG":
        yield "ID3v1", len(data)-128, len(data)


def movie(stream, length):
    pos = 0
    media = movie_header = False
    while pos < length:
        stream.seek(pos)
        header = stream.read(8)
        require(len(header) == 8)
        name = header[4:]
        size = int.from_bytes(header[:4], "big") or length - pos
        extended = size == 1
        if extended:
            size = int.from_bytes(stream.read(8), "big")
        require(size >= (16 if extended else 8) and pos + size <= length)
        require(name not in {b"moof", b"mfra"})
        if name == b"mdat":
            media = True
        else:
            if name == b"moov":
                require(not movie_header)
                movie_header = True
            yield name.hex(), pos, pos + size
        pos += size
    require(movie_header and media)


def snapshot(source, deadline):
    kind = KINDS.get(Path(source).suffix.lower())
    require(kind is not None)
    movie_file = kind in {"MOV", "MP4"}
    _, path = local_path(source, max_bytes=(1 << 30) if movie_file else MAX_FILE_BYTES)
    require(KINDS.get(path.suffix.lower()) == kind)
    before = path.stat()
    size = before.st_size
    result = {"format": kind, "coverage": COVERAGE[kind], "excluded": EXCLUDED, "source_bytes": size}
    blocks = []
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        if movie_file:
            ranges = movie(stream, size)
        else:
            data = stream.read(MAX_FILE_BYTES + 1)
            require(len(data) == size)
            digest.update(data)
            parser = {"JPEG": jpeg, "GIF": gif, "TIFF": tiff, "MP3": mp3}.get(kind)
            ranges = parser(data) if parser else chunks(data, kind)
        for label, start, end in ranges:
            total += end - start
            if len(blocks) >= MAX_BLOCKS or total > MAX_RAW or monotonic() >= deadline:
                raise BoundaryError("limit_exceeded", "The private record exceeds its budget.")
            if movie_file:
                stream.seek(start)
                raw = stream.read(end - start)
            else:
                raw = data[start:end]
            require(0 < len(raw) == end - start)
            blocks.append([label, start, base64.b64encode(raw).decode("ascii")])
        if movie_file:
            stream.seek(0)
            count = 0
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                count += len(chunk)
                if count > size or monotonic() >= deadline:
                    raise BoundaryError("limit_exceeded", "Source changed or deadline reached.")
                digest.update(chunk)
            require(count == size)
    if not blocks:
        raise BoundaryError("unsupported_field", "No records in the requested scope.")
    after = path.stat()
    if (before.st_ino, size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise BoundaryError("conflict", "Source changed during verification.")
    result.update(source_sha256=digest.hexdigest(), block_count=len(blocks), raw_bytes=total)
    payload = json.dumps(dict(result, schema="metadata-blocks-v1", blocks=blocks),
                         sort_keys=True, separators=(",", ":")).encode("ascii")
    if len(payload) > MAX_RECORD:
        raise BoundaryError("limit_exceeded", "Oversized record.")
    result.update(record_sha256=hashlib.sha256(payload).hexdigest(), record_bytes=len(payload))
    return path, result, payload


def check(path, expected):
    with path.open("rb") as stream:
        if stream.read(len(expected) + 1) != expected:
            raise BoundaryError("readback_mismatch", "The record differs from the complete ordered source blocks.")


def preserve(source, destination, preview, token):
    deadline = request_deadline()
    _, output = local_path(destination, output=True)
    if not output.name.endswith(".metadata.json"):
        raise BoundaryError("invalid_argument", "Use a new .metadata.json path.")
    path, result, payload = snapshot(source, deadline)
    binding = json.dumps([str(path), str(output), result["record_sha256"]]).encode()
    expected = hashlib.sha256(binding).hexdigest()
    if preview:
        return dict(result, status="preview", preview_token=expected)
    if token != expected:
        raise BoundaryError("conflict", "Preview this exact source and destination first.")
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        staged = Path(tmp) / "record.json"
        staged.write_bytes(payload)
        current, _, independently_read = snapshot(source, deadline)
        check(staged, independently_read)
        if (current != path or payload != independently_read or monotonic() >= deadline
                or local_path(destination, output=True)[1] != output):
            raise BoundaryError("conflict", "Source, destination or deadline changed.")
        try:
            fs.publish(staged, output)
        except FileExistsError as exc:
            raise BoundaryError("conflict", "The destination exists.") from exc
    check(output, payload)
    return dict(result, status="ok", destination=destination, verified=True)


def verify(source, record):
    _, result, payload = snapshot(source, request_deadline())
    if Path(record).suffix.lower() == ".sqlite":
        from .database import query_database
        require(result["format"] == "JPEG")
        # The existing ledger stores payloads without marker prefixes and two-byte lengths.
        expected = [(i, name, base64.b64decode(encoded).lstrip(b"\xff")[3:])
                    for i, (name, _, encoded) in enumerate(json.loads(payload)["blocks"])]
        query_database(record, None, 0, jpeg_expected=(result["source_sha256"], expected))
        result.pop("record_sha256")
        result.pop("record_bytes")
        result.update(coverage="JPEG APP0-APP15 and COM marker names, sequence and complete payloads",
                      raw_bytes=sum(len(row[2]) for row in expected))
        return dict(result, status="ok", verified=True)
    _, path = local_path(record, max_bytes=MAX_RECORD)
    check(path, payload)
    return dict(result, status="ok", verified=True)
