# Lote 3 OrderFlow Detectors Design — port-lote-3-orderflow-detectors (Fase 2)

**Change:** `port-lote-3-orderflow-detectors`
**Status:** Design
**Date:** 2026-05-20
**Dependencies:** proposal (engram `sdd/port-lote-3-orderflow-detectors/proposal`, #1043), explore (`sdd/port-lote-3-orderflow-detectors/explore`)
**Templates:** `openspec/archive/2026-05-19-port-lote-1-accumulators/design.md`; `backend_nautilus/indicators/orderflow/aggressive_actor.py` (standalone + sim-time + monkeypatch)
**Master sources (READ-ONLY):** `backend/indicators/orderflow/{imbalance,absorption,trapped,sweep}.py` + `module.py`

---

## 1. Executive Summary

Lote 3 ports 4 **self-contained** OrderFlow detectors from master into the Nautilus worktree as **4 standalone Actors**, reusing the `aggressive_actor.py` glue pattern. None of these reads another indicator's output (unlike Lote 1's Volume→TradeActivity coupling), so there is zero cross-Actor ordering risk and zero base-class need.

Architectural stance is unchanged from Fase 1/Lote 1: **the Actor is dumb glue; the calculator is copied verbatim.** Any parity divergence is a glue bug, not a math bug.

The defining difference vs Lote 1 is **publish cadence**:

- **SweepActor publishes from `on_trade_tick`** (NOT `on_bar`). Its public state `sweep_detected` is a 30-second decaying flag (`SWEEP_ACTIVE_WINDOW_MS = 30_000`) keyed on the elapsed sim-time since the last sweep. A bar-close-only publish would let `sweep_detected` go stale by up to a full bar (5 min on 5m), corrupting fidelity. This is the canonical CLAUDE.md "throttle por sim-time, no wall-clock" pattern, and it is the make-or-break of this change (R-1).
- **Imbalance, Absorption, Trapped publish from `on_bar`** — standard bar-close pattern. Trapped + Sweep also snapshot at 5m/15m/1h bar closes for percentile history.

Three wall-clock leaks (the `time.time()` fallbacks at `sweep:214`, `sweep:298`, `trapped:188`) are defended exactly like Aggressive: copied calculators KEEP the fallback verbatim (master fidelity untouched), but the Actor ALWAYS injects sim-time so the fallback is dead code. Each leak gets a monkeypatch test (`time.time → raise`) over a ≥36h day-crossing slice.

Imbalance and Absorption have **zero** `time.time()` references — pure bar-close math.

---

## 2. File Layout

Confirmed from the prompt skeleton, adjusted to the established convention (calculator copies keep the master filename; Actors carry the `_actor` suffix — matches `cvd.py`/`cvd_actor.py`, `aggressive.py`/`aggressive_actor.py`):

```
backend_nautilus/
├── indicators/
│   └── orderflow/
│       ├── __init__.py                  # exists
│       ├── imbalance.py                 # NEW — copied calc (1 import edit)
│       ├── imbalance_actor.py           # NEW — ImbalanceActor(Actor)
│       ├── absorption.py                # NEW — copied calc (1 import edit + seed)
│       ├── absorption_actor.py          # NEW — AbsorptionActor(Actor)
│       ├── trapped.py                   # NEW — copied calc (1 import edit)
│       ├── trapped_actor.py             # NEW — TrappedActor(Actor)
│       ├── sweep.py                     # NEW — copied calc (ZERO edits)
│       └── sweep_actor.py               # NEW — SweepActor(Actor) ← tick-driven
├── registry/
│   └── adapter.py                       # exists — NO new methods needed (see §3.0)
└── tests/
    ├── conftest.py                      # exists — extend fixtures
    ├── test_imbalance_parity.py         # NEW
    ├── test_absorption_parity.py        # NEW
    ├── test_trapped_parity.py           # NEW (+ trapped:188 leak test)
    └── test_sweep_parity.py             # NEW (+ sweep:214/298 leak tests + 30s decay test)
```

**Import-edit per copied calculator** (the only line that changes vs master):

| File | Master import | Replacement |
|---|---|---|
| `imbalance.py` | `from backend.config import TIMEFRAMES` | local `TIMEFRAMES` dict copied from master `config.py` |
| `absorption.py` | `from backend.config import TIMEFRAMES` | local `TIMEFRAMES` dict |
| `trapped.py` | `from backend.config import TIMEFRAMES` | local `TIMEFRAMES` dict |
| `sweep.py` | none (`time`, `deque` only — no `backend.config` import) | **ZERO edits — fully standalone** |

