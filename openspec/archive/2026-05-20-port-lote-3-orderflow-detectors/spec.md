# Spec: port-lote-3-orderflow-detectors

## Purpose

Port 4 self-contained OrderFlow event-detectors (Imbalance, Absorption, Trapped, Sweep)
from master (`backend/indicators/orderflow/`) to the NautilusTrader worktree as standalone
Actors. All new — no existing spec to delta against.

Artifact store: hybrid. Change: `port-lote-3-orderflow-detectors`. Date: 2026-05-20.

---

## Actors Summary

| Actor | Calculator | Keys published | Warmup |
|---|---|---|---|
| ImbalanceActor | ImbalanceCalculator | 16 × 5 TFs = 80 | none |
| AbsorptionActor | AbsorptionDetector | 13 × 5 TFs = 65 | klines (seed_from_klines per TF) |
| TrappedActor | TrappedTraderDetector | 17 × 5 TFs = 85 | none |
| SweepActor | SweepDetector | 32 flat keys (no TF suffix) | none |

---

## Requirements — ImbalanceActor

### Requirement: FR-IM-1 Trade Accumulation

ImbalanceActor MUST call `ImbalanceCalculator.add_trade(trade)` on every `on_trade_tick`
event, passing a dict with `price` (float), `quantity` (float), `is_buyer_maker` (bool).
Accumulation MUST update `_footprint[tf]` for all 5 TFs.

#### Scenario: Buy-side tick

- GIVEN a TradeTick with `is_buyer_maker=False` at price 84_000
- WHEN `on_trade_tick` fires
- THEN `_footprint[tf][84000.0]["buy_vol"]` increases by `tick.size` for all 5 TFs

#### Scenario: Zero-trades bar

- GIVEN no trades arrive during a bar period
- WHEN `on_bar` fires and `close_period(tf)` is called
- THEN published `imbalance_buy_zones_{tf}` and `imbalance_sell_zones_{tf}` are empty lists
- AND `imbalance_buy_count_{tf}` and `imbalance_sell_count_{tf}` are 0

---

### Requirement: FR-IM-2 Bar-Close Publish

On each `on_bar` event ImbalanceActor MUST call `close_period(timeframe)` for the matching
TF, then publish all 16 keys via RegistryAdapter.

#### Published keys per TF (16 × 5 TFs = 80 total)

`imbalance_buy_count_{tf}`, `imbalance_sell_count_{tf}`,
`imbalance_buy_percentile_{tf}`, `imbalance_sell_percentile_{tf}`,
`imbalance_buy_zones_{tf}` (list[dict]), `imbalance_sell_zones_{tf}` (list[dict]),
`imbalance_stacked_buy_{tf}`, `imbalance_stacked_sell_{tf}`,
`imbalance_stacked_buy_count_{tf}`, `imbalance_stacked_sell_count_{tf}`,
`imbalance_stacked_buy_zone_{tf}` (list|None), `imbalance_stacked_sell_zone_{tf}` (list|None),
`imbalance_dominant_{tf}`, `imbalance_diagonal_buy_{tf}`, `imbalance_diagonal_sell_{tf}`,
`imbalance_trend_{tf}`

#### Scenario: Bar-close publish

- GIVEN a 5m bar arrives
- WHEN `on_bar` fires for TF=5m
- THEN `close_period("5m")` is called
- AND all 16 keys for 5m are set on RegistryAdapter with values matching ImbalanceCalculator
- AND `imbalance_buy_zones_5m` is a `list[dict]` with fields `{price, ratio, buy_vol, sell_vol}`

---

### Requirement: FR-IM-3 Zone Parity (list[dict])

Zone payloads (`imbalance_buy_zones_{tf}`, `imbalance_sell_zones_{tf}`) MUST be validated
element-wise: sort both Actor and master outputs by `price` ascending, then compare each
zone field individually with `< 1e-9` tolerance on float fields (`ratio`, `buy_vol`,
`sell_vol`) and exact equality on `price`.

#### Scenario: Stacked detection parity

- GIVEN synthetic trades produce ≥3 adjacent imbalance levels on the buy side
- WHEN `close_period` is called
- THEN `imbalance_stacked_buy_{tf}` is `True`
- AND Actor output matches master calculator output byte-exact on synthetic data

---

## Requirements — AbsorptionActor

### Requirement: FR-AB-1 Trade Accumulation (tick-by-tick, no vectorized injection)

AbsorptionActor MUST call `AbsorptionDetector.add_trade(trade)` on every `on_trade_tick`,
accumulating `_current[tf]` for all 5 TFs. The Actor MUST NOT replicate the
`module.py:392-399` vectorized injection: that is a fast-mode-only artifact gated on
`_backtest_vectorized`, which does not exist in Nautilus replay. In Nautilus, `_current[tf]`
accumulates naturally from ticks before `close_period` is called.

