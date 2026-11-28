# Source manifests (observational)

Manifests record source SHA-256, schema, timestamp bounds and completeness. Dataset roots bind entries and inventory. Daily feeds require one entry per day; funding_rate requires one whole-file entry whose requested range matches the inventory and whose timestamp bounds span the range (through the end of the last UTC day). Missing or duplicate entries are incomplete.

`inspect --data-dir DIR --symbol BTCUSDT --profile cache_build --from YYYY-MM-DD --to YYYY-MM-DD --out FILE` inventories all six cache-build feeds; alternatively use `--feed FEED`. Output must be outside the data directory. `verify --manifest FILE --data-dir DIR --profile cache_build` verifies that scope.

Exit 0 statuses: `CERTIFIED_SOURCE` means verified entries and the requested profile's feeds; `CERTIFIED_SOURCE_UNVERIFIED_COVERAGE` means all six feeds are present but event-stream coverage is not verified; `CERTIFIED_INVENTORY_ONLY` verifies only inventoried bytes, not dependency closure. Exit 1 is `SOURCE_CHANGED` or `SOURCE_INCOMPLETE`; exit 2 is a usage or operational error. Partial entries are incomplete. Event presence does not prove every event was captured. Expected-empty is explicitly declared by API callers, never inferred.

Inventory days must be contiguous and feed declarations unique. All-null required OHLCV, OI or net-position numeric columns are unusable. An inspection made while a day is open requires re-inspection after closure. `dependency_scope.profile` is null without a profile and `complete` is true only for the complete cache_build profile. Funding rates outside the canonical 0.0075 absolute cap are partial. The canonical loader checks nonempty rows, parseable timestamp/rate pairs, grid alignment, strict ordering (including duplicates), and the cap; it records but does not validate the symbol. The manifest additionally requires strict numeric JSON types, finite rates, a matching symbol and complete requested-range slots. A legacy partial manifest without an open-day marker that now rebuilds complete is conservatively treated as requiring re-inspection; its original cause cannot be recovered.

The verify command emits JSON `INVALID_MANIFEST` on stdout and exits 1 for invalid or unreadable manifest JSON. Other non-certified statuses also exit 1; usage and operational errors exit 2.

These tools are observational: they do not change cache keys or gate production. No snapshot isolation or authenticated provenance is provided. Legacy artifacts without a sidecar are `LEGACY_UNCERTIFIED`.


Event feeds have no coverage-proof mechanism. Even caller-declared empty event days remain unverified; plain `CERTIFIED_SOURCE` is therefore unreachable for the cache_build profile. Fixed-cadence feeds cannot be declared empty. Funding requires every 00:00, 08:00 and 16:00 UTC settlement through the inclusive final day, with valid rates and matching symbol. Dataset paths must match the builder�s canonical symbol/feed layout.
