# Tasks: port-lote-2-bars-and-oi — Fase 2 Lote 2 (OHLCV + BarStats + OITracker)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | 1 000–1 300 |
| 400-line budget risk | High |
| Chained PRs recommended | No |
| Suggested split | Single PR with size:exception (cohesive lote — all 4 components coupled via OILookup) |
| Delivery strategy | single-pr |
| Chain strategy | size-exception |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: size-exception
400-line budget risk: High

> **size:exception accepted** — 3 Actors + OILookup helper + 3 calculator copies + 4 test files form
> a cohesive, dependency-locked lote. Splitting mid-lote would leave OILookup unverified while
> BarStatsActor and OITrackerActor (which depend on it) remain unimplemented.

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Phases A–E together | PR 1 | single-pr, size:exception — all 4 components |

---

## Apply Instructions (MANDATORY for sdd-apply)

**Engram checkpoint protocol**: save `apply-progress` to engram (`topic_key: sdd/port-lote-2-bars-and-oi/apply-progress`, project: `rtb-flow-v1.0`) **after each Phase completes** (A, B, C, D, E). Prior credit-limit interruptions on Lote 1 make per-phase checkpoints mandatory for safe resume. On each save, MERGE with any prior apply-progress content (read existing → append → save); do NOT overwrite.

**Read-only guard**: `C:\Users\ramir\Desktop\RTB-Flow-v1.0\backend\` MUST show zero diff at all times. All writes go to `C:\Users\ramir\Desktop\RTB-Flow-nautilus\backend_nautilus\`.

**OI parity reference rule (NON-NEGOTIABLE)**: OI-dependent parity tests MUST compare against the OLD CALCULATOR (BarStatsCalculator / OITracker from master) driven with the SAME OILookup injection — NOT the master backtester. The master backtester never feeds OITracker (oi_change is degenerately 0.0 in backtest). Validating against the master backtester would validate a bug. Every OI parity test MUST include a comment: `# Reference: old calc + OILookup injection (NOT master backtester — see design NFR note)`.

**Worktree layout** (all paths absolute, starts with worktree):
```
C:\Users\ramir\Desktop\RTB-Flow-nautilus\backend_nautilus\
  data\
    __init__.py                    (ensure exists)
    oi_lookup.py                   (NEW — Phase A)
  indicators\
    general\
      __init__.py                  (ensure exists)
      ohlcv.py                     (NEW — verbatim copy, Phase B)
      bar_stats.py                 (NEW — verbatim copy, Phase D)
      open_interest.py             (NEW — verbatim copy, Phase C)
      ohlcv_actor.py               (NEW — Phase B)
      oi_tracker_actor.py          (NEW — Phase C)
      bar_stats_actor.py           (NEW — Phase D)
  tests\
    test_oi_lookup.py              (NEW — Phase A)
    test_ohlcv_parity.py           (NEW — Phase B)
    test_oi_tracker_parity.py      (NEW — Phase C)
    test_bar_stats_parity.py       (NEW — Phase D)
```

**Phase A must be GREEN before starting B, C, or D** — all three depend on OILookup.

---

## Phase A — OILookup Helper (foundation; gates B, C, D)

**Gate**: `test_oi_lookup.py` fully GREEN before any Phase B/C/D task begins.

- [x] A.1 Create `backend_nautilus/data/__init__.py` (empty, ensure package exists); create `backend_nautilus/data/oi_lookup.py` with class `OILookup`
  - `__init__(self, data_dir: str | Path)`: build `self.map: dict[int, float]` by reading all `*.parquet` files under `data_dir/oi_history/` sorted lexicographically, iterating `df.itertuples(index=False)`, mapping `int(row.timestamp) → float(row.sum_open_interest)`, per-file `try/except pass`; exactly mirrors `replay.py` lines 731–739
  - `get(self, period_start_ms: int) -> float`: compute `snap_ms = (period_start_ms // 300_000) * 300_000`; return `self.map.get(snap_ms, 0.0)`; exactly mirrors `replay.py::_get_oi_for_period` lines 1391–1392
  - If `oi_history/` missing or empty: `self.map = {}`; all `get()` calls return `0.0`
  - ~40 LOC

