# Spec: port-lote-4a-vwap-pricelevels-footprint

## Purpose

Port 3 price/levels indicators (VWAP, PriceLevels, Footprint) from master
(`backend/indicators/general/vwap.py`, `backend/indicators/general/price_levels.py`,
`backend/indicators/orderflow/footprint.py`) to the NautilusTrader worktree as standalone
Actors. All new — no existing spec to delta against.

Artifact store: hybrid. Change: `port-lote-4a-vwap-pricelevels-footprint`. Date: 2026-05-20.

---

## Actors Summary

| Actor | Calculator | Keys published | Warmup |
|---|---|---|---|
| VWAPActor | VWAPMultiPeriod | 29 flat keys | klines 1m→1D aggregated (seed last 365d) |
| PriceLevelsActor | PriceLevelTracker | ~63 keys (see FR-PL-2) | klines per period: annual/semiannual/monthly/weekly |
| FootprintActor | FootprintCalculator | 8 keys × 5 TFs = 40 (closed-bar) + 18 × 5 TFs live = 90 | klines 1m seed_live_bar_from_klines per TF |

---

## Requirements — VWAPActor

### Requirement: FR-VA-1 Trade Accumulation (tick-driven, session reset)

VWAPActor MUST call `VWAPMultiPeriod.update_trade(trade)` on every `on_trade_tick` event,
passing a dict with `timestamp` (ms, from `tick.ts_event // 1_000_000`), `price` (float),
`quantity` (float). The calculator MUST reset the session accumulators (`_session_pv`,
`_session_v`, `_session_pv2`) when `now.date() != _session_start.date()`, driven by
the trade timestamp (sim-time). Wall-clock `datetime.now()` MUST NOT be used.

#### Scenario: Session accumulation

- GIVEN a TradeTick with `ts_event` mapping to 2026-03-10 12:00:00 UTC
- WHEN `on_trade_tick` fires
- THEN `_session_pv` and `_session_v` increase by `price * qty` and `qty` respectively
- AND `_session_pv2` increases by `price² * qty`

#### Scenario: Session reset at day boundary

- GIVEN `_session_start.date()` is 2026-03-10
- AND the next TradeTick has `ts_event` mapping to 2026-03-11 00:00:00 UTC
- WHEN `update_trade` is called
- THEN `_session_pv`, `_session_v`, `_session_pv2` are reset to 0.0
- AND `_session_start` is updated to 2026-03-11 00:00:00 UTC
- AND `vwap_session` restarts from the new trade

---

### Requirement: FR-VA-2 Daily Bar Close

VWAPActor MUST call `VWAPMultiPeriod.on_daily_close(kline)` on every `on_bar` event for
`BarType` corresponding to the 1D timeframe. The kline dict MUST contain `high`, `low`,
`close`, `volume`. This appends to `_klines_1y` (maxlen=365) and regenerates `_klines_6m`
(last 180) and `_klines_1m` (last 30), then recalculates `_vwap_1m`, `_vwap_6m`, `_vwap_1y`
via `(sum(tp*v) / sum(v))` where `tp = (high + low + close) / 3`.

#### Scenario: kline VWAP recalculation

- GIVEN a 1D bar closes
- WHEN `on_bar` fires for the 1D BarType
- THEN `on_daily_close(kline)` is called
- AND `vwap_1m`, `vwap_6m`, `vwap_1y` are recalculated via TP×Volume weighted average
- AND the update is reflected on next `get_indicators()` call

---

### Requirement: FR-VA-3 Tick-Driven Publish

VWAPActor MUST call `VWAPMultiPeriod.get_indicators()` and publish all 29 keys via
RegistryAdapter on every `on_trade_tick`. No bar-close publish is required for the
session VWAP — it is tick-continuous. kline VWAPs update on `on_daily_close` but are
included in the same 29-key snapshot.

#### Published keys (29 flat — from `get_indicators()` return value)

