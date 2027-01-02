"""Read private WebP evidence from the files. No sidecar or writer state."""

import json
import re
import struct
from datetime import datetime
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from time import monotonic
from xml.etree import ElementTree

import mcp_fs_policy as fs

from . import native, records
from .boundary import BoundaryError, MAX_FILE_BYTES, local_path
from .expanded import parse_offset

FIELDS = ("title", "capture_time", "subseconds", "offset", "orientation", "camera_make",
          "camera_model", "rights", "keywords", "gps")
BLOCKS = ("exif", "xmp", "iptc", "icc", "thumbnail", "unknown", "motion", "ancillary")
EXIF_PREFIX = b"Exif\0\0"
XMP_PREFIX = b"http://ns.adobe.com/xap/1.0/\0"
PNG_XMP = b"XML:com.adobe.xmp\0\0\0\0\0"
RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
DC = "{http://purl.org/dc/elements/1.1/}"
DC_FIELDS = {DC + "title": ("title", "Title"), DC + "rights": ("rights", "Rights"),
             DC + "subject": ("keywords", "Subject")}
EXIF_FIELDS = {
    ("IFD0", 271): ("camera_make", "Make"), ("IFD0", 272): ("camera_model", "Model"),
    ("IFD0", 274): ("orientation", "Orientation"), ("IFD0", 33432): ("rights", "Copyright"),
    ("ExifIFD", 36867): ("capture_time", "DateTimeOriginal"),
    ("ExifIFD", 36881): ("offset", "OffsetTimeOriginal"),
    ("ExifIFD", 37521): ("subseconds", "SubSecTimeOriginal"),
}


def require(condition):
    if not condition:
        raise ValueError


def budget(deadline):
    if monotonic() >= deadline:
        raise BoundaryError("limit_exceeded", "Private read deadline reached.")


class Inventory:
    def __init__(self):
        self.fields = dict.fromkeys(FIELDS, "absent")
        self.blocks = dict.fromkeys(BLOCKS, "absent")
        self.exclusions = []
        self.conflicts = False
        self.payloads = {}
        self.expected = {}

    def result(self):
        return dict(fields=self.fields, blocks=self.blocks, conflicts=self.conflicts,
                    exclusions=self.exclusions)

    def block(self, name, status="unsupported"):
        if len(self.exclusions) >= 256:
            raise BoundaryError("limit_exceeded", "Too many exclusions.")
        self.exclusions.append(name + "_" + status)
        if name in self.fields:
            self.fields[name] = status
        elif name in self.blocks:
            self.blocks[name] = status

    def incomplete(self, status):
        self.block("reader", status)
        for group in (self.fields, self.blocks):
            for key, value in group.items():
                if value == "absent" or isinstance(value, dict):
                    group[key] = status

    def payload(self, name, data):
        if name in self.payloads:
            self.conflicts = True
            self.block(name)
        else:
            self.payloads[name] = data
            self.blocks[name] = dict(mode="bytes", count=1, sha256=sha256(data).hexdigest())
        try:
            require(0 < len(data) <= 256 * 1024)
            if name == "exif":
                read_exif(data, self)
            else:
                read_xmp(data, self)
        except (ValueError, struct.error, ElementTree.ParseError):
            self.block(name, "unreadable")
            for key in FIELDS:
                affected = key not in ("title", "keywords") if name == "exif" else key in ("title", "rights", "keywords")
                if self.fields[key] == "absent" and affected:
                    self.fields[key] = "unreadable"

    def field(self, name, values, representation, unit="none", precision=0):
        require(0 < len(values) <= 1024 and all(v.strip() for v in values))
        if self.fields[name] != "absent":
            self.conflicts = True
            self.block(name)
            return
        self.fields[name] = dict(
            mode="typed", namespace="xmp.dc" if representation == "utf8" else "exif",
            representation=representation, precision=precision, unit=unit, count=1,
            values_sha256=[sha256(value.encode()).hexdigest() for value in values],
        )


