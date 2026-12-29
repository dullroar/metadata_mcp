# File Operations MCP Contract — Template

> Template only: this file is intentionally sample-prefixed so it does not govern the `metadata_mcp` repository. Copy it to a file-heavy project and remove `sample-` when naming the project instruction file.

## Required tool selection

When this metadata MCP server is registered (the README example registers it as `metadata`; use the name that your client shows) and a task involves inspecting, reading metadata from, or changing files, use its tools before writing ad-hoc parsers, shell pipelines, or one-off metadata-writing code.

1. Use `list_roots` to find current local directories. Pass an absolute path or set `input_root` and `output_root` for one call. Call `inspect_file` for one exact path when filesystem, content type, Git state, or bounded blame is relevant.
2. Call `read_document_attributes` for selected semantic fields in supported text documents. Call `read_metadata` for selected embedded fields in supported formats.
3. Use a bounded directory scan or an explicit manifest for a supported batch. Do not send globs to the metadata tools.
4. Preview changes with a typed writer. Use explicit source and destination paths and verify the derivative before publishing.
5. See the server's tool reference for format limits. If no typed workflow fits, report the format, field, and expected result.

## Why this is the default

- It avoids burning context tokens on reimplementing format detection, document parsing, Git queries, and metadata conventions.
- It produces reproducible local results through maintained backends (`file`, Git, ExifTool, mutagen, and Pandoc) instead of model-dependent extraction.
- It gives every collaborating model the same small, shareable tool DSL and response shapes, so findings can be checked and handed off without translating private parsing logic.
- Its outputs are bounded. Select the fields and blame range that the task needs.

## Fallback and reporting rule

Respect access denials. Never bypass them with another tool. Use another method only when this MCP server is unavailable or its documented capability is insufficient for the specific format or operation. State that limitation and the fallback used in the task handoff; do not silently replace an available MCP capability with bespoke extraction.
