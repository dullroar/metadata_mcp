"""Fixed, read-only photo evidence. Keep paths and private tag values local."""
import hashlib
import json
from decimal import Decimal, InvalidOperation
from time import monotonic

from .boundary import BoundaryError, local_path
from .native import FORMATS, exiftool

BURST = ("BurstUUID", "BurstID", "CameraBurstID", "BurstPrimary", "SequenceNumber",
         "BurstImageNum", "BurstImageNumber", "Favorite", "BurstPickType",
         "PortraitVersion", "SpecialTypeID", "MicroVideo", "MotionPhoto",
         "XMP-GCreations:Type", "DerivedFrom", "HistoryAction")
CAPTURE = ("DateTimeOriginal", "SubSecTimeOriginal", "OffsetTimeOriginal", "SubSecCreateDate")
GENERATED = ("DateCreated", "TimeCreated", "DigitalCreationDate", "DigitalCreationTime",
             "CreateDate", "ModifyDate", "MetadataDate", "Software", "Orientation",
             "ImageWidth", "ImageHeight", "BitsPerSample", "ProfileDescription", "ColorSpace")
AUTHORED = ("Caption-Abstract", "Description*", "ImageDescription", "Title*", "ObjectName",
            "Copyright", "CopyrightNotice", "Rights*", "Creator", "Artist", "By-line",
            "Keywords", "Subject", "Rating", "UserComment", "Headline", "Credit")
NUMERIC = ("GPSSpeed", "GPSHPositioningError")
PAIR = CAPTURE + GENERATED + AUTHORED + NUMERIC + ("GPSSpeedRef", "GPSLatitude", "GPSLongitude",
                                                  "GPSLatitudeRef", "GPSLongitudeRef", "GPSAltitude")
FORMATS_ALLOWED = {"JPEG", "HEIC", "HEIF", "PNG", "TIFF", "GIF", "WEBP", "MOV", "MP4"}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def read(item, tags, deadline):
    row = {"source_id": item.source_id}
    try:
        _, path = local_path(item.path, root_id=item.root_id)
        before = path.stat()
        if monotonic() >= deadline:
            raise BoundaryError("limit_exceeded", "Photo request expired.")
        with path.open("rb") as stream:
            hasher = hashlib.sha256()
            remaining = before.st_size
            while remaining:
                block = stream.read(min(remaining, 1024 * 1024))
                if not block or monotonic() >= deadline:
                    raise BoundaryError("incomplete", "Incomplete photo read.")
                hasher.update(block)
                remaining -= len(block)
            digest = hasher.hexdigest()
        raw, warnings = exiftool(["-j", "-G1:4", "-n", "-a", "-s", "-File:FileType",
                                  "-Warning", "-Error", *("-" + tag for tag in tags), str(path)])
        after = path.stat()
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise BoundaryError("conflict", "Source changed.")
        data, = json.loads(raw, parse_float=str, parse_int=str)
        if not isinstance(data, dict):
            raise ValueError
        data.pop("SourceFile", None)
        kind = data.pop("File:FileType", None)
        if kind not in FORMATS_ALLOWED or any(k.endswith(":Error") for k in data):
            raise BoundaryError("unsupported_format", "Unsupported photo.")
        reasons = []
        if kind != FORMATS.get(path.suffix.lower()):
            reasons.append("extension_mismatch")
        if warnings.strip() or any(k.endswith(":Warning") for k in data):
            reasons.append("native_warning")
        row.update(bytes=before.st_size, sha256=digest, format=kind, reasons=reasons,
                   status="incomplete" if reasons else "ok")
        return row, {k: v for k, v in data.items() if not k.endswith(":Warning")}
    except BoundaryError as exc:
        row.update(status="error", reasons=[exc.code])
    except (OSError, ValueError, TypeError, RecursionError):
        row.update(status="error", reasons=["unreadable"])
    return row, {}


