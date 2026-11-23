"""Semantic Pandoc metadata and scoped text document edits."""

import json
import re
from html import escape
from html.parser import HTMLParser
from typing import Any

import yaml

from .boundary import BoundaryError, MAX_DOCUMENT_BYTES, run_command
from .observations import observation, summarize

TEXT_FORMATS = {".md": "MARKDOWN", ".markdown": "MARKDOWN", ".html": "HTML", ".htm": "HTML", ".xhtml": "HTML"}

DOCUMENT_KEYS = {
    "title": ("title",), "creator": ("author",), "date": ("date",), "language": ("lang",),
    "description": ("description",), "copyright": ("copyright", "rights"), "keywords": ("keywords",),
}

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
    # Do not expose nested maps in compact metadata.
    return False, None


def read_document(path, reader, fields, command=run_command):
    text = read_text(path)
    yaml_nodes, uncertain = front_matter(text) if reader == "markdown" else ({}, False)
    code, stdout, _ = command(["pandoc", "--sandbox", "--from", reader, "--to", "json", "--", str(path)])
    if code:
        raise BoundaryError("native_failure", "Pandoc could not read the document.")
    attributes = {}
    omitted = []
    results = {}
    try:
        metadata = json.loads(stdout)["meta"]
        if not isinstance(metadata, dict):
            raise ValueError
        for field in fields:
            items = []
            values = []
            for key in DOCUMENT_KEYS.get(field, ()):
                if key not in metadata:
                    continue
                supported, value = _normalize_pandoc_meta(metadata[key])
                if supported:
                    values.append(value)
                else:
                    omitted.append(key)
                measured = value
                if field == "copyright" and reader == "markdown" and key in yaml_nodes:
                    node = yaml_nodes[key][0]
                    if isinstance(node, yaml.ScalarNode) and node.tag != "tag:yaml.org,2002:str":
                        measured = None
                    elif isinstance(node, yaml.SequenceNode) and isinstance(value, list):
                        measured = [item for original, item in zip(node.value, value)
                                    if isinstance(original, yaml.ScalarNode) and original.tag == "tag:yaml.org,2002:str"]
                items.append(observation(field, "pandoc", "meta", key, measured, metadata[key]["t"]))
            results[field] = summarize(field, items) if field in DOCUMENT_KEYS else {
                "status": "unsupported", "observations": [],
            }
            if uncertain and field in DOCUMENT_KEYS:
                results[field].update(status="incomplete", observed_status=results[field]["status"])
            if values:
                attributes[field] = values[0] if len(values) == 1 else values
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError) as exc:
        raise BoundaryError("native_failure", "Pandoc returned invalid metadata.") from exc
    return {
        "status": "ok", "backend": "pandoc", "source_format": reader, "format": reader.upper(),
        "attributes": attributes, "omitted_attributes": omitted, "fields": results,
    }


def read_text(path):
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_DOCUMENT_BYTES + 1)
        if len(data) > MAX_DOCUMENT_BYTES:
            raise BoundaryError("limit_exceeded", "The document exceeds the input size limit.")
        text = data.decode("utf-8")
        if "\0" in text:
            raise ValueError
        return text
    except (OSError, ValueError) as exc:
        raise BoundaryError("unreadable", "The document is not readable UTF-8 text.") from exc


YAML_OPEN = re.compile(r"^(?:\ufeff)?---[ \t]*\r?$", re.MULTILINE)
YAML_BOUNDARY = re.compile(r"^(?:---|\.\.\.)[ \t]*\r?$", re.MULTILINE)


def front_matter(text):
    # Pandoc can merge later YAML blocks and collapse repeated keys.
    start = YAML_OPEN.match(text)
    if start is None:
        return {}, bool(YAML_OPEN.search(text))
    stop = YAML_BOUNDARY.search(text, start.end() + 1)
    if stop is None:
        return {}, True
    try:
        doc = yaml.compose(text[start.end():stop.start()], Loader=yaml.SafeLoader)
    except (yaml.YAMLError, RecursionError):
        return {}, True
    if doc is None:
        return {}, bool(YAML_OPEN.search(text, stop.end()))
    if not isinstance(doc, yaml.MappingNode):
        return {}, True
    nodes = {}
    uncertain = bool(YAML_OPEN.search(text, stop.end()))
    for key, value in doc.value:
        if not isinstance(key, yaml.ScalarNode) or key.tag != "tag:yaml.org,2002:str":
            uncertain = True
            continue
        if key.value in nodes:
            uncertain = True
        nodes[key.value] = (value, start.end())
    return nodes, uncertain