def read_gps(tags, inv):
    """Retain references and unreduced DMS rationals. Never use decimal GPS output."""
    require(tags.keys() == {1, 2, 3, 4})
    values = []
    precision = 0
    for i, axis, refs, limit in ((1, "Latitude", "NS", 90), (3, "Longitude", "EW", 180)):
        ref = tags[i]
        require(ref in tuple(refs))
        parts = tags[i + 1]
        degrees, minutes, seconds = (Fraction(n, d) for n, d in parts)
        require(minutes < 60 and seconds < 60 and degrees + minutes / 60 + seconds / 3600 <= limit)
        # Number of decimal places needed to distinguish denominator steps.
        precision = max(precision, *(len(str(d - 1)) if d > 1 else 0 for _, d in parts))
        values.append(json.dumps([ref, *parts], separators=(",", ":")))
        inv.expected["GPS:GPS" + axis + "Ref"] = ref
        inv.expected["GPS:GPS" + axis] = None  # ExifTool exposes only a decimal approximation.
    inv.field("gps", values, "rational", "degrees", precision)


def read_exif(data, inv):
    """Walk only the three permitted TIFF directories. Check types before hashing."""
    require(data[:4] in (b"II*\0", b"MM\0*"))
    order = "<" if data[:2] == b"II" else ">"

    def unpack(fmt, pos):
        return struct.unpack_from(order + fmt, data, pos)

    ranges = [(0, 8)]
    directories = [("IFD0", unpack("I", 4)[0])]
    gps = {}
    for group, start in directories:
        count, = unpack("H", start)
        require(0 < count <= 256)
        end = start + 2 + 12 * count
        ranges.append((start, end + 4))
        if unpack("I", end)[0]:
            inv.block("thumbnail")
        seen = set()
        for pos in range(start + 2, end, 12):
            tag, kind, n, pointer = unpack("HHII", pos)
            if tag in seen:
                inv.conflicts = True
                inv.block("exif")
                continue
            seen.add(tag)
            if group == "IFD0" and tag in (34665, 34853):
                require(kind == 4 and n == 1)
                directories.append(("GPS" if tag == 34853 else "ExifIFD", pointer))
                continue
            if (group, tag) not in EXIF_FIELDS and not (group == "GPS" and tag in (1, 2, 3, 4)):
                inv.block({33723: "iptc", 34675: "icc", 513: "thumbnail", 514: "thumbnail"}.get(tag, "unknown"))
                continue
            require(kind in (2, 3, 5) and 0 < n <= 4096)
            size = n * {2: 1, 3: 2, 5: 8}[kind]
            offset = pos + 8
            if size > 4:
                offset = pointer
                ranges.append((offset, offset + size))
            elif any(data[offset + size:offset + 4]):
                inv.block("unknown")
            raw = data[offset:offset + size]
            require(len(raw) == size)
            if group == "GPS":
                if tag in (2, 4):
                    require(kind == 5 and n == 3)
                    gps[tag] = list(struct.iter_unpack(order + "II", raw))
                    require(all(d for _, d in gps[tag]))
                else:
                    require(kind == 2 and n == 2 and raw.endswith(b"\0"))
                    gps[tag] = raw[:1].decode("ascii")
                continue
            field, native_tag = EXIF_FIELDS[group, tag]
            key = group + ":" + native_tag
            if field == "orientation":
                require(kind == 3 and n == 1)
                value, = unpack("H", offset)
                inv.expected[key] = value
                if value != 1:
                    inv.block(field)
                else:
                    inv.field(field, [str(value)], "uint16")
                continue
            require(kind == 2 and raw.endswith(b"\0") and b"\0" not in raw[:-1])
            text = raw[:-1].decode("ascii")
            inv.expected[key] = text
            if field == "capture_time":
                require(len(text) == 19)
                datetime.strptime(text, "%Y:%m:%d %H:%M:%S")
            elif field == "subseconds":
                require(text.isdigit())
            elif field == "offset":
                require(len(text) == 6)
                parse_offset(text)
            unit = {"capture_time": "seconds", "subseconds": "seconds", "offset": "minutes"}.get(field, "none")
            inv.field(field, [text], "ascii", unit, len(text) if field == "subseconds" else 0)
    if gps:
        read_gps(gps, inv)
    cursor = 0
    for start, end in sorted(ranges):
        require(cursor <= start < end <= len(data))
        if any(data[cursor:start]):
            inv.block("unknown")
        cursor = end
    if any(data[cursor:]):
        inv.block("unknown")


