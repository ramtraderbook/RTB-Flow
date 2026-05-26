# Spec: port-lote-1-accumulators

## Purpose

Port 4 accumulator indicators (Delta, AggressiveOrderTracker, VolumeAnalyzer, TradeActivityAnalyzer)
from master (`backend/indicators/`) to the NautilusTrader worktree as Actors, plus 3 CVD carry-forward
fixes. All new — no existing spec to delta against.

---

## Actors Summary

| Actor | Calculator(s) | Keys published | Warmup |
|---|---|---|---|
| DeltaActor | DeltaCalculator | 13 keys × 5 TFs = 65 | klines (taker_buy_base_vol, volume) |
| AggressiveOrderTrackerActor | AggressiveOrderTracker | 17 flat keys | none |
| GeneralAccumulatorsActor | VolumeAnalyzer + TradeActivityAnalyzer | 11×5 + 9×5 = 100 | klines (volume, num_trades) |

---

## Requirements — DeltaActor

### Requirement: FR-DA-1 Trade Accumulation

DeltaActor MUST call `DeltaCalculator.add_trade(trade)` on every `on_trade_tick` event,
passing a dict with `quantity` (float, BTC) and `is_buyer_maker` (bool).

#### Scenario: Buy-side tick accumulation

- GIVEN DeltaActor is running and receives a TradeTick with `is_buyer_maker=False`
- WHEN `on_trade_tick` fires
- THEN `_current[tf]["buy_vol"]` increases by `tick.size` for all 5 TFs

#### Scenario: Sell-side tick accumulation

- GIVEN a TradeTick with `is_buyer_maker=True`
- WHEN `on_trade_tick` fires
- THEN `_current[tf]["sell_vol"]` increases by `tick.size` for all 5 TFs

---

### Requirement: FR-DA-2 Bar Close Snapshot

DeltaActor MUST call `DeltaCalculator.close_period(tf, period_start_s)` on each `on_bar` event
for the bar's matching timeframe, then publish via both RegistryAdapter and `publish_data`.

#### Published keys per TF (13 per TF × 5 TFs = 65 total)

`delta_{tf}`, `delta_current_{tf}`, `delta_buy_volume_{tf}`, `delta_sell_volume_{tf}`,
`delta_ratio_{tf}` (None-safe), `delta_dominance_{tf}`, `delta_strength_{tf}`,
`delta_history_{tf}`, `delta_accum_24bars_{tf}`, `delta_accum_24bars_{tf}_n`,
`delta_ratio_24bars_{tf}`, `delta_accum_window_{tf}`, `delta_accum_horizon_{tf}`

#### Scenario: Bar-close publish

- GIVEN a 5m BarType bar arrives
- WHEN `on_bar` fires for TF=5m
- THEN `close_period("5m", bar.ts_event_s)` is called
- AND all 13 keys for 5m are set on RegistryAdapter
- AND a `DeltaSnapshot` message is published on the message bus

---

### Requirement: FR-DA-3 Daily Reset

DeltaActor MUST call `DeltaCalculator.reset_daily()` when sim-time crosses a UTC day boundary,
resetting only `_session_delta`. Bar `_history` MUST NOT be cleared on daily reset.

#### Scenario: Day boundary crossing

- GIVEN the replay crosses UTC 00:00:00
- WHEN the next `on_trade_tick` detects the date change via sim-time
- THEN `reset_daily()` is called exactly once
- AND `delta_history_{tf}` still contains bars from the prior day

---

### Requirement: FR-DA-4 Warmup from Klines

DeltaActor MUST seed `DeltaCalculator` from parquet klines on `on_start`, using
`seed_from_klines(tf, klines)` for all 5 TFs. Klines MUST provide `taker_buy_base_vol`
and `volume` columns. Post-seed, `delta_accum_24bars_{tf}` MUST be non-zero for TFs
with ≥1 kline row.

#### Scenario: Cold start with klines

- GIVEN 100 rows of 5m klines parquet are available
- WHEN `on_start` seeds from klines for TF=5m
- THEN `len(delta_calc._history["5m"]) == 100`
- AND `delta_accum_24bars_5m` is non-zero

---

## Requirements — AggressiveOrderTrackerActor

### Requirement: FR-AG-1 Sim-time Injection (FIDELITY CRITICAL)

AggressiveOrderTrackerActor MUST NEVER call `time.time()` directly. Every call to
`add_trade`, `snapshot_rolling_window`, `detect_burst`, and `get_percentile_stats`
MUST pass `now_ts_s = tick.ts_event / 1e9` (sim-time seconds) derived from the event's
exchange timestamp.

#### Scenario: Wall-clock isolation

- GIVEN `time.time` is monkeypatched to raise `AssertionError`
- WHEN a TradeTick event fires and `on_trade_tick` executes
- THEN no `AssertionError` is raised

