# Source manifests (observational)

The v1 source manifest records the logical relative path, feed, symbol, UTC day, byte SHA-256, size, row count, timestamp bounds and unit, schema fingerprint, optional aggTrade IDs, completeness, limitations and a canonical self-hash. Verification resolves the logical path again, checks containment, and rebuilds content claims from the source. `inspected_by_revision` identifies the inspecting checkout; ingestion provenance is unavailable.

Dataset manifests bind sorted entry hashes and the requested inventory (symbol × feeds × days) into a canonical JSON SHA-256 root. Verification rejects missing, unexpected and duplicate inventory entries. This inventory does **not** establish actor dependency closure: callers must request every feed consumed by their actors. Funding uses one whole-file entry with a null day and remains partial without an expected range.

Completeness labels are `missing`, `partial`, `expected_empty`, `closed_utc_day_verified` and `closed_utc_day_unverified_coverage`. Event feeds with rows have unverified coverage even for closed days; row presence does not prove a complete event stream. A day must end strictly before inspection time to be closed. Fixed-cadence feeds require distinct aligned slots; `cadence_slots_incomplete`, `schema_unusable`, `timestamp_unit_suspect` and `rows_outside_utc_day` indicate problems. Expected-empty is explicitly declared by API callers, never inferred from absence.

`inspect --data-dir DIR --symbol BTCUSDT --feed aggTrades --from YYYY-MM-DD --to YYYY-MM-DD --out FILE` writes a dataset manifest outside the data directory. `verify --manifest FILE --data-dir DIR` checks it. Exit 0 means `CERTIFIED_SOURCE`, 1 means `SOURCE_CHANGED` or `SOURCE_INCOMPLETE`, and 2 means usage or operational error. Legacy artifacts without a sidecar are `LEGACY_UNCERTIFIED`.

These tools are observational: they do not change cache keys or gate production. Completeness checks do not prove every underlying event is present. Source bytes and metadata can change during inspection; no snapshot isolation is provided. The manifest is self-hashed, not authenticated, and cannot establish ingestion provenance or independently authorize an expected-empty assertion.


CERTIFIED_SOURCE covers only inventoried bytes, not actor dependency closure. Verification reports dependency_scope against the cache-build feed set; use verify --profile cache_build to reject missing feeds. This scope does not establish per-feed coverage or certify cache correctness.