`sweep.py`, `trapped.py`, `absorption.py` keep `import time` — it is the wall-clock fallback we DEFEND against, not remove. The Actor's job is to never let the fallback fire. (Confirmed: `sweep.py` does NOT import `backend.config`; the `_{tf}` keys in sweep come from internal `SWEEP_SNAPSHOT_HISTORY`, not `TIMEFRAMES`.)

---

## 3.0 Registry Surface — NO new explode methods

All 4 calculators return **flat-key dicts** from `get_all_indicators` (e.g. `sweep_detected`, `imbalance_buy_count_5m`, `trapped_longs_active_4h`). The `aggressive_actor.py` precedent already publishes flat keys via a plain loop:

```python
for key, val in all_ind.items():
    self._registry.set(key, val)
```

This stores `list[dict]` values natively (`imbalance_buy_zones_{tf}`, `trapped_longs_zones_{tf}`, `sweep_recent_list`) because `RegistryAdapter._store` is a plain dict — no serialization layer. **Decision: reuse the flat-loop pattern; do NOT add per-detector `set_*_snapshot` methods.** The CVD-style explode (`set_snapshot`) exists only because CVD predates the flat-loop; Lote 3 follows the cleaner Aggressive precedent. Each Actor still publishes a typed Snapshot on the bus for the A/B harness to subscribe to.

---

## 3. Per-Actor Design

All 4 subclass `Actor` directly (NOT `BaseAccumulatorActor`): none has a calendar reset (daily/weekly/quarterly), so the base-class reset machinery is dead weight. Absorption alone has an optional warmup (klines seed) handled inline in `on_start`.

### 3.1 SweepActor — tick-driven publish (THE HARD ONE, R-1 HIGH)

**Cadence facts from master `sweep.py`:**
- `SWEEP_ANALYZE_INTERVAL_MS = 25` — internal throttle inside `add_trade`; sweep *detection* runs at most every 25ms of sim-time (line 102-104). This is INSIDE the calculator, driven by `trade["timestamp"]` — copied verbatim, no Actor involvement.
- `SWEEP_ACTIVE_WINDOW_MS = 30_000` — `sweep_detected` stays `True` for 30s after `_last_sweep_ts`, computed in `get_all_indicators` as `active = (now_ms - self._last_sweep_ts) < 30_000` (line 300). **`now_ms` is the leak vector** (sweep:298 falls back to `time.time()*1000`).
- Master publish cadence: in `module.py`, `get_all_indicators(now_ts_ms=...)` is called from `_update_realtime_indicators` (line 566-567), which is gated by `TRADE_PUBLISH_THROTTLE_S = 0.25` (sim-time in backtest, line 276-279). So master publishes sweep state at most every **250ms of sim-time**, NOT every tick, NOT at bar close.

**Actor design — mirror master's 250ms sim-time publish throttle:**

```python
SWEEP_PUBLISH_THROTTLE_MS = 250   # mirrors TRADE_PUBLISH_THROTTLE_S=0.25 from master module.py

def on_trade_tick(self, tick):
    sim_ts_ms = tick.ts_event // 1_000_000          # ms — feeds calculator + 30s window
    # 1) detection (calculator self-throttles at 25ms via trade["timestamp"])
    trade = {
        "price": float(tick.price),
        "quantity": float(tick.size),
        "is_buyer_maker": tick.aggressor_side == AggressorSide.SELLER,
        "timestamp": sim_ts_ms,
    }
    self._sweep.add_trade(trade)
    # 2) publish throttled by sim-time (the canonical pattern, CLAUDE.md §Fidelity 3)
    if sim_ts_ms - self._last_publish_ms >= SWEEP_PUBLISH_THROTTLE_MS:
        self._last_publish_ms = sim_ts_ms
        ind = self._sweep.get_all_indicators(now_ts_ms=sim_ts_ms)   # fixes sweep:298 leak
        self._publish(ind, ts_event=tick.ts_event)
```

**Why throttle, not publish-every-tick:** (a) fidelity — must match master's 250ms cadence exactly or the snapshot timeline diverges; (b) cost — BTCUSDT peaks ~5k trades/s; publishing a `sweep_recent_list` payload 5k×/s would dominate runtime. The throttle keys on `sim_ts_ms` (deterministic), never wall-clock.

