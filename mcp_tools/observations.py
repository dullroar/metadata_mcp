"""Common provenance and field status for bounded metadata observations."""

import json
import re
from unicodedata import normalize

from .boundary import BoundaryError

PRESENCE_ONLY = {"location", "device_identifier"}


def text_values(value):
    values = value if isinstance(value, list) else [value]
    return {normalize("NFC", item.strip()) for item in values if isinstance(item, str) and item.strip()}


def notices(value):
    return {text for text in text_values(value) if not re.fullmatch(r"[a-z][a-z0-9+.-]*://\S+", text, re.I)}


def observation(field, backend, group, tag, value, original_type, *, include_sensitive=False, **provenance):
    result = {
        "field": field, "backend": backend, "native_group": group, "native_field": tag,
        "original_type": original_type, "status": "present", **provenance,
    }
    if value is None or value == [] or (field == "copyright" and not notices(value)):
        result["status"] = "missing"
    elif isinstance(value, str) and not value.strip():
        result["status"] = "missing"
    if field in PRESENCE_ONLY and not include_sensitive:
        result["present"] = result["status"] == "present"
        return result
    if len(json.dumps(value, ensure_ascii=False).encode()) > 1024:
        raise BoundaryError("limit_exceeded", "A native value exceeds the field size limit.")
    result["value"] = value
    return result


def summarize(field, items):
    if len(items) > 16:
        raise BoundaryError("limit_exceeded", "A field exceeds the observation limit.")
    present = [item for item in items if item["status"] == "present"]
    status = "present" if present else "missing"
    if field == "copyright" and len(set().union(*(notices(item["value"]) for item in present))) > 1:
        status = "conflicting"
    return {"status": status, "observations": items}
