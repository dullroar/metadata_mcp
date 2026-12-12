---
gist: "Read when: reviewing assertion ownership and preserved metadata test boundaries."
---

# Assertion ownership

No assertion was retired. Each row maps existing candidate overlap to its retained owners. All unittest owners run in native discovery and the Docker gate. Smoke owners run in the Docker gate and the separate native stdio smoke. The hosted `docker` job runs that same Docker gate. `check` and `controls` remain independent jobs and retain their own checks. Baseline lists the full IDs and check inventory.

| Old test ID and assertion | Invariant or requirement | Fixture and boundary | Retained owner | Verification |
| --- | --- | --- | --- | --- |
| `test_tool_contract.ToolContractTests.test_discovery_has_exact_names_and_closed_schemas`, exact catalog and nested closed schemas | R2, exact registration and schema | Direct FastMCP catalog | Same test and stdio smoke catalog check | 57-test baseline and real stdio passed. Distinct transport remains. |
| `test_tool_contract.ToolContractTests.test_rejects_extras_raw_options_types_and_out_of_range_values` and `test_rejects_path_options_escapes_and_symlink_targets`, rejection and no backend dispatch | R2, denial and boundary | Synthetic inputs, direct FastMCP | Same tests and representative stdio rejections | Full suite and real stdio passed. Cases and transport differ. |
| `test_document_attributes.DocumentAttributeTests.test_normalizes_scalar_and_list_values_and_omits_unsupported_values`, exact attributes and omitted fields | R2, semantic normalization | Synthetic Markdown, mocked Pandoc response, direct call | Same test | Baseline passed. Scratch changed-title probe failed on the expected attributes assertion. |
| `test_document_attributes.DocumentAttributeTests.test_markdown_frontmatter_is_extracted_by_local_pandoc` and `test_html_title_and_standard_meta_attributes_are_extracted`, format-specific attributes | R2, real parser and formats | Independent synthetic Markdown and HTML, real Pandoc | Same tests and separate stdio Markdown read | Native and Docker baseline passed without skips. Inputs and boundaries differ. |
| `test_inspect_file.InspectFileTests.test_git_summary_status_and_last_commit`, clean and modified states and commit | R2, inspection across mutation | Synthetic Git repository, direct inspection | Same test | Baseline passed. Scratch changed-state probe failed on the expected clean assertion. |
| `test_inspect_file.InspectFileTests.test_blame_is_bounded_and_requires_complete_valid_range` and other inspection cases | R2, strict inspection, fallback and failures | Isolated filesystem and Git states | Same tests and separate PNG MIME assertion in stdio smoke | Full suite and real stdio passed. States and boundaries differ. |
| `test_tool_contract.ToolContractTests.test_failed_native_write_does_not_publish` and `test_apply_rejects_a_changed_source` | R2, failure isolation and changed-input denial | Mock backend and isolated source and destination | Same tests and real preview, apply and readback smoke | Full suite and real stdio passed. Each protects a different failure or real backend effect. |

For all other assertions, the old and retained owner are the same exact test ID in [baseline.md](baseline.md). No coverage mapping relies on an untested cache or substituted assertion. The two targeted negative probes establish assertion sensitivity only for the stated examples.
