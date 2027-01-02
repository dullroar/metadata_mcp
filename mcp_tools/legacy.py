"""Read older documents as donors only. Never run PostScript, macros or embedded objects."""

import re

from .boundary import BoundaryError, MAX_DOCUMENT_BYTES
from .observations import observation, summarize

FORMATS = {".doc": "DOC", ".dot": "DOC", ".xls": "XLS", ".xlt": "XLS",
           ".ppt": "PPT", ".pps": "PPT", ".pot": "PPT", ".wps": "WPS",
           ".xlr": "XLR", ".rtf": "RTF", ".ps": "PS", ".eps": "EPS"}
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
SUMMARY = {"creator": "FlashPix:Author", "title": "FlashPix:Title",
           "description": "FlashPix:Comments", "subject": "FlashPix:Subject",
           "keywords": "FlashPix:Keywords", "date": "FlashPix:CreateDate",
           "page_count": "FlashPix:Pages"}
RTF = {"creator": "author", "title": "title", "description": "doccomm",
       "subject": "subject", "keywords": "keywords"}
PS = {"title": "Title", "creator": "For", "date": "CreationDate", "copyright": "Copyright"}


def text_fields(path, kind, fields):
    # A bounded subset. Report complex or missing coverage, never guess from body text.
    with path.open("rb") as stream:
        content = stream.read(MAX_DOCUMENT_BYTES + 1)
    if len(content) > MAX_DOCUMENT_BYTES:
        raise BoundaryError("limit_exceeded", "The legacy text reader accepts up to 2 MiB.")
    data = content.decode("latin-1")
    values = {}
    if kind == "RTF":
        if not re.match(r"^\{\\rtf[1-9]\d*\b", data, re.ASCII):
            raise BoundaryError("unsupported_format", "Expected an RTF header.")
        mapping, group = RTF, "info"
        # Select only the root info destination and its direct children.
        stack = []
        seen = False
        for match in re.finditer(r"\\(?:bin\d+|.)|[{}]", data, re.S):
            token = match[0]
            if token.startswith("\\bin") or len(stack) > 128:
                raise BoundaryError("unsupported_format", "Cannot safely delimit this RTF layout.")
            if token == "{":
                stack.append(match.end())
            elif token == "}":
                if not stack:
                    raise BoundaryError("unreadable", "Unbalanced RTF.")
                start = stack.pop()
                if len(stack) == 2 and re.match(r"\\info\b", data[stack[1]:stack[1]+7]):
                    item = re.fullmatch(r"\\([a-z]+)\s?([^{}]*)", data[start:match.start()], re.S)
                    if item and item[1] in mapping.values():
                        if not item[2].isascii() or "\\" in item[2]:
                            raise BoundaryError("unsupported_field", "Complex RTF property encoding.")
                        values.setdefault(item[1], []).append(item[2].strip())
                if len(stack) == 1 and re.match(r"\\info\b", data[start:start+7]):
                    seen = True
                if not stack and data[match.end():].strip("\0\t\r\n \x1a"):
                    raise BoundaryError("unreadable", "Trailing RTF data.")
        if stack:
            raise BoundaryError("unreadable", "Truncated RTF.")
    else:
        if not data.startswith("%!PS-Adobe-") or (kind == "EPS") != ("EPSF-" in data.splitlines()[0]):
            raise BoundaryError("unsupported_format", "Expected matching Adobe PostScript header.")
        mapping, group, seen = PS, "DSC", True
        for line in data.splitlines()[1:]:
            if not line.startswith("%") or line.startswith("%%EndComments"):
                break
            name, sep, value = line[2:].partition(":")
            if line.startswith("%%") and sep and name in mapping.values():
                if not value.isascii() or value.strip() == "(atend)":
                    raise BoundaryError("unsupported_field", "Indirect or encoded PostScript property.")
                values.setdefault(name, []).append(value.strip())
    result = {}
    for field in fields:
        if field not in mapping:
            result[field] = {"status": "unsupported", "observations": []}
            continue
        tag = mapping[field]
        items = [observation(field, "document_header", group, tag, v, "str") for v in values.get(tag, [])]
        result[field] = summarize(field, items)
        if not seen or len(items) > 1:
            result[field]["status"] = "incomplete"
    return dict(status="ok", backend="document_header", format=kind, fields=result, read_only=True)


def read_fields(path, kind, fields, query):
    if kind in {"RTF", "PS", "EPS"}:
        return text_fields(path, kind, fields)
    with path.open("rb") as stream:
        if stream.read(8) != OLE:
            raise BoundaryError("unsupported_format", "Expected a compound document. Keep other versions for review.")
    # Generic compound files can be reported as FPX. This does not confirm Works authorship.
    expected = {"WPS": "FPX", "XLR": "XLS"}.get(kind, kind)
    tags = tuple(SUMMARY[f] for f in fields if f in SUMMARY)
    raw = query(path, expected, tags, allow_warnings=True)
    result = {}
    for field in fields:
        if field not in SUMMARY:
            result[field] = {"status": "unsupported", "observations": []}
            continue
        tag = SUMMARY[field].split(":")[1]
        items = [observation(field, "exiftool", "FlashPix", tag, value, type(value).__name__, source=key)
                 for key, value in raw.items() if key.startswith("FlashPix:") and key.endswith(":" + tag)]
        result[field] = summarize(field, items)
        if raw.get("Warning") or len(items) > 1 or (kind in {"WPS", "XLR"} and not items):
            result[field]["status"] = "incomplete"
    return dict(status="ok", backend="exiftool", format=kind if kind not in {"WPS", "XLR"} else "OLE",
                fields=result, read_only=True, detected_type=expected, extension_hint=kind)