**`on_bar` (5m/15m/1h only) — percentile snapshots:**
```python
def on_bar(self, bar):
    tf = _bar_type_to_snapshot_tf(bar.bar_type)   # 5m|15m|1h; None → return
    now_s = bar.ts_event / 1e9
    self._sweep.snapshot_window(tf, now_ts_s=now_s)   # fixes sweep:214 leak
```
`snapshot_window` writes to `_snap_history[tf]` which `get_all_indicators` reads for intensity/percentiles. Subscribe to 5m/15m/1h bars (matching `SWEEP_SNAPSHOT_HISTORY`); do NOT subscribe 4h/1D.

**The 30s decay test (acceptance proof):**
```
1. Feed a synthetic burst that triggers a sweep at sim-time T0.
2. Publish at T0 → assert sweep_detected == True.
3. Advance sim-time with quiet ticks (no new sweep) to T0 + 29.9s → still True.
4. Advance to T0 + 30.1s → assert sweep_detected == False, sweep_volume == 0.0.
```
Drive both the Actor (via BacktestEngine) and bare master `SweepDetector` with the SAME stream; assert the flag flips at the same tick on both paths.

### 3.2 ImbalanceActor (bar-close, list[dict] publish)

Zero wall-clock. Pure footprint→bar-close math.

**Calculator surface:** `add_trade(trade)` accumulates per-TF footprint; `close_period(tf)` analyzes + appends to `_history[tf]` + resets footprint; `get_all_indicators(tf)` returns 16 keys including TWO `list[dict]` fields: `imbalance_buy_zones_{tf}`, `imbalance_sell_zones_{tf}` (each ≤20 dicts of `{price, ratio, buy_vol, sell_vol}`). Also publishes `get_current_indicators(tf)` (live, in-progress bar) — **decision: skip live keys** (master publishes them via the 250ms throttle in `_update_realtime_indicators`; they are not bar-close state and add per-tick cost with no edge value for backtest parity. Document as intentional omission, same class as the live keys Lote 1 skipped).

**`on_trade_tick`:** `self._imbalance.add_trade(trade_dict)` — all 5 TFs accumulate (calculator loops `TIMEFRAMES` internally). No sim-time arg needed.

**`on_bar` (all 5 TFs):**
```python
tf = _bar_type_to_tf(bar.bar_type)
self._imbalance.close_period(tf)
ind = self._imbalance.get_all_indicators(tf)
self._publish(ind, ts_event=bar.ts_event)
```
Subscribe to all 5 BarTypes (footprint runs every TF). No warmup (history builds from replay).

**`_history` warmup:** percentiles (`imbalance_buy_percentile_{tf}`) need >1 closed bar. Like Aggressive's rolling windows, these converge after enough bar closes; the parity harness asserts only after warmup (first bar close ≥ 15:00 UTC on the real day).

### 3.3 AbsorptionActor (bar-close + klines seed, NO vectorized injection)

Zero wall-clock. The subtle one: master's `module.py:392-399` injects per-bar volume into `absorption._current[tf]` **before** `close_period`, but that block is gated on `_backtest_vectorized` (the fast/precise *vectorized* path where `process_trade` is never called). **Nautilus runs tick-by-tick** — `on_trade_tick` calls `add_trade` for every trade, so `_current[tf]` accumulates `buy_vol`/`sell_vol`/`open`/`close` naturally. **Decision: the Actor does NOT replicate the vectorized injection.** It is a fast-mode artifact, not part of the tick-by-tick contract. Document as intentional omission (proposal §key-decision-2).

**Calculator surface:** `add_trade(trade)` accumulates `_current[tf]`; `close_period(tf)` computes absorption + appends bar + resets; `get_all_indicators(tf)` returns 13 keys (cluster streaks, percentile, strength); `seed_from_klines(tf, klines)` pre-loads `_history[tf]` for percentile warmup.

**Klines seed at `on_start` (R-2 — seed strictly pre-replay):**
```python
def on_start(self):
    # seed BEFORE any tick arrives → no double-count
    klines_by_tf = self._load_warmup_klines()   # from data_dir parquet, bars ENDING < replay_start
    for tf, klines in klines_by_tf.items():
        self._absorption.seed_from_klines(tf, klines)
    self._subscribe(...)
```
**The double-count hazard (R-2):** if a seeded kline overlaps the first replayed bar, that bar's volume is counted twice (once in seed `_history`, once via live `add_trade`+`close_period`). Mitigation: seed ONLY klines whose close-time is **strictly before** `replay_start_ms`. The seed feeds `_history` (percentile context), never `_current` (the live accumulator), so even an off-by-one in the boundary cannot corrupt the in-progress bar — it can only shift the percentile baseline. Test asserts `len(_history[tf])` post-seed == master-seeded count, and the first replayed bar's `delta` matches a from-scratch (un-seeded) run.

