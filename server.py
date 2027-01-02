"""Bounded file inspection and metadata tools served through MCPServer."""

import json
import mimetypes
import os
import shutil
import stat
from collections import Counter
from datetime import datetime, timezone
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

import mcp_fs_policy as fs
from mcp_tools.boundary import (
    BoundaryError, MAX_DOCUMENT_BYTES, MAX_FILE_BYTES, read_roots, MetadataMCP, PathInput, check_selection,
    configured_roots, local_path, response_within_limit, request_deadline, run_command,
)
from mcp_tools.documents import DOCUMENT_KEYS, read_document
from mcp_tools.expanded import (
    InconsistentField, Manifest, Offset, SensitiveField, date_observation, metadata_manifest, normalize_capture_plan,
    read_inconsistencies, sensitive_report,
)
from mcp_tools.landmarks import LANDMARK_TAGS, Evidence, observe, compare_landmarks
from mcp_tools.places import PLACE_TAGS, attach_places, private_point
from mcp_tools import legacy, movies, office, photos, records, webp_inventory, webp_transfer
from mcp_tools.database import query_database
from mcp_tools.workflows import ScanDepth, audit, audit_page, largest, compare, export_csv, field_status, scan, suffixes
from mcp_tools.native import (
    DEFAULT_FIELDS, FORMATS, WRITE_TARGETS, AUDIO_FORMATS, TEXT_FORMATS, FieldName, PreviewToken, SetOperation, Text, WriteField,
    format_for, query, matches, copy_plan, gps_plan, patch_plan, patch_values, read_fields, read_catalog_fields, strip_plan, write_derivative,
)

mcp = MetadataMCP(
    "metadata",
    version=package_version("mcp"),
    instructions=(
        "Use list_roots for permitted local paths. Pass absolute paths or choose "
        "input_root and output_root. Call inspect_file for filesystem, "
        "content type and Git context. Use read_document_attributes for Markdown "
        "or HTML semantics and read_metadata for selected embedded fields. "
        "Preview writes before applying them to a new destination."
    ),
)

_GIT = "git"
_READERS = {".md": "markdown", ".markdown": "markdown", ".html": "html", ".htm": "html", ".xhtml": "html"}
_CONTAINER_DOCUMENTS = {
    ".pdf", ".doc", ".dot", ".docm", ".docx", ".dotm", ".dotx",
    ".xls", ".xla", ".xlsb", ".xlsm", ".xlsx", ".xlt", ".xltm", ".xltx",
    ".ppt", ".pot", ".pps", ".pptm", ".pptx", ".potm", ".potx", ".ppsm", ".ppsx",
    ".odt", ".ods", ".odp", ".odf", ".ott", ".ots", ".otp", ".epub",
}
DocumentReader = Literal["markdown", "html"]
DocumentField = Literal["title", "creator", "date", "language", "description", "copyright", "keywords"]
DocumentFields = Annotated[list[DocumentField], Field(min_length=1, max_length=7)]
MetadataFields = Annotated[list[FieldName], Field(min_length=1, max_length=8)]
WriteFields = Annotated[list[WriteField], Field(min_length=1, max_length=4)]
Operations = Annotated[list[SetOperation], Field(min_length=1, max_length=4)]
LineNumber = Annotated[int, Field(ge=1, le=2_147_483_647)]
Latitude = Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)]
Longitude = Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]
Altitude = Annotated[float, Field(ge=-500, le=10_000, allow_inf_nan=False)]
InconsistentFields = Annotated[list[InconsistentField], Field(min_length=1, max_length=4)]
SensitiveFields = Annotated[list[SensitiveField], Field(min_length=1, max_length=2)]


def _run_readonly_command(arguments: list[str]) -> tuple[int | None, str, str, str | None]:
    if arguments[0] == _GIT:
        arguments = [
            _GIT, "--no-optional-locks", "--literal-pathspecs",
            "-c", "core.fsmonitor=false", *arguments[1:],
        ]
    try:
        code, stdout, stderr = run_command(arguments)
    except BoundaryError as exc:
        return None, "", "", str(exc)
    return code, stdout, stderr, None


def _utc_timestamp(timestamp: float) -> str:
    """Format a POSIX timestamp as an unambiguous UTC ISO-8601 value."""
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace("+00:00", "Z")


def _file_kind(mode: int) -> str:
    """Return a portable name for a stat mode's file kind."""
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISDIR(mode):
        return "directory"
    if stat.S_ISLNK(mode):
        return "symlink"
    if stat.S_ISCHR(mode):
        return "character_device"
    if stat.S_ISBLK(mode):
        return "block_device"
    if stat.S_ISFIFO(mode):
        return "fifo"
    if stat.S_ISSOCK(mode):
        return "socket"
    return "other"


def _filesystem_info(file_path: Path) -> dict:
    """Collect lstat-based attributes without following symlinks."""
    try:
        attributes = file_path.lstat()
    except FileNotFoundError:
        return {"status": "missing", "error": "Path does not exist"}
    except OSError as exc:
        return {"status": "error", "error": f"Cannot stat path: {exc}"}

    is_symlink = stat.S_ISLNK(attributes.st_mode)
    result: dict[str, Any] = {
        "status": "ok",
        "kind": _file_kind(attributes.st_mode),
        "is_symlink": is_symlink,
        "size_bytes": attributes.st_size,
        "allocated_bytes": getattr(attributes, "st_blocks", 0) * 512 if hasattr(attributes, "st_blocks") else None,
        "mode": f"0o{stat.S_IMODE(attributes.st_mode):03o}",
        "permissions": stat.filemode(attributes.st_mode),
        "timestamps": {
            "accessed_at": _utc_timestamp(attributes.st_atime),
            "modified_at": _utc_timestamp(attributes.st_mtime),
            # On Unix this is inode/status-change time; on Windows it is creation time.
            "changed_at": _utc_timestamp(attributes.st_ctime),
        },
    }
    if os.name == "posix":
        result["owner"] = {"uid": attributes.st_uid, "gid": attributes.st_gid}
    if is_symlink:
        try:
            result["symlink_target"] = os.readlink(file_path)
            result["symlink_target_exists"] = file_path.exists()
        except OSError as exc:
            result["symlink_error"] = str(exc)
    return result


