# metadata_mcp

For private movie benchmarking only, start a separate local stdio instance
with `METADATA_MOVIE_TRIAL=1`. The experimental `transfer_movie` tool takes
an original `source`, its matching silent HEVC `staged` intermediate and a
new MP4 `destination`. Verify the two file digests against the encoder receipt
before applying with `preview=false` and the returned token as `expected_preview`.
The tool handles a single local media-data region with one AVC video track.
It rebuilds the video indexes and relocates chunks while retaining non-video
data and opaque metadata. It checks the resulting sample tables and selected
header payloads. Header equality excludes codec descriptions and rebuilt indexes.
It cannot prove the staged pictures belong to the source or that opaque fields
retain their meaning. Keep the source and follow up with independent field,
packet, timestamp, playback and image checks. No retirement is authorized.
Use `preserve_metadata` separately to retain the original headers.

In trial mode `survey_movie_tables` reports selected timing and track
structure. Transfer v2 handles QuickTime signed offsets in a version-zero
composition table only with a composition shift box and an exact permutation
of the decode timeline. Other ambiguous layouts fail. The transfer translates
length-prefixed handler names to MP4 strings, reattaches recognized complete
type 5 supplemental data by presentation order, and independently checks
descriptive, language, display, private and track blocks. Changes to structural
fields such as brands and compression labels are expected. Supplemental data
still needs independent decoded-timeline and packet checks by the FFmpeg peer.
The `language` and `subject` selectors in this mode retain incomplete-layout
warnings. Opaque byte retention cannot establish application behavior.

Version 3 receipts include separate source and readback fingerprints for
sample-entry vendor bytes, handler names and non-video sample descriptions.
The trial reader checks the ordered media handlers against the container
before interpreting repeated track tags. A data reference cannot override
the audio or video handler. Unknown boxes, ambiguous track assignments and
native-reader warnings continue to mark coverage incomplete.

metadata_mcp is a Model Context Protocol server for local file inspection,
selected embedded metadata, and document front matter. Prefer it when you need
file and Git context, a metadata inventory, or a verified edit on a supported
format. Use `inspect_file` first for an exact path. Then use `read_metadata`
for selected embedded fields or `read_document_attributes` for Markdown and
HTML semantics.

