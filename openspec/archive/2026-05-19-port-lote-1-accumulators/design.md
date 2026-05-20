# Lote 1 Accumulators Design — port-lote-1-accumulators (Fase 2)

**Change:** `port-lote-1-accumulators`
**Status:** Design
**Date:** 2026-05-19
**Dependencies:** proposal.md (engram `sdd/port-lote-1-accumulators/proposal`), explore (engram `sdd/port-lote-1-accumulators/explore`)
**Template:** Fase 1 `openspec/archive/2026-05-19-port-cvd-nautilus/design.md`

---

## 1. Executive Summary

Lote 1 ports 4 accumulator calculators from master into the Nautilus worktree as **3 Actors**, reusing the CVDActor glue pattern verbatim. Granularity is HYBRID (decided in proposal, not re-litigated): co-locate calculators in one Actor IFF one reads another's output inside the same `on_bar`. That fires exactly once — `TradeActivityAnalyzer` reads `VolumeAnalyzer`'s `volume_{tf}_percentile` per bar close — so those two fuse into `GeneralAccumulatorsActor`. `DeltaActor` and `AggressiveOrderTrackerActor` stay standalone.

Same architectural stance as Fase 1: **the actor is dumb glue, the calculator does not change.** Calculators are copied verbatim (one import edit: drop `from backend.config import ...`, inline local constants). Any parity divergence is necessarily a glue bug, not a math bug.

This change also lands **3 CVD carry-forward fixes** (publish_data on the bus, `data_dir` config injection, history-field parity in tests) and introduces a **`BaseAccumulatorActor`** to DRY the reset/warmup/snapshot scaffolding shared by Delta + CVD. The base-class decision is justified in §6.

---

## 2. File Layout

Confirmed and adjusted from the prompt skeleton. The prompt placed copied calculators at `delta.py` / `aggressive.py`; Fase 1 named the CVD copy `cvd.py` (the actor imports `from ...orderflow.cvd import CVDCalculator`). To keep the established convention, **calculator copies use the master filename** (`delta.py`, `aggressive.py`, `volume_analyzer.py`, `trade_activity.py`) and actors carry the `_actor` suffix. This matches the existing `cvd.py` + `cvd_actor.py` pair.

```
backend_nautilus/
├── indicators/
│   ├── __init__.py
│   ├── base_actor.py                       # NEW — BaseAccumulatorActor (see §6)
│   ├── orderflow/
│   │   ├── __init__.py                      # exists
│   │   ├── cvd.py                           # exists (Fase 1)
│   │   ├── cvd_actor.py                     # exists — MODIFIED (carry-forward fixes §5)
│   │   ├── delta.py                         # NEW — copied calc (1 import edit)
│   │   ├── delta_actor.py                   # NEW — DeltaActor(BaseAccumulatorActor)
│   │   ├── aggressive.py                    # NEW — copied calc (1 import edit)
│   │   └── aggressive_actor.py              # NEW — AggressiveOrderTrackerActor(Actor)
│   └── general/
│       ├── __init__.py                      # NEW — must be created
│       ├── volume_analyzer.py              # NEW — copied calc (1 import edit)
│       ├── trade_activity.py               # NEW — copied calc (1 import edit)
│       └── general_accumulators_actor.py   # NEW — GeneralAccumulatorsActor(Actor)
├── registry/
│   └── adapter.py                          # exists — EXTENDED with per-indicator set_*_snapshot methods
└── tests/
    ├── __init__.py                          # exists
    ├── conftest.py                          # exists — extend fixtures
    ├── test_delta_parity.py                # NEW
    ├── test_aggressive_parity.py           # NEW
    └── test_general_accumulators_parity.py # NEW
```

**Import-edit per copied calculator** (the only line that changes vs master):

| File | Master import | Replacement |
|---|---|---|
| `delta.py` | `from backend.config import TIMEFRAMES, DELTA_ACCUM_BARS_BY_TF, DELTA_ACCUM_LABEL_BY_TF` | local module-level dicts copied from master `config.py` |
| `aggressive.py` | none (`time`, `bisect`, `deque` only) | **zero edits** — fully standalone already |
| `volume_analyzer.py` | `from backend.config import TIMEFRAMES` | local `TIMEFRAMES` dict |
| `trade_activity.py` | `from backend.config import TIMEFRAMES` | local `TIMEFRAMES` dict |