def _content_type_info(file_path: Path, filesystem: dict) -> dict:
    """Use libmagic's file(1) when available; label extension fallback clearly."""
    if filesystem.get("status") != "ok":
        return {"status": "not_applicable", "reason": "Path is not accessible"}
    if filesystem.get("kind") not in {"file", "symlink"}:
        return {"status": "not_applicable", "reason": "Content detection applies to files only"}
    if filesystem.get("is_symlink") and not filesystem.get("symlink_target_exists"):
        return {"status": "not_applicable", "reason": "Symlink target does not exist"}

    resolved_path = file_path.resolve()
    file_command = shutil.which("file")
    if not file_command:
        mime_type, encoding = mimetypes.guess_type(str(file_path))
        return {
            "status": "fallback",
            "detection": "extension_fallback",
            "mime_type": mime_type,
            "encoding": encoding,
            "description": None,
            "note": "libmagic file command is unavailable; values were inferred from the extension.",
        }

    mime_rc, mime_stdout, mime_stderr, mime_error = _run_readonly_command(
        [file_command, "--brief", "--dereference", "--mime", "--", str(resolved_path)]
    )
    description_rc, description_stdout, description_stderr, description_error = _run_readonly_command(
        [file_command, "--brief", "--dereference", "--", str(resolved_path)]
    )
    if mime_error or description_error or mime_rc != 0 or description_rc != 0:
        detail = mime_error or description_error or mime_stderr.strip() or description_stderr.strip()
        return {
            "status": "error",
            "detection": "libmagic",
            "error": detail or "file command could not identify the path",
        }

    mime_value = mime_stdout.strip()
    mime_type, _, charset = mime_value.partition("; charset=")
    return {
        "status": "ok",
        "detection": "libmagic",
        "mime_type": mime_type or None,
        "encoding": charset or None,
        "description": description_stdout.strip() or None,
    }


def _git_last_commit(repo_root: str, relative_path: str) -> dict | None:
    """Return the latest commit affecting one path, following a single rename chain."""
    rc, stdout, stderr, error = _run_readonly_command(
        [
            _GIT, "-C", repo_root, "log", "-1", "--follow",
            "--format=%H%x00%an%x00%ae%x00%aI%x00%s", "--", relative_path,
        ]
    )
    if error or rc != 0:
        return {"error": error or stderr.strip() or "Could not read file history"}
    values = stdout.rstrip("\n").split("\x00") if stdout else []
    if len(values) != 5:
        return None
    return {
        "hash": values[0],
        "author": {"name": values[1], "email": values[2]},
        "authored_at": values[3],
        "subject": values[4],
    }


def _parse_git_blame(output: str) -> list[dict]:
    """Parse porcelain blame output into one compact attribution object per line."""
    lines: list[dict] = []
    current: dict[str, Any] = {}
    for raw_line in output.splitlines():
        if raw_line.startswith("\t"):
            if "final_line" in current:
                lines.append({
                    "line": current["final_line"],
                    "commit": current.get("commit"),
                    "author": {
                        "name": current.get("author"),
                        "email": current.get("author_email"),
                        "authored_at": current.get("authored_at"),
                    },
                    "summary": current.get("summary"),
                })
            current = {}
            continue
        if raw_line.startswith(("author ", "author-mail ", "author-time ", "summary ")):
            key, value = raw_line.split(" ", 1)
            mapped_key = {"author": "author", "author-mail": "author_email", "author-time": "authored_at", "summary": "summary"}[key]
            if mapped_key == "authored_at":
                current[mapped_key] = _utc_timestamp(float(value))
            else:
                current[mapped_key] = value.strip("<>")
            continue
        fields = raw_line.split()
        if len(fields) >= 3 and len(fields[0]) in {40, 64} and all(c in "0123456789abcdef" for c in fields[0].lower()):
            current = {"commit": fields[0], "final_line": int(fields[2])}
    return lines


