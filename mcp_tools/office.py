"""Read and edit bounded package properties without converting document content."""

import hashlib
import re
import tempfile
import zipfile
import zlib
from xml.dom import minidom
from xml.parsers.expat import ExpatError

from .boundary import BoundaryError, MAX_DOCUMENT_BYTES, MAX_FILE_BYTES
from .observations import observation, summarize

DC = "http://purl.org/dc/elements/1.1/"
TERMS = "http://purl.org/dc/terms/"
CP = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
PROPERTY_REL = REL + "/metadata/core-properties"
PROPERTY_MIME = "application/vnd.openxmlformats-package.core-properties+xml"
META = "urn:oasis:names:tc:opendocument:xmlns:meta:1.0"
OD = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
OO = {
    "DOCX": ("word/document.xml", "wordprocessingml.document"),
    "XLSX": ("xl/workbook.xml", "spreadsheetml.sheet"),
    "PPTX": ("ppt/presentation.xml", "presentationml.presentation"),
}
ODF = {"ODT": "text", "ODS": "spreadsheet", "ODP": "presentation"}
WRITABLE = set(OO) | set(ODF)
FORMATS = {"." + name.lower(): name for name in sorted(WRITABLE)}
CAPABILITIES = {kind: ["title", "creator", "description"] for kind in sorted(WRITABLE)}
COMMON = {"title": (DC, "title"), "description": (DC, "description"),
          "subject": (DC, "subject"), "language": (DC, "language")}
CORE = {**COMMON, "creator": (DC, "creator"), "date": (TERMS, "created"), "keywords": (CP, "keywords")}
OPEN = {**COMMON, "creator": (META, "initial-creator"), "date": (META, "creation-date"),
        "keywords": (META, "keyword")}
PREFIXES = {DC: "dc", META: "meta"}
MAX_PARTS = 4096


def require(condition):
    if not condition:
        raise BoundaryError("unsupported_format", "Unverified, encrypted, signed or ambiguous office package.")


def xml(data):
    if len(data) > MAX_DOCUMENT_BYTES:
        raise BoundaryError("limit_exceeded", "The property part exceeds 2 MiB.")
    require(b"\0" not in data and not re.search(br"<!DOCTYPE|<!ENTITY", data, re.I))
    try:
        data.decode("utf-8-sig")
        doc = minidom.parseString(data)
        require(not doc.encoding or doc.encoding.lower() in {"utf-8", "utf8"})
        return doc
    except (UnicodeError, ExpatError, LookupError, RecursionError) as exc:
        raise BoundaryError("unreadable", "Invalid XML property part.") from exc


def part_for(kind):
    return "docProps/core.xml" if kind in OO else "meta.xml"


def checked_package(package, kind, *, editing=False, additions=None):
    items = package.infolist()
    names = {part.filename for part in items}
    if len(items) > MAX_PARTS or sum(part.file_size for part in items) > 128 << 20:
        raise BoundaryError("limit_exceeded", "Office package exceeds its entry or expanded size limit.")
    require(len({name.casefold() for name in names}) == len(items))
    for part in items:
        name = part.filename
        require(not part.flag_bits & 1 and part.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                and not name.startswith("/") and "\\" not in name and ".." not in name.split("/"))
        if editing:
            require(not any(token in name.lower() for token in ("signature", "vbaproject", "macros/")))
    def small(name):
        require(name in names and package.getinfo(name).file_size <= MAX_DOCUMENT_BYTES)
        return package.read(name)
    if kind in OO:
        content, mime = OO[kind]
        types = xml(small("[Content_Types].xml"))
        overrides = types.getElementsByTagNameNS(TYPES, "Override")
        entries = [node.getAttribute("ContentType") for node in overrides if node.getAttribute("PartName") == "/" + content]
        require(content in names and entries == ["application/vnd.openxmlformats-officedocument." + mime + ".main+xml"])
        rels = xml(small("_rels/.rels"))
        relationships = rels.getElementsByTagNameNS(REL, "Relationship")
        links = [link for link in relationships if link.getAttribute("Type") == PROPERTY_REL]
        if not links and part_for(kind) not in names:
            require(not any(node.getAttribute("PartName").lower() == "/docprops/core.xml" for node in overrides))
            require(not any(name.casefold() == "docprops/core.xml" for name in names))
            if additions is not None:
                require(not any(link.getAttribute("Id") == "rIdCoreProperties" for link in relationships))
                for name, tree, tag, attributes in (
                    ("_rels/.rels", rels, "Relationship",
                     {"Id": "rIdCoreProperties", "Target": part_for(kind), "Type": PROPERTY_REL}),
                    ("[Content_Types].xml", types, "Override",
                     {"PartName": "/" + part_for(kind), "ContentType": PROPERTY_MIME}),
                ):
                    root = tree.documentElement
                    require(root.namespaceURI == (REL if tree is rels else TYPES))
                    element = tree.createElementNS(root.namespaceURI, tag)
                    element.setAttribute("xmlns", root.namespaceURI)
                    for key, value in attributes.items():
                        element.setAttribute(key, value)
                    root.appendChild(element)
                    additions[name] = tree.toxml(encoding="utf-8")
            return f'<cp:coreProperties xmlns:cp="{CP}"/>'.encode()
        require(len(links) == 1 and links[0].getAttribute("Target").lstrip("/") == part_for(kind)
                and links[0].getAttribute("TargetMode") in ("", "Internal"))
    else:
        require("content.xml" in names and small("mimetype") ==
                ("application/vnd.oasis.opendocument." + ODF[kind]).encode())
        if editing:
            manifest = xml(small("META-INF/manifest.xml"))
            require(not manifest.getElementsByTagNameNS("*", "encryption-data"))
    return small(part_for(kind))


