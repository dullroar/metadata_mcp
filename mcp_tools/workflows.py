"""Bounded metadata scans, comparisons and review exports."""

import csv
import hashlib
import heapq
import io
import json
import os
import stat
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Annotated

from pydantic import Field

import mcp_fs_policy as fs
from .boundary import BoundaryError, MAX_FILE_BYTES, local_path, request_deadline, safe_component
from .native import FORMATS
from .observations import text_values

ScanDepth = Annotated[int, Field(ge=0, le=2)]
MAX_ENTRIES = 500
MAX_FILES = 100
MAX_SCAN_BYTES = 256 * 1024 * 1024
MAX_CSV_BYTES = 1024 * 1024
CSV_COLUMNS = (
    "path", "format", "field", "status", "backend", "native_group", "native_field",
    "original_type", "value",
)
UNREADABLE_CODES = {"unreadable", "invalid_argument", "native_failure"}
IGNORED_FIELDS = ["system_timestamps", "tool_generated_fields", "container_offsets"]


def revision(path):
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def scan(directory, depth, fields, read):
    _, root = local_path(directory, inspect=True)
    if not root.is_dir():
        raise BoundaryError("invalid_argument", "The scan path must name a directory.")
    deadline = request_deadline()
    prefix = Path(directory)
    pending = [(prefix.as_posix(), 0, root)]
    rows = []
    visited = 0
    total_bytes = 0
    revisions = {}
    unlisted = []
    limits = set()
    while pending:
        if monotonic() >= deadline:
            limits.add("deadline")
            break
        name, level, path = heapq.heappop(pending)
        before = None
        try:
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode) and level <= depth:
                if local_path(name, inspect=True)[1] != path:
                    raise BoundaryError("conflict", "The directory changed during the scan.")
                children = []
                invalid = False
                with os.scandir(path) as entries:
                    for entry in entries:
                        if visited == MAX_ENTRIES:
                            # Do not select an arbitrary subset from an unordered directory.
                            limits.add("entry_count")
                            unlisted.append(name)
                            break
                        visited += 1
                        candidate = Path(entry.path)
                        try:
                            fs.check(candidate, discover=True)
                        except fs.Denied as exc:
                            # Hidden and protected entries are outside the selection.
                            # Report incomplete coverage for offline files and unsafe links.
                            if exc.code == "link":
                                limits.add("symlinks")
                            elif exc.code not in {"hidden", "system", "protected_path", "special"}:
                                limits.add(exc.code)
                            continue
                        if safe_component(entry.name):
                            child_name = (Path(name) / entry.name).as_posix()
                            children.append((child_name, level + 1, candidate))
                        else:
                            invalid = True
                    else:
                        if invalid:
                            limits.add("invalid_paths")
                        for child in children:
                            heapq.heappush(pending, child)
                continue
            if not stat.S_ISREG(info.st_mode):
                if stat.S_ISLNK(info.st_mode):
                    limits.add("symlinks")
                continue
            if len(rows) == MAX_FILES:
                limits.add("file_count")
                heapq.heappush(pending, (name, level, path))
                break
            before = revision(path)
            if info.st_size > MAX_FILE_BYTES:
                raise BoundaryError("limit_exceeded", "The input exceeds the file size limit.")
            if total_bytes + info.st_size > MAX_SCAN_BYTES:
                limits.add("total_bytes")
                heapq.heappush(pending, (name, level, path))
                break
            total_bytes += info.st_size
            _, resolved = local_path(name)
            result = read(resolved, fields)
        except OSError:
            result = BoundaryError("unreadable", "The file could not be read.").result()
        except BoundaryError as exc:
            result = exc.result()
        revisions[name] = revision(path)
        if before is not None and before != revisions[name]:
            limits.add("changed_input")
            result = BoundaryError("conflict", "The file changed during the scan.").result()
        code = result.get("code")
        if code:
            state = "unsupported" if code == "unsupported_format" else (
                "unreadable" if code in UNREADABLE_CODES else "incomplete"
            )
            result = {**result, "status": state}
            file_format = FORMATS.get(path.suffix.lower())
            if file_format is not None:
                result["format"] = file_format
        rows.append({"path": name, **result})
    return {
        "status": "incomplete" if limits else "ok", "files": rows, "visited": visited,
        "limits": sorted(limits),
        "unprocessed": sorted(unlisted + [name for name, _, _ in pending]),
    }, revisions


