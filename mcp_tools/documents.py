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
        self.properties = {}
        self.titles = []
        self.title_ends = []
        self.end = None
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
        elif tag == "title" and self.heads > self.closes:
            line, column = self.getpos()
            self.titles.append(self.starts[line - 1] + column + len(self.get_starttag_text()))
        elif tag == "meta" and self.heads > self.closes:
            names = [value.lower() for key, value in attrs if key == "name" and value]
            if any(name in {"author", "description", "title"} for name in names):
                if len(names) != 1 or sum(key == "content" for key, _ in attrs) != 1:
                    self.ambiguous = True
                line, column = self.getpos()
                self.properties.setdefault(names[0], []).append((self.starts[line - 1] + column, self.get_starttag_text()))
            if any(name in {"copyright", "rights"} for name in names):
                if len(names) != 1 or sum(key == "content" for key, _ in attrs) != 1:
                    self.ambiguous = True
                line, column = self.getpos()
                self.notices.append((names[0], self.starts[line - 1] + column, self.get_starttag_text()))

    def handle_endtag(self, tag):
        line, column = self.getpos()
        if tag == "title" and self.heads > self.closes:
            self.title_ends.append(self.starts[line - 1] + column)
        if tag == "head":
            self.closes += 1
            self.end = self.starts[line - 1] + column

    @property
    def complete(self):
        return self.heads == self.closes == 1 and not self.ambiguous


def markdown_update(text, field, value):
    name = DOCUMENT_KEYS[field][0]
    nodes, uncertain = front_matter(text)
    if uncertain or (field == "copyright" and "rights" in nodes):
        raise BoundaryError("unsupported_field", "Use a single unambiguous leading YAML block.")
    literal = re.sub(r"([\\*_{}\[\]<>#&|~^$\x60])", r"\\\1", value)
    scalar = json.dumps(literal, ensure_ascii=False)
    if name not in nodes:
        newline = "\r\n" if "\r\n" in text else "\n"
        line = name + ": " + scalar + newline
        start = YAML_OPEN.match(text)
        if not start:
            pos = int(text.startswith("\ufeff"))
            return text[:pos] + "---" + newline + line + "---" + newline + newline + text[pos:]
        pos = start.end() + 1
        return text[:pos] + line + text[pos:]
    node, offset = nodes[name]
    if (not isinstance(node, yaml.ScalarNode) or node.tag != "tag:yaml.org,2002:str"
            or node.start_mark.line != node.end_mark.line or node.style in {"|", ">"}):
        raise BoundaryError("unsupported_field", "The target must be a simple text scalar.")
    line_start = text.rfind("\n", 0, offset + node.start_mark.index) + 1
    prefix = text[line_start:offset + node.start_mark.index]
    if not re.fullmatch(name + r":[ \t]+", prefix):
        raise BoundaryError("unsupported_field", "Use a simple top-level field.")
    return text[:offset + node.start_mark.index] + scalar + text[offset + node.end_mark.index:]


def html_update(text, field, value):
    head = HeadParser(text)
    name = DOCUMENT_KEYS[field][0]
    if not head.complete or head.end is None:
        raise BoundaryError("unsupported_field", "One explicit HTML head is required.")
    encoded = escape(value, quote=True)
    if field == "title":
        if head.properties.get(name) or len(head.titles) != len(head.title_ends) or len(head.titles) > 1:
            raise BoundaryError("unsupported_field", "Multiple or ambiguous titles.")
        if not head.titles:
            return text[:head.end] + "<title>" + encoded + "</title>" + text[head.end:]
        start, stop = head.titles[0], head.title_ends[0]
        if stop < start or "<" in text[start:stop]:
            raise BoundaryError("unsupported_field", "Use a single plain title.")
        return text[:start] + encoded + text[stop:]
    matches = head.properties.get(name, [])
    if field == "copyright":
        if any(key != name for key, _, _ in head.notices):
            raise BoundaryError("unsupported_field", "Ambiguous rights metadata.")
        matches = [(offset, raw) for _, offset, raw in head.notices]
    if not matches:
        return text[:head.end] + f'<meta name="{name}" content="{encoded}" />' + text[head.end:]
    if len(matches) != 1:
        raise BoundaryError("unsupported_field", "A unique meta tag is required.")
    offset, tag = matches[0]
    simple = re.fullmatch(
        rf"""<meta\s+name\s*=\s*(['"]){name}\1\s+content\s*=\s*(['"])(.*?)\2\s*/?>""",
        tag, re.IGNORECASE,
    )
    if simple is None:
        raise BoundaryError("unsupported_field", "Use a simple quoted meta tag.")
    return text[:offset + simple.start(3)] + encoded + text[offset + simple.end(3):]


def text_patch(source, file_format, values, read_exif):
    markdown = file_format == "MARKDOWN"
    reader = "markdown" if markdown else "html"
    text = read_text(source)
    update = markdown_update if markdown else html_update
    for field, value in values.items():
        text = update(text, field, value)
    payload = text.encode("utf-8")
    if len(payload) > MAX_DOCUMENT_BYTES:
        raise BoundaryError("limit_exceeded", "The updated document exceeds its size limit.")

    def edit(path):
        path.write_bytes(payload)

    def verify(path):
        if path.read_bytes() != payload:
            raise BoundaryError("readback_mismatch", "The text differs from the planned bytes.")
        semantic = read_document(path, reader, list(values))["fields"]
        native = {} if markdown else read_exif(path, "HTML", list(values))["fields"]
        for field, value in values.items():
            for details in [semantic[field]] + ([] if markdown else [native[field]]):
                items = [item.get("value") for item in details["observations"]]
                if details["status"] != "present" or items not in ([value], [[value]]):
                    raise BoundaryError("readback_mismatch", "A document property did not match read-back.")

    prefix = "Pandoc:" if markdown else "HTML:"
    return {prefix + (DOCUMENT_KEYS[f][0] if markdown else DOCUMENT_KEYS[f][0].title()): v
            for f, v in values.items()}, verify, edit