PACKAGE_ERRORS = (zipfile.BadZipFile, KeyError, ValueError, RuntimeError, OSError, EOFError, zlib.error, RecursionError)


def properties(path, kind, *, editing=False):
    try:
        with path.open("rb") as stream:
            require(stream.read(4) == b"PK\x03\x04")
        with zipfile.ZipFile(path) as package:
            data = checked_package(package, kind, editing=editing)
    except PACKAGE_ERRORS as exc:
        raise BoundaryError("incomplete", "Cannot read a verified property part.") from exc
    doc = xml(data)
    root = doc.documentElement
    if kind in OO:
        require((root.namespaceURI, root.localName) == (CP, "coreProperties"))
        return root, CORE
    require((root.namespaceURI, root.localName) == (OD, "document-meta"))
    nodes = root.getElementsByTagNameNS(OD, "meta")
    require(len(nodes) == 1 and nodes[0].parentNode is root)
    return nodes[0], OPEN


def nodes(root, name):
    return [n for n in root.childNodes if n.nodeType == n.ELEMENT_NODE and (n.namespaceURI, n.localName) == name]


def read_fields(path, kind, fields):
    root, mapping = properties(path, kind)
    result = {}
    for field in fields:
        if field not in mapping:
            result[field] = {"status": "unsupported", "observations": []}
            continue
        items = []
        for node in nodes(root, mapping[field]):
            require(all(n.nodeType in (n.TEXT_NODE, n.CDATA_SECTION_NODE) for n in node.childNodes))
            value = "".join(n.data for n in node.childNodes)
            items.append(observation(field, "office_xml", part_for(kind), node.tagName, value, "str"))
        result[field] = summarize(field, items)
        if len(items) > 1:
            result[field]["status"] = "conflicting"
    return {"status": "ok", "format": kind, "backend": "office_xml", "fields": result}


def patch(source, kind, values):
    if values.keys() - set(CAPABILITIES[kind]):
        raise BoundaryError("unsupported_field", "No portable office property. Keep this field separately.")
    root, mapping = properties(source, kind, editing=True)
    doc = root.ownerDocument
    for field, value in values.items():
        namespace, name = mapping[field]
        existing = nodes(root, (namespace, name))
        if existing:
            require(len(existing) == 1)
            node = existing[0]
            require(all(n.nodeType == n.TEXT_NODE for n in node.childNodes))
            while node.firstChild:
                node.removeChild(node.firstChild)
        else:
            prefix = PREFIXES[namespace]
            node = doc.createElementNS(namespace, prefix + ":" + name)
            node.setAttribute("xmlns:" + prefix, namespace)
            root.appendChild(node)
        node.appendChild(doc.createTextNode(value))
    try:
        payload = doc.toxml(encoding="utf-8")
    except RecursionError as exc:
        raise BoundaryError("limit_exceeded", "Excessive XML nesting.") from exc
    if len(payload) > MAX_DOCUMENT_BYTES:
        raise BoundaryError("limit_exceeded", "The edited properties exceed 2 MiB.")
    part = part_for(kind)
    expected = {}

    def edit(stage):
        try:
            with zipfile.ZipFile(stage) as src:
                additions = {}
                checked_package(src, kind, editing=True, additions=additions)
                with tempfile.TemporaryFile(dir=stage.parent) as scratch:
                    with zipfile.ZipFile(scratch, "w") as dest:
                        dest.comment = src.comment
                        for info in src.infolist():
                            data = payload if info.filename == part else (
                                additions[info.filename] if info.filename in additions else src.read(info))
                            expected[info.filename] = hashlib.sha256(data).digest()
                            dest.writestr(info, data)
                            if scratch.tell() > MAX_FILE_BYTES:
                                raise BoundaryError("limit_exceeded", "The edited package exceeds 64 MiB.")
                        if additions:
                            dest.writestr(part, payload)
                            expected[part] = hashlib.sha256(payload).digest()
                    if scratch.tell() > MAX_FILE_BYTES:
                        raise BoundaryError("limit_exceeded", "The edited package exceeds 64 MiB.")
                    scratch.seek(0)
                    content = scratch.read()
            stage.write_bytes(content)
        except PACKAGE_ERRORS as exc:
            raise BoundaryError("unreadable", "Cannot safely rewrite the package.") from exc

    def verify(stage):
        try:
            with zipfile.ZipFile(stage) as package:
                checked_package(package, kind)
                actual = {name: hashlib.sha256(package.read(name)).digest() for name in package.namelist()}
        except PACKAGE_ERRORS as exc:
            raise BoundaryError("readback_mismatch", "Cannot verify the new package.") from exc
        if expected != actual:
            raise BoundaryError("readback_mismatch", "A package part differs from the plan.")
        result = read_fields(stage, kind, values)["fields"]
        for key, value in values.items():
            if [row["value"] for row in result[key]["observations"]] != [value]:
                raise BoundaryError("readback_mismatch", "The requested office property differs.")

    return {mapping[field][1]: value for field, value in values.items()}, verify, edit
