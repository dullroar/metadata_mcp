---
id: 02-inventory
status: pending
depends_on: [01-discovery]
touches:
  - server.py
  - mcp_tools/webp_inventory.py
  - tests/test_webp_inventory.py
  - mcp_tools/descriptors.json
  - tests/test_suite_discovery.py
  - tests/test_tool_contract.py
lane: none
gate: PYTHONPATH=tests python3 -m unittest -v test_webp_inventory test_suite_discovery test_tool_contract test_transfer.Transfer.test_ordered_records_byte_verification_and_stale_preview test_transfer.Transfer.test_webp_label
requirements: [R2, R3]
test_level: full
claimed_by: ""
claimed_at: ""
evidence: ""
---

# Inventory the source and independently read the final WebP

## Change

Match the host policy. The new private operation has a 1800 second timeout.

Implement only `inventory_webp_source` and `verify_webp_metadata`
from [the handoff](../handoff.md). Use structured tools with fs.scoped,
boundary.local_path, request_deadline and response_within_limit.
Reuse bounded native reads, observations and records where they cover
the data. Inspect container framing and every occurrence separately.
Do not assume the record covers every field.

Classify each field and block as absent, supported or blocking. Preserve
unreadable, unknown and unavailable observations. Compare namespace,
representation, units, precision, sequence, multiplicity and typed value
hashes. Check exact EXIF and XMP payload bytes without container framing.
Disclose omissions. Never normalize times or round GPS coordinates.
Use an independent reader to reopen the actual final WebP. Check raw
chunks and typed tags. Never read back from a sidecar or writer cache.

Add only these two names to TOOLS in test_tool_contract.py. Keep the
closed schema and root assertions. Add private read descriptors with
fixed schema digests. Extend discovery tests only for these additions.
Use a synthetic tagged JPEG and an independently prepared WebP. Test
all R3 blockers, changed hashes and backend failure. Check stdio privacy
and the separate source record with preserve_metadata and
verify_metadata_record. Verify that a stripped WebP fails with a valid
record and that a title-only copy fails with full pixel evidence.

## Do not change

Keep the gate, scope and existing assertions intact. Add no permissions.
Do not modify the seed fixtures or the shared filesystem policy.

## Already done by earlier steps

01-discovery supplies the roster, proof examples and discovery tests.

## Done when

The full inventory matches the tagged pair. Each omission and extra tag
blocks independent read-back. No check changes the inputs.

## Record

Record the command, result, date, revision and skips in evidence. Follow
the [goal](../goal.md) for incomplete work. Commit on the step branch.

## Resume notes

(none)
