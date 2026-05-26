# Exploration: Lote 4b — VolumeProfile + VWAPMultiperiod

> Backfilled from Engram observation #1058 (`sdd/port-lote-4b-volprofile-vwapmulti/explore`).

## Scope
Two heaviest indicators in Fase 2 migration from master to Nautilus Actor pattern.

---

## 1. VolumeProfileCalculator (volume_profile.py, 981 lines)

### A. Sub-classes (5 classes)
- `_TapTracker` — cooldown-based tap detection (lines 81-116)
- `_VPCalculator` — trade-based calculator for 4h/1D/1W (lines 121-241). `seed_from_klines()` on line 211.
- `_KlineVPCalculator` — kline-based for 1M/6M/1Y (lines 246-378). `update_from_klines_1h` / `update_from_klines_1d`.
- `NakedVPOCTracker` — tracks untouched VPOCs; max daily=30, weekly=12, monthly=6 (lines 382-551).
- `VolumeProfileCalculator` — coordinator/facade (lines 556-981).

### B. Registry keys published (exact, from get_indicators())
Trade-based TFs (4h, 1D, 1W):
- `vpoc_{tf}`, `vah_{tf}`, `val_{tf}` (float)
- `vpoc_{tf}_position`, `vah_{tf}_position`, `val_{tf}_position` (str ABOVE/BELOW)
- `vpoc_{tf}_tap`, `vah_{tf}_tap`, `val_{tf}_tap` (bool)

Kline-based TFs (1M, 6M, 1Y): same pattern — vpoc/vah/val + position + tap.

Naked VPOCs:
- `naked_vpocs_daily` (list of dicts: price, timeframe, date_formed, volume, age_days)
- `naked_vpocs_weekly` (list)
- `naked_vpocs_monthly` (list)
- `naked_vpoc_daily_tap` (bool)
- `naked_vpoc_weekly_tap` (bool)
- `naked_vpoc_monthly_tap` (bool)
- `naked_vpoc_nearest` (dict: price, timeframe, date_formed, distance_usd, age_days)

IMPORTANT: `naked_vpoc_nearest_{side}_{tf}` keys that feed level_rejection come from
FOOTPRINT's NakedVPOCTracker (orderflow module), NOT from VolumeProfileCalculator.
VolumeProfileCalculator's naked VPOC system is separate. Porting 4b does NOT unblock level_rejection.
level_rejection is unblocked by FootprintActor (already ported in Lote 3).

### C. Seed recipe (EXACT multi-source, from module.py)
SQLite (live only, NOT in backtest):
- `_restore_vp_history()` → `load_history(bar_profiles, naked_vpocs)` — restores NakedVPOCTracker from DB.

Kline-based TFs:
1. `update_from_klines_1d(klines)` — 365 1D klines → feeds 6M (last 180) and 1Y (last 365).
   Called from `_load_klines()` which fetches REST "1d" limit=365.
   REUSE: `aggregate_klines_1d()` output works directly (same OHLCV structure).
2. `update_from_klines_1h(klines)` — 720 1h klines → feeds 1M profile.
   Called from `_load_vp_klines_1h()` which fetches REST "1h" limit=720.
   In backtest: need to derive 1h klines from 1m parquet (similar aggregate but hourly).

Trade-based TFs (seed for current bar only, not naked VPOCs):
3. `seed_trade_based("4h", klines_5m)` — 48 x 5m klines → fills 4h profile for current bar.
4. `seed_trade_based("1D", klines_1h_24)` — 24 x 1h klines → fills 1D profile for current bar.
5. `seed_trade_based("1W", klines_1h_168)` — 168 x 1h klines → fills 1W profile for current bar.

For backtest A/B harness:
- 1D source: `aggregate_klines_1d()` (already available, I-8 compliant).
- 1h source: `aggregate_klines_1h()` — NEEDS NEW HELPER (aggregate by hour from 1m parquet).
  Similar to `aggregate_klines_1d()` but grouping by `(open_time // 3_600_000)`.