def _git_info(file_path: Path, blame_start_line: int | None, blame_end_line: int | None) -> dict:
    """Gather read-only Git context for a file, optionally including bounded blame."""
    # Avoid interpreting Git configuration from automatically discovered drives.
    trusted = configured_roots() or [Path.home()]
    if not any(file_path.is_relative_to(base) for base in trusted):
        return {"status": "skipped", "reason": "outside_git_scope"}
    start_directory = file_path if file_path.is_dir() else file_path.parent
    rc, stdout, stderr, error = _run_readonly_command(
        [_GIT, "-C", str(start_directory), "rev-parse", "--show-toplevel"]
    )
    if error:
        return {"status": "unavailable", "error": error}
    if rc != 0:
        return {"status": "not_repository", "reason": "Path is not inside a Git work tree"}

    repo_root = stdout.strip()
    if not any(Path(repo_root).is_relative_to(base) for base in trusted):
        return {"status": "skipped", "reason": "outside_git_scope"}
    relative_path = os.path.relpath(file_path, repo_root)
    branch_rc, branch_stdout, _, _ = _run_readonly_command(
        [_GIT, "-C", repo_root, "symbolic-ref", "--quiet", "--short", "HEAD"]
    )
    head_rc, head_stdout, head_stderr, head_error = _run_readonly_command(
        [_GIT, "-C", repo_root, "rev-parse", "HEAD"]
    )
    tracked_rc, _, _, _ = _run_readonly_command(
        [_GIT, "-C", repo_root, "ls-files", "--error-unmatch", "--", relative_path]
    )
    status_rc, status_stdout, status_stderr, status_error = _run_readonly_command(
        [_GIT, "-C", repo_root, "status", "--porcelain=v1", "--untracked-files=normal", "--ignored=matching", "--", relative_path]
    )
    if status_error or status_rc != 0:
        return {"status": "error", "repository_root": repo_root, "error": status_error or status_stderr.strip()}

    porcelain = status_stdout.splitlines()[0] if status_stdout.splitlines() else ""
    xy = porcelain[:2] if porcelain else "  "
    if xy == "??":
        worktree_state = "untracked"
    elif xy == "!!":
        worktree_state = "ignored"
    elif "D" in xy:
        worktree_state = "deleted"
    elif "A" in xy:
        worktree_state = "added"
    elif "R" in xy:
        worktree_state = "renamed"
    elif porcelain:
        worktree_state = "modified"
    else:
        worktree_state = "clean"

    result: dict[str, Any] = {
        "status": "ok",
        "repository_root": repo_root,
        "relative_path": relative_path,
        "branch": branch_stdout.strip() if branch_rc == 0 else None,
        "head": head_stdout.strip() if head_rc == 0 else None,
        "head_error": (head_error or head_stderr.strip()) if head_rc != 0 else None,
        "tracked": tracked_rc == 0,
        "worktree_state": worktree_state,
        "index_status": xy[0] if porcelain else " ",
        "working_tree_status": xy[1] if porcelain else " ",
    }
    result["last_commit"] = _git_last_commit(repo_root, relative_path) if tracked_rc == 0 else None

    if blame_start_line is not None and blame_end_line is not None:
        if tracked_rc != 0:
            result["blame"] = {"status": "not_applicable", "reason": "Git does not track this path"}
        else:
            blame_rc, blame_stdout, blame_stderr, blame_error = _run_readonly_command(
                [_GIT, "-C", repo_root, "blame", "--no-textconv", "--line-porcelain", "-L", f"{blame_start_line},{blame_end_line}", "--", relative_path],

            )
            if blame_error or blame_rc != 0:
                result["blame"] = {"status": "error", "error": blame_error or blame_stderr.strip()}
            else:
                result["blame"] = {
                    "status": "ok",
                    "start_line": blame_start_line,
                    "end_line": blame_end_line,
                    "lines": _parse_git_blame(blame_stdout),
                }
    return result


@mcp.tool(structured_output=True)
def list_roots() -> dict[str, Any]:
    """Discover permitted local input and output roots. Use capabilities for read-only aliases."""
    try:
        return response_within_limit(fs.list_roots(inputs=configured_roots(), outputs=configured_roots(output=True)))
    except (BoundaryError, fs.Denied) as exc:
        return BoundaryError(exc.code, str(exc)).result()


