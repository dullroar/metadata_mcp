---
gist: "Read when: comparing metadata_mcp test and CI coverage with the baseline."
---

# Baseline

The measured tree is `90355aea43ff6f7c7f994c9fc187bb5cc81d6231` on the task branch. Measurements use the worktree root as working directory. Raw logs and scripts are held outside Git in the execution scratch directory. They are not portable evidence by themselves. Docker uses the unmodified gate and synthetic fixtures.

## Inputs and environment

The native host is Ubuntu 24.04.5 with Python 3.12.3, Git 2.43.0, Pandoc 3.1.3, ExifTool 12.76 and file 5.45. The primary checkout virtual environment provides MCP 1.27.2 and Mutagen 1.47.0. It lacks PyYAML. The first unmodified native discovery failed with three import errors for `yaml`. Adding the whole system package directory caused an unrelated `typing_extensions.Sentinel` import failure. The valid native measurements use a scratch directory that exposes only system PyYAML 6.0.1. They set `PYTHONPATH` to the task checkout and that directory. They disable bytecode writes and Git global and system configuration. No installed environment was changed. The Docker image uses Ubuntu 24.04, its own `/opt/venv`, and `requirements.txt` with MCP `>=1.27,<2`, jsonschema, mutagen and PyYAML. These dependencies are not lock-pinned. The controls requirement pins deterministic-controls to `3a2e9f3d95136958c54f73c831e84b971fc9a054`. The checkout action pins `11d5960a326750d5838078e36cf38b85af677262`.

## Local gate and timings

All timings below are wall seconds. They do not prove cold-cache performance. Docker run 1 built the image first in this series. Runs 2 and 3 used warm build cache. The stock Docker command is `bash scripts/test_docker.sh`. It builds, runs as a normal user with a read-only root and no network, then executes unittest discovery, real stdio smoke, and `scripts/check_context.py`. All three runs passed 57 tests, the smoke, and context checks with no skips. Their total times were 36.57, 30.26 and 29.21 seconds. Build, dependency setup and tests are combined in this local gate.

Native discovery used the primary virtual environment interpreter with the isolated YAML path and Git settings above. `python -m unittest discover -s tests -v` passed 57 tests with no skips in 6.20, 6.22 and 6.26 seconds. The first of these was not a clean machine or dependency cold start. Three focused runs used `python -m unittest discover -s tests -p PATTERN -v`.

| Pattern | Tests | Wall seconds |
| --- | ---: | --- |
| `test_inspect_file.py` | 8 | 0.66, 0.67, 0.64 |
| `test_document_attributes.py` | 7 | 0.47, 0.54, 0.49 |
| `test_tool_contract.py` | 9 | 0.49, 0.49, 0.48 |

The native smoke used a scratch venv whose `.pth` exposes the primary installed packages and isolated YAML. The MCP child filters `PYTHONPATH`, so this is necessary for the child. The sandboxed run timed out after 30 seconds with exit 124. This is not a test pass. The same stock smoke passed outside the sandbox in 19.25 seconds. Docker also exercised the complete actual stdio path successfully. The timeout does not establish its cause.

## Hosted contract

The `context` workflow runs on pull requests and pushes to `main`. Its independent Ubuntu jobs are `controls`, `check` and `docker`, with `contents: read`. The PR-only range secret checks are skipped on a push. `controls` runs context and tracked-secret checks. `check` runs tracked-secret, context and all-plan preflight checks. `docker` runs the stock Docker gate. There are no artifacts, release or deploy jobs in this workflow. Ruleset 27270356 requires all three exact check contexts with strict freshness, blocks deletion and non-fast-forward, and requires pull requests with zero approving reviews, stale-review dismissal, and extra approval for unattributed changes. Merge, squash and rebase are allowed.

