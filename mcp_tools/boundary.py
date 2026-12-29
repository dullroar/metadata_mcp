"""Shared input, path and process limits for metadata tools."""

import json
import os
import re
import stat
import subprocess
from contextvars import ContextVar
from pathlib import Path
from threading import BoundedSemaphore, Lock, Thread
from time import monotonic
from typing import Annotated

from jsonschema import Draft202012Validator
from mcp.server.fastmcp import FastMCP
from pydantic import Field

PathInput = Annotated[str, Field(min_length=1, max_length=1024)]
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
MAX_NATIVE_OUTPUT = 1024 * 1024
MAX_RESPONSE_BYTES = 128 * 1024
REQUEST_SECONDS = 60
NATIVE_SECONDS = 5
_request_deadline = ContextVar("metadata_request_deadline", default=None)
_native_slots = BoundedSemaphore(2)


def request_deadline() -> float:
    return _request_deadline.get() or (monotonic() + REQUEST_SECONDS)


class BoundaryError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code

    def result(self) -> dict:
        return {"status": "error", "code": self.code, "error": str(self)}


class MetadataMCP(FastMCP):
    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            tool.inputSchema = {**tool.inputSchema, "additionalProperties": False}
        return tools

    async def call_tool(self, name, arguments):
        for tool in await self.list_tools():
            if tool.name == name:
                if not Draft202012Validator(tool.inputSchema).is_valid(arguments):
                    return BoundaryError("invalid_argument", "Arguments do not match the tool schema.").result()
                break
        deadline = _request_deadline.set(monotonic() + REQUEST_SECONDS)
        try:
            return await super().call_tool(name, arguments)
        finally:
            _request_deadline.reset(deadline)


def read_roots() -> dict[str, Path]:
    """Resolve administrator-defined read-only aliases. Fail closed on bad configuration."""
    try:
        aliases = json.loads(os.environ.get("METADATA_READ_ROOTS", "{}"))
        if not isinstance(aliases, dict) or len(aliases) > 16:
            raise ValueError
        roots = {}
        for name, value in aliases.items():
            if name == "default" or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", name):
                raise ValueError
            if not isinstance(value, str) or not Path(value).is_absolute():
                raise ValueError
            root = Path(value).resolve(strict=True)
            if not root.is_dir():
                raise ValueError
            roots[name] = root
        return roots
    except (ValueError, OSError, RuntimeError) as exc:
        raise BoundaryError("invalid_argument", "Invalid read root configuration.") from exc


def local_path(
    value: str,
    *,
    output: bool = False,
    allow_existing: bool = False,
    inspect: bool = False,
    max_bytes: int | None = MAX_FILE_BYTES,
    root_id: str = "default",
) -> tuple[Path, Path]:
    """Return the submitted and resolved paths within the configured root."""
    parts = value.split("/")
    if len(value.encode("utf-8", errors="surrogatepass")) > 1024 or not all(map(safe_component, parts)):
        raise BoundaryError("invalid_argument", "Supply a root-relative local path without option syntax.")

    root_key = "METADATA_OUTPUT_ROOT" if output else "METADATA_INPUT_ROOT"
    try:
        if root_id == "default":
            root = Path(os.environ.get(root_key, ".")).resolve(strict=True)
        elif output:
            raise BoundaryError("permission_denied", "Named roots are read-only.")
        else:
            roots = read_roots()
            if root_id not in roots:
                raise BoundaryError("unknown_root", "Unknown input root.")
            root = roots[root_id]
        if not root.is_dir():
            raise OSError
    except (OSError, RuntimeError) as exc:
        raise BoundaryError("invalid_argument", "The configured root is not a local directory.") from exc
    path = root.joinpath(*parts)

    try:
        resolved = path.resolve()
        if not resolved.is_relative_to(root):
            raise BoundaryError("invalid_argument", "The path resolves outside the configured root.")
        if not all(map(safe_component, resolved.relative_to(root).parts)):
            raise BoundaryError("invalid_argument", "The resolved path contains option syntax.")
        if output:
            if any(resolved.is_relative_to(folder) for folder in read_roots().values()):
                raise BoundaryError("permission_denied", "The destination is in a read-only root.")
            if path.is_symlink() or (
                path.exists() and (not allow_existing or not path.is_file())
            ):
                raise BoundaryError("conflict", "The destination already exists.")
            if not resolved.parent.is_dir():
                raise BoundaryError("invalid_argument", "The destination parent must be a directory.")
        else:
            info = resolved.stat()
            if not stat.S_ISREG(info.st_mode) and not (inspect and stat.S_ISDIR(info.st_mode)):
                raise BoundaryError("invalid_argument", "The path must name a regular file.")
            if stat.S_ISREG(info.st_mode) and max_bytes is not None and info.st_size > max_bytes:
                raise BoundaryError("limit_exceeded", "The input exceeds the file size limit.")
    except PermissionError as exc:
        raise BoundaryError("permission_denied", "Access denied.") from exc
    except FileNotFoundError as exc:
        if not inspect:
            raise BoundaryError("invalid_argument", "The input file does not exist.") from exc
    except (OSError, RuntimeError) as exc:
        raise BoundaryError("invalid_argument", "The local path cannot be resolved.") from exc
    return path, resolved


