"""Fixed ExifTool queries and verified derivative writes."""

import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal
from unicodedata import category, normalize

from pydantic import BaseModel, ConfigDict, Field

from .boundary import BoundaryError, MAX_FILE_BYTES, local_path, run_command

WriteField = Literal["copyright", "creator", "description", "title"]
FieldName = Literal[
    "copyright", "creator", "description", "title", "subject", "date", "capture_date",
    "language", "keywords", "camera_model", "width", "height", "duration", "page_count",
    "location", "device_identifier",
]
DEFAULT_FIELDS: tuple[FieldName, ...] = ("copyright", "creator", "description", "title")
PreviewToken = Annotated[str, Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")]

XMP = dict(zip(DEFAULT_FIELDS, (
    "XMP-dc:Rights-x-default", "XMP-dc:Creator", "XMP-dc:Description-x-default",
    "XMP-dc:Title-x-default",
)))
PDF = {**XMP, "creator": "PDF:Author", "title": "PDF:Title"}
KEYS = dict(zip(DEFAULT_FIELDS, ("Keys:Copyright", "Keys:Author", "Keys:Description", "Keys:Title")))
FORMATS = {
    ".jpg": "JPEG", ".jpeg": "JPEG", ".tif": "TIFF", ".tiff": "TIFF", ".png": "PNG",
    ".webp": "WEBP", ".pdf": "PDF", ".mp4": "MP4", ".html": "HTML", ".htm": "HTML",
}
WRITE_TARGETS = {"JPEG": XMP, "TIFF": XMP, "PNG": XMP, "WEBP": XMP, "PDF": PDF, "MP4": KEYS}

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
    capture_date=("ExifIFD:DateTimeOriginal", "ExifIFD:OffsetTimeOriginal"),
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
    "HTML": dict(zip(DEFAULT_FIELDS, (
        ("HTML:Copyright", "HTML:Rights"), ("HTML:Author",), ("HTML:Description",), ("HTML:Title",),
    ))),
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


def exiftool(args: list[str]) -> tuple[str, str]:
    executable = os.environ.get("EXIFTOOL") or ("exiftool.exe" if os.name == "nt" else "exiftool")
    code, stdout, stderr = run_command([executable, "-config", "", *args])
    if code:
        raise BoundaryError("native_failure", "ExifTool could not complete the operation.")
    return stdout, stderr


def query(path: Path, file_format: str, tags: tuple[str, ...]) -> dict:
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
    if row.get("File:FileType") != file_format or any(key.endswith(":Error") for key in row):
        raise BoundaryError("unreadable", "The native data does not match the expected format.")
    if stderr.strip() or any(key.endswith(":Warning") for key in row):
        raise BoundaryError("native_failure", "ExifTool reported a warning for the input.")
    return {key: value for key, value in row.items() if key not in {"SourceFile", "File:FileType"}}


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
    selectors = READ_TAGS[file_format]
    tags = tuple(tag for field in fields for tag in selectors.get(field, ()))
    data = query(path, file_format, tags)
    result = {}
    for field in fields:
        if field not in selectors:
            result[field] = {"status": "unsupported", "observations": []}
            continue
        observations = []
        notices = set()
        for key, value in sorted(data.items()):
            if not any(matches(key, tag) for tag in selectors[field]):
                continue
            if field not in {"location", "device_identifier"} and len(json.dumps(value, ensure_ascii=False).encode()) > 1024:
                raise BoundaryError("limit_exceeded", "A native value exceeds the field size limit.")
            if field in {"location", "device_identifier"}:
                observation = {"present": True}
            else:
                observation = {"value": value}
            status = "present"
            if field == "copyright":
                texts = value if isinstance(value, list) else [value]
                nonempty = {normalize("NFC", text.strip()) for text in texts if isinstance(text, str) and text.strip()}
                notices.update(nonempty)
                status = "present" if nonempty else "missing"
            group, *parts = key.split(":")
            observations.append({
                "field": field, "backend": "exiftool", "native_group": group, "native_field": parts[-1],
                "source": key, "status": status, **observation,
            })
        if len(observations) > 16:
            raise BoundaryError("limit_exceeded", "A field exceeds the observation limit.")
        status = "present" if any(item["status"] == "present" for item in observations) else "missing"
        if len(notices) > 1:
            status = "conflicting"
        result[field] = {"status": status, "observations": observations}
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


def write_derivative(
    source_name: str,
    destination_name: str,
    preview: bool,
    expected_preview: str | None,
    prepare: Callable,
) -> dict:
    """Validate both paths, bind apply to a preview and publish without replacing."""
    if not preview and expected_preview is None:
        raise BoundaryError("invalid_argument", "Apply requires the token from a preview.")
    _, source = local_path(source_name)
    _, destination = local_path(destination_name, output=True)
    source_format = format_for(source)
    if format_for(destination) != source_format:
        raise BoundaryError("invalid_argument", "The destination must use the source format.")

    try:
        source_digest = file_digest(source)
        arguments, verify = prepare(source, source_format)
        plan = {
            "source": source_name, "destination": destination_name,
            "source_sha256": source_digest, "changes": arguments,
        }
        token = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
        if preview:
            return {"status": "preview", "source_sha256": source_digest, "preview_token": token}
        if token != expected_preview:
            raise BoundaryError("conflict", "The request or source has changed since preview.")

        with TemporaryDirectory(prefix=".metadata-stage-", dir=destination.parent) as staging:
            staged = Path(staging) / destination.name
            with staged.open("xb") as target:
                staged_digest = file_digest(source, copy_to=target)
            if staged_digest != source_digest:
                raise BoundaryError("conflict", "The source changed before staging.")
            stdout, stderr = exiftool(["-overwrite_original", *arguments, str(staged)])
            if stderr.strip() or not any(
                line.strip() in {"1 image files updated", "1 image files unchanged"}
                for line in stdout.splitlines()
            ):
                raise BoundaryError("native_failure", "ExifTool did not confirm the scoped edit.")
            verify(staged)
            if local_path(source_name)[1] != source or file_digest(source) != source_digest:
                raise BoundaryError("conflict", "The source changed before publication.")
            if local_path(destination_name, output=True)[1] != destination:
                raise BoundaryError("conflict", "The destination path changed before publication.")
            os.link(staged, destination)
    except FileExistsError as exc:
        raise BoundaryError("conflict", "The destination already exists.") from exc
    except OSError as exc:
        raise BoundaryError("native_failure", "Could not stage or publish the derivative.") from exc
    return {"status": "ok", "destination": destination_name}


def patch_plan(values: dict[str, str]):
    def prepare(source: Path, file_format: str):
        targets = WRITE_TARGETS.get(file_format)
        if targets is None:
            raise BoundaryError("unsupported_format", "The format has no verified write mapping.")
        selected = {targets[field]: value for field, value in values.items()}
        tags = tuple(dict.fromkeys(
            tag for native_selectors in READ_TAGS[file_format].values() for tag in native_selectors
        ))
        before = query(source, file_format, tags)
        changed = tuple(tag.removesuffix("-x-default") for tag in selected)
        for key, value in before.items():
            if any(matches(key, tag) for tag in changed) and isinstance(value, list) and len(value) > 1:
                raise BoundaryError("conflict", "The target contains more than one value.")

        def verify(staged: Path):
            after = query(staged, file_format, tags)
            for key in before.keys() | after.keys():
                if not any(matches(key, tag) for tag in changed) and before.get(key) != after.get(key):
                    raise BoundaryError("readback_mismatch", "An unselected field changed.")
            for tag, value in selected.items():
                base = tag.removesuffix("-x-default")
                actual = [item for key, item in after.items() if matches(key, base)]
                if len(actual) == 1 and isinstance(actual[0], list):
                    actual = actual[0]
                if len(actual) != 1 or str(actual[0]) != value:
                    raise BoundaryError("readback_mismatch", "A changed field did not match read-back.")

        return [f"-{tag}={value}" for tag, value in selected.items()], verify

    return prepare


def copy_plan(donor: Path, fields: list[WriteField]):
    donor_format = format_for(donor)
    if any(field not in READ_TAGS[donor_format] for field in fields):
        raise BoundaryError("unsupported_field", "A field is unavailable on the donor format.")

    def prepare(source: Path, file_format: str):
        if file_format not in WRITE_TARGETS:
            raise BoundaryError("unsupported_format", "The format has no verified write mapping.")
        data = read_fields(donor, fields)["fields"]
        operations = []
        for field in fields:
            observations = data[field]["observations"]
            values = [item["value"] for item in observations]
            values = [value[0] if isinstance(value, list) and len(value) == 1 else value for value in values]
            if not values or not all(isinstance(value, str) and value == values[0] for value in values):
                raise BoundaryError("conflict", "A donor field is missing, ambiguous or multi-valued.")
            operations.append(SetOperation(op="set", field=field, value=clean_text(values[0])))
        return patch_plan(patch_values(operations))(source, file_format)

    return prepare


def jpeg_only(file_format: str) -> None:
    if file_format != "JPEG":
        raise BoundaryError("unsupported_format", "The operation requires a JPEG source and destination.")


def strip_plan(source: Path, file_format: str):
    jpeg_only(file_format)
    selectors = ("GPS:all", *GPS, *SERIALS)
    query(source, file_format, selectors)

    def verify(staged: Path):
        result = query(staged, file_format, selectors)
        if any(matches(key, tag) for key in result for tag in selectors):
            raise BoundaryError("readback_mismatch", "A selected metadata tag remains after removal.")

    return [f"-{tag}=" for tag in selectors], verify


def gps_plan(latitude: float, longitude: float, altitude: float | None):
    def prepare(source: Path, file_format: str):
        jpeg_only(file_format)
        tags = (
            "GPS:GPSLatitude", "GPS:GPSLatitudeRef", "GPS:GPSLongitude", "GPS:GPSLongitudeRef",
            "GPS:GPSAltitude", "GPS:GPSAltitudeRef",
        )
        before = query(source, file_format, tags)
        expected = {
            tags[0]: abs(latitude), tags[1]: "S" if latitude < 0 else "N",
            tags[2]: abs(longitude), tags[3]: "W" if longitude < 0 else "E",
        }
        if altitude is not None:
            expected.update({tags[4]: abs(altitude), tags[5]: int(altitude < 0)})

        def verify(staged: Path):
            after = query(staged, file_format, tags)
            for tag in tags:
                actual = next((item for key, item in after.items() if matches(key, tag)), None)
                original = next((item for key, item in before.items() if matches(key, tag)), None)
                value = expected.get(tag, original)
                if isinstance(value, float) and isinstance(actual, (int, float)):
                    tolerance = 0.01 if tag == tags[4] else 0.000001
                    if abs(actual - value) <= tolerance:
                        continue
                if actual != value:
                    raise BoundaryError("readback_mismatch", "The GPS tags did not match read-back.")

        args = [f"-{tag}{'#' if tag == tags[5] else ''}={value}" for tag, value in expected.items()]
        return args, verify

    return prepare