#### Scenario: Multi-day parity slice must cross day boundary

- GIVEN a parity replay spanning ≥36h around 2026-03-10 UTC
- WHEN the replay completes
- THEN max absolute difference between master and Nautilus for all aggressive keys < 1e-9

---

### Requirement: FR-AG-2 Threshold Classification

AggressiveOrderTrackerActor MUST classify each incoming trade by quantity:
whale if `qty ≥ 0.1 BTC`, large if `0.01 ≤ qty < 0.1 BTC`. Trades below 0.01 BTC MUST
be ignored (not stored in any bucket).

#### Scenario: Exact threshold boundary — whale

- GIVEN a trade with `qty == 0.1` (exactly WHALE_THRESHOLD)
- WHEN `on_trade_tick` fires
- THEN the trade is added to `_whale_buy` or `_whale_sell` bucket (not `_large_*`)

#### Scenario: Exact threshold boundary — large

- GIVEN a trade with `qty == 0.01` (exactly LARGE_THRESHOLD)
- WHEN `on_trade_tick` fires
- THEN the trade is added to `_large_buy` or `_large_sell` bucket

#### Scenario: Sub-threshold trade ignored

- GIVEN a trade with `qty == 0.009`
- WHEN `on_trade_tick` fires
- THEN no bucket is updated and `aggressive_whale_buy_count` is unchanged

---

### Requirement: FR-AG-3 Rolling Window Snapshots

AggressiveOrderTrackerActor MUST subscribe to BarTypes 5m, 15m, 1h. On each `on_bar`
for TF `t`, it MUST call `snapshot_rolling_window(t, now_ts_s=sim_ts_s)`.

#### Published keys (17 flat)

`aggressive_whale_buy_count`, `aggressive_whale_sell_count`,
`aggressive_whale_buy_volume`, `aggressive_whale_sell_volume`,
`aggressive_large_buy_count`, `aggressive_large_sell_count`,
`aggressive_whale_ratio`, `aggressive_whale_dominance`,
`aggressive_burst_detected`, `aggressive_burst_direction`,
`aggressive_recent_list`,
`aggressive_rolling_5m`, `aggressive_rolling_15m`, `aggressive_rolling_1h`,
`aggressive_percentile_5m`, `aggressive_percentile_15m`, `aggressive_percentile_1h`

#### Scenario: Snapshot triggered from on_bar

- GIVEN a 15m bar closes
- WHEN `on_bar` fires for 15m BarType
- THEN `snapshot_rolling_window("15m", now_ts_s=sim_ts_s)` is called with non-None sim-time

---

## Requirements — GeneralAccumulatorsActor

### Requirement: FR-GA-1 Volume Bar Close

GeneralAccumulatorsActor MUST call `VolumeAnalyzer.update_bar(tf, float(bar.volume))`
on each `on_bar` event for all subscribed TFs (5m, 15m, 1h, 4h, 1D).

#### Published keys — VolumeAnalyzer (11 per TF × 5 TFs = 55)

`volume_{tf}`, `volume_{tf}_avg`, `volume_{tf}_sma_short`, `volume_{tf}_sma_long`,
`volume_{tf}_zscore`, `volume_{tf}_percentile`, `volume_{tf}_atr`,
`volume_{tf}_unusual`, `volume_{tf}_increasing`, `volume_{tf}_regime`,
`volume_{tf}_lookback`

#### Scenario: Stats suppressed below MIN_ENTRIES

- GIVEN VolumeAnalyzer for TF=5m has < 432 bars in `_history`
- WHEN `update_bar` is called
- THEN `volume_5m_zscore`, `volume_5m_percentile`, etc. are all `None`
- AND `volume_5m` is the raw volume value (not None)

#### Scenario: Bar-close publish after warmup

- GIVEN 864 kline rows have been seeded for TF=5m
- WHEN the first live bar closes
- THEN `volume_5m_percentile` is an integer 0–100 (not None)

---

### Requirement: FR-GA-2 Trade Count Accumulation

GeneralAccumulatorsActor MUST count trades per TF on `on_trade_tick` (per-TF counter dict)
and call `TradeActivityAnalyzer.update_bar(tf, trade_count, volume_percentile)` on `on_bar`,
passing the `volume_{tf}_percentile` from VolumeAnalyzer computed in the same `on_bar` call.

#### Published keys — TradeActivityAnalyzer (9 per TF × 5 TFs = 45)

`trades_{tf}`, `trades_{tf}_avg`, `trades_{tf}_zscore`, `trades_{tf}_percentile`,
`trades_{tf}_unusual`, `trades_{tf}_increasing`, `trades_{tf}_regime`,
`trades_{tf}_vol_divergence`, `trades_{tf}_lookback`

#### Scenario: vol_divergence wired within same Actor