The [baseline hosted run](https://github.com/dullroar/metadata_mcp/actions/runs/49005977880) tested the exact baseline SHA. All three jobs succeeded. Each queued for about 2 seconds. Controls spent 2 seconds in job setup, 5 in checkout and 5 in controls. Check spent 1 second in setup, 1 in checkout and 7 in context checks. Docker spent under 1 second in setup, 1 in checkout and 69 in its combined build and test step. GitHub timestamps have one-second resolution. Dependency setup and test stages are not separately timed by the job API. No artifact or deploy stage is present. PR-only secret-range checks were skipped because this was a push.

## Coverage inventory

The following are the stable unittest IDs emitted by the native runner. Each ran once. The suite uses subtests, whose successful individual IDs are not emitted by unittest. The authoritative case definitions remain in the named tests: document container formats, tool-contract argument and path denial cases, plan-preflight clean/done, invalid-input and overlap cases, and secret-guard rule, placeholder, format and forbidden-name cases. Preserve every case and its assertions. The document tests skip their two real Pandoc cases only when Pandoc is unavailable. The symlink test can skip when symlink creation is unavailable. Neither skip occurred here.

```text
test_document_attributes.DocumentAttributeTests.test_container_formats_route_to_exiftool_without_calling_pandoc
test_document_attributes.DocumentAttributeTests.test_html_title_and_standard_meta_attributes_are_extracted
test_document_attributes.DocumentAttributeTests.test_markdown_frontmatter_is_extracted_by_local_pandoc
test_document_attributes.DocumentAttributeTests.test_missing_dependency_is_explicit
test_document_attributes.DocumentAttributeTests.test_normalizes_scalar_and_list_values_and_omits_unsupported_values
test_document_attributes.DocumentAttributeTests.test_parse_failure_is_reported_without_native_output
test_document_attributes.DocumentAttributeTests.test_project_templates_are_identical_and_documented
test_inspect_file.InspectFileTests.test_blame_is_bounded_and_requires_complete_valid_range
test_inspect_file.InspectFileTests.test_content_type_failure_does_not_hide_filesystem_or_git
test_inspect_file.InspectFileTests.test_extension_fallback_is_labeled_when_file_command_is_missing
test_inspect_file.InspectFileTests.test_git_summary_status_and_last_commit
test_inspect_file.InspectFileTests.test_git_untracked_and_ignored_states
test_inspect_file.InspectFileTests.test_missing_path_and_directory_are_reported_without_throwing
test_inspect_file.InspectFileTests.test_regular_file_includes_stat_and_non_repo_result
test_inspect_file.InspectFileTests.test_symlink_attributes_are_explicit
test_plan_preflight.GraphTests.test_ancestor_of_only_one_member_cannot_witness_a_conflict
test_plan_preflight.GraphTests.test_block_inline_and_quoted_values_parse_the_same
test_plan_preflight.GraphTests.test_dependency_cycle_gets_a_diagnostic
test_plan_preflight.GraphTests.test_done_or_unknown_dependencies_do_not_connect_live_steps
test_plan_preflight.GraphTests.test_segment_overlap
test_plan_preflight.GraphTests.test_transitively_ordered_pairs_are_ignored
test_plan_preflight.PreflightCliTests.test_all_checks_only_active_folders_with_steps
test_plan_preflight.PreflightCliTests.test_bad_input_exits_two
test_plan_preflight.PreflightCliTests.test_clean_and_done_fixtures_pass
test_plan_preflight.PreflightCliTests.test_lane_fails_with_gate_of_independent_step
test_plan_preflight.PreflightCliTests.test_note_is_counted_but_visible_only_on_request
test_plan_preflight.PreflightCliTests.test_overlap_fails_with_gate_of_one_member
test_secret_guard.TestExceptions.test_allow_entry_needs_reason
test_secret_guard.TestExceptions.test_fingerprint_allow
test_secret_guard.TestExceptions.test_inline_allow_needs_reason
test_secret_guard.TestFiles.test_binary_file
test_secret_guard.TestFiles.test_forbidden_names
test_secret_guard.TestFiles.test_large_file
test_secret_guard.TestFiles.test_npmrc_with_token
test_secret_guard.TestFiles.test_unreadable_file
test_secret_guard.TestModes.test_bad_range_and_not_a_repo
test_secret_guard.TestModes.test_history
test_secret_guard.TestModes.test_new_ref
test_secret_guard.TestModes.test_range_added_and_removed
test_secret_guard.TestModes.test_range_forbidden_file_and_spaces
test_secret_guard.TestModes.test_staged
test_secret_guard.TestModes.test_tracked
test_secret_guard.TestRedaction.test_secret_never_printed
test_secret_guard.TestRules.test_each_rule
test_secret_guard.TestRules.test_generic_formats
test_secret_guard.TestRules.test_generic_needs_length_and_entropy
test_secret_guard.TestRules.test_placeholders
test_secret_guard.TestRules.test_private_key_kinds
test_tool_contract.ProcessLimitTests.test_output_limit_applies_during_capture
test_tool_contract.ToolContractTests.test_apply_rejects_a_changed_source
test_tool_contract.ToolContractTests.test_discovery_has_exact_names_and_closed_schemas
test_tool_contract.ToolContractTests.test_failed_native_write_does_not_publish
test_tool_contract.ToolContractTests.test_manifest_rejects_an_oversize_response_before_dispatch
test_tool_contract.ToolContractTests.test_manifest_rejects_duplicate_output_and_input_overlap_before_dispatch
test_tool_contract.ToolContractTests.test_rejects_extras_raw_options_types_and_out_of_range_values
test_tool_contract.ToolContractTests.test_rejects_path_options_escapes_and_symlink_targets
test_tool_contract.ToolContractTests.test_rejects_size_limits_and_destination_collisions
```

## Cost profile and reuse decision

One instrumented native full run passed all 57 tests. Instrumentation adds overhead. Its inclusive timers can overlap, so do not add them. Test discovery ran once and took 0.005 seconds. The tests launched the secret-guard CLI 109 times and spent 4.62 seconds waiting in those calls. They launched plan preflight 12 times and spent 0.34 seconds. These are separate protected control tests and command-line cases. Their timing is a competing cost, not authority to consolidate or weaken them. Across the suite 89 fixture Git subprocesses took 0.21 seconds. The stock native stdio smoke took 19.25 seconds outside the sandbox. This smoke exercises many separate operations and backend calls. It is not interchangeable with direct function tests, and the timing is not a count of duplicate calls.

In a separate instrumented inspect group, 13 inspection calls took 0.168 seconds inclusive. Fourteen `file` commands took 0.090 seconds and 40 Git inspection commands took 0.074 seconds. These calls cover different files, state changes, fallback, failure and blame. They are not identified as equivalent reads. Eleven path resolutions took 0.002 seconds. Twenty-two fixture Git commands took 0.055 seconds in total. Four tests each initialize a repository with five Git calls. A shared closed synthetic seed copied to a private repository per case could eliminate at most part of this 0.055 seconds, before copy and isolation costs. The other two Git calls create the ignored-state change. That makes seed reuse the largest identified eligible repeated setup, but its measured ceiling is small.

In the document group, five document calls took 0.034 seconds inclusive, including two real Pandoc launches at 0.034 seconds. The calls cover mocked normalization and failure, distinct Markdown and HTML inputs, and real parser integration. The two container-format subtests verify a separate route without Pandoc. These are not identical reads. The contract group performed 29 instrumented server and native path resolutions in about 0.002 seconds. Its denial cases intentionally prevent native dispatch. No eligible repeated native metadata read was observed in these three groups. Fake ExifTool calls in write-failure and changed-source cases protect different invariants. Fixture and process timers do not measure every allocation, file read, hash, parse or child-process detail within the stdio server. Do not treat them as a complete stdio backend profile.

Recommendation for step 02 is a measured no-change decision unless an isolated seed-copy trial shows a worthwhile net gain. The full-suite control subprocess cost is much larger but outside the nominated metadata reuse and assertion scope. Preserve every control case. The repeated inspect setup is the only identified candidate with a concrete timer and safe isolation approach. Do not cache inspection results across file or Git mutations. Do not combine source and derivative reads, preview and apply, denial cases, backend-unavailable cases, strict tool registration, byte readback, format-specific fields, or the actual stdio boundary. Keep the before and after snapshot checks around writes.

## Boundary comparison

| Invariant and input | Existing owner and observable effect | Layer and environment | Decision |
| --- | --- | --- | --- |
| Tool names and closed schemas | Contract discovery checks exact names and nested schemas. Smoke checks names and top-level schemas. | In-process FastMCP and actual stdio | Keep both. The real transport and registration are separate boundaries. |
| Invalid options and paths | Contract cases check rejection and no native dispatch. Smoke checks representative invalid option and path. | In-process and actual stdio | Keep both. Inputs and transport differ. |
| Document attributes | Unit tests check mocked errors and normalization plus real Markdown and HTML. Smoke reads its Markdown fixture. | Direct calls and actual stdio | Keep both. Inputs and semantic scope differ. |
| Inspection | Unit tests check synthetic filesystem, symlink, Git states, blame and fallbacks. Smoke checks PNG MIME. | Direct calls and actual stdio | Keep both. Format, assertions and transport differ. |
| Metadata editing | Contract tests isolate failed publication and changed source. Smoke exercises real preview, apply, derivative fields, original bytes and pixels. | Mocked backend and real native subprocess through stdio | Keep all. No identical assertion has been shown. |

The profiling script, native logs and timings, stock Docker logs, hosted job JSON and hosted logs remain in execution scratch. Reproduce with the commands in this record and the source tests. Do not use a cached output as evidence of a later candidate.
