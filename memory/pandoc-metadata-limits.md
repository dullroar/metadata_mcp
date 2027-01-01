---
gist: "Read when: routing a metadata read for PDF, Word, OOXML, ODF or EPUB through Pandoc."
---

# Pandoc metadata limits

- 2027-01-01 - A `not_applicable` result from `read_document_attributes`
  redirects container files to `read_metadata`. Check `capabilities.extensions`
  before retrying. The redirect includes EPUB, which has no registered reader.
  For OOXML and ODF, [the package reader](../mcp_tools/office.py) reads
  selected properties without Archive::Zip. Check per-field status.
  [Transfer tests](../tests/test_transfer.py) cover all six package formats.
- 2026-12-04 - `read_document_attributes` accepts Markdown and HTML only.
- 2026-09-20 - The [original Pandoc probe](../docs/backend-notes.md#pandoc-metadata-and-text-edits)
  rejected PDF and omitted DOCX subject and custom properties.
