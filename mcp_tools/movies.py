"""Bounded QuickTime header reads. Hash media bytes, never send them to the tag reader."""

import hashlib
import os
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

import mcp_fs_policy as fs

from . import native
from .boundary import BoundaryError, local_path, request_deadline

FIELD_BYTES = 8 << 30
RECORD_BYTES = 4 << 30
MAX_HEADER = 12 << 20
MAX_BOXES = 4096
CHUNK = 1 << 20
FORMATS = {".mov": "MOV", ".mp4": "MP4"}

# Inspect container structure. The tag reader owns leaf values and metadata dictionaries.
CHILDREN = {
    b"": b"ftyp moov mdat free skip wide meta udta".split(),
    b"moov": b"mvhd trak udta meta iods free skip".split(),
    b"trak": b"tkhd edts tref mdia udta meta tapt free".split(),
    b"mdia": b"mdhd hdlr minf elng udta".split(),
    b"minf": b"vmhd smhd gmhd nmhd hmhd hdlr dinf stbl".split(),
    b"stbl": b"stsd stts ctts cslg stss stps sdtp stsc stsz stz2 stco co64 sgpd sbgp padb subs".split(),
}


def capabilities():
    return dict(version=1, formats=sorted(FORMATS.values()), fields=sorted(native.MOVIE_TAGS),
                field_source_bytes=FIELD_BYTES, record_source_bytes=RECORD_BYTES,
                header_bytes=MAX_HEADER, boxes=MAX_BOXES, hash_chunk_bytes=CHUNK,
                timed_metadata="detect_only", in_band="not_scanned", hydration=False)


class MovieError(BoundaryError):
    def __init__(self, reason, code="unsupported_format"):
        super().__init__(code, "Movie verification failed.")
        self.reason = reason

    def result(self):
        return dict(super().result(), reason=self.reason)


def check_time(deadline):
    if monotonic() >= deadline:
        raise MovieError("deadline", "limit_exceeded")


def header(stream, start, end):
    stream.seek(start)
    value = stream.read(8)
    if len(value) != 8:
        raise MovieError("truncated_box")
    size = int.from_bytes(value[:4], "big") or end - start
    if size == 1:
        extra = stream.read(8)
        if len(extra) != 8:
            raise MovieError("truncated_box")
        value += extra
        size = int.from_bytes(extra, "big")
    if size < len(value):
        raise MovieError("invalid_box_size")
    if size > end - start:
        raise MovieError("truncated_box")
    return value[4:8], value, start + size


def headers(stream, length, deadline, *, track_order=None):
    """Return ordered non-media blocks, their offsets and conservative coverage evidence."""
    blocks, handlers, issues = [], [], set()
    count = total = media = movies = tracks = 0

    def walk(reader, parent, pos, end):
        nonlocal count, total, media, movies, tracks
        while pos < end:
            check_time(deadline)
            count += 1
            if count > MAX_BOXES:
                raise MovieError("box_limit", "limit_exceeded")
            name, prefix, stop = header(reader, pos, end)
            if name in {b"moof", b"mfra", b"mvex"}:
                raise MovieError("fragmented_movie")
            if name not in CHILDREN[parent]:
                issues.add("unknown_box")
            if not parent:
                if name == b"mdat":
                    media += stop - pos - len(prefix)
                else:
                    total += stop - pos
                    if total > MAX_HEADER:
                        raise MovieError("header_limit", "limit_exceeded")
                    raw = prefix + reader.read(stop - pos - len(prefix))
                    if len(raw) != stop - pos:
                        raise MovieError("truncated_box")
                    blocks.append((name.hex(), pos, raw))
                    if name == b"moov":
                        movies += 1
                        walk(BytesIO(raw), name, len(prefix), len(raw))
            elif name in CHILDREN[parent] and name in CHILDREN:
                if name == b"trak":
                    tracks += 1
                walk(reader, name, pos + len(prefix), stop)
            elif parent == b"mdia" and name == b"hdlr":
                if stop - pos - len(prefix) < 12:
                    raise MovieError("truncated_handler")
                handlers.append(reader.read(12)[8:])
            pos = stop

    walk(stream, b"", 0, length)
    if movies != 1 or not media:
        raise MovieError("movie_layout")
    timed = any(h in {b"meta", b"mdta", b"mett", b"metx", b"tmcd", b"text", b"sbtl", b"subt", b"gpmd"}
                for h in handlers)
    if timed:
        issues.add("timed_metadata")
    if tracks != len(handlers) or handlers.count(b"vide") != 1 or set(handlers) - {b"vide", b"soun"}:
        issues.add("unverified_tracks")
    coverage = dict(header_bytes=total, boxes=count, issues=sorted(issues), in_band="not_scanned",
                    timed_metadata="detected" if timed else "unknown" if issues else "not_detected")
    if track_order is not None and len(handlers) == tracks <= 32:
        track_order.extend(h.decode("latin1") for h in handlers)
    return blocks, coverage


def stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def hash_source(stream, length, deadline):
    digest = hashlib.sha256()
    stream.seek(0)
    remaining = length
    while remaining:
        check_time(deadline)
        chunk = stream.read(min(CHUNK, remaining))
        if not chunk:
            raise MovieError("source_changed", "conflict")
        remaining -= len(chunk)
        digest.update(chunk)
    return digest.hexdigest()


def snapshot(source, deadline, *, record=False, root_id="default", track_order=None):
    if fs.selection_options()["allow_hydration"]:
        raise MovieError("hydration_disabled", "permission_denied")
    _, path = local_path(source, root_id=root_id, max_bytes=None)
    kind = FORMATS.get(path.suffix.lower())
    if not kind or kind != FORMATS.get(Path(source).suffix.lower()):
        raise MovieError("movie_format")
    before = path.stat()
    length = before.st_size
    if length > (RECORD_BYTES if record else FIELD_BYTES):
        raise MovieError("record_source_limit" if record else "field_source_limit", "limit_exceeded")
    with path.open("rb", buffering=0) as stream:
        opened = os.fstat(stream.fileno())
        # On Windows stat and fstat can report different ctime semantics.
        # Check that clock within each view, never across the two views.
        if not os.path.samestat(before, opened) or (
                before.st_size, before.st_mtime_ns) != (opened.st_size, opened.st_mtime_ns):
            raise MovieError("source_changed", "conflict")
        blocks, coverage = headers(stream, length, deadline, track_order=track_order)
        digest = hash_source(stream, length, deadline)
        if stamp(opened) != stamp(os.fstat(stream.fileno())) or stamp(before) != stamp(path.stat()):
            raise MovieError("source_changed", "conflict")
    check_time(deadline)
    return path, dict(format=kind, source_bytes=length, source_sha256=digest), blocks, coverage


def read(source, fields, root_id):
    deadline = request_deadline()
    order = [] if os.environ.get("METADATA_MOVIE_TRIAL") == "1" else None
    path, identity, blocks, coverage = snapshot(source, deadline, root_id=root_id, track_order=order)
    # Fixed selectors need only headers. Do not follow sample offsets or extract embedded streams.
    with TemporaryDirectory() as tmp:
        projection = Path(tmp) / ("headers" + path.suffix)
        with projection.open("xb") as out:
            for _, _, raw in blocks:
                out.write(raw)
            out.write(b"\0\0\0\x08mdat")
        result = native.read_exif_fields(projection, identity["format"], fields, movie=coverage, track_order=order)
    check_time(deadline)
    for details in result["fields"].values():
        if coverage["issues"] and details["status"] not in {"unsupported", "incomplete"}:
            native.mark_incomplete(details, coverage["issues"][0])
    return dict(result, **identity, movie=coverage)