@mcp.tool(structured_output=True)
def capabilities() -> dict[str, Any]:
    """Discover formats, archive queries, limits and aliases. Pass contract_version=1 for public tool descriptors."""
    try:
        return {"version": version(),
                "extensions": FORMATS,
                "derivative_writes": sorted(set(WRITE_TARGETS) | set(AUDIO_FORMATS.values()) |
                                            set(TEXT_FORMATS.values()) | office.WRITABLE),
                "transfer_fields": list(DEFAULT_FIELDS),
                "document_fields": office.CAPABILITIES,
                "legacy_read_only": sorted(set(legacy.FORMATS.values())),
                "record_coverage": records.COVERAGE,
                "movie_metadata": movies.capabilities(),
                "archive": ["read_burst_manifest", "compare_photo_metadata", "largest_files", "inspect_container",
                            "query_sqlite", "audit_metadata", "inventory_suffixes", "preserve_metadata",
                            "verify_metadata_record"],
                "audit_page_size": 100, "input_roots": ["default", *sorted(read_roots())],
                "output_roots": ["default"],
                "named_inputs": ["inspect_file", "read_metadata", "read_date_manifest", "search_landmarks"],
                "landmark_references": 10, "landmark_candidates": 25,
                "date_records": 10,
                "inspect_file": {"paths": 1, "glob": False, "content_bytes": MAX_FILE_BYTES},
                "document_bytes": MAX_DOCUMENT_BYTES, "scan_depth": 2, "manifest_records": 25}
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def inspect_file(
    path: PathInput,
    blame_start_line: LineNumber | None = None,
    blame_end_line: LineNumber | None = None,
    root_id: PathInput = "default",
) -> dict[str, Any]:
    """Inspect one exact local path. Optional Git blame covers at most 100 lines."""
    try:
        if blame_start_line is not None or blame_end_line is not None:
            if (
                blame_start_line is None or blame_end_line is None
                or blame_start_line < 1 or not 0 <= blame_end_line - blame_start_line < 100
            ):
                raise BoundaryError("invalid_argument", "Supply both bounds for a range of 1 to 100 lines.")
        submitted, resolved = local_path(path, inspect=True, root_id=root_id, max_bytes=None)
        filesystem = _filesystem_info(submitted)
        try:
            large = resolved.stat().st_size > MAX_FILE_BYTES
        except FileNotFoundError:
            large = False
        except PermissionError:
            return BoundaryError("permission_denied", "Access denied.").result()
        except OSError:
            return BoundaryError("unreadable", "Cannot stat input.").result()
        if large or root_id != "default":
            # Avoid traversing an archive root for Git context or disclosing host paths.
            reason = "limit_exceeded" if large else "read_only_root"
            skipped = {"status": "skipped", "reason": reason, "limit_bytes": MAX_FILE_BYTES}
            filesystem.pop("symlink_target", None)
            filesystem.pop("symlink_error", None)
            if filesystem["status"] == "error":
                filesystem["error"] = "Cannot stat input."
            return response_within_limit({
                "path": {"input": path, "root_id": root_id}, "filesystem": filesystem,
                "content_type": skipped, "git": skipped,
            })
        try:
            content_type = _content_type_info(submitted, filesystem)
        except Exception as exc:
            content_type = {"status": "error", "error": f"Content detection failed: {exc}"}
        try:
            git = _git_info(resolved, blame_start_line, blame_end_line)
        except Exception as exc:
            git = {"status": "error", "error": f"Git inspection failed: {exc}"}
        return response_within_limit({
            "path": {"input": path, "absolute": str(submitted), "resolved": str(resolved)},
            "filesystem": filesystem, "content_type": content_type, "git": git,
        })
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def read_document_attributes(
    path: PathInput,
    source_format: DocumentReader | None = None,
    fields: DocumentFields | None = None,
) -> dict[str, Any]:
    """Read selected semantic attributes from a Markdown or HTML document."""
    try:
        selected = fields if fields is not None else list(DOCUMENT_KEYS)
        check_selection(selected, 7)
        _, document = local_path(path, max_bytes=MAX_DOCUMENT_BYTES)
        extension = document.suffix.lower()
        if extension in _CONTAINER_DOCUMENTS:
            return {
                "status": "not_applicable", "code": "unsupported_format",
                "recommended_tool": "read_metadata",
            }
        reader = _READERS.get(extension)
        if reader is None:
            raise BoundaryError("unsupported_format", "The extension has no verified document reader.")
        if source_format is not None and source_format != reader:
            raise BoundaryError("invalid_argument", "The reader must match the document extension.")
        result = read_document(document, reader, selected, run_command)
        return response_within_limit(result)
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def read_metadata(path: PathInput, fields: MetadataFields | None = None, root_id: PathInput = "default") -> dict[str, Any]:
    """Read a bounded selection of canonical embedded fields from one file."""
    try:
        selected = fields if fields is not None else list(DEFAULT_FIELDS)
        check_selection(selected, 8)
        if Path(path).suffix.lower() in movies.FORMATS:
            try:
                return response_within_limit(movies.read(path, selected, root_id))
            except OSError:
                return BoundaryError("unreadable", "Cannot read the movie headers or source.").result()
        _, source = local_path(path, root_id=root_id)
        return response_within_limit(read_fields(source, selected))
    except BoundaryError as exc:
        return exc.result()


class DateInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source_id: Annotated[str, Field(min_length=1, max_length=128)]
    root_id: PathInput = "default"
    path: PathInput


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sha256: PreviewToken
    origin: Literal["user", "library", "sidecar"]
    picked: bool | None = None
    favorite: bool | None = None
    sequence: Annotated[int, Field(ge=0)] | None = None


class BurstInput(DateInput):
    selection: Selection | None = None