```
vwap_session           (float, rounded 2dp)
vwap_1m                (float, rounded 2dp)
vwap_6m                (float, rounded 2dp)
vwap_1y                (float, rounded 2dp)
price_vs_vwap_session_pct   (float, rounded 4dp)
price_vs_vwap_1m_pct        (float, rounded 4dp)
price_vs_vwap_6m_pct        (float, rounded 4dp)
price_vs_vwap_1y_pct        (float, rounded 4dp)
price_above_vwap_session    (bool|None)
price_above_vwap_1m         (bool|None)
price_above_vwap_6m         (bool|None)
price_above_vwap_1y         (bool|None)
vwap_session_position       (str|None: "ABOVE"|"BELOW")
vwap_session_1sd_upper      (float, rounded 2dp)
vwap_session_1sd_lower      (float, rounded 2dp)
vwap_session_2sd_upper      (float, rounded 2dp)
vwap_session_2sd_lower      (float, rounded 2dp)
vwap_session_tap            (bool)
vwap_session_1sd_upper_tap  (bool)
vwap_session_1sd_lower_tap  (bool)
vwap_session_2sd_upper_tap  (bool)
vwap_session_2sd_lower_tap  (bool)
```

> Note: 22 keys above + the 4 VWAP values + 4 `price_vs_*_pct` + 4 `price_above_*` = 29 total.
> Tap cooldown: 180s per level. Std-band formula: `sd = sqrt(pv2/v - vwap²)`.

#### Scenario: Tick publish with SD bands

- GIVEN VWAPActor has accumulated ≥1 trade in the current session
- WHEN `on_trade_tick` fires
- THEN `vwap_session` = `_session_pv / _session_v` rounded to 2dp
- AND `vwap_session_1sd_upper` = `vwap_session + sd` rounded to 2dp
- AND all 29 keys are set on RegistryAdapter

---

### Requirement: FR-VA-4 Klines Seed

VWAPActor MUST call `VWAPMultiPeriod.initialize_from_klines(klines)` in `on_start` with
daily klines aggregated from 1m data, where klines close STRICTLY before `replay_start_ms`
(invariant I-8). The seed MUST use at most the last 365 klines (1y window). Session
accumulators are NOT seeded — they reset from the first replay trade.

#### Scenario: kline VWAP seeded before replay

- GIVEN 365 daily klines are available before replay_start_ms
- WHEN `on_start` calls `initialize_from_klines(klines[-365:])`
- THEN `_klines_1y` contains up to 365 entries
- AND `_vwap_1m`, `_vwap_6m`, `_vwap_1y` are non-zero immediately at replay start
- AND `_session_pv = _session_v = _session_pv2 = 0.0` (not seeded)

#### Scenario: Insufficient history

- GIVEN fewer than 30 daily klines are available before replay_start_ms
- WHEN `on_start` calls `initialize_from_klines(klines)`
- THEN `_vwap_1m` is calculated from all available klines (< 30)
- AND `_vwap_6m` and `_vwap_1y` are also calculated from same (shorter) set
- AND no error is raised

---

## Requirements — PriceLevelsActor

### Requirement: FR-PL-1 Trade-Driven Level Tracking

PriceLevelsActor MUST call `PriceLevelTracker.update(price, ts_ms)` on every `on_trade_tick`
event with `price = float(tick.price)` and `ts_ms = tick.ts_event // 1_000_000`. The method
tracks `_high[period]` and `_low[period]` for all 6 periods (`PERIODS = ["daily", "weekly",
"monthly", "quarterly", "semiannual", "annual"]`), rolls over on period boundary
(`_current_period_start` driven by trade ts_ms, not wall-clock), and detects tap/breakout
state transitions.

#### Scenario: High/low tracking

- GIVEN PriceLevelsActor is tracking a daily period
- WHEN a TradeTick arrives with price > `_high["daily"]`
- THEN `_high["daily"]` is updated to the new price

#### Scenario: Period rollover on tick