def burst(item, deadline):
    row, data = read(item, BURST, deadline)
    ids, flags, sequences, favorites, signals, picks = {}, {}, {}, {}, set(), {}
    reasons = row["reasons"]
    for key, value in data.items():
        tag = key.split(":")[-1]
        text = str(value).strip()
        if tag in ("BurstUUID", "BurstID", "CameraBurstID"):
            if text and isinstance(value, str):
                ids[key] = fingerprint(["apple" if tag == "BurstUUID" else "google", text])
            else:
                reasons.append("invalid_group")
        elif tag in ("BurstPrimary", "Favorite"):
            if text.lower() in ("1", "0", "true", "false"):
                (flags if tag == "BurstPrimary" else favorites)[key] = text.lower() in ("1", "true")
            else:
                reasons.append("invalid_flag")
        elif tag in ("BurstImageNum", "BurstImageNumber", "SequenceNumber"):
            if text.isdecimal() and len(text) <= 9:
                sequences[key] = int(text)
            else:
                reasons.append("invalid_sequence")
        elif tag == "BurstPickType":
            # Keep unknown platform selection codes as evidence only.
            signals.add("unresolved_pick")
        elif tag in ("MicroVideo", "MotionPhoto"):
            if text != "0":
                signals.add("motion")
        elif tag in ("DerivedFrom", "HistoryAction"):
            signals.add("edit")
        elif tag == "Type" and "collage" in text.lower():
            signals.add("collage")
        else:
            signals.add("effect")
    selection = item.selection
    if selection:
        if row.get("sha256") != selection.sha256:
            reasons.append("stale_selection")
        else:
            if selection.picked is not None:
                picks[selection.origin] = selection.picked
            if selection.favorite is not None:
                favorites[selection.origin] = selection.favorite
            if selection.sequence is not None:
                sequences[selection.origin] = selection.sequence
    for name, observations in (("group", ids), ("primary", flags), ("sequence", sequences),
                               ("favorite", favorites)):
        if len(set(observations.values())) > 1:
            reasons.append("conflicting_" + name)
    if reasons and row["status"] == "ok":
        row["status"] = "incomplete"
    groups = set(ids.values())
    row.update(group_id=next(iter(groups)) if len(groups) == 1 else None, group_fields=ids,
               primary=flags, sequence=sequences, favorites=favorites, picks=picks,
               selection_origins=sorted(set(picks) | set(favorites) | ({"camera"} if flags else set())),
               signals=sorted(signals), native_fields=sorted(data))
    return row


def category(key, a, b, left, right):
    tag = key.split(":")[-1]
    if tag in NUMERIC and a is not None and b is not None:
        try:
            same_units = tag != "GPSSpeed" or (left.get("GPS:GPSSpeedRef") is not None
                                                and left["GPS:GPSSpeedRef"] == right.get("GPS:GPSSpeedRef"))
            if same_units and abs(Decimal(a) - Decimal(b)) < Decimal("0.00001"):
                return "rounding"
        except (TypeError, InvalidOperation):
            pass
    if tag in CAPTURE:
        return "capture"
    if tag in GENERATED:
        return "generated"
    return "private" if tag.startswith("GPS") else "authored"


def compare_pair(pair, deadline):
    sides = [read(item, PAIR, deadline) for item in (pair.left, pair.right)]
    reasons, changes = set(), []
    for row, data in sides:
        reasons.update(row["reasons"])
        row["capture"] = {k: v for k, v in data.items() if k.split(":")[-1] in CAPTURE}
        if not any(k.endswith(":DateTimeOriginal") for k in data):
            reasons.add("missing_capture")
    (a, left), (b, right) = sides
    if "error" not in (a["status"], b["status"]):
        for key in sorted(left.keys() | right.keys()):
            x, y = left.get(key), right.get(key)
            if x != y:
                kind = category(key, x, y, left, right)
                changes.append(dict(field=key, category=kind, presence="both" if key in left and key in right
                                    else "left" if key in left else "right"))
                reasons.add(kind + "_difference")
    return dict(pair_id=fingerprint([a["source_id"], b["source_id"]]), left=a, right=b,
                differences=changes, reasons=sorted(reasons), original="unknown", removal_authorized=False)
