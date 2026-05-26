# Tasks: port-lote-1-accumulators — Fase 2 Lote 1 (4 Accumulator Actors)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | 1 200–1 500 |
| 400-line budget risk | High |
| Chained PRs recommended | No |
| Suggested split | Single PR with size:exception (cohesive port lote) |
| Delivery strategy | single-pr |
| Chain strategy | size-exception |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: size-exception
400-line budget risk: High

> **size:exception approved** — this batch is a cohesive, lote-bounded port of 4 calculator-to-Actor
> conversions + shared base + 3 CVD carry-forward fixes. Splitting mid-lote would leave the
> RegistryAdapter wiring and parity tests in an inconsistent state across PRs.

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Phase A–E all together | PR 1 | single-pr with size:exception |

---

## Apply Instructions (MANDATORY for sdd-apply)

**Engram checkpoint protocol**: save `apply-progress` to engram (`topic_key: sdd/port-lote-1-accumulators/apply-progress`) **after each full indicator completes** (not every 2-3 tasks). Checkpoints after: Phase A done, Phase B done, Phase C done, Phase D done, Phase E done.  
Two prior credit-limit interruptions in Fase 1 make per-indicator granularity mandatory for safe resume.

**Read-only guard**: `C:\Users\ramir\Desktop\RTB-Flow-v1.0\backend\` MUST show zero diff at all times.  
All writes go to `C:\Users\ramir\Desktop\RTB-Flow-nautilus\backend_nautilus\`.

**Worktree layout**:
```
C:\Users\ramir\Desktop\RTB-Flow-nautilus\backend_nautilus\
  indicators\
    orderflow\
      cvd.py              (already exists — verbatim copy from master)
      cvd_actor.py        (already exists — Fase 1)
      delta.py            (NEW — verbatim copy)
      delta_actor.py      (NEW)
      aggressive.py       (NEW — verbatim copy, ZERO edits)
      aggressive_actor.py (NEW)
    general\
      __init__.py         (NEW or ensure exists)
      volume_analyzer.py  (NEW — verbatim copy)
      trade_activity.py   (NEW — verbatim copy)
      general_accumulators_actor.py (NEW)
    base_accumulator_actor.py (NEW)
  tests\
    test_cvd_parity.py    (existing — update for carry-forward W1)
    test_delta_parity.py  (NEW)
    test_aggressive_parity.py (NEW)
    test_general_accumulators_parity.py (NEW)
```

---

## Phase A — Base Class + CVD Carry-Forward Fixes

**Gate**: all existing tests in `backend_nautilus/tests/` MUST remain GREEN after every task.

- [ ] A.1 Create `backend_nautilus/indicators/base_accumulator_actor.py`
  - Class `BaseAccumulatorActor(Actor)` with:
    - `__init__(self, registry, data_dir, strict_warmup=False)` — stores `_registry`, `_data_dir = Path(data_dir)`, `_strict_warmup`
    - `_load_klines_df(klines_dir) -> pd.DataFrame | None` — glob parquet, concat+sort, return df or None on error/missing (graceful)
    - `_resample_to_tf(df, tf, sum_cols, last_cols) -> list[dict]` — groups 1m rows by TF boundary; sums `sum_cols`, takes last of `last_cols`; returns list of row-dicts
    - `_make_bar_type(instrument_id, tf) -> BarType` — extracted from cvd_actor helpers
    - `_bar_type_to_tf(bar_type) -> str | None` — extracted from cvd_actor helpers
    - `_cross_day_check(tick_ts_ns) -> bool` — returns True if UTC day changed vs `_last_date`, updates `_last_date`
    - `_opt_daily_reset(tick_ts_ns, reset_fn)` — calls `_cross_day_check`; if True calls `reset_fn()`
  - Does NOT define `on_start`, `on_trade_tick`, `on_bar` (those stay per-Actor)
  - ~70 LOC

- [ ] A.2 Refactor `CVDActor` to inherit `BaseAccumulatorActor`
  - Remove duplicated `_data_dir`, `_last_date`, `_make_bar_type`, `_bar_type_to_tf` helpers
  - Add `publish_data(CVDSnapshot(...))` call inside `on_bar` after `_registry.set_snapshot` (FR-CF-1)
  - Inject `data_dir` via `__init__` param (already present; verify no hardcoded path leaks) (FR-CF-2)
  - Run `pytest backend_nautilus/tests/test_cvd_parity.py` — MUST be all GREEN before proceeding
  - ~40 LOC changed

- [ ] A.3 Update `test_cvd_parity.py` — assert `cvd_history_{tf}` element-by-element (FR-CF-3)
  - In `test_synthetic_parity` and `test_real_day_parity`: after comparing numeric keys, also compare each element of `cvd_history_5m` and `cvd_history_1h` (timestamp + cvd_value + price) vs master's `_history` deque
  - Run parity tests — GREEN required before Phase B
  - ~25 LOC added

**Engram checkpoint after Phase A.**

---

## Phase B — DeltaActor

- [ ] B.1 Copy `backend/indicators/orderflow/delta.py` from master verbatim
  - Destination: `backend_nautilus/indicators/orderflow/delta.py`
  - Header comment: `# Copied verbatim from master backend/indicators/orderflow/delta.py — source_hash: <sha256 first 12>`
  - Only edit: replace `from backend.config import TIMEFRAMES` with local `TIMEFRAMES` dict literal (same 5 keys, same values)
  - Verify `from backend_nautilus.indicators.orderflow.delta import DeltaCalculator` imports cleanly
  - ~0 LOC changed in logic