- [x] A.2 Create `backend_nautilus/tests/test_oi_lookup.py`
  - `test_map_equals_replay_construction`: build `OILookup(data_dir)` and inline replica of replay.py dict-build over same parquet files; assert `oi_lookup.map == inline_dict` (exact dict equality — NFR-6 / SCEN-OI-6)
  - `test_5m_snapping_floor`: call `get()` with `period_start_ms` that is NOT on a 5-min boundary; assert result equals value at floored 5-min key (not rounded); assert no KeyError
  - `test_miss_returns_zero`: call `get()` with a ts that has no entry in map; assert returns `0.0`, not None, not exception (SCEN-OI-3)
  - `test_empty_dir_no_crash`: construct `OILookup` with non-existent `oi_history/`; assert `map == {}`; assert `get(any_ts) == 0.0` (FR-OI-L-3)
  - `test_empty_parquet_no_crash`: construct `OILookup` with 0-row parquet; assert no crash; map contributes nothing
  - Run `pytest backend_nautilus/tests/test_oi_lookup.py -v` — all GREEN before Phase B/C/D
  - ~60 LOC

**Engram checkpoint after Phase A** (`topic_key: sdd/port-lote-2-bars-and-oi/apply-progress`).

---

## Phase B — OHLCVActor (simplest; no OI dependency beyond import path)

- [x] B.1 Copy `backend/indicators/general/ohlcv.py` from master verbatim to `backend_nautilus/indicators/general/ohlcv.py`
  - Header comment: `# Copied verbatim from master backend/indicators/general/ohlcv.py — source_hash: <sha256 first 12>`
  - Only permitted edit: replace `from backend.config import TIMEFRAMES` with local dict literal `TIMEFRAMES = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}` if present
  - Verify: `from backend_nautilus.indicators.general.ohlcv import OHLCVCalculator` imports cleanly
  - ~0 LOC changed in logic

- [x] B.2 Create `backend_nautilus/indicators/general/ohlcv_actor.py` — `OHLCVActor(BaseAccumulatorActor)`
  - `__init__(self, registry, data_dir, ...)`: call `super().__init__(registry, data_dir)`; instantiate `OHLCVCalculator`; init `_bar_types` for 5 TFs
  - `on_start()`: build bar types, subscribe trade ticks + bars; no warmup needed (pure tick — `_seed_all` no-op)
  - `on_trade_tick(tick)`: build trade dict `{timestamp: tick.ts_event // 1_000_000, price: float(tick.price), quantity: float(tick.size)}`; call `_ohlcv_calc.update(trade)` (FR-OH-1); publish all 30 keys via RegistryAdapter + `publish_data` (FR-OH-3)
  - `on_bar(bar)`: no-op (bar finalization is tick-driven via `_period_start_ms` in calculator — no extra on_bar logic needed)
  - `get_history(tf) -> list[dict]`: proxy to `_ohlcv_calc.get_history(tf)` (FR-OH-4)
  - `on_period_close(tf) -> dict | None`: return last closed bar dict or None (FR-OH-4)
  - Keys published: `ohlcv_{tf}_{open,high,low,close,volume,current}` for all 5 TFs = 30 keys (FR-OH-3)
  - ~90 LOC

- [x] B.3 Create `backend_nautilus/tests/test_ohlcv_parity.py`
  - `test_synthetic_byte_exact`: `_gen_trades(5000, seed=1337)` through OHLCVActor + master `OHLCVCalculator`; assert all 30 published keys diff == 0.0 (NFR-1 / SCEN-OH-1)
  - `test_real_day_parity`: any available aggTrades date; compare all 30 registry keys post-15:00 UTC; max abs diff < 1e-9 (NFR-2 / SCEN-OH-2)
  - `test_bar_boundary`: feed trades crossing exactly one 5m boundary; assert `get_history("5m")` has len==1 after close; assert new bar open == price of first tick after boundary (SCEN-OH-3)
  - `test_zero_quantity_trade`: feed trade with quantity=0.0; assert trade_count increments; assert volume unchanged; no crash (SCEN-OH-4)
  - `test_first_tick_inits_all_tfs`: before any tick all bars are None; after first tick all 5 TFs have non-None current bar (SCEN-OH-5)
  - `test_multi_tf_boundary`: feed a tick that simultaneously closes both 5m and 15m bars; assert both TFs independently close and open; no crash
  - Run all tests — GREEN before Phase C/D can proceed
  - ~100 LOC