- GIVEN both VolumeAnalyzer and TradeActivityAnalyzer are in GeneralAccumulatorsActor
- WHEN `on_bar` fires and VolumeAnalyzer produces `volume_5m_percentile = 72`
- THEN `TradeActivityAnalyzer.update_bar("5m", count, volume_percentile=72)` is called
- AND `trades_5m_vol_divergence` is a non-None string

#### Scenario: vol_divergence before volume has stats

- GIVEN VolumeAnalyzer has < MIN_ENTRIES[tf] bars (percentile = None)
- WHEN `on_bar` fires
- THEN `trades_{tf}_vol_divergence` is `None`

#### Scenario: Zero trades in a bar

- GIVEN no TradeTick events arrived in the current 5m bar
- WHEN `on_bar` fires for 5m
- THEN `update_bar("5m", 0, volume_percentile)` is called
- AND `trades_5m == 0` is published

---

### Requirement: FR-GA-3 Warmup from Klines

GeneralAccumulatorsActor MUST seed both calculators on `on_start`:
- VolumeAnalyzer: `seed_from_klines(tf, klines)` using `volume` column
- TradeActivityAnalyzer: `seed_from_klines(tf, klines)` using `num_trades` column

Both use the same klines parquet; the Actor resamples once per TF.

#### Scenario: Post-seed volume percentile available

- GIVEN 1440 rows of 15m klines are seeded into VolumeAnalyzer
- WHEN the first live bar closes for 15m
- THEN `volume_15m_percentile` is not None (MIN_ENTRIES[15m] = 672 < 1440)

---

## Requirements — CVD Carry-forward Fixes

### Requirement: FR-CF-1 publish_data on Message Bus

CVDActor MUST publish a `CVDSnapshot` dataclass via Nautilus `publish_data()` on every
bar close, in addition to RegistryAdapter writes. Other Actors MAY subscribe to this data type.

#### Scenario: CVDSnapshot published on bar close

- GIVEN CVDActor is running
- WHEN a 5m bar closes
- THEN `publish_data(CVDSnapshot(...))` is called with tf=5m data

---

### Requirement: FR-CF-2 data_dir Config Injection

All Actors (CVDActor, DeltaActor, AggressiveOrderTrackerActor, GeneralAccumulatorsActor)
MUST accept `data_dir: Path` via their config dataclass. No Actor MUST hardcode any
filesystem path.

#### Scenario: Custom data_dir in config

- GIVEN `data_dir = Path("/custom/data")` is set in the Actor config
- WHEN the Actor calls `seed_from_klines` on `on_start`
- THEN parquet is read from `/custom/data/...` (not from a hardcoded path)

---

### Requirement: FR-CF-3 History Fields Validated in Parity Tests

Parity tests MUST assert all history-list fields for every indicator, including
`delta_history_{tf}` for DeltaActor and `cvd_history_{tf}` for CVDActor.
Tests MUST compare element-by-element (not just length).

#### Scenario: History parity on synthetic data

- GIVEN `_gen_trades(5000, seed=1337)` replay through both master and Nautilus DeltaActor
- WHEN the replay completes
- THEN `delta_history_5m` list from both paths is bit-exactly equal

---

## Non-Functional Requirements

| ID | Requirement |
|---|---|
| NFR-1 | Every Actor's calculator output MUST be byte-exact on synthetic `_gen_trades(5000, seed=1337)` vs master |
| NFR-2 | Real-day 2026-03-10 parity: max abs diff < 1e-9 for all numeric keys, post-warmup |
| NFR-3 | Zero changes to `backend/` in master worktree (`git diff master -- backend/` MUST be empty) |
| NFR-4 | AggressiveOrderTrackerActor handler path MUST NOT invoke `time.time()` (verified by monkeypatch) |
| NFR-5 | Single-Actor backtest for 1 calendar day (2026-03-10) MUST complete in < 5s wall-time |
| NFR-6 | Aggressive parity slice MUST span ≥36h crossing a UTC day boundary |

---

## Edge Cases Summary

| Indicator | Edge Case | Expected Behavior |
|---|---|---|
| DeltaActor | `delta_ratio_{tf}` when sell_vol=0 and buy_vol>0 | publish `None` (not a float) |
| AggressiveOrderTracker | `qty == WHALE_THRESHOLD (0.1)` | classified as whale, not large |
| AggressiveOrderTracker | `qty == LARGE_THRESHOLD (0.01)` | classified as large, not ignored |
| VolumeAnalyzer | < MIN_ENTRIES bars available | all stat keys are `None`; `volume_{tf}` is not None |
| TradeActivityAnalyzer | zero trades in bar | `trades_{tf} == 0`; no division-by-zero |
| GeneralAccumulatorsActor | vol_divergence before VolumeAnalyzer has stats | `trades_{tf}_vol_divergence = None` |
