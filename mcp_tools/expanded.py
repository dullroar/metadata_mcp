"""Bounded audits and transactions for the expanded metadata catalog."""

import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from time import monotonic
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .boundary import BoundaryError, MAX_RESPONSE_BYTES, PathInput, local_path, request_deadline
from .native import (
    FORMATS, READ_TAGS, PreviewToken, SetOperation, format_for, jpeg_only, matches,
    patch_plan, patch_values, preserved_native, query, read_catalog_fields, read_exif_fields,
    write_derivative,
)
from .observations import notices, text_values
from .workflows import MAX_SCAN_BYTES, scan

Offset = Annotated[str, Field(pattern=r"^[+-](?:(?:0[0-9]|1[0-3]):[0-5][0-9]|14:00)$")]
InconsistentField = Literal["copyright", "creator", "date", "capture_date"]
SensitiveField = Literal["location", "device_identifier"]
DATE_TAG = "ExifIFD:DateTimeOriginal"
OFFSET_TAG = "ExifIFD:OffsetTimeOriginal"
FRACTION_TAG = "ExifIFD:SubSecTimeOriginal"
DATE_TAGS = (DATE_TAG, OFFSET_TAG, FRACTION_TAG)
OFFSET_PATTERN = re.compile(r"([+-])(\d{2}):(\d{2})", re.ASCII)
TIMESTAMP_PATTERN = re.compile(
    r"(\d{4})([-:])(\d{2})\2(\d{2})[ T](\d{2}):(\d{2}):(\d{2})"
    r"(?:\.(\d+))?\s*(Z|[+-]\d{2}:\d{2})?", re.ASCII,
)


def parse_offset(value):
    if value == "Z":
        return timezone.utc
    match = OFFSET_PATTERN.fullmatch(value)
    if not match:
        raise ValueError
    sign, hours, minutes = match.groups()
    hours, minutes = int(hours), int(minutes)
    if hours > 14 or minutes > 59 or (hours == 14 and minutes) or value == "-00:00":
        raise ValueError
    delta = timedelta(hours=hours, minutes=minutes)
    return timezone(-delta if sign == "-" else delta)


def parse_instant(value, offset=None, fraction=None):
    match = TIMESTAMP_PATTERN.fullmatch(value.strip())
    if not match:
        raise ValueError
    year, _, month, day, hour, minute, second, inline_fraction, inline_offset = match.groups()
    if (inline_offset and offset is not None) or (inline_fraction and fraction is not None):
        raise ValueError
    resolved_offset = inline_offset or offset
    if resolved_offset is None:
        raise ValueError
    digits = inline_fraction or fraction or ""
    if fraction is not None and not re.fullmatch(r"[0-9]{1,32}", fraction):
        raise ValueError
    timestamp = datetime(*map(int, (year, month, day, hour, minute, second)),
                         tzinfo=parse_offset(resolved_offset))
    return timestamp.astimezone(timezone.utc), digits.rstrip("0")


def date_observation(role, source, raw, multiple):
    """Report the usability of this value independently of native query coverage."""
    result = dict(role=role, source=source, raw=raw, status="accepted")
    if multiple:
        return dict(result, status="unavailable", code="multiple_values")
    if role == "fraction":
        if type(raw) in (str, int) and re.fullmatch(r"[0-9]{1,32}", str(raw)):
            return dict(result, digits=str(raw), precision=len(str(raw)))
        return dict(result, status="unavailable", code="invalid_fraction")
    if role == "model":
        if type(raw) in (str, int) and str(raw).strip():
            return result
        return dict(result, status="unavailable", code="invalid_model")
    try:
        if not isinstance(raw, str):
            raise ValueError
        if role == "offset":
            parse_offset(raw)
        elif re.fullmatch(r"[0-9]{4}([-:])[0-9]{2}\1[0-9]{2}", raw):
            datetime.fromisoformat(raw.replace(":", "-"))
        else:
            # Accept minute precision for the archive reader. Keep the original
            # precision and offset (including a floating clock) in raw.
            text = re.sub(r"([ T][0-9]{2}:[0-9]{2})(?=Z?$|[+-])", r"\1:00", raw.strip())
            match = TIMESTAMP_PATTERN.fullmatch(text)
            if not match:
                raise ValueError
            parse_instant(text, None if match.groups()[-1] else "Z")
    except (ValueError, OverflowError):
        return dict(result, status="unavailable", code="invalid_offset" if role == "offset" else "invalid_date")
    return result


