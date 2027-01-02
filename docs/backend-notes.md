---
gist: "Read when: choosing metadata field mappings, rights audit coverage, or safe backend operations for sharpen-mcp."
---

# Backend evidence for the bounded metadata catalog

The ExifTool and Pandoc experiments below document the original backend
limits. The current [transfer rules](tool-reference.md#private-metadata-records)
also use the standard library ZIP and XML readers for OOXML and ODF,
bounded legacy header readers, explicit ID3v1 trailers and byte-level media
records. These paths are exercised by `tests/test_transfer.py`. The Office
package writer verifies all part digests. It does not require Archive::Zip.

The release gates are the rights audit and the format and field matrix below.
Enable a format and field pair only when the target image can read the defined
sources and can verify any write. Return the coverage with audit results.

## Versions and upstream references

The Ubuntu 24.04 image built from this checkout reported ExifTool **12.76**,
Pandoc **3.1.3**, and Mutagen **1.48.1**. These are measured versions. The
Dockerfile and requirements do not lock all engine versions. Repeat the probes
when a build changes an engine or an optional decoder.

- ExifTool application manual, **Reading**, **Writing**, **-G**, **-j**, **-n**,
  **-struct**, and **-listwf**. The probe used the installed
  `MANPAGER=cat man exiftool`.
  [Application manual](https://exiftool.org/exiftool_pod.html)
- The installed ExifTool **Supported File Types** matrix and tag tables
  identify read, write, and create support separately. The probes used
  `exiftool -listwf` and the matching 12.76 documentation from the Ubuntu
  package. A writable file extension alone does not establish support for a tag.
  [Format support](https://exiftool.org/#supported) ·
  [ExifTool 12.76 documentation source](https://github.com/exiftool/exiftool/tree/12.76/html) ·
  [EXIF IFD0, ExifIFD and GPS](https://exiftool.org/TagNames/EXIF.html) ·
  [IPTC ApplicationRecord](https://exiftool.org/TagNames/IPTC.html) ·
  [XMP Common Namespaces and Language Alternatives](https://exiftool.org/TagNames/XMP.html) ·
  [PNG TextualData](https://exiftool.org/TagNames/PNG.html) ·
  [QuickTime Keys](https://exiftool.org/TagNames/QuickTime.html#Keys) ·
  [PDF Info and incremental updates](https://exiftool.org/TagNames/PDF.html) ·
  [OOXML](https://exiftool.org/TagNames/OOXML.html)
- Pandoc **Specifying formats**, **--from**, and **YAML metadata block**.
  Use only the AST `meta` object. The installed reader list and fixture results
  control which readers enter the catalog.
  [Pandoc manual](https://pandoc.org/MANUAL.html#extension-yaml_metadata_block)
- Mutagen **FileType**, **ID3 frames and save**, **APEv2**, and the
  **Ogg Vorbis**, **Ogg Opus**, and **FLAC** comment APIs.
  [Mutagen format APIs](https://mutagen.readthedocs.io/en/latest/api/index.html) ·
  [ID3 API](https://mutagen.readthedocs.io/en/latest/api/id3.html)

## Format and field matrix

The read column lists the initial field set. All rows use content detection and
parser validation before field status is assigned. The write column selects
one destination mapping per field. Read other sources for verification and
conflict reporting. A format or field outside this table starts unsupported.

| Verified format | Read fields and native sources | Scoped write defaults |
| --- | --- | --- |
| JPEG, TIFF | Copyright from `IFD0:Copyright`, `IPTC:CopyrightNotice`, and `XMP-dc:Rights` including language alternatives. Creator from `IFD0:Artist`, `IPTC:By-line`, and `XMP-dc:Creator`. Description from `IFD0:ImageDescription`, `IPTC:Caption-Abstract`, and `XMP-dc:Description`. Title from `XMP-dc:Title`. Capture date and offset from `ExifIFD:DateTimeOriginal` and `ExifIFD:OffsetTimeOriginal`. Camera model from `IFD0:Model`. Width and height from native image dimensions. Location and device identifiers use explicit fields below. | XMP Dublin Core for copyright, creator, description, and title. Use `-x-default` on language alternatives. GPS and date normalization on JPEG only for the initial scope. |
| PNG | Same proven descriptive EXIF/IPTC/XMP aliases as JPEG, plus `PNG:Copyright`, `PNG:Author`, `PNG:Description`, and `PNG:Title`. Include native dimensions, capture date, camera model, and selected location/device fields. | Same scoped XMP writes. ExifTool warns when it creates IPTC in PNG. Read such existing records. Leave IPTC creation disabled. |
| WebP | Same proven EXIF/XMP aliases as JPEG. Use the WebP container's dimensions, including `Extended WEBP` after embedding metadata. Include capture date, model, and selected location/device fields. | Same scoped XMP writes. The combined write produced no IPTC read-back. |
| PDF | `PDF:Author` and `XMP-dc:Creator` for creator. `PDF:Title` and `XMP-dc:Title` for title. `XMP-dc:Description` for description and `PDF:Subject` as a separate subject. `XMP-dc:Rights` for copyright. `PDF:PageCount` for document properties. | `XMP-dc:Rights-x-default` and `XMP-dc:Description-x-default`, `PDF:Author`, and `PDF:Title` as incremental edits. Keep other sources and report conflicts. ExifTool rejected `PDF:Copyright`. Disable the privacy removal profile for PDF. |
| MP4 | Read `Keys:Copyright`, `Keys:Author`, `Keys:Description`, and `Keys:Title`. Read `Copyright`, `Artist`, `Description`, and `Title` in each of `ItemList` and `UserData`, plus the XMP Dublin Core aliases listed for JPEG. Read `QuickTime:Duration` and video track dimensions. Treat zero `QuickTime:CreateDate` as a sentinel. | Use the tested `Keys` targets for the four descriptive fields. Mark coverage incomplete for track or metadata layouts outside the verified mappings. |
| MP3 | Mutagen ID3 `TCOP` copyright, `TPE1` creator, `TIT2` title, `TIT3` description, `TDRC` recording date. `COMM` is a separate comment. Check APEv2 `Copyright` independently. `File.info` supplies duration. | Mutagen ID3 for the four descriptive fields. Preserve the existing supported ID3 version or use v2.4 for new tags. Block a write if conversion, an unknown frame, an extra tag family, or a version-specific encoding would change unrelated tags. |
| Ogg Vorbis, Ogg Opus, FLAC | Mutagen Vorbis comments `copyright`, `artist`, `title`, `description`, and `date`. Values are lists. Retain multiplicity and source order. `File.info` supplies duration. | Replace only the chosen comment key with a single value. Treat a key with multiple existing observations as an explicit expected state. For FLAC, check for extra ID3 metadata before claiming rights coverage. |
| Markdown (`.md`) | Pandoc `markdown` with YAML. `title`, `author`, `date`, `lang`, `description`, `copyright`, `rights`, and `keywords`. Test the same fixture with `commonmark_x` and `gfm`. Disabling the YAML extension returns empty metadata. | A local byte-preserving edit can replace a unique top-level scalar in a simple leading UTF-8 front matter block. Verify through Pandoc. Defer complex or absent front matter until a checked editor supports it. Reject duplicate keys and unsupported structure. |
| HTML (`.html`) | Pandoc `html` for the same semantic fields. ExifTool reads grouped `HTML:Copyright`, `HTML:Rights`, `HTML:Author`, `HTML:Description`, and `HTML:Title` independently. Pandoc can flatten repeated head fields. Preserve separate native observations and reject incomplete coverage if duplicate sources cannot be parsed. | A local byte-preserving edit can replace a unique matching scalar in a valid UTF-8 head, with context-aware escaping. Verify through Pandoc and ExifTool. Defer arbitrary markup and ambiguous heads. |
| DOCX | The original ExifTool probe failed in Docker without Archive::Zip. ExifTool with that module on the host returned `XMP-dc:Title`, `Creator`, `Subject`, `Description`, `Rights`, and `XML:SampleProperty`. Pandoc `docx` returned title, author, and date only. The current server reads `docProps/core.xml` directly. | ExifTool 12.76 rejects DOCX writes. The [package writer](tool-reference.md#preview-and-apply) supports title, creator and description. |
| Other formats and readers | Unsupported by the initial matrix. `pandoc --list-input-formats` lists candidates, including `rst`, `org`, `latex`, `ipynb`, `docbook`, `jats`, `opml`, `odt`, and `epub`. Reader presence does not establish rights coverage. Keep other OOXML, ODF, EPUB, legacy Office, and PDF on the container route. | Unsupported until the field and format have a positive round trip and a preservation test. |

The text probe verifies a unique copyright replacement in each fixture.
Use the tested mappings first. Test saved syntax, untouched bytes, and
read-back before enabling more fields. Grouped ExifTool output distinguishes
duplicate HTML copyright tags. Pandoc can merge them into a list. Count
each HTML head statement once and retain useful provenance from both readers.
Pandoc keeps only the last value of a duplicate YAML key. Report incomplete
coverage when the YAML structure can hide an earlier rights statement.

For image writes, use `XMP-dc:Rights-x-default`, `XMP-dc:Creator`,
`XMP-dc:Description-x-default`, and `XMP-dc:Title-x-default` in that
field order. The creator target is a one-item list after a scalar patch.
Block a replacement if it would discard an unexpected list value.

## Rights and verification contract

- A field observation contains `field`, `backend`, `native_group`,
  `native_field`, `original_type`, `status`, and a bounded normalized value
  when requested. Keep the original format type when the native tag table or API
  establishes it. ExifTool's JSON can coerce number-like strings and singleton
  lists. Record the JSON type separately where the underlying type is unknown.
  For Pandoc retain the AST type, for example `MetaInlines` or `MetaList`.
  Parse ExifTool family 1 as the source group. Keep family 4 as an observation
  discriminator and exclude `Composite` from authoritative sources.
- Treat `copyright` and textual `rights` aliases as notices. Trim Unicode
  whitespace and compare case-sensitively after NFC normalization. Keep distinct
  text values, per-source status, and XMP language labels. Use `conflicting`
  for inconsistent non-empty notices. A conflict still counts as present.
  Blank text and an absent tag both yield `missing` if every required source
  was checked and no non-empty notice was found. A restriction flag, URL,
  numeric value, or nested structure does not establish a text notice.
  A notice does not establish ownership, permission, or license validity.
- Use `unsupported` for an unknown format or field and `unreadable` for a
  supported input that fails detection or parsing. Use `backend_unavailable`
  for an unavailable required decoder and report incomplete coverage. Preserve
  a positive observation when a different source cannot be checked. Classify
  such results as incomplete and exclude them from definitive missing counts.
  A `.jpg` with a TXT signature is a mismatch, even if ExifTool exits zero.
- Use a fixed grouped query for ExifTool and direct class calls for Mutagen.
  Retain decoding warnings and verify every requested native field after edits.
  A successful exit or an update count can accompany a rejected tag.
- Writes take source, explicit destination, preview by default, expected source
  digest and expected observations, plus expected destination digest for a
  permitted replacement. Preview reports the target mappings and conflicts.
  Stage on the destination filesystem. Validate read-back and unchanged tags,
  then publish atomically with a no-replace primitive by default. Recheck paths
  and preconditions at publication. Preserve the source and remove failed
  stages. Scope all writes to the mapped group, including language, and keep
  originals. Reject any native behavior that changes a field outside the patch.
- Validate scopes, paths, file type, field enums, sizes, and values before
  dispatch. Resolve against configured local roots. Reject symlink escapes,
  URI and native option syntax, duplicate targets, and arbitrary arguments.
  Use fixed argument arrays and direct APIs. Limit output before parsing.
  Do not return document bodies, raw tag objects, or sensitive values by default.

## Catalog defaults

These are proposed implementation limits for the measured backend features.
They are server policy limits. The native engines can have different limits.

- All files are local regular files, except directory inputs to inspection and
  scans. Paths can be absolute or relative, up to 1,024 UTF-8 bytes. Use fixed
  extension and signature rules. Supply no globs. Scan at most two levels
  below the root (default zero), at most 500 entries visited, and at most 100
  files processed. Sort by path. Report limit hits and
  unprocessed files. Use at most two concurrent backend calls, a five-second
  per-call deadline, a 60-second request deadline, and a 1 MiB native output cap.
  Limit source size to 64 MiB per file and 256 MiB per request, except for
  [single movie reads and records](tool-reference.md#movie-reads). Limit Pandoc
  input to 2 MiB. Limit CSV output to 1 MiB and structured responses to 128 KiB.
- Field enums are `copyright`, `creator`, `description`, `title`, `subject`,
  `date`, `capture_date`, `language`, `keywords`, `camera_model`,
  `width`, `height`, `duration`, `page_count`, `location`, and
  `device_identifier`. Choose one to eight distinct fields where selection is
  allowed. Default to copyright, creator, description, and title. Limit a
  returned field to 16 source observations and a value to 1,024 UTF-8 bytes.
  Report limit hits. Location and device identifier observations return
  presence only, unless the sensitive audit explicitly requests values.
- Write patches allow `set` on `copyright`, `creator`, `description`, and
  `title` with one trimmed non-empty UTF-8 string per field. Cap copyright,
  creator, and title at 256 bytes and description at 1,024 bytes. Reject
  NUL and other control characters. Use a verified preview for the apply call.
  A client cannot inject a group name, raw tag, parser option, or native flag.
- All tools use stable error codes such as `invalid_argument`,
  `unsupported_format`, `unsupported_field`, `backend_unavailable`,
  `native_failure`, `limit_exceeded`, `readback_mismatch`, and `conflict`.
  Batch results include ordered per-file outcomes and aggregate counts.
  Examples below use root-relative fixture names and show workflow inputs.

| Tool | Finite inputs and defaults | Result and backend feature | Example |
| --- | --- | --- | --- |
| `inspect_file` | One path. Optional inclusive start and end, both positive, span at most 100 lines. No blame by default. | Compact independent stat, libmagic, and Git sections. Use bounded literal-path Git blame. | Inspect `photo.jpg` before selecting fields. |
| `read_metadata` | One path and common field selection. | Per-field statuses and observations from grouped ExifTool or native Mutagen tags. | Read `copyright, camera_model` from `photo.jpg`. |
| `read_document_attributes` | One path, optional `markdown` or `html` reader matching the format, and one to seven of title, creator, date, language, description, copyright, keywords. Default to these seven. | Scalar/list summaries from Pandoc `meta` only. Use the native container route for PDF and OOXML. | Read copyright and creator from `doc.md`. |
| `find_missing_metadata` | Directory and common scan depth. Select copyright only. | Ordered statuses and affected paths based on all mapped rights sources. | Scan `exports`, depth 1, for files like `blank.jpg`. |
| `audit_metadata` | Directory, common fields and scan depth. | Per-format and per-field coverage counts, including incomplete and conflicts, with ordered status rows. | Audit copyright and creator in `exports`. |
| `compare_metadata` | Two paths and common field selection. | Canonical and native differences with source provenance. Exclude system timestamps, tool-generated fields, and container offsets. | Compare `photo.jpg` with `blank.jpg` for copyright. |
| `export_metadata_csv` | Directory, common fields and depth, explicit new CSV destination, and common preview/expected state. | Stable columns `path,format,field,status,backend,native_group,native_field,original_type,value` in UTF-8. Quote text and prefix spreadsheet formula triggers with an apostrophe before CSV encoding. Publish atomically. | Export a copyright audit of `exports` to `review.csv`. |
| `set_copyright` | Common write inputs and one copyright string. | Planned or verified patch, with before and after observations and remaining source conflicts. | Preview `photo.jpg` to `review.jpg`, copyright `Sample notice`. |
| `set_author` | Common write inputs and one creator string. | Same patch result through the creator target in the matrix. | Preview `audio.mp3` to `review.mp3`, creator `Sample creator`. |
| `set_description` | Common write inputs and one description string. | Same patch result through the description target in the matrix. | Preview `photo.jpg` to `review.jpg`, description `Sample caption`. |
| `write_metadata` | Common write inputs and one to four distinct supported `set` operations. | One staged native edit or library save with per-field verification. | Preview `photo.jpg` to `review.jpg` with title and copyright. |
| `copy_metadata` | Donor, target source, destination, one to four writable fields, and common preview inputs. Overwrite defaults to `reject`. Use `replace_expected` with `expected_destination_sha256` to replace an existing derivative. | Reject a missing, ambiguous, or multi-valued donor field. Bind the preview to the donor and source digests. Check the destination digest before replacing it. | Copy title from `photo.jpg` to `photo.webp` via `review.webp`. |
| `strip_metadata` | Common write inputs and the `photo_location_and_serials` profile, initially JPEG only. | Remove the EXIF GPS group and allowlisted XMP GPS and serial fields. Verify selected fields are absent and preserve unrelated fields. Report the checked tags and limits. | Preview the profile on `photo.jpg` to `share.jpg`. |
| `set_gps` | Common write inputs, JPEG only. Latitude and longitude are finite signed degrees within ±90 and ±180. Optional finite altitude within -500 to 10,000 m. | Map numbers to EXIF GPS values and references. Omitted altitude preserves prior altitude. Verify within 0.000001 degrees and 0.01 m. | Preview latitude 1.25, longitude -2.5, altitude 3.5 to `geo.jpg`. |
| `find_inconsistent_metadata` | Directory and depth. Select copyright, creator, date, or capture date. Default to all four. | Keep native and semantic sources separate. Compare explicit date instants in UTC. Flag missing or invalid offsets as ambiguous. | Compare copyright aliases in `exports`. |
| `audit_sensitive_metadata` | Directory and depth, location and/or device identifier. `include_values=false` by default. | Presence and incomplete coverage from explicit native fields. No claim about unexamined document, proprietary, or embedded payloads. | Scan `exports` for device identifier presence. |
| `normalize_metadata_dates` | Common write inputs, JPEG EXIF capture date only, target UTC, and an embedded or explicit source offset from -14:00 to +14:00 (minute precision). Reject the unknown offset `-00:00` and conflicts between offsets. | Write the paired `DateTimeOriginal` and `OffsetTimeOriginal`. Preserve `SubSecTimeOriginal` and report the original EXIF values and effective offset. | Convert `2026:01:02 03:04:05 +02:00` to `2026:01:02 01:04:05 +00:00`. |
| `apply_metadata_manifest` | Up to 25 records with source, destination, and one to four operations each. Apply requires each record's preview token. | Validate paths, duplicate destinations, input size, and response budget before writes. Process records in input order. Each file has a separate verified transaction and outcome. | Preview two JPEG patches with distinct destinations. |
| `inventory_document_metadata` | Directory, depth, and the semantic field selection from `read_document_attributes`. | Read Markdown and HTML with Pandoc. Return scalar/list summaries and the reader for each supported file. Report other formats as unsupported. | Inventory titles and rights in `docs`, depth 1. |

The JPEG privacy profile covers `GPS:all` and the following exact XMP and
EXIF tags. Use this same field list for location and device checks on the
image formats in the matrix. Use the numeric EXIF values with references
to compute signed coordinates. ExifTool returns signed XMP latitude and
longitude with `-n`. `Composite:GPSLatitude` and related fields are derived.

| Field | Additional native tags |
| --- | --- |
| Location | `XMP-exif:GPSLatitude`, `XMP-exif:GPSLongitude`, `XMP-exif:GPSAltitude`, `XMP-exif:GPSAltitudeRef` |
| Device identifier | `ExifIFD:SerialNumber`, `ExifIFD:LensSerialNumber`, `XMP-aux:SerialNumber`, `XMP-aux:LensSerialNumber`, `XMP-exifEX:SerialNumber` |

The audit and removal cover the declared fields. Other tags and embedded
payloads can contain identifying information.

ExifTool 12.76 creates default IFD0 fields when it adds EXIF GPS to a JPEG
without EXIF. When removal empties an EXIF directory apart from its default
fields, ExifTool drops that directory. The Docker check compares the JPEG scan
payload and verifies that the copyright field survives removal. The
preservation check allows the measured default values to disappear only
when their directory disappears.

The Docker date check uses independent EXIF and XMP capture dates. The
comparison matches equal instants with different offsets and reports
conflicting or ambiguous observations separately. The UTC write changes
the selected EXIF date and offset. The XMP date and EXIF fractional seconds
stay intact.

## Reproduce the native probes

Create all fixtures in a temporary directory. Use FFmpeg with the applicable
encoders and Ghostscript on the host. Generate four 32 by 32 images, a short
MP4, four 48 kHz audio fixtures, and a one-page PDF.

```bash
fixture_dir=$(mktemp -d)
chmod a+rx "$fixture_dir"
cd "$fixture_dir"
for f in photo.jpg photo.tif photo.png photo.webp; do
    ffmpeg -v error -filter_threads 1 -f lavfi -i color=c=blue:s=32x32 \
        -frames:v 1 -threads 1 -y "$f"
done
for f in audio.mp3 audio.ogg audio.opus audio.flac; do
    ffmpeg -v error -f lavfi -i sine=frequency=440:sample_rate=48000 -t 0.25 -y "$f"
done
ffmpeg -v error -f lavfi -i color=c=blue:s=32x32 -t 0.25 -c:v mpeg4 -y video.mp4
printf '%s\n' '%!PS' '/Courier findfont 12 scalefont setfont' \
    '72 720 moveto (Synthetic body) show' showpage > page.ps
gs -q -dBATCH -dNOPAUSE -sDEVICE=pdfwrite -sOutputFile=page.pdf page.ps
printf '%s\n' 'invalid content' > invalid.jpg
```

Use the following Markdown fixture as `doc.md`.

```markdown
---
title: Sample title
author: [Sample creator, Second creator]
date: 2026-01-02
lang: en
description: Sample description
copyright: Sample rights
rights: Separate statement
keywords: [one, two]
---
Synthetic body.
```

Use this HTML fixture as `doc.html`.

```html
<!doctype html><html lang="en"><head><title>Sample title</title>
<meta name="author" content="Sample creator">
<meta name="date" content="2026-01-02">
<meta name="description" content="Sample description">
<meta name="copyright" content="Sample rights">
<meta name="rights" content="Separate statement">
<meta name="keywords" content="one, two">
</head><body><p>Synthetic body.</p></body></html>
```

Make a compressed DOCX fixture with standard and custom properties.

```bash
pandoc doc.md -o doc.docx
python3 - <<'PY'
from zipfile import ZIP_DEFLATED, ZipFile

with ZipFile("doc.docx") as source, ZipFile(
    "custom.docx", "w", compression=ZIP_DEFLATED
) as target:
    assert "docProps/custom.xml" in source.namelist()
    for name in source.namelist():
        data = source.read(name)
        if name == "docProps/core.xml":
            closing = b"</cp:coreProperties>"
            assert data.count(closing) == 1
            data = data.replace(
                closing,
                b"<dc:subject>Sample subject</dc:subject>"
                b"<dc:rights>Sample rights</dc:rights>" + closing,
            )
        if name == "docProps/custom.xml":
            data = b"""<Properties
 xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"
 xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">
 <property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="SampleProperty">
  <vt:lpwstr>Sample value</vt:lpwstr>
 </property>
</Properties>"""
        target.writestr(name, data)
PY
```

Build the image from the checkout. Run the commands below on copies in
`/tmp` inside the container. Use a read-only fixture mount, with
`fixture_dir` set to the absolute temporary fixture directory.

```bash
docker build --tag metadata-mcp-backend-evidence:01 .
docker run --rm -it --network none --read-only \
    --tmpfs /tmp:rw,nosuid,nodev,mode=1777 \
    --mount "type=bind,src=$fixture_dir,dst=/fixtures,readonly" \
    metadata-mcp-backend-evidence:01 bash
cd /tmp
cp /fixtures/* .
exiftool -ver
exiftool -listwf
pandoc --version
pandoc --list-input-formats
python3 -c 'import mutagen; print(mutagen.version_string)'
```

ExifTool listed JPEG, TIFF, PNG, WebP, PDF, and MP4 as writable.
DOCX was absent from the writable list.

### Image aliases, blanks, and write behavior

```bash
for f in photo.jpg photo.tif photo.png photo.webp; do
    exiftool -overwrite_original -IFD0:Copyright=EXIF -IFD0:Artist=Creator \
        -IFD0:ImageDescription=Caption -IPTC:CopyrightNotice=IPTC \
        -IPTC:By-line=Creator -IPTC:Caption-Abstract=Caption \
        -XMP-dc:Rights=XMP -XMP-dc:Rights-fr=French -XMP-dc:Creator=Creator \
        -XMP-dc:Description=Caption -XMP-dc:Title=Title \
        -ExifIFD:DateTimeOriginal='2026:01:02 03:04:05' \
        -ExifIFD:OffsetTimeOriginal='+02:00' -IFD0:Model=Model \
        -GPSLatitude=1.25 -GPSLatitudeRef=N -GPSLongitude=2.5 -GPSLongitudeRef=W \
        -GPSAltitude=3.5 -GPSAltitudeRef=0 -ExifIFD:SerialNumber=Device "$f"
    exiftool -j -G1:4 -a -s -n -struct -FileType -Copyright -CopyrightNotice \
        '-Rights*' -Artist -By-line -Creator -ImageDescription -Caption-Abstract \
        -Description -Title -DateTimeOriginal -OffsetTimeOriginal -GPSLatitude \
        -GPSLongitude -GPSAltitude -GPSLongitudeRef -GPSAltitudeRef \
        -Model -SerialNumber -ImageWidth -ImageHeight "$f"
done
exiftool -overwrite_original -PNG:Copyright=PNG -PNG:Author=Creator \
    -PNG:Description=Caption -PNG:Title=Title photo.png
exiftool -j -G1 -s -PNG:Copyright -PNG:Author -PNG:Description -PNG:Title photo.png

cp photo.jpg blank.jpg
exiftool -overwrite_original '-IFD0:Copyright=   ' -IPTC:CopyrightNotice= \
    -XMP-dc:Rights= blank.jpg
exiftool -j -G1:4 -s -Copyright -CopyrightNotice '-Rights*' blank.jpg
exiftool -j -G1 -s -FileType -Error -Warning invalid.jpg

cp photo.jpg lang.jpg
cp photo.jpg lang2.jpg
exiftool -overwrite_original -XMP-dc:Rights-x-default=Changed lang.jpg
exiftool -overwrite_original -XMP-dc:Rights=Changed lang2.jpg
exiftool -j -G1:4 -s '-Rights*' lang.jpg lang2.jpg

cp photo.jpg offset.jpg
exiftool -overwrite_original -ExifIFD:DateTimeOriginal='2026:01:02 01:04:05' \
    -ExifIFD:OffsetTimeOriginal='+00:00' offset.jpg
exiftool -j -G1 -s -DateTimeOriginal -OffsetTimeOriginal -Copyright offset.jpg
```

JPEG and TIFF returned the distinct rights strings `EXIF`, `IPTC`, `XMP`,
and `French`, and `XMP-dc:Creator` returned `["Creator"]`. PNG read all
four rights strings, with a non-standard IPTC warning on write. The PNG text
fields returned the four supplied values. WebP had no IPTC observations.
All four images returned width and height 32. The EXIF GPS values were
1.25, 2.5, and 3.5, with longitude reference `W`. The composite longitude
was -2.5, which matched the fixture input after applying the reference.
A separate write with `-ExifIFD:BodySerialNumber=Device` warned that the tag
was unknown or unwritable. ExifTool calls this field `SerialNumber`.

The blank fixture returned only an empty `IFD0:Copyright`. The invalid JPEG
returned `File:FileType=TXT` with no native error. The explicit
`-x-default` retained `Rights-fr=French`. The unqualified write removed it.
The UTC read-back returned the expected date and offset, and preserved
`IFD0:Copyright=EXIF`. For date normalization retain fractional seconds
if present. Defer a mapping if it cannot preserve companion fields.

### Scoped privacy fields

```bash
cp photo.jpg privacy.jpg
exiftool -overwrite_original -XMP-exif:GPSLatitude=1.25N \
    -XMP-exif:GPSLongitude=2.5W -XMP-exif:GPSAltitude=3.5 \
    '-XMP-exif:GPSAltitudeRef#=1' -ExifIFD:LensSerialNumber=Lens \
    -XMP-aux:SerialNumber=Aux -XMP-aux:LensSerialNumber=AuxLens \
    -XMP-exifEX:SerialNumber=Body privacy.jpg
exiftool -j -G1:4 -s -n -GPS:all -XMP-exif:GPSLatitude \
    -XMP-exif:GPSLongitude -XMP-exif:GPSAltitude -XMP-exif:GPSAltitudeRef \
    -SerialNumber -LensSerialNumber -Copyright privacy.jpg
exiftool -overwrite_original -GPS:all= -XMP-exif:GPSLatitude= \
    -XMP-exif:GPSLongitude= -XMP-exif:GPSAltitude= -XMP-exif:GPSAltitudeRef= \
    -ExifIFD:SerialNumber= \
    -ExifIFD:LensSerialNumber= -XMP-aux:SerialNumber= \
    -XMP-aux:LensSerialNumber= -XMP-exifEX:SerialNumber= privacy.jpg
exiftool -j -G1:4 -s -n -GPS:all -XMP-exif:GPSLatitude \
    -XMP-exif:GPSLongitude -XMP-exif:GPSAltitude -XMP-exif:GPSAltitudeRef \
    -SerialNumber -LensSerialNumber -Copyright privacy.jpg
exiftool -overwrite_original -XMP-exifEX:BodySerialNumber=Rejected \
    -XMP-exif:GPSLatitudeRef=S -XMP-exif:GPSLongitudeRef=W privacy.jpg
```

The first read returned EXIF GPS and the XMP coordinates 1.25, -2.5,
and 3.5, with the XMP altitude reference 1. It returned the five device
tags. After removal only the unchanged copyright remained among the
requested fields. ExifTool warned on all three targets in the last command.
Use `#=1` to write the raw XMP altitude reference. The converted input
`=1` read back as 0 in a separate probe.

### PDF, MP4, and OOXML

```bash
exiftool -overwrite_original -PDF:Copyright=Rejected -PDF:Author=Creator \
    -PDF:Title=Title -PDF:Subject=Subject -XMP-dc:Rights=PDFRights \
    -XMP-dc:Description=Caption page.pdf
exiftool -j -G1 -s -Copyright -Rights -Author -Title -Subject \
    -Description -PageCount page.pdf
cp page.pdf stripped.pdf
exiftool -overwrite_original -all= stripped.pdf
exiftool -j -G1 -s -Rights -Author -Title -Subject -Description -PageCount stripped.pdf
exiftool -overwrite_original -PDF-update:all= stripped.pdf
exiftool -j -G1 -s -Title -PageCount stripped.pdf

exiftool -overwrite_original -Keys:Copyright=VideoRights -Keys:Author=Creator \
    -Keys:Description=Caption -Keys:Title=Title video.mp4
exiftool -j -G1 -s -n -Copyright -Author -Description -Title -Duration \
    -CreateDate -ImageWidth -ImageHeight video.mp4
cp video.mp4 aliases.mp4
exiftool -overwrite_original -Keys:Copyright=Keys -ItemList:Copyright=ItemList \
    -UserData:Copyright=UserData -XMP-dc:Rights-x-default=XMP \
    -ItemList:Artist=ItemArtist -UserData:Artist=UserArtist \
    -ItemList:Title=ItemTitle -UserData:Title=UserTitle \
    -ItemList:Description=ItemDescription -UserData:Description=UserDescription aliases.mp4
exiftool -j -G1:4 -a -s -Copyright -Artist -Description -Title -Rights aliases.mp4

exiftool -j -G1 -s -FileType -Warning -Title -Creator -Subject -Description \
    -Rights -SampleProperty custom.docx
exiftool -overwrite_original -XML:Title=Rejected -XMP-dc:Rights=Rejected custom.docx
```

- PDF warned on the unknown or unwritable `PDF:Copyright`. The other targets
  read back and page count was 1. `-all=` hid all the selected tags except
  page count in the current view. Removing the PDF update restored the
  original `XMP-dc:Title=Untitled`. PDF removal cannot serve as irreversible
  sanitization.
- MP4 returned the four Keys values, 32 by 32 track dimensions, duration
  0.24 seconds, and a zero date. The 0.25 second fixture request produced
  six frames at 25 frames per second. Check measured duration within one
  frame (0.04 seconds). The alias fixture returned four rights values from
  Keys, ItemList, UserData, and XMP-dc. It also returned separate ItemList and
  UserData creator (`Artist`), title, and description values.
- Docker reported `File:FileType=ZIP` and
  `Install Archive::Zip to decode compressed ZIP information`. No requested
  DOCX property appeared. The same read on the host with Archive::Zip 1.68
  identified DOCX and returned the values in the matrix. Docker rejected the
  write with `Writing of DOCX files is not yet supported`.

### Pandoc metadata and text edits

```bash
for pair in 'markdown doc.md' 'markdown-yaml_metadata_block doc.md' \
    'commonmark_x doc.md' 'gfm doc.md' 'html doc.html' 'docx custom.docx' 'pdf page.pdf'; do
    set -- $pair
    pandoc -f "$1" -t json "$2" > ast.json || { printf 'exit=%s\n' "$?"; continue; }
    python3 -c 'import json; print(json.load(open("ast.json"))["meta"])'
done
exiftool -j -G1 -a -s -Copyright -Rights -Author -Title -Description doc.html
sed '/name="copyright"/a <meta name="copyright" content="Second rights">' \
    doc.html > duplicate.html
sed '/^copyright:/a copyright: Second rights' doc.md > duplicate.md
exiftool -j -G1:4 -a -s -Copyright -Rights duplicate.html
for doc in duplicate.html duplicate.md; do
    pandoc "$doc" -t json | python3 -c \
        'import json,sys; print(json.load(sys.stdin)["meta"]["copyright"])'
done
```

Markdown with YAML, CommonMark X, and GFM returned eight keys. Copyright
was `MetaInlines` with text `Sample rights`, and author and keywords used
`MetaList`. Disabling the extension gave `{}`. HTML returned eight keys.
Author and the comma-separated keywords used `MetaInlines` on this fixture.
The two rights fields stayed distinct in both readers. Pandoc DOCX showed
only author, date, and title. PDF returned `Unknown input format pdf` and
exit 21. On the HTML duplicate fixture ExifTool returned
`HTML:Copy1:Copyright` and `HTML:Copyright`. Pandoc returned both
values in a `MetaList`. On the YAML duplicate fixture Pandoc returned
only `Second rights` as `MetaInlines` and reported no error.

Run the text write probe on copies.

```bash
python3 - <<'PY'
from pathlib import Path

for name, old, new in (
    ("doc.md", b"copyright: Sample rights\n", b"copyright: 'Changed: sample'\n"),
    (
        "doc.html",
        b'<meta name="copyright" content="Sample rights">',
        b'<meta name="copyright" content="Changed &amp; sample">',
    ),
):
    path = Path(name)
    original = path.read_bytes()
    assert original.count(old) == 1
    path.write_bytes(original.replace(old, new, 1))
    assert path.read_bytes().replace(new, old, 1) == original
PY
for doc in doc.md doc.html; do
    pandoc "$doc" -t json | python3 -c \
        'import json,sys; d=json.load(sys.stdin); print(d["meta"]["copyright"], len(d["blocks"]))'
done
exiftool -j -G1 -s -Copyright doc.html
```

Pandoc read back `Changed: sample` and `Changed & sample`, with one
body block in each file. ExifTool also returned `HTML:Copyright`
as `Changed & sample`. Reversing the replacements gave byte equality
with the inputs. These checks cover the two simple fixture edits.

### Mutagen tag values and container checks

```python
from mutagen import File
from mutagen.apev2 import APEv2
from mutagen.id3 import COMM, TCOP, TDRC, TIT2, TIT3, TPE1

for name in ("audio.mp3", "audio.ogg", "audio.opus", "audio.flac"):
    audio = File(name)
    if audio.tags is None:
        audio.add_tags()
    if name.endswith(".mp3"):
        for frame in (
            TCOP(encoding=3, text=["Audio rights"]),
            TPE1(encoding=3, text=["Creator"]),
            TIT2(encoding=3, text=["Title"]),
            TIT3(encoding=3, text=["Description"]),
            COMM(encoding=3, desc="", lang="eng", text=["Comment"]),
            TDRC(encoding=3, text=["2026-01-02"]),
        ):
            audio.tags.add(frame)
    else:
        for key, values in {
            "copyright": ["Audio rights", "Another notice"],
            "artist": ["Creator"],
            "title": ["Title"],
            "description": ["Caption"],
            "date": ["2026-01-02"],
        }.items():
            audio.tags[key] = values
    audio.save()
    result = File(name)
    print(name, type(result.tags).__name__, repr(dict(result.tags)))

ape = APEv2()
ape["Copyright"] = "APE notice"
ape.save("audio.mp3")
audio = File("audio.mp3")
audio.tags.add(TCOP(encoding=3, text=["New ID3 notice"]))
audio.save()
print(list(APEv2("audio.mp3")["Copyright"]))
```

ID3 returned `TCOP.text` as `["Audio rights"]`, a `TIT3` text frame,
`COMM::eng` with text `["Comment"]`, and a `TDRC` timestamp rendered as
`2026-01-02`. The encoder tag survived. Ogg Vorbis, Opus, and FLAC returned
two values on the `copyright` key. The APEv2 copyright survived the second
ID3 save. `exiftool -j -G1:4 -s -Copyright -Subtitle audio.mp3` showed ID3
copyright separately from APE copyright, and labeled TIT3 `Subtitle`.

### Content preservation probes

Use clean copies for this check. Apply the Mutagen example to the audio
copies and run these commands on the image, video, and PDF copies.

```bash
for f in photo.jpg photo.tif photo.png photo.webp; do
    exiftool -overwrite_original -XMP-dc:Rights-x-default=Changed \
        -XMP-dc:Creator=Creator -XMP-dc:Description-x-default=Caption \
        -XMP-dc:Title-x-default=Title "$f"
done
exiftool -overwrite_original -Keys:Copyright=VideoRights -Keys:Author=Creator \
    -Keys:Description=Caption -Keys:Title=Title video.mp4
exiftool -overwrite_original -PDF:Author=Creator -PDF:Title=Title -PDF:Subject=Subject \
    -XMP-dc:Rights-x-default=PDFRights -XMP-dc:Description-x-default=Caption page.pdf
```

Export the derivatives from the container. Compare fixtures and
derivatives with these host commands for each respective file. Use a shell
with pipe failure propagation.

```bash
set -o pipefail
ffmpeg -v error -threads 1 -filter_threads 1 -i "$image_or_video" \
    -map 0:v:0 -pix_fmt rgb24 -f rawvideo - | sha256sum
ffmpeg -v error -i "$audio" -map 0:a:0 -c:a pcm_s16le -f s16le - | sha256sum
gs -q -dBATCH -dNOPAUSE -sDEVICE=ppmraw -r72 -sOutputFile=- "$pdf" | sha256sum
```

Each of the five image/video files, four audio files, and the PDF had equal
decoded hashes before and after the tested edits. The tolerance for these
fixtures was zero differing pixel or PCM bytes. This establishes decoded
content equality at the chosen formats and render resolution. It does not
establish whole-file reproducibility or preservation for untested inputs.