`aggressive.py` keeps its `import time` — it is the wall-clock fallback we are defending against, NOT removing. The Actor's job is to never let the fallback fire.

---

## 3. Per-Actor Design

### 3.1 DeltaActor (standalone — near-identical to CVDActor)

The delta from CVDActor is purely cosmetic: different calculator class, different keys, a wider snapshot. Reuse the CVDActor lifecycle 1:1 via `BaseAccumulatorActor` (§6).

**Calculator surface (from `delta.py`):**
- `add_trade(trade_dict)` — same dict shape as CVD: `price`, `quantity`, `is_buyer_maker`, `timestamp` (note: master delta reads `trade["quantity"]` and `trade["is_buyer_maker"]`; it does NOT read a timestamp in `add_trade`, so the legacy dict key for time is irrelevant to delta — but we pass the same canonical dict for uniformity).
- `close_period(tf, period_start)` — appends a bar to `_history[tf]`, bumps `_session_delta`, resets `_current[tf]`.
- `get_all_indicators(tf)` — returns 13 keys (see below).
- `seed_from_klines(tf, klines)` — reads `taker_buy_base_vol`, `volume`, `timestamp`. **Identical warmup to CVD** → shared parquet resampling in the base class.
- `reset_daily()` — zeroes ONLY `_session_delta`; `_history` is NOT reset (same as CVD).

**Snapshot dataclass `DeltaSnapshot`** (13 published keys per TF × 5 TFs = 65 keys):
```
delta_{tf}, delta_current_{tf}, delta_buy_volume_{tf}, delta_sell_volume_{tf},
delta_ratio_{tf} (float|None), delta_dominance_{tf} (str), delta_strength_{tf},
delta_history_{tf} (list of bar dicts), delta_accum_24bars_{tf},
delta_accum_24bars_{tf}_n (int), delta_ratio_24bars_{tf},
delta_accum_window_{tf} (int), delta_accum_horizon_{tf} (str label)
```

**Behavior delta vs CVD — documented:**
1. **Different calculator method names: NO.** Same names (`add_trade`, `close_period`, `get_all_indicators`, `seed_from_klines`, `reset_daily`). Only the keys differ.
2. **Reset scope:** CVD resets at daily/weekly/quarterly across different TFs; **Delta resets only `_session_delta`, daily.** Delta has NO weekly/quarterly reset. So `DeltaActor._schedule_resets()` sets ONLY the daily timer, and the day-crossing fallback covers daily — simpler than CVD.
3. **`delta_ratio_{tf}` is `None`** when `sell==0 and buy>0` (pure buyer dominance). RegistryAdapter must store `None` as-is (already None-safe).
4. **`delta_history_{tf}` is a list of bar dicts** (`timestamp, delta, buy_volume, sell_volume, total_volume`), not the CVD list-of-(ts,cvd,price). Parity test compares element-wise.

**Snapshot construction in `on_bar`:** call `get_all_indicators(tf)` once, copy the 13 keys into `DeltaSnapshot`, `publish_data(...)` + `registry.set_delta_snapshot(tf, snap)`.

### 3.2 AggressiveOrderTrackerActor (standalone — wall-clock discipline is the whole job)

This is the highest-risk Actor. The calculator has **four methods that fall back to `time.time()` when `now_ts_s=None`**. The Actor MUST pass sim-time seconds on every call so the fallback NEVER fires.

**Sim-time source:** in every handler, derive
```python
now_s = tick.ts_event / 1e9          # in on_trade_tick (ns → s, float)
now_s = bar.ts_event / 1e9           # in on_bar (bar close ns → s, float)
```

**Calculator call sites and required `now_ts_s` argument:**

