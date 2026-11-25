# Source manifests (observational)

The v1 source manifest records relative path, feed, symbol, UTC day, byte SHA-256, file size, row count, timestamp bounds and unit, day/unit flags, schema fingerprint, optional aggTrade IDs, `inspected_by_revision`, null `ingestion_producer_revision`, completeness, limitations and a canonical self-hash. Dataset manifests contain sorted entry hashes and a canonical JSON SHA-256 root. Funding is one whole-file range with no UTC day and remains partial because no expected range is supplied.

`inspect --data-dir DIR --symbol BTCUSDT --feed aggTrades --from YYYY-MM-DD --to YYYY-MM-DD --out FILE` writes a dataset manifest outside the data directory. `verify --manifest FILE --data-dir DIR` rehashes source bytes. Exit 0 means CERTIFIED_SOURCE, 1 means SOURCE_CHANGED or SOURCE_INCOMPLETE, and 2 means usage/error. Legacy cache artifacts without a sidecar are LEGACY_UNCERTIFIED. Expected-empty is only declared explicitly by API callers; it is not inferred from absence.

These tools are observational: they do not alter cache keys or gate production. Timestamp plausibility and expected counts do not prove every record is present. The inspecting checkout is recorded separately as `inspected_by_revision`; ingestion provenance is unknown and explicitly limited. Source bytes and metadata can change during inspection; no snapshot isolation is provided.
