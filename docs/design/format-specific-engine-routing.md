---
gist: "Read when: adding a file format, changing which engine reads a format, or extending the canonical field catalog."
---

# Format-specific engine routing

**Decision.** ExifTool handles embedded metadata. Mutagen handles audio tags.
Pandoc reads semantics from text documents. Small in-process handlers cover
simple text formats. Tools accept canonical fields and fixed operations. Use
bounded directory scans or explicit manifests for batches. Do not expose
arbitrary ExifTool arguments through MCP.

**Boundary.** The server coordinates local tools. It does not provide a
universal metadata parser. See the [tool reference](../tool-reference.md) for
supported formats, fields, and operations.
