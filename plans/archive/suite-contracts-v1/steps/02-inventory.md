---
id: 02-inventory
status: done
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
claimed_by: codex cli-default
claimed_at: "2027-01-02T03:43:15Z"
evidence: gate passed 2027-01-02 at tree 21d6163ada0b (driver-verified)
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

### Command results

On 2027-01-02 UTC, the gate ran at
`0b177e7aa5e7cda7b1732b55c4ea04571596ab58` with local changes to the six
files in `touches`. Commit `6afe4d7c65cc2398a2c6e7145be5ca725580a4bf`
contains those changes. The next commit adds only this evidence.

- `git status --short --branch`, `git status --short`, `git log -5 --oneline`
  and `git rev-parse HEAD` confirmed the clean starting branch, the
  discovery merge and the implementation revision. `date -u` gave the date.
- `cat`, `head`, `sed`, `rg`, `ls` and `wc -l` traced the instructions,
  fixtures, callers, boundary checks, native reads, record parsers and tests.
  A search for WebP code in non-JSON plan fixtures found none (exit 1).
  `which exiftool` found the backend.
- `python3 scripts/plan_preflight.py plans/suite-contracts-v1` reported
  zero errors and zero notes.
- `python3 -c` probes checked server import, ExifTool 12.76, image headers,
  descriptor fields and both live schema pairs at protocol 2025-11-25.
  The existing WebP fixture uses VP8. The new tests assemble a VP8L file.
  `PYTHONPATH=tests python3 -c` probes checked the native tags, both
  source formats, the descriptor digest and four unexpected JPEG markers.
  The first reader missed markers F1, C0, C8 and DC. The new JPEG scan
  checks frame headers and rejects unlisted markers. Tests cover all four.
- `PYTHONPATH=tests python3 -m unittest -v test_webp_inventory.InventoryTests`
  ran seven tests, then nine after the JPEG and failure checks (exit 0 each).
- `PYTHONPATH=tests python3 -m unittest -v test_webp_inventory.PrivateWireTests test_suite_discovery.DiscoveryTests.test_private_webp_read_descriptors`
  ran two tests outside the sandbox (exit 0). Step 01 records the
  sandbox transport hang.
- `PYTHONPATH=tests python3 -m unittest -v test_webp_inventory test_suite_discovery test_tool_contract test_transfer.Transfer.test_ordered_records_byte_verification_and_stale_preview test_transfer.Transfer.test_webp_label`
  ran once outside the sandbox (exit 0, 45 tests, zero skips).
  The native reader checked typed fields and exact payloads. A verified
  source record could not supply stripped fields. The title-only case
  used the fixed pixel receipt from the other peer.
- `git diff --check`, `git diff --cached --check`, `git diff --stat`,
  `git diff --cached --stat` and `git diff` confirmed the file scope and
  clean whitespace. `git add` and `git commit` saved the six files.
  The staged secret scan found no issues.
- At `6afe4d7` with only this step file changed,
  `python3 scripts/build_indexes.py --check` and
  `python3 scripts/check_context.py` returned 0. The same plan preflight
  reported zero errors and zero notes.

No focused check was skipped. The driver runs the full level, including
`bash scripts/test_docker.sh`. Full discovery and the complete stdio
smoke remain unverified here. The metadata tests do not prove pixel
equivalence. The pixel peer must check the actual pair.

## Resume notes

(none)