**Engram checkpoint after Phase B** (`topic_key: sdd/port-lote-2-bars-and-oi/apply-progress`).

---

## Phase C — OITrackerActor (standalone; depends on Phase A OILookup)

- [x] C.1 Copy `backend/indicators/general/open_interest.py` from master verbatim to `backend_nautilus/indicators/general/open_interest.py`
  - Header comment: `# Copied verbatim from master backend/indicators/general/open_interest.py — source_hash: <sha256 first 12>`
  - Only permitted edit: replace `from backend.config import TIMEFRAMES` with local dict literal if present
  - Verify: `from backend_nautilus.indicators.general.open_interest import OITracker` imports cleanly
  - ~0 LOC changed in logic

- [x] C.2 Create `backend_nautilus/indicators/general/oi_tracker_actor.py` — `OITrackerActor(Actor)` (NOT BaseAccumulatorActor)
  - `__init__(self, registry, data_dir, date_from: str, ...)`: store `_oi_lookup = OILookup(data_dir)`; instantiate `OITracker`; store `_date_from_ms`; init `_last_period_ms = None`
  - `on_start()`: prefeed `OITracker` deques from OILookup for 7 days before `date_from`: iterate all OILookup.map entries with `ts_ms < date_from_ms` in ascending order; inject into `_tracker._history_week` (deque maxlen=336), `_history_long` (deque maxlen=48, entries as `{"oi_current": round(oi, 4), "timestamp": ts_ms}`), `_history_short` (deque maxlen=30); set `_tracker._last_long_sample_ts_ms` and `_tracker._last_week_feed_ts_ms` to last injected ts (FR-OI-1); Option A: manipulate calc deques inline (open_interest.py stays verbatim — no new method added)
  - subscribe trade ticks only (5m cadence via tick timestamps, not Nautilus bars)
  - `on_trade_tick(tick)`: compute `period_start_ms = (tick.ts_event // 1_000_000 // 300_000) * 300_000`; if `period_start_ms != _last_period_ms`: lookup `oi = _oi_lookup.get(period_start_ms)`; push OI snapshot into tracker; update `_last_period_ms`; publish all 12 flat keys via RegistryAdapter + `publish_data` (FR-OI-3)
  - Keys: `oi_current`, `oi_trend_1h`, `oi_trend_4h`, `oi_change_1h_pct`, `oi_change_4h_pct`, `oi_change_day_pct`, `oi_high_24h`, `oi_low_24h`, `oi_percentile_24h`, `oi_percentile_week`, `oi_divergence` (dict), `oi_flush` (dict) (FR-OI-3)
  - ~110 LOC

- [x] C.3 Create `backend_nautilus/tests/test_oi_tracker_parity.py`
  - Comment header on every OI-dependent assertion: `# Reference: old calc + OILookup injection (NOT master backtester — see design NFR note)`
  - `test_deque_state_after_seed_2026_02_13`: construct OITrackerActor with `date_from="2026-02-13"`; assert `_tracker._history_week` deque contents match OILookup map entries for 7d before date (SCEN-OI-1 / FR-OI-1)
  - `test_real_day_parity_2026_02_13`: replay aggTrades for 2026-02-13; compare all 12 published keys at each 5m boundary vs OILookup-fed OITracker reference; max abs diff < 1e-9 (NFR-5 / SCEN-OI-2)
  - `test_real_day_parity_2026_03_10`: same for 2026-03-10; assert identical gate (SCEN-OI-2)
  - `test_oi_miss_returns_zero`: feed tick at ts with no OI parquet entry; assert `oi_current` published is `0.0`, no KeyError, no None (SCEN-OI-3)
  - `test_5m_snapping_floor`: feed tick at ts NOT on 5m boundary; assert OILookup snaps to floor, not round (SCEN-OI-4)
  - `test_first_tick_before_oi_sample`: empty OILookup; first tick; assert `oi_current == 0.0`; no crash (SCEN-OI-5)
  - `test_percentile_week_none_if_under_10`: seed < 10 samples; assert `oi_percentile_week == None` (SCEN-OI-7)
  - `test_trend_flat_if_under_10_entries`: < 10 entries in short history; assert `oi_trend_1h == "flat"` (SCEN-OI-8)
  - Run all tests — GREEN before Phase E
  - ~130 LOC

