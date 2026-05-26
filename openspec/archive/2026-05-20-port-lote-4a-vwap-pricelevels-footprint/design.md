# Lote 4a Design — port-lote-4a-vwap-pricelevels-footprint (Fase 2)

**Change:** `port-lote-4a-vwap-pricelevels-footprint`
**Status:** Design
**Date:** 2026-05-20
**Dependencies:** proposal (engram `sdd/port-lote-4a-vwap-pricelevels-footprint/proposal`, #1051) · explore (#1050)
**Templates:** `openspec/archive/2026-05-20-port-lote-3-orderflow-detectors/design.md`; `backend_nautilus/indicators/orderflow/absorption_actor.py` (standalone + seed); `backend_nautilus/indicators/orderflow/cvd_actor.py` (`_seed_tf_from_df` 1m→TF resample); `backend_nautilus/indicators/general/ohlcv_actor.py` (Bar-driven publish)
**Master sources (READ-ONLY):** `backend/indicators/general/{vwap.py,price_levels.py}`, `backend/indicators/orderflow/footprint.py`, `backend/indicators/general/module.py`

---

## 1. Executive Summary

Lote 4a ports 3 **self-contained** price/levels indicators into the Nautilus worktree as **3 standalone Actors**, reusing the `absorption_actor.py` glue pattern (calculator copied verbatim, Actor is dumb glue) and the `cvd_actor.py` parquet-resample seed pattern.

The defining new piece vs Lote 3 is the **shared 1m→1D klines aggregation for seed**. VWAP and PriceLevels both need ≥365 daily candles at `on_start`; master got them from a REST `get_klines("1d", 365)` call that does not exist in backtest. The make-or-break decision: **a single shared helper aggregates the 470d of `klines_1m` parquet into 1D OHLCV candles**, and BOTH the master-calc (harness ground truth) and the new Actor seed from that SAME aggregated 1D set (R1). Parity becomes parity-by-construction; the harness validates that the Actor does not alter the copied math, NOT that aggregation matches REST.

Three indicators, three cadences:

- **VWAPActor** — tick-driven session accumulator with **internal** daily reset (`now.date()` comparison inside `update_trade`, copied verbatim). Seeds 1D klines for the 1m/6m/1y rolling deques. Publishes on `on_trade_tick` (sim-time throttled) + `on_bar` 1D for `on_daily_close`.
- **PriceLevelsActor** — tick-driven (`update` + `get_breakout_indicators` on every tick) **and** bar-driven (`on_bar_close` confirms breakouts on the per-period confirmation TF). Internal period rollover (`_current_period_start`). Seeds 4 periods.
- **FootprintActor** — identical to `absorption_actor` shape: `add_trade` on `on_trade_tick`, `open_period`/`close_period` on `on_bar`, `seed_live_bar_from_klines` on `on_start`. Per-price `list[dict]` payload.

All resets are **boundary-internal to the copied calculator** — NOT replicated with Nautilus timers (unlike CVD). Replicating a reset in the Actor would create a second source of truth and drift risk. Keeping the reset inside the copied calc = parity by construction.

**Zero productive wall-clock leaks.** Every `datetime.now()` / `time.time()` in the 3 sources is a `ts_ms == 0` fallback that never fires in replay (the Actor always injects sim-time). They stay verbatim as defensive dead-paths (proposal carry-forward). Footprint's `_check_counter` throttle is sim-time-driven via `now_ts_ms=trade_ts_ms` — already deterministic.

---

## 2. File Layout

Confirmed from the prompt skeleton, matching the established convention (copied calc keeps the master filename; Actor carries `_actor`):

```
backend_nautilus/
├── indicators/
│   ├── general/
│   │   ├── vwap.py                  # NEW — copied calc (1 import edit: backend.config → none; vwap.py has NO config import → ZERO edits, see §2.1)
│   │   ├── vwap_actor.py            # NEW — VWAPActor(Actor)
│   │   ├── price_levels.py          # NEW — copied calc (ZERO edits — no backend.config import)
│   │   ├── price_levels_actor.py    # NEW — PriceLevelsActor(Actor)
│   │   └── ...
│   └── orderflow/
│       ├── footprint.py             # NEW — copied calc (1 import edit: backend.config TIMEFRAMES → local dict)
│       ├── footprint_actor.py       # NEW — FootprintActor(Actor)
│       └── ...
├── data/
│   └── klines_1d.py                # NEW — shared 1m→1D aggregation helper (§3, the make-or-break piece)
└── tests/
    ├── conftest.py                 # extend: 1D-aggregation fixture + assert_profile_equal helper
    ├── test_vwap_parity.py         # NEW
    ├── test_price_levels_parity.py # NEW
    └── test_footprint_parity.py    # NEW
```

### 2.1 Import-edit per copied calculator (the only lines that change vs master)

| File | Master import | Replacement | Net edits |
|---|---|---|---|
| `vwap.py` | none — uses only `collections.deque`, `datetime` | — | **ZERO** (fully standalone) |
| `price_levels.py` | none — uses only `math`, `datetime`, `enum` | — | **ZERO** (fully standalone) |
| `footprint.py` | `from backend.config import TIMEFRAMES` | local `TIMEFRAMES` dict copied from master `config.py` | **1 line** |

Confirmed by reading source: `vwap.py` and `price_levels.py` import nothing from `backend.*`. Only `footprint.py` imports `TIMEFRAMES`. R5 (copy drift) gate: `git diff` of each copied file vs master shows only the listed edit (or nothing for vwap/price_levels).

---

## 3. Klines 1D Seed Design (SHARED CONCERN — make-or-break)

### 3.1 The problem

Master (`module.py:205`) seeds VWAP + PriceLevels from `await self._rest.get_klines(interval="1d", limit=365)`. In Nautilus backtest there is no REST. We have 470 days of `klines_1m` parquet (`data/btcusdt/klines_1m/*.parquet`). We must aggregate 1m → 1D candles deterministically, and seed BOTH paths from the SAME aggregated set.

### 3.2 The helper: `backend_nautilus/data/klines_1d.py`

A single module-level function, reused by VWAPActor, PriceLevelsActor, AND the parity harness (so ground-truth master-calc gets byte-identical input):

```python
def aggregate_klines_1d(
    data_dir: str | Path,
    replay_start_ms: int,
) -> list[dict]:
    """Aggregate klines_1m parquet into 1D OHLCV candles closing STRICTLY
    before replay_start_ms (I-8). Returns oldest→newest list of dicts with
    keys: open, high, low, close, volume, timestamp (=day open_time ms).

    Aggregation per UTC day (open_time // 86_400_000):
        open   = first 1m open   (by open_time)
        high   = max  1m high
        low    = min  1m low
        close  = last 1m close   (by open_time)
        volume = sum  1m volume
        timestamp = day_open_time_ms (00:00:00 UTC of that day)
    """
```

Mirrors `cvd_actor._seed_tf_from_df` but with full OHLCV aggregation (CVD only needed sum-volume + last-close). Implementation:

```python
df = pd.concat([pd.read_parquet(f) for f in sorted(files)], ignore_index=True)
df = df.sort_values("open_time").reset_index(drop=True)
df["day"] = (df["open_time"] // 86_400_000) * 86_400_000
g = df.groupby("day", sort=True).agg(
    open=("open", "first"), high=("high", "max"), low=("low", "min"),
    close=("close", "last"), volume=("volume", "sum"),
)
klines = [
    {"open": float(r.open), "high": float(r.high), "low": float(r.low),
     "close": float(r.close), "volume": float(r.volume), "timestamp": int(day)}
    for day, r in g.iterrows()
    if day + 86_400_000 <= replay_start_ms   # I-8: day fully closes before replay_start
]
return klines
```

**I-8 boundary:** a 1D candle's close-time is `day_open_ms + 86_400_000`. Seed only days where `close_time <= replay_start_ms` (strictly-before in the close sense; the day-of replay_start is NOT seeded — it builds live from replay trades). For VWAP this is correct: the session deque arrives empty and fills from replay; the 1m/6m/1y deques carry only fully-closed prior days. For PriceLevels the `daily`/`quarterly` periods build live (master never seeded them either); only `weekly/monthly/semiannual/annual` are seeded from the aggregated tail slices.

### 3.3 How each Actor consumes it

```python
# VWAPActor.on_start
klines_1d = aggregate_klines_1d(self._data_dir, self._replay_start_ms)
self._calc.initialize_from_klines(klines_1d)            # fills 1m/6m/1y deques

# PriceLevelsActor.on_start
k = aggregate_klines_1d(self._data_dir, self._replay_start_ms)
self._calc.initialize_from_klines("annual",     k[-365:])
self._calc.initialize_from_klines("semiannual", k[-180:])
self._calc.initialize_from_klines("monthly",    k[-30:])
self._calc.initialize_from_klines("weekly",     k[-7:])
# quarterly + daily: NOT seeded (master parity — built live)
```

**`replay_start_ms` injection:** like `absorption_actor.seed_history(replay_start_ms=...)`, the Actor takes `replay_start_ms` as a constructor arg (the harness passes the BacktestEngine start). VWAP/PriceLevels seed in `on_start` (after construction, before first tick) — same lifecycle slot as absorption.

### 3.4 Footprint seed (NOT 1D — raw 1m of active period)

Footprint is different: it seeds the **live bucket** of each TF with raw 1m klines of the period currently in progress at `replay_start_ms`, via `seed_live_bar_from_klines(tf, klines_1m)`. Required pre-step: `open_period(tf, period_start_ms)` must be called first to materialize the bucket (the method returns 0 if `_active[tf] is None`).

```python
# FootprintActor.on_start
for tf in _ALL_TFS:
    period_start_ms = _period_start_for(tf, self._replay_start_ms)  # floor to TF boundary
    self._calc.open_period(tf, period_start_ms)
    klines_1m = _load_1m_in_window(self._data_dir, period_start_ms, self._replay_start_ms)
    self._calc.seed_live_bar_from_klines(tf, klines_1m)  # idempotent
```

`_load_1m_in_window` returns 1m klines with `open_time >= period_start_ms AND close_time <= replay_start_ms` (only fully-closed 1m bars inside the active period; the in-progress 1m bar fills from replay trades). Each kline needs `low/high/volume/taker_buy_base_vol` (parquet column `taker_buy_volume` → rename to `taker_buy_base_vol`, same as CVD). Idempotency guard (`_seeded_from_klines[tf]`) prevents double-seed.

---

## 4. Per-Actor Design

All 3 subclass `Actor` directly (NOT `BaseAccumulatorActor`): none has a calendar reset needing timers — resets are boundary-internal to the copied calc.

### 4.1 VWAPActor (tick + 1D bar, session reset internal)

**Calculator surface:** `initialize_from_klines(klines_1d)` (seed); `update_trade(trade)` accumulates session pv/v/pv² with internal daily reset on `now.date()` change; `on_daily_close(kline)` appends a closed 1D candle to the rolling deques + recalcs 1m/6m/1y VWAPs; `get_indicators()` returns 22 keys (session VWAP + 3 rolling VWAPs + std bands + positions + 5 session-level taps).

**Subscriptions:** `TradeTick` + `1D` BarType only (no 5m/15m/1h/4h needed — the only bar-close consumer is `on_daily_close`).

**`on_trade_tick`:**
```python
ts_ms = tick.ts_event // 1_000_000
trade = {"price": float(tick.price), "quantity": float(tick.size), "timestamp": ts_ms}
self._calc.update_trade(trade)
if ts_ms - self._last_pub_ms >= TRADE_PUBLISH_THROTTLE_MS:   # 250ms sim-time, mirrors master
    self._last_pub_ms = ts_ms
    self._publish(self._calc.get_indicators(), ts_event=tick.ts_event)
```
Publish throttle = 250ms sim-time, mirroring master `module.py TRADE_PUBLISH_THROTTLE_S=0.25`. Keys on `ts_ms` (deterministic), never wall-clock. The internal daily reset is driven by `trade["timestamp"]` inside `update_trade` — fires deterministically when a trade crosses UTC midnight. NO Actor-side reset.

**`on_bar` (1D only):** master's `_run_daily_close_followups` calls `vwap.on_daily_close(kline)` with the closed 1D OHLCV. In Nautilus the `Bar` carries OHLC directly:
```python
def on_bar(self, bar):                 # only 1D subscribed
    kline = {"open": float(bar.open), "high": float(bar.high),
             "low": float(bar.low), "close": float(bar.close),
             "volume": float(bar.volume)}
    self._calc.on_daily_close(kline)
    self._publish(self._calc.get_indicators(), ts_event=bar.ts_event)
```
This is an improvement over master (no separate OHLCV calc read). **Parity note:** master appended the 1D candle from the aggregator's period data; the harness must feed the master-calc the SAME 1D candle (built from the same bar) at the same close time.

**Published keys (22, flat):** `vwap_session`, `vwap_1m/6m/1y`, `price_vs_vwap_*_pct` (4), `price_above_vwap_*` (4), `vwap_session_position`, `vwap_session_{1,2}sd_{upper,lower}` (4), `vwap_session{,_1sd_upper,_1sd_lower,_2sd_upper,_2sd_lower}_tap` (5).

### 4.2 PriceLevelsActor (tick + per-period-TF bar)

**Calculator surface:** `initialize_from_klines(period, klines)` (seed 4 periods); `update(price, ts_ms)` updates high/low per period, handles internal rollover (`_current_period_start`), tap detection, breakout level-crossing → returns level dict; `get_breakout_indicators(ts_ms)` returns tap+breakout bools; `on_bar_close(tf, close, high, low, ts)` confirms/rejects breakouts when `tf == BREAKOUT_CONFIRM_TF[period]`.

**Confirmation-TF map (from `price_levels.BREAKOUT_CONFIRM_TF`):** daily→5m, weekly→5m, monthly→15m, quarterly→1h, semiannual→1h, annual→1h. So `on_bar_close` is only meaningful for 5m/15m/1h bars. **Subscribe `TradeTick` + 5m/15m/1h BarTypes** (4h/1D not needed — no period confirms on them). Skipping 4h/1D bars is safe and a cost win.

**`on_trade_tick`:**
```python
ts_ms = tick.ts_event // 1_000_000
price = float(tick.price)
level_data = self._calc.update(price, ts_ms)
brk = self._calc.get_breakout_indicators(ts_ms)
if ts_ms - self._last_pub_ms >= TRADE_PUBLISH_THROTTLE_MS:   # 250ms sim-time
    self._last_pub_ms = ts_ms
    self._publish({**level_data, **brk}, ts_event=tick.ts_event)
```

**`on_bar` (5m/15m/1h):** the Bar carries OHLC directly (R3 mitigation — no OHLCV calc, master read `ohlcv.on_period_close`):
```python
def on_bar(self, bar):
    tf = _bar_type_to_tf(bar.bar_type)        # 5m|15m|1h; else return
    ts_ms = bar.ts_event // 1_000_000
    brk = self._calc.on_bar_close(tf, float(bar.close), float(bar.high),
                                  float(bar.low), ts_ms)
    # on_bar_close returns only newly-confirmed keys; merge with full breakout view
    full = self._calc.get_breakout_indicators(ts_ms)
    self._publish({**full, **brk}, ts_event=bar.ts_event)
```
**Parity-critical detail (R3):** master's `on_bar_close` uses the close TF's OHLC; Nautilus `Bar.close/high/low` for a 5m bar is exactly that. Harness must drive the master-calc `on_bar_close` with the SAME OHLC from the SAME bar at the SAME ts. Breakout SM confirms only at the correct TF bar — Nautilus time-ordering guarantees the tick `update` (which sets PENDING) precedes the bar `on_bar_close` (which confirms).

**Published keys (per-period × 6 periods):** `price_high/low/range/prev_high/prev_low_{period}` + `price_position_{daily,weekly,monthly}_pct` + `price_{high,low}_{period}_tap` + `price_{high,low}_{period}_breakout` + `price_{high,low}_{period}_breakout_false`. ~80 keys total.

### 4.3 FootprintActor (tick + bar, per-price list[dict] — absorption mold)

**Calculator surface:** `open_period(tf, period_start_ms)`; `add_trade(trade)` accumulates per-price bins for all TFs + throttled naked-VPOC check (sim-time via `now_ts_ms`); `close_period(tf, period_start)` builds enriched profile, registers VPOC, returns result dict; `seed_live_bar_from_klines(tf, klines_1m)` (seed); `get_all_indicators(tf)` returns 8 keys.

**Subscriptions:** `TradeTick` + all 5 BarTypes (footprint runs every TF; `close_period` fires on each).

**`on_trade_tick`:**
```python
ts_ms = tick.ts_event // 1_000_000
trade = {"price": float(tick.price), "quantity": float(tick.size),
         "is_buyer_maker": tick.aggressor_side == AggressorSide.SELLER,
         "timestamp": ts_ms}
self._calc.add_trade(trade)
```
No publish per tick — footprint is bar-close state. (Live keys `get_live_indicators`/`get_current_vpoc` are best-effort per proposal §scope; NOT published in the backtest path. Documented omission.)

**`on_bar` (all 5 TFs):** the period boundary mirrors `cvd_actor` derivation:
```python
def on_bar(self, bar):
    tf = _bar_type_to_tf(bar.bar_type)
    bar_close_ms = bar.ts_event // 1_000_000
    period_start_ms = bar_close_ms - TIMEFRAMES[tf] * 1000
    self._calc.close_period(tf, period_start_ms)         # builds profile, registers VPOC
    self._calc.open_period(tf, bar_close_ms)             # open the next period bucket
    ind = self._calc.get_all_indicators(tf)
    self._publish(ind, ts_event=bar.ts_event)            # incl. list[dict] profile
```
**Critical ordering:** `close_period` then `open_period` for the next bar — `add_trade` requires an active bucket. The first `open_period` of each TF happens in `on_start` (seed). Subsequent ones happen right after each `close_period`. The bucket for period N+1 must exist before the first tick of period N+1 arrives — Nautilus delivers the bar-close for period N before the first tick of N+1 (time-ordered), so opening N+1 inside `on_bar` is safe.

**Published keys (8 per TF × 5 = 40):** `footprint_vpoc/vah/val/poc_delta_{tf}` (scalars), `footprint_profile_{tf}` (list[dict]), `footprint_single_prints_{tf}` (list[dict]), `footprint_high_vol_nodes_{tf}` / `footprint_low_vol_nodes_{tf}` (list[float]).

---

## 5. Footprint Payload (`footprint_profile_{tf}` = list[dict])

Each profile element (from `_build_profile`, sorted by `price` ascending):

| field | type | parity rule |
|---|---|---|
| `price` | float | byte-exact (multiple of $10 grid) |
| `buy_vol` | float | `< 1e-9` |
| `sell_vol` | float | `< 1e-9` |
| `total_vol` | float | `< 1e-9` |
| `trade_count` | int | exact |
| `delta` | float | `< 1e-9` |
| `buy_pct` / `sell_pct` / `share_pct` | float | `< 1e-9` |
| `dominant_side` | str (`BUY`/`SELL`/`NEUTRAL`) | exact |
| `is_vpoc` | bool | exact |

**Publish to RegistryAdapter:** flat — `self._registry.set("footprint_profile_5m", list_of_dicts)`. `RegistryAdapter._store` is a plain dict; it stores `list[dict]` natively (proven by Lote 3 imbalance/trapped zones). NO `set_*_snapshot` method. `FootprintSnapshot(NautilusData)` carries `indicators: dict` (full payload) for the A/B harness to subscribe to — same mold as `AbsorptionSnapshot`.

**Scalar parity:** `footprint_vpoc/vah/val_{tf}` are discrete $10-grid prices → **byte-exact** (no float tolerance). The value-area-70% walk is deterministic (same input → same VAH/VAL). `footprint_poc_delta_{tf}` is a float → `< 1e-9`.

**`assert_profile_equal` helper (conftest, generalizes Lote 3 `assert_zones_equal`):**
```python
def assert_profile_equal(old, new, key, ts):
    assert len(old) == len(new), f"len {key}@{ts}"
    o = sorted(old, key=lambda x: x["price"])
    n = sorted(new, key=lambda x: x["price"])
    for zo, zn in zip(o, n):
        assert zo.keys() == zn.keys()
        for f, vo in zo.items():
            if isinstance(vo, float): assert abs(vo - zn[f]) < 1e-9, f"{key}.{f}@{ts}"
            else:                     assert vo == zn[f], f"{key}.{f}@{ts}"
```

---

## 6. A/B Test Harness (per indicator)

Same shape as Lote 3 §5. Both paths consume the SAME trade stream; bars from the SAME ticks. **Ground truth = master-calc fed the SAME aggregated 1D klines (R1), NOT REST.**

**Seed symmetry (R1, the most important harness invariant):**
```python
klines_1d = aggregate_klines_1d(fixture_dir, replay_start_ms)   # SAME for both paths
# old path:
mvwap = VWAPMultiPeriod();  mvwap.initialize_from_klines(klines_1d)
mpl = PriceLevelTracker()
mpl.initialize_from_klines("annual", klines_1d[-365:]); ... (semiannual/monthly/weekly)
# new path:
engine = BacktestEngine(...)
engine.add_actor(VWAPActor(registry, data_dir=fixture_dir, replay_start_ms=replay_start_ms))
```

**Old path (master, in-process):** drive the bare calc, calling the SAME methods at the SAME points the Actor would, passing the SAME sim-time:
- VWAP: `update_trade(trade)` per tick; throttle `get_indicators()` at 250ms sim-ms; `on_daily_close(kline)` at each 1D bar close.
- PriceLevels: `update(price, ts)` + `get_breakout_indicators(ts)` per tick (throttle 250ms); `on_bar_close(tf, c, h, l, ts)` at each 5m/15m/1h close.
- Footprint: `open_period` then `add_trade` per tick; `close_period`+`open_period`+`get_all_indicators` at each bar close (all 5 TFs); seed `seed_live_bar_from_klines` first.

**New path (Nautilus):** add Actor, add TradeTicks + Bars, subscribe to the typed Snapshot on `msgbus`, `engine.run()`.

**Comparison (key-by-key):**
```python
for ts, o in old.items():
    n = new[ts]
    for key, ov in o.items():
        nv = n.indicators[key]
        if   isinstance(ov, list):  assert_profile_equal(ov, nv, key, ts)  # footprint/single_prints
        elif isinstance(ov, float): assert abs(ov - nv) < 1e-9, f"{key}@{ts}"
        else:                       assert ov == nv, f"{key}@{ts}"
```

**Streams:**
- **Synthetic** — `_gen_trades(seed=1337)` from `backend/tests/test_backtest_determinism.py` + synthetic 1D seed candles. **Byte-exact** required on ALL keys (incl. footprint floats — synthetic volumes are exact).
- **Real day 2026-03-10** (Tuesday), `data/btcusdt/aggTrades/2026-03-10.parquet`, seeded from the real `klines_1m` aggregated to 1D. Assert after first bar close ≥ 15:00 UTC (TFs warmed). **`< 1e-9`** scalars; footprint VPOC/VAH/VAL byte-exact; profile element-wise.
- **PriceLevels extra:** a synthetic slice that crosses a breakout boundary (price pierces `prev_high` mid-bar → bar close confirms) to validate the SM confirms at the correct TF bar (R3).

**Performance target:** `< 5s` per Actor in the harness, or document the for-loop harness limit (proposal §acceptance).

---

## 7. Architectural Risks + Mitigations

| # | Risk | Mitigation | Owner |
|---|---|---|---|
| R1 | **1m→1D seed drift vs REST 1D** — VWAP 1m/6m/1y + annual/semiannual levels depend on 1D quality | Single `aggregate_klines_1d` helper feeds BOTH master-calc and Actor the SAME 1D set; ground truth = master-calc with that input, NOT REST. Harness asserts parity-by-construction. Document seed source as "aggregated klines", not "REST 1D" (§3) | apply |
| R2 | **Footprint nested `list[dict]` parity** breaks on iteration-order or float jitter | `assert_profile_equal`: sort by `price`, `< 1e-9` floats, exact int/str/bool; VPOC/VAH/VAL byte-exact on $10 grid (§5) | apply |
| R3 | **PriceLevels bar-close timing** — breakout SM confirms at wrong tick if Bar/tick desync | Nautilus delivers ticks + bars time-ordered; tick `update` (sets PENDING) precedes bar `on_bar_close` (confirms). Bar carries OHLC directly (no OHLCV calc). Subscribe ONLY the confirmation TFs (5m/15m/1h). Dedicated boundary-crossing test (§6) | apply |
| R4 | **Footprint open/close ordering** — `add_trade` with no active bucket drops trades | First `open_period` per TF in `on_start` (after seed); subsequent `open_period(next)` immediately after each `close_period` in `on_bar`. Nautilus delivers bar-close for period N before first tick of N+1 (§4.3) | apply |
| R5 | **Copy drift from master** | `git diff master -- backend/` empty; per-file diff vs master shows only the import edit (footprint) or nothing (vwap/price_levels) (§2.1) | tasks |
| R6 | **Path discipline** — prior agent wrote to master | Every write path starts with `C:\Users\ramir\Desktop\RTB-Flow-nautilus`; final gate asserts master `backend/` untouched | apply |

---

## 8. Open Questions — Resolved

| Q | Decision | Why |
|---|---|---|
| **klines_1d aggregation: helper location + exact agg?** | New module `backend_nautilus/data/klines_1d.py` with `aggregate_klines_1d(data_dir, replay_start_ms)`. Per UTC day (`open_time // 86_400_000`): open=first, high=max, low=min, close=last, volume=sum, timestamp=day_open_ms. Seed only days closing `<= replay_start_ms` (I-8). Reused by both Actors + harness. | Mirrors `cvd_actor._seed_tf_from_df` but full OHLCV. Shared module = single source of truth for the 1D set, kills R1 by construction. |
| **Copy verbatim — confirm?** | **YES.** `vwap.py` + `price_levels.py` = ZERO edits (no `backend.*` import). `footprint.py` = 1 import edit (`TIMEFRAMES` → local dict). | Same boundary as Lote 1/3; confirmed by reading source. |
| **VWAP class name?** | **`VWAPMultiPeriod`** — the single class in `vwap.py` (session + 1m/6m/1y + std bands + taps). NOT `VWAPCalculator` (does not exist). `vwap_multiperiod.py`'s `MultiPeriodVWAPCalculator` is a DISTINCT calc deferred to 4b — no collision (distinct key suffixes). | Confirmed by reading `vwap.py` + `module.py:23-24`. Proposal D0. |
| **Any Actor need `BaseAccumulatorActor`?** | **NO — all 3 standalone `Actor`.** | All resets boundary-internal to copied calc (VWAP `now.date()`, PriceLevels `_current_period_start`, Footprint via Bar). Replicating with timers = drift risk. |
| **Footprint live keys (`get_live_indicators`/`get_current_vpoc`)?** | **Port the methods (don't break the calc) but do NOT publish in backtest path.** Parity centered on `get_all_indicators`. | Live keys are 250ms-throttle realtime/UI state, not bar-close signal-engine state; per-tick cost, no backtest-parity edge (proposal §scope). |
| **Publish throttle for VWAP/PriceLevels tick path?** | **250ms sim-time** (`TRADE_PUBLISH_THROTTLE_MS=250`), keyed on `tick.ts_event//1e6`. | Mirrors master `module.py TRADE_PUBLISH_THROTTLE_S=0.25`. Harness old-path uses the SAME 250ms gate. Same pattern as Lote 3 sweep. |

---

## 9. Handoff to sdd-tasks

Ordered task outline (copy-before-actor; helper-before-actors):
1. `backend_nautilus/data/klines_1d.py` — `aggregate_klines_1d` helper + unit test (deterministic agg, I-8 boundary).
2. Copy 3 calculators: `vwap.py` (0 edits), `price_levels.py` (0 edits), `footprint.py` (1 import edit). Diff vs master to confirm.
3. `VWAPActor` + `VWAPSnapshot` (tick 250ms throttle + 1D bar `on_daily_close`; seed 1D).
4. `PriceLevelsActor` + `PriceLevelsSnapshot` (tick 250ms + 5m/15m/1h bar `on_bar_close`; seed 4 periods).
5. `FootprintActor` + `FootprintSnapshot` (tick `add_trade` + all-5-TF `close_period`/`open_period`; seed live bucket per TF).
6. `assert_profile_equal` helper in `conftest.py` + 1D-aggregation fixture.
7. Parity tests: vwap, price_levels (+ breakout-boundary test), footprint (+ element-wise profile).
8. Final gate: `git diff master -- backend/` empty; copied-calc diffs == listed edits; wire pytest targets.

All paths absolute under `C:\Users\ramir\Desktop\RTB-Flow-nautilus\`. Master `backend/` is READ-ONLY and untouched.