- GIVEN `_period_start["weekly"]` is 2026-03-09 00:00 UTC
- AND a TradeTick arrives with ts_ms mapping to 2026-03-16 00:00 UTC
- WHEN `update(price, ts_ms)` is called
- THEN `_prev_high["weekly"]` = old `_high["weekly"]`
- AND `_high["weekly"]` and `_low["weekly"]` are reset to current price
- AND `_period_start["weekly"]` is updated to 2026-03-16 00:00 UTC

---

### Requirement: FR-PL-2 Trade-Driven Publish (main indicators)

PriceLevelsActor MUST publish the keys returned by `_build_indicators()` via RegistryAdapter
on every `on_trade_tick` (after calling `update()`). These are the period H/L/range/prev/position
indicators. Additionally, breakout+tap indicators from `get_breakout_indicators(ts_ms)` MUST
be published on the same tick.

#### Published keys from `_build_indicators()` — 6 periods × (5 per period) + 3 position = 33

Per period (6 periods: daily/weekly/monthly/quarterly/semiannual/annual):
```
price_high_{period}       (float)
price_low_{period}        (float, 0.0 if inf)
price_range_{period}      (float, rounded 2dp)
price_prev_high_{period}  (float, 0.0 if no prev)
price_prev_low_{period}   (float, 0.0 if no prev)
```

Position (only for daily/weekly/monthly — 3 keys):
```
price_position_daily_pct    (float, rounded 1dp)
price_position_weekly_pct   (float, rounded 1dp)
price_position_monthly_pct  (float, rounded 1dp)
```

#### Published keys from `get_breakout_indicators(ts_ms)` — 6 periods × 4 = 24 + 6 × 2 taps = 12 → 36

Per period:
```
price_high_{period}_tap           (bool)
price_low_{period}_tap            (bool)
price_high_{period}_breakout      (bool)
price_low_{period}_breakout       (bool)
price_high_{period}_breakout_false (bool)
price_low_{period}_breakout_false  (bool)
```

**Total: 33 + 36 = 69 keys** (some may overlap with on_bar_close keys; all published per tick).

#### Scenario: Tick-level publish

- GIVEN a TradeTick arrives
- WHEN `on_trade_tick` fires
- THEN `update(price, ts_ms)` is called
- AND all 69 indicator keys are set on RegistryAdapter

---

### Requirement: FR-PL-3 Bar-Close Breakout Confirmation

PriceLevelsActor MUST call `PriceLevelTracker.on_bar_close(timeframe, close, high, low, ts_ms)`
on each `on_bar` event for TFs that are breakout confirmation TFs:
`daily→5m`, `weekly→5m`, `monthly→15m`, `quarterly→1h`, `semiannual→1h`, `annual→1h`.

The return dict from `on_bar_close` may contain transient `price_high_{period}_breakout` and
`price_high_{period}_breakout_false` keys — these set the `breakout_confirmed` /
`false_breakout_confirmed` flags inside the calculator, which are then returned by the next
`get_breakout_indicators()` call.

#### Scenario: Breakout confirmed after 5m close

- GIVEN `_breakout["daily_high"].state = PENDING` with `reference_level = 84_000.0`
- AND a 5m bar closes with `close_price = 84_100.0 > 84_000.0`
- WHEN `on_bar_close("5m", close=84_100.0, ...)` is called
- THEN `bt_high.breakout_confirmed = True`
- AND the next `get_breakout_indicators()` returns `price_high_daily_breakout = True`

#### Scenario: False breakout

- GIVEN `_breakout["weekly_high"].state = FALSE_BREAKOUT_PENDING`
- AND a 5m bar closes with `close_price < reference_level`
- WHEN `on_bar_close("5m", ...)` is called
- THEN `price_high_weekly_breakout_false = True` is set inside the calculator

---

### Requirement: FR-PL-4 Klines Seed (4 periods, no quarterly/daily)