**Engram checkpoint after Phase C** (`topic_key: sdd/port-lote-2-bars-and-oi/apply-progress`).

---

## Phase D — BarStatsActor (most complex; depends on Phase A OILookup)

- [x] D.1 Copy `backend/indicators/general/bar_stats.py` from master verbatim to `backend_nautilus/indicators/general/bar_stats.py`
  - Header comment: `# Copied verbatim from master backend/indicators/general/bar_stats.py — source_hash: <sha256 first 12>`
  - Only permitted edit: replace `from backend.config import TIMEFRAMES` with local dict literal if present
  - Verify: `from backend_nautilus.indicators.general.bar_stats import BarStatsCalculator` imports cleanly
  - Constants present in calculator: `LOOKBACK={5m:288, 15m:96, 1h:24, 4h:6, 1D:14}`, `MAXLEN={5m:300, 15m:100, 1h:30, 4h:10, 1D:20}`, `MIN_STDDEV={5m:144, 15m:48, 1h:12, 4h:3, 1D:7}`
  - ~0 LOC changed in logic

- [x] D.2 Create `backend_nautilus/indicators/general/bar_stats_actor.py` — `BarStatsActor(BaseAccumulatorActor)`
  - `__init__(self, registry, data_dir, ...)`: call `super().__init__(registry, data_dir)`; `self._oi_lookup = OILookup(data_dir)`; instantiate `BarStatsCalculator`; init `_bar_types` for 5 TFs; init `_last_period_ms: dict[str, int]` per TF
  - `on_start()`: build bar types, subscribe trade ticks + bars; no warmup (pure tick — stats fill by replay; assertions start after MIN_STDDEV bars)
  - `on_trade_tick(tick)`: detect bar boundary per TF (`period_start_ms` advance); if bar closes for any TF — **BEFORE** finalizing: call `_bar_stats_calc.update_oi(self._oi_lookup.get(closing_period_start_ms))` (FR-BS-2 / SCEN-BS-4); then proceed with tick accumulation via `_bar_stats_calc.update_trade(trade)` where trade contains `is_buyer_maker = tick.aggressor_side == AggressorSide.SELLER` (FR-BS-1); publish all 45 keys via RegistryAdapter + `publish_data` (FR-BS-3)
  - Keys: `bar_stats_{tf}_{current,last,avg_volume,avg_delta,avg_oi_change,volume_stddev,delta_stddev,vol_vs_avg_pct,delta_vs_avg_pct}` for all 5 TFs = 45 keys (FR-BS-3)
  - Must NOT call `time.time()` or `datetime.now()` anywhere (NFR-9)
  - ~130 LOC

