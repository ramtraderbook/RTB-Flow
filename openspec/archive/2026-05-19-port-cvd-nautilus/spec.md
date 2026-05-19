# CVDActor Specification — port-cvd-nautilus (Fase 1)

**Change:** `port-cvd-nautilus`
**Status:** Spec
**Date:** 2026-05-19

---

## Purpose

Specify the externally observable behavior of `CVDActor` and its supporting types (`CVDSnapshot`, `RegistryAdapter` stub). This is a new domain; full spec (not delta).

---

## Requirements

### Requirement: FR-1 — Trade Subscription

`CVDActor` MUST subscribe to `TradeTick` for `BTCUSDT-PERP.BINANCE` and to exactly 5 `BarType` instances (`5m`, `15m`, `1h`, `4h`, `1D`, all LAST/EXTERNAL) during `on_start()`.

#### Scenario: Subscription declared at start

- GIVEN `CVDActor` is started under a Nautilus kernel
- WHEN `on_start()` is called
- THEN the actor holds active subscriptions for `TradeTick[BTCUSDT-PERP.BINANCE]` and for each of the 5 BarTypes

---

### Requirement: FR-2 — Per-tick CVD Accumulation

On each `TradeTick`, `CVDActor` MUST accumulate CVD for all 5 TFs by adding `+quantity` if aggressor is buyer, `-quantity` if aggressor is seller. Accumulation MUST happen in the current in-progress bar of each TF.

#### Scenario: Polarity smoke — 4 trades alternating side

- GIVEN a fresh actor with no prior state
- WHEN 4 TradeTick events arrive: buy 1.0, sell 0.5, buy 0.25, sell 0.1
- THEN `cvd_5m` running total == `+1.0 - 0.5 + 0.25 - 0.1 == 0.65`

#### Scenario: First tick before any bar close

- GIVEN actor started, no bar close received yet
- WHEN first TradeTick arrives
- THEN actor accumulates into in-progress bar without error; no snapshot published yet

---

### Requirement: FR-3 — Bar-close Snapshot

On each `Bar` close event, `CVDActor` MUST snapshot the current CVD into `history[tf]` (rolling window of `CVD_HISTORY_BARS[tf]` entries) and immediately publish one `CVDSnapshot` for the corresponding TF.

#### Scenario: Snapshot appended to history

- GIVEN actor has processed N-1 bars for `5m`
- WHEN a `Bar` close event fires for `5m`
- THEN `history["5m"]` grows by 1 (capped at `CVD_HISTORY_BARS["5m"]`), and the oldest entry is evicted if at capacity

#### Scenario: Tick at exactly bar-close timestamp

- GIVEN a TradeTick with `ts_event == bar.ts_event`
- WHEN both events are processed in arrival order (tick first, then bar)
- THEN the tick is included in the closing bar's snapshot

---

### Requirement: FR-4 — 35-key Publication

On each bar close, `CVDActor` MUST publish one `CVDSnapshot` per TF containing exactly: `cvd`, `cvd_change`, `cvd_direction` (RISING/FALLING/FLAT), `cvd_divergence` (BULLISH/BEARISH/None), `cvd_divergence_bars_ago` (int or None), `cvd_divergence_strength` (STRONG/WEAK/None), `cvd_history`. The `RegistryAdapter` MUST explode each snapshot into 7 flat keys per TF (35 total).

#### Scenario: All 35 keys present after first bar per TF

- GIVEN all 5 TFs have each received at least one bar close
- WHEN `registry.get("cvd_5m")` through `registry.get("cvd_history_1D")` are called
- THEN all 35 keys return non-None values

---

### Requirement: FR-5 — Temporal Resets

`CVDActor` MUST schedule `TimeEvent` alerts in `on_start()` for:
- Daily 00:00 UTC → reset CVD accumulators for `5m` and `15m`
- Weekly Monday 00:00 UTC → reset CVD accumulator for `1h`
- Quarterly (Jan 1, Apr 1, Jul 1, Oct 1) 00:00 UTC → reset CVD accumulators for `4h` and `1D`

Additionally, `handle_trade_tick` MUST detect day-boundary crossing by comparing `ts_event // NS_PER_DAY` against the previously seen day value and trigger the daily reset if crossed (double safety net).

#### Scenario: Daily reset fires at 00:00 UTC

- GIVEN a stream crossing 00:00 UTC with prior CVD accumulation
- WHEN the `TimeEvent` for daily reset fires
- THEN `cvd_5m` and `cvd_15m` accumulators are set to 0 immediately

#### Scenario: Trade arrives before TimeEvent at reset boundary

- GIVEN a TradeTick whose `ts_event` is in day D+1, before the TimeEvent fires
- WHEN `handle_trade_tick` processes it
- THEN the day-crossing check resets 5m/15m before accumulating the tick

#### Scenario: Quarterly reset scope

- GIVEN Oct 1 00:00 UTC fires
- WHEN the quarterly TimeEvent is handled
- THEN `cvd_4h` and `cvd_1D` are reset; `cvd_5m`, `cvd_15m`, `cvd_1h` are NOT reset by this event

