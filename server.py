"""Bounded file inspection and metadata tools served through FastMCP."""

import json
import mimetypes
import os
import shutil
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field

from mcp_tools.boundary import (
    BoundaryError, MAX_DOCUMENT_BYTES, MetadataMCP, PathInput, check_selection,
    local_path, response_within_limit, run_command,
)
from mcp_tools.native import (
    DEFAULT_FIELDS, FieldName, PreviewToken, SetOperation, Text, WriteField,
    copy_plan, gps_plan, patch_plan, patch_values, read_fields, strip_plan, write_derivative,
)

mcp = MetadataMCP(
    "metadata",
    instructions=(
        "Use root-relative local paths. Call inspect_file for filesystem, "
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
_DOCUMENT_KEYS = {
    "title": ("title",), "creator": ("author",), "date": ("date",), "language": ("lang",),
    "description": ("description",), "copyright": ("copyright", "rights"), "keywords": ("keywords",),
}
DocumentFields = Annotated[list[DocumentField], Field(min_length=1, max_length=7)]
MetadataFields = Annotated[list[FieldName], Field(min_length=1, max_length=8)]
WriteFields = Annotated[list[WriteField], Field(min_length=1, max_length=4)]
Operations = Annotated[list[SetOperation], Field(min_length=1, max_length=4)]
LineNumber = Annotated[int, Field(ge=1, le=2_147_483_647)]
Latitude = Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)]
Longitude = Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]
Altitude = Annotated[float, Field(ge=-500, le=10_000, allow_inf_nan=False)]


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


def _pandoc_inline_text(inlines: list[dict]) -> str:
    """Render common Pandoc inline nodes to compact plain text for metadata values."""
    output: list[str] = []
    for inline in inlines:
        node_type = inline.get("t")
        contents = inline.get("c")
        if node_type == "Str":
            output.append(str(contents))
        elif node_type == "Space":
            output.append(" ")
        elif node_type in {"SoftBreak", "LineBreak"}:
            output.append("\n")
        elif node_type in {"Code", "Math", "RawInline"} and isinstance(contents, list) and len(contents) > 1:
            output.append(str(contents[1]))
        elif node_type in {"Emph", "Strong", "Strikeout", "SmallCaps", "Underline", "Span"}:
            nested = contents[-1] if isinstance(contents, list) else contents
            if isinstance(nested, list):
                output.append(_pandoc_inline_text(nested))
        elif node_type in {"Link", "Image"} and isinstance(contents, list):
            nested = contents[-2] if len(contents) > 1 else []
            if isinstance(nested, list):
                output.append(_pandoc_inline_text(nested))
        elif node_type in {"Cite", "Quoted"} and isinstance(contents, list):
            nested = contents[-1] if contents else []
            if isinstance(nested, list):
                output.append(_pandoc_inline_text(nested))
    return "".join(output).strip()


def _pandoc_blocks_text(blocks: list[dict]) -> str:
    """Render common Pandoc block nodes to compact plain text for metadata values."""
    output: list[str] = []
    for block in blocks:
        node_type = block.get("t")
        contents = block.get("c")
        text = ""
        if node_type in {"Plain", "Para"} and isinstance(contents, list):
            text = _pandoc_inline_text(contents)
        elif node_type == "Header" and isinstance(contents, list) and len(contents) > 2:
            text = _pandoc_inline_text(contents[2])
        elif node_type == "CodeBlock" and isinstance(contents, list) and len(contents) > 1:
            text = str(contents[1])
        elif node_type == "BlockQuote" and isinstance(contents, list):
            text = _pandoc_blocks_text(contents)
        if text:
            output.append(text)
    return "\n".join(output)


