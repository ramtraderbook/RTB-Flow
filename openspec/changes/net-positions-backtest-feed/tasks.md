# Tasks: Net Positions (net_*) Backtest Data Feed + Un-gate

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~350-420 (downloader ~60, loader ~15, actor ~90, engine_runner ~10, catalog x2 ~40, coverage_matrix ~5, test split ~40, new fidelity test ~150) |
| 400-line budget risk | Medium (near budget) |
| Chained PRs recommended | No (single contained PR per design "Migration/Rollout"); flag if actual diff exceeds 400 |
| Suggested split | Single PR; if diff review shows >400, split as PR1 (downloader+loader+actor+engine_runner) → PR2 (catalog un-gate+test split+docs) |
| Delivery strategy | ask-on-risk |
| Chain strategy | pending (only needed if split triggers) |

Decision needed before apply: Yes
Chained PRs recommended: No
Chain strategy: pending
400-line budget risk: Medium

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Downloader + DataLoader + Actor + engine_runner wiring + fidelity test | PR 1 | Core feed correctness; mirrors liq-backtest-seeding |
| 2 | Catalog un-gate + test split + coverage_matrix note + docs | PR 2 (only if PR1 pushes total >400 lines) | Otherwise fold into PR 1 as single PR |

## Phase 1: Downloader

- [x] 1.1 Add `download_top_position_ratio` to `backend/backtest/data_downloader.py`, cloned from `download_oi_history` (line 244): call `rest_client.get_top_position_ratio_history`, write `data/{symbol}/net_positions/*.parquet` with columns `timestamp:int64, longAccount:float64, shortAccount:float64, longShortRatio:float64`; reuse `_validate_parquet` idempotency.
- [x] 1.2 Wire `download_top_position_ratio` into `scripts/download_history.py` alongside `download_oi_history` in both `fast` (line ~144) and `precise` (line ~153) branches.

## Phase 2: DataLoader

- [x] 2.1 Add `load_net_positions()` to `backend_nautilus/backtest/data_loader.py` as a one-line call to `_load_range(..., "net_positions", "timestamp")`, mirroring `load_oi_history` (line 142). Returns timestamp-sorted rows.

## Phase 3: NetPositionsActor Feed Seam

- [x] 3.1 In `backend_nautilus/indicators/general/net_positions_actor.py`, add `symbol` and `replay_start_ms` constructor params.
- [x] 3.2 Add `_load_recorded_events()` in `__init__`: glob `data/{symbol}/net_positions/*.parquet` via `DataLoader.load_net_positions()`, drop rows `timestamp < replay_start_ms` (keep `timestamp == replay_start_ms`), store as `self._events` (sorted, LOAD only — no calculator feed yet).
- [x] 3.3 Add monotonic `_drain_up_to(sim_ts_ms)`: advance an internal cursor index, feed each event with `ts <= sim_ts_ms` into `NetPositionsCalculator.feed()` exactly once, in order; never re-process, never skip.
- [x] 3.4 Track `self._current_price = tick.price` at the top of `on_trade_tick`, call `_drain_up_to(sim_ts_ms)` immediately after; inject `price=self._current_price` into each drained event before `feed()`. Add code comment documenting this as an approximation (endpoint has no price; mirrors OI precedent at `oi_tracker_actor.py:244,290`).
- [x] 3.5 Add a defensive `_drain_up_to` call in `on_bar` (if the actor implements `on_bar`) to avoid stalls between ticks.
- [x] 3.6 Demote `seed_events()` to test/live-only usage (docstring update: NOT a backtest feed path); add `inject_net_live()` for the live-mode injection path.

## Phase 4: Engine Wiring

- [x] 4.1 In `backend_nautilus/backtest/engine_runner.py`, pass `replay_start_ms=replay_start_ms` to `NetPositionsActor` construction in `build_registry_and_actors` (~line 996).
- [x] 4.2 Pass `replay_start_ms=replay_start_ms` to `NetPositionsActor` construction in `build_raw_actors_and_strategy` (~line 1467), mirroring `LiquidationActor` (~line 1488) — this is the real runner path.

## Phase 5: Catalog Un-Gate

- [x] 5.1 Run `git show` on the commit that removed the `net_*` `_add(...)` calls to recover the exact original arguments.
- [x] 5.2 Un-remove the `net_*` `_add(...)` calls in `backend/generator/combinator.py` (replace the REMOVED comment block at lines 715-717) using the recovered args, shaped like the adjacent `oi_trend_*`/`oi_percentile_*` entries (lines 700-713).
- [x] 5.3 Restore the corresponding `net_*` entries in `backend/llm/semantic_catalog.yaml` (replace the REMOVED note around lines 9944-9952).
- [x] 5.4 Update the note at `backend_nautilus/backtest/coverage_matrix.py:42` to: "feed wired, sim-time as-of cursor, replay_start_ms-scoped".

## Phase 6: Testing

- [x] 6.1 Split `tests/test_funding_net_removed_from_catalog.py`: assert `net_*` keys are PRESENT/available in the catalog; keep `funding_*`/`next_funding_*` asserted ABSENT (funding stays out of scope).
- [x] 6.2 Create `backend_nautilus/tests/test_net_backtest_feed_asof.py`, mirroring `test_liq_backtest_feed_asof.py`, using synthetic `net_positions` parquet fixtures under `tmp_path` (do not write to gitignored `data/`).
- [x] 6.3 Test scenario: as-of correctness — sim-time at `t2` reflects rows `t1`+`t2` only, NOT `t3`.
- [x] 6.4 Test scenario: rows with `timestamp < replay_start_ms` are dropped (cold open); row with `timestamp == replay_start_ms` is kept.
- [x] 6.5 Test scenario: empty net-position data → all `net_*` keys publish `None` for the full run.
- [x] 6.6 Test scenario: determinism — two identical runs produce bit-identical `net_*` outputs.
- [x] 6.7 Test scenario: cursor integrity — no row is drained twice, no reached row is left undrained.
- [x] 6.8 Verify existing `backend_nautilus/tests/test_net_positions_parity.py` still passes with `seed_events()` retained for standalone parity use.

## Phase 7: Documentation

- [x] 7.1 Document the Cribado cache rebuild implication (parquet feed change drifts `code_hash`; `actor_plan_hash` unchanged) in the relevant Nautilus docs (e.g. `docs/NAUTILUS_BACKTESTER_USAGE.md` or `docs/NAUTILUS_STATUS.md`).
- [x] 7.2 Document the ~30-day retention limitation of the top-trader position-ratio endpoint alongside the existing OI retention note.