**Parity note:** master seeds absorption via `_seed_absorption_from_klines` → REST klines. The Actor seeds from the SAME parquet the A/B harness feeds master, so both `_history[tf]` are identical pre-replay.

**`on_bar` (all 5 TFs):** `close_period(tf)` → `get_all_indicators(tf)` → publish. Subscribe all 5.

### 3.4 TrappedActor (bar-close + bar_index aging + snapshot, 1 leak)

**Calculator surface:** `add_trade(trade)` accumulates `_period_buf[tf]` + tracks `_current_price`; `close_period(tf)` filters significant levels into `_vol_map[tf]` with `bar_index`, expires zones older than `MAX_BARS_AGE[tf]`, bumps `_bar_index[tf]`; `get_trapped(tf)` reads `_current_price` vs `_vol_map`; `snapshot_window(tf, now_ts_s)` writes percentile history (5m/15m/1h only — `TRAPPED_SNAPSHOT_HISTORY`); `get_all_indicators(tf)` returns 16 keys (incl. `trapped_longs_zones_{tf}` / `trapped_shorts_zones_{tf}` as `list[dict]`).

**`_{tf}` keys:** all trapped keys carry the TF suffix and are published WITHOUT a `timeframe=` registry arg in master (`module.py:677` calls `self._set(k, v)` flat). The Actor publishes flat via the loop — keys already contain the suffix. So strategy YAMLs like `indicator: trapped_longs_active, timeframe: 4h` resolve to `trapped_longs_active_4h` exactly as today.

**bar_index aging:** zone expiry is driven by `_bar_index[tf]` (a counter bumped once per `close_period`), NOT wall-clock — already deterministic, no leak. The ONLY leak is `snapshot_window` (trapped:188) which falls back to `time.time()` when `now_ts_s=None`.

**Sim-time at snapshot (trapped:188 leak):**
```python
def on_bar(self, bar):
    tf = _bar_type_to_tf(bar.bar_type)
    self._trapped.close_period(tf)                 # bumps bar_index, ages zones — deterministic
    if tf in ("5m", "15m", "1h"):
        now_s = bar.ts_event / 1e9
        self._trapped.snapshot_window(tf, now_ts_s=now_s)   # fixes trapped:188 leak
    ind = self._trapped.get_all_indicators(tf)
    self._publish(ind, ts_event=bar.ts_event)
```
Subscribe to all 5 BarTypes (close_period runs every TF; snapshot only 5m/15m/1h). No warmup (zones build from replay).

---

## 4. Wall-Clock Discipline — 3 Leaks (mirror Aggressive FR-AG-1)

| # | Leak site | Master default | Sim-time value injected | Entry point |
|---|---|---|---|---|
| L-1 | `sweep:298` `get_all_indicators(now_ts_ms=None)` → `time.time()*1000` | wall-clock ms | `tick.ts_event // 1_000_000` (ms int) | `on_trade_tick` (throttled 250ms) |
| L-2 | `sweep:214` `snapshot_window(now_ts_s=None)` → `time.time()` | wall-clock s | `bar.ts_event / 1e9` (float s) | `on_bar` (5m/15m/1h) |
| L-3 | `trapped:188` `snapshot_window(now_ts_s=None)` → `time.time()` | wall-clock s | `bar.ts_event / 1e9` (float s) | `on_bar` (5m/15m/1h) |

L-1 is CRITICAL: it controls the 30s `sweep_detected` decay. If wall-clock leaked, `sweep_detected` would flip based on real elapsed time during replay (instant in fast machines → never expires; slow → expires early) — a textbook fidelity violation.

**Monkeypatch test design (per leaking module):**
```python
import backend_nautilus.indicators.orderflow.sweep as sweep_mod   # and trapped as trapped_mod
def test_no_wallclock_leak_sweep(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("time.time() fired in Sweep handler path")
    monkeypatch.setattr(sweep_mod.time, "time", boom)
    engine.run()   # full BacktestEngine slice with SweepActor; any fallback → boom
```
Each over a **≥36h day-crossing synthetic slice** (crosses a UTC midnight) so any drift in the 30s window or snapshot debounce surfaces across the boundary. Absorption + Imbalance need NO leak test (no `time` import in the hot path).

