# WebP handoff v1

Use [the private schema](fixtures/webp-proof.schema.json) and
[the synthetic receipts](fixtures/webp.json). Each peer implements only
its own calls. Use fixed examples for the other peer. The archive host
owns routes and permissions. A descriptor grants no access.
The example uses zeros for the native token digest. Never use this
placeholder for a real preview. Compute the digest from the actual token.

## Files and approval

1. Pin size and SHA-256 of the original. Inventory it before conversion.
   Use `file_metadata.preserve_metadata` with preview and approved apply
   to a new private record. Check `file_metadata.verify_metadata_record`
   against the source and the record. Require a verified result and match
   both hashes. This supplies only `source_record`.
2. Run `vips.convert_image(input_path, output_file, output_format="webp",
   webp_mode="lossless_checked", profile="preserve")` to a new file.
   Require a verified artifact and full pixel checks. Keep this file
   metadata-free. Pin the encoder and reader versions from the same
   installation as the checked conversion. Check the staged pair below.
3. Preview the exact transfer. Compare the inventory with step 1.
   Show all sensitive fields and omissions in private. Require explicit
   approval. Save the preview digest outside the result. Apply once.
   Keep the new output private until all checks finish.
4. Run both readers again on the source and the final WebP after the
   last write. Check the approved versions and hashes. Independently
   rehash the original and published bytes. Reject stale or missing
   receipts. Never retry an uncertain write.

For each pair (source and record, source and staged WebP, source and final
WebP), require a receipt for each derivative and pin the original. Check
both read grants and the destination grant. The host must make fresh
byte copies in a new private directory under one approved input root.
Keep the same staged copies and scope for preview and apply.
Verify both copies by size and SHA-256 before use and again after the
call. Use exact relative paths. Keep state, inputs and output trees
disjoint. Reject links, globs, aliases to inputs and existing outputs.
If safe staging is unavailable, return `hold` before dispatch.
Never widen a grant or combine roots. Never modify, replace or remove an original.

## Native contract

Use closed objects and the existing scoped filesystem options. Use only
`input_root` and `output_root` from the host grants in workflows. Reject
hidden access, hydration and privileged writes in this flow. All file
roles below are single files. Use the schema types for files, tools,
inventories and hashes. All hashes are lowercase SHA-256 hex. Read tools
have no write effect. All results are private. Keep the native error
envelope with a bounded code and no payload. A native error, partial
result or unavailable backend cannot produce a verified receipt.

Map the input roles `source`, `staged` and `final` to their same-named
path fields. Map the output role `destination` to a new file. Use the
other arguments as typed options. Keep preview approval data in private
result references. Never accept an unverified result as a file or token.
Require `webp-preserve-v1` and `private=true` in the preview. Require
`redacted=false` in the transfer. Neither peer makes a policy decision.

- `file_metadata.inventory_webp_source(source)` reads the original.
  Return `{status:"ok", source, inventory}` using the preview fields.
  Report each blocking observation. Do not offer transfer on a blocker.
- `vips.verify_webp_pixels(source, final, source_sha256, final_sha256, preview_sha256?)`
  reads the pair. Without the last argument use the staged WebP as
  `final`. Return `{status:"ok", encoder, pixel_reader, staged}` after
  a checked decode. This stage result cannot fill `pixels`.
  With the approval digest return `{status:"ok", pixels}` for the final
  bytes. Use the complete schema member, including both decode records.
- `file_metadata.transfer_webp_metadata(source, staged, destination, record_sha256, encoder, pixel_reader, preview=true, expected_preview?, preview_sha256?)`
  writes only on apply. Return `{status:"preview", preview_token, preview}`
  without writing. Bind the native token to both scoped input identities,
  output scope and name, record digest, inventory, tools, privacy and
  policy. Put its digest in `preview.token_sha256`. Hash the whole preview
  as sorted compact ASCII JSON with integer numbers. On apply require
  `preview=false`, the exact token as `expected_preview` and the saved
  `preview_sha256`. Recompute both. Return `{status:"ok", destination, transfer}`
  with the published identity. Reject preview requests with apply fields.
- `file_metadata.verify_webp_metadata(source, final, source_sha256, final_sha256, preview_sha256)`
  reads the pair. Return `{status:"ok", embedded}` with
  `origin="final_webp"` and the complete final inventory.

Each reader must reopen both files, check the supplied file hashes and
bind the measured hashes, approval digest and real reader ID and version
to its receipt. Use readers independent of the encoder and writer.
The host must compare each receipt with the saved private approval.
Never derive approval from an argument or a candidate receipt alone.

## Public evidence

Only the parent can return `{decision, proofs}`. Each proof has exactly
`{scope, status, evidence, limits}`. Use the seven scopes and bounded
codes in the examples. Publish no paths, hashes, values, raw blocks,
tokens or backend messages. Neither peer can authorize removal.
Only all seven verified scopes can yield `eligible_for_review`.
Pixel-only success, sidecar only and selected XMP alone must each give `hold`.
Missing or changed evidence must give `hold`. Redaction creates a
different derivative. It cannot prove preservation.
