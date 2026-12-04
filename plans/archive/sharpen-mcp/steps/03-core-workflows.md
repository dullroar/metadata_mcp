---
id: 03-core-workflows
status: done
depends_on: [02-tool-boundary]
touches:
  - server.py
  - mcp_tools/**
  - tests/**
  - requirements.txt
  - Dockerfile
  - scripts/test_docker.sh
  - plans/sharpen-mcp/steps/03-core-workflows.md
lane: none
requirements: [R3]
gate: bash scripts/test_docker.sh && python3 scripts/check_context.py && git diff --check
evidence: gate passed 2026-11-23 (driver-verified)
claimed_by: codex cli-default
claimed_at: "2026-11-23T03:47:23Z"
---

# Deliver the core workflows

Implement every Core row of the [catalog](../catalog.md) with the schema and defaults documented in step 01. Preserve output semantics from supported existing workflows or record a migration mapping where the new contract is deliberately different.

Use field observations with canonical name, native field and group, backend, original value type, and status. Keep blocked/unknown formats distinct from supported files whose field is absent or blank. If any authoritative source contains non-empty text after trim, it counts as present, with reported conflicts for inconsistent values. Do not infer copyright ownership or licensing. Scoped typed writes use explicit destination, preview and expected state, atomic temp copies, and re-read verification. Preserve original content and untouched tags. Never advertise PDF metadata stripping as irreversible sanitization. Avoid exposing whole document bodies, raw metadata blobs, location data or file content in ordinary results. Keep document semantics via Pandoc and native/container metadata via ExifTool or Mutagen according to support.

Each workflow needs a successful real backend case and at least one applicable failure or unsupported case. Use MCP stdio to test representative calls and validate generated file contents or measured properties. Cover the explicitly named headline scenario end to end.

## Resume notes

- The core catalog runs through MCP stdio. The copyright scan checks
  EXIF, IPTC, XMP language alternatives, HTML metadata, Markdown front
  matter, ID3, APEv2, and Vorbis comments. Conflicts count as present.
  Unreadable files, unknown formats, and incomplete coverage have separate
  results.
- The stdio checks cover discovery, rejection, the folder rights audit,
  comparison, stale export previews, formula-safe CSV output, and native
  read-back. They check source preservation, PNG pixels, image and video
  dimensions, audio duration, the PDF page count, and untouched text bytes.
- The unchanged step gate passed. Docker ran 22 unit tests and the
  MCP stdio checks. Context and whitespace validation also passed.
- DOCX native coverage remains incomplete in the test image because it
  lacks Archive::Zip. Text writes cover a unique copyright scalar or meta
  tag in the tested Markdown or HTML layout. Other text fields and
  layouts return an explicit error.
- For migration, replace raw reads with canonical field selections. Use
  `read_document_attributes` for Pandoc semantics and `read_metadata`
  for native fields. Use `find_missing_metadata` or `audit_metadata`
  for a folder. Replace an in-place write with a preview and apply to
  a new destination. The preview token binds the request and source state.
