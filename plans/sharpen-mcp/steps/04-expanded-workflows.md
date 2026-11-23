---
id: 04-expanded-workflows
status: done
depends_on: [03-core-workflows]
touches:
  - server.py
  - mcp_tools/**
  - tests/**
  - requirements.txt
  - Dockerfile
  - scripts/test_docker.sh
  - docs/backend-notes.md
  - plans/sharpen-mcp/steps/04-expanded-workflows.md
lane: none
requirements: [R4]
gate: bash scripts/test_docker.sh && python3 scripts/check_context.py && git diff --check
evidence: gate passed 2026-11-23 (driver-verified)
claimed_by: codex cli-default
claimed_at: "2026-11-23T13:38:04Z"
---

# Deliver the expanded workflows

Implement the Expanded rows of the [catalog](../catalog.md) as distinct bounded workflows over shared server helpers. Group tests by operation family. Verify output limits, deterministic ordering, and repeat calls. Retain checks and supported behavior from earlier steps.

If a pinned backend lacks a capability, record the actual failing probe and safe alternatives. Block or obtain a documented disposition before claiming the row complete. Never expose a raw backend argument as an escape hatch. Keep documented backend capabilities true of the shipped Docker image.

## Resume notes

- Implemented the eight expanded workflows. Copy checks the donor, source,
  and any approved replacement. Each manifest record has its own preview
  token and verified write. Scan results use path order. Manifest results
  use record order.
- Docker stdio checks cover source preservation, stale preview conflicts,
  partial manifest results, location and serial presence, altitude omission,
  and privacy removal. They also cover equal and conflicting date instants,
  missing offsets, fractional seconds, document reader coverage, and scan
  limits. Repeated previews and read-only calls give the same results.
- ExifTool can drop default EXIF fields when it removes an empty directory.
  The check permits only the measured default values for a removed
  directory. The JPEG scan data and unrelated copyright survive.
- The unchanged gate passed with 24 unit tests, MCP stdio checks, context
  checks, and whitespace validation. The driver can rerun the gate.