- 5m source: `aggregate_klines_5m()` — NEEDS NEW HELPER (group by `open_time // 300_000`).

Naked VPOC state in backtest:
- NO SQLite in backtest. NakedVPOCTracker starts empty and accumulates from trade-driven bar closes.
- For short backtests the naked VPOC lists will be sparse.
- ACCEPTABLE for fidelity — live also starts from a set of historical naked VPOCs,
  but the indicator is still useful with empty history (live-equivalent on first boot without DB).

### D. State & persistence
- `_bar_profiles` deque per TF (maxlen=50 bars) — modest memory.
- `_profile` dicts (price → vol/buy/sell) — bounded by tick-size / price range (~few hundred bins max).
- `_klines` deques: 1M=720, 6M=180, 1Y=365 items — all bounded.
- NakedVPOCTracker lists: 30+12+6=48 items max.
- SQLite persistence for closed bars + naked VPOCs (live only, skipped in backtest).
- Bar-close reset: trade-based profiles reset per period close (`on_bar_close()` clears `_profile`).
- Kline-based: full rebuild on each `update_from_klines` call (stateless aggregation).

### E. Wall-clock leaks
- `datetime.now()` in `get_nearest()` line 508 → ONLY triggered if `now_ts_s is None` (Actor always passes sim-time).
- `datetime.now()` in `_calc_age_days()` line 927 → ONLY triggered if `_current_ts_ms == 0` (dead path once first trade arrives).
- NO leaks in hot path (`update_trade` uses `ts_ms/1000` throughout).
- Both fallbacks are dead paths in Actor context — same pattern as VWAPActor already handles.

### F. What makes it L-effort
1. Multi-source seed requires `aggregate_klines_1h()` helper (NEW) + `aggregate_klines_5m()` helper (NEW).
2. Two separate kline sources (1h and 1D) with different aggregation granularities.
3. NakedVPOCTracker state: no equivalent seed from klines (starts empty in backtest — acceptable).
4. SQLite persistence path must be entirely skipped in Actor (no async DB calls from Actor).
5. A/B harness must seed all 5 paths correctly to achieve byte-exact parity.
6. Bar-close detection: Actor needs 4h/1D/1W boundary detection (same pattern as bar_stats_actor but for VP).

**Effort: L** (primarily due to multi-source kline aggregation helpers + comprehensive seed harness).

---

## 2. MultiPeriodVWAPCalculator (vwap_multiperiod.py, 568 lines)

### A. Sub-classes (2)
- `_VwapTapTracker` — same pattern as `_TapTracker` (lines 21-59).
- `MultiPeriodVWAPCalculator` — main calculator (lines 61-568).

### B. Registry keys published (from get_indicators(), 44 keys)
Values: `vwap_weekly`, `vwap_monthly`, `vwap_semiannual`, `vwap_annual`.
Deviations: `vwap_weekly_dev`, `vwap_monthly_dev`, `vwap_semiannual_dev`, `vwap_annual_dev`.
Positions: `vwap_weekly_position`, `vwap_monthly_position`, `vwap_semiannual_position`, `vwap_annual_position`.
SD bands (4 per period × 4 periods = 16): e.g. `vwap_weekly_1sd_upper/lower`, `vwap_weekly_2sd_upper/lower`, ... (same for monthly/semiannual/annual).
Tap indicators (4 VWAPs + 16 bands = 20): `vwap_weekly_tap`, ..., `vwap_weekly_1sd_upper_tap`, ... etc.

### C. Inputs & warmup
Master initializes via `async initialize(rest_client)`:
- 720 x 1h klines → weekly (last 168) + monthly (all 720) accumulators.
- 365 x 1D klines → semiannual (last 180) and annual (all 365) deques.

In Actor (backtest):
- 1D source: `aggregate_klines_1d()` — REUSE DIRECTLY. Same keys (open/high/low/close/volume/timestamp).
- 1h source: NEW `aggregate_klines_1h()` helper (same as VP needs).

