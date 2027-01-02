---
id: 01-discovery
status: done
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
claimed_by: codex cli-default
claimed_at: "2027-01-02T03:23:20Z"
evidence: gate passed 2027-01-02 at tree c653c896e55a (driver-verified)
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

### Command results

On 2027-01-02 UTC, the worktree started at
`d5bfe31a16812a2574d79dfff63f3508a3f0473e`. The gate used that revision
with the nine files in `touches` changed. Commit
`0d1212c52c9bb996e34442f10ff94b2b10857902` contains those changes.
The next commit adds only this evidence.

- `git status --short --branch` and `git log -5 --oneline` showed a clean
  step branch at the seed. `git rev-parse HEAD` confirmed each revision.
- `python3 scripts/plan_preflight.py plans/suite-contracts-v1` reported
  zero errors and zero notes.
- `cat`, `head`, `ls`, `rg` and `sed` traced the plan, fixtures, MCP
  boundary, native calls, tests and Docker inputs. The final `rg` search
  found no plan paths in the runtime or new tests (exit 1).
- `python3 -c` probes compared the 32 live schema pairs with the reviewed
  digests. Only the old capabilities input differed. Two SDK inspection
  probes raised AttributeError for `mcp.server.Context` and
  `Context.session`. Inspection of the actual call handler confirmed
  `context.protocol_version` in MCP 2.4.1. After the edit the direct
  response matched the filtered example. All five copies matched the
  supplied files byte for byte.
- `python3 scripts/build_indexes.py` and `git diff plans/AGENTS.md`
  showed one new plan entry. `python3 scripts/build_indexes.py --check`
  and `python3 scripts/check_context.py` returned 0.
- `PYTHONPATH=tests python3 -m unittest -v test_suite_discovery`
  stopped at the native partial item test in the sandbox. I interrupted
  the run (exit 130). A `ps` check saw only its own sandbox.
  A focused `PYTHONPATH=tests timeout 15s python3 -c` run with
  `faulthandler` showed the event loop in select and the AnyIO worker
  waiting on its queue (exit 124).
- `PYTHONPATH=tests timeout 60s python3 -m unittest -v test_suite_discovery`
  ran all seven initial tests outside the sandbox (exit 0).
  `PYTHONPATH=tests python3 -m unittest -v test_suite_discovery.HandoffFixtureTests`
  ran both added fixture tests in the sandbox (exit 0).
- `python3 scripts/build_indexes.py && PYTHONPATH=tests python3 -m unittest -v test_suite_discovery test_tool_contract`
  ran once outside the sandbox (exit 0, 32 tests, zero skips).
  Stdio used a temporary working directory. It checked the original
  roster at 2025-11-25 and a negotiated digest at 2025-06-18.
- `git diff --check`, `git diff --cached --check` and
  `git diff --cached --stat` showed no whitespace errors and nine
  scoped files. `git add` and `git commit` saved the implementation.
  The staged secret scan reported zero findings.

No focused check remains skipped. The driver runs the full level,
including `bash scripts/test_docker.sh`. Docker discovery and the full
native smoke test remain unverified here. The WebP fixtures check the
handoff only. They cannot prove a conversion.

## Resume notes

(none)