---

### Requirement: FR-6 — Warmup via Historical Bars

On `on_start()`, `CVDActor` MUST call `request_bars(bar_type, limit=CVD_HISTORY_BARS[tf])` for each of the 5 TFs. It MUST approximate trade CVD from kline data using `taker_buy_base_vol - (volume - taker_buy_base_vol)` (identical formula to legacy `seed_from_klines`). It MUST set `is_warmed_up = True` only after all 5 TFs complete their seed.

#### Scenario: Warmup completes with 5 TFs

- GIVEN `request_bars` returns valid bars for all 5 BarTypes
- WHEN all 5 seed callbacks complete
- THEN `actor.is_warmed_up == True` and `cvd_5m` equals the seeded value within floating-point rounding

#### Scenario: Warmup data unavailable

- GIVEN `request_bars` returns zero bars for one or more TFs
- WHEN `on_start()` completes
- THEN actor logs a WARNING and proceeds with zero-initialized CVD for the missing TF; `is_warmed_up` is still set to True after all 5 TF callbacks complete (graceful degradation, no crash)

---

### Requirement: FR-7 — RegistryAdapter Stub

`RegistryAdapter` MUST provide `set(key: str, value: Any) -> None` and `get(key: str) -> Any` backed by an in-memory dict. It MUST be injected into `CVDActor.__init__` (not imported as singleton). It MUST NOT require any external process or database.

#### Scenario: set/get roundtrip

- GIVEN a fresh `RegistryAdapter`
- WHEN `adapter.set("cvd_5m", 123.45)` is called
- THEN `adapter.get("cvd_5m") == 123.45`

#### Scenario: Missing key returns None

- GIVEN a fresh `RegistryAdapter`
- WHEN `adapter.get("nonexistent_key")` is called
- THEN the return value is `None` (no exception raised)

---

### Requirement: NFR-1 — Backtest Performance

A 1-day BTCUSDT-PERP backtest with `CVDActor` active (~270k ticks) MUST complete in under 5 seconds wall time on the development machine.

#### Scenario: Performance gate

- GIVEN 1 day of real BTCUSDT-PERP aggTrades loaded into Nautilus backtest engine
- WHEN the backtest runs with CVDActor active
- THEN elapsed wall time < 5.0s

---

### Requirement: NFR-2 — Parity vs Legacy System

`CVDActor` MUST produce values byte-exact to `CVDCalculator` on a deterministic synthetic stream. On real data post-warmup, maximum absolute deviation per numeric key MUST be < 1e-9; string keys (direction, divergence, divergence_strength) MUST be strictly equal.

#### Scenario: Synthetic parity (5k trades, seed=1337)

- GIVEN a synthetic stream of 5000 trades (seed=1337) with at least one daily and one weekly reset crossing
- WHEN both `CVDActor` (Nautilus) and `CVDCalculator` (legacy) process the identical event sequence
- THEN all 35 keys are `==` at every bar close (floats: `math.isclose(a, b, abs_tol=0, rel_tol=0)`, strings: strict `==`)

#### Scenario: Real-data parity (1 day post-warmup)

- GIVEN 1 day of real BTCUSDT-PERP aggTrades, warmup bars from prior days
- WHEN both systems process the same stream starting after warmup completes
- THEN `max(abs(v_actor - v_legacy))` < 1e-9 for all numeric keys; string keys strictly equal

---

### Requirement: NFR-3 — Zero Master Codebase Changes

No file under `C:\Users\ramir\Desktop\RTB-Flow-v1.0\backend\` SHALL be created, modified, or deleted as part of this change.

#### Scenario: Master diff is clean

- GIVEN the `migrate/nautilus` branch applied
- WHEN `git diff master -- backend/` is run from the worktree
- THEN output is empty

---

### Requirement: NFR-4 — Isolation Boundary

All new code for Fase 1 MUST reside exclusively under `backend_nautilus/` in the `RTB-Flow-nautilus` worktree.

---

## Edge Cases Summary

| Edge Case | Expected Behavior |
|-----------|-------------------|
| Tick `ts_event == bar.ts_event` | Tick included in closing bar (tick processed first by event order) |
| First tick, no bar closed yet | Accumulate silently; no snapshot published |
| TimeEvent fires between two ticks of same bar | Reset clears accumulator; subsequent ticks of that bar start from 0 |
| Daily + weekly reset same timestamp (Monday 00:00) | Both handlers fire; `cvd_1h` reset by weekly, `cvd_5m`/`cvd_15m` by daily; no double-reset of any single TF |
| Warmup `request_bars` returns 0 bars | Log WARNING, initialize CVD to 0, proceed; `is_warmed_up = True` after all callbacks |
| Quarterly reset coincides with weekly (Jan 1 is Monday) | Both TimeEvents fire; union of TFs are reset; no TF reset twice |
| Actor started mid-day | Warmup runs, first bar closes normally, no special handling needed |
