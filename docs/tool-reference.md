---
gist: "Read when: choosing a metadata tool, checking its inputs and limits, or migrating an older call."
---

# Tool reference

Each row shows one MCP tool and its JSON arguments. Paths and values in the
examples are synthetic. Give the copy example a donor with a title and notice.
Give the date example a JPEG with an EXIF capture timestamp. Call `tools/list` to get the schema for your server.

## Shared inputs and results

- Call `list_roots` to discover the current local roots. Supply a permitted
  absolute path, or use a relative path under the home directory. Pass
  `input_root` and `output_root` to select narrower directories for one
  request, including all manifest records. For example, call `inspect_file`
  with `{"input_root":"/tmp/photos","path":"sample.jpg"}` if that folder
  exists and is permitted. A selected directory cannot expand access.
- An administrator can restrict each direction with `METADATA_INPUT_ROOT`
  and `METADATA_OUTPUT_ROOT`. Use existing absolute directories. Each path
  allows up to 1,024 UTF-8 bytes. The server rejects globs, option syntax,
  parent traversal and links outside the selected root. Create the
  destination parent in advance.
- Hidden entries are excluded by default. Use `include_hidden` to select
  ordinary hidden content. Protected files remain unavailable. Set
  `allow_hydration` only for a deliberate cloud download of exact files.
  The limit is 256 MiB of declared file sizes per request. Writes in AppData
  outside temporary folders require `allow_appdata_write`. Keep the same
  scope for preview and apply. The server binds the preview to the resolved
  source and destination.
- The Git probe runs only in the home directory or an explicitly configured
  input directory. Auto-discovered external paths return `outside_git_scope`.
- A scan takes a `directory` and optional `depth` from 0 to 2. At depth 0 it
  scans files directly in the directory. It returns results in path order.
  It visits up to 500 entries and processes up to 100 files and 256 MiB per
  scan. Check `limits` and `unprocessed` for incomplete coverage. Scans
  skip online-only files and report `hydration_required`. To read an
  online-only file, use an exact path and enable `allow_hydration`.
- General metadata selections take 1 to 8 distinct `fields`. The default is
  `copyright`, `creator`, `description`, and `title`. Other choices are
  `subject`, `date`, `capture_date`, `language`, `keywords`, `camera_model`,
  `width`, `height`, `duration`, `page_count`, `location`, and
  `device_identifier`. Field support depends on format. Ordinary reads
  report presence only for location and device identifiers.
- Document selections take 1 to 7 distinct `fields`. The default is all seven
  fields, `title`, `creator`, `date`, `language`, `description`, `copyright`,
  and `keywords`. The Pandoc readers are `markdown` for `.md` and
  `.markdown` and `html` for `.html`, `.htm`, and `.xhtml`.
- Call `capabilities` with no arguments to discover root aliases and limits.
  Define `METADATA_READ_ROOTS` as a JSON object such as
  `{"external":"/data/readonly"}`. Use existing absolute directories and
  a separate output directory. For a file under a named root, supply its
  alias as `root_id` even if the default root also contains the file.
  Pass it directly to `inspect_file` or `read_metadata`, or on each record
  in `read_date_manifest` and each reference or candidate in `search_landmarks`.
  Writes into these trees fail even under an overlapping output root.
  Unknown aliases return `unknown_root`. Missing paths have filesystem status
  `missing` on inspection. Access errors can return `permission_denied`.
