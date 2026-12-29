"""Resolve private GPS observations against a local GeoNames populated-place extract."""

import math
import os
from pathlib import Path
from time import monotonic

import mcp_fs_policy as fs
from .boundary import request_deadline
from .native import matches

PLACE_TAGS = ("GPS:GPSLatitude", "GPS:GPSLongitude", "GPS:GPSLatitudeRef",
              "GPS:GPSLongitudeRef", "XMP-exif:GPSLatitude", "XMP-exif:GPSLongitude")
MAX_BYTES = 64 * 1024**2


def _pair(latitude, longitude):
    lat, lon = float(latitude), float(longitude)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError
    return lat, lon


def distance_km(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (math.sin((lat1 - lat2) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon1 - lon2) / 2) ** 2)
    return 12742 * math.asin(math.sqrt(min(1, h)))


def private_point(data):
    """Require complete, consistent observations. Never serialize the returned pair."""
    tags = {tag: [v for k, v in data.items() if matches(k, tag)] for tag in PLACE_TAGS}
    if any(len(values) > 1 for values in tags.values()):
        return "conflicting"
    exif = [tags[t] for t in PLACE_TAGS[:4]]
    xmp = [tags[t] for t in PLACE_TAGS[4:]]
    try:
        points = []
        if any(exif):
            if not all(exif):
                return "incomplete"
            lat, lon, ns, ew = (v[0] for v in exif)
            if ns not in ("N", "S") or ew not in ("E", "W"):
                return "incomplete"
            lat, lon = _pair(lat, lon)
            points.append((abs(lat) * (-1 if ns == "S" else 1), abs(lon) * (-1 if ew == "W" else 1)))
        if any(xmp):
            if not all(xmp):
                return "incomplete"
            points.append(_pair(xmp[0][0], xmp[1][0]))
        if len(points) == 2 and distance_km(*points) > 0.1:
            return "conflicting"
        return points[0] if points else "missing"
    except (TypeError, ValueError, OverflowError):
        return "incomplete"


def _nearby(cache, points):
    # Host configuration controls this one local reference file independently of the input selection.
    with fs.scope(include_hidden=True):
        root, relative = fs.locate(cache)
        path = root / relative
        before = path.stat()
        if not path.is_file() or before.st_size > MAX_BYTES:
            raise ValueError
        choices = [[] for _ in points]
        with path.open("rb") as stream:
            for i in range(250001):
                if monotonic() >= request_deadline():
                    raise ValueError
                line = stream.readline(65537)
                if not line:
                    break
                if i >= 250000 or len(line) > 65536 or stream.tell() > MAX_BYTES:
                    raise ValueError
                fields = line.decode("utf-8").rstrip("\r\n").split("\t")
                if len(fields) != 19:
                    raise ValueError
                if fields[6] != "P":
                    continue
                key, label, country, zone = fields[0], fields[1], fields[8], fields[17]
                if not key.isdecimal() or not label or any(len(v) > 200 for v in (key, label, country, zone)):
                    raise ValueError
                city = _pair(fields[4], fields[5])
                for point, best in zip(points, choices):
                    if abs(point[0] - city[0]) > 0.46:
                        continue
                    km = distance_km(point, city)
                    if km <= 50:
                        best.append((km, key, label, country, zone))
                        best.sort()
                        del best[2:]
        after = path.stat()
        if any(getattr(before, f) != getattr(after, f) for f in ("st_dev", "st_ino", "st_size", "st_mtime_ns")):
            raise ValueError
        return choices


def attach_places(pending):
    """Expose only coarse labels and provenance. A lookup failure does not discard date evidence."""
    located = []
    for row, point in pending:
        if isinstance(point, str):
            row["place"] = {"status": point}
        else:
            row["place"] = {"status": "unavailable"}
            located.append((row, point))
    if not located:
        return
    try:
        cache = Path(os.environ.get("METADATA_GEONAMES_FILE", ""))
        if not cache.is_absolute():
            return
        choices = _nearby(cache, [point for _, point in located])
    except (OSError, ValueError, RuntimeError):
        return
    for (row, _), best in zip(located, choices):
        if not best:
            row["place"] = {"status": "unmatched"}
        elif len(best) == 2 and best[1][0] - best[0][0] <= 1:
            row["place"] = {"status": "ambiguous"}
        else:
            _, key, name, country, zone = best[0]
            row["place"] = {"status": "approximate", "geoname_id": key, "label": name,
                            "country": country, "timezone": zone}