Use `inventory_suffixes` to scope a collection. Check `capabilities` for
the transferable fields and input-only formats. Use `copy_metadata` from
a donor into a **new** same-format copy of the target. Compare the result
with `compare_metadata`. For supported media, keep a separate
[private metadata record](docs/tool-reference.md#private-metadata-records)
to verify exact source blocks beyond the mapped fields.

For photos, use `read_burst_manifest` and `compare_photo_metadata` for
[read-only evidence](docs/tool-reference.md#photo-evidence).

For an archive review, use `largest_files` to rank sizes without opening
file contents. Add `explorer=true` and a private JSON destination for
[ranked folders](docs/tool-reference.md#archive-inventories) that the Archive
host can verify for Windows shortcuts. For a directory audit, follow `audit_metadata` pages until
`next_cursor` is null. Check coverage and skipped entries. To query a closed
SQLite index, first call `query_sqlite` with only the path. Check the schema,
then pass a single read-only SELECT. See [SQLite snapshots](docs/tool-reference.md#sqlite-snapshots)
for the allowed operations and limits.

The server routes work to ExifTool, Mutagen, Pandoc, or a local probe. Typed
fields and fixed operations let you repeat a request across supported formats
without trying native tag names or flags. Reads report where values came from.
Writes preview the change, then verify the result before publishing a derivative.

See the [tool reference](docs/tool-reference.md) for all methods, limits,
format coverage, and migration from older calls.

## Build a local trip archive

Start with local copies of OneDrive files, a DOCX export from Google Docs
and a Google Takeout ZIP of Google Photos. The servers work on local files.
They do not sign in to cloud accounts or sync them.

Register the servers you need as separate stdio entries in one MCP host.
Use each project's setup instructions. The host calls the tools in sequence
and passes file paths between them. Keep originals, extracted files and
derivatives in separate directories. Check each server's permitted roots with
`list_roots` where available. For example, the ZIP output directory must be
within the photo server's input roots for it to read extracted photos.

| Server | Role in the archive |
| --- | --- |
| [archive_mcp](https://github.com/dullroar/archive_mcp) | Review a ZIP extraction plan, then extract and verify the selected files. |
| `metadata_mcp` (this server) | Inspect files and compare selected metadata before and after conversion. |
| [pandoc_mcp](https://github.com/dullroar/pandoc_mcp) | Convert a travel journal from DOCX to Markdown. |
| [vips_mcp](https://github.com/dullroar/vips_mcp) | Make photo thumbnails and check their dimensions and orientation. |
| [ffmpeg_mcp](https://github.com/dullroar/ffmpeg_mcp) | Probe video and audio files and make viewing or listening copies. |
| [gpx_mcp](https://github.com/dullroar/gpx_mcp) | Validate GPX tracks and summarize distances and times. |
| [mbox_mcp](https://github.com/dullroar/mbox_mcp) | Inspect a limited set of messages from a Takeout mailbox and export selected mail locally. |

For a Google Photos export, keep any JSON sidecars with the originals.
Call `inspect_file` on a photo, then use `read_metadata` to check its copyright
notice. After `vips` makes a smaller copy, repeat both checks on that copy.
Report any missing or unsupported field before you share the result.

## Try these requests

Pass each JSON object as the named tool's arguments. Use synthetic files.
Call `list_roots` to discover permitted paths. Supply an absolute path or
pass a relative path under `input_root` or `output_root` for this call.

- `find_missing_metadata` finds files under `exports` with no non-empty
  copyright notice in the checked sources. Depth 1 includes one level of
  subdirectories. Read `paths_by_status.missing` for the list. Review
  `conflicting`, `unsupported`, `unreadable`, and `incomplete` separately.

  ```json
  {"directory":"exports","depth":1}
  ```

- `read_document_attributes` reads selected fields from Markdown front matter.

  ```json
  {"path":"example.md","fields":["title","creator","copyright"]}
  ```

- `set_copyright` previews a notice on a PNG derivative. To apply, send the
  same arguments with `preview` set to `false` and `expected_preview` set to
  the returned `preview_token`.

  ```json
  {"source":"original.png","destination":"review.png","copyright":"Sample notice"}
  ```

## Install and run

Use Python 3.11 or later. The requirements select MCP SDK 2.x from 2.3.0
onward. SDK 2.4.1 requires at least Python 3.11. The Docker build uses the
same requirements file.

Install ExifTool and Pandoc on `PATH` for their respective formats. Install
Git for repository context and a libmagic-backed `file` command for content
detection. Set up the Python environment from the checkout root.

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

On Windows, install the native tools with winget. Restart the MCP client so it
sees the updated `PATH`. Cygwin is not required.

```powershell
winget install OliverBetz.ExifTool
winget install JohnMacFarlane.Pandoc
```

Git for Windows supplies the libmagic-backed `file` command in its
`usr\bin` folder. If `file` is not on `PATH`, `inspect_file` labels its content
type as an extension fallback.

Configure your MCP client to launch the server over stdio. Replace
`/path/to/...` with local paths to your checkout and data directories.
Omit `env` for automatic local storage discovery and home-relative paths.
The following configuration restricts input and output to existing directories.

```json
{
  "mcpServers": {
    "metadata": {
      "command": "/path/to/metadata_mcp/.venv/bin/python",
      "args": ["/path/to/metadata_mcp/server.py"],
      "env": {
        "METADATA_INPUT_ROOT": "/path/to/inputs",
        "METADATA_OUTPUT_ROOT": "/path/to/outputs"
      }
    }
  }
}
```

Run the stdio smoke test from the checkout root. It starts `server.py` with
the same Python interpreter, creates its own fixtures, and sets both roots to
a temporary directory.

```bash
python3 tests/smoke_stdio.py
```

Run the full Docker test from the checkout root with Bash and a running Docker
engine. The build needs access to the Ubuntu and Python package repositories.
The test container runs as a normal user with a read-only root and no network.
It runs unit tests, the stdio smoke test, and context checks.

```bash
bash scripts/test_docker.sh
```

## Rule for consuming projects

Copy this into the consuming project's `AGENTS.md`.

```markdown
When you need to inspect file metadata, find missing fields, read document front matter, or apply a supported metadata edit, prefer `metadata_mcp` first. It selects the appropriate backend, reports provenance, and verifies supported edits using a constrained vocabulary. Report missing workflows with the file format, field, and expected result.
```

For a longer starting point, adapt either template and remove the prefix
`sample-`. [sample-AGENTS.md](sample-AGENTS.md) · [sample-CLAUDE.md](sample-CLAUDE.md)

When reporting a missing use case, include the server version, file format,
field, tool and arguments, actual status, and expected result. Use a small
synthetic fixture that reproduces the result.

## License

[MIT](LICENSE)

## Acknowledgement

Some ideas here were taken from [Ponytail](https://github.com/DietrichGebert/ponytail) with great gratitude.

## Local storage

Use `list_roots()` to discover the permitted input and output directories.
Relative paths start at the user profile unless the host sets narrower roots.
Pass absolute local paths or set `input_root` and `output_root` for one call.
A selected directory must exist. It restricts absolute paths on that call too.
Use paths native to the server. Use forward slashes under WSL.

The defaults include local temporary directories, AppData and mounted removable
or USB storage. The server checks mounts again on the next call. It does not mount
devices. A directory under /media or a non-system drive letter alone grants no access.
Network shares, mapped drives, redirecting Windows reparse points, system files
and known credential locations are denied. Keep the workspace free of concurrent
writers. These checks do not isolate the process from other local programs.

- Set `include_hidden=true` for hidden items. Protected paths stay blocked.
- Set `allow_appdata_write=true` for AppData destinations outside temporary folders.
- Set `allow_hydration=true` only for exact online-only files. The limit is 256 MiB
  of declared file sizes per request. Scans do not hydrate placeholder files.
- To enable Windows paths in WSL, the host sets `MCP_WSL_WINDOWS_PYTHON` to an
  absolute WSL path to a trusted native Windows Python 3 executable. The server
  queries local drive types and Windows attributes through that interpreter.
  If the probe fails, Windows paths remain unavailable.

The versioned policy ships as `mcp_fs_policy.py` and `mcp_windows.py` with a shared
conformance suite. Keep these files identical across the six repositories.