def read_xmp(data, inv):
    """Check each property before ExifTool can combine repeated RDF properties."""
    text = data.decode("utf-8-sig")
    require("\0" not in text and "<!DOCTYPE" not in text and "<!ENTITY" not in text)
    root = ElementTree.fromstring(text)
    require(not (root.text or "").strip())
    if root.tag == "{adobe:ns:meta/}xmpmeta":
        require(len(root) == 1 and set(root.attrib) <= {"{adobe:ns:meta/}xmptk"})
        root = root[0]
    require(root.tag == RDF + "RDF" and len(root) and not root.attrib)
    require(not (root.text or "").strip() and not (root.tail or "").strip())
    for desc in root:
        require(desc.tag == RDF + "Description" and not (desc.text or "").strip() and not (desc.tail or "").strip())
        props = list(desc)
        for key, value in desc.attrib.items():
            if key == RDF + "about" and not value:
                continue
            item = ElementTree.Element(key)
            item.text = value
            props.append(item)
        for item in props:
            require(not (item.tail or "").strip())
            if item.tag not in DC_FIELDS:
                tag = item.tag.split("}")[-1]
                if "MotionPhoto" in tag or "MicroVideo" in tag:
                    inv.block("motion")
                elif tag in ("Title", "Copyright", "Orientation", "DateTimeOriginal", "CreateDate"):
                    inv.conflicts = True
                    inv.block("unknown")
                else:
                    inv.block("unknown")
                continue
            field, native_tag = DC_FIELDS[item.tag]
            require(not item.attrib)
            if len(item):
                require(len(item) == 1 and not (item.text or "").strip())
                container = item[0]
                kinds = ("Bag", "Seq") if field == "keywords" else ("Alt",)
                require(container.tag in {RDF + kind for kind in kinds} and not container.attrib)
                require(not (container.text or "").strip() and not (container.tail or "").strip())
                values = []
                for entry in container:
                    require(entry.tag == RDF + "li" and not len(entry) and not (entry.tail or "").strip())
                    require(not entry.attrib or (field != "keywords" and entry.attrib == {
                        "{http://www.w3.org/XML/1998/namespace}lang": "x-default"}))
                    values.append(entry.text or "")
                require(field == "keywords" or len(values) == 1)
            else:
                values = [item.text or ""]
            inv.field(field, values, "utf8")
            inv.expected["XMP-dc:" + native_tag] = values


def jpeg_segments(data, inv, deadline):
    """The record iterator omits reserved markers and frame headers. Check both here."""
    require(data.startswith(b"\xff\xd8"))
    pos, frames, scans = 2, 0, 0
    for _ in range(records.MAX_BLOCKS):
        budget(deadline)
        require(pos < len(data) and data[pos] == 255)
        while pos < len(data) and data[pos] == 255:
            pos += 1
        require(pos < len(data))
        marker = data[pos]
        pos += 1
        if marker == 0xd9:
            if pos != len(data):
                inv.block("motion")
            require(frames == 1 and scans and pos == len(data))
            return
        require(marker >= 0xc0 and not 0xd0 <= marker <= 0xd8)
        size, = struct.unpack_from(">H", data, pos)
        require(size >= 2 and pos + size <= len(data))
        start = pos + 2
        pos += size
        if marker in (0xc0, 0xc1, 0xc2):
            frames += 1
            require(frames == 1 and size >= 11 and size == 8 + 3 * data[start + 5])
        elif marker == 0xda:
            require(frames == 1 and size >= 8 and size == 6 + 2 * data[start])
            scans += 1
            match = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]").search(data, pos)
            require(match is not None and match.start() > pos)
            pos = match.start()
        elif marker not in (0xdb, 0xc4, 0xdd):
            yield marker, start, pos
    raise BoundaryError("limit_exceeded", "Too many JPEG markers.")


