# Tasks: port-lote-4a-vwap-pricelevels-footprint — Fase 2 Lote 4a (VWAP + PriceLevels + Footprint)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | 1 200–1 500 |
| 400-line budget risk | High |
| Chained PRs recommended | No |
| Suggested split | Single PR with size:exception (cohesive lote boundary) |
| Delivery strategy | single-pr |
| Chain strategy | size-exception |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: size-exception
400-line budget risk: High

> **size:exception approved** — cohesive lote-bounded port: shared klines helper + 3 calculator
> copies + 3 Actors + 4 test files. Splitting mid-lote leaves seed parity (R1) and Actor publish
> contracts in inconsistent state across PRs.

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Phase A–E all together | PR 1 | single-pr with size:exception |

---

## Apply Instructions (MANDATORY for sdd-apply)

**Engram checkpoint protocol**: save `apply-progress` to engram
(`topic_key: sdd/port-lote-4a-vwap-pricelevels-footprint/apply-progress`) **after each full
phase completes**. Checkpoints after: Phase A done, Phase B done, Phase C done, Phase D done,
Phase E done. Credit-limit resilience — per-phase granularity is MANDATORY for safe resume.

**Read-only guard**: `C:\Users\ramir\Desktop\RTB-Flow-v1.0\backend\` MUST show zero diff at all
times. All writes go to `C:\Users\ramir\Desktop\RTB-Flow-nautilus\backend_nautilus\`.

**R1 parity rule (seed)**: BOTH master-calc harness path AND Actor seed from SAME
`aggregate_klines_1d(data_dir, replay_start_ms)` output. Must be explicit in every
seed-dependent test. Phase A (klines_1d) MUST be GREEN before Phases B/C/D start.

**Worktree layout** (new files only):

```
backend_nautilus/data/
  klines_1d.py                    (NEW — shared helper)
backend_nautilus/indicators/general/
  vwap.py                         (verbatim copy — ZERO edits)
  vwap_actor.py                   (NEW)
  price_levels.py                 (verbatim copy — ZERO edits)
  price_levels_actor.py           (NEW)
backend_nautilus/indicators/orderflow/
  footprint.py                    (verbatim copy — 1 import edit: TIMEFRAMES→local dict)
  footprint_actor.py              (NEW)
backend_nautilus/tests/
  test_klines_1d.py               (NEW)
  test_vwap_parity.py             (NEW)
  test_price_levels_parity.py     (NEW)
  test_footprint_parity.py        (NEW)
```

---

## Phase A — Shared klines_1d helper (foundation — gates all seed-dependent phases)

**Gate**: this phase MUST be GREEN before Phase B, C, or D begins. All 3 Actors seed from
`aggregate_klines_1d`. If this is wrong, parity across all 3 Actors is wrong by construction.

- [ ] A.1 Create `backend_nautilus/data/klines_1d.py` — `aggregate_klines_1d(data_dir, replay_start_ms)`.
  - Load all `klines_1m` parquet files from `data_dir` (path: `data/btcusdt/klines_1m/`).
  - Group by UTC day (`open_time // 86_400_000`): `open=first, high=max, low=min, close=last, volume=sum`.
  - `timestamp` field = `day_key * 86_400_000` (day open ms, UTC).
  - Filter: keep only days where `timestamp + 86_400_000 <= replay_start_ms` (I-8: strictly closes before replay start).
  - Return `list[dict]` sorted by `timestamp` ascending.
  - ~60 LOC.

- [ ] A.2 Create `backend_nautilus/tests/test_klines_1d.py`.
  - `test_aggregation_correctness`: synthetic klines_1m (in-memory, no parquet read); feed 3 1m bars for same day; assert `open=first, high=max, low=min, close=last, volume=sum`.
  - `test_i8_boundary`: supply klines spanning replay_start_ms; assert last included day has `timestamp + 86_400_000 <= replay_start_ms`; assert no day at or after boundary is included.
  - `test_empty_range`: no klines before boundary → return `[]` (no crash).
  - `test_sort_order`: multi-day input in random order → output sorted by `timestamp` ascending.
  - Run tests — GREEN before Phase B.
  - ~70 LOC.

**Engram checkpoint after Phase A** (`topic_key: sdd/port-lote-4a-vwap-pricelevels-footprint/apply-progress`).

---

## Phase B — VWAPActor

- [ ] B.1 Copy `backend/indicators/general/vwap.py` from master verbatim.
  - Destination: `backend_nautilus/indicators/general/vwap.py`
  - Header comment: `# Copied verbatim from master — source_hash: <sha256 first 12>`
  - ZERO edits — `vwap.py` has no `backend.config` import (confirmed by design).
  - Verify: `from backend_nautilus.indicators.general.vwap import VWAPMultiPeriod` imports cleanly.