class HeadParser(HTMLParser):
    """Locate rights metadata in one explicit HTML head."""

    def __init__(self, text):
        super().__init__()
        self.heads = 0
        self.closes = 0
        self.body = False
        self.ambiguous = False
        self.notices = []
        self.starts = [0, *(match.end() for match in re.finditer("\n", text))]
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "head":
            self.heads += 1
            if self.body:
                self.ambiguous = True
        elif tag == "body":
            self.body = True
            if self.heads > self.closes:
                self.ambiguous = True
        elif tag == "meta" and self.heads > self.closes:
            names = [value.lower() for key, value in attrs if key == "name" and value]
            if any(name in {"copyright", "rights"} for name in names):
                if len(names) != 1 or sum(key == "content" for key, _ in attrs) != 1:
                    self.ambiguous = True
                line, column = self.getpos()
                self.notices.append((names[0], self.starts[line - 1] + column, self.get_starttag_text()))

    def handle_endtag(self, tag):
        if tag == "head":
            self.closes += 1

    @property
    def complete(self):
        return self.heads == self.closes == 1 and not self.ambiguous


def markdown_replacement(text, value):
    nodes, uncertain = front_matter(text)
    if uncertain or "copyright" not in nodes:
        raise BoundaryError("unsupported_field", "A unique simple copyright scalar is required in leading front matter.")
    node, offset = nodes["copyright"]
    if (not isinstance(node, yaml.ScalarNode) or node.tag != "tag:yaml.org,2002:str"
            or node.start_mark.line != node.end_mark.line or node.style in {"|", ">"}):
        raise BoundaryError("unsupported_field", "The copyright value must be a simple text scalar.")
    line_start = text.rfind("\n", 0, offset + node.start_mark.index) + 1
    prefix = text[line_start:offset + node.start_mark.index]
    if not re.fullmatch(r"copyright:[ \t]+", prefix):
        raise BoundaryError("unsupported_field", "The copyright key must use the simple top-level form.")
    # YAML quoting preserves the scalar. Markdown escapes preserve plain text in Pandoc's AST.
    literal = re.sub(r"([\\`*_{}\[\]<>#&|~^$])", r"\\\1", value)
    return offset + node.start_mark.index, offset + node.end_mark.index, json.dumps(literal, ensure_ascii=False)


def html_replacement(text, value):
    head = HeadParser(text)
    matches = [(offset, raw) for name, offset, raw in head.notices if name == "copyright"]
    if not head.complete or len(matches) != 1:
        raise BoundaryError("unsupported_field", "One copyright meta tag in an explicit head is required.")
    offset, tag = matches[0]
    simple = re.fullmatch(
        r"""<meta\s+name\s*=\s*(['"])copyright\1\s+content\s*=\s*(['"])(.*?)\2\s*/?>""",
        tag, re.IGNORECASE,
    )
    if simple is None:
        raise BoundaryError("unsupported_field", "The copyright tag must use the simple quoted form.")
    return offset + simple.start(3), offset + simple.end(3), escape(value, quote=True)


def text_patch(source, file_format, values, read_exif):
    if set(values) != {"copyright"}:
        raise BoundaryError("unsupported_field", "Only copyright has a verified text document write mapping.")
    value = values["copyright"]
    markdown = file_format == "MARKDOWN"
    reader = "markdown" if markdown else "html"
    text = read_text(source)
    replacement = markdown_replacement if markdown else html_replacement
    start, stop, scalar = replacement(text, value)
    payload = (text[:start] + scalar + text[stop:]).encode("utf-8")
    if len(payload) > MAX_DOCUMENT_BYTES:
        raise BoundaryError("limit_exceeded", "The updated document exceeds its size limit.")

    def edit(path):
        path.write_bytes(payload)

    def verify(path):
        semantic = read_document(path, reader, ["copyright"])
        observations = semantic["fields"]["copyright"]["observations"]
        if not any(item["native_field"] == "copyright" and item["value"] == value for item in observations):
            raise BoundaryError("readback_mismatch", "Pandoc did not return the expected copyright.")
        if not markdown:
            native = read_exif(path, "HTML", ["copyright"])
            items = native["fields"]["copyright"]["observations"]
            if not any(item["native_field"] == "Copyright" and item["value"] == value for item in items):
                raise BoundaryError("readback_mismatch", "ExifTool did not return the expected copyright.")

    target = "Pandoc:copyright" if markdown else "HTML:Copyright"
    return {target: value}, verify, edit
