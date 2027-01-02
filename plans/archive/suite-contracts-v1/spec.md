# suite-contracts-v1 execution agreement for file_metadata

Status: draft for operator dispatch

## Goal and exclusions

Keep all native calls and expose the [paired contract](handoff.md).
Do not grant routes or permit removal. Use synthetic inputs only.

## Requirements

### R1. Discover the complete local contract

- Basis: documented in mcp-suite-contracts S2 and S3 and the supplied
  [request and response](fixtures/discovery.json).
- Example: `capabilities({"contract_version":1,"tool":"capabilities","limit":20})`
  returns one file_metadata descriptor. An empty request keeps the native result.
  Reject a stale cursor and a schema change with the same version.
- Acceptance check: `tests/test_suite_discovery.py` and
  `tests/test_tool_contract.py`. Test all pages, filters and legacy calls.

### R2. Preserve native behavior and enforce the handoff

- Basis: documented in mcp-suite-contracts S3, S4 and S6 and
  [the handoff](handoff.md). The signatures there are proposed additions
  for this wave. The operator must resolve any conflict before dispatch.
- Example: use source and record for verify_metadata_record.
  Keep the existing copy_metadata selection limits. Selected XMP
  cannot prove that every embedded field survived.
  Reject a failed item as an input. Reject a pair across two roots.
- Acceptance check: `tests/test_suite_discovery.py`, `tests/test_transfer.py`,
  `tests/test_webp_inventory.py` and `tests/test_webp_transfer.py`.

### R3. Verify embedded fields and blocks independently

- Basis: documented in mcp-suite-contracts S6 and the inventory and
  embedded members of [the proof schema](fixtures/webp-proof.schema.json).
- Example: accept an upright, single, unprofiled JPEG or PNG still with
  supported EXIF and XMP. Check capture time, subseconds, offset,
  orientation, camera make and model, title, rights, keywords and GPS.
  Reject missing fractions, changed offsets, lost GPS, duplicate XMP,
  conflicting tags, reordered keywords, extra tags, unreadable data,
  IPTC, ICC, thumbnails, motion, animation, unknown or ancillary data.
  A sidecar cannot supply a missing embedded field.
- Acceptance check: `tests/test_webp_inventory.py` on both source and
  final bytes. Each unsupported field or block must prevent transfer.

### R4. Bind a private preview to one new output

- Basis: documented in mcp-suite-contracts S6 and the preview and
  transfer members of [the proof schema](fixtures/webp-proof.schema.json).
- Example: approve one new destination for the exact pair. Reject
  a changed file or grant, a missing token or a different destination.
  No preview writes a file. No failure can produce verified success.
- Acceptance check: `tests/test_webp_transfer.py` including fresh
  independent read-back, privacy checks and output conflicts.

## Constraints and assumptions

Use [the examples](fixtures/webp.json) as interface fixtures. They cannot
prove a native conversion. Check actual bytes with installed backends.
Use the existing filesystem policy and resource limits. Keep raw values
and approvals private. Fail closed on missing evidence.

## Domain challenge

A matching pixel digest with a valid source record and only a matching
title contradicts the confirmed S6 rule for complete proof. The parent
requires `hold`. A failed read cannot establish absence.

## Delegated authority

Edit only the named paths and step evidence. The only permitted edits
to existing tests are the exact catalog additions listed in the steps.
Preserve every existing assertion and negative case.
Never change grants, controls, gates, workflows or other repositories.

## Acceptance and evidence

Protect every check named above and each full gate command. Run the
combined full level in `test-levels.toml` including
`bash scripts/test_docker.sh`. Record evidence per step. A skip or
missing backend cannot establish success.

## Escalate when

Record a conflict, required scope change or impossible protected check
in Resume notes. Ask the operator for an amendment. Fix failures in scope.

## Exceptions and retirements

None. Require a separate decision for a test or documentation error,
a withdrawn requirement or a tolerated violation. Use the repository
exception record for an approved violation. Keep the original rule.