- [ ] B.2 Create `backend_nautilus/indicators/general/vwap_actor.py` — `VWAPActor(Actor)`.
  - `__init__`: instantiate `VWAPMultiPeriod`; init `_last_publish_ms: int = 0`; store `data_dir`, `replay_start_ms`.
  - `on_start`: call `aggregate_klines_1d(data_dir, replay_start_ms)` → `klines`; call `_calc.initialize_from_klines(klines[-365:])`; subscribe TradeTick + 1D BarType.
  - `on_trade_tick(tick)`: `now_ms = tick.ts_event // 1_000_000`; build trade dict (`timestamp=now_ms, price=float(tick.price), quantity=float(tick.size)`); call `_calc.update_trade(trade)`; if `now_ms - _last_publish_ms >= 250`: call `_calc.get_indicators()`; flat-loop `registry.set(k, v)` for all 29 keys; `publish_data(VWAPSnapshot(...))`; `_last_publish_ms = now_ms`.
  - `on_bar(bar)` for 1D: build kline dict from bar OHLCV; call `_calc.on_daily_close(kline)`.
  - `VWAPSnapshot(NautilusData)`: 29 flat fields (4 vwap floats + 4 pct floats + 4 bool/None + 2 str/None + 15 tap/band fields).
  - Wall-clock leak guard: `_calc.update_trade` must always receive `timestamp=now_ms` (never 0 or None), so the `datetime.now()` fallback at vwap.py:192 never fires.
  - ~130 LOC.

- [ ] B.3 Create `backend_nautilus/tests/test_vwap_parity.py`.
  - **R1 note**: both Actor harness and bare `VWAPMultiPeriod` harness call SAME `aggregate_klines_1d` output for seed.
  - `test_synthetic_byte_exact`: `_gen_trades(5000, seed=1337)` + 5 daily bar closes; compare all 29 keys between VWAPActor and bare calc; float keys `round(x, 2)` byte-exact; bools/None exact.
  - `test_real_day_parity`: 2026-03-10 aggTrades; both paths seeded from `aggregate_klines_1d`; compare all 29 keys post-15:00 UTC; float max abs diff `< 1e-9`; bools/None exact.
  - `test_sd_bands`: stream ≥10 trades with spread ≥ $50; assert `vwap_session_1sd_upper > vwap_session > vwap_session_1sd_lower`; assert SD formula: `sd = sqrt(pv2/v - vwap²)`.
  - `test_session_reset_day_boundary`: replay trades spanning 2026-03-10 → 2026-03-11 UTC; assert `_session_pv`, `_session_v`, `_session_pv2` reset to 0.0 on first trade of 2026-03-11.
  - `test_seed_kline_vwap_nonzero`: seed with 30 synthetic daily klines; assert `vwap_1m`, `vwap_6m`, `vwap_1y` all > 0.0 before first replay trade; assert `_session_pv == 0.0` (not seeded).
  - `test_wall_clock_leak` **(HARD GATE)**: monkeypatch `datetime.now` + `time.time` → raises `RuntimeError`; replay ≥36h crossing UTC day boundary; assert NO RuntimeError.
  - Run tests — GREEN before Phase C.
  - ~130 LOC.

**Engram checkpoint after Phase B** (`topic_key: sdd/port-lote-4a-vwap-pricelevels-footprint/apply-progress`).

---

## Phase C — PriceLevelsActor

- [ ] C.1 Copy `backend/indicators/general/price_levels.py` from master verbatim.
  - Destination: `backend_nautilus/indicators/general/price_levels.py`
  - Header comment: `# Copied verbatim from master — source_hash: <sha256 first 12>`
  - ZERO edits — `price_levels.py` has no `backend.config` import (confirmed by design).
  - Verify: `from backend_nautilus.indicators.general.price_levels import PriceLevelTracker` imports cleanly.