| Method | Defaults to `time.time()` when arg is None? | Called from | Must pass |
|---|---|---|---|
| `add_trade(trade)` | **No** — derives `now_ts = trade["timestamp"] / 1000` internally from the trade dict | `on_trade_tick` | nothing extra; but `trade["timestamp"]` MUST be sim-time ms |
| `snapshot_rolling_window(window, now_ts_s)` | **Yes** | `on_bar` (per 5m/15m/1h close) | `now_ts_s = bar.ts_event / 1e9` |
| `detect_burst(now_ts_s)` | **Yes** | inside `get_all_indicators` (called from `on_bar`) | `now_ts_s = bar.ts_event / 1e9` |
| `get_percentile_stats(now_ts_s)` | **Yes** | inside `get_all_indicators` | propagated from `get_all_indicators` |
| `_get_rolling_raw(seconds, now_ts_s)` | **Yes** | inside `_get_rolling`, `get_percentile_stats`, `snapshot_rolling_window` | propagated transitively |
| `get_all_indicators(now_ts_s)` | **Yes** | `on_bar` | `now_ts_s = bar.ts_event / 1e9` |

So the Actor has exactly **two entry points that must inject sim-time**: `snapshot_rolling_window` and `get_all_indicators`. Everything else is reached transitively and inherits the passed value. `add_trade` is safe AS LONG AS the trade dict's `timestamp` is sim-time ms (it is: `tick.ts_event // 1_000_000`).

**`on_trade_tick(tick)`:**
```python
trade = {
    "price": float(tick.price),
    "quantity": float(tick.size),
    "is_buyer_maker": tick.aggressor_side == AggressorSide.SELLER,
    "timestamp": tick.ts_event // 1_000_000,   # ms — feeds burst window + rolling windows
}
self._tracker.add_trade(trade)
```
No `now_ts_s` here — `add_trade` derives `now_ts = trade["timestamp"]/1000` internally for the burst window. **This is the subtle leak vector: if `timestamp` were wall-clock the burst window would corrupt silently.** The monkeypatch test (below) guards it.

**`on_bar(bar)`:** snapshots are TF-scoped to **5m/15m/1h only** (`SNAPSHOT_HISTORY` has only those 3). Subscribe to those 3 BarTypes (NOT 4h/1D). On each:
```python
now_s = bar.ts_event / 1e9
tf = _bar_type_to_tf(bar.bar_type)        # 5m|15m|1h
self._tracker.snapshot_rolling_window(tf, now_ts_s=now_s)
ind = self._tracker.get_all_indicators(now_ts_s=now_s)   # flat + nested
snap = AggressiveSnapshot(ts_event=bar.ts_event, indicators=ind, tf=tf)
self.publish_data(...); self._registry.set_aggressive_snapshot(ind)
```
Note: `get_all_indicators` is **not** TF-scoped (returns flat keys + nested 5m/15m/1h dicts). It can be recomputed on every snapshot-eligible bar close; the values converge once all three windows have snapped. The parity harness compares after the same set of bar closes on both paths, so this is consistent.

**No warmup** — rolling windows only. `on_start` skips the parquet seed entirely. This Actor does NOT inherit `BaseAccumulatorActor` (no warmup, no daily reset, different snapshot cadence) — it subclasses `Actor` directly. Forcing it into the base class would add empty-override noise; keep it lean.

**Wall-clock leak test (the proof):**
```python
import backend_nautilus.indicators.orderflow.aggressive as agg_mod
def test_no_wallclock_leak(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("time.time() fired in Aggressive handler path")
    monkeypatch.setattr(agg_mod.time, "time", boom)
    # run a short BacktestEngine slice with AggressiveOrderTrackerActor
    engine.run()   # if any handler reaches the fallback, boom() raises
```
Plus a **day-crossing slice** (≥36h synthetic stream) so any wall-clock drift in the 60s burst window or rolling expiry surfaces across a UTC midnight.

### 3.3 GeneralAccumulatorsActor (combined — Volume + TradeActivity)

Fuses two calculators because `TradeActivityAnalyzer.update_bar(tf, count, volume_percentile)` reads VolumeAnalyzer's percentile **within the same bar close**. Splitting them across Actors would require an inter-Actor read of `volume_{tf}_percentile` with no ordering guarantee (proposal §rationale).

