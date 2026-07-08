# Proposal: Net Positions (net_*) Backtest Data Feed + Un-gate

## Intent

The 8 `net_*` keys (`NetPositionsActor` + `NetPositionsCalculator`) are fully ported and
parity-tested, but in Nautilus backtests they **always publish `None`** — nothing feeds recorded
top-trader position-ratio data to the actor (`seed_events()` has zero callers, engine_runner.py:996).
So `net_*` was removed from the generator catalog. This change downloads the data, feeds it
**sim-time-ordered (as-of, no lookahead)**, and un-removes `net_` so strategies can reference it in
the canonical engine. Structurally identical to the just-shipped `liq_` fix. Nautilus backtest only.

## Scope

### In Scope
- Add `download_top_position_ratio` to `backend/backtest/data_downloader.py` (clone
  `download_oi_history`; endpoint → `get_top_position_ratio_history`; write
  `data/btcusdt/net_positions/*.parquet`). Wire into `scripts/download_history.py`.
- Feed `NetPositionsActor` **sim-time-ordered, no lookahead**: OI-style as-of lookup (clone
  `OILookup`) OR liq-style `_load_recorded_events()` + `_drain_up_to()` cursor. LOAD in `__init__`,
  drain only rows with `timestamp <= sim-time`. Thread `replay_start_ms` and DROP pre-replay-start
  rows so `net_*` starts cold like live.
- Wire the feed call at engine_runner.py near line 996 (both build paths if applicable).
- Un-remove `net_` from the catalog (combinator.py:715-717, semantic_catalog.yaml); SPLIT
  `test_funding_net_removed_from_catalog.py` so `net_` is required present, `funding_` stays absent;
  update coverage_matrix.py:42 note.
- **Load-bearing no-lookahead test** with SYNTHETIC parquet fixtures (`tmp_path`; `data/` gitignored).

### Out of Scope (non-goals)
- `funding_*` — blocked on a separate data-source decision (markPrice recorder vs 8h downloader).
- Any live-recording of net data — downloadable via REST, no recorder needed.
- The ~30-day data window is inherent (like OI) — backtests limited to the last ~30 days of net
  history; stated honestly, not solved here.

## Capabilities

### New Capabilities
- `net-positions-backtest-feed`: downloader + sim-time-ordered (as-of, no-lookahead) feed of recorded
  top-trader position-ratio data into `NetPositionsActor`, plus the generator un-gate contract.

### Modified Capabilities
- None (spec-level behavior belongs to the new capability above; existing specs unchanged).

## Approach

In-actor / lookup sim-time cursor over pre-loaded, day-sorted 5m ratio rows, drained per tick against
sim-time and scoped to `replay_start_ms` — mirrors `OITrackerActor`'s "one calculator, two feed paths
(backtest parquet vs live)" pattern. No new actor, no `actor_plan_hash` change.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend/backtest/data_downloader.py` | Modified | New `download_top_position_ratio` |
| `scripts/download_history.py` | Modified | Wire net download |
| `backend_nautilus/indicators/general/net_positions_actor.py` | Modified | As-of feed; `seed_events()` → test/live-inject |
| `backend_nautilus/backtest/engine_runner.py` | Modified | Feed call ~L996; thread `replay_start_ms` |
| `backend/generator/combinator.py`, `semantic_catalog.yaml` | Modified | Un-remove `net_` |
| `backend_nautilus/backtest/coverage_matrix.py` | Modified | Note: wired/as-of |
| `tests/test_funding_net_removed_from_catalog.py` | Modified | Split: `net_` present, `funding_` absent |
| `backend_nautilus/tests/test_net_backtest_feed_asof.py` | New | Non-None + no-lookahead fidelity test |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Bulk/eager feed reintroduces lookahead | Med | No-lookahead as-of test is load-bearing — must not be weakened |
| Pre-replay-start rows leak (liq_ CRITICAL) | Med | Thread `replay_start_ms`, drop earlier rows; test asserts cold start |
| Catalog/matrix/test files drift | Med | Update all in one PR; `funding_` stays removed |
| ~30-day data cap → thin real validation | High | Synthetic fixtures carry test burden; documented as data-capped |
| Stale Cribado cache vs old actor | Low | `code_hash` drift → intentional cache invalidation, not a defect |

## Rollback Plan

Single contained PR: `git revert`. Restores the catalog removal and always-`None` behavior. No schema
change, no data migration, no `actor_plan_hash` change. Only durable side effect is a Cribado cache
rebuild (code_hash drift), which is idempotent.

## Dependencies

- `rest_client.get_top_position_ratio_history()` (already present).
- Recorded `data/btcusdt/net_positions/*.parquet` for real runs (synthetic fixtures for tests).
- Post-merge Cribado cache rebuild (`build_cache_nautilus.py`).

## Success Criteria

- [ ] `net_*` publish non-`None` in a Nautilus backtest once downloaded rows reach sim-time.
- [ ] No-lookahead as-of test proves future/pre-replay rows never influence the value (fails on bulk seed).
- [ ] `net_` restored to the catalog; `funding_`/`next_funding_` still removed; CI green.
- [ ] Sim-time only, deterministic, no wall-clock; legacy↔Nautilus `net_*` parity preserved.