class PhotoPair(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    left: DateInput
    right: DateInput


def _photo_page(records, offset, limit, reader):
    try:
        if offset >= len(records):
            raise BoundaryError("invalid_argument", "Offset outside manifest.")
        deadline = request_deadline()
        rows = [reader(item, deadline) for item in records[offset:offset + limit]]
        end = offset + len(rows)
        return response_within_limit(dict(results=rows, total=len(records),
                                          next_offset=end if end < len(records) else None))
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def read_burst_manifest(
    records: Annotated[list[BurstInput], Field(min_length=1, max_length=512)],
    offset: Annotated[int, Field(ge=0)] = 0, limit: Annotated[int, Field(ge=1, le=10)] = 10,
) -> dict[str, Any]:
    """Read opaque burst groups and individual hashes. Attach only verified selection records."""
    if len({item.source_id for item in records}) != len(records):
        return BoundaryError("invalid_argument", "Source IDs must be distinct.").result()
    return _photo_page(records, offset, limit, photos.burst)


@mcp.tool(structured_output=True)
@fs.scoped
def compare_photo_metadata(
    pairs: Annotated[list[PhotoPair], Field(min_length=1, max_length=512)],
    offset: Annotated[int, Field(ge=0)] = 0, limit: Annotated[int, Field(ge=1, le=4)] = 4,
) -> dict[str, Any]:
    """Compare fixed capture, generated, authored and private fields. Join with vips by pair ID and hashes."""
    ids = [(p.left.source_id, p.right.source_id) for p in pairs]
    if len(set(ids)) != len(ids) or any(a == b for a, b in ids):
        return BoundaryError("invalid_argument", "Use distinct pair and side IDs.").result()
    return _photo_page(pairs, offset, limit, photos.compare_pair)


_DATE_EVIDENCE = {
    "capture": ("ExifIFD:DateTimeOriginal", "XMP-exif:DateTimeOriginal"),
    "offset": ("ExifIFD:OffsetTimeOriginal", "ExifIFD:OffsetTimeDigitized"),
    "fraction": ("ExifIFD:SubSecTimeOriginal",),
    "model": ("IFD0:Model", "XMP-tiff:Model"),
    "digitization": ("ExifIFD:CreateDate",),
    "container": ("QuickTime:CreateDate", "TrackCreateDate", "MediaCreateDate"),
    "modification": ("IFD0:ModifyDate", "QuickTime:ModifyDate", "XMP-xmp:ModifyDate"),
    "document": ("PDF:CreateDate", "PDF:ModifyDate"),
}


def _date_diagnostics(data):
    # ExifTool can warn without naming a field. Never assign that warning
    # to a present value or copy free-form native diagnostics into a response.
    warned = bool(data.get("Warning"))
    missing = {}
    observations = []
    for role, selectors in _DATE_EVIDENCE.items():
        for selector in selectors:
            found = [tag for tag in data if matches(tag, selector)]
            if not found:
                missing[selector] = "incomplete_read" if warned else "not_observed"
            groups = Counter(tag.partition(":")[0] for tag in found)
            for tag in found:
                multiple = groups[tag.partition(":")[0]] > 1
                observations.append(date_observation(role, tag, data[tag], multiple))
    observations.sort(key=lambda item: item["source"])
    if len(json.dumps(observations)) > 8192:
        raise BoundaryError("limit_exceeded", "Too many date values.")
    reasons = {item["code"] for item in observations if "code" in item}
    if warned:
        reasons.add("native_warning")
    return dict(status="incomplete" if warned else "ok", observations=observations,
                unavailable_fields=missing, reason_codes=sorted(reasons))


def _manifest_read(item, selectors, deadline):
    from time import monotonic

    if monotonic() >= deadline:
        raise BoundaryError("limit_exceeded", "The date request expired.")
    _, path = local_path(item.path, root_id=item.root_id)
    kind = format_for(path)
    if kind not in {"JPEG", "TIFF", "PNG", "WEBP", "PDF", "MP4"}:
        raise BoundaryError("unsupported_format", "No verified date reader.")
    before = path.stat()
    data = query(path, kind, selectors, allow_warnings=True)
    after = path.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
    ):
        raise BoundaryError("conflict", "The source changed during the read.")
    return data, after


class LandmarkInput(DateInput):
    camera_id: Annotated[str, Field(min_length=1, max_length=128, pattern=r"\S")] | None = None
    stale_position: bool = False


@mcp.tool(structured_output=True)
@fs.scoped
def search_landmarks(
    references: Annotated[list[LandmarkInput], Field(min_length=1, max_length=10)],
    candidates: Annotated[list[LandmarkInput], Field(min_length=1, max_length=25)],
    radius_m: Annotated[int, Field(ge=1, le=50000)] = 750,
    window_seconds: Annotated[int, Field(ge=0, le=86400)] = 300,
) -> dict[str, Any]:
    """Compare private positions and same-camera times. Supply known camera IDs. Review only."""
    items = references + candidates
    if len({item.source_id for item in items}) != len(items):
        return BoundaryError("invalid_argument", "Source IDs must be distinct.").result()
    deadline = request_deadline()
    evidence = []
    for item in items:
        try:
            data, _ = _manifest_read(item, LANDMARK_TAGS, deadline)
            evidence.append(observe(item, data))
        except BoundaryError as exc:
            evidence.append(Evidence(item.source_id, exc.code, exc.code))
        except OSError:
            evidence.append(Evidence(item.source_id, "unreadable", "unreadable"))
    try:
        return response_within_limit(compare_landmarks(
            evidence[:len(references)], evidence[len(references):], radius_m, window_seconds,
        ))
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def read_date_manifest(
    records: Annotated[list[DateInput], Field(min_length=1, max_length=10)], include_place: bool = False,
) -> dict[str, Any]:
    """Read dates by source ID. Opt into approximate offline place labels. Never returns coordinates."""
    if len({item.source_id for item in records}) != len(records):
        return BoundaryError("invalid_argument", "Source IDs must be distinct.").result()
    selectors = tuple(tag for group in _DATE_EVIDENCE.values() for tag in group)
    pending = []
    if include_place:
        selectors += PLACE_TAGS
    results = []
    deadline = request_deadline()
    for item in records:
        row = {"source_id": item.source_id}
        try:
            data, after = _manifest_read(item, selectors, deadline)
            row.update(filesystem_modified_ns=after.st_mtime_ns, **_date_diagnostics(data))
            if include_place:
                pending.append((row, private_point(data)))
        except BoundaryError as exc:
            row.update(status="error", code=exc.code)
        except OSError:
            row.update(status="error", code="unreadable")
        results.append(row)
    attach_places(pending)
    return response_within_limit({"results": results})


def _metadata_selection(fields):
    selected = fields if fields is not None else list(DEFAULT_FIELDS)
    check_selection(selected, 8)
    return selected