- [ ] C.2 Create `backend_nautilus/indicators/general/price_levels_actor.py` — `PriceLevelsActor(Actor)`.
  - `__init__`: instantiate `PriceLevelTracker`; store `data_dir`, `replay_start_ms`; init `_last_publish_ms: int = 0`.
  - `on_start`: call `aggregate_klines_1d(data_dir, replay_start_ms)` → `klines`; seed 4 periods: `annual[-365:]`, `semiannual[-180:]`, `monthly[-30:]`, `weekly[-7:]` via `_calc.initialize_from_klines(period, subset)`; do NOT seed quarterly/daily (I-E); subscribe TradeTick + 5m/15m/1h BarTypes.
  - `on_trade_tick(tick)`: `ts_ms = tick.ts_event // 1_000_000`; `price = float(tick.price)`; call `_calc.update(price, ts_ms)`; if throttle ≥ 250ms: call `_calc._build_indicators()` + `_calc.get_breakout_indicators(ts_ms)`; flat-loop registry.set all 69 keys; `publish_data(PriceLevelsSnapshot(...))`.
  - `on_bar(bar)` for 5m/15m/1h: resolve period set per TF (daily/weekly→5m, monthly→15m, quarterly/semi/annual→1h); call `_calc.on_bar_close(tf, close, high, low, ts_ms)` for each matching period.
  - `PriceLevelsSnapshot(NautilusData)`: 69 flat fields.
  - ~140 LOC.

- [ ] C.3 Create `backend_nautilus/tests/test_price_levels_parity.py`.
  - **R1 note**: both Actor harness and bare `PriceLevelTracker` harness call SAME `aggregate_klines_1d` for their 4-period seed input.
  - `test_synthetic_byte_exact`: `_gen_trades(5000, seed=1337)` + 5m/15m/1h bars; compare all 69 keys; floats byte-exact; bools exact.
  - `test_real_day_parity`: 2026-03-10; both paths seeded from `aggregate_klines_1d`; compare 69 keys post-15:00 UTC; float max abs diff `< 1e-9`; bools exact.
  - `test_weekly_period_rollover`: feed trades spanning weekly boundary; assert `_prev_high["weekly"]` = old high; assert `_high["weekly"]` resets to first trade price of new week.
  - `test_breakout_confirmed_after_bar_close`: drive price above daily prev_high; feed 5m bar close > prev_high; assert `price_high_daily_breakout = True` on next tick publish.
  - `test_false_breakout`: drive price above prev_high briefly; feed 5m bar close < prev_high; assert `price_high_daily_breakout_false = True`.
  - `test_quarterly_daily_not_seeded` (I-E): after `on_start`, assert `_high["quarterly"] == 0.0` and `_low["quarterly"] == math.inf`; assert `_high["daily"] == 0.0`; docstring: "intentional master parity — not a bug".
  - `test_seed_boundary_no_double_count`: assert no kline at or after `replay_start_ms` is included in seed.
  - Run tests — GREEN before Phase D.
  - ~140 LOC.

**Engram checkpoint after Phase C** (`topic_key: sdd/port-lote-4a-vwap-pricelevels-footprint/apply-progress`).

---

## Phase D — FootprintActor

- [ ] D.1 Copy `backend/indicators/orderflow/footprint.py` from master verbatim, 1 edit.
  - Destination: `backend_nautilus/indicators/orderflow/footprint.py`
  - Header comment: `# Copied verbatim from master — source_hash: <sha256 first 12> — 1 edit: TIMEFRAMES`
  - Only edit: replace `from backend.config import TIMEFRAMES` with local `TIMEFRAMES` dict literal (5 keys, same values).
  - Verify: `from backend_nautilus.indicators.orderflow.footprint import FootprintCalculator` imports cleanly.

- [ ] D.2 Create `backend_nautilus/indicators/orderflow/footprint_actor.py` — `FootprintActor(Actor)`.
  - `__init__`: instantiate `FootprintCalculator`; store `data_dir`, `replay_start_ms`; init `_bar_types` for 5 TFs.
  - `on_start`: load 1m klines from `data_dir`; call `_calc.open_period(tf, period_start_ms)` for each TF (I-B: open before first add_trade); call `_calc.seed_live_bar_from_klines(tf, klines_1m_for_active_period)` per TF where klines close before `replay_start_ms` (I-8, I-D: trade_count=0); subscribe TradeTick + 5m/15m/1h/4h/1D BarTypes.
  - `on_trade_tick(tick)`: `ts_ms = tick.ts_event // 1_000_000`; build trade dict; call `_calc.add_trade(trade)`.
  - `on_bar(bar)`: resolve tf; call `_calc.close_period(tf, period_start_ms)`; call `_calc.get_all_indicators(tf)`; flat-loop registry.set for 8 closed keys; call `_calc.open_period(tf, new_period_start_ms)` for next bar (I-B); `publish_data(FootprintSnapshot(...))`.
  - `FootprintSnapshot(NautilusData)`: 8 closed-bar fields per TF × 5 TFs. Live keys ported but NOT published (best-effort, no parity gate in backtest).
  - Profile payload: `list[dict]` with 11 keys per bin element, sorted by `price` ascending. Flat-stored via `registry.set` (list[dict] natively supported per Lote 3 precedent).
  - ~150 LOC.

