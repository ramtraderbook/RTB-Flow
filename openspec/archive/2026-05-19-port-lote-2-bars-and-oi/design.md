# Lote 2 Design — OHLCV + BarStats + OpenInterest (port-lote-2-bars-and-oi)

**Change:** `port-lote-2-bars-and-oi`
**Phase:** Fase 2, Lote 2 (Módulo 3.0 General — bar-derived + OI)
**Status:** Design
**Date:** 2026-05-19
**Worktree:** `C:\Users\ramir\Desktop\RTB-Flow-nautilus` (branch `migrate/nautilus`)
**Dependencies:** proposal (engram `sdd/port-lote-2-bars-and-oi/proposal`, #1034); Lote 1 archived design (`openspec/archive/2026-05-19-port-lote-1-accumulators/design.md`).
**Template:** Lote 1 design — same "dumb glue actor, verbatim calculator" stance.

---

## 1. Executive Summary

- Port 3 calculators (OHLCV, BarStats, OpenInterest) into the Nautilus worktree as **3 Actors**: `OHLCVActor(BaseAccumulatorActor)`, `BarStatsActor(BaseAccumulatorActor)`, `OITrackerActor(Actor, standalone)`.
- One shared infra piece: **`OILookup`** — a byte-exact replica of `replay.py`'s OI lookup-dict mechanism, consumed by both BarStatsActor and OITrackerActor.
- Calculators copied **verbatim** from master with a single import edit each (drop `from backend.config import TIMEFRAMES`, inline a local `TIMEFRAMES`). Any parity divergence is therefore a glue bug, not a math bug.
- **Critical fidelity discovery (source-verified):** in master backtest, BarStats `oi_change` is **always 0.0** because `GeneralModule.on_period_close_sync` feeds `bar_stats.update_oi(self.oi.get_current()...)` and the OITracker's `_history_short` is NEVER populated in backtest (poll loop disabled). The `data["oi"]` from `_get_oi_for_period` only reaches the **orderflow** `OISignalDetector`, NOT BarStats/OITracker. Lote 2 must **replicate this exact reality** to keep parity (see §3.2, §3.3, §9-Q1). Our new Actors feed real OI from `OILookup`, which is a deliberate **fidelity IMPROVEMENT** that must be parity-gated against the master behavior it actually produces — not the behavior the master code *appears* to intend.
- OITrackerActor warms from OI parquet (not klines), driven on a deterministic 5m cadence so its rolling deques (short=30, long=48, week=336) fill at the same timestamps as a hypothetical fed run.
- `git diff master -- backend/` stays empty.

---

## 2. File Layout

Same convention as Lote 1: copied calculators keep the master filename; actors carry the `_actor` suffix.

```
backend_nautilus/
├── data/
│   └── oi_lookup.py                       # NEW — OILookup helper (shared, NOT an indicator)
├── indicators/
│   └── general/
│       ├── __init__.py                     # exists (Lote 1)
│       ├── ohlcv.py                         # NEW — copied calc (1 import edit)
│       ├── ohlcv_actor.py                   # NEW — OHLCVActor(BaseAccumulatorActor)
│       ├── bar_stats.py                     # NEW — copied calc (1 import edit)
│       ├── bar_stats_actor.py              # NEW — BarStatsActor(BaseAccumulatorActor)
│       ├── open_interest.py                # NEW — copied calc (ZERO logic edits, see below)
│       └── oi_tracker_actor.py             # NEW — OITrackerActor(Actor, standalone)
├── registry/
│   └── adapter.py                          # exists — EXTENDED: set_ohlcv/bar_stats/oi snapshots
└── tests/
    ├── conftest.py                          # exists — extend fixtures (oi_lookup fixture dir)
    ├── test_ohlcv_parity.py                # NEW
    ├── test_bar_stats_parity.py            # NEW
    ├── test_oi_tracker_parity.py           # NEW
    └── test_oi_lookup.py                   # NEW — equality vs replay.py construction
```

### OILookup location — DECIDED: `backend_nautilus/data/oi_lookup.py`

It is NOT an indicator and NOT a Nautilus Actor — it is a pure data-access helper (parquet → dict). It does not belong under `indicators/`. The proposal floated `indicators/general/oi_lookup.py`, but a dedicated `data/` package is the correct screaming-architecture home: it mirrors master's `backend/backtest/` data-loading layer and keeps `indicators/general/` exclusively for calculators+actors. When Funding/NetPositions return (carry-forward Option A custom-data), their replay sources live alongside it in `data/`.

### Import-edit per copied calculator

| File | Master import | Replacement |
|---|---|---|
| `ohlcv.py` | `from backend.config import TIMEFRAMES` | local module-level `TIMEFRAMES` dict |
| `bar_stats.py` | `from backend.config import TIMEFRAMES` | local module-level `TIMEFRAMES` dict |
| `open_interest.py` | `from backend.utils.logger import get_logger`; `TYPE_CHECKING import BinanceRESTClient` | replace `get_logger` with stdlib `logging.getLogger`; keep the `TYPE_CHECKING` import as-is (it never executes at runtime) — **no logic edits** |

`open_interest.py` keeps its `import asyncio` and `poll()`/`_poll_loop()`/`start_polling()` methods untouched even though the Actor never calls them — they are the live path the Actor defends against, NOT removes (same discipline as Lote 1's `aggressive.py` `time.time()`).

---

## 3. Per-Actor Design

### 3.1 OHLCVActor (standalone shape, inherits BaseAccumulatorActor)

Pure tick accumulator — identical shape to Lote 1's DeltaActor. The simplest of the three.

**Calculator surface (`ohlcv.py`):**
- `update(trade_dict)` → returns `{tf: {ohlcv_{tf}_open/high/low/close/volume/current}}`. Reads `trade["timestamp"]` (ms), `trade["price"]`, `trade["quantity"]`. No buy/sell split, no OI.
- `on_period_close(tf)` → last closed bar dict.
- `get_history(tf)` → list of closed bars.
- **No `seed_from_klines`** — OHLCV has NO warmup method in master. It builds bars purely from ticks. So OHLCVActor's `_seed_all()` is a **no-op** (mark all TFs warmed); it does NOT read klines.

**Keys (6 × 5 TFs = 30):** `ohlcv_{tf}_open`, `_high`, `_low`, `_close`, `_volume` (round 4), `_current` (full bar dict).

**`on_trade_tick(tick)`:**
```python
trade = {
    "timestamp": tick.ts_event // 1_000_000,   # ns → ms
    "price": float(tick.price),
    "quantity": float(tick.size),
}
result = self._calc.update(trade)              # advances bars; closes internally on TF rollover
# cache latest per-tf result for snapshot at bar close
```

**`on_bar(bar)`:** the calculator already closes bars internally inside `update()` on the first tick of the next period. The Actor uses `on_bar` only as the **snapshot trigger** for the just-closed TF: read `self._calc.update`'s latest result for that TF (the keys reflect the NEW current bar; the closed bar is in `get_history`). Publish `OHLCVSnapshot(ts_event, tf, keys)` to the bus + `registry.set_ohlcv_snapshot(tf, keys)`.

> **Bar-close timing note:** master OHLCV closes a bar lazily on the first trade of the next period (`ps > bar.period_start_ms`), NOT on a wall-clock boundary. The parity harness MUST compare at the same lazy-close points on both paths (drive the old calculator tick-by-tick; snapshot when a new period_start is observed). The Nautilus `on_bar` fires at the true bar boundary, which may differ by the gap until the first next-period tick — so the snapshot capture point for OHLCV is **"first tick whose period_start exceeds current"**, mirrored exactly in both paths. We do NOT rely on Nautilus bar timing for the closed-bar value; we rely on the calculator's own lazy close.

**No daily reset** (OHLCV has none). `enable_daily_reset=False`.

### 3.2 BarStatsActor (inherits BaseAccumulatorActor — the tricky one)

BarStats accumulates per-bar tick stats AND consumes OI via a side-channel. Two parity surfaces: pure-tick metrics (volume/delta/stddev/avg) and `oi_change`/`avg_oi_change`.

**Calculator surface (`bar_stats.py`):**
- `update_trade(trade)` → per-tick accumulate + lazy bar close + cached window stats. Returns 9 keys per TF.
- `update_oi(oi: float)` → sets `_last_oi = oi` and flags `_oi_updated[tf]=True` for ALL tfs.
- `push_period_bar(tf, data)` → vectorized-backtest path: appends a fully-formed closed bar from period data, bypassing tick accumulation.
- `get_history(tf, bars)` → closed bars.

**THE CRITICAL ORDERING (source: `module.py` `on_period_close_sync` 604-612):**
```python
# master order, per closed bar:
oi_current = self.oi.get_current()                       # OITracker
self.bar_stats.update_oi(oi_current.get("oi_current", 0.0))   # 1) inject OI FIRST
self.bar_stats.push_period_bar(timeframe, data)               # 2) finalize the bar AFTER
```
`update_oi` MUST run BEFORE the bar is finalized so `_period_oi_start` / `_last_oi` are correct for the bar's `oi_change`. Wrong order shifts OI change by one bar (proposal risk 3).

**Replication decision — which master path does BarStatsActor mirror?**

Master backtest uses the **`push_period_bar`** path (vectorized), NOT `update_trade`, because `process_trade()` is bypassed in precise/full (the `_needs_exact("bar_stats_4h_history")` branch). But the tick-driven `update_trade` path also exists (live + non-vectorized). For Nautilus parity we choose:

- **Tick path (`update_trade`) is the primary Actor path.** Nautilus delivers `TradeTick`s; `update_trade` is the natural fit and produces ALL 9 keys including the rolling window stats. The Actor calls `update_trade(trade)` on every tick.
- **OI injection happens in `on_bar`** (bar close), BEFORE the calculator's own lazy close consumes the new period. But `update_trade` closes the bar lazily on the FIRST tick of the next period — there is no separate "close" call. So OI must be injected at the right moment relative to that lazy close.

**Resolving the lazy-close vs OI-injection ordering (the make-or-break for `oi_change`):**

`update_trade` reads `self._last_oi` and `self._period_oi_start[tf]` at the lazy close (line 200-204). For the closed bar's `oi_change` to match master, `_last_oi` must hold the OI value that master would have at that close. Master injects OI on `on_period_close` (the bar boundary). Therefore:

1. On every Nautilus `on_bar(bar)` for tf, FIRST call `self._calc.update_oi(OILookup.get(period_start_ms))` where `period_start_ms` is the **closing** bar's period start.
2. The bar's lazy close then happens on the next tick's `update_trade`, reading the freshly-set `_last_oi`.

This re-creates the `update_oi → close` order. The Actor must inject OI keyed to the bar that is closing, BEFORE the next tick triggers the lazy close. Because Nautilus `on_bar` fires at the boundary and the next tick arrives after, the ordering holds naturally. **The parity harness pins this** by driving the old calculator with the identical `update_oi(lookup) → update_trade(next tick)` sequence.

> **Honest caveat:** master backtest feeds `update_oi(0.0)` (empty tracker), so master's real `oi_change` is 0.0 everywhere. Our Actor feeds the REAL OILookup value. The two diverge BY DESIGN. The parity test for `avg_oi_change` therefore validates against a **reference run of the old calculator driven with the SAME OILookup injection** (mirroring our injection order), NOT against the master backtester's degenerate 0.0 output. The pure-tick keys (volume/delta/stddev/avg_volume/avg_delta) ARE OI-independent and parity-test directly against the master backtester on any date. This split is documented in §6 and §7.

**Keys (9 × 5 TFs = 45):** `bar_stats_{tf}_current`, `_last`, `_avg_volume`, `_avg_delta`, `_avg_oi_change`, `_volume_stddev`, `_delta_stddev`, `_vol_vs_avg_pct`, `_delta_vs_avg_pct`. Plus master also sets `bar_stats_4h_history` (a list) — emit it too for full parity.

**Warmup:** master BarStats has NO `seed_from_klines`; its history fills from closed bars at runtime. So `_seed_all()` is a **no-op** (like OHLCV). The rolling window stats (`avg_volume`, stddev) only become non-None after `MIN_STDDEV[tf]` bars accumulate during replay — parity assertions for those keys start after that warmup-by-replay window (see §6 date/offset).

**No daily reset.** `enable_daily_reset=False`.

### 3.3 OITrackerActor (standalone Actor — does NOT inherit BaseAccumulatorActor)

OI is lookup-driven on a 5m cadence; it warms from OI parquet, not klines. The base class's tick-accumulate + kline-resample scaffolding does not apply. Subclass `Actor` directly (mirrors Lote 1's AggressiveActor judgment).

**Calculator surface (`open_interest.py`):**
- `poll()` → reads from `self._client` (REST). **Never called by the Actor** (no REST in backtest).
- `update_price(price)` → feeds `_price_history_short` + `_current_price` (for divergence/flush). Called per TradeTick.
- `get_current()` → returns `_last` (= `_history_short[-1]`) or the empty default.
- `_history_short/_history_long/_history_week`, `_calc_trend`, `_find_by_timestamp`, `_calc_divergence`, `_calc_flush` — all the math is reused unchanged.

**The injection problem:** the Actor cannot call `poll()` (no REST client). It must populate `_history_short` / `_history_long` / `_history_week` itself from OILookup, then recompute the 12 published indicators using the SAME logic `poll()` uses (lines 192-281). To avoid duplicating `poll()`'s body, the Actor extracts the post-fetch computation by **directly manipulating the deques and re-running the indicator computation**. Two clean options:

- **Option A (chosen): replicate `poll()`'s body inline in the Actor** by reading the calculator's deques and calling its public helpers. Specifically, the Actor appends to `tracker._history_short` (and conditionally `_history_long`/`_history_week` via `tracker._feed_history_week`), then calls the existing private helpers (`_calc_trend`, `_find_by_timestamp`, `_calc_divergence`, `_calc_flush`) to build the same 12-key dict. This keeps `open_interest.py` byte-verbatim (no new method added) at the cost of the Actor reaching into a few underscore-prefixed members.
- **Option B (rejected): add an `update_from_oi(oi, ts_ms)` method to the calculator.** Cleaner API but VIOLATES "copy verbatim" — it edits master logic. Rejected to preserve the zero-logic-edit invariant. (If reviewers prefer B, it is a one-method addition mirroring `poll()` minus the REST fetch; record as a follow-up if A proves too fragile.)

> **Decision:** Option A. The verbatim-copy invariant is the parity guarantee; reaching into `_history_short` from a thin Actor is acceptable glue. Document every touched member.

**Driving cadence (deterministic 5m):**
- Subscribe to the **5m BarType only** + TradeTicks.
- On each 5m `on_bar`, compute `period_start_ms = bar_close_ms - 300_000` (the bar's start), then `oi = OILookup.get(period_start_ms)`. Wait — match master's `_get_oi_for_period` which snaps the **period_start** of EACH closing TF. Master injects at every `on_period_close` (per TF), but the lookup snaps to 5m, so the effective resolution is 5m and the value at any timestamp within a 5m window is identical. Driving on the 5m bar gives exactly one OI sample per 5m boundary → fills `_history_short` at the same cadence master's poll would at 5m granularity.
- `update_price(float(tick.price))` on every TradeTick (for divergence/flush). Mirror master's `self.oi.update_price(trade["price"])` (module.py:446) called per trade.
- After appending the OI sample and recomputing, publish `OISnapshot(ts_event, keys)` + `registry.set_oi_snapshot(keys)`.

**Cadence parity contract:** the Actor must produce the **same number of OI samples at the same timestamps** as the reference (old calculator fed from the SAME OILookup on the SAME 5m boundaries). The deques (short=30, long=48 every 30min, week=336) then match. Parity test asserts deque contents at a known timestamp (proposal risk 2).

**Warmup from OI parquet (see §9-Q2):** OITracker's deques need pre-filling so the 1h/4h/day change lookups and percentiles are non-degenerate at backtest start. The Actor's `on_start` loads OILookup, then **pre-feeds the deques** with the 5m OI samples that precede the backtest start window: `_history_long` needs 48 × 30min = 24h; `_history_week` needs 336 × 30min = 7 days. **Decision:** pre-feed from OILookup the **7 days of 5m samples before `date_from`** (subsampled to 30min for long/week exactly as `poll()` would via the `LONG_SAMPLE_INTERVAL` gating in `_feed_history_week`). If <7 days of OI history exist before `date_from` (OI data starts 2026-02-13), feed whatever exists — parity is only asserted on dates where the reference has the same partial fill, so this matches by construction.

**Keys (12):** `oi_current`, `oi_trend_1h`, `oi_trend_4h`, `oi_change_1h_pct`, `oi_change_4h_pct`, `oi_change_day_pct`, `oi_high_24h`, `oi_low_24h`, `oi_percentile_24h`, `oi_percentile_week`, `oi_divergence` (dict), `oi_flush` (dict).

---

## 4. OILookup Helper Design

`backend_nautilus/data/oi_lookup.py` — byte-exact replica of `replay.py:724-740` + `_get_oi_for_period:1385-1393`.

```python
class OILookup:
    BASE_MS = 300_000   # 5 minutes

    def __init__(self, mapping: dict[int, float]) -> None:
        self._map = mapping

    @classmethod
    def from_parquet(cls, oi_history_dir: str | Path) -> "OILookup":
        """Replicate replay.py construction EXACTLY.
        - os.listdir(oi_history_dir) sorted by filename (NOT date-range filtered)
        - for each *.parquet: pd.read_parquet, df.itertuples(index=False)
        - mapping[int(row.timestamp)] = float(row.sum_open_interest)
        - swallow per-file exceptions (try/except pass) — same as master
        """
        mapping: dict[int, float] = {}
        if os.path.isdir(oi_history_dir):
            for fname in sorted(os.listdir(oi_history_dir)):
                if fname.endswith(".parquet"):
                    try:
                        df = pd.read_parquet(os.path.join(oi_history_dir, fname))
                        for row in df.itertuples(index=False):
                            mapping[int(row.timestamp)] = float(row.sum_open_interest)
                    except Exception:
                        pass
        return cls(mapping)

    def get(self, period_start_ms: int) -> float:
        """Replicate _get_oi_for_period EXACTLY.
        Returns 0.0 if the map is empty OR the snapped key misses.
        """
        if not self._map:
            return 0.0
        snap_ms = (period_start_ms // self.BASE_MS) * self.BASE_MS
        return self._map.get(snap_ms, 0.0)
```

**Parity-critical invariants (every one is byte-exact with master):**
1. Construction uses `os.listdir` + `sorted` on raw filenames — NOT `data_loader.load_oi_history` (which filters by date range and concatenates differently). Master builds the FULL map from ALL parquet files; OILookup must too.
2. `int(row.timestamp)` and `float(row.sum_open_interest)` — same casts, same column names. Later files overwrite earlier on duplicate timestamps (dict insertion order = sorted filename order = master order).
3. Per-file `try/except: pass` — a corrupt file is silently skipped in BOTH.
4. `get()` snaps to 5m via integer floor `(x // 300_000) * 300_000`, default `0.0`. The empty-map short-circuit returns `0.0` (matches `_get_oi_for_period`'s `if not oi_lookup: return {"oi": 0.0}`).

**Live/backtest asymmetry (documented, NOT fixed):** live OI = 60s REST poll callback; backtest OI = OILookup. This asymmetry exists in master too. Preserved deliberately. Symmetric Option-A custom-data path is carry-forward.

---

## 5. Type / Time Conversions (confirmed)

| From | To | Formula | Used by |
|---|---|---|---|
| `tick.ts_event` (ns) | legacy `timestamp` (ms int) | `// 1_000_000` | OHLCV/BarStats `update`/`update_trade` dicts |
| `bar.ts_event` (close, ns) | bar period_start (ms) | `(ts // 1_000_000) - TIMEFRAMES[tf]*1000` | OI 5m driving, BarStats OI injection key |
| `period_start_ms` | 5m-snapped lookup key | `(x // 300_000) * 300_000` | **OILookup.get only** (Actors pass RAW period_start) |
| OI parquet `sum_open_interest` | `oi` value | `float(...)` | OILookup map |
| OI parquet `timestamp` | map key | `int(...)` | OILookup map |
| `tick.price` | divergence price | `float(tick.price)` | OITracker `update_price` |

**Invariant:** Actors NEVER snap timestamps themselves — they hand RAW `period_start_ms` to `OILookup.get`, which owns the snapping. This guarantees there is exactly ONE snapping implementation (proposal risk 1 mitigation).

---

## 6. Parity Test Date Windows

| Indicator | Synthetic | Real-day | Notes |
|---|---|---|---|
| OHLCV | byte-exact | < 1e-9 any aggTrades date (use 2026-03-10) | No OI. Compare at lazy-close points (§3.1). |
| BarStats tick metrics | byte-exact | < 1e-9 any date | volume/delta/stddev/avg_volume/avg_delta. Assertions start after `MIN_STDDEV[tf]` bars replayed. |
| BarStats `avg_oi_change`/`oi_change` | synthetic w/ injected OI | reference run on date ≥ **2026-02-13** | Compared vs old calc driven with SAME OILookup injection order (NOT master's degenerate 0.0). Window: [2026-02-13, 2026-03-10]. |
| OpenInterest (OITracker) | synthetic OI series | < 1e-9 on date ≥ **2026-02-13** | Deques pre-fed from OILookup. All 12 keys incl. divergence/flush/percentiles. |
| OILookup map | exact equality | `{ts→oi}` dict + per-period lookup == replay.py | Standalone unit test, no date window. |

---

## 7. A/B Harness (per indicator)

Same shape as Lote 1 §7. Both paths consume the SAME stream.

**OHLCV / BarStats tick metrics — old path:**
```python
from backend.indicators.general.ohlcv import OHLCVCalculator   # master
calc = OHLCVCalculator()
for trade in stream:
    res = calc.update(trade)
    if new_period_start_observed(trade, tf):       # lazy-close point
        old[(tf, ps)] = snapshot_keys(res, tf)
```
**New path:** `BacktestEngine` + `OHLCVActor`, subscribe `OHLCVSnapshot`, capture at same points. Compare float < 1e-9, lists element-wise, dicts recursively.

**BarStats `oi_change` — reference path (NOT master backtester):**
```python
from backend.indicators.general.bar_stats import BarStatsCalculator
ref = BarStatsCalculator()
oi = OILookup.from_parquet(oi_dir)               # SAME helper the Actor uses
for trade in stream:
    if bar_boundary(trade, tf):
        ref.update_oi(oi.get(period_start_ms))    # inject FIRST (master order)
    ref.update_trade(trade)                       # lazy close reads the injected OI
```
The new path's `BarStatsActor` injects OI in `on_bar` then closes on next tick — identical sequence. This validates the ordering invariant (§3.2) AND the OILookup integration.

**OITracker — reference path:**
```python
tracker = OITracker(rest_client=None)             # never poll()ed
oi = OILookup.from_parquet(oi_dir)
prefeed_deques(tracker, oi, before=date_from)     # SAME prefeed the Actor does
for boundary_5m in boundaries:
    inject_oi_sample(tracker, oi.get(period_start), ts)   # mirror Actor's inline poll-body
    # recompute 12 keys via the same helper calls
    ref[ts] = recompute(tracker, ...)
```
New path drives `OITrackerActor` over 5m bars + ticks; compare 12 keys < 1e-9, deque contents at a known ts.

**OILookup equality test:**
```python
def test_oilookup_equals_replay():
    # Rebuild master's map via the EXACT replay.py snippet inline (os.listdir+itertuples)
    expected = build_via_replay_snippet(oi_dir)
    lookup = OILookup.from_parquet(oi_dir)
    assert lookup._map == expected                          # full dict equality
    for ps in sample_period_starts:
        snap = (ps // 300_000) * 300_000
        assert lookup.get(ps) == expected.get(snap, 0.0)    # per-period equality
    assert OILookup({}).get(123) == 0.0                      # empty-map default
```

**Streams:** synthetic `_gen_trades(seed=1337)` (byte-exact); real day 2026-03-10 for tick metrics; real day in [2026-02-13, 2026-03-10] for OI-dependent keys.

---

## 8. RegistryAdapter Extensions

Add three explode methods mirroring Lote 1's pattern (flat keys into the registry):
- `set_ohlcv_snapshot(tf, keys: dict)` — 6 keys/tf.
- `set_bar_stats_snapshot(tf, keys: dict)` + `set_bar_stats_history(history_list)` for `bar_stats_4h_history`.
- `set_oi_snapshot(keys: dict)` — 12 keys (no tf suffix; OI is global). Handles nested dict keys (`oi_divergence`, `oi_flush`) as-is (None-safe, already supported).

---

## 9. Open Questions — Resolved

| Q | Decision | Why |
|---|---|---|
| **OILookup location** | `backend_nautilus/data/oi_lookup.py` | Not an indicator/actor; pure data-access. Screaming-architecture home; future Funding/NetPositions replay sources colocate here. |
| **Does OITrackerActor warm from OI parquet? How many bars?** | YES — pre-feed deques from OILookup with the **7 days of 5m samples before `date_from`** (subsampled to 30min for long/week via the same `_feed_history_week` gating). If <7d exist (OI starts 2026-02-13), feed what exists; parity asserted only where reference has identical partial fill. | `_history_long` needs 48×30min=24h, `_history_week` needs 336×30min=7d for non-degenerate percentiles/changes. Without prefeed the first day's OI keys would be all-default and diverge from any reference that prefeeds. |
| **BarStats: copy verbatim — only TIMEFRAMES import changes?** | YES, confirmed by source. Only edit: `from backend.config import TIMEFRAMES` → local dict. All logic (`update_trade`, `update_oi`, `push_period_bar`, window cache) verbatim. | Single source of truth; any divergence is glue. |
| **OHLCV/BarStats fusion?** | NO — separate Actors (proposal §5, source-confirmed: BarStats does not read OHLCV output). | Independent parity surfaces; no intra-bar coupling. |
| **OITracker inherits BaseAccumulatorActor?** | NO — standalone `Actor` (5m-lookup driven, OI-parquet warmup, no kline resample). | Forcing it under base = mostly empty overrides. |
| **OITracker fed via verbatim calc or new method?** | Option A: Actor manipulates calc deques inline + reuses private helpers; `open_interest.py` stays verbatim. | Preserves zero-logic-edit invariant. Option B (`update_from_oi`) recorded as fallback if A is fragile. |
| **Parity target for OI-dependent keys?** | A **reference run of the old calculator driven with the SAME OILookup injection**, NOT the master backtester's degenerate `update_oi(0.0)` output. | Master backtest never feeds the OITracker (discovery §1); comparing to its 0.0 output would validate a bug, not fidelity. |

---

## 10. Architectural Risks + Mitigations

| # | Risk | Mitigation | Owner |
|---|---|---|---|
| R1 | **OILookup ≠ replay.py map** (column, cast, sort, snap, default differ) | OILookup replicates the EXACT replay.py snippet (`os.listdir`+`sorted`+`itertuples`+`int/float`); standalone equality test rebuilds master's map inline and asserts full-dict + per-period equality (§7). | apply |
| R2 | **OITracker cadence/deque drift** — wrong # OI samples or wrong timestamps breaks short=30/long=48/week=336 and 1h/4h/day lookups | Drive on deterministic 5m bar; prefeed deques from same OILookup; parity test asserts deque contents at a known ts vs reference (§3.3, §7). | apply |
| R3 | **`oi_change` one-bar shift** — OI injected AFTER bar finalize | `on_bar` injects `update_oi(OILookup.get(closing_period_start))` BEFORE the next tick's lazy close; harness pins the `update_oi → update_trade` order (§3.2). | apply |
| R4 | **Comparing OI keys to master's degenerate 0.0** would "pass" while hiding the real integration | Parity target is the old calc driven with the SAME OILookup injection, not the master backtester (§9-Q7, §7). Document the deliberate fidelity improvement. | apply |
| R5 | **BarStats stddev float reproducibility** — sample-stddev sum-of-squares order | Calculator copied verbatim (same summation order); byte-exact synthetic assertion + < 1e-9 real-day on tick metrics. | apply |
| R6 | **OHLCV lazy-close timing vs Nautilus bar boundary** | Snapshot capture point is the calculator's own lazy close ("first tick past period"), mirrored in both paths; do NOT depend on Nautilus bar timing for the closed value (§3.1). | apply |
| R7 | **Calculator copy drift from master** | Manual diff gate (Lote 1 precedent); only the documented import edit differs. | tasks |

---

## 11. Handoff to sdd-tasks

Ordered outline (deps respected — OILookup first, it gates two consumers):
1. Implement `backend_nautilus/data/oi_lookup.py` (`OILookup`) + `test_oi_lookup.py` (equality vs replay.py snippet). **Gate everything else on this.**
2. Copy `ohlcv.py` (import edit); implement `OHLCVActor` + `OHLCVSnapshot`; extend adapter; `test_ohlcv_parity.py`.
3. Copy `bar_stats.py` (import edit); implement `BarStatsActor` (tick path + OI injection order); extend adapter; `test_bar_stats_parity.py` (tick metrics on 2026-03-10; `avg_oi_change` vs reference-with-OILookup on a date ≥ 2026-02-13).
4. Copy `open_interest.py` (logger import edit, zero logic edit); implement `OITrackerActor` (5m cadence, deque prefeed, inline poll-body via Option A); extend adapter; `test_oi_tracker_parity.py` (12 keys + deque assertion on a date ≥ 2026-02-13).
5. Wire pytest targets into CI gate; manual `git diff master -- backend/` empty check.

All paths absolute relative to `C:\Users\ramir\Desktop\RTB-Flow-nautilus\`. Master `backend/` untouched.