#### Scenario: Tick accumulation (buy side)

- GIVEN a TradeTick with `is_buyer_maker=False`
- WHEN `on_trade_tick` fires
- THEN `_current[tf]["buy_vol"]` increases for all 5 TFs

#### Scenario: Vectorized injection is absent

- GIVEN no `_backtest_vectorized` attribute exists in the Actor
- WHEN `on_bar` fires
- THEN `close_period(tf)` receives naturally accumulated `_current[tf]` — not an injected one

---

### Requirement: FR-AB-2 Klines Seed

AbsorptionActor MUST call `AbsorptionDetector.seed_from_klines(tf, klines)` in `on_start`
(before replay begins) for each TF, using closed klines that end STRICTLY BEFORE the replay
window start. Seed MUST NOT overlap the first replay bar, preventing double-counting.

#### Scenario: Seed satisfies percentile guard

- GIVEN 5+ closed klines before replay start are seeded per TF
- WHEN the first replay bar closes
- THEN `len(hist) >= 5` guard is satisfied and `percentile` is not None
- AND first bar's parity vs master fed the same seed is < 1e-9

#### Scenario: Seed boundary (no double-count)

- GIVEN klines include bar T that also falls within the replay window
- WHEN seed_from_klines is called
- THEN bar T MUST NOT be in the seed set (strictly before replay start)

---

### Requirement: FR-AB-3 Bar-Close Publish

On each `on_bar` event AbsorptionActor MUST call `close_period(timeframe)` then publish
all 13 keys via RegistryAdapter.

#### Published keys per TF (13 × 5 TFs = 65 total)

`absorption_buy_{tf}`, `absorption_sell_{tf}`, `absorption_percentile_{tf}`,
`absorption_avg_delta_{tf}`, `absorption_buy_cluster_{tf}`, `absorption_sell_cluster_{tf}`,
`absorption_buy_streak_{tf}`, `absorption_sell_streak_{tf}`,
`absorption_buy_count_{tf}`, `absorption_sell_count_{tf}`,
`absorption_buy_strength_{tf}`, `absorption_sell_strength_{tf}`,
`absorption_active_{tf}`

#### Scenario: Bar-close publish

- GIVEN a 5m bar arrives and `_history["5m"]` has ≥5 entries
- WHEN `on_bar` fires for TF=5m
- THEN `close_period("5m")` is called
- AND `absorption_buy_5m` and `absorption_sell_5m` are booleans
- AND all 13 keys for 5m are set on RegistryAdapter

#### Scenario: Percentile guard (< 5 bars)

- GIVEN `_history[tf]` has < 5 entries
- WHEN `close_period(tf)` is called
- THEN `absorption_percentile_{tf}` is None
- AND `absorption_buy_{tf}` and `absorption_sell_{tf}` are False

---

## Requirements — TrappedActor

### Requirement: FR-TR-1 Trade Accumulation and Bar-Close

TrappedActor MUST call `TrappedTraderDetector.add_trade(trade)` on every `on_trade_tick`,
then call `close_period(tf)` on each `on_bar` event for the matching TF. All 5 TFs MUST
be processed. The bar_index for each TF advances by 1 on every `close_period` call.

#### Scenario: Bar_index aging

- GIVEN a zone was registered at bar_index N
- WHEN `close_period` has been called N+MAX_BARS_AGE[tf] times
- THEN that zone is absent from `_vol_map[tf]` on the next call
- AND no keys referencing that zone appear in published indicators

#### Scenario: Zero-trades bar

- GIVEN no trades arrive during a bar period
- WHEN `close_period(tf)` is called
- THEN `_buf[tf]` is empty, bar_index still increments by 1
- AND `trapped_longs_active_{tf}` is False if no prior zones remain

---

### Requirement: FR-TR-2 Published Keys with `_{tf}` Suffix

All 17 keys MUST use the `_{tf}` suffix. TrappedActor MUST publish for all 5 TFs.

#### Published keys per TF (17 × 5 TFs = 85 total)

`trapped_longs_active_{tf}`, `trapped_longs_count_{tf}`, `trapped_longs_volume_{tf}`,
`trapped_longs_zones_{tf}` (list[dict]), `trapped_longs_nearest_{tf}` (dict|None),
`trapped_shorts_active_{tf}`, `trapped_shorts_count_{tf}`, `trapped_shorts_volume_{tf}`,
`trapped_shorts_zones_{tf}` (list[dict]), `trapped_shorts_nearest_{tf}` (dict|None),
`trapped_longs_count_pct_{tf}`, `trapped_shorts_count_pct_{tf}`,
`trapped_volume_pct_{tf}`, `trapped_severity_{tf}`, `trapped_dominant_{tf}`,
`trapped_max_loss_pct_{tf}`