**Two calculators, one Actor:**
- `self._vol = VolumeAnalyzer()`
- `self._ta = TradeActivityAnalyzer()`

**Shared warmup (one parquet read serves both):** `_seed_all_from_parquet` loads klines_1m once, resamples per TF once, then feeds:
- `self._vol.seed_from_klines(tf, klines)` — reads `volume`. Returns indicators incl. `volume_{tf}_percentile`.
- Capture `vol_pct = vol_seed_result.get(f"volume_{tf}_percentile")`.
- `self._ta.seed_from_klines(tf, klines, volume_percentile=vol_pct)` — reads `num_trades` (klines parquet column is `trades`; resampler must SUM `trades` across the 1m bars, NOT last). **This is a resampler asymmetry**: volume aggregates by `sum`, trades by `sum`, close by `last`, taker_buy by `sum`. Document in the resampler.

**Per-trade fan-out (`on_trade_tick`):** Volume tracks in-progress total via `update_current(tf, buy, sell)`; TradeActivity needs a **per-TF trade counter** the Actor maintains (the calculator does not count trades itself). So the Actor holds:
```python
self._trade_count = {tf: 0 for tf in TIMEFRAMES}
self._cur_buy = {tf: 0.0 ...}; self._cur_sell = {tf: 0.0 ...}
```
On each tick: increment all 5 counters, accumulate buy/sell per side, and (optionally, to mirror master) call `self._vol.update_current(tf, buy, sell)`. The closed-bar volume comes from `bar.volume` in `on_bar`, so `update_current` is only for in-progress reads — NOT required for parity at bar close. **Decision: skip `update_current` per tick; use `bar.volume` at close.** Reduces per-tick cost from 5 calls to pure counter increments. Master's closed-bar value is `total_volume` from the aggregator == sum of trade volumes == `bar.volume`. Parity holds because the closed value is what both compare.

**`on_bar(bar)` — ordering is load-bearing:**
```python
tf = _bar_type_to_tf(bar.bar_type)     # all 5 TFs subscribed
# 1) Volume FIRST — produces the percentile TradeActivity needs
vol_ind = self._vol.update_bar(tf, float(bar.volume))
vol_pct = vol_ind[f"volume_{tf}_percentile"]
# 2) TradeActivity SECOND — consumes vol_pct in-process
ta_ind = self._ta.update_bar(tf, self._trade_count[tf], volume_percentile=vol_pct)
# 3) reset per-TF counters/accumulators for next bar
self._trade_count[tf] = 0
# 4) publish
self._registry.set_volume_snapshot(tf, vol_ind)
self._registry.set_trades_snapshot(tf, ta_ind)
```
**Volume.update_bar MUST run before TradeActivity.update_bar** — same order master uses in `GeneralModule.on_period_close`. Documented as the cross-calc ordering invariant; the parity test pins it.

**Publish: two snapshots, not one.** Reasons: (a) the two indicator families have independent key namespaces (`volume_*` vs `trades_*`) and independent downstream consumers; (b) keeping `VolumeSnapshot` and `TradesSnapshot` as separate published types lets future Actors subscribe to just one; (c) the parity harness compares each family independently. A combined snapshot would couple unrelated payloads and complicate the registry explode logic. **Decision: two snapshots** (resolves open question §8).

**Subscribe to all 5 BarTypes** (Volume + TradeActivity both run 5m/15m/1h/4h/1D). No daily reset (neither calculator resets). No reset timers → does NOT need the base class's reset machinery, but DOES want its warmup/parquet resampler. See §6 for how the base class is structured to allow warmup-only reuse.

---

## 4. CVD Carry-Forward Fixes (apply in this change)

These shape the Lote 2+ template, so they land here.

