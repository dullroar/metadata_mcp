---
id: 01-discovery
status: pending
depends_on: []
touches:
  - plans/AGENTS.md
  - server.py
  - mcp_tools/suite_advertise.py
  - mcp_tools/descriptors.json
  - tests/fixtures/discovery.json
  - tests/fixtures/webp.json
  - tests/fixtures/webp-proof.schema.json
  - tests/test_suite_discovery.py
  - mcp_tools/boundary.py
lane: none
gate: python3 scripts/build_indexes.py && PYTHONPATH=tests python3 -m unittest -v test_suite_discovery test_tool_contract
requirements: [R1, R2]
test_level: full
claimed_by: ""
claimed_at: ""
evidence: ""
---

# Serve v1 discovery and preserve native calls

## Change

Run `python3 scripts/build_indexes.py`. Check the new entry in
`plans/AGENTS.md`. Copy the portable helper and descriptors from
`fixtures/` into `mcp_tools/`. Copy the two JSON examples and proof
schema into `tests/fixtures/` (discovery.json, webp.json and
webp-proof.schema.json). Load by module location. Test without the plan.

Use the exact input and output schemas in discovery.json. Keep the
native zero-argument call. Validate the raw v1 object before coercion.
Reject nulls, extra fields, booleans as integers, partial queries
without a version and unsupported versions. Call `suite_advertise.page`
with public descriptors, all actual list_tools schema pairs and the
negotiated protocol. Use REVIEWED_PROTOCOL for direct tests only.
Check both schemas at that revision before reporting session digests.
Never create the expected digests from the live request.

Run stdio tests for every original name, role, option, unit, proof,
effect, limit and schema digest. Replay the filtered example and collect
all pages in order. Reject a changed schema at the same version, a
swapped name and stale, expired or reused cursors across queries.
Test unknown tools and an untested backend. Keep availability unknown
without a positive native probe. Check that errors and pages leak no
paths, aliases, values or credentials. Keep native calls, warnings,
error codes and partial item order. Test the handoff with the supplied
receipts. Check the public proof shapes. Reject a missing reader,
pixel-only approval and a sidecar used as embedded evidence. Test
refusal when a pair cannot use one safe input root. Keep these as
fixture tests. The parent owns workflow approval and the final decision.

Use MetadataMCP.list_tools and call_tool in boundary.py. Preserve the
closed schema and native validation. Keep server.capabilities() and
the empty stdio call, including record_coverage, named inputs, format
limits and alias names. Never include those alias names in v1.

## Do not change

Keep the gate, scope and existing assertions intact. Add no permissions.
Do not modify the seed fixtures or the shared filesystem policy.

## Already done by earlier steps

No earlier step. Use the supplied files and existing native tests.

## Done when

The old call and opt-in contract both work. All pages match the reviewed
roster. The new tests work in Docker discovery and outside the plan.

## Record

Record the command, result, date, revision and skips in evidence. Follow
the [goal](../goal.md) for incomplete work. Commit on the step branch.

## Resume notes

(none)