PriceLevelsActor MUST call `PriceLevelTracker.initialize_from_klines(period, klines)` in
`on_start` for periods: **annual** (last 365d), **semiannual** (last 180d), **monthly**
(last 30d), **weekly** (last 7d). Quarters/daily are NOT seeded (master parity — same
decision in master's `GeneralModule`). Klines MUST close STRICTLY before `replay_start_ms`
(invariant I-8). The seed sets `_high[period]`, `_low[period]`, and `_period_start[period]`.

#### Scenario: Annual seed high/low

- GIVEN 365 daily klines are available before replay_start_ms
- WHEN `initialize_from_klines("annual", klines[-365:])` is called
- THEN `_high["annual"] = max(k["high"] for k in klines[-365:])`
- AND `_low["annual"] = min(k["low"] for k in klines[-365:])`

#### Scenario: Quarterly and daily NOT seeded

- GIVEN on_start runs
- WHEN seed loop completes
- THEN `_high["quarterly"]` remains 0.0 and `_low["quarterly"]` remains math.inf
- AND `_high["daily"]` remains 0.0 (seeded from first replay trade, not klines)
- AND this matches master behavior (GeneralModule does not seed quarterly/daily)

#### Scenario: Seed boundary (no double-count)

- GIVEN the last kline in the seed set has `timestamp` just before `replay_start_ms`
- WHEN `initialize_from_klines` processes that kline
- THEN it IS included in the seed (closed before replay start)
- AND no kline with `timestamp >= replay_start_ms` is included

---

## Requirements — FootprintActor

### Requirement: FR-FP-1 Explicit Period Management (aggregator pattern)

FootprintActor MUST call `FootprintCalculator.open_period(timeframe, period_start_ms)` at
the START of each new bar period for all 5 TFs (`5m, 15m, 1h, 4h, 1D`). The period_start_ms
MUST be derived from the first trade tick's sim-time or from a Nautilus bar event that signals
a new period boundary. The calculator (not the Actor) is the authority of `_active[tf]` state.

#### Scenario: New period opened

- GIVEN no active bar for "5m" exists
- AND a new 5m period begins
- WHEN `open_period("5m", period_start_ms)` is called
- THEN `_active["5m"]` is a new `_ActiveBar` with `period_start_ms` and `period_end_ms = period_start_ms + 300_000`
- AND `_live_state["5m"] = "AWAITING_TRADES"`

---

### Requirement: FR-FP-2 Trade Accumulation

FootprintActor MUST call `FootprintCalculator.add_trade(trade)` on every `on_trade_tick`.
The trade dict MUST contain `timestamp` (ms, int), `price` (float), `quantity` (float),
`is_buyer_maker` (bool). For each TF, the price is discretized to `floor(price / 10) * 10`
($10 bins). Buy-side: `is_buyer_maker=False` → `slot["buy_vol"] += qty`. Sell-side:
`is_buyer_maker=True` → `slot["sell_vol"] += qty`. Both increment `trade_count`.

#### Scenario: Buy tick accumulation

- GIVEN `_active["5m"]` is open with `period_start_ms <= ts_ms < period_end_ms`
- AND a TradeTick with `is_buyer_maker=False`, `price=84_015.0`, `qty=0.01`
- WHEN `add_trade(trade)` is called
- THEN `_active["5m"].fp[84_010.0]["buy_vol"]` increases by 0.01
- AND `_active["5m"].fp[84_010.0]["trade_count"]` increases by 1

#### Scenario: Trade outside active period (discarded)

- GIVEN `_active["5m"].period_end_ms = T`
- AND a TradeTick has `ts_ms >= T`
- WHEN `add_trade(trade)` is called
- THEN the trade is logged as error and NOT accumulated in `_active["5m"]`

---

### Requirement: FR-FP-3 Bar-Close Publish (closed-bar indicators)

FootprintActor MUST call `FootprintCalculator.close_period(timeframe, period_start_ms)` on
each `on_bar` event for the matching TF, then call `get_all_indicators(timeframe)` and
publish all 8 keys per TF via RegistryAdapter.

#### Published keys per TF — closed-bar (8 × 5 TFs = 40 total)

```
footprint_vpoc_{tf}            (float — VPOC price, $10 grid, discrete)
footprint_vah_{tf}             (float — Value Area High, $10 grid)
footprint_val_{tf}             (float — Value Area Low, $10 grid)
footprint_profile_{tf}         (list[dict] — see profile payload below)
footprint_single_prints_{tf}   (list[dict]: [{from: float, to: float}])
footprint_poc_delta_{tf}       (float — buy_vol - sell_vol at VPOC level)
footprint_high_vol_nodes_{tf}  (list[float] — prices with total_vol > 2×avg, up to 10)
footprint_low_vol_nodes_{tf}   (list[float] — prices with 0 < total_vol < 0.5×avg, up to 10)
```

#### Profile payload — `footprint_profile_{tf}` element schema

Each element in the list is a dict with EXACTLY these keys (sorted by `price` ascending):

```python
{
    "price":        float,   # $10-grid bin price (discrete, exact)
    "buy_vol":      float,   # accumulated buyer volume in this bin
    "sell_vol":     float,   # accumulated seller volume in this bin
    "total_vol":    float,   # buy_vol + sell_vol
    "trade_count":  int,     # number of individual trades (0 for klines-seeded bins)
    "delta":        float,   # buy_vol - sell_vol
    "buy_pct":      float,   # buy_vol / total_vol * 100 (0.0 if total_vol == 0)
    "sell_pct":     float,   # sell_vol / total_vol * 100 (0.0 if total_vol == 0)
    "share_pct":    float,   # total_vol / bar_total_vol * 100
    "dominant_side": str,    # "BUY" | "SELL" | "NEUTRAL" (delta > 0, < 0, == 0)
    "is_vpoc":      bool,    # True only for the bin with max total_vol
}
```

#### Scenario: Bar-close publish

- GIVEN a 5m bar closes with trades in 3 bins (84_010, 84_020, 84_030)
- WHEN `close_period("5m", period_start_ms)` is called
- THEN `footprint_vpoc_5m` is the bin price with highest `total_vol` (exact float, $10 grid)
- AND `footprint_profile_5m` is a list of 3 dicts sorted by `price` ascending
- AND `footprint_vah_5m` and `footprint_val_5m` bound the 70% value area

#### Scenario: Empty bar (no trades)

- GIVEN `_active["5m"]` has no trades accumulated
- WHEN `close_period("5m", period_start_ms)` is called
- THEN `footprint_vpoc_5m = 0.0`, `footprint_vah_5m = 0.0`, `footprint_val_5m = 0.0`
- AND `footprint_profile_5m = []`
- AND `footprint_single_prints_5m = []`

---

### Requirement: FR-FP-4 Live Indicators Publish

FootprintActor MUST call `FootprintCalculator.get_live_indicators(timeframe)` and publish
all 18 live keys per TF via RegistryAdapter on every `on_trade_tick` (throttled at same
cadence or per-bar — match master behavior).

#### Published live keys per TF (18 × 5 TFs = 90 total)

```
footprint_live_profile_{tf}        (list[dict] — same schema as closed profile)
footprint_live_vpoc_{tf}           (float)
footprint_live_poc_delta_{tf}      (float)
footprint_live_state_{tf}          (str: "AWAITING_TRADES" | "ACTIVE")
footprint_live_start_ts_{tf}       (int|None — ms)
footprint_live_end_ts_{tf}         (int|None — ms)
footprint_live_elapsed_s_{tf}      (float, rounded 1dp)
footprint_live_remaining_s_{tf}    (float, rounded 1dp)
footprint_live_progress_pct_{tf}   (float, rounded 1dp, 0–100)
footprint_live_duration_s_{tf}     (float, rounded 1dp)
footprint_live_trade_count_{tf}    (int)
footprint_live_total_buy_{tf}      (float, rounded 6dp)
footprint_live_total_sell_{tf}     (float, rounded 6dp)
footprint_live_total_vol_{tf}      (float, rounded 6dp)
footprint_live_last_trade_ts_{tf}  (int|None — ms)
footprint_live_levels_{tf}         (int — number of $10 bins in active bar)
footprint_live_seeded_{tf}         (bool)
```

> Note: 17 keys listed above + `footprint_vpoc_live_{tf}` from `get_current_vpoc()` = 18 total.

---

### Requirement: FR-FP-5 klines Seed (seed_live_bar_from_klines)

FootprintActor MUST call `FootprintCalculator.seed_live_bar_from_klines(timeframe, klines_1m)`
in `on_start` for each TF, using 1m klines whose close time falls within the current active
period and STRICTLY before `replay_start_ms` (invariant I-8). The seed distributes volume
across $10 bins proportionally between `low_bin` and `high_bin` of each kline, using
`taker_buy_base_vol / volume` as the buy fraction. The method is idempotent — calling twice
is a no-op for the same TF.

#### Scenario: Seed applied once

- GIVEN `_seeded_from_klines["5m"] = False`
- AND 3 klines within the active 5m period are passed
- WHEN `seed_live_bar_from_klines("5m", klines)` is called
- THEN `_seeded_from_klines["5m"] = True`
- AND `_active["5m"].fp` has bins populated proportionally

#### Scenario: Seed idempotency

- GIVEN `_seeded_from_klines["5m"] = True`
- WHEN `seed_live_bar_from_klines("5m", klines)` is called again
- THEN the method returns 0 immediately with no changes

#### Scenario: trade_count not incremented from seed

- GIVEN seed is applied with 1m klines
- WHEN the profile is built from seeded bins
- THEN `trade_count` for seeded bins is 0 (klines data is synthetic volume distribution)

---

## Non-Functional Requirements

### NFR-1 Parity (synthetic, byte-exact)

For each Actor: feed identical synthetic trade/bar stream to both Actor and bare master
calculator. Assert **byte-exact** equality on all published keys:
- VWAP: floats byte-exact after `round(..., 2)` / `round(..., 4)`; bools and None exact.
- PriceLevels: floats byte-exact on H/L/range/pct; bools exact on tap/breakout.
- Footprint: `footprint_vpoc_{tf}`, `footprint_vah_{tf}`, `footprint_val_{tf}` byte-exact
  (discrete $10 grid, no float tolerance). `footprint_profile_{tf}` element-wise sorted by
  `price`; float fields `< 1e-9`; int/str/bool fields exact.

Synthetic streams MUST exercise:
- VWAP: multi-trade session with SD > 0; 1D bar close with kline recalculation.
- PriceLevels: period rollover (weekly), tap trigger (price ≤ tolerance of prev_high), breakout confirmation via 5m close.
- Footprint: ≥3 bins active, VPOC at non-edge bin, VAH/VAL spanning 70% volume.

### NFR-2 Parity (real-day, < 1e-9)

Feed 2026-03-10 aggTrades through Actor and bare master calculator with identical seed.
- Float keys: `abs(actor - master) < 1e-9`.
- VPOC/VAH/VAL: byte-exact (discrete $10 grid).
- list[dict] profile keys: sort by `price`, compare element-wise, float fields `< 1e-9`, int/str/bool exact.
- str/bool/None keys: exact equality.

### NFR-3 No Wall-Clock Leaks

VWAPActor MUST use `trade["timestamp"] / 1000` for `_last_ts_s` (sim-time). The fallback
`datetime.now(timezone.utc).timestamp()` at `vwap.py:192` MUST never fire in the Actor path.
PriceLevelsActor MUST use `tick.ts_event // 1_000_000` for `ts_ms`. FootprintActor MUST
derive `period_start_ms` from trade sim-time via `_period_bounds`, not from wall-clock.

#### Scenario: No wall-clock in VWAP (leak vwap.py:192)

- GIVEN VWAPActor is running in replay over ≥36h crossing 2026-03-10/11 UTC
- AND `time.time` and `datetime.now` are monkeypatched to raise `RuntimeError`
- WHEN `on_trade_tick` fires for any trade
- THEN `update_trade` and `get_indicators` execute without raising `RuntimeError`
- AND `_last_ts_s` is always `ts_ms / 1000` from the trade

### NFR-4 No Master Changes

`git diff master -- backend/` MUST be empty after all Actor files are written. All writes
are in `backend_nautilus/` of the worktree only.

### NFR-5 Performance (< 5s or documented)

Each Actor on the 2026-03-10 real-day for-loop harness MUST complete in < 5s, OR the
limitation MUST be documented as a harness limitation (not Actor logic), consistent with
Lote 3 precedent.

### NFR-6 Footprint Profile Parity — Documented

The `footprint_profile_{tf}` parity method (sort by price, floats `< 1e-9`, int/str/bool
exact) MUST be documented in the test file with a comment explaining why $10-grid prices are
compared exact (no tolerance needed for the `price` field itself).

---

## Edge Cases

| Case | Actor | Expected |
|---|---|---|
| Session reset exactly at 00:00:00.000 UTC | VWAPActor | `_session_pv/v/pv2` reset on that trade; `vwap_session` restarts from that tick |
| First trade of session: SD = 0 | VWAPActor | `sd = 0`; `vwap_session_1sd_upper = vwap_session + 0 = vwap_session`; tap check still runs |
| klines seed insufficient (< 30d) | VWAPActor | `_vwap_1m` calculated from all available; no error |
| PriceLevels period rollover on first trade of new period | PriceLevelsActor | Prev high/low saved, new high/low = current price, breakout state reset |
| Quarterly/daily not seeded | PriceLevelsActor | `_high["quarterly"] = 0.0`, `_low["quarterly"] = inf`; no crash on `_build_indicators` |
| Prev high/low = 0 (no history yet) | PriceLevelsActor | `_tap.check_tap` not called for that period; `price_high_{period}_tap = False` |
| Footprint empty bar (no trades in period) | FootprintActor | `close_period` returns `{}` → published keys default to 0.0 / [] |
| Seed with klines outside active period | FootprintActor | `seed_live_bar_from_klines` silently skips (bar is None or seeded already) |
| Trade outside active period window | FootprintActor | Logged as error, not accumulated; parity preserved |
| Footprint < 5 bins active | FootprintActor | `get_current_vpoc` returns `{footprint_vpoc_live_{tf}: 0.0, footprint_poc_delta_live_{tf}: 0.0}` |
| Value Area: single bin holds > 70% volume | FootprintActor | `val = vah = vpoc` (70% target satisfied immediately) |

---

## Invariants

| ID | Statement |
|---|---|
| I-8 | All klines seeds use ONLY klines that close STRICTLY before `replay_start_ms`. No overlap with the first replay bar. |
| I-A | VWAPActor session reset is driven by `trade["timestamp"]` (sim-time). `datetime.now()` MUST NOT be called in any path affecting indicator values. |
| I-B | FootprintCalculator `open_period` MUST be called before the first `add_trade` for each new period. Trades arriving before `open_period` are discarded with an error log. |
| I-C | `footprint_vpoc_{tf}`, `footprint_vah_{tf}`, `footprint_val_{tf}` are always on the $10 discrete grid (`floor(price / 10) * 10`). Float tolerance in parity tests is 0.0 (exact). |
| I-D | `seed_live_bar_from_klines` sets `trade_count = 0` for all seeded bins. No synthetic trade count inflation. |
| I-E | PriceLevels quarterly and daily periods are intentionally NOT seeded (master parity). Tests MUST assert this is expected behavior, not a missing seed. |
