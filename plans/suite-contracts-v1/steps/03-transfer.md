---
id: 03-transfer
status: pending
depends_on: [02-inventory]
touches:
  - server.py
  - mcp_tools/webp_transfer.py
  - tests/test_webp_transfer.py
  - mcp_tools/descriptors.json
  - tests/test_suite_discovery.py
  - tests/test_tool_contract.py
lane: none
gate: PYTHONPATH=tests python3 -m unittest -v test_webp_transfer test_webp_inventory test_suite_discovery test_tool_contract test_transfer
requirements: [R2, R3, R4]
test_level: full
claimed_by: ""
claimed_at: ""
evidence: ""
---

# Bind private approval to a new WebP derivative

## Change

Match the host policy. The new private operation has a 7200 second timeout.

Implement only `transfer_webp_metadata` from [the handoff](../handoff.md).
Use fs.scoped and the existing bounded file, deadline and publication
checks. Require a supported inventory and an untagged, lossless, static
WebP stage. Verify the record digest against a fresh records.snapshot.
Bind the preview to the exact inputs and destination. Show sensitive
coverage privately. Reject stale approval or a changed scope.

Write in private scratch space. Preserve the image stream and embed
the exact supported EXIF and XMP payloads. Validate RIFF sizes, flags,
order and padding. Reopen with the independent reader from step 02.
Compare all fields and blocks before exclusive publication. Recheck the
inputs and output path. Verify the published bytes again. On failure
return no verified receipt. Keep uncertain output isolated for review.

Add only this name to TOOLS in test_tool_contract.py. Add a private
write descriptor with preview approval and a fixed schema digest.
Extend discovery tests only for this addition. Exercise real preview,
apply and fresh read-back over stdio. Test wrong and missing tokens,
changed input, root, destination, policy and version, output conflict,
sensitive data leaks, a failed writer, a failed reader and tampering
after publication. Check that a rejected preview writes nothing and
a failed check cannot promote a result. Repeat all R3 blockers.

## Do not change

Keep the gate, scope and existing assertions intact. Add no permissions.
Do not modify the seed fixtures or the shared filesystem policy.

## Already done by earlier steps

02-inventory supplies independent reads. 01-discovery supplies fixtures.

## Done when

The original and stage stay byte-identical. Only the approved destination
can receive a new file. The separate final reader confirms the full
inventory. The writer cannot grant review eligibility.

## Record

Record the command, result, date, revision and skips in evidence. Follow
the [goal](../goal.md) for incomplete work. Commit on the step branch.

## Resume notes

(none)