@mcp.tool(structured_output=True)
@fs.scoped
def find_missing_metadata(directory: PathInput, depth: ScanDepth = 0) -> dict[str, Any]:
    """Find files with no non-empty copyright notice across checked sources."""
    try:
        report, _ = scan(directory, depth, ["copyright"], read_catalog_fields)
        summaries = {}
        files = []
        for row in report["files"]:
            details = field_status(row, "copyright")
            status = details["status"]
            summaries.setdefault(status, []).append(row["path"])
            files.append({
                **{key: value for key, value in row.items() if key not in {"fields", "attributes", "omitted_attributes"}},
                **details,
                "present": details.get("observed_status", status) in {"present", "conflicting"},
            })
        return response_within_limit({**report, "files": files, "paths_by_status": summaries})
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def query_sqlite(
    path: PathInput, sql: Annotated[str, Field(min_length=1, max_length=8192)] | None = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 50,
) -> dict[str, Any]:
    """Inspect a closed local SQLite snapshot. Omit sql for schema, or pass one read-only SELECT.
    For format counts use SELECT extension(path), count(*) FROM files GROUP BY 1 ORDER BY 2 DESC.
    Use LIMIT and OFFSET to page. Returns columns, rows and truncated. BLOBs return lengths only.
    """
    try:
        return response_within_limit(query_database(path, sql, limit))
    except BoundaryError as exc:
        return exc.result()
    except OSError:
        return BoundaryError("unreadable", "Cannot open the snapshot.").result()


@mcp.tool(structured_output=True)
@fs.scoped
def inventory_suffixes(directory: PathInput) -> dict[str, Any]:
    """Count files, online placeholders and bytes by suffix. Check skipped paths. No content reads."""
    try:
        return response_within_limit(suffixes(directory))
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def preserve_metadata(
    source: PathInput, destination: PathInput, preview: bool = True,
    expected_preview: PreviewToken | None = None,
) -> dict[str, Any]:
    """Save private raw metadata blocks to a new .metadata.json. Review scope and exclusions first."""
    try:
        return records.preserve(source, destination, preview, expected_preview)
    except BoundaryError as exc:
        return exc.result()
    except OSError:
        return BoundaryError("unreadable", "Cannot stage or read the private record.").result()


@mcp.tool(structured_output=True)
@fs.scoped
def verify_metadata_record(source: PathInput, record: PathInput) -> dict[str, Any]:
    """Byte-check a private .metadata.json or closed JPEG .sqlite marker ledger against the original."""
    try:
        return records.verify(source, record)
    except BoundaryError as exc:
        return exc.result()
    except OSError:
        return BoundaryError("unreadable", "Cannot read the private record or source.").result()


@mcp.tool(structured_output=True)
@fs.scoped
def inventory_webp_source(source: PathInput) -> dict[str, Any]:
    """Inventory a private JPEG or PNG before WebP conversion. Check all exclusions."""
    try:
        return response_within_limit(webp_inventory.inventory(source, request_deadline()))
    except BoundaryError as exc:
        return exc.result()
    except OSError:
        return BoundaryError("unreadable", "Cannot read the private source.").result()


@mcp.tool(structured_output=True)
@fs.scoped
def transfer_webp_metadata(
    source: PathInput, staged: PathInput, destination: PathInput, record_sha256: PreviewToken,
    encoder: webp_transfer.Tool, pixel_reader: webp_transfer.Tool, preview: bool = True,
    expected_preview: PreviewToken = None, preview_sha256: PreviewToken = None,
) -> dict[str, Any]:
    """Preview private EXIF and XMP transfer. Apply only to a new WebP with both approval digests."""
    try:
        return webp_transfer.transfer(
            source, staged, destination, record_sha256, encoder, pixel_reader,
            preview, expected_preview, preview_sha256, request_deadline(),
        )
    except BoundaryError as exc:
        return BoundaryError(exc.code, "Cannot confirm the private WebP transfer.").result()
    except OSError:
        return BoundaryError("unreadable", "Cannot stage or read the private WebP.").result()
    except ValueError:
        return BoundaryError("invalid_argument", "Cannot process the private transfer.").result()


@mcp.tool(structured_output=True)
@fs.scoped
def verify_webp_metadata(
    source: PathInput, final: PathInput, source_sha256: PreviewToken,
    final_sha256: PreviewToken, preview_sha256: PreviewToken,
) -> dict[str, Any]:
    """Reopen a private source and final WebP. Compare typed fields and exact embedded payloads."""
    try:
        return response_within_limit(webp_inventory.verify(
            source, final, source_sha256, final_sha256, preview_sha256, request_deadline(),
        ))
    except BoundaryError as exc:
        return exc.result()
    except OSError:
        return BoundaryError("unreadable", "Cannot read the private pair.").result()


@mcp.tool(structured_output=True)
@fs.scoped
def largest_files(
    directory: PathInput, limit: Annotated[int, Field(ge=1, le=100)] = 20,
    destination: PathInput | None = None, preview: bool = True,
    expected_preview: PreviewToken | None = None, explorer: bool = False,
) -> dict[str, Any]:
    """Rank local and online-only files recursively by logical bytes without opening content.
    Names appear only in an optional new private JSON manifest. Preview it before apply.
    Set explorer=true with destination for ranked-folders-v1. Give the private folder
    manifest and manifest_sha256 to the Archive host for verified Windows shortcuts.
    Check skipped counts. Use ffmpeg.probe for large resident videos.
    """
    try:
        return response_within_limit(largest(directory, limit, destination, preview, expected_preview, explorer))
    except BoundaryError as exc:
        return exc.result()
    except OSError:
        return BoundaryError("unreadable", "Cannot publish the ranking.").result()