Zone dicts contain: `{level, buy_vol, sell_vol, bars_ago, loss_pct}`.
Parity: sort zones by `loss_pct` descending, compare fields element-wise, `< 1e-9` on floats.

#### Scenario: TF suffix presence

- GIVEN TrappedActor publishes after a 4h bar close
- WHEN RegistryAdapter is queried
- THEN key `trapped_longs_active_4h` exists with a boolean value

---

### Requirement: FR-TR-3 Snapshot Window (sim-time, no wall-clock)

TrappedActor MUST call `snapshot_window(tf, now_ts_s=bar.ts_event / 1e9)` for TFs in
`TRAPPED_SNAPSHOT_HISTORY` (5m, 15m, 1h) on each `on_bar` event. The `now_ts_s` argument
MUST always be provided as `bar.ts_event / 1e9` (sim-time). The wall-clock fallback
(`time.time()`) at `trapped.py:188` MUST never fire in the Actor path.

#### Scenario: Sim-time injection (leak FR-TR-3a)

- GIVEN TrappedActor is running in replay over a ≥36h slice crossing 2026-03-10/11
- AND `time.time` is monkeypatched to raise `RuntimeError`
- WHEN `on_bar` fires for a 5m bar
- THEN `snapshot_window("5m", now_ts_s=bar.ts_event/1e9)` is called without error
- AND `RuntimeError` is never raised during the entire slice

---

## Requirements — SweepActor

### Requirement: FR-SW-1 Tick-Driven Publish (sweep:298 sim-time injection — CRITICAL)

SweepActor MUST call `SweepDetector.get_all_indicators(now_ts_ms=tick.ts_event // 1_000_000)`
from `on_trade_tick`, throttled at `SWEEP_ANALYZE_INTERVAL_MS` (25 ms) cadence (same gate
the master uses internally in `add_trade`). The `now_ts_ms` argument MUST always be provided
as sim-ms. The wall-clock fallback (`time.time() * 1000`) at `sweep.py:298` MUST never fire.

Publishing from `on_bar` is PROHIBITED for sweep indicators — `sweep_detected` is governed
by a 30s sliding window that requires sim-time continuity across the entire replay.

#### Scenario: Tick-cadence publish (every 25ms sim-time)

- GIVEN trades arrive at 10ms intervals
- WHEN `on_trade_tick` fires
- THEN publish occurs only when `(current_ts_ms - last_publish_ts_ms) >= 25`
- AND `get_all_indicators(now_ts_ms=sim_ms)` is always called with the current tick's ts

#### Scenario: 30s decay window

- GIVEN a sweep is registered at sim-time T ms
- WHEN `get_all_indicators(now_ts_ms=T + 29_999)` is called
- THEN `sweep_detected` is True
- WHEN `get_all_indicators(now_ts_ms=T + 30_000)` is called
- THEN `sweep_detected` is False

#### Scenario: Sweep active-window boundary (exactly 30s)

- GIVEN `SWEEP_ACTIVE_WINDOW_MS = 30_000`
- AND a sweep was registered at tick timestamp T
- WHEN the Actor calls `get_all_indicators(now_ts_ms=T + 30_000)`
- THEN `sweep_detected` is False (boundary is exclusive: `now_ms - last_sweep_ts >= 30_000`)

---

### Requirement: FR-SW-2 Snapshot Window (sim-time, no wall-clock)

SweepActor MUST call `snapshot_window(win, now_ts_s=bar.ts_event / 1e9)` for windows in
`SWEEP_SNAPSHOT_HISTORY` (5m, 15m, 1h) on each `on_bar` event for those TFs. Bars for
4h and 1D MUST NOT trigger `snapshot_window`. The wall-clock fallback at `sweep.py:214`
MUST never fire.

#### Scenario: Sim-time injection snapshot_window (leak FR-SW-2a)

- GIVEN SweepActor is running in replay over a ≥36h slice crossing 2026-03-10/11
- AND `time.time` is monkeypatched to raise `RuntimeError`
- WHEN `on_bar` fires for 5m, 15m, or 1h
- THEN `snapshot_window(win, now_ts_s=bar.ts_event/1e9)` executes without error

#### Scenario: No snapshot for 4h/1D

- GIVEN a 4h bar arrives
- WHEN `on_bar` fires
- THEN `snapshot_window` is NOT called
- AND only `get_all_indicators` publish (from the tick path) is relevant

---

### Requirement: FR-SW-3 Wall-Clock Monkeypatch (get_all_indicators — leak FR-SW-3a)

A dedicated monkeypatch test MUST cover the `sweep.py:298` leak (`now_ts_ms` in
`get_all_indicators`) independently from the snapshot_window leak test.

#### Scenario: get_all_indicators wall-clock never fires