def read_source(data, kind, inv, deadline):
    jpeg = kind == "JPEG"
    ranges = jpeg_segments(data, inv, deadline) if jpeg else records.chunks(data, kind)
    total = 0
    jfif = False
    for index, (label, start, end) in enumerate(ranges):
        budget(deadline)
        total += end - start
        if total > records.MAX_RAW or index >= records.MAX_BLOCKS:
            raise BoundaryError("limit_exceeded", "Source metadata exceeds its budget.")
        if jpeg:
            raw = data[start:end]
            if label == 0xe0 and raw.startswith(b"JFIF\0") and not jfif:
                jfif = True
                if len(raw) != 14 or raw[12:] != b"\0\0":
                    inv.block("thumbnail")
                elif raw[7:12] != b"\0\0\1\0\1":
                    inv.block("ancillary")
            elif label == 0xe1 and raw.startswith(EXIF_PREFIX):
                inv.payload("exif", raw[len(EXIF_PREFIX):])
            elif label == 0xe1 and raw.startswith(XMP_PREFIX):
                inv.payload("xmp", raw[len(XMP_PREFIX):])
            elif label == 0xe2 and raw.startswith(b"ICC_PROFILE\0"):
                inv.block("icc")
            elif label == 0xe2 and raw.startswith(b"MPF\0"):
                inv.block("motion")
            elif label == 0xed:
                inv.block("iptc")
            elif label == 0xe0 and raw.startswith(b"JFXX\0"):
                inv.block("thumbnail")
            else:
                inv.block("ancillary" if label == 0xfe else "unknown")
        else:
            name, raw = data[start + 4:start + 8], data[start + 8:end - 4]
            if name == b"IHDR":
                require(len(raw) == 13)
            elif name == b"eXIf":
                inv.payload("exif", raw)
            elif name == b"iTXt" and raw.startswith(PNG_XMP):
                inv.payload("xmp", raw[len(PNG_XMP):])
            elif name == b"iCCP":
                inv.block("icc")
            elif name != b"IEND":
                inv.block("ancillary" if name[0] & 32 else "unknown")


def read_webp(data, inv, deadline):
    """Include image chunks here. The record iterator omits order, flags and pad bytes."""
    require(data[:4] == b"RIFF" and data[8:12] == b"WEBP" and
            int.from_bytes(data[4:8], "little") == len(data) - 8)
    pos, flags, pixels, count = 12, None, None, 0
    while pos < len(data):
        budget(deadline)
        count += 1
        require(count <= records.MAX_BLOCKS and pos + 8 <= len(data))
        name, size = struct.unpack_from("<4sI", data, pos)
        end = pos + 8 + size
        require(end <= len(data) and (size % 2 == 0 or data[end:end + 1] == b"\0"))
        raw = memoryview(data)[pos + 8:end]
        if name == b"VP8X":
            require(pos == 12 and size == 10 and raw[1:4] == bytes(3))
            flags = raw[0]
            if flags & 2:
                inv.block("motion")
            if flags & 32:
                inv.block("icc")
            canvas = (int.from_bytes(raw[4:7], "little"), int.from_bytes(raw[7:], "little"))
        elif name == b"VP8L":
            require(pixels is None and size > 5 and raw[0] == 47)
            pixels = int.from_bytes(raw[1:5], "little")
            require(pixels >> 29 == 0)
            if flags is not None:
                require(canvas == (pixels & 16383, (pixels >> 14) & 16383))
        elif name in (b"EXIF", b"XMP "):
            require(flags is not None and pixels is not None and size <= records.MAX_RAW)
            if name == b"EXIF":
                require("xmp" not in inv.payloads)
                inv.payload("exif", bytes(raw))
            else:
                inv.payload("xmp", bytes(raw))
        else:
            inv.block({b"ICCP": "icc", b"ANIM": "motion", b"ANMF": "motion",
                       b"IPTC": "iptc", b"ALPH": "ancillary", b"VP8 ": "ancillary"}.get(name, "unknown"))
        pos = end + size % 2
    require(pixels is not None)
    if flags is not None:
        required = ((pixels >> 28) << 4) | (8 if "exif" in inv.payloads else 0) | (4 if "xmp" in inv.payloads else 0)
        require(flags == required)