IMPORTANT: weekly/monthly VWAPs use a CUMULATIVE accumulator (`_cum_pv_weekly`, `_cum_v_weekly`)
RESET on period rollover. `initialize()` preloads the accumulator from historical klines.
In Actor: seed loads 720h klines → init accumulators → then `update_with_trade()` continues accumulation.
`_weekly_start` / `_monthly_start` datetimes are only used for elapsed_days comparison in `update_daily()`.
`update_daily()` is NOT called in backtest (needs live REST + `datetime.now()` rollover logic).

Rollover issue: In live, `update_daily()` resets weekly/monthly accumulators every 7/30 days using
`datetime.now()` comparisons. In Actor backtest, this rollover is ABSENT — accumulators grow indefinitely
for the backtest duration. For backtests < 30 days this is acceptable. For longer runs it accumulates
more history than the "last 30 days" window. Known acceptable deviation (cosmetic for strategy signals).

### D. Wall-clock leaks (SIGNIFICANT — requires Actor-side management)
CONFIRMED leaks in MultiPeriodVWAPCalculator:
- `initialize()` line 163: `self._weekly_start = datetime.now(...)` — NOT called in Actor.
- `initialize()` line 180: `self._monthly_start = datetime.now(...)` — NOT called in Actor.
- `initialize()` line 210: `self._initialized_at = datetime.now(...)` — metadata only, safe.
- `load_from_cached_klines()` line 246: `self._initialized_at = datetime.now(...)` — metadata only.
- `update_with_trade()` line 327: `now_s = datetime.now(...).timestamp()` — dead if trade_timestamp_ms > 0.
- `update_daily()` line 363: `now_s = datetime.now(...).timestamp()` — NOT called in Actor.
- `update_daily()` lines 399, 420, 426, 446: datetime.now() — NOT called in Actor.
- `get_indicators()` line 471: fallback `datetime.now()` — dead if `_last_ts_s > 0`.

ACTOR APPROACH: VwapMultiperiodActor does NOT call `initialize()` (async with REST).
Instead it implements a synchronous seed method that:
1. Calls `aggregate_klines_1h()` for 720 entries → manually sets `_cum_pv_weekly`, `_cum_v_weekly`, etc.
2. Calls `aggregate_klines_1d()` for 365 entries → populates `_klines_annual`/`_klines_semiannual` and calls `_calc_deque_with_sd()`.
3. Sets `_weekly_start` and `_monthly_start` to a NON-NULL sentinel (so the per-trade accumulation branch fires) — rollover NOT triggered in backtest.
4. Always passes `trade_timestamp_ms > 0` to `update_with_trade()`.
Dead paths: all datetime.now() calls are provably dead. HARD GATE test needed.

### E. Effort estimate: M
- No new complex logic, pure math.
- Main complexity: writing the sync seed method + `aggregate_klines_1h()` helper.
- Rollover-in-backtest deviation is an acceptable documented known difference.

---

## Critical answers

### 1. VolumeProfile seed recipe (exact)
```
Actor.on_start():
  klines_1d = aggregate_klines_1d(data_dir, replay_start_ms)  # REUSE existing
  klines_1h = aggregate_klines_1h(data_dir, replay_start_ms)  # NEW helper needed
  klines_5m = aggregate_klines_5m(data_dir, replay_start_ms)  # NEW helper needed

  vp.update_from_klines_1d(klines_1d)         # → 6M profile (last 180) + 1Y profile (last 365)
  vp.update_from_klines_1h(klines_1h[-720:])  # → 1M profile (720 klines)
  vp.seed_trade_based("4h", klines_5m[-48:])  # → 4h current bar (48 × 5m)
  vp.seed_trade_based("1D", klines_1h[-24:])  # → 1D current bar (24 × 1h)
  vp.seed_trade_based("1W", klines_1h[-168:]) # → 1W current bar (168 × 1h)
  # NakedVPOCTracker starts empty (no SQLite in backtest) — acceptable
```