def safe_component(part: str) -> bool:
    if part == ".":
        return True
    return (
        bool(part) and not part.startswith(("-", "@", "~")) and not part.endswith((".", " "))
        and not Path(part).is_reserved()
        and not any(char in part for char in "\\:*?[]|<>%")
        and not any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF for char in part)
    )


def run_command(arguments: list[str]) -> tuple[int, str, str]:
    """Run fixed arguments with a five-second deadline and a combined output cap."""
    deadline = min(request_deadline(), monotonic() + NATIVE_SECONDS)
    if not _native_slots.acquire(timeout=max(0, deadline - monotonic())):
        raise BoundaryError("limit_exceeded", "The native command could not start within its deadline.")
    try:
        if monotonic() >= deadline:
            raise BoundaryError("limit_exceeded", "The request exceeded its deadline.")
        return _capture_command(arguments, deadline)
    finally:
        _native_slots.release()


def _capture_command(arguments, deadline):
    lock = Lock()
    buffers = [bytearray(), bytearray()]
    overflow = False

    try:
        process = subprocess.Popen(
            arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise BoundaryError("backend_unavailable", "The required command is unavailable.") from exc
    except OSError as exc:
        raise BoundaryError("native_failure", "The required command could not start.") from exc

    def drain(stream, buffer):
        nonlocal overflow
        with stream:
            while chunk := stream.read1(8192):
                with lock:
                    if overflow:
                        return
                    if sum(map(len, buffers)) + len(chunk) > MAX_NATIVE_OUTPUT:
                        overflow = True
                        process.kill()
                        return
                    buffer.extend(chunk)

    readers = [
        Thread(target=drain, args=(stream, buffer), daemon=True)
        for stream, buffer in zip((process.stdout, process.stderr), buffers)
    ]
    for reader in readers:
        reader.start()
    try:
        code = process.wait(timeout=max(0, deadline - monotonic()))
    except subprocess.TimeoutExpired as exc:
        process.kill()
        process.wait()
        raise BoundaryError("limit_exceeded", "The native command exceeded its deadline.") from exc
    for reader in readers:
        reader.join(timeout=0.1)
    if any(reader.is_alive() for reader in readers):
        raise BoundaryError("native_failure", "A native command left its output stream open.")
    if overflow:
        raise BoundaryError("limit_exceeded", "The native command exceeded the output limit.")
    return code, *(buffer.decode("utf-8", errors="replace") for buffer in buffers)


def response_within_limit(result: dict) -> dict:
    if len(json.dumps(result, ensure_ascii=True).encode("utf-8")) > MAX_RESPONSE_BYTES:
        raise BoundaryError("limit_exceeded", "The result exceeds the response size limit.")
    return result


def check_selection(fields: list, maximum: int) -> None:
    if not 1 <= len(fields) <= maximum or len(set(fields)) != len(fields):
        raise BoundaryError("invalid_argument", "Select a bounded list of distinct fields.")