def check_native(path, kind, inv):
    tags = native.query(path, kind, ("EXIF:all", "XMP:all", "ImageWidth", "ImageHeight"))
    dimensions = {}
    seen = set()
    for key, value in tags.items():
        key = re.sub(r":Copy[0-9]+:", ":", key)
        group, _, tag = key.partition(":")
        if group in ("File", "RIFF", "PNG") and tag in ("ImageWidth", "ImageHeight"):
            require(type(value) is int and value > 0 and dimensions.setdefault(tag, value) == value)
            continue
        if key == "XMP-x:XMPToolkit":
            continue
        if key in seen:
            inv.conflicts = True
            inv.block("unknown")
        seen.add(key)
        if key not in inv.expected:
            inv.block("unknown")
            continue
        expected = inv.expected[key]
        if expected is None:
            require(type(value) in (float, int))
        elif isinstance(expected, list):
            require([str(v) for v in (value if isinstance(value, list) else [value])] == expected)
        else:
            require(str(value) == str(expected))
    require(len(dimensions) == 2 and inv.expected.keys() <= seen)
    version, errors = native.exiftool(["-ver"])
    require(not errors and re.fullmatch(r"[0-9][0-9a-zA-Z.+_-]{0,127}", version.strip()))
    return dict(id="exiftool", version=version.strip())


def private_path(name):
    options = fs.selection_options()
    if any(options[k] for k in ("include_hidden", "allow_hydration", "allow_appdata_write")):
        raise BoundaryError("invalid_argument", "Use the private read scope.")
    if (not isinstance(name, str) or Path(name).anchor or ".." in Path(name).parts
            or Path(name).as_posix() != name or name.startswith("~")):
        raise BoundaryError("invalid_argument", "Use an exact relative file name.")
    submitted, path = local_path(name)
    if submitted != path or path.stat().st_nlink != 1:
        raise BoundaryError("invalid_argument", "Use a separate, unlinked file.")
    return path


def identity(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def snapshot(path, deadline, *, final=False, expected=None):
    """Read an authorized path. Keep exact payloads local for the private transfer."""
    budget(deadline)
    kind = records.KINDS.get(path.suffix.lower())
    if kind not in (("WEBP",) if final else ("JPEG", "PNG")):
        raise BoundaryError("unsupported_format", "Use a JPEG or PNG source and a WebP final.")
    before = identity(path)
    with path.open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if not data or len(data) > MAX_FILE_BYTES or len(data) != before[2]:
        raise BoundaryError("unreadable", "Cannot bound the private file.")
    measured = dict(size=len(data), sha256=sha256(data).hexdigest())
    if expected is not None and expected != measured["sha256"]:
        raise BoundaryError("conflict", "File digest changed.")
    inv = Inventory()
    reader = None
    try:
        if final:
            read_webp(data, inv, deadline)
        else:
            read_source(data, kind, inv, deadline)
        budget(deadline)
        reader = check_native(path, kind, inv)
    except BoundaryError as exc:
        if exc.code == "limit_exceeded":
            raise
        inv.incomplete("unavailable" if exc.code == "backend_unavailable" else "unreadable")
    except (ValueError, struct.error):
        inv.incomplete("unreadable")
    budget(deadline)
    if before != identity(path):
        raise BoundaryError("conflict", "File changed while reading.")
    return measured, inv.result(), reader, inv.payloads


def inventory(source, deadline):
    measured, result, _, _ = snapshot(private_path(source), deadline)
    return dict(status="ok", source=measured, inventory=result)


def verify(source, final, source_sha256, final_sha256, preview_sha256, deadline):
    for digest in (source_sha256, final_sha256, preview_sha256):
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise BoundaryError("invalid_argument", "Supply all three SHA-256 digests.")
    left, right = private_path(source), private_path(final)
    before = identity(left), identity(right)
    original, expected, first, _ = snapshot(left, deadline, expected=source_sha256)
    published, actual, reader, _ = snapshot(right, deadline, final=True, expected=final_sha256)
    if before != (identity(left), identity(right)):
        raise BoundaryError("conflict", "Private pair changed while reading.")
    if reader is None or reader != first:
        raise BoundaryError("unreadable", "Cannot confirm the independent reader.")
    status = "verified"
    if expected["exclusions"] or actual["exclusions"] or expected["conflicts"] or actual["conflicts"]:
        status = "unsupported"
    if expected != actual:
        status = "changed"
        for group in ("fields", "blocks"):
            for name, value in expected[group].items():
                if value != actual[group][name]:
                    actual["exclusions"].append(name + "_changed")
        if len(actual["exclusions"]) > 256:
            raise BoundaryError("limit_exceeded", "Too many exclusions.")
    return dict(status="ok", embedded=dict(
        status=status, origin="final_webp", inventory=actual, reader=reader,
        source_sha256=original["sha256"], final_sha256=published["sha256"], preview_sha256=preview_sha256,
    ))