---

## 5. A/B Test Harness (per detector)

Same shape as Lote 1 §7. Both paths consume the SAME trade stream; bars generated from the SAME ticks.

**Old path (master, in-process):** drive the bare master calculator directly, calling the SAME methods at the SAME points the Actor would, passing the SAME sim-time:
```python
from backend.indicators.orderflow.sweep import SweepDetector
calc = SweepDetector()
for trade in stream:
    calc.add_trade(trade)
    if sim_ms - last_pub >= 250:           # mirror Actor throttle EXACTLY
        last_pub = sim_ms
        old[sim_ms] = calc.get_all_indicators(now_ts_ms=sim_ms)
    if bar_close(trade.ts, tf in 5m/15m/1h):
        calc.snapshot_window(tf, now_ts_s=bar_close_s)
```
For Imbalance/Absorption/Trapped: call `close_period`+`get_all_indicators` at each bar close; Trapped/Sweep also `snapshot_window` at 5m/15m/1h closes. Absorption seeds from the SAME parquet first.

**New path (Nautilus):**
```python
engine = BacktestEngine(config=...)
actor = SweepActor(registry, data_dir=fixture_dir)
engine.add_actor(actor)
engine.add_data(trade_ticks); engine.add_data(bars_5m, ..., bars_1D)
engine.msgbus.subscribe(SweepSnapshot, lambda s: new.__setitem__(s.ts_event, s))
engine.run()
```

**Comparison (key-by-key):**
```python
for ts, o in old.items():
    n = new[ts]
    for key, ov in o.items():
        nv = n.indicators[key]
        if isinstance(ov, float):  assert abs(ov - nv) < 1e-9, f"{key}@{ts}"
        elif isinstance(ov, list): assert_zones_equal(ov, nv, key, ts)   # element-wise, §6 R-3
        else:                      assert ov == nv, f"{key}@{ts}"
```

**Streams:**
- **Synthetic:** `_gen_trades(seed=1337)` from `backend/tests/test_backtest_determinism.py`. **Byte-exact** required.
- **Real day:** **2026-03-10** (Tuesday), `data/btcusdt/aggTrades/2026-03-10.parquet`. Assert after first bar close ≥ 15:00 UTC (all 5 TFs warmed). **< 1e-9** required.
- **Sweep extras:** 30s decay test (§3.1) + monkeypatch L-1/L-2 + ≥36h day-crossing.
- **Trapped extra:** monkeypatch L-3 + ≥36h.

**list[dict] element-wise helper (R-3):**
```python
def assert_zones_equal(old_zones, new_zones, key, ts):
    assert len(old_zones) == len(new_zones), f"len {key}@{ts}"
    ks = sorted(old_zones, key=lambda z: z.get("price", z.get("level")))
    kn = sorted(new_zones, key=lambda z: z.get("price", z.get("level")))
    for zo, zn in zip(ks, kn):
        assert zo.keys() == zn.keys()
        for f, vo in zo.items():
            if isinstance(vo, float): assert abs(vo - zn[f]) < 1e-9, f"{key}.{f}@{ts}"
            else:                     assert vo == zn[f], f"{key}.{f}@{ts}"
```
Sort by `price` (imbalance) or `level` (trapped); 1e-9 on float fields. Note: master already sorts zones (`buy_zones.sort`, `longs.sort(key=loss_pct)`) — the harness sort is defensive against deque/dict iteration-order differences, not a correctness fix.

---

## 6. Architectural Risks + Mitigations