@mcp.tool(structured_output=True)
@fs.scoped
def inspect_container(path: PathInput) -> dict[str, Any]:
    """Check file signatures independently of names. Report PDF parsing and OCR candidacy separately."""
    try:
        _, file = local_path(path)
        with file.open("rb") as stream:
            header = stream.read(8192)
            if not header:
                kind = "empty"
            elif not any(header) and not any(any(block) for block in iter(lambda: stream.read(65536), b"")):
                kind = "all_zero"
            elif header.startswith(b"%PDF-"):
                kind = "pdf"
            elif header.startswith(b"%!PS"):
                kind = "postscript"
            elif header.startswith(b"SQLite format 3\x00"):
                kind = "sqlite"
            elif b"<html" in header.lower() or b"<!doctype html" in header.lower():
                kind = "html"
            else:
                kind = "unknown"
        decoded = "unsupported"
        if kind == "pdf":
            binary = shutil.which("pdfinfo")
            if binary is None:
                decoded = "backend_unavailable"
            else:
                try:
                    decoded = "ok" if run_command([binary, str(file)])[0] == 0 else "invalid"
                except BoundaryError as exc:
                    decoded = exc.code
        return dict(status="ok", detected_type=kind, extension=file.suffix.lower(), decode=decoded,
                    ocr_eligible=kind == "pdf" and decoded == "ok",
                    next_tool={"sqlite": "query_sqlite", "html": "pandoc_convert"}.get(kind))
    except BoundaryError as exc:
        return exc.result()
    except OSError:
        return BoundaryError("unreadable", "Cannot inspect the container.").result()


@mcp.tool(structured_output=True)
@fs.scoped
def audit_metadata(
    directory: PathInput, depth: ScanDepth = 0, fields: MetadataFields | None = None,
    cursor: PreviewToken | None = None, page_size: Annotated[int, Field(ge=1, le=100)] = 100,
) -> dict[str, Any]:
    """Audit selected fields by format. Pass next_cursor as cursor with unchanged settings until null."""
    try:
        selected = _metadata_selection(fields)
        return response_within_limit(audit_page(directory, depth, selected, cursor, page_size, read_catalog_fields))
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def compare_metadata(
    left: PathInput, right: PathInput, fields: MetadataFields | None = None,
) -> dict[str, Any]:
    """Compare selected canonical values and their native sources."""
    try:
        selected = _metadata_selection(fields)
        _, left_path = local_path(left)
        _, right_path = local_path(right)
        return response_within_limit(compare(
            read_catalog_fields(left_path, selected), read_catalog_fields(right_path, selected), selected,
        ))
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def export_metadata_csv(
    directory: PathInput, destination: PathInput, depth: ScanDepth = 0,
    fields: MetadataFields | None = None, preview: bool = True, expected_preview: PreviewToken | None = None,
) -> dict[str, Any]:
    """Preview or publish a UTF-8 metadata review CSV."""
    try:
        return export_csv(directory, depth, _metadata_selection(fields), destination, preview, expected_preview,
                          read_catalog_fields)
    except BoundaryError as exc:
        return exc.result()


def _write_patch(source, destination, operations, preview, expected_preview):
    try:
        values = patch_values(operations)
        result = write_derivative(source, destination, preview, expected_preview, patch_plan(values))
        return {**result, "fields": list(values)}
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def write_metadata(
    source: PathInput, destination: PathInput, operations: Operations,
    preview: bool = True, expected_preview: PreviewToken | None = None,
) -> dict[str, Any]:
    """Preview or apply up to four canonical field changes to a new derivative."""
    return _write_patch(source, destination, operations, preview, expected_preview)


@mcp.tool(structured_output=True)
@fs.scoped
def set_copyright(
    source: PathInput, destination: PathInput, copyright: Text,
    preview: bool = True, expected_preview: PreviewToken | None = None,
) -> dict[str, Any]:
    """Set a copyright notice on a new derivative."""
    operation = SetOperation(op="set", field="copyright", value=copyright)
    return _write_patch(source, destination, [operation], preview, expected_preview)


@mcp.tool(structured_output=True)
@fs.scoped
def set_author(
    source: PathInput, destination: PathInput, author: Text,
    preview: bool = True, expected_preview: PreviewToken | None = None,
) -> dict[str, Any]:
    """Set the canonical creator of a new derivative."""
    operation = SetOperation(op="set", field="creator", value=author)
    return _write_patch(source, destination, [operation], preview, expected_preview)


@mcp.tool(structured_output=True)
@fs.scoped
def set_description(
    source: PathInput, destination: PathInput, description: Text,
    preview: bool = True, expected_preview: PreviewToken | None = None,
) -> dict[str, Any]:
    """Set a description on a new derivative."""
    operation = SetOperation(op="set", field="description", value=description)
    return _write_patch(source, destination, [operation], preview, expected_preview)


