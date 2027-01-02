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
from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent
from pydantic import Field

import mcp_fs_policy as fs
from . import suite_advertise

_DESCRIPTORS = json.loads(Path(__file__).with_name("descriptors.json").read_bytes())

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


class MetadataMCP(MCPServer):
    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            properties = dict(tool.input_schema["properties"])
            if tool.name == "capabilities":
                properties.update({
                    "contract_version": {"type": "integer", "const": 1, "default": None},
                    "tool": {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,63}$", "default": None},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                    "cursor": {"type": "string", "minLength": 1, "maxLength": 4096, "default": None},
                })
            for key in ("input_root", "output_root"):
                if key in properties:
                    properties[key] = {**properties[key], "minLength": 1, "maxLength": 1024}
            tool.input_schema = {**tool.input_schema, "properties": properties, "additionalProperties": False}
        return tools

    async def call_tool(self, name, arguments, context=None):
        tools = await self.list_tools()
        # Only the empty object calls the native function. page checks the raw
        # query before the SDK can coerce values or fill in optional fields.
        if name == "capabilities" and arguments != {}:
            schemas = {tool.name: (tool.input_schema, tool.output_schema) for tool in tools}
            protocol = suite_advertise.REVIEWED_PROTOCOL if context is None else context.protocol_version
            result = suite_advertise.page("file_metadata", _DESCRIPTORS, schemas, protocol, arguments)
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(result))],
                structured_content=result,
            )
        for tool in tools:
            if tool.name == name:
                if not Draft202012Validator(tool.input_schema).is_valid(arguments):
                    error = BoundaryError("invalid_argument", "Arguments do not match the tool schema.").result()
                    return CallToolResult(
                        content=[TextContent(type="text", text=json.dumps(error))],
                        structured_content=error,
                    )
                break
        deadline = _request_deadline.set(monotonic() + REQUEST_SECONDS)
        try:
            return await super().call_tool(name, arguments, context)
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
            fs.check(Path(value))
            root = Path(value).resolve(strict=True)
            if not root.is_dir():
                raise ValueError
            roots[name] = root
        return roots
    except (ValueError, OSError, RuntimeError) as exc:
        raise BoundaryError("invalid_argument", "Invalid read root configuration.") from exc


def configured_roots(*, output: bool = False) -> list[Path] | None:
    """An explicit legacy root restricts the selected direction."""
    value = os.environ.get("METADATA_OUTPUT_ROOT" if output else "METADATA_INPUT_ROOT")
    if value is None:
        return None
    if not value or not Path(value).is_absolute():
        raise BoundaryError("invalid_argument", "The configured root must be an absolute directory.")
    return [Path(value)]


def local_path(
    value: str,
    *,
    output: bool = False,
    allow_existing: bool = False,
    inspect: bool = False,
    max_bytes: int | None = MAX_FILE_BYTES,
    root_id: str = "default",
) -> tuple[Path, Path]:
    """Return the submitted and resolved paths inside this call's scope."""
    if not value or len(value.encode("utf-8", errors="surrogatepass")) > 1024:
        raise BoundaryError("invalid_argument", "Supply a bounded local path.")
    if root_id == "default":
        roots = configured_roots(output=output)
    elif output:
        raise BoundaryError("permission_denied", "Named roots are read-only.")
    else:
        aliases = read_roots()
        if root_id not in aliases:
            raise BoundaryError("unknown_root", "Unknown input root.")
        roots = [aliases[root_id]]
    try:
        root, relative = fs.locate(value, roots=roots, output=output)
        if not all(map(safe_component, relative.parts)):
            raise BoundaryError("invalid_argument", "The path contains option syntax.")
        path = root / relative
        resolved = path.resolve()
        if not resolved.is_relative_to(root):
            raise BoundaryError("invalid_argument", "The path resolves outside the configured root.")
        if not all(map(safe_component, resolved.relative_to(root).parts)):
            raise BoundaryError("invalid_argument", "The resolved path contains option syntax.")
        if root_id == "default" and any(resolved.is_relative_to(folder) for folder in read_roots().values()):
            raise BoundaryError("permission_denied", "Use the read-only alias for this path.")
        if output:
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
    except fs.Denied as exc:
        code = "invalid_argument" if exc.code in {"path_denied", "link"} else exc.code
        raise BoundaryError(code, str(exc)) from exc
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


def run_command(arguments: list[str], *, stdin=subprocess.DEVNULL) -> tuple[int, str, str]:
    """Run fixed arguments with a five-second deadline and a combined output cap."""
    deadline = min(request_deadline(), monotonic() + NATIVE_SECONDS)
    if not _native_slots.acquire(timeout=max(0, deadline - monotonic())):
        raise BoundaryError("limit_exceeded", "The native command could not start within its deadline.")
    try:
        if monotonic() >= deadline:
            raise BoundaryError("limit_exceeded", "The request exceeded its deadline.")
        return _capture_command(arguments, deadline, stdin)
    finally:
        _native_slots.release()


def _native_environment(executable):
    # Some Windows launchers inherit C.UTF-8 from a Unix shell. The bundled
    # Perl falls back to C with a warning even before it opens the input.
    if os.name != "nt" or executable != (os.environ.get("EXIFTOOL") or "exiftool.exe"):
        return None
    replacements = {key: "C" for key in ("LANG", "LC_ALL", "LC_CTYPE")
                    if os.environ.get(key) == "C.UTF-8"}
    return {**os.environ, **replacements} if replacements else None


def _capture_command(arguments, deadline, stdin):
    lock = Lock()
    buffers = [bytearray(), bytearray()]
    overflow = False

    try:
        process = subprocess.Popen(
            arguments, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=_native_environment(arguments[0]),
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