def one_tag(data, tag, *, required=False):
    values = [value for key, value in data.items() if matches(key, tag)]
    if len(values) > 1 or (required and not values):
        raise BoundaryError("conflict", "The capture timestamp is missing or has multiple native values.")
    return str(values[0]) if values else None


def normalize_capture_plan(source_offset):
    if source_offset is not None:
        try:
            parse_offset(source_offset)
        except ValueError as exc:
            raise BoundaryError("invalid_argument", "Supply a valid explicit source offset.") from exc

    def prepare(source, file_format):
        jpeg_only(file_format)
        selectors = ("all", *DATE_TAGS)
        before = query(source, file_format, selectors)
        date = one_tag(before, DATE_TAG, required=True)
        existing_offset = one_tag(before, OFFSET_TAG)
        fraction = one_tag(before, FRACTION_TAG)
        if existing_offset is not None and source_offset is not None and existing_offset != source_offset:
            raise BoundaryError("conflict", "The supplied offset differs from the embedded offset.")
        offset = existing_offset if existing_offset is not None else source_offset
        try:
            if not re.fullmatch(r"[0-9]{4}:[0-9]{2}:[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", date):
                raise ValueError
            instant = parse_instant(date, offset, fraction)
        except (ValueError, OverflowError) as exc:
            raise BoundaryError("conflict", "The capture timestamp needs a valid date and explicit offset.") from exc
        normalized = instant[0].isoformat(sep=" ", timespec="seconds")[:19].replace("-", ":", 2)
        changed = (DATE_TAG, OFFSET_TAG)

        def verify(staged):
            after = query(staged, file_format, selectors)
            if (
                one_tag(after, DATE_TAG) != normalized or one_tag(after, OFFSET_TAG) != "+00:00"
                or preserved_native(before, changed) != preserved_native(after, changed)
            ):
                raise BoundaryError("readback_mismatch", "The normalized capture timestamp did not verify.")
            return {"verified_tags": list(DATE_TAGS)}

        return [f"-{DATE_TAG}={normalized}", f"-{OFFSET_TAG}=+00:00"], verify, None, {
            "original": {"date": date, "offset": existing_offset, "subseconds": fraction,
                         "effective_offset": offset, "backend": "exiftool", "native_group": "ExifIFD"},
            "normalized": {"date": normalized, "offset": "+00:00", "subseconds": fraction},
        }

    return prepare


def comparable_dates(observations, field):
    companions = {tag: [] for tag in (OFFSET_TAG, FRACTION_TAG)}
    timestamps = []
    for item in observations:
        source = item.get("source", "")
        for tag, values in companions.items():
            if matches(source, tag):
                values.append(item["value"])
                break
        else:
            timestamps.append(item)
    exif_count = sum(matches(item.get("source", ""), DATE_TAG) for item in timestamps)
    ambiguous_companions = bool(
        field == "capture_date" and any(companions.values())
        and (exif_count != 1 or any(len(values) > 1 for values in companions.values()))
    )
    ambiguous = ambiguous_companions
    instants = set()
    for item in timestamps:
        is_exif = matches(item.get("source", ""), DATE_TAG)
        if is_exif and ambiguous_companions:
            continue
        values = item["value"] if isinstance(item["value"], list) else [item["value"]]
        offset, fraction = (companions[tag][0] if is_exif and companions[tag] else None
                            for tag in (OFFSET_TAG, FRACTION_TAG))
        for value in values:
            try:
                if not isinstance(value, str):
                    raise ValueError
                instants.add(parse_instant(value, offset, fraction))
            except (ValueError, OverflowError):
                ambiguous = True
    return len(instants) > 1, ambiguous