@mcp.tool(structured_output=True)
@fs.scoped
def copy_metadata(
    donor: PathInput, source: PathInput, destination: PathInput, fields: WriteFields,
    preview: bool = True, expected_preview: PreviewToken | None = None,
    overwrite: Literal["reject", "replace_expected"] = "reject",
    expected_destination_sha256: PreviewToken | None = None,
) -> dict[str, Any]:
    """Copy selected unambiguous canonical fields to a verified derivative."""
    try:
        check_selection(fields, 4)
        replace = overwrite == "replace_expected"
        if replace != (expected_destination_sha256 is not None):
            raise BoundaryError("invalid_argument", "Replacement requires an expected destination digest.")
        _, donor_path = local_path(donor)
        _, output = local_path(destination, output=True, allow_existing=replace)
        if output == donor_path:
            raise BoundaryError("conflict", "The destination must differ from the donor.")
        return write_derivative(
            source, destination, preview, expected_preview, copy_plan(donor, donor_path, fields),
            expected_destination_sha256=expected_destination_sha256,
        )
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def set_gps(
    source: PathInput, destination: PathInput, latitude: Latitude, longitude: Longitude,
    altitude: Altitude | None = None,
    preview: bool = True, expected_preview: PreviewToken | None = None,
) -> dict[str, Any]:
    """Write signed coordinates to a new JPEG. Omit altitude to preserve it."""
    try:
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180) or (
            altitude is not None and not -500 <= altitude <= 10_000
        ):
            raise BoundaryError("invalid_argument", "Supply finite coordinates within the allowed ranges.")
        return write_derivative(source, destination, preview, expected_preview, gps_plan(latitude, longitude, altitude))
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def strip_metadata(
    source: PathInput, destination: PathInput, profile: Literal["photo_location_and_serials"],
    preview: bool = True, expected_preview: PreviewToken | None = None,
) -> dict[str, Any]:
    """Remove the declared location and serial tags from a new JPEG."""
    try:
        return write_derivative(source, destination, preview, expected_preview, strip_plan)
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def find_inconsistent_metadata(
    directory: PathInput, depth: ScanDepth = 0, fields: InconsistentFields | None = None,
) -> dict[str, Any]:
    """Find disagreements among checked metadata sources and flag ambiguous dates."""
    try:
        selected = fields if fields is not None else ["copyright", "creator", "date", "capture_date"]
        check_selection(selected, 4)
        report, _ = scan(directory, depth, selected, read_inconsistencies)
        return response_within_limit(audit(report, selected))
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def audit_sensitive_metadata(
    directory: PathInput, depth: ScanDepth = 0, fields: SensitiveFields | None = None,
    include_values: bool = False,
) -> dict[str, Any]:
    """Audit the declared location and device tags. Return presence by default."""
    try:
        selected = fields if fields is not None else ["location", "device_identifier"]
        check_selection(selected, 2)
        return response_within_limit(audit(sensitive_report(directory, depth, selected, include_values), selected))
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def normalize_metadata_dates(
    source: PathInput, destination: PathInput, source_offset: Offset | None = None,
    target_timezone: Literal["UTC"] = "UTC",
    preview: bool = True, expected_preview: PreviewToken | None = None,
) -> dict[str, Any]:
    """Convert a JPEG capture timestamp to UTC and preserve fractional seconds."""
    try:
        return write_derivative(
            source, destination, preview, expected_preview, normalize_capture_plan(source_offset),
        )
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def apply_metadata_manifest(records: Manifest, preview: bool = True) -> dict[str, Any]:
    """Preview or apply an ordered batch of verified metadata patches."""
    try:
        return response_within_limit(metadata_manifest(records, preview))
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
@fs.scoped
def inventory_document_metadata(
    directory: PathInput, depth: ScanDepth = 0, fields: DocumentFields | None = None,
) -> dict[str, Any]:
    """Inventory selected semantic fields in Markdown and HTML documents."""
    try:
        selected = fields if fields is not None else list(DOCUMENT_KEYS)
        check_selection(selected, 7)

        def read(path, requested):
            reader = _READERS.get(path.suffix.lower())
            if reader is None:
                raise BoundaryError("unsupported_format", "The extension has no verified document reader.")
            return read_document(path, reader, requested, run_command)

        report, _ = scan(directory, depth, selected, read)
        return response_within_limit(audit(report, selected))
    except BoundaryError as exc:
        return exc.result()


@mcp.tool()
def version() -> str:
    """Return the metadata_mcp server version."""
    return "2.6.0"


if os.environ.get("METADATA_MOVIE_TRIAL") == "1":
    import struct
    from mcp_tools import movie_transfer, native

    # Treat these as bounded projections. Raw mdhd/elng and metadata dictionaries
    # are verified independently even if the tag reader has no decoded value.
    native.MOVIE_TAGS.update(language=("MediaLanguageCode", "ExtendedLanguageTag", "XMP-dc:Language"),
                             subject=("XMP-dc:Subject", "UserData:Subject", "Keys:Subject"))

    @mcp.tool(structured_output=True)
    @fs.scoped
    def survey_movie_tables(source: PathInput) -> dict[str, Any]:
        """Inspect local sample order, edit structure and tag layout without returning tag values."""
        try:
            return response_within_limit(movie_transfer.survey(source))
        except BoundaryError as exc:
            return exc.result()
        except (OSError, ValueError, IndexError, OverflowError, struct.error):
            return BoundaryError("invalid_argument", "Unsupported movie layout.").result()

    @mcp.tool(structured_output=True)
    @fs.scoped
    def transfer_movie(
        source: PathInput, staged: PathInput, destination: PathInput,
        preview: bool = True, expected_preview: PreviewToken = None,
    ) -> dict[str, Any]:
        """Preview or apply a private MP4 transfer. Retain the original. Verify with compare_movie."""
        try:
            return response_within_limit(movie_transfer.transfer(
                source, staged, destination, preview, expected_preview))
        except BoundaryError as exc:
            return exc.result()
        except (OSError, ValueError, IndexError, OverflowError, struct.error):
            return BoundaryError("invalid_argument", "Movie layout or transfer failed.").result()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="metadata_mcp — bounded file inspection and metadata")
    parser.add_argument(
        "--transport",
        default="stdio",
        choices=["stdio", "sse"],
        help="stdio (default) for Claude Desktop/Code; sse for HTTP/SSE clients",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host for SSE transport (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Bind port for SSE transport (default: 8000)",
    )
    args = parser.parse_args()

    if args.transport == "sse":
        mcp.run(transport="sse", host=args.host, port=args.port)
    else:
        mcp.run()