- [ ] B.2 Create `backend_nautilus/indicators/orderflow/delta_actor.py` — `DeltaActor(BaseAccumulatorActor)`
  - `__init__`: call `super().__init__(registry, data_dir, strict_warmup)`; instantiate `DeltaCalculator`; init `_is_warmed_up`, `_bar_types`
  - `on_start`: build bar types for 5 TFs, subscribe trade ticks + bars, call `_seed_all_from_parquet()`
  - `_seed_all_from_parquet()`: use `BaseAccumulatorActor._load_klines_df` + `_resample_to_tf(df, tf, sum_cols=["volume","taker_buy_volume"], last_cols=["close","open_time"])`; call `_delta_calc.seed_from_klines(tf, klines)`
  - `on_trade_tick(tick)`: call `_opt_daily_reset(tick.ts_event, self._delta_calc.reset_daily)`; build trade dict with `timestamp = tick.ts_event // 1_000_000` (sim-time ms); call `_delta_calc.add_trade(trade_dict)`
  - `on_bar(bar)`: resolve tf; call `close_period`; call `get_all_indicators(tf)`; build `DeltaSnapshot` dataclass; call `publish_data(snapshot)` + `_registry.set_snapshot(tf, snapshot)`
  - `DeltaSnapshot` dataclass: 13 fields matching FR-DA-2 key list; `delta_ratio_{tf}` field typed `float | None`
  - ~130 LOC

- [ ] B.3 Create `backend_nautilus/tests/test_delta_parity.py`
  - `test_polarity_smoke`: 4 trades (alternating buy/sell), verify `delta_5m` sign and magnitude
  - `test_synthetic_byte_exact`: `_gen_trades(5000, seed=1337)` through DeltaActor + master DeltaCalculator; assert every key diff == 0.0 (byte-exact)
  - `test_real_day_parity`: 2026-03-10 aggTrades; warmup from parquet; compare all 65 registry keys post-15:00 UTC; max abs diff < 1e-9
  - `test_history_field`: assert `delta_history_5m` list matches master `_history["5m"]` element-wise (timestamp + values)
  - `test_daily_reset`: feed trades crossing 23:59:59→00:00:01 UTC; assert `_delta_calc._session_delta[tf]` resets to 0.0; assert `_history[tf]` NOT cleared
  - `test_delta_ratio_none`: buy_vol > 0, sell_vol == 0; assert published `delta_ratio_5m` is None
  - Run all tests — GREEN before Phase C
  - ~120 LOC

**Engram checkpoint after Phase B.**

---

## Phase C — AggressiveOrderTrackerActor (wall-clock critical)

- [ ] C.1 Copy `backend/indicators/orderflow/aggressive.py` from master verbatim
  - Destination: `backend_nautilus/indicators/orderflow/aggressive.py`
  - ZERO edits to logic — source file uses no `backend.config` import; no replacements needed
  - Header comment: `# Copied verbatim from master backend/indicators/orderflow/aggressive.py — source_hash: <sha256 first 12>`
  - Verify import: `from backend_nautilus.indicators.orderflow.aggressive import AggressiveOrderTracker`
  - ~0 LOC changed in logic