def read_inconsistencies(path, fields):
    result = read_catalog_fields(path, fields, separate_semantic=True)
    for field, details in result["fields"].items():
        if details["status"] == "unsupported":
            continue
        observations = [item for item in details["observations"] if item["status"] == "present"]
        if field == "copyright":
            conflict = len(set().union(*(notices(item["value"]) for item in observations))) > 1
            ambiguous = False
        elif field == "creator":
            values = {frozenset(text_values(item["value"])) for item in observations} - {frozenset()}
            conflict, ambiguous = len(values) > 1, False
        else:
            conflict, ambiguous = comparable_dates(observations, field)
        if conflict:
            observed = "conflicting"
        elif ambiguous:
            observed = "ambiguous"
        else:
            observed = "consistent" if observations else "missing"
        if details["status"] == "incomplete":
            details["observed_status"] = observed
        else:
            details["status"] = observed
        if ambiguous:
            details["ambiguous_dates"] = True
    return result


def sensitive_report(directory, depth, fields, include_values):
    def read(path, selected):
        file_format = format_for(path)
        if not all(field in READ_TAGS.get(file_format, {}) for field in selected):
            raise BoundaryError("unsupported_format", "The format has no verified sensitive metadata mapping.")
        return read_exif_fields(path, file_format, selected, include_sensitive=include_values)

    report, _ = scan(directory, depth, fields, read)
    return {
        **report, "include_values": include_values,
        "coverage": {fmt: {field: list(tags[field]) for field in fields}
                     for fmt, tags in READ_TAGS.items() if all(field in tags for field in fields)},
        "limitations": "Coverage is limited to the listed native tags. Other tags and embedded data may contain sensitive values.",
    }


class ManifestRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: PathInput
    destination: PathInput
    operations: Annotated[list[SetOperation], Field(min_length=1, max_length=4)]
    expected_preview: PreviewToken | None = None


MAX_MANIFEST_RECORDS = 25
Manifest = Annotated[list[ManifestRecord], Field(min_length=1, max_length=MAX_MANIFEST_RECORDS)]


def metadata_manifest(records, preview):
    if not 1 <= len(records) <= MAX_MANIFEST_RECORDS:
        raise BoundaryError("invalid_argument", "Supply one to 25 manifest records.")
    path_bytes = sum(len(json.dumps([record.source, record.destination])) for record in records)
    # Reserve room for the status, token, digest, and target names or error on each row.
    if path_bytes + 1024 * len(records) + 1024 > MAX_RESPONSE_BYTES:
        raise BoundaryError("limit_exceeded", "The manifest paths exceed the response size budget.")
    deadline = request_deadline()
    prepared = []
    sources, destinations = set(), set()
    total_bytes = 0
    for record in records:
        if not preview and record.expected_preview is None:
            raise BoundaryError("invalid_argument", "Apply requires a preview token for every record.")
        values = patch_values(record.operations)
        _, source = local_path(record.source)
        _, destination = local_path(record.destination, output=True, allow_existing=True)
        source_format = FORMATS.get(source.suffix.lower())
        if source_format is not None and FORMATS.get(destination.suffix.lower()) != source_format:
            raise BoundaryError("invalid_argument", "Each manifest destination must use its source format.")
        if destination in destinations:
            raise BoundaryError("conflict", "The manifest contains duplicate destinations.")
        sources.add(source)
        destinations.add(destination)
        try:
            total_bytes += source.stat().st_size
        except OSError as exc:
            raise BoundaryError("conflict", "A manifest source changed during validation.") from exc
        if total_bytes > MAX_SCAN_BYTES:
            raise BoundaryError("limit_exceeded", "The manifest exceeds the total input size limit.")
        prepared.append((record, values))
    if sources & destinations:
        raise BoundaryError("conflict", "A manifest destination also serves as an input.")

    files = []
    for record, values in prepared:
        try:
            if monotonic() >= deadline:
                raise BoundaryError("limit_exceeded", "The manifest request deadline expired.")
            result = write_derivative(
                record.source, record.destination, preview, record.expected_preview, patch_plan(values),
            )
            result = {key: result[key] for key in ("status", "preview_token", "source_sha256", "targets") if key in result}
        except BoundaryError as exc:
            result = exc.result()
        files.append({"source": record.source, "destination": record.destination, **result})
    counts = Counter(row["status"] for row in files)
    return {"status": "incomplete" if counts["error"] else "preview" if preview else "ok",
            "counts": dict(counts), "files": files}