1. **`publish_data(snapshot)` on CVDActor.** Today CVDActor only calls `self._registry.set_snapshot(...)` — it never publishes to the message bus, so the A/B harness cannot subscribe to `CVDSnapshot` (the Fase 1 harness read the registry directly). All new Actors publish to BOTH bus and registry. Add to CVDActor.on_bar:
   ```python
   self.publish_data(DataType(CVDSnapshot, metadata={"tf": tf}), snapshot)
   ```
   New parity harnesses prefer bus subscription (cleaner snapshot capture); registry stays as the downstream contract.

2. **`data_dir` config injection across all Actors.** CVDActor hardcodes `data_dir="C:/Users/ramir/Desktop/RTB-Flow-v1.0/data"` as a default arg. Move to a shared config object so tests inject a fixture path and the cut-over to `backend/` doesn't require code edits. **Mechanism: `BaseAccumulatorActor.__init__(self, registry, data_dir, strict_warmup)` owns the `data_dir`/parquet logic; AggressiveActor (no warmup) takes only `registry`.** This is the second reason a base class earns its keep (§6).

3. **History-field parity validated.** Fase 1 omitted `cvd_history_{tf}` from strict assertion. This change asserts ALL history/list fields element-wise in every parity test: `cvd_history_{tf}`, `delta_history_{tf}`, `aggressive_recent_list`. Catches off-by-one deque drift.

---

## 5. Type / Time Conversions (recap from Fase 1 — confirmed consistent)