- [ ] C.2 Create `backend_nautilus/indicators/orderflow/aggressive_actor.py` — `AggressiveOrderTrackerActor(Actor)` (NO BaseAccumulatorActor)
  - `__init__`: instantiate `AggressiveOrderTracker`; init `_bar_types` for 5m/15m/1h only
  - `on_start`: subscribe trade ticks + bars for 5m, 15m, 1h bar types only
  - `on_trade_tick(tick)`: build trade dict with `trade["timestamp"] = tick.ts_event // 1_000_000` (sim-time ms — CRITICAL: feeds burst-window calculation); call `_tracker.add_trade(trade_dict, now_ts_s=tick.ts_event / 1e9)`
  - `on_bar(bar)`: resolve tf (5m/15m/1h only); `now_ts_s = bar.ts_event / 1e9`; call `_tracker.snapshot_rolling_window(tf, now_ts_s=now_ts_s)`; call `_tracker.get_all_indicators(now_ts_s=now_ts_s)`; build `AggressiveSnapshot`; call `publish_data(snapshot)` + `_registry.set_snapshot(tf, snapshot)`
  - `AggressiveSnapshot` dataclass: 17 flat fields matching FR-AG-3 key list
  - NO `_seed_all_from_parquet` (no warmup — no klines needed)
  - ~110 LOC

- [ ] C.3 Create `backend_nautilus/tests/test_aggressive_parity.py`
  - `test_threshold_boundary`: qty=0.1 → whale only; qty=0.01 → large only; qty=0.009 → no bucket
  - `test_synthetic_parity`: `_gen_trades(5000, seed=1337)` through AggressiveOrderTrackerActor + master AggressiveOrderTracker; assert every key diff == 0.0
  - `test_real_day_parity`: 2026-03-10 aggTrades; compare all 17 registry keys post-15:00 UTC; max abs diff < 1e-9
  - `test_wall_clock_leak` **(HARD GATE)**: monkeypatch `time.time` to `lambda: (_ for _ in ()).throw(AssertionError("wall-clock leak"))` (or `pytest.raises`-style); replay ≥36h slice spanning 2026-03-10 UTC 00:00 day boundary; assert NO AssertionError raised during any `on_trade_tick` or `on_bar` call
  - `test_aggressive_recent_list_parity`: assert `aggressive_recent_list` element-wise vs master after 200 trades
  - Run all tests including `test_wall_clock_leak` — GREEN required before Phase D
  - ~130 LOC

**Engram checkpoint after Phase C.**

---

## Phase D — GeneralAccumulatorsActor

- [ ] D.1 Copy `backend/indicators/general/volume_analyzer.py` and `trade_activity.py` from master verbatim
  - Destinations: `backend_nautilus/indicators/general/volume_analyzer.py` and `trade_activity.py`
  - Header comment on each: `# Copied verbatim from master — source_hash: <sha256 first 12>`
  - Only edit: replace `from backend.config import TIMEFRAMES` with local dict literal if present
  - Ensure `backend_nautilus/indicators/general/__init__.py` exists (create if missing)
  - Verify imports for both calculators
  - ~0 LOC changed in logic

- [ ] D.2 Create `backend_nautilus/indicators/general/general_accumulators_actor.py` — `GeneralAccumulatorsActor(BaseAccumulatorActor)`
  - `__init__`: call `super().__init__`; instantiate `VolumeAnalyzer` + `TradeActivityAnalyzer`; init `_trade_counts: dict[str, int]` per TF; init `_bar_types`
  - `on_start`: build bar types for all 5 TFs; subscribe trade ticks + bars; call `_seed_all_from_parquet()`
  - `_seed_all_from_parquet()`: one parquet read; resample with `sum_cols=["volume","num_trades"]`, `last_cols=["close","open_time"]`; seed `VolumeAnalyzer` (volume col) THEN `TradeActivityAnalyzer` (num_trades col) from same df
  - `on_trade_tick(tick)`: increment `_trade_counts[tf] += 1` for all 5 TFs (no calculator call per tick — volume uses bar.volume only)
  - `on_bar(bar)`: resolve tf; **Volume FIRST** — call `_vol_analyzer.update_bar(tf, float(bar.volume))`; extract `vol_pct = registry.get(f"volume_{tf}_percentile")`; **TradeActivity SECOND** — call `_trade_analyzer.update_bar(tf, self._trade_counts[tf], volume_percentile=vol_pct)`; reset `_trade_counts[tf] = 0`; build `VolumeSnapshot` + `TradesSnapshot`; publish both via `publish_data` + `_registry.set_snapshot`
  - `VolumeSnapshot` + `TradesSnapshot` dataclasses: fields matching FR-GA-1 and FR-GA-2 key lists (11 and 9 per TF)
  - ~140 LOC