- MCP-01 returns stat facts above 64 MiB. It skips Git and content probes with
  `reason=limit_exceeded`. Named inspections also skip probes.
  The usual metadata limit is 64 MiB. See [movie reads](#movie-reads) for the exception.
  Pandoc input has a 2 MiB limit. Requests
  have a 60-second deadline. Native commands have a five-second deadline,
  a 1 MiB output limit, and a shared concurrency limit of two. Structured
  responses have a 128 KiB limit. A field allows up to 16 observations
  and each encoded value allows up to 1,024 bytes.
- An observation can identify the backend, native group and field, original
  type, and value. Check errors by `code`, including `invalid_argument`,
  `unsupported_format`, `unsupported_field`, `unreadable`,
  `backend_unavailable`, `native_failure`, `limit_exceeded`,
  `readback_mismatch`, and `conflict`. A successful scan can contain
  per-file errors or incomplete field coverage.

## Inspect and read

| Tool | Use this when and example arguments | Defaults, result, and compatibility |
| --- | --- | --- |
| `list_roots` | Discover permitted local roots. `{}` | Reports current input and output locations. |
| `capabilities` | Discover aliases, limits and version. `{}` | Does not disclose configured paths. |
| `read_date_manifest` | MCP-14 reads selected dates. `{"records":[{"source_id":"asset","root_id":"default","path":"photo.jpg"}]}` | Supply 1–10 distinct IDs per call. JPEG, TIFF, PNG, WEBP, PDF and MP4 use fixed ExifTool fields. Preserve group names, values, offsets, fractions and model. Check each result. Keep filesystem modification separate. For ZIP members use a verified temporary copy and retain the occurrence ID. The server does not choose an event date. |
| `search_landmarks` | Compare selected camera positions and capture times. See [private landmark review](#private-landmark-review). | Use 1–10 references and 1–25 candidates. Returns ordered review evidence by source ID. |
| `inspect_file` | Get file type and Git context before choosing a metadata reader. `{"path":"original.png"}` | Takes an exact file or directory. Returns path, filesystem, content type, and Git sections. Missing files and unavailable probes can have separate section statuses. Blame is off by default. To request it, supply both `blame_start_line` and `blame_end_line` as positive inclusive bounds covering at most 100 lines. Invalid bounds return `invalid_argument`. |
| `read_metadata` | Check selected camera or container fields. `{"path":"sample.jpg","fields":["copyright","camera_model"]}` | Takes one file and the general field selection. Returns format, per-field status, and observations. Uses ExifTool for mapped native fields, Mutagen for supported audio, and Pandoc for Markdown. HTML reads use native fields. The [Office package reader](#preview-and-apply) reads OOXML core properties and ODF metadata directly from ZIP and XML. Unknown formats, including EPUB, return `unsupported_format`. |
| `read_document_attributes` | Read meaning-bearing fields from front matter or an HTML head. `{"path":"example.md","fields":["title","creator"]}` | Takes one file and the document selection. Infers the reader from the extension. Optional `source_format` must match it. Returns attributes, omitted attributes, field provenance, and reader. Container document extensions such as PDF and DOCX return `not_applicable` and direct the caller to `read_metadata`. Reader mismatches return `invalid_argument`. |
| `version` | Identify the server before reporting a result. `{}` | Returns the metadata application version. MCP initialization reports the installed SDK version. The tool rejects extra arguments. |

## Private metadata records

For a name-only inventory call `inventory_suffixes` with
`{"directory":"exports"}`. Inspect coverage, skips and the per-suffix
`files`, `logical_bytes` and `online_only` counts. Subdivide large roots
if the deadline, entry or suffix limit is reached. Suffixes are hints.

1. Inspect the exact original, then read its relevant fields. Use
   `capabilities.record_coverage` to check the scope.
2. Preview `preserve_metadata` with
   `{"source":"image.jpg","destination":"private/image.metadata.json"}`.
   Check the coverage, exclusions, source hash, record size and block count.
   The JSON can contain private location, device and preview bytes.
   Store it privately and link it to both files in your own provenance log.
3. Apply with the same arguments, `preview=false` and the preview token
   as `expected_preview`. The server reads the source again, checks the
   staged record, publishes without replacement, then checks the saved bytes.
4. Call `verify_metadata_record` with
   `{"source":"image.jpg","record":"private/image.metadata.json"}`.
   It regenerates the entire deterministic record, including the source
   SHA-256, ordered labels, offsets and base64 bytes. A missing, extra,
   changed or reordered block fails verification. Keep the original.

For an existing closed JPEG `.sqlite` ledger, supply its path as `record`.
The table must be `metadata(sha,seq,marker,payload)`. A fixed read-only
query checks the original SHA-256 and each zero-based APP or COM name
and BLOB payload in order. This layout omits the marker prefix and length.
Journal or WAL files prevent verification. No raw blocks appear in MCP results.

| Format | Bytes captured in JSON |
| --- | --- |
| JPEG | Every APP0–15 and COM segment, including repeats and markers between scans |
| Static PNG | Chunks except IDAT, with CRC checks |
| Simple classic TIFF | All bytes outside declared strips. No tiles, additional pages or SubIFDs |
| Single-image GIF | Header, palettes, descriptor, extensions and trailer |
| Static WebP | Chunks except VP8, VP8L and ALPH |
| MP3 | Leading ID3v2 and trailing ID3v1 |
| Unfragmented MOV and MP4 | Top-level boxes except mdat. Timed and in-band metadata are outside this scope |

Allow up to 4,096 blocks, 12 MiB of raw data and 18 MiB of encoded record.
MOV and MP4 input for these two tools can reach 4 GiB. Other inputs use the
ordinary 64 MiB limit. A verified record proves the stated coverage only.
Check visual content, audio, timestamps, external sidecars and cloud
properties separately. A record cannot reconstruct the original.

## Movie reads

For MCP-70, call `capabilities` with no arguments. Check `movie_metadata`
before you retry an earlier size failure. `field_source_bytes` is 8 GiB for
`read_metadata`. `record_source_bytes` is 4 GiB for `preserve_metadata` and
`verify_metadata_record`. Publication needs two source passes in one request.
Both paths accept local, unfragmented MOV and MP4 only. Leave `allow_hydration`
off. Other formats, editing, scans and `inspect_file` retain their limits.

Select up to eight advertised fields. For example, request `width`, `height`,
`duration`, `capture_date`, `date`, `camera_model`, `title` and `location`.
`capture_date` retains the available offset. `date` is the container creation
time. Keep both observations. Location and device identifiers report presence
only. `movie.rotation_degrees` is separate from the encoded dimensions.

The reader seeks past media to find the movie header in either order.
It checks up to 4,096 boxes in the container, track and sample table layouts.
It gives ExifTool at most 12 MiB of non-media boxes and an empty media box.
It reads the entire source in chunks of at most 1 MiB for SHA-256. Compare
`source_bytes` and `source_sha256` with the private record verification result.
Old version 1 records retain their byte layout.

Check each field for `missing`, `unsupported`, `conflicting` or `incomplete`.
Check `movie.issues` for unknown boxes, timed tracks and other coverage gaps.
`movie.timed_metadata` can be `detected`, `not_detected` or `unknown`.
`movie.in_band` is always `not_scanned`. No header check proves that streams
lack metadata. The parser does not check stream quality or sample integrity.
Keep the original on any gap, mismatch, timeout or failed verification.
The `reason` on a movie error distinguishes `field_source_limit`,
`record_source_limit`, `header_limit`, `box_limit`, `deadline`,
`truncated_box`, `fragmented_movie` and `source_changed`. Only a relevant
capability change can justify a retry of a limit failure.

## Date evidence diagnostics

MCP-37 separates read coverage from the usability of each observation in
`read_date_manifest`. Check the source ID and row status first.

- `error` has a per-file `code`. A native warning gives `incomplete` with
  `native_warning` in `reason_codes`. The server withholds the warning text.
  A read without a warning gives `ok`. Both kinds of read can return usable
  observations. A warning alone does not identify a faulty field.
- `unavailable_fields` lists selectors for which the reader returned no value.
  Each entry gives `not_observed` for an ordinary read or `incomplete_read`
  when a warning limits coverage. Some selectors apply only to other formats.
- Each observation keeps `role`, `source` and `raw`. An `accepted` status
  indicates a usable individual value. Check agreement and time zones before
  combining values. An `unavailable` status gives a `code` of `invalid_date`,
  `invalid_offset`, `invalid_fraction`, `invalid_model` or `multiple_values`
  for duplicate values of a tag in one native group. The row also lists
  these codes once in `reason_codes`.
- For accepted fractions, use the `digits` string and `precision` digit count.
  For example, numeric `961` and text `"004"` both give precision 3. Their
  values represent 961 and 4 milliseconds respectively. Keep leading zeros.

## Offline place hints for date manifests

For MCP-30, pass `include_place: true` to `read_date_manifest`. Only this opt-in
adds location selectors to the date query. Coordinates remain inside the
metadata server. No requests go to a geocoding service. The default is
`false` and omits `place`. Date evidence and source IDs stay separate.

Set `METADATA_GEONAMES_FILE` on the metadata server to an absolute path to a
trusted local, uncompressed [GeoNames cities extract](https://download.geonames.org/export/dump/readme.txt).
Use UTF-8 text with no header and 19 tab-separated columns. The resolver reads
columns 1 (ID), 2 (name), 5 and 6 (latitude and longitude), 7 (feature class
`P`), 9 (country) and 18 (time zone). The reference file must be in permitted
local storage. Its path comes only from the host. Limits are 64 MiB, 250,000
rows and 64 KiB per row. Configure the cache separately. The server never
downloads one. Credit GeoNames under CC BY 4.0 when reusing its labels.

The nearest populated place within 50 km gives `place.status=approximate`,
`geoname_id`, `label`, `country` and `timezone`. A hint does not establish
attendance. Two candidates within 1 km of the same distance give
`ambiguous`. Duplicate coordinates or EXIF and XMP positions more than 100 m
apart give `conflicting`. Other statuses are `missing`, `incomplete`, `unmatched`
and `unavailable` for an absent or unusable cache. A failed lookup does not
discard date evidence. The archive host can join this evidence to a private
calendar without transferring coordinates.

## Private landmark review

For MCP-34, call `search_landmarks` with exact local files. Use distinct opaque
source IDs across both lists. Each record accepts the same path and optional
`root_id` as `read_date_manifest`. Use an optional `camera_id` only for a known
camera. The tool never guesses identity from the model. Set
`stale_position: true` to disregard a known stale position.

```json
{
  "references": [{"source_id": "a", "path": "trip/reference.jpg", "camera_id": "one"}],
  "candidates": [{"source_id": "b", "path": "walk/photo.jpg", "camera_id": "one"}],
  "radius_m": 750,
  "window_seconds": 300
}
```

- `results` preserves candidate order. The nearest usable position gives
  `nearest_reference_id` and `distance_band`. Bands report the first inclusive
  upper bound in metres, from `le_25m` through 100, 250, 500, 750, 1000 and 5000,
  then `gt_5000m`. The inclusive radius defaults to 750 m and accepts 1–50000 m.
  `repeated_position` means an exact position occurs more than once among
  usable records in this call. It cannot identify a scene or prove freshness.
- Independently, `time_reference_id` identifies the closest capture time with
  the same camera ID. `time_delta_seconds` subtracts that time from the
  candidate time. EXIF and XMP capture evidence must agree. Compare instants
  with known offsets in UTC. Compare two floating readings on the camera
  clock only. Fractions support microsecond precision. The inclusive window
  defaults to 300 seconds and accepts 0–86400 seconds. Ties on either axis
  use the first reference in request order.
- Check `position_status` and `time_status` before filtering on `within_radius`
  or `within_window`. An unavailable comparison gives a null reference and
  false flag. Status codes include `ok`, `floating`, `missing`, `incomplete`,
  `conflicting`, `stale`, `no_reference`, `unknown_camera`, `incompatible_clock`
  and per-file error codes. `references` lists individual reference statuses.
  `coverage` counts inputs, usable positions and usable times with camera IDs
  for each list. `unknown_position` retains candidate IDs with no usable position,
  even if their time is close.
- The tool reads fixed tags locally. It returns no coordinates, file paths,
  camera IDs or absolute dates. It does no place lookup and moves no files.
  Review the candidates visually before making decisions.

## Scan, compare, and export

| Tool | Use this when and example arguments | Defaults, result, and compatibility |
| --- | --- | --- |
| `find_missing_metadata` | Find files without a non-empty copyright notice. `{"directory":"exports","depth":1}` | Uses the scan limits and checks copyright only. Returns ordered file results and `paths_by_status`. Use the `missing` bucket after checking coverage. A conflict between notices still counts as presence. Unsupported, unreadable, and incomplete cases have distinct statuses. Bare URLs alone do not count as notice text. A notice supplies metadata evidence only. |
| `audit_metadata` | Count which files have a notice and creator. `{"directory":"exports","fields":["copyright","creator"]}` | Uses the scan and general field defaults. Returns ordered results and counts by field and format for one page. Follow `next_cursor` as `cursor` with the same settings. Restart on `stale_cursor`. Unsupported fields and incomplete coverage retain distinct statuses. |
| `compare_metadata` | Compare the selected fields in an original and an export. `{"left":"sample.jpg","right":"exports/blank.jpg","fields":["copyright"]}` | Takes two exact paths and the general field selection. Returns canonical and native differences with provenance. Reports the ignored system timestamps, tool-generated fields, and container offsets. An unreadable input stops the comparison. |
| `export_metadata_csv` | Prepare a worksheet for reviewing notices. `{"directory":"exports","destination":"review.csv","fields":["copyright"]}` | Uses the scan and general field defaults and the preview flow below. Requires a new `.csv` destination. Returns its path, file count, and byte count. The UTF-8 CSV includes path, format, field, status, backend, native group, native field, original type, and value in that order. Spreadsheet formula triggers in text receive a leading apostrophe. The export refuses a scan that hits a scan limit, a stale preview, or a collision. Output is limited to 1 MiB. |
| `find_inconsistent_metadata` | Check whether multiple sources agree on an owner or capture date. `{"directory":"exports","fields":["creator","capture_date"]}` | Uses scan defaults. Select 1 to 4 distinct fields from `copyright`, `creator`, `date`, and `capture_date`. Defaults to all four. Returns file and format counts and preserves separate source observations. It compares dates with explicit offsets as UTC instants. Dates without enough offset information are `ambiguous`. |
| `audit_sensitive_metadata` | Check supported images for location or device identifiers. `{"directory":"exports","fields":["device_identifier"]}` | Uses scan defaults. Select either or both of `location` and `device_identifier`. Both are checked by default. Returns presence, counts, and coverage for mapped JPEG, TIFF, PNG, and WebP tags. `include_values` defaults to `false`. Other formats can return `unsupported`, and coverage applies only to the mapped tags. |
| `inventory_document_metadata` | Build a list of document titles and notices. `{"directory":"docs","depth":1,"fields":["title","copyright"]}` | Uses scan and document field defaults. Returns scalar and list attributes and each supported file's reader, plus field and format counts. Reports files beyond the Markdown and HTML reader scope as `unsupported`. |

## Preview and apply

Preview is the default for writes and CSV export. Review the result and submit
the same arguments with `preview: false` and `expected_preview` set to the
returned `preview_token` (64 lowercase hexadecimal characters). For a manifest, put each token on its own record.
The apply request checks the preview against current inputs. A stale preview
returns `conflict`. Generate a fresh preview after any input change.

A metadata write requires a source and a separate destination of the same
format. It stages the derivative, re-reads the result, and publishes only
after verification. A destination collision returns `conflict` by default.
With the explicit replacement option for `copy_metadata`, the server also
checks the approved destination digest. The source stays intact.

Patch operations use `{"op":"set","field":"title","value":"Sample title"}`.
Use 1 to 4 operations, one per field, from `copyright`, `creator`,
`description`, and `title`. Values are trimmed, non-empty strings without
control characters. The description limit is 1,024 UTF-8 bytes. The other
three fields allow up to 256 bytes.

The four patch fields have mappings for JPEG, HEIC, GIF, TIFF, PNG, WebP,
PDF, MOV, MP4, MP3, Ogg Vorbis, Ogg Opus and FLAC in supported layouts.
PDF writes are incremental. For MP3, title and artist edits update the
existing ID3v1 trailer as well as ID3v2. Overlong or non-Latin-1 values
fail on v1. Copyright and description use v2. Unselected trailer bytes stay
intact. The server refuses unsupported tag layouts.

Markdown can add or update simple scalar YAML front matter. HTML accepts
one explicit UTF-8 head with a single plain title and named meta tags.
Both support all four patch fields. Ambiguous properties can block an edit.
DOCX, XLSX, PPTX, ODT, ODS and ODP support title, creator and description.
Keep rights separately. The writer verifies package parts and can add a
missing OOXML core properties part. Signed, encrypted, macro-enabled or
ambiguous packages are outside the write scope.

Only read legacy DOC/DOT, XLS/XLT, PPT/PPS/POT, WPS/XLR, RTF, PS and EPS.
The server selects compound-file summary properties, simple RTF info or
PostScript header comments. A generic OLE signature cannot identify Works
or guarantee property coverage. Keep incomplete observations for review.
No document bodies are converted. A donor and target can use different
formats. The target and its new destination must use the same format.

After transfer call `compare_metadata` with the donor as `left`, the new
destination as `right` and the same `fields`. Check `validation` for each
field. Only `matches` means one unambiguous canonical value agreed.
`changed`, `unverified`, `ambiguous` and `presence_only` need separate checks.
See the [backend matrix](backend-notes.md#format-and-field-matrix).

For WebP, `copy_metadata` writes only the selected descriptive fields to XMP.
It cannot transfer capture dates, GPS coordinates, camera models, ICC profiles
or complete EXIF, IPTC or XMP blocks. A [private record](#private-metadata-records)
verifies bytes against its own source. If you need these data embedded in
the WebP, keep the original and hold the derivative for review until you
can verify them in the output.

| Tool | Use this when and example arguments | Defaults, result, and compatibility |
| --- | --- | --- |
| `write_metadata` | Apply a structured patch to a derivative. `{"source":"sample.jpg","destination":"title.jpg","operations":[{"op":"set","field":"title","value":"Sample title"}]}` | Uses the patch and preview rules above. Successful apply returns verified field observations. Duplicate operations return `invalid_argument`. A field without a write mapping returns `unsupported_field`. |
| `set_copyright` | Add a sample rights notice to a derivative. `{"source":"original.png","destination":"review.png","copyright":"Sample notice"}` | Uses the patch rules for `copyright`. Preview identifies the write target. Apply returns verified observations and can report conflicts with other mapped sources. Unsupported or ambiguous text layouts can fail before publication. |
| `set_author` | Set the creator on an audio derivative. `{"source":"tone.mp3","destination":"review.mp3","author":"Sample creator"}` | Uses the patch rules for `creator`. Apply returns verified creator observations. |
| `set_description` | Set a caption on a photo derivative. `{"source":"original.png","destination":"caption.png","description":"Sample caption"}` | Uses the patch rules for `description`. Apply returns verified description observations. |
| `copy_metadata` | Transfer a title and notice from one asset to another. `{"donor":"sample.jpg","source":"image.webp","destination":"review.webp","fields":["title","copyright"]}` | Requires 1 to 4 distinct patch fields. Returns the donor digest and the planned or verified patch. A missing, conflicting, or multi-valued donor field can return `conflict`. `overwrite` defaults to `reject`. To replace a derivative, use `replace_expected` with its `expected_destination_sha256` as a 64-character lowercase hexadecimal digest. |
| `set_gps` | Write coordinates to a JPEG derivative. `{"source":"sample.jpg","destination":"geo.jpg","latitude":1.25,"longitude":-2.5,"altitude":3.5}` | Uses signed degrees from -90 to 90 latitude and -180 to 180 longitude. Optional signed altitude is in metres from -500 to 10,000. Omit altitude to preserve existing altitude. Apply returns verified tags. JPEG is the supported format. |
| `strip_metadata` | Remove the declared location and serial tags from a sharing derivative. `{"source":"sample.jpg","destination":"share.jpg","profile":"photo_location_and_serials"}` | The stated profile is required and applies to JPEG only. Returns checked tags and verifies their removal. Other tags and embedded payloads can still carry identifying information. PDF and other formats return `unsupported_format`. |
| `normalize_metadata_dates` | Convert a JPEG EXIF capture timestamp to UTC. `{"source":"sample.jpg","destination":"utc.jpg","source_offset":"+02:00"}` | `target_timezone` defaults to `UTC`, the only supported value. Use the embedded offset or supply `source_offset` with minute precision from `-14:00` to `+14:00`. Apply preserves fractional seconds and reports original and normalized values. Missing offset information, `-00:00`, or offsets that disagree can stop the write. |
| `apply_metadata_manifest` | Preview a batch of patches before applying each approved change. `{"records":[{"source":"sample.jpg","destination":"title.jpg","operations":[{"op":"set","field":"title","value":"Sample title"}]}]}` | Takes 1 to 25 records and up to 256 MiB total input. Each record has a source, destination, and patch operations. Apply requires `expected_preview` on each record. Duplicate destinations return `conflict`. Returns results in input order and counts. Each write has its own verification and outcome. A partial result can be `incomplete`. |

## Migrate older calls

| Older call or argument | Current route |
| --- | --- |
| `help()` | Use MCP `tools/list` for live methods and schemas. |
| `exiftool_passthrough(arguments=...)` | Use `read_metadata` with canonical fields, a typed write tool, or a bounded scan. Report any missing workflow with the format, field, and expected result. |
| A glob or `recursive=true` | Use exact local paths, a directory scan with bounded `depth`, or an explicit `apply_metadata_manifest` for supported batch patches. |
| An all-tag read or `include_full_metadata=true` | Select bounded fields in `read_metadata` or `read_document_attributes`. For document reads, omit `source_format` to infer a supported reader. |
| An in-place edit, arbitrary `tags`, or `copy_metadata(source, dest, only)` | Preview a new derivative. Pass explicit `source` and `destination` and use structured `operations` for a general patch. A copy uses `donor` for the metadata origin, `source` for the asset to edit, and `fields` for the canonical selection. |
| `set_gps` with coordinate or altitude reference flags | Pass signed numbers. Negative coordinates mean south or west. Negative altitude means below sea level. |
| Unrestricted stripping | Use `strip_metadata` with the JPEG profile to remove the specified classes and verify their absence. |

## Archive inventories

Use `largest_files(directory, limit=20)` to rank logical sizes. It visits
up to one million entries within the request deadline. Check `skipped` before
you use the ranking. Logical and allocated sizes do not measure cloud quota.
The response omits names. For a private JSON file, supply `destination`.
Repeat with `preview=false` and the returned token as `expected_preview`.

For Windows Explorer, add `explorer=true` to both calls. The new JSON file
uses `ranked-folders-v1`. Each row has a rank, relative file path, containing
`folder` (a dot for the scan root), empty `arguments`, exact logical bytes,
display size and file and folder IDs. The response omits names. The
filesystem ID identifies a resident file. A placeholder has a weaker
`snapshot` ID from its folder, relative name, size and modification time.
The server never opens the placeholder. Equal sizes sort by relative path.

Give the private manifest, the same native scan root and the returned
`manifest_sha256` to the trusted Archive host. Use its `ranked_folders`
preview to verify folder targets before creating local shortcuts. Scan again
after a rename or replacement. The server does not open Explorer or shares.

Use `audit_metadata` with `page_size` from 1 through 100. Follow `next_cursor`
as `cursor` with all settings unchanged. A page gives per-file IDs, status
counts and a stop reason. Restart on `stale_cursor`. A snapshot uses file
identity, size and timestamps. Use smaller directories above 500 entries.
Unavailable cloud files have their own rows. Discovery does not hydrate them.

Use `inspect_container` to check signatures even without a useful extension.
It can check PDF structure with pdfinfo. OCR eligibility does not prove a
page needs OCR. It does not render PostScript. See `capabilities` for the
extension map and supported derivative writes. Existing preview and readback
rules apply to MOV, GIF and HEIC too.

## SQLite snapshots

Call `query_sqlite` without SQL for schema discovery. Use a closed local
database with no WAL, shared memory or journal sidecars. For example, run
this single SELECT on an index with a files table.

```sql
SELECT extension(path), count(*), sum(bytes)
FROM files GROUP BY 1 ORDER BY 2 DESC
```

The connection is read-only. It permits ordinary SELECT operations and
selected scalar and aggregate functions. Attachments, extensions, PRAGMA
and writes are denied. BLOBs return their sizes. Use a stable ORDER BY with
LIMIT and OFFSET for pages. The response has at most 100 rows and 128 KiB.
Keep private row values out of shared logs.

## Photo evidence

Use opaque source IDs for occurrences. Keep the same ordered list for all
pages. Supply up to 512 entries. Start at offset zero and follow
`next_offset` until it is null. Retry errors before relying on a group.
Read only verified local copies. Compare each returned SHA-256 and size with
the private inventory. Neither call changes a file or approves removal.

- `read_burst_manifest` takes `records` like `read_date_manifest` and returns
  up to ten per page. Use `limit` to request fewer. The result groups Google
  and Apple identifiers by opaque digest. Check all native fields, signals
  and reasons. Empty flag maps mean no evidence. False means an explicit
  negative. Supply an optional `selection` only from an actual record.
  Include the frame SHA-256 as `sha256`, its `origin` (user, library or
  sidecar) and any known `picked`, `favorite` and `sequence` values.
  Unknown pick codes need review. Join all pages in the Archive host.
- `compare_photo_metadata` takes `pairs` of `left` and `right` records.
  For example, use
  `{"pairs":[{"left":{"source_id":"a","path":"a.heic"},"right":{"source_id":"b","path":"b.jpg"}}]}`.
  The page limit is four. Use the same ordered IDs with
  `vips.compare_renderings`. Check both hashes before joining the results.
  The fixed catalog compares capture dates, offsets and fractions, common
  caption, rights, rating and keyword fields, generated tags and selected
  GPS fields. A speed or positioning error difference below 0.00001 in
  matching units is a rounding candidate. IPTC dates alone give no caption
  evidence. Only capture values leave the reader. Keep the original for
  exact private values. Match the actual format and check warnings.
  Equal selected tags cannot prove equal files or identify the original.

### Photo diagnostics

Check `diagnostics` on each manifest row and each side of a pair.
`source` is `stderr` for a process message or `embedded` for a Warning
field in the ExifTool result. A filename issue can appear in either place.
The server passes non-ASCII paths to ExifTool as UTF-8 argument lines.
It returns fixed codes and affected evidence, without the message or path.

| Code | Meaning | `affects` |
| --- | --- | --- |
| `process_read_summary` | ExifTool reported one file read on stderr. | Empty |
| `argument_filename` | Filename encoding or matching failed. | `identity`, `tag_coverage`, `selection` |
| `argument_option` | ExifTool rejected a tag or option. | `tag_coverage`, `selection` |
| `embedded_minor` | ExifTool marked a warning as minor. | `tag_coverage`, `selection` |
| `embedded_structure` | ExifTool reported damaged or truncated data. | `tag_coverage`, `selection` |
| `process_unknown`, `embedded_unknown` | The server cannot classify the warning. | `identity`, `tag_coverage`, `selection` |

Any nonempty `affects` list requires review. A successful read with such
a warning stays `incomplete` and keeps `native_warning` in `reasons`.
A failed command stays an error. A matching hash can join two results
even when warnings block selection. Never use a join or a warning flag
as approval to remove a file.
