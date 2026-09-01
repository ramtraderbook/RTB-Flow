# WU4C Evidence Revision Recipe

The evidence revision is `sha256(canonical_json(payload))`; canonical JSON is UTF-8 `json.dumps(value, sort_keys=True, separators=(",", ":"))`.

`payload` has exactly these named string hashes: `{"authority_sha256":"<exact input-authority SHA-256>","bundle_sha256":"<exact replay-bundle.json SHA-256>","recursive_inventory_sha256":"<canonical authorized SNAPSHOT-root inventory SHA-256>","runtime_scope_sha256":"<exact runtime-scope manifest SHA-256>","snapshot_receipt_sha256":"<exact snapshot capture-receipt.json SHA-256>"}`.

The recursive inventory is canonical JSON: a POSIX-path-sorted array of `{ "path", "sha256", "size" }` for every regular non-redirect file below the authorized SNAPSHOT root.

Redirects, unreadable files, duplicate paths, noncanonical names, or outside-root discovery abort computation; this recipe records neither its final evidence-revision output nor any value derived from that output, and a bundle-directory inventory is separate idempotence evidence only.
