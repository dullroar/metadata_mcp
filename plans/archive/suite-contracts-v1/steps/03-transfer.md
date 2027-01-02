---
id: 03-transfer
status: done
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
claimed_by: codex cli-default
claimed_at: "2027-01-02T03:53:48Z"
evidence: gate passed 2027-01-02 at tree 6a0e29c7c94d (driver-verified)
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

### Command results

On 2027-01-02 UTC, the gate ran at
`2e528e2f8f8a73805855934027e71db33ec86ce5` with local changes to the six
files in `touches`. Commit `8d1f0038541700ba7c91886128df509df8496858`
contains those changes. The next commit adds only this evidence.

- `git status --short --branch`, `git status --short`, `git log -5 --oneline`,
  `git log -2 --oneline` and `git rev-parse HEAD` confirmed the clean start,
  the inventory merge, the changed paths and the implementation commit.
  `date -u` gave the date.
- `cat`, `head`, `sed`, `ls`, `rg` and `wc -l` traced the instructions,
  schema, fixtures, existing readers, record digest, file scope,
  publication and tests. A search for Markdown in the fixture directory
  found no additional contract (exit 1).
- `python3 scripts/plan_preflight.py plans/suite-contracts-v1` reported
  zero errors and zero notes before implementation.
- `python3 -c` listed only the two WebP readers before the change.
  `PYTHONPATH=tests python3 -c` checked both live schemas at protocol
  2025-11-25 and calculated the new descriptor digest (exit 0).
- `PYTHONPATH=tests python3 -m unittest -v test_webp_transfer.TransferTests`
  ran 10 tests, then 13 after additional checks (exit 0 each).
  A changed scratch copy stopped publication. A failed final read or
  changed output left the private file for review without a receipt.
- `PYTHONPATH=tests python3 -m unittest -v test_webp_transfer.WireTests test_suite_discovery.DiscoveryTests.test_private_webp_transfer_descriptor`
  ran two tests outside the sandbox (exit 0). Step 01 records the
  sandbox transport hang. Stdio checked the source record, preview,
  apply, independent read-back, error privacy and discovery.
- `PYTHONPATH=tests python3 -m unittest -v test_webp_transfer test_webp_inventory test_suite_discovery test_tool_contract test_transfer`
  ran once outside the sandbox (exit 0, 68 tests, zero skips).
  The original and stage kept their bytes. The new file matched the
  independently assembled WebP and the full source inventory.
- `git diff server.py tests/test_suite_discovery.py`, `git diff --stat`,
  `git diff --check`, `git diff --cached --stat`, `git diff --cached --check`
  and `git diff --exit-code` confirmed scope, clean whitespace and no
  unstaged changes after staging. `git add` and `git commit` saved the
  six files. The staged secret scan found no issues.
- At `8d1f003` with only this step file changed,
  `python3 scripts/build_indexes.py --check` and
  `python3 scripts/check_context.py` returned 0. The same plan preflight
  reported zero errors and zero notes.

No focused check was skipped. The driver runs the full level, including
`bash scripts/test_docker.sh`. Full discovery and the complete stdio
smoke remain unverified here. The transfer checks the lossless container
and keeps the VP8L chunk. The pixel peer must verify decoded samples.
Only the host can decide if the item is eligible for review.

## Resume notes

(none)
