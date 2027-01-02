"""Fixed ExifTool queries and verified derivative writes."""

import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
from typing import Annotated, Literal
from unicodedata import category

from pydantic import BaseModel, ConfigDict, Field

import mcp_fs_policy as fs

from .boundary import BoundaryError, MAX_FILE_BYTES, local_path, request_deadline, response_within_limit, run_command

from . import legacy, office
from .audio import AUDIO_FORMATS, audio_patch, read_audio
from .documents import TEXT_FORMATS, HeadParser, read_document, read_text, text_patch
from .observations import notices, observation, summarize, text_values

WriteField = Literal["copyright", "creator", "description", "title"]
FieldName = Literal[
    "copyright", "creator", "description", "title", "subject", "date", "capture_date",
    "language", "keywords", "camera_model", "width", "height", "duration", "page_count",
    "location", "device_identifier",
]
DEFAULT_FIELDS: tuple[FieldName, ...] = ("copyright", "creator", "description", "title")
PreviewToken = Annotated[str, Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")]
_publish_lock = Lock()

XMP = dict(zip(DEFAULT_FIELDS, (
    "XMP-dc:Rights-x-default", "XMP-dc:Creator", "XMP-dc:Description-x-default",
    "XMP-dc:Title-x-default",
)))
PDF = {**XMP, "creator": "PDF:Author", "title": "PDF:Title"}
KEYS = dict(zip(DEFAULT_FIELDS, ("Keys:Copyright", "Keys:Author", "Keys:Description", "Keys:Title")))
FORMATS = {
    ".jpg": "JPEG", ".jpeg": "JPEG", ".tif": "TIFF", ".tiff": "TIFF", ".png": "PNG",
    ".webp": "WEBP", ".pdf": "PDF", ".mp4": "MP4",
    ".heic": "HEIC", ".heif": "HEIF", ".nef": "NEF", ".gif": "GIF", ".bmp": "BMP",
    ".mov": "MOV", ".3gp": "3GP", ".avi": "AVI", ".wmv": "WMV", ".webm": "WEBM",
    **AUDIO_FORMATS, **TEXT_FORMATS, **office.FORMATS, **legacy.FORMATS,
}
WRITE_TARGETS = {"JPEG": XMP, "TIFF": XMP, "PNG": XMP, "WEBP": XMP, "PDF": PDF, "MP4": KEYS, "MOV": KEYS, "HEIC": XMP, "GIF": XMP}

XMP_READ = {
    "copyright": ("XMP-dc:Rights*",), "creator": ("XMP-dc:Creator",),
    "description": ("XMP-dc:Description*",), "title": ("XMP-dc:Title*",),
}
GPS = tuple(f"XMP-exif:GPS{tag}" for tag in ("Latitude", "Longitude", "Altitude", "AltitudeRef"))
SERIALS = (
    "ExifIFD:SerialNumber", "ExifIFD:LensSerialNumber", "XMP-aux:SerialNumber",
    "XMP-aux:LensSerialNumber", "XMP-exifEX:SerialNumber",
)
IMAGE = {
    field: XMP_READ[field] + tags
    for field, tags in zip(DEFAULT_FIELDS, (("IFD0:Copyright",), ("IFD0:Artist",),
                                             ("IFD0:ImageDescription",), ()))
}
IMAGE.update(
    capture_date=("ExifIFD:DateTimeOriginal", "ExifIFD:OffsetTimeOriginal", "ExifIFD:SubSecTimeOriginal",
                  "XMP-exif:DateTimeOriginal"),
    camera_model=("IFD0:Model",), width=("ImageWidth",), height=("ImageHeight",),
    location=("GPS:all", *GPS), device_identifier=SERIALS,
)


def with_aliases(fields, copyright, creator, description, title=()):
    return {
        **fields,
        **{field: fields[field] + tags for field, tags in
           zip(DEFAULT_FIELDS, (copyright, creator, description, title))},
    }


IPTC = with_aliases(IMAGE, ("IPTC:CopyrightNotice",), ("IPTC:By-line",), ("IPTC:Caption-Abstract",))
READ_TAGS = {
    "JPEG": IPTC, "TIFF": IPTC, "WEBP": IMAGE,
    "PNG": with_aliases(IPTC, ("PNG:Copyright",), ("PNG:Author",), ("PNG:Description",), ("PNG:Title",)),
    "PDF": {
        **with_aliases(XMP_READ, (), ("PDF:Author",), (), ("PDF:Title",)),
        "subject": ("PDF:Subject",), "page_count": ("PDF:PageCount",),
    },
    "MP4": {
        **with_aliases(XMP_READ, ("Keys:Copyright", "ItemList:Copyright", "UserData:Copyright"),
                       ("Keys:Author", "ItemList:Artist", "UserData:Artist"),
                       ("Keys:Description", "ItemList:Description", "UserData:Description"),
                       ("Keys:Title", "ItemList:Title", "UserData:Title")),
        "duration": ("QuickTime:Duration",), "width": ("ImageWidth",),
        "height": ("ImageHeight",), "date": ("QuickTime:CreateDate",),
    },
    "HTML": {**dict(zip(DEFAULT_FIELDS, (
        ("HTML:Copyright", "HTML:Rights"), ("HTML:Author",), ("HTML:Description",), ("HTML:Title",),
    ))), "date": ("HTML:Date",)},
}


for variant in ("HEIC", "HEIF", "NEF", "GIF", "BMP"):
    READ_TAGS[variant] = IMAGE
for variant in ("MOV", "3GP"):
    READ_TAGS[variant] = READ_TAGS["MP4"]
for variant in ("AVI", "WMV", "WEBM"):
    READ_TAGS[variant] = {"width": ("ImageWidth",), "height": ("ImageHeight",),
                          "duration": ("Duration",), "title": ("Title",)}


MOVIE_TAGS = {
    **READ_TAGS["MP4"],
    "capture_date": ("Keys:CreationDate", "UserData:DateTimeOriginal", "XMP-exif:DateTimeOriginal",
                     "XMP-xmp:CreateDate", "ItemList:ContentCreateDate"),
    "camera_model": ("Keys:Model", "UserData:Model", "IFD0:Model"),
    "location": ("Keys:GPSCoordinates", "UserData:GPSCoordinates", "ItemList:GPSCoordinates", *GPS),
    "device_identifier": ("Keys:SerialNumber", *SERIALS),
    "keywords": ("Keys:Keywords", "ItemList:Keyword", "XMP-dc:Subject"),
}


def clean_text(value: str) -> str:
    if any(category(char) in {"Cc", "Cs"} for char in value):
        raise BoundaryError("invalid_argument", "Metadata text cannot contain control characters.")
    value = value.strip()
    if not value or len(value.encode("utf-8")) > 1024:
        raise BoundaryError("invalid_argument", "Supply non-empty bounded UTF-8 metadata text.")
    return value


Text = Annotated[str, Field(min_length=1, max_length=1024)]


class SetOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    op: Literal["set"]
    field: WriteField
    value: Text


def patch_values(operations: list[SetOperation]) -> dict[str, str]:
    values = {}
    for operation in operations:
        if operation.field in values:
            raise BoundaryError("invalid_argument", "Each field can be set only once.")
        value = clean_text(operation.value)
        if operation.field != "description" and len(value.encode("utf-8")) > 256:
            raise BoundaryError("limit_exceeded", "The metadata value exceeds its field limit.")
        values[operation.field] = value
    if not 1 <= len(values) <= 4:
        raise BoundaryError("invalid_argument", "Supply one to four operations.")
    return {field: values[field] for field in DEFAULT_FIELDS if field in values}


def format_for(path: Path) -> str:
    try:
        return FORMATS[path.suffix.lower()]
    except KeyError as exc:
        raise BoundaryError("unsupported_format", "The file extension has no verified native mapping.") from exc


def exiftool_command(args: list[str]) -> list[str]:
    executable = os.environ.get("EXIFTOOL") or ("exiftool.exe" if os.name == "nt" else "exiftool")
    return [executable, "-config", "", *args]


def exiftool(args: list[str]) -> tuple[str, str]:
    code, stdout, stderr = run_command(exiftool_command(args))
    if code:
        raise BoundaryError("native_failure", "ExifTool could not complete the operation.")
    return stdout, stderr


def query(path: Path, file_format: str, tags: tuple[str, ...], *, allow_warnings=False) -> dict:
    stdout, stderr = exiftool([
        "-j", "-G1:4", "-a", "-s", "-n", "-struct", "-File:FileType", "-Error", "-Warning",
        *("-" + tag for tag in dict.fromkeys(tags)), str(path),
    ])
    try:
        rows = json.loads(stdout)
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise ValueError
        row = rows[0]
    except (ValueError, RecursionError) as exc:
        raise BoundaryError("native_failure", "ExifTool returned an invalid result.") from exc
    actual = row.get("File:FileType")
    if actual in {"WEBP (lossless)", "Extended WEBP", "Extended WEBP (lossless)", "Lossless WEBP"}:
        actual = "WEBP"
    if actual != file_format or any(key.endswith(":Error") for key in row):
        raise BoundaryError("unreadable", "The native data does not match the expected format.")
    warned = bool(stderr.strip()) or any(key.endswith(":Warning") for key in row)
    if warned and not allow_warnings:
        raise BoundaryError("native_failure", "ExifTool reported a warning for the input.")
    result = {key: value for key, value in row.items()
              if key not in {"SourceFile", "File:FileType"} and not key.endswith(":Warning")}
    if warned:
        result["Warning"] = True
    return result


def matches(key: str, selector: str) -> bool:
    group, *parts = key.split(":")
    if not parts or group == "Composite":
        return False
    selected_group, separator, tag = selector.partition(":")
    if not separator:
        tag = selected_group
    elif group != selected_group:
        return False
    if tag == "all":
        return True
    native_tag = parts[-1]
    if tag.endswith("*"):
        base = tag[:-1]
        return native_tag == base or native_tag.startswith(base + "-")
    return native_tag == tag


def read_fields(path: Path, fields: list[FieldName]) -> dict:
    file_format = format_for(path)
    if file_format in office.FORMATS.values():
        return office.read_fields(path, file_format, fields)
    if file_format in legacy.FORMATS.values():
        return legacy.read_fields(path, file_format, fields, query)
    if file_format in AUDIO_FORMATS.values():
        return read_audio(path, file_format, fields, observation, summarize)
    if file_format == "MARKDOWN":
        return read_document(path, "markdown", fields)
    return read_exif_fields(path, file_format, fields)


def read_catalog_fields(path, fields, *, separate_semantic=False):
    """Use both semantic and native metadata when HTML coverage needs both."""
    try:
        native = read_fields(path, fields)
    except BoundaryError as native_error:
        if native_error.code != "backend_unavailable" or format_for(path) != "HTML":
            raise
        semantic = read_document(path, "html", fields)
        for field, details in semantic["fields"].items():
            if field in READ_TAGS["HTML"]:
                details.update(status="incomplete", observed_status=details["status"], code=native_error.code)
        return {key: value for key, value in semantic.items() if key not in {"attributes", "omitted_attributes"}}
    if native["format"] != "HTML":
        return {key: value for key, value in native.items() if key not in {"attributes", "omitted_attributes"}}
    checked = native["fields"]
    try:
        semantic = read_document(path, "html", fields)["fields"]
        if "copyright" in fields:
            head = HeadParser(read_text(path))
            copyright = checked["copyright"]
            if not head.complete or len(head.notices) != len(copyright["observations"]):
                mark_incomplete(copyright, "unverified_layout")
    except BoundaryError as exc:
        for field, details in checked.items():
            if field in READ_TAGS["HTML"]:
                mark_incomplete(details, exc.code)
        return native
    for field, details in semantic.items():
        if field not in READ_TAGS["HTML"]:
            checked[field] = details
        elif separate_semantic:
            native_details = checked[field]
            combined = summarize(field, native_details["observations"] + details["observations"])
            coverage_issue = native_details.get("coverage_issue")
            native_details.update(combined)
            if coverage_issue:
                mark_incomplete(native_details, coverage_issue)
        elif details["observations"]:
            observed = checked[field].get("observed_status", checked[field]["status"])
            if field == "copyright" and observed == "missing" and details["status"] in {"present", "conflicting"}:
                checked[field]["observations"].extend(item for item in details["observations"] if item["status"] == "present")
                mark_incomplete(checked[field], "source_disagreement")
                checked[field]["observed_status"] = details["status"]
            checked[field]["semantic_provenance"] = [
                {"backend": item["backend"], "native_group": item["native_group"],
                 "native_field": item["native_field"], "original_type": item["original_type"]}
                for item in details["observations"]
            ]
    return native


def mark_incomplete(details, reason):
    observed = details.get("observed_status", details["status"])
    details.update(status="incomplete", observed_status=observed, coverage_issue=reason)


def track_projection(data, order):
    """Resolve a QuickTime media handler only when the container confirms the group."""
    choices = {}
    for tag, value in data.items():
        if tag.startswith("Track") and tag.endswith(":HandlerType"):
            choices.setdefault(tag.split(":")[0], []).append(value)
    if not order or len(order) != len(choices):
        return {}
    result = {}
    for i, kind in enumerate(order, 1):
        group = f"Track{i}"
        reported = choices.get(group, [])
        if reported.count(kind) != 1 or any(v not in (kind, "alis", "url ") for v in reported):
            return {}
        result[group] = kind
    return result


def read_exif_fields(path, file_format, fields, *, include_sensitive=False, movie=None, track_order=None):
    selectors = MOVIE_TAGS if movie is not None else READ_TAGS[file_format]
    tags = tuple(tag for field in fields for tag in selectors.get(field, ()))
    if file_format in {"MP4", "MOV", "3GP"}:
        tags += ("HandlerType",)
        if "copyright" in fields:
            tags += ("Copyright", "Rights")
    if movie is not None:
        tags += ("Composite:Rotation",)
    data = query(path, file_format, tags, allow_warnings=True)
    warned = data.pop("Warning", False)
    if movie is not None:
        rotation = data.get("Composite:Rotation")
        if type(rotation) not in (int, float) or rotation not in (0, 90, 180, 270):
            movie["issues"].append("unverified_rotation")
            rotation = None
        if warned:
            movie["issues"].append("native_warning")
        movie["rotation_degrees"] = rotation
    track_types = {
        key.split(":")[0]: value
        for key, value in data.items() if key.startswith("Track") and key.endswith(":HandlerType")
    }
    if movie is not None and track_order is not None:
        track_types = track_projection(data,track_order)
        movie["handler_layout"] = "matched" if track_types else "unverified"
    result = {}
    for field in fields:
        if field not in selectors:
            result[field] = {"status": "unsupported", "observations": []}
            continue
        items = []
        for key, value in sorted(data.items()):
            if not any(matches(key, tag) for tag in selectors[field]):
                continue
            group, *parts = key.split(":")
            if file_format in {"MP4", "MOV", "3GP"} and field in {"width", "height"} and track_types.get(group) != "vide":
                continue
            json_type = type(value).__name__
            original_type = json_type
            if field in DEFAULT_FIELDS or field in {"subject", "camera_model", "date", "capture_date"}:
                is_list = group == "XMP-dc" and parts[-1] == "Creator"
                original_type = "list" if is_list else "str"
                if isinstance(value, (int, float)):
                    value = str(value)
                if is_list and isinstance(value, str):
                    value = [value]
            if (field == "date" or movie is not None and field == "capture_date") and value == "0000:00:00 00:00:00":
                value = None
            items.append(observation(
                field, "exiftool", group, parts[-1], value, original_type, source=key, json_type=json_type,
                include_sensitive=include_sensitive,
            ))
        details = summarize(field, items)
        if movie is not None and field != "copyright":
            values = {json.dumps(item["value"], sort_keys=True) for item in items
                      if item["status"] == "present" and "value" in item}
            if len(values) > 1:
                details["status"] = "conflicting"
        if warned:
            mark_incomplete(details, "native_warning")
        elif file_format in {"MP4", "MOV", "3GP"}:
            unverified_tracks = not track_types or set(track_types.values()) - {"vide", "soun"}
            unverified_rights = field == "copyright" and any(
                matches(key, "Copyright") or matches(key, "Rights")
                for key in data if not any(matches(key, tag) for tag in selectors[field])
            )
            if unverified_tracks or unverified_rights:
                mark_incomplete(details, "unverified_layout")
        result[field] = details
    return {"status": "ok", "backend": "exiftool", "format": file_format, "fields": result}


def file_digest(path: Path, copy_to=None) -> str:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            total += len(chunk)
            if total > MAX_FILE_BYTES:
                raise BoundaryError("limit_exceeded", "The input exceeds the file size limit.")
            digest.update(chunk)
            if copy_to is not None:
                copy_to.write(chunk)
    return digest.hexdigest()


def edit_exiftool(staged, arguments):
    stdout, stderr = exiftool(["-overwrite_original", *arguments, str(staged)])
    if stderr.strip() or not any(
        line.strip() in {"1 image files updated", "1 image files unchanged"} for line in stdout.splitlines()
    ):
        raise BoundaryError("native_failure", "ExifTool did not confirm the scoped edit.")


def write_derivative(
    source_name: str,
    destination_name: str,
    preview: bool,
    expected_preview: str | None,
    prepare: Callable,
    *,
    expected_destination_sha256: str | None = None,
) -> dict:
    """Bind a verified derivative to its preview and publish it atomically."""
    deadline = request_deadline()
    if not preview and expected_preview is None:
        raise BoundaryError("invalid_argument", "Apply requires the token from a preview.")
    _, source = local_path(source_name)
    replace = expected_destination_sha256 is not None
    _, destination = local_path(destination_name, output=True, allow_existing=replace)
    if source == destination:
        raise BoundaryError("conflict", "The destination must differ from the source.")
    source_format = format_for(source)
    if format_for(destination) != source_format:
        raise BoundaryError("invalid_argument", "The destination must use the source format.")

    try:
        def check_destination():
            if local_path(destination_name, output=True, allow_existing=replace)[1] != destination:
                raise BoundaryError("conflict", "The destination path changed.")
            if replace and (not destination.is_file() or file_digest(destination) != expected_destination_sha256):
                raise BoundaryError("conflict", "The destination does not match the expected digest.")

        check_destination()
        source_digest = file_digest(source)
        prepared = prepare(source, source_format)
        arguments, verify = prepared[:2]
        editor = prepared[2] if len(prepared) >= 3 else None
        details = prepared[3] if len(prepared) == 4 else {}
        plan = {
            "source": source_name, "destination": destination_name,
            "resolved_paths": [str(source), str(destination)],
            "source_sha256": source_digest, "changes": arguments,
        }
        if replace:
            plan["destination_sha256"] = expected_destination_sha256
        token = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
        if preview:
            return response_within_limit({
                "status": "preview", "source_sha256": source_digest, "preview_token": token,
                **details,
            })
        if token != expected_preview:
            raise BoundaryError("conflict", "The request or source has changed since preview.")

        with TemporaryDirectory(prefix=".metadata-stage-", dir=destination.parent) as staging:
            staged = Path(staging) / destination.name
            with staged.open("xb") as target:
                staged_digest = file_digest(source, copy_to=target)
            if staged_digest != source_digest:
                raise BoundaryError("conflict", "The source changed before staging.")
            if editor is None:
                edit_exiftool(staged, arguments)
            else:
                editor(staged)
            verified = verify(staged) or {}
            result = response_within_limit({"status": "ok", "destination": destination_name, **details, **verified})
            if local_path(source_name)[1] != source or file_digest(source) != source_digest:
                raise BoundaryError("conflict", "The source changed before publication.")
            with _publish_lock:
                check_destination()
                if monotonic() >= deadline:
                    raise BoundaryError("limit_exceeded", "The request expired before publication.")
                if replace:
                    os.replace(staged, destination)
                else:
                    fs.publish(staged, destination)
    except FileExistsError as exc:
        raise BoundaryError("conflict", "The destination already exists.") from exc
    except OSError as exc:
        raise BoundaryError("native_failure", "Could not stage or publish the derivative.") from exc
    return result


# These entries describe file layout or records generated by the editor.
LAYOUT_TAGS = {
    "StripOffsets", "TileOffsets", "ThumbnailOffset", "PreviewImageStart",
    "OtherImageStart", "JpgFromRawStart", "MediaDataOffset", "WebP_Flags", "HandlerType",
}
IFD0_DEFAULTS = {
    ("IFD0", "ResolutionUnit"): [1], ("IFD0", "XResolution"): [1],
    ("IFD0", "YResolution"): [1], ("IFD0", "YCbCrPositioning"): [1],
}
EXIF_IFD_DEFAULTS = {
    ("ExifIFD", "ColorSpace"): [65535], ("ExifIFD", "ComponentsConfiguration"): ["1 2 3 0"],
    ("ExifIFD", "ExifVersion"): ["0232"], ("ExifIFD", "FlashpixVersion"): ["0100"],
}


def preserved_native(data, changed):
    snapshot = {}
    for key, value in data.items():
        if any(matches(key, tag) for tag in changed):
            continue
        group, *parts = key.split(":")
        tag = parts[-1]
        if group in {"File", "System", "ExifTool", "Composite"} or tag in LAYOUT_TAGS:
            continue
        if key == "XMP-x:XMPToolkit":
            continue
        identity = (group, tag)
        values = snapshot.setdefault(identity, [])
        if group == "RIFF" and tag in {"ImageWidth", "ImageHeight"} and value in values:
            continue
        values.append(value)
    return snapshot


def patch_plan(values: dict[str, str]):
    def prepare(source: Path, file_format: str):
        if file_format in office.FORMATS.values():
            return reporting_patch(source, values, *office.patch(source, file_format, values))
        if file_format in AUDIO_FORMATS.values():
            arguments, verify, edit = audio_patch(source, file_format, values)
            return reporting_patch(source, values, arguments, verify, edit)
        if file_format in {"HTML", "MARKDOWN"}:
            arguments, verify, edit = text_patch(source, file_format, values, read_exif_fields)
            return reporting_patch(source, values, arguments, verify, edit)
        targets = WRITE_TARGETS.get(file_format)
        if targets is None:
            raise BoundaryError("unsupported_format", "The format has no verified write mapping.")
        selected = {targets[field]: value for field, value in values.items()}
        tags = ("all",)
        before = query(source, file_format, tags)
        changed = tuple(tag.removesuffix("-x-default") for tag in selected)
        for key, value in before.items():
            if any(matches(key, tag) for tag in changed) and isinstance(value, list) and len(value) > 1:
                raise BoundaryError("conflict", "The target contains more than one value.")

        def verify(staged: Path):
            after = query(staged, file_format, tags)
            if preserved_native(before, changed) != preserved_native(after, changed):
                raise BoundaryError("readback_mismatch", "An unselected native tag changed.")
            for tag, value in selected.items():
                base = tag.removesuffix("-x-default")
                actual = [item for key, item in after.items() if matches(key, base)]
                if len(actual) == 1 and isinstance(actual[0], list):
                    actual = actual[0]
                if len(actual) != 1 or str(actual[0]) != value:
                    raise BoundaryError("readback_mismatch", "A changed field did not match read-back.")

        return reporting_patch(
            source, values, selected, verify,
            lambda staged: edit_exiftool(staged, [f"-{tag}={value}" for tag, value in selected.items()]),
        )

    return prepare


def reporting_patch(source, values, targets, verify, edit):
    def read(path):
        return read_fields(path, list(values))["fields"]

    before = read(source)

    def verify_and_report(staged):
        verify(staged)
        return {"after": read(staged)}

    return targets, verify_and_report, edit, {"targets": list(targets), "before": before}


def copy_plan(donor_name: str, donor: Path, fields: list[WriteField]):
    def prepare(source: Path, file_format: str):
        digest = file_digest(donor)
        data = read_catalog_fields(donor, fields, separate_semantic=True)["fields"]
        operations = []
        for field in fields:
            details = data[field]
            if details["status"] == "unsupported":
                raise BoundaryError("unsupported_field", "A selected field is unavailable on the donor format.")
            values = set()
            for item in details["observations"]:
                if item["status"] != "present":
                    continue
                value = item["value"]
                if isinstance(value, list):
                    if len(value) != 1:
                        raise BoundaryError("conflict", "A selected donor field has multiple values.")
                    value = value[0]
                values.update(notices(value) if field == "copyright" else text_values(value))
            if details["status"] != "present" or len(values) != 1:
                raise BoundaryError("conflict", "A donor field is missing, ambiguous or multi-valued.")
            operations.append(SetOperation(op="set", field=field, value=clean_text(next(iter(values)))))
        arguments, verify, edit, details = patch_plan(patch_values(operations))(source, file_format)

        def check_donor():
            if local_path(donor_name)[1] != donor or file_digest(donor) != digest:
                raise BoundaryError("conflict", "The donor changed during the copy.")

        def verify_copy(staged):
            result = verify(staged)
            check_donor()
            return result

        check_donor()
        return {"patch": arguments, "donor": donor_name, "resolved_donor": str(donor), "donor_sha256": digest}, verify_copy, edit, {
            **details, "donor_sha256": digest,
        }

    return prepare


def jpeg_only(file_format: str) -> None:
    if file_format != "JPEG":
        raise BoundaryError("unsupported_format", "The operation requires a JPEG source and destination.")


def strip_plan(source: Path, file_format: str):
    jpeg_only(file_format)
    selectors = ("GPS:all", *GPS, *SERIALS)
    before = query(source, file_format, ("all", *selectors))
    checked = preserved_native(before, selectors)

    def verify(staged: Path):
        result = query(staged, file_format, ("all", *selectors))
        if any(matches(key, tag) for key in result for tag in selectors):
            raise BoundaryError("readback_mismatch", "A selected metadata tag remains after removal.")
        unchanged = preserved_native(result, selectors)
        expected = checked.copy()
        # ExifTool drops an EXIF directory when only its default fields remain.
        groups = {group for group, _ in unchanged}
        for key, value in (IFD0_DEFAULTS | EXIF_IFD_DEFAULTS).items():
            if key[0] not in groups and expected.get(key) == value:
                del expected[key]
        if unchanged != expected:
            raise BoundaryError("readback_mismatch", "An unselected native tag changed.")
        return {"remaining_selected_tags": []}

    details = {
        "checked_tags": list(selectors),
        "coverage": "Limited to the declared JPEG tags. Other tags and embedded data may identify the source.",
    }
    return [f"-{tag}=" for tag in selectors], verify, None, details


def gps_plan(latitude: float, longitude: float, altitude: float | None):
    def prepare(source: Path, file_format: str):
        jpeg_only(file_format)
        tags = (
            "GPS:GPSLatitude", "GPS:GPSLatitudeRef", "GPS:GPSLongitude", "GPS:GPSLongitudeRef",
            "GPS:GPSAltitude", "GPS:GPSAltitudeRef",
        )
        before = query(source, file_format, ("all", *tags))
        expected = {
            tags[0]: abs(latitude), tags[1]: "S" if latitude < 0 else "N",
            tags[2]: abs(longitude), tags[3]: "W" if longitude < 0 else "E",
        }
        if altitude is not None:
            expected.update({tags[4]: abs(altitude), tags[5]: int(altitude < 0)})
        checked = preserved_native(before, tuple(expected))

        def verify(staged: Path):
            after = query(staged, file_format, ("all", *tags))
            unchanged = preserved_native(after, tuple(expected))
            # ExifTool adds mandatory EXIF defaults when it creates these groups.
            defaults = {**IFD0_DEFAULTS, ("GPS", "GPSVersionID"): ["2 3 0 0"]}
            for key, value in defaults.items():
                if key not in checked and unchanged.get(key) == value:
                    del unchanged[key]
            if unchanged != checked:
                raise BoundaryError("readback_mismatch", "An unselected native tag changed.")
            for tag in tags:
                if tag not in expected:
                    continue
                values = [item for key, item in after.items() if matches(key, tag)]
                if len(values) != 1:
                    raise BoundaryError("readback_mismatch", "The GPS tag does not have one verified value.")
                actual, value = values[0], expected[tag]
                if isinstance(value, float) and isinstance(actual, (int, float)):
                    tolerance = 0.01 if tag == tags[4] else 0.000001
                    if abs(actual - value) <= tolerance:
                        continue
                if actual != value:
                    raise BoundaryError("readback_mismatch", "The GPS tags did not match read-back.")
            return {"verified_tags": list(expected)}

        args = [f"-{tag}{'#' if tag == tags[5] else ''}={value}" for tag, value in expected.items()]
        return args, verify

    return prepare