### 2. naked_vpoc keys consumed by level_rejection
level_rejection reads `naked_vpoc_nearest_above_{tf}` and `naked_vpoc_nearest_below_{tf}` from the registry.
These are published by the ORDERFLOW module (footprint.NakedVPOCTracker), NOT by VolumeProfileCalculator.
VolumeProfileCalculator publishes a DIFFERENT naked VPOC system:
`naked_vpoc_daily_tap`, `naked_vpoc_weekly_tap`, `naked_vpoc_monthly_tap`, `naked_vpoc_nearest` (dict).

### 3. Does 4b fully unblock level_rejection?
NO. level_rejection is already unblocked by FootprintActor (Lote 3). VolumeProfileCalculator's
naked VPOC system is separate and not consumed by level_rejection.

### 4. SQLite in backtest
NOT needed. backtest uses klines seed only. NakedVPOCTracker starts empty and builds during replay.
SQLite paths (`load_history`, `_restore_vp_history`, `_schedule_vp_persist`) are all skipped in Actor.

### 5. vwap_multiperiod 1D source
YES, `aggregate_klines_1d()` is directly reusable. Same dict structure (open/high/low/close/volume).
BUT: a NEW `aggregate_klines_1h()` helper is needed for both VP and VwapMulti (weekly/monthly seeds).

### 6. Wall-clock leaks
volume_profile.py:
- line 508 (`get_nearest` fallback): dead in Actor (always passes now_ts_s).
- line 927 (`_calc_age_days` fallback): dead once first trade arrives.
vwap_multiperiod.py:
- Multiple datetime.now() calls — ALL dead paths in Actor context (documented above).
- `update_daily()` with datetime.now() is NOT called in Actor (no live REST).

---

## Port order & Actor granularity

### New shared helper (prerequisite):
`backend_nautilus/data/klines_1h.py` — `aggregate_klines_1h()` (group by hour).
`backend_nautilus/data/klines_5m.py` — `aggregate_klines_5m()` (group by 5-min).
OR: `aggregate_klines(interval_ms)` generic helper taking interval_ms parameter.

### Port order:
1. `aggregate_klines_1h()` + `aggregate_klines_5m()` helpers (or generic) — prerequisite.
2. VwapMultiperiodActor (M effort) — simpler, validates 1h kline helper.
3. VolumeProfileActor (L effort) — uses both 1h + 5m helpers + 1D, more complex seed.

### Actor granularity:
- VwapMultiperiodActor: single Actor wrapping MultiPeriodVWAPCalculator.
  Subscriptions: TradeTick (update_with_trade). `update_daily()` NOT implemented in Actor.
  The Actor never resets weekly/monthly accumulators during backtest.
- VolumeProfileActor: single Actor wrapping VolumeProfileCalculator.
  Subscriptions: TradeTick (update_trade) — bar boundary detection inline.
  NO async SQLite calls. NakedVPOCTracker starts empty.

---

## Red flags / blockers

1. NEW HELPER NEEDED: `aggregate_klines_1h()` (and 5m) — PREREQUISITE for both 4b Actors.
2. VwapMultiperiod rollover gap: weekly/monthly accumulator never resets during multi-week backtest.
   Monthly VWAP slightly off vs live for runs > 30 days. Documented acceptable deviation.
3. VolumeProfileActor NakedVPOCTracker empty start: for short backtests, naked_vpoc_nearest /
   naked_vpoc_daily_tap will be None/False for the first hours/days. Mirrors live boot without DB. Acceptable.
4. VP + VwapMulti do NOT unblock level_rejection (already unblocked by FootprintActor). No blocker for this lote.
5. Memory: VP profile dicts bounded (price range ÷ $10 tick ≈ few hundred bins). List publish acceptable overhead.
6. `compute()` called on every `get_indicators()` for trade-based TFs — slight CPU cost. Acceptable for Actor cadence.