| From | To | Formula | Used by |
|---|---|---|---|
| `tick.ts_event` (ns) | legacy `timestamp` (ms) | `// 1_000_000` | all `add_trade` dicts |
| `bar.ts_event` (close, ns) | `period_start` for `close_period` | `(ts // 1_000_000)/1000 - TIMEFRAMES[tf]` (seconds) | Delta `close_period` (mirror CVDActor's `period_start_s`) |
| `tick.ts_event` (ns) | sim-time **seconds** (float) | `/ 1e9` | Aggressive `now_ts_s` |
| `bar.ts_event` (ns) | sim-time **seconds** (float) | `/ 1e9` | Aggressive `snapshot_rolling_window` + `get_all_indicators` |
| `AggressorSide.SELLER` | `is_buyer_maker = True` | `tick.aggressor_side == AggressorSide.SELLER` | all `add_trade` dicts |
| `AggressorSide.BUYER` | `is_buyer_maker = False` | (implied) | all `add_trade` dicts |

**Consistency note:** CVDActor uses `// 1_000_000` (integer ms) for the trade dict and `/ 1e9` would be a float-seconds variant. Delta follows CVDActor exactly (ms int). Aggressive needs BOTH: ms int for the trade dict timestamp AND float seconds for `now_ts_s`. Do not confuse the two — ms for the dict, seconds for the now arg.

---

## 6. Base Class Decision — YES, `BaseAccumulatorActor`

**Decision: introduce `BaseAccumulatorActor`. It earns its keep, it is NOT premature.**

Evidence (not speculation): three concrete duplications already exist or are about to:

1. **Warmup parquet logic** — CVDActor has ~70 lines (`_seed_all_from_parquet`, `_seed_tf_from_df`) of klines load + TF resample. Delta needs the IDENTICAL load (same columns `taker_buy_volume`, `volume`, `close`, `open_time`). GeneralAccumulators needs the SAME load plus `trades`. Copying 70 lines three times is exactly the drift risk the proposal flags.
2. **Reset scheduling + day-crossing fallback** — CVD and Delta both reset daily on the same UTC schedule with the same int-compare fallback. Identical code.
3. **BarType construction + `_bar_type_to_tf` + snapshot lifecycle** — shared by all four.

**Scope of the base class (extract only what is genuinely shared):**
```python
class BaseAccumulatorActor(Actor):
    def __init__(self, registry, data_dir, strict_warmup=False): ...
    # warmup
    def _load_klines_df(self) -> pd.DataFrame | None        # load + sort once
    def _resample_tf(self, df, tf, *, sum_cols, last_cols) -> list[dict]  # generic resampler
    def _seed_all_from_parquet(self): ...                   # template method; subclass provides _seed_tf
    def _seed_tf(self, tf, klines): raise NotImplementedError   # subclass hook
    # resets (opt-in)
    def _schedule_daily_reset(self, callback): ...
    def _check_day_crossing(self, ts_ns) -> bool: ...        # int-compare fallback
    # bar type helpers
    def _build_bar_types(self, tfs): ...
```

**Who inherits what:**
- **CVDActor** → refactored onto base (warmup + daily/weekly/quarterly resets; weekly/quarterly stay CVD-specific overrides).
- **DeltaActor** → base warmup + daily reset only. ~30 lines of actual Delta logic.
- **GeneralAccumulatorsActor** → base warmup ONLY (no resets). Uses the generic resampler with `sum_cols=["volume","trades","taker_buy_volume"]`, `last_cols=["close"]`.
- **AggressiveOrderTrackerActor** → does NOT inherit (no warmup, no reset, snapshot cadence differs). Subclasses `Actor` directly. Forcing it in would mean three `pass` overrides — net negative.

**Why not premature:** the rule for "premature abstraction" is one usage + speculative reuse. Here we have **four** concrete consumers, **three** of which share warmup, and the proposal explicitly names copy-drift as a carry-forward risk. The base class is the mitigation. The cost is one new file (~120 lines) and a CVDActor refactor that the parity test already guards. If the refactor breaks anything, `test_cvd_parity.py` fails loudly — zero silent risk.

**Counter-consideration honored:** the base class stays a *mechanism* library (warmup, resets, bar types), NOT a god-object. It does NOT own the snapshot dataclass, the registry explode, or the calculator instance — those stay per-Actor. This keeps each Actor's parity surface small (the Fase 1 win) while removing the duplication.

---

## 7. A/B Test Harness (per indicator)

Same shape as Fase 1 §8, one harness per Actor. Both paths consume the SAME trade stream.

**Old path (master, in-process):**
```python
# Delta: master OrderFlowModule or DeltaCalculator directly
from backend.indicators.orderflow.delta import DeltaCalculator
calc = DeltaCalculator()
calc.seed_from_klines(tf, klines)            # same parquet
for trade in stream:
    calc.add_trade(trade)
    if bar_close(trade.ts, tf):
        calc.close_period(tf, period_start_s)
        old[(tf, ts)] = calc.get_all_indicators(tf)
```
For Aggressive: drive `AggressiveOrderTracker` directly, calling `snapshot_rolling_window` + `get_all_indicators` at the same bar-close points the Actor would, passing the SAME sim-time seconds. For General: drive `VolumeAnalyzer` + `TradeActivityAnalyzer` in the SAME order the Actor uses (Volume first).

**New path (Nautilus):**
```python
engine = BacktestEngine(config=...)
actor = DeltaActor(registry, data_dir=fixture_dir)
engine.add_actor(actor)
engine.add_data(trade_ticks)                  # converted from same stream
engine.add_data(bars_5m, ..., bars_1D)        # generated from same ticks
new = {}
engine.msgbus.subscribe(DeltaSnapshot, lambda s: new.__setitem__((s.tf, s.ts_event), s))
engine.run()
```

**Comparison:**
```python
for (tf, ts), o in old.items():
    n = new[(tf, ts)]
    for key, ov in o.items():
        nv = getattr_or_registry(n, key)
        if isinstance(ov, float):   assert abs(ov - nv) < 1e-9, f"{key}@{ts}"
        elif isinstance(ov, list):  assert ov == nv, f"list {key}@{ts}"   # element-wise
        else:                        assert ov == nv, f"{key}@{ts}"
```

**Streams:**
- **Synthetic:** `_gen_trades(seed=1337)` reused from `backend/tests/test_backtest_determinism.py`. **Byte-exact** required.
- **Real day:** **2026-03-10** (Tuesday, avoids weekly noise), `data/btcusdt/aggTrades/2026-03-10.parquet`. Assertions start at first bar close ≥ 15:00 UTC (after all 5 TFs warmed). **< 1e-9** required.
- **Aggressive extras:** monkeypatch wall-clock leak test (§3.2) + **≥36h day-crossing slice** to catch multi-day drift.

---

## 8. Open Questions — Resolved

| Q | Decision | Why |
|---|---|---|
| `BaseAccumulatorActor`: yes/no? | **YES** | 4 consumers, 3 share warmup + 2 share reset; copy-drift named as risk; cost is one file guarded by existing parity test (§6). |
| Copy vs import calculators? | **COPY** (verbatim, 1 import edit) | Same as Fase 1: explicit boundary, master refactors freely, one-time diff cost. `aggressive.py` needs ZERO edits. |
| Combined vs two snapshots for General? | **TWO snapshots** (`VolumeSnapshot` + `TradesSnapshot`) | Independent key namespaces + independent consumers; combined would couple unrelated payloads (§3.3). |
| Does Aggressive inherit base? | **NO** | No warmup, no reset, different snapshot cadence — would force empty overrides (§3.2). |
| `update_current` per tick in General? | **NO** — use `bar.volume` at close | Closed-bar value is what parity compares; skipping cuts per-tick cost. Master's closed value == `bar.volume` (§3.3). |
| `aggressive_recent_list` / `delta_history` large payloads — emit? | **Emit, but measure** | Required for full key parity (§4.3 carry-forward). If publish > 5s, escalate before optimizing (proposal risk 3). |

---

## 9. Architectural Risks + Mitigations

| # | Risk | Mitigation | Owner |
|---|---|---|---|
| R1 | **Wall-clock leak in Aggressive** — any handler reaching `time.time()` corrupts burst/rolling windows silently | Monkeypatch `agg_mod.time.time → raise` during a BacktestEngine slice + ≥36h day-crossing parity. Two injection entry points audited (§3.2). | apply |
| R2 | **Warmup resampling drift in VolumeAnalyzer** — `sum` vs `last` aggregation mismatch, or `trades` column not summed | Assert `_vol._history[tf]` and `_ta._buffers[tf].history` identity (length + element values) post-seed, pre-replay, against master-seeded calculators. Generic resampler takes explicit `sum_cols`/`last_cols`. | apply |
| R3 | **Large list payloads** (`delta_history_{tf}`, `aggressive_recent_list`) inflate publish cost | Measure publish wall-time; > 5s triggers escalation before any optimization (preserve parity first). | apply |
| R4 | **Cross-calc ordering in GeneralAccumulatorsActor** — TradeActivity reads stale/missing `volume_percentile` if Volume runs second | `on_bar` runs Volume FIRST, captures `vol_pct`, then TradeActivity (§3.3). Parity test pins the order; mismatch fails loudly. | apply |
| R5 | **Base-class refactor breaks CVDActor** | `test_cvd_parity.py` (Fase 1) runs against refactored CVDActor in CI; any divergence fails. Refactor is mechanical (extract methods). | apply |
| R6 | **Calculator copy drift from master** | Manual diff gate (Fase 1 precedent); CI lint deferred to Lote 2+ (proposal carry-forward). | tasks |

---

## 10. Handoff to sdd-tasks

Ordered task outline (deps respected — base class first):
1. Create `indicators/general/__init__.py`; copy 4 calculators with the single import edit each (`aggressive.py` verbatim).
2. Implement `BaseAccumulatorActor` (warmup template + generic resampler + opt-in daily reset + bar-type helpers).
3. Refactor CVDActor onto base; add `publish_data` + `data_dir` injection; run `test_cvd_parity.py` (guard).
4. Implement `DeltaActor` + `DeltaSnapshot`; extend RegistryAdapter `set_delta_snapshot`.
5. Implement `GeneralAccumulatorsActor` + `VolumeSnapshot` + `TradesSnapshot`; extend RegistryAdapter.
6. Implement `AggressiveOrderTrackerActor` (no base) + `AggressiveSnapshot`; extend RegistryAdapter.
7. Parity tests: `test_delta_parity.py`, `test_general_accumulators_parity.py`, `test_aggressive_parity.py` (incl. monkeypatch leak + 36h slice).
8. Wire pytest targets into CI gate.

All paths absolute relative to `C:\Users\ramir\Desktop\RTB-Flow-nautilus\`. Master `backend/` untouched.
