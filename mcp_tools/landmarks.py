"""Private, request-local comparisons for landmark review."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from .boundary import BoundaryError
from .expanded import DATE_TAGS, TIMESTAMP_PATTERN, one_tag, parse_instant
from .places import PLACE_TAGS, distance_km, private_point

CAPTURE_TAGS = DATE_TAGS + ("XMP-exif:DateTimeOriginal",)
LANDMARK_TAGS = PLACE_TAGS + CAPTURE_TAGS


def _clock(value, offset=None, fraction=None):
    # Keep local camera readings separate from instants with known offsets.
    match = TIMESTAMP_PATTERN.fullmatch(value.strip())
    if not match:
        raise ValueError
    floating = offset is None and match.groups()[-1] is None
    instant, digits = parse_instant(value, "Z" if floating else offset, fraction)
    if len(digits) > 6:
        raise ValueError
    return instant.replace(tzinfo=None if floating else instant.tzinfo,
                           microsecond=int(digits.ljust(6, "0")))


def _capture(data):
    try:
        date, offset, fraction, xmp = (one_tag(data, tag) for tag in CAPTURE_TAGS)
        if date is None and (offset is not None or fraction is not None):
            return "incomplete", None
        clocks = []
        if date is not None:
            clocks.append(_clock(date, offset, fraction))
        if xmp is not None:
            clocks.append(_clock(xmp))
        if not clocks:
            return "missing", None
        if len(set(clocks)) > 1:
            return "conflicting", None
        return ("ok" if clocks[0].tzinfo else "floating"), clocks[0]
    except BoundaryError:
        return "conflicting", None
    except (ValueError, OverflowError):
        return "incomplete", None


@dataclass(frozen=True)
class Evidence:
    source_id: str
    position_status: str
    time_status: str
    point: tuple[float, float] | None = None
    camera: str | None = None
    clock: datetime | None = None

    def public(self):
        return dict(source_id=self.source_id, position_status=self.position_status, time_status=self.time_status)


def observe(item, data):
    point = private_point(data)
    if item.stale_position:
        position, point = "stale", None
    elif isinstance(point, str):
        position, point = point, None
    else:
        position = "ok"
    time, clock = _capture(data) if item.camera_id else ("unknown_camera", None)
    return Evidence(item.source_id, position, time, point, item.camera_id, clock)


def _band(metres):
    for bound in (25, 100, 250, 500, 750, 1000, 5000):
        if metres <= bound:
            return f"le_{bound}m"
    return "gt_5000m"


def compare_landmarks(references, candidates, radius_m, window_seconds):
    counts = Counter(item.point for item in references + candidates if item.point is not None)
    coverage = {}
    for name, items in (("references", references), ("candidates", candidates)):
        coverage[name] = len(items)
        coverage["located_" + name] = sum(item.point is not None for item in items)
        coverage["timed_" + name] = sum(item.clock is not None for item in items)

    results = []
    for item in candidates:
        row = dict(item.public(), nearest_reference_id=None, distance_band=None, within_radius=False,
                   repeated_position=counts[item.point] > 1, time_reference_id=None, time_delta_seconds=None,
                   within_window=False)
        if item.point is not None:
            distances = [(distance_km(item.point, ref.point) * 1000, ref.source_id)
                         for ref in references if ref.point is not None]
            if distances:
                distance, nearest = min(distances, key=lambda pair: pair[0])
                row.update(nearest_reference_id=nearest, distance_band=_band(distance),
                           within_radius=distance <= radius_m)
            else:
                row["position_status"] = "no_reference"

        if item.clock is not None:
            same = [ref for ref in references if ref.clock is not None and item.camera == ref.camera]
            deltas = [(item.clock - ref.clock, ref.source_id) for ref in same
                      if item.clock.tzinfo == ref.clock.tzinfo]
            if deltas:
                delta, nearest = min(deltas, key=lambda pair: abs(pair[0]))
                seconds = delta.total_seconds()
                row.update(time_reference_id=nearest, time_delta_seconds=seconds,
                           within_window=abs(seconds) <= window_seconds)
            else:
                row["time_status"] = "incompatible_clock" if same else "no_reference"
        results.append(row)
    return dict(references=[item.public() for item in references], results=results, coverage=coverage,
                unknown_position=[item.source_id for item in candidates if item.point is None])