- [ ] D.3 Create `backend_nautilus/tests/test_footprint_parity.py`.
  - **Profile parity comment** (NFR-6): "footprint_profile sorted by price; price field compared byte-exact because $10-grid discrete values are exact floats (floor(p/10)*10); float accumulation fields use < 1e-9".
  - **R1 note**: both harnesses use same 1m klines for `seed_live_bar_from_klines`.
  - `test_synthetic_byte_exact`: `_gen_trades(5000, seed=1337)` with `is_buyer_maker` varied; close 5 bars for each of 5 TFs; compare 40 closed keys; `vpoc/vah/val` byte-exact (I-C); profile element-wise sort-by-price, floats `< 1e-9`, int/str/bool exact.
  - `test_real_day_parity`: 2026-03-10 aggTrades; compare 40 keys post-15:00 UTC; vpoc/vah/val byte-exact; profile element-wise `< 1e-9`.
  - `test_vpoc_vah_val_byte_exact` (I-C): assert vpoc/vah/val are always multiples of 10 (discrete grid); assert `val <= vpoc <= vah`; use exact comparison (`== 0.0` tolerance).
  - `test_empty_bar`: close period with no trades; assert `footprint_vpoc_5m = 0.0`, `footprint_vah_5m = 0.0`, `footprint_val_5m = 0.0`, `footprint_profile_5m = []`, `footprint_single_prints_5m = []`.
  - `test_seed_idempotency` (I-D): call `seed_live_bar_from_klines("5m", klines)` twice; assert result is identical after both calls; assert `trade_count == 0` for all seeded bins.
  - `test_open_before_add_trade` (I-B): attempt `add_trade` without prior `open_period`; assert trade is discarded (logged error, no crash, no accumulation).
  - `test_single_bin_value_area`: 1 bin holds 100% volume; assert `val == vpoc == vah` (70% satisfied immediately).
  - Run tests — GREEN before Phase E.
  - ~150 LOC.

**Engram checkpoint after Phase D** (`topic_key: sdd/port-lote-4a-vwap-pricelevels-footprint/apply-progress`).

---

## Phase E — Closeout

- [ ] E.1 Verify master worktree clean: `git diff master -- backend/` MUST output nothing (NFR-4).
  - If any diff found: revert unintended changes before proceeding.

- [ ] E.2 Full test suite run: `pytest backend_nautilus/tests/ -v`.
  - All test files (pre-existing Lote 1/2/3 tests + 4 new parity tests) MUST be GREEN.
  - Capture total pass count; record in apply-progress.

- [ ] E.3 Performance gate (NFR-5): each Actor on 2026-03-10 real-day for-loop harness MUST complete < 5s wall-time.
  - Use `test_perf_one_day` pattern from Lote 3 parity tests.
  - If any Actor > 5s: escalate before merging — do NOT optimize silently.

- [ ] E.4 Update `openspec/changes/port-lote-4a-vwap-pricelevels-footprint/tasks.md` checkboxes to reflect completion status.

**Final Engram apply-progress save after Phase E** (status: complete, `topic_key: sdd/port-lote-4a-vwap-pricelevels-footprint/apply-progress`).

---

## Key Invariants (apply MUST enforce)

| # | Rule | Verified by |
|---|------|-------------|
| I-8 | Klines seed uses ONLY days closing strictly before `replay_start_ms`. | A.2 boundary test; B.3/C.3/D.3 seed tests |
| I-A | VWAP session reset driven by `trade["timestamp"]` (sim-time). `datetime.now()` fallback never fires. | B.3 `test_wall_clock_leak` HARD GATE |
| I-B | `open_period` called before first `add_trade` per TF for FootprintActor. | D.3 `test_open_before_add_trade` |
| I-C | `footprint_vpoc/vah/val` always on $10 discrete grid; float tolerance = 0.0 (byte-exact). | D.3 `test_vpoc_vah_val_byte_exact` |
| I-D | `seed_live_bar_from_klines` sets `trade_count = 0` for all seeded bins. | D.3 `test_seed_idempotency` |
| I-E | Quarterly/daily NOT seeded in PriceLevelsActor (master parity). Tests assert this is expected. | C.3 `test_quarterly_daily_not_seeded` |
| R1 | Both harness path AND Actor seed from SAME `aggregate_klines_1d` output. | All seed tests (B.3, C.3, D.3) |
| NFR-3 | No wall-clock in any Actor path (datetime.now, time.time). | B.3 HARD GATE; pattern for C/D |
| NFR-4 | Zero changes to `RTB-Flow-v1.0/backend/`. | E.1 git diff gate |
| NFR-6 | Profile parity method documented in test file with $10-grid explanation comment. | D.3 header comment |
