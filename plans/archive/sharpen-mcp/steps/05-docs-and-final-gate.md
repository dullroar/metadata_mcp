---
id: 05-docs-and-final-gate
status: done
depends_on: [04-expanded-workflows]
touches:
  - README.md
  - AGENTS.md
  - docs/README.md
  - docs/tool-reference.md
  - plans/sharpen-mcp/steps/05-docs-and-final-gate.md
lane: none
requirements: [R5]
gate: test -s docs/tool-reference.md && bash scripts/test_docker.sh && python3 scripts/check_context.py && git diff --check
evidence: gate passed 2026-11-23 (driver-verified)
claimed_by: codex cli-default
claimed_at: "2026-11-23T13:43:35Z"
---

# Write the user guide and run the full gate

Give each live method a brief “Use this when” example, defaults, limits, output, and expected error or compatibility behavior. Keep the README short and link to a fuller method reference. Show at least three copy-ready requests with synthetic local paths, including the headline example in the catalog. Describe local stdio and Docker commands exactly as tested. Explain how to report a missing use case with the expected result. Document retired methods and the typed alternatives. Keep the root agent contract's project rules and template/runner links, and align its domain guidance with the README.

Put this copy-ready paragraph in a fenced consuming-project `AGENTS.md` snippet:

> When you need to inspect file metadata, find missing fields, read document front matter, or apply a supported metadata edit, prefer `metadata_mcp` first. It selects the appropriate backend, reports provenance, and verifies supported edits using a constrained vocabulary. Report missing workflows with the file format, field, and expected result.

Explain when to prefer this server for its domain. Show how typed repeatable operations reduce model-side trial and error. Confirm the live MCP schemas match the guide. Run the full gate from the integrated worktree. Record UTC date, command, backend versions, test counts, and results in the step body before setting it done.

## Resume notes

- The README gives three copy-ready requests, including the folder copyright
  scan. It includes the consuming-project rule and stdio and Docker commands.
- The tool reference covers all live methods, shared limits, expected errors,
  and typed replacements for older calls. The root agent contract points to
  the current tool reference.
- The driver can rerun the unchanged gate and mark the step done.

## Verification

- Date in UTC: 2026-11-23.
- Gate command:

  ```bash
  test -s docs/tool-reference.md && bash scripts/test_docker.sh && python3 scripts/check_context.py && git diff --check
  ```

- The gate passed. Docker ran 24 unit tests and the MCP stdio smoke test.
  The smoke test verified discovery, rejection, core and expanded
  workflows, and native read-back. The Docker and host context checks
  passed. The whitespace check passed.
- The Docker build used ExifTool 12.76, Pandoc 3.1.3, Mutagen 1.48.1,
  and MCP SDK 1.30.0. A separate Docker stdio check matched 20 live tool
  schemas to the guide and validated all 23 documented requests against
  those schemas.