def field_status(row, field):
    return row.get("fields", {}).get(field, {"status": row["status"], "observations": []})


def audit(report, fields):
    formats = {}
    totals = {field: Counter() for field in fields}
    for row in report["files"]:
        file_format = row.get("format", "unknown")
        counts = formats.setdefault(file_format, {field: Counter() for field in fields})
        for field in fields:
            details = field_status(row, field)
            status = details["status"]
            counts[field][status] += 1
            totals[field][status] += 1
            if details.get("observed_status", status) in {"present", "conflicting", "consistent", "ambiguous"}:
                counts[field]["with_values"] += 1
                totals[field]["with_values"] += 1
    return {**report, "counts": totals, "by_format": formats}


def canonical(item):
    values = set()
    for observation in item["observations"]:
        if observation["status"] != "present":
            continue
        content = observation.get("value", True)
        if isinstance(content, str) or (isinstance(content, list) and all(isinstance(v, str) for v in content)):
            values.update(text_values(content))
        else:
            values.add(json.dumps(content, sort_keys=True, ensure_ascii=False))
    return item["status"], item.get("observed_status"), values


def compare(left, right, fields):
    differences = {}
    for field in fields:
        before = left["fields"][field]
        after = right["fields"][field]
        if before == after:
            continue
        differences[field] = {
            "canonical_changed": canonical(before) != canonical(after),
            "before": before, "after": after,
        }
    return {
        "status": "ok", "left_format": left["format"], "right_format": right["format"],
        "ignored": IGNORED_FIELDS, "differences": differences,
    }


def csv_text(value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    if text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def csv_bytes(report, fields):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL)
    writer.writerow(CSV_COLUMNS)
    for row in report["files"]:
        for field in fields:
            details = field_status(row, field)
            for observation in details["observations"] or [{}]:
                writer.writerow(map(csv_text, (
                    row["path"], row.get("format", ""), field, details["status"],
                    observation.get("backend", ""), observation.get("native_group", ""),
                    observation.get("native_field", ""), observation.get("original_type", ""),
                    observation.get("value", ""),
                )))
            if buffer.tell() > MAX_CSV_BYTES:
                raise BoundaryError("limit_exceeded", "The CSV exceeds the output size limit.")
    payload = buffer.getvalue().encode("utf-8")
    if len(payload) > MAX_CSV_BYTES:
        raise BoundaryError("limit_exceeded", "The CSV exceeds the output size limit.")
    return payload


def export_csv(directory, depth, fields, destination, preview, expected_preview, read):
    if not preview and expected_preview is None:
        raise BoundaryError("invalid_argument", "Apply requires the token from a preview.")
    _, output = local_path(destination, output=True)
    if output.suffix.lower() != ".csv":
        raise BoundaryError("invalid_argument", "The destination must use the CSV extension.")
    report, revisions = scan(directory, depth, fields, read)
    if report["limits"]:
        raise BoundaryError("limit_exceeded", "The scan did not cover the complete selection.")
    payload = csv_bytes(report, fields)
    scope = [str(local_path(directory, inspect=True)[1]), str(output)]
    state = json.dumps([directory, depth, fields, destination, scope, revisions], sort_keys=True).encode()
    token = hashlib.sha256(state + b"\0" + payload).hexdigest()
    result = {"destination": destination, "file_count": len(report["files"]), "bytes": len(payload)}
    if preview:
        return {"status": "preview", "preview_token": token, **result}
    if expected_preview != token:
        raise BoundaryError("conflict", "The scan or destination changed since preview.")
    try:
        with TemporaryDirectory(prefix=".metadata-stage-", dir=output.parent) as directory_stage:
            stage = Path(directory_stage) / "review.csv"
            stage.write_bytes(payload)
            for name, expected in revisions.items():
                if revision(local_path(name, inspect=True)[1]) != expected:
                    raise BoundaryError("conflict", "An input changed before CSV publication.")
            if local_path(destination, output=True)[1] != output:
                raise BoundaryError("conflict", "The destination path changed before publication.")
            fs.publish(stage, output)
    except FileExistsError as exc:
        raise BoundaryError("conflict", "The destination already exists.") from exc
    except OSError as exc:
        raise BoundaryError("native_failure", "Could not publish the CSV.") from exc
    return {"status": "ok", **result}
