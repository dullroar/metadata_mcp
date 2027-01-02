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
    validation = {}
    for field in fields:
        before = left["fields"][field]
        after = right["fields"][field]
        if field in {"location", "device_identifier"}:
            validation[field] = "presence_only"
        elif before["status"] != "present" or after["status"] != "present":
            validation[field] = "unverified"
        elif canonical(before) != canonical(after):
            validation[field] = "changed"
        elif len(canonical(before)[2]) == 1:
            validation[field] = "matches"
        else:
            validation[field] = "ambiguous"
        if before == after:
            continue
        differences[field] = {
            "canonical_changed": canonical(before) != canonical(after),
            "before": before, "after": after,
        }
    return {
        "status": "ok", "left_format": left["format"], "right_format": right["format"],
        "ignored": IGNORED_FIELDS, "differences": differences, "validation": validation,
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


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def inventory(root, depth, maximum, deadline, counts, *, stable_ids=False):
    """Yield stat records. Never open a file or traverse a redirect."""
    from .boundary import read_roots
    aliases = set(read_roots().values())
    pending = [(root, 0)]
    while pending:
        folder, level = pending.pop()
        try:
            fs.check(folder, discover=True)
            with os.scandir(folder) as entries:
                for entry in entries:
                    if counts["entries"] >= maximum or monotonic() >= deadline:
                        counts["limit"] += 1
                        return
                    counts["entries"] += 1
                    path = folder / entry.name
                    if path in aliases:
                        counts["protected_path"] += 1
                        continue
                    offline = False
                    try:
                        try:
                            fs.check(path, discover=True)
                        except fs.Denied as exc:
                            if exc.code != "hydration_required":
                                counts[exc.code] += 1
                                continue
                            offline = True
                        info = entry.stat(follow_symlinks=False)
                        # Windows DirEntry.stat omits the volume and file ID.
                        # Match revision() for local files without opening placeholders.
                        if stable_ids and not offline and stat.S_ISREG(info.st_mode) and not info.st_ino:
                            info = path.lstat()
                    except OSError:
                        counts["unreadable"] += 1
                        continue
                    if stat.S_ISDIR(info.st_mode) and not offline:
                        if depth is None or level < depth:
                            pending.append((path, level + 1))
                    elif stat.S_ISREG(info.st_mode):
                        counts["visited"] += 1
                        yield path.relative_to(root).as_posix(), info, offline
                    else:
                        counts["special"] += 1
        except (OSError, fs.Denied):
            counts["unreadable"] += 1


def directory_root(directory):
    _, root = local_path(directory, inspect=True)
    if not root.is_dir():
        raise BoundaryError("invalid_argument", "Supply an existing directory.")
    return root


def coverage(counts):
    skipped = {key: n for key, n in counts.items() if key not in ("visited", "entries")}
    return dict(status="incomplete" if skipped else "ok", visited=counts["visited"],
                entries=counts["entries"], skipped=skipped)


def display_size(size):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB"):
        if size < 1024 or unit == "EiB":
            return f"{size} B" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1024


def explorer_manifest(root, top, rows, counts):
    """Only the private manifest contains relative names. Never read placeholder content."""
    entries = []
    for rank, (row, (name, info, offline)) in enumerate(zip(rows, top), 1):
        parent = (root / name).parent
        fs.check(parent, discover=True)
        folder = parent.lstat()
        if not stat.S_ISDIR(folder.st_mode) or not folder.st_ino:
            raise BoundaryError("conflict", "Cannot verify a ranked folder.")
        folder_id = fingerprint([folder.st_dev, folder.st_ino])
        # Windows directory listings can omit the file ID on placeholders.
        # Keep this weaker identity explicit. Do not open them to get an ID.
        if not offline and not info.st_ino:
            # Fetch Windows IDs for just the top local files.
            fs.check(root / name, discover=True)
            current = (root / name).lstat()
            if (current.st_size, current.st_mtime_ns) != (info.st_size, info.st_mtime_ns):
                raise BoundaryError("conflict", "A ranked file changed.")
            info = current
        if not info.st_ino and not offline:
            raise BoundaryError("conflict", "Cannot verify a ranked file.")
        kind = "snapshot" if offline else "filesystem"
        identity = ([folder_id, name, info.st_size, info.st_mtime_ns] if offline
                    else [info.st_dev, info.st_ino])
        row.update(rank=rank, display_size=display_size(info.st_size), folder_id=folder_id,
                   file_id=fingerprint(identity), identity_kind=kind, modified_ns=info.st_mtime_ns)
        entries.append(dict(row, path=name, folder=parent.relative_to(root).as_posix(), arguments=""))
    return dict(format="ranked-folders-v1", root_id=fingerprint(str(root)),
                coverage=coverage(counts), rows=entries)


def suffixes(directory):
    """Count names without opening files. Do not return arbitrary filename fragments."""
    root = directory_root(directory)
    counts = Counter()
    groups = {}
    for name, info, offline in inventory(root, None, 1_000_000, request_deadline(), counts):
        suffix = Path(name).suffix.lower()
        if not suffix:
            suffix = "(none)"
        elif len(suffix) > 16 or not suffix[1:].isascii() or not suffix[1:].isalnum():
            suffix = "(other)"
        if suffix not in groups and len(groups) >= 500:
            raise BoundaryError("limit_exceeded", "Use a smaller directory to group suffixes.")
        row = groups.setdefault(suffix, dict(files=0, logical_bytes=0, online_only=0))
        row["files"] += 1
        row["logical_bytes"] += info.st_size
        row["online_only"] += int(offline)
    return {**coverage(counts), "suffixes": dict(sorted(groups.items()))}


def largest(directory, limit, destination, preview, expected_preview, explorer=False):
    if explorer and destination is None:
        raise BoundaryError("invalid_argument", "Explorer mode requires a private JSON destination.")
    root = directory_root(directory)
    counts = Counter()
    items = inventory(root, None, 1_000_000, request_deadline(), counts)
    top = heapq.nsmallest(limit, items, key=lambda row: (-row[1].st_size, row[0]))
    rows = [dict(id=fingerprint([str(root), name]), logical_bytes=info.st_size,
                 allocated_bytes=info.st_blocks * 512 if hasattr(info, "st_blocks") else None,
                 placeholder=offline) for name, info, offline in top]
    result = dict(**coverage(counts), files=rows)
    if destination is None:
        if not preview:
            raise BoundaryError("invalid_argument", "A manifest needs a destination.")
        return result
    _, output = local_path(destination, output=True)
    if output.suffix.lower() != ".json":
        raise BoundaryError("invalid_argument", "Use a new JSON manifest.")
    if explorer:
        try:
            manifest = explorer_manifest(root, top, rows, counts)
        except fs.Denied as exc:
            raise BoundaryError(exc.code, "A ranked folder is unavailable.") from exc
    else:
        manifest = [dict(row, path=item[0]) for row, item in zip(rows, top)]
    payload = json.dumps(manifest).encode()
    if explorer:
        if len(payload) > 2 * 1024**2:
            raise BoundaryError("limit_exceeded", "Select fewer ranked folders.")
        result.update(manifest_format=manifest["format"], manifest_sha256=hashlib.sha256(payload).hexdigest())
    token = fingerprint([str(output), limit, result, payload.decode()])
    if preview:
        return dict(result, preview_token=token)
    if expected_preview != token:
        raise BoundaryError("conflict", "Preview the current ranking and destination first.")
    with TemporaryDirectory(dir=output.parent) as scratch:
        stage = Path(scratch) / "ranking.json"
        stage.write_bytes(payload)
        if local_path(destination, output=True)[1] != output:
            raise BoundaryError("conflict", "Destination changed.")
        fs.publish(stage, output)
    return dict(result, published=True)


def audit_page(directory, depth, fields, cursor, page_size, read):
    root = directory_root(directory)
    counts = Counter()
    deadline = request_deadline()
    selected = sorted(inventory(root, depth, MAX_ENTRIES, deadline, counts, stable_ids=True))
    if counts["limit"]:
        raise BoundaryError("limit_exceeded", "Select a smaller directory for a stable audit.")
    snapshot = [(name, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, offline)
                for name, info, offline in selected]
    settings = [str(root), directory, depth, fields, page_size, counts, snapshot, fs.selection_options()]
    digest = fingerprint(settings)
    start = 0
    if cursor is not None:
        start = next((i for i in range(1, len(selected)) if fingerprint([digest, i]) == cursor), None)
        if start is None:
            raise BoundaryError("stale_cursor", "The snapshot or request changed. Restart the audit.")
    rows = []
    total = 0
    reason = "complete"
    for name, info, offline in selected[start:]:
        if len(rows) >= page_size or monotonic() >= deadline:
            reason = "file_count" if len(rows) >= page_size else "deadline"
            break
        path = root / name
        try:
            if offline:
                raise BoundaryError("hydration_required", "Unavailable local content.")
            if info.st_size > MAX_FILE_BYTES:
                raise BoundaryError("limit_exceeded", "The input exceeds the file size limit.")
            if total + info.st_size > MAX_SCAN_BYTES:
                reason = "total_bytes"
                break
            total += info.st_size
            fs.check(path, discover=True)
            result = read(local_path(str(path))[1], fields)
        except (OSError, fs.Denied, BoundaryError) as exc:
            code = getattr(exc, "code", "unreadable")
            result = dict(status="unsupported" if code == "unsupported_format" else "unreadable",
                          code=code, error="Cannot inspect this file.")
        if not offline and revision(path) != (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns):
            raise BoundaryError("stale_cursor", "The selection changed. Restart the audit.")
        row = dict(result, path=(Path(directory) / name).as_posix(), id=fingerprint([str(root), name]))
        if len(json.dumps(rows + [row])) > 100_000:
            if not rows:
                raise BoundaryError("limit_exceeded", "Select fewer fields.")
            reason = "response_bytes"
            break
        rows.append(row)
    index = start + len(rows)
    more = index < len(selected)
    report = coverage(counts)
    if more:
        report["status"] = "incomplete"
    report.update(files=rows, stop_reason=reason, status_counts=Counter(row["status"] for row in rows),
                  limits=[reason] if more else [], unprocessed=[item[0] for item in selected[index:index + 1]],
                  next_cursor=fingerprint([digest, index]) if more and rows else None)
    return audit(report, fields)