- GIVEN SweepActor is running in replay over a ≥36h day-crossing slice
- AND `time.time` is monkeypatched to raise `RuntimeError`
- WHEN every tick triggers the 25ms-cadence publish path
- THEN `get_all_indicators` is always called with `now_ts_ms=tick.ts_event // 1_000_000`
- AND `RuntimeError` is never raised

---

### Requirement: FR-SW-4 Published Keys (flat, no TF suffix)

`get_all_indicators(now_ts_ms=...)` MUST return the following 32 keys. All are published
via RegistryAdapter after every throttled tick.

#### Published keys (32 flat)

`sweep_detected` (bool), `sweep_direction` (str|None), `sweep_volume` (float),
`sweep_price_range` (float), `sweep_levels` (int), `sweep_score` (float),
`sweep_intensity` (str|None),
`sweep_recent_list` (list[dict]),
`sweep_count_5m`, `sweep_buy_5m`, `sweep_sell_5m`, `sweep_dominant_5m`,
`sweep_count_15m`, `sweep_buy_15m`, `sweep_sell_15m`, `sweep_dominant_15m`,
`sweep_count_1h`, `sweep_buy_1h`, `sweep_sell_1h`, `sweep_dominant_1h`,
`sweep_percentile_5m` (dict), `sweep_percentile_15m` (dict), `sweep_percentile_1h` (dict)

#### Scenario: Sweep detected publish

- GIVEN a sweep is registered at tick T
- WHEN the next throttled tick calls `get_all_indicators(now_ts_ms=T + 100)`
- THEN `sweep_detected` is True
- AND `sweep_direction` is "BUY" or "SELL"
- AND `sweep_score` > 0.0

---

## Non-Functional Requirements

### NFR-1 Parity (synthetic, byte-exact)

For each Actor: feed identical synthetic trade stream to both Actor and bare master
calculator. Assert **byte-exact** equality on all published keys (float, bool, str, list[dict]).
Synthetic streams MUST exercise each detector's discriminating branch:
- Imbalance: ≥3 adjacent stacked levels
- Absorption: percentile ≥75 + no price movement
- Trapped: zone aging past MAX_BARS_AGE
- Sweep: 100ms price progression across ≥3 levels

### NFR-2 Parity (real-day, < 1e-9)

Feed the same 2026-03-10 aggTrades stream through Actor and bare calculator.
Assert numeric keys `< 1e-9`, str/bool keys exact equality, list[dict] keys element-wise
(sort by `price`/`level`/`loss_pct` as appropriate, `< 1e-9` on float fields).

### NFR-3 Wall-Clock Leak Tests (3 tests, ≥36h slice)

| Test | Leak site | Actor method |
|---|---|---|
| test_trapped_no_wallclock | `trapped.py:188` | `on_bar` → `snapshot_window(now_ts_s=...)` |
| test_sweep_snapshot_no_wallclock | `sweep.py:214` | `on_bar` → `snapshot_window(now_ts_s=...)` |
| test_sweep_indicators_no_wallclock | `sweep.py:298` | `on_trade_tick` → `get_all_indicators(now_ts_ms=...)` |

Each test: monkeypatch `time.time` to raise `RuntimeError`; replay ≥36h crossing 2026-03-10/11
UTC boundary; assert no exception raised and final parity < 1e-9.

### NFR-4 No Master Changes

`git diff master -- backend/` MUST be empty after all Actor files are written.
All writes are in `backend_nautilus/` of the worktree only.

### NFR-5 Performance (< 5s per Actor or documented)

Each Actor on the real-day slice MUST complete in < 5s on the synthetic for-loop harness,
OR the limitation MUST be documented as a harness limitation (not Actor logic), consistent
with Lote 2 precedent. Real BacktestEngine perf is carried forward.

### NFR-6 Absorption Vectorized Omission — Documented

The omission of `module.py:392-399` fast-mode vectorized injection MUST be documented
in the Actor source (docstring or inline comment) with the fast-mode rationale, so no
future reviewer flags it as a missing port.

---

## Edge Cases

| Case | Detector | Expected |
|---|---|---|
| Empty zone list in imbalance | Imbalance | `buy_zones`/`sell_zones` = `[]`, no error |
| Sweep at exactly T+30_000ms | Sweep | `sweep_detected = False` (boundary exclusive) |
| Trapped zone exactly at MAX_BARS_AGE | Trapped | Zone expired; not present in next `get_trapped()` call |
| Absorption seed < 5 bars | Absorption | `percentile = None`, `absorption_buy/sell = False` |
| Sweep debounce: two sweeps < 1000ms apart | Sweep | Only first registered; `sweep_recent_list` has 1 entry |
| Sweep analyze throttle: tick < 25ms after last | Sweep | `get_all_indicators` NOT called; previous state returned |