| # | Risk | Mitigation | Owner |
|---|---|---|---|
| R-1 | **Sweep tick-driven 30s window leaks wall-clock** — `sweep_detected` decay corrupts silently if `now_ts_ms` is wall-clock; bar-close-only publish makes it stale up to a full bar | Publish from `on_trade_tick` throttled by sim-time at 250ms (mirrors master `TRADE_PUBLISH_THROTTLE_S`); always pass `now_ts_ms=tick.ts_event//1e6`; monkeypatch L-1 + dedicated 30s decay test (§3.1, §4) | apply |
| R-2 | **Absorption seed double-count** — seeded kline overlapping first replayed bar counts volume twice | Seed `_history` only with klines closing **strictly before** replay_start; seed never touches `_current`; assert `len(_history[tf])` == master + first-bar delta == un-seeded run (§3.3) | apply |
| R-3 | **list[dict] parity** — `imbalance_*_zones`, `trapped_*_zones`, `sweep_recent_list` fail naive `==` on iteration-order or float jitter | `assert_zones_equal` element-wise helper: sort by price/level, 1e-9 on floats, exact on rest (§5) | apply |
| R-4 | **Sweep publish-throttle mismatch vs master** — Actor and harness throttle at different cadence → timeline divergence (false parity fail) | Pin `SWEEP_PUBLISH_THROTTLE_MS = 250` as a shared constant; harness old-path uses the SAME 250ms gate keyed on sim-ms (§5) | apply |
| R-5 | **Calculator copy drift from master** | Manual `git diff master -- backend/` must be empty + diff copied calc vs master shows only the import edit (§2); CI lint deferred (proposal carry-forward) | tasks |
| R-6 | **Sub-agent path discipline** — prior agent wrote to master | Every write path starts with `C:\Users\ramir\Desktop\RTB-Flow-nautilus`; final gate asserts master `backend/` untouched | apply |

---

## 7. Open Questions — Resolved

| Q | Decision | Why |
|---|---|---|
| Sweep publish cadence value? | **250ms sim-time throttle** (`SWEEP_PUBLISH_THROTTLE_MS=250`), publishing from `on_trade_tick`. Internal detection self-throttles at `SWEEP_ANALYZE_INTERVAL_MS=25`; 30s window = `SWEEP_ACTIVE_WINDOW_MS=30_000`. | Mirrors master `module.py` where `get_all_indicators` is gated by `TRADE_PUBLISH_THROTTLE_S=0.25` (sim-time). Publishing every tick would 5k×/s the `recent_list` payload and break cadence parity. |
| Copy verbatim — confirm? | **COPY verbatim, 1 import edit each** (`sweep.py` ZERO edits — no `backend.config` import). | Same boundary as Fase 1/Lote 1; master refactors freely; one-time diff cost. Confirmed sweep has no config dependency. |
| Any detector need `BaseAccumulatorActor`? | **NO — all 4 standalone `Actor`.** | None has daily/weekly/quarterly reset (confirmed in source: trapped ages by `bar_index`, sweep/imbalance/absorption use bounded `deque`s, no calendar reset). Absorption's optional klines seed is inline in `on_start` — does not justify the base class. |
| Publish live (in-progress bar) keys? | **NO** — skip `imbalance.get_current_indicators` / `absorption.get_current_absorption`. | They are 250ms-throttle live state in master, not bar-close state; add per-tick cost with no backtest-parity edge. Documented omission (same class as Lote 1 live-key skip). |
| New registry explode methods? | **NO** — reuse Aggressive flat-loop (`registry.set(k,v)`). | All 4 return flat-suffixed keys; `RegistryAdapter._store` stores `list[dict]` natively. CVD `set_snapshot` is legacy-only. |
| Absorption vectorized injection (module.py:392-399)? | **OMIT** — Actor runs tick-by-tick; `_current[tf]` fills via `add_trade`. | It is a `_backtest_vectorized` (fast-mode) artifact; Nautilus precise/full is tick-driven. Klines seed for warmup is KEPT (§3.3). |

---

## 8. Handoff to sdd-tasks

Ordered task outline (no inter-task deps beyond copy-before-actor):
1. Copy 4 calculators with the single import edit each (`sweep.py` verbatim); diff vs master to confirm only the import line changed.
2. `ImbalanceActor` + `ImbalanceSnapshot` (bar-close, all 5 TFs, list[dict] zones).
3. `AbsorptionActor` + `AbsorptionSnapshot` (bar-close + klines seed strictly pre-replay).
4. `TrappedActor` + `TrappedSnapshot` (bar-close + bar_index aging + 5m/15m/1h snapshot, sim-time at trapped:188).
5. `SweepActor` + `SweepSnapshot` (tick-driven 250ms sim-time throttle + 5m/15m/1h snapshot; sim-time at sweep:298/214).
6. Parity tests: imbalance, absorption (+ double-count assertion), trapped (+ L-3 monkeypatch + 36h), sweep (+ L-1/L-2 monkeypatch + 36h + 30s decay).
7. Element-wise `assert_zones_equal` helper in `conftest.py`.
8. Final gate: `git diff master -- backend/` empty; copied-calc diff == import edit only; wire pytest targets.

All paths absolute under `C:\Users\ramir\Desktop\RTB-Flow-nautilus\`. Master `backend/` is READ-ONLY and untouched.