def _normalize_pandoc_meta(value: dict) -> tuple[bool, Any]:
    """Convert compact Pandoc metadata values; decline nested maps by default."""
    node_type = value.get("t")
    contents = value.get("c")
    if node_type == "MetaString":
        return True, str(contents)
    if node_type == "MetaBool":
        return True, bool(contents)
    if node_type == "MetaInlines" and isinstance(contents, list):
        return True, _pandoc_inline_text(contents)
    if node_type == "MetaBlocks" and isinstance(contents, list):
        return True, _pandoc_blocks_text(contents)
    if node_type == "MetaList" and isinstance(contents, list):
        normalized: list[Any] = []
        for item in contents:
            if not isinstance(item, dict):
                return False, None
            supported, rendered = _normalize_pandoc_meta(item)
            if not supported:
                return False, None
            normalized.append(rendered)
        return True, normalized
    # MetaMap can be arbitrarily deep (notably Jupyter metadata), so it belongs
    # behind include_full_metadata rather than in the default agent context.
    return False, None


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
    start_directory = file_path if file_path.is_dir() else file_path.parent
    rc, stdout, stderr, error = _run_readonly_command(
        [_GIT, "-C", str(start_directory), "rev-parse", "--show-toplevel"]
    )
    if error:
        return {"status": "unavailable", "error": error}
    if rc != 0:
        return {"status": "not_repository", "reason": "Path is not inside a Git work tree"}

    repo_root = stdout.strip()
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
def inspect_file(
    path: PathInput,
    blame_start_line: LineNumber | None = None,
    blame_end_line: LineNumber | None = None,
) -> dict[str, Any]:
    """Inspect one root-relative path. Optional Git blame covers at most 100 lines."""
    try:
        if blame_start_line is not None or blame_end_line is not None:
            if (
                blame_start_line is None or blame_end_line is None
                or blame_start_line < 1 or not 0 <= blame_end_line - blame_start_line < 100
            ):
                raise BoundaryError("invalid_argument", "Supply both bounds for a range of 1 to 100 lines.")
        submitted, resolved = local_path(path, inspect=True)
        filesystem = _filesystem_info(submitted)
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
def read_document_attributes(
    path: PathInput,
    source_format: DocumentReader | None = None,
    fields: DocumentFields | None = None,
) -> dict[str, Any]:
    """Read selected semantic attributes from a Markdown or HTML document."""
    try:
        selected = fields if fields is not None else list(_DOCUMENT_KEYS)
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
        code, stdout, _ = run_command(["pandoc", "--sandbox", "--from", reader, "--to", "json", "--", str(document)])
        if code:
            raise BoundaryError("native_failure", "Pandoc could not read the document.")
        try:
            metadata = json.loads(stdout)["meta"]
            if not isinstance(metadata, dict):
                raise ValueError
            attributes = {}
            omitted = []
            for field in selected:
                values = []
                for key in _DOCUMENT_KEYS[field]:
                    if key not in metadata:
                        continue
                    supported, value = _normalize_pandoc_meta(metadata[key])
                    if supported:
                        if len(json.dumps(value, ensure_ascii=False).encode()) > 1024:
                            raise BoundaryError("limit_exceeded", "A document field exceeds the size limit.")
                        values.append(value)
                    else:
                        omitted.append(key)
                if values:
                    attributes[field] = values[0] if len(values) == 1 else values
        except (KeyError, TypeError, ValueError, AttributeError, RecursionError) as exc:
            raise BoundaryError("native_failure", "Pandoc returned invalid metadata.") from exc
        return response_within_limit({
            "status": "ok", "backend": "pandoc", "source_format": reader,
            "attributes": attributes, "omitted_attributes": omitted,
        })
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
def read_metadata(path: PathInput, fields: MetadataFields | None = None) -> dict[str, Any]:
    """Read a bounded selection of canonical embedded fields from one file."""
    try:
        selected = fields if fields is not None else list(DEFAULT_FIELDS)
        check_selection(selected, 8)
        _, source = local_path(path)
        return response_within_limit(read_fields(source, selected))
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
def write_metadata(
    source: PathInput, destination: PathInput, operations: Operations,
    preview: bool = True, expected_preview: PreviewToken | None = None,
) -> dict[str, Any]:
    """Preview or apply up to four canonical field changes to a new derivative."""
    return _write_patch(source, destination, operations, preview, expected_preview)


@mcp.tool(structured_output=True)
def set_copyright(
    source: PathInput, destination: PathInput, copyright: Text,
    preview: bool = True, expected_preview: PreviewToken | None = None,
) -> dict[str, Any]:
    """Set a copyright notice on a new derivative."""
    operation = SetOperation(op="set", field="copyright", value=copyright)
    return _write_patch(source, destination, [operation], preview, expected_preview)


@mcp.tool(structured_output=True)
def set_author(
    source: PathInput, destination: PathInput, author: Text,
    preview: bool = True, expected_preview: PreviewToken | None = None,
) -> dict[str, Any]:
    """Set the canonical creator of a new derivative."""
    operation = SetOperation(op="set", field="creator", value=author)
    return _write_patch(source, destination, [operation], preview, expected_preview)


@mcp.tool(structured_output=True)
def set_description(
    source: PathInput, destination: PathInput, description: Text,
    preview: bool = True, expected_preview: PreviewToken | None = None,
) -> dict[str, Any]:
    """Set a description on a new derivative."""
    operation = SetOperation(op="set", field="description", value=description)
    return _write_patch(source, destination, [operation], preview, expected_preview)


@mcp.tool(structured_output=True)
def copy_metadata(
    donor: PathInput, source: PathInput, destination: PathInput, fields: WriteFields,
    preview: bool = True, expected_preview: PreviewToken | None = None,
) -> dict[str, Any]:
    """Copy selected unambiguous canonical fields to a new derivative."""
    try:
        check_selection(fields, 4)
        _, donor_path = local_path(donor)
        return write_derivative(source, destination, preview, expected_preview, copy_plan(donor_path, fields))
    except BoundaryError as exc:
        return exc.result()


@mcp.tool(structured_output=True)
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
def strip_metadata(
    source: PathInput, destination: PathInput, profile: Literal["photo_location_and_serials"],
    preview: bool = True, expected_preview: PreviewToken | None = None,
) -> dict[str, Any]:
    """Remove the declared location and serial tags from a new JPEG."""
    try:
        return write_derivative(source, destination, preview, expected_preview, strip_plan)
    except BoundaryError as exc:
        return exc.result()


@mcp.tool()
def version() -> str:
    """Return the metadata_mcp server version."""
    return "2.2.0"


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
        mcp.settings.host = args.host
        mcp.settings.port = args.port
        mcp.run(transport="sse")
    else:
        mcp.run()