- [x] D.3 Create `backend_nautilus/tests/test_bar_stats_parity.py`
  - Comment header on every OI-dependent assertion: `# Reference: old calc + OILookup injection (NOT master backtester — see design NFR note)`
  - `test_synthetic_byte_exact_tick_metrics`: `_gen_trades(5000, seed=1337)` through BarStatsActor + master `BarStatsCalculator` with same deterministic OI injection sequence; assert all 45 keys diff == 0.0 (NFR-3 / SCEN-BS-1)
  - `test_pre_2026_02_13_oi_change_none`: replay any date before 2026-02-13 (no OI parquet); assert `bar_stats_{tf}_avg_oi_change == None` in both actor and OILookup-fed reference (SCEN-BS-2 / FR-BS-5)
  - `test_real_day_parity_gte_2026_02_13`: replay 2026-02-13 aggTrades; compare all 45 keys post-MIN_STDDEV bars; max abs diff < 1e-9 for tick metrics; avg_oi_change diff < 1e-9 vs OILookup-fed reference (NFR-4 / SCEN-BS-3)
  - `test_oi_injection_ordering`: mock `BarStatsCalculator.update_oi` and `BarStatsCalculator.update_trade` to record call order; feed tick crossing bar boundary; assert `update_oi` is called BEFORE `update_trade` in same tick's bar-close handler (SCEN-BS-4 / FR-BS-2)
  - `test_stddev_none_below_min_stddev`: feed < MIN_STDDEV[5m] bars; assert `bar_stats_5m_volume_stddev == None`, `bar_stats_5m_vol_vs_avg_pct == None` (SCEN-BS-5)
  - `test_stddev_transitions_at_min_stddev`: feed exactly MIN_STDDEV[5m] bars; assert stddev transitions from None to non-None (SCEN-BS-6)
  - `test_zero_trade_bar_closes_cleanly`: force a bar close with 0 trades accumulated; assert no exception; `bar_stats_{tf}_last` is a dict (SCEN-BS-7)
  - `test_avg_oi_change_none_without_oi_data`: empty OILookup; assert `avg_oi_change == None` after several bars (SCEN-BS-8)
  - `test_no_wall_clock`: monkeypatch `time.time` to raise AssertionError; replay 36h slice; assert no exception raised during any `on_trade_tick` (NFR-9)
  - Run all tests — GREEN before Phase E
  - ~160 LOC

**Engram checkpoint after Phase D** (`topic_key: sdd/port-lote-2-bars-and-oi/apply-progress`).

---

## Phase E — Closeout

- [x] E.1 Verify master worktree clean: `git -C C:\Users\ramir\Desktop\RTB-Flow-v1.0 diff -- backend/` MUST be empty (NFR-7)
  - If any diff found: revert unintended changes before proceeding

- [x] E.2 Full test suite: `pytest backend_nautilus/tests/ -v`
  - All test files (test_oi_lookup, test_ohlcv_parity, test_oi_tracker_parity, test_bar_stats_parity + any pre-existing from Lote 1) MUST be GREEN
  - Capture total pass count; record in apply-progress

- [x] E.3 Performance gate (NFR-8): single-Actor 1-day backtest < 5s wall-time for each of the 3 Actors
  - Add `test_perf_one_day` in each parity file (or separate `test_perf_lote2.py`)
  - If any Actor > 5s: escalate before merging (do NOT optimize silently)

- [x] E.4 Update `openspec/changes/port-lote-2-bars-and-oi/tasks.md` checkboxes to reflect completion status

**Final Engram apply-progress save after Phase E** (status: complete, all tests GREEN, perf gate passed).

---

## Key Invariants (apply MUST enforce)

| # | Rule | Verified by |
|---|------|-------------|
| I-1 | OI parity reference = old calc + OILookup injection, NOT master backtester | test comment + assertion structure |
| I-2 | `update_oi()` called BEFORE `update_trade()` at bar close in BarStatsActor | `test_oi_injection_ordering` |
| I-3 | OILookup.map equals replay.py dict byte-for-byte | `test_map_equals_replay_construction` |
| I-4 | 5m snapping is floor, not round | `test_5m_snapping_floor` |
| I-5 | avg_oi_change == None before 2026-02-13 in BOTH actor and reference | `test_pre_2026_02_13_oi_change_none` |
| I-6 | OITrackerActor is standalone Actor (NOT BaseAccumulatorActor) | code structure |
| I-7 | BarStatsActor MUST NOT call time.time() / datetime.now() | `test_no_wall_clock` |
| I-8 | `publish_data(snapshot)` + RegistryAdapter called on every tick (OHLCV/BarStats) or 5m boundary (OITracker) | parity tests catch if missing |
| I-9 | Zero changes to `C:\Users\ramir\Desktop\RTB-Flow-v1.0\backend\` | E.1 git diff gate |
| I-10 | Phase A GREEN before B/C/D start | explicit gate in apply instructions |
