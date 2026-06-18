# Delta for Fidelity

## ADDED Requirements

### Requirement: Code Hash Covers Catalog Helper Stream Inputs

`_compute_hash_for_backend_nautilus()` MUST include `backend_nautilus/data/catalog_helpers.py` in its specific-file hash list. This module produces the `TradeTick`/`Bar` objects (`trade_ticks_from_df`, `bars_from_df`, `make_instrument`) that actors compute indicator values from; a behavior change here (fee defaults, bar grouping, aggressor-side mapping) MUST invalidate any existing cache built before the change.

#### Scenario: Byte mutation in catalog_helpers.py changes the code hash

- GIVEN a baseline `code_hash` computed via `_compute_hash_for_backend_nautilus()`
- WHEN a single byte in `backend_nautilus/data/catalog_helpers.py` is mutated and the hash recomputed
- THEN the new `code_hash` differs from the baseline

#### Scenario: Stale cache built before the hash change is rejected

- GIVEN a Nautilus-native cache artifact built with the pre-fix `code_hash` (missing `catalog_helpers.py` coverage)
- WHEN the same date is evaluated after this fix lands
- THEN the cache key mismatch is detected and the artifact is treated as stale per the existing `Cache key invalidation on code change` scenario — it MUST NOT be silently reused

#### Scenario: Unrelated module mutation still produces a hash change (regression baseline)

- GIVEN `bar_snapshot_actor.py`, `engine_runner.py`, or `registry/adapter.py` is mutated (already-covered files)
- WHEN the hash is recomputed
- THEN the hash still changes, proving the new `catalog_helpers.py` entry was additive and did not remove existing coverage

### Requirement: Captured Cache Snapshots Are Immune to Post-Capture Mutation

`CacheWriter.snapshot()` and `BarSnapshotActor.on_bar()` MUST apply a one-level defensive copy to every list/dict value read from the indicator registry store before holding it in memory, mirroring the existing pattern in `nautilus_cache_evaluator.py::_feed_snapshot()`. A later in-place mutation of a registry-held list or dict (e.g. `cvd_history_{tf}` accumulation) MUST NOT retroactively alter any snapshot captured before that mutation.

The misleading "S5 WON'T-FIX (confirmed 2026-06-15)" docstring on `CacheWriter.snapshot()` MUST be corrected or removed — it incorrectly claims shallow copy is safe because the registry always replaces dict refs rather than mutating in place, which is false for at least `cvd_history_{tf}` via `RegistryAdapter.set_snapshot()`.

#### Scenario: List value mutated after snapshot capture leaves the captured snapshot unchanged

- GIVEN an indicator registry value is a list (e.g. `cvd_history_5m`)
- AND `CacheWriter.snapshot()` captures a snapshot referencing that value
- WHEN the underlying list is mutated in place (e.g. `.append(...)`) after the snapshot was captured
- THEN the previously captured snapshot's copy of that value is unaffected by the later mutation

#### Scenario: Multiple snapshots held in memory before a single save() remain isolated

- GIVEN `CacheWriter` accumulates N snapshots across a day before one `storage.save()` call
- WHEN a registry value shared by reference across snapshot calls is mutated between snapshot N and snapshot N+1
- THEN snapshot N's value is unaffected by the mutation that produced snapshot N+1's value

#### Scenario: BarSnapshotActor.on_bar() applies the same isolation

- GIVEN `BarSnapshotActor.on_bar()` captures a registry snapshot on each bar close
- WHEN a registry list/dict value is mutated after a prior bar's snapshot was captured
- THEN the prior bar's captured snapshot is unaffected

#### Scenario: Misleading docstring no longer claims shallow copy is universally safe

- GIVEN `CacheWriter.snapshot()` source after this change
- WHEN the docstring is read
- THEN it does NOT claim the registry always replaces dict refs rather than mutating in place; it accurately describes the one-level defensive copy applied

#### Scenario: One-level copy does not regress to full deepcopy

- GIVEN the fix is applied to `CacheWriter.snapshot()` and `BarSnapshotActor.on_bar()`
- WHEN a registry value is a scalar (int/float/str/None)
- THEN it is copied by reference (no unnecessary deepcopy), preserving prior performance characteristics for non-container values