- [ ] D.3 Create `backend_nautilus/tests/test_general_accumulators_parity.py`
  - `test_volume_synthetic_parity`: `_gen_bars(1000, seed=42)` through GeneralAccumulatorsActor + master VolumeAnalyzer; assert all 11 volume keys byte-exact
  - `test_trades_synthetic_parity`: same setup; assert all 9 trade keys byte-exact
  - `test_real_day_parity_volume`: 2026-03-10; compare all 55 volume registry keys post-15:00 UTC; max abs diff < 1e-9
  - `test_real_day_parity_trades`: 2026-03-10; compare all 45 trades registry keys post-15:00 UTC; max abs diff < 1e-9
  - `test_vol_divergence_wired`: feed bars with volume_5m_percentile=72; assert `trades_5m_vol_divergence` is not None (string)
  - `test_vol_divergence_before_warmup`: percentile=None scenario; assert `trades_5m_vol_divergence` is None (no crash)
  - `test_ordering_invariant`: mock `_vol_analyzer.update_bar` to record call order vs `_trade_analyzer.update_bar`; assert volume called first in every `on_bar`
  - `test_zero_trades_bar`: on_bar with 0 trades in TF; assert `trades_5m == 0` published; no exception
  - `test_warmup_seed_count`: 1440 seeded rows for 15m; first live bar → `volume_15m_percentile` is not None
  - `test_under_min_entries`: < MIN_ENTRIES bars seeded for 5m; stat keys are None; `volume_5m` raw value not None
  - Run all tests — GREEN before Phase E
  - ~160 LOC

**Engram checkpoint after Phase D.**

---

## Phase E — Closeout

- [ ] E.1 Verify master worktree clean: `git diff master -- backend/` MUST be empty (NFR-3)
  - If any diff found: revert unintended changes before proceeding

- [ ] E.2 Full test suite run: `pytest backend_nautilus/tests/ -v`
  - All 6+ test files (test_cvd_parity, test_delta_parity, test_aggressive_parity, test_general_accumulators_parity + any pre-existing) MUST be GREEN
  - Capture pass count; record in apply-progress

- [ ] E.3 Performance gate (NFR-5): verify single-Actor 1-day backtest < 5s wall-time for each Actor
  - Use `test_perf_one_day` pattern from test_cvd_parity.py as reference template
  - If any Actor > 5s: escalate before merging (do NOT optimize silently)

- [ ] E.4 Update `openspec/changes/port-lote-1-accumulators/tasks.md` checkboxes to reflect completion status

**Final Engram apply-progress save after Phase E (status: complete).**

---

## Key Invariants (apply MUST enforce)

| # | Rule | Verified by |
|---|------|-------------|
| I-1 | `trade["timestamp"] = tick.ts_event // 1_000_000` (sim-time ms) in AggressiveActor | `test_wall_clock_leak` |
| I-2 | Volume.update_bar BEFORE TradeActivity.update_bar in every on_bar | `test_ordering_invariant` |
| I-3 | BaseAccumulatorActor refactor leaves CVDActor parity unchanged | `test_cvd_parity.py` GREEN |
| I-4 | `delta_history_{tf}` NOT cleared on daily reset | `test_daily_reset` |
| I-5 | `delta_ratio_{tf}` → None when sell_vol == 0 | `test_delta_ratio_none` |
| I-6 | `publish_data(snapshot)` called on every bar close (all Actors) | parity tests catch if missing |
| I-7 | Zero changes to `C:\Users\ramir\Desktop\RTB-Flow-v1.0\backend\` | E.1 git diff gate |
