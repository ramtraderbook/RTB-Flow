# SDD Proposal — Lote 3: OrderFlow Detectors (Imbalance, Absorption, Trapped, Sweep)

> Change: `port-lote-3-orderflow-detectors` · Phase: propose · Date: 2026-05-20
> Project: rtb-flow-v1.0 · Branch: `migrate/nautilus` · Worktree: `C:\Users\ramir\Desktop\RTB-Flow-nautilus`
> Artifact store: hybrid (engram + files) · Execution: automatic

---

## 1. Intent

### What problem

Fase 2 of the Nautilus migration ports the indicator modules (3.0/3.1/3.2) one lote at a time. Lotes 1 and 2 delivered the accumulators (Delta, Aggressive, VolumeAnalyzer, TradeActivity, CVD) and the bar/OI group (OHLCV, BarStats, OpenInterest). **8 indicators ported, ~13 remaining in 3.0/3.1.**

Lote 3 ports **four self-contained OrderFlow event-detectors** that strategies depend on heavily: Imbalance, Absorption, Trapped, Sweep. These are the highest-value remaining OrderFlow signals and — critically — they are self-contained (no cross-indicator reads, no degenerate-bug risk like the OI replay bug in Lote 2). They are the natural next batch.

### Why now

- The Actor + verbatim-copied-Calculator pattern is **proven and replicable** (Lote 1 archive #1031: "el patrón de Fase 1 se confirma replicable"). These four fit it cleanly.
- The wall-clock discipline pattern (`aggressive_actor.py`) is the **exact template** for the three leaks in trapped + sweep. We are not inventing anything — we are applying a known fix to three more leak sites.
- LevelRejection (the 5th detector the explore agent looked at) **cannot** be ported now: it reads VPOC/VAH/VAL (footprint), naked_vpoc (price_levels), vwap_session (general), and passive_absorption_active (depth/Fase 5) — none of which are ported. Porting it now would mean stubbing all four inputs to defaults, making real-day parity meaningless. It is explicitly deferred.

### Success looks like

- 4 standalone Actors + 4 verbatim Calculator copies in `backend_nautilus/indicators/orderflow/`.
- Every published registry key is **byte-exact** vs the master calculator on synthetic data, and **< 1e-9** on the real-day slice (2026-03-10) — fed the same trade stream.
- The three wall-clock leaks (trapped:188, sweep:214, sweep:298) **never fire** in the Actors, proven by monkeypatch tests that make `time.time` raise, over a ≥36h day-crossing slice.
- `git diff master -- backend/` is empty (master untouched; the worktree's `backend/` tree is a read-only reference copy).

---

## 2. Scope

### In scope (DECIDED — 4 detectors)

1. **ImbalanceCalculator** (`imbalance.py`, 248 lines) — S. Standalone Actor + verbatim copy. `imbalance_buy_zones_{tf}` / `imbalance_sell_zones_{tf}` are `list[dict]`.
2. **AbsorptionDetector** (`absorption.py`, 322 lines) — S. Standalone Actor with optional klines-seed init. Vectorized-injection decision below.
3. **TrappedTraderDetector** (`trapped.py`, 289 lines) — M. Standalone Actor + bar-index aging + snapshot_window leak (L188). `_{tf}` key suffixes (e.g. `trapped_longs_active_4h`). Snapshot history 5m/15m/1h only.
4. **SweepDetector** (`sweep.py`, 355 lines) — M. Standalone Actor + timestamp-driven sliding windows + TWO leaks (L214, **L298 CRITICAL**).

### Out of scope (deferred — record clearly)

- **LevelRejectionCalculator** — deferred to a later lote, AFTER its dependencies are ported: footprint (VPOC/VAH/VAL), naked_vpoc (price_levels/oi_signals), vwap_session (general). It reads these as inputs; without them, real-day parity is meaningless. It also has a SOFT depth dep (`passive_absorption_active`) that lands in Fase 5. Porting it now = stubbing four inputs = a parity test that proves nothing.
- **Module orchestration / OrderFlow super-Actor** — out of scope. Each Actor is independent and subscribes to its own ticks/bars, mirroring Lote 1/2.
- **Live-mode wiring, depth (Module 3.2), liquidations, footprint, oi_signals, vwap, price_levels** — later lotes.
- **Performance inside the real BacktestEngine** — carried forward from Lote 2 (the synthetic for-loop harness limitation persists; see §5.6).

---

## 3. Approach

### 3.0 Pattern (unchanged from Lote 1/2)

For each detector: **copy the master calculator verbatim** into `backend_nautilus/indicators/orderflow/<name>.py` (zero logic edits — including keeping the `time.time()` fallbacks), then write a **standalone Actor** (`<name>_actor.py`) that inherits `Actor` directly and is the only place that injects sim-time. This keeps fidelity auditable (`git diff` of the copy vs master is just the import path) and isolates all Nautilus glue in the Actor.

`backend.config.TIMEFRAMES` is imported by every calculator. The copies import it the same way the existing Nautilus copies do (the worktree already resolves `backend.config` — see `cvd.py`, `delta.py` copies). No change to that wiring.

### 3.1 Wall-clock leak handling (3 leaks — DECISION)

**The copied calculators KEEP the `time.time()` fallback verbatim.** We do NOT edit master logic in the copy. Instead, the Actors **always pass sim-time** so the fallback branch is dead code in our path. This mirrors `aggressive_actor.py` exactly (header FR-AG-1: "NEVER calls time.time()... All sim-time injection via tick.ts_event").

| Leak | Site | Actor injection |
|---|---|---|
| trapped snapshot_window | `trapped.py:188` (`now_ts = now_ts_s if not None else time.time()`) | On bar close, call `snapshot_window(tf, now_ts_s=bar.ts_event / 1e9)` |
| sweep snapshot_window | `sweep.py:214` (same pattern) | On bar close (5m/15m/1h), call `snapshot_window(win, now_ts_s=bar.ts_event / 1e9)` |
| sweep get_all_indicators | `sweep.py:298` (`now_ms = now_ts_ms if not None else time.time()*1000`) — **CRITICAL: controls the 30s SWEEP_ACTIVE_WINDOW_MS check** | Always call `get_all_indicators(now_ts_ms=tick.ts_event // 1_000_000)` |

The sweep:298 leak is the dangerous one. Sweep state is published on **every tick** (no bar gate, because `sweep_detected` decays over a 30s wall-window). The Actor must therefore call `get_all_indicators(now_ts_ms=sim_ms)` from `on_trade_tick`, throttled by the same `SWEEP_ANALYZE_INTERVAL_MS`-style cadence the master uses, NOT from `on_bar`. If we let it fall back to `time.time()*1000`, the sweep would read as active forever in replay (sim-time is years in the past relative to wall-clock). The spec must pin this: **sweep publishes from on_trade_tick with sim-ms; bars only feed snapshot_window**.

**Test obligation (per leak)**: a monkeypatch test that replaces `time.time` (and `time.monotonic` for safety) with a function that raises, then runs the Actor over a **≥36h day-crossing slice**. If any fallback fires, the test errors. Three such tests: `trapped`, `sweep` (snapshot_window), `sweep` (get_all_indicators). This mirrors the Aggressive monkeypatch test exactly.

### 3.2 Absorption vectorized path (DECISION)

**The Nautilus Actor does NOT replicate the module.py:392-399 injection. It is a fast-mode-only artifact with no Nautilus equivalent.**

Reasoning — read the master code: module.py:383 gates the injection on `getattr(self, "_backtest_vectorized", False)`. That flag is set only in the **fast** backtest mode, where `process_trade()` is never called and bars arrive as precomputed klines (no tick stream). In that mode the calculator's `_current[tf]` buffer is empty at `close_period()`, so the module manually stuffs `buy_vol`/`sell_vol`/`open`/`close` into it first.

In Nautilus replay we run the **precise/full** equivalent: trades arrive tick-by-tick via `on_trade_tick → add_trade`, so `_current[tf]` accumulates buy_vol/sell_vol/open/close **naturally** before the bar-close handler calls `close_period(tf)`. The injection would be redundant and, worse, would double-count or clobber the naturally accumulated buffer.

The Nautilus migration does not have a fast/vectorized mode (the cache and replay are tick-based, per CLAUDE.md: "modo `fast` con depth dinámico aún no soportado", and the whole Nautilus port targets precise/full fidelity). **Therefore: standalone Actor, klines-seed init for warmup history, tick accumulation for the live bar, NO vectorized injection.** This MUST be documented in spec + design as an intentional omission with the fast-mode rationale, so a future reviewer doesn't flag it as a missing port.

For the **klines seed**: Absorption's `seed_from_klines(tf, klines)` pre-loads warmup history (last N closed bars before the replay window) so the percentile guard (`len(hist) < 5`) is satisfied from the start — identical purpose to CVD/Delta seeding in Lote 1. The Actor calls it in an `initialize()`/`on_start` phase from cached klines, exactly like the existing seeded actors.

### 3.3 Actor granularity (DECISION — all 4 standalone)

Confirmed by reading source: **none of the four has a daily/weekly/quarterly reset**, so none warrants `BaseAccumulatorActor` (which exists specifically for warmup-seed + periodic-reset indicators like Delta/CVD).

| Detector | Reset? | Seed? | Granularity |
|---|---|---|---|
| Imbalance | none (deque rolls by maxlen) | none | standalone, bar-close |
| Absorption | none (deque rolls by maxlen) | klines-seed (optional) | standalone + `initialize()` seed |
| Trapped | none (zones expire by bar_index age, not calendar) | none | standalone, bar-close + bar_index advance |
| Sweep | none (windows clean by trade ts) | none | standalone, tick-driven publish |

Each Actor subscribes only to the bar TFs it actually uses:
- **Imbalance, Absorption, Trapped**: TradeTick + bars for all 5 TFs (5m/15m/1h/4h/1D) — `close_period` runs per TF.
- **Trapped snapshot_window**: only 5m/15m/1h bars (the others have no snapshot history).
- **Sweep**: TradeTick (for `add_trade` + tick-cadence publish) + bars for 5m/15m/1h only (for `snapshot_window`). No 4h/1D subscription.

### 3.4 RegistryAdapter for complex payloads (DECISION — no change needed)

Confirmed by reading `backend_nautilus/registry/adapter.py`: it is an **in-memory `dict`** (`set(key, value)` → `self._store[key] = value`). It already stores `cvd_history` lists. Python dicts store `list[dict]` references natively — **no serialization step exists or is needed** in this layer. So:

- `imbalance_buy_zones_{tf}` / `imbalance_sell_zones_{tf}` (`list[dict]`)
- `imbalance_stacked_buy_zone_{tf}` (`list` or `None`)
- `trapped_longs_zones_{tf}` / `trapped_shorts_zones_{tf}` (`list[dict]`)
- `trapped_longs_nearest_{tf}` (`dict` or `None`)
- `sweep_recent_list` (`list[dict]`), `sweep_percentile_5m` (`dict`)

…all flow through `registry.set()` unchanged. The Actor just iterates `get_all_indicators(...)` and calls `registry.set(k, v)` for each, exactly like `aggressive_actor.py:182-184`. The **parity tests** are where serialization fidelity matters: they MUST compare `list[dict]` payloads **element-wise** (per-zone field-by-field, with `< 1e-9` tolerance on the float fields like `ratio`/`buy_vol`/`loss_pct`), not by naive equality. The spec must pin element-wise comparison helpers for the zone payloads.

### 3.5 Parity test reference (DECISION — straightforward)

These four are **self-contained**: no OI-degenerate-bug class of problem (Lote 2's OI bug came from cross-indicator replay coupling; absent here). Each Actor is fed the **same synthetic + real-day trade stream** as a bare master calculator, and we assert key-by-key equality. Per detector:

- **Synthetic**: deterministic crafted trades that exercise the detector's branches (stacked imbalance bins, absorption percentile + price-no-move, trapped zone aging past threshold, sweep 100ms price progression). Assert **byte-exact** all published keys.
- **Real-day (2026-03-10)**: replay the day's aggTrades through both paths, assert **< 1e-9** on all numeric keys, exact match on str/bool keys, element-wise on list[dict] keys.
- **Wall-clock**: the 3 monkeypatch tests over ≥36h crossing the 2026-03-10/11 boundary.

---

## 4. Acceptance criteria

- [ ] All published keys byte-exact synthetic, per detector (Imbalance, Absorption, Trapped, Sweep).
- [ ] < 1e-9 real-day (2026-03-10) per detector on numeric keys; exact on str/bool; element-wise on list[dict].
- [ ] 3 wall-clock leak monkeypatch tests GREEN (trapped:188, sweep:214, sweep:298) with `time.time` raising, over a ≥36h day-crossing slice.
- [ ] Imbalance + Trapped `list[dict]` zone payloads validated element-wise (per-field, 1e-9 on floats).
- [ ] Absorption vectorized-injection omission documented with fast-mode rationale (no missing-port flag).
- [ ] Sweep publishes from `on_trade_tick` with sim-ms (NOT on_bar) — 30s active window decays correctly in replay.
- [ ] `git diff master -- backend/` empty (master untouched).
- [ ] < 5s per Actor on the real-day slice, OR documented if the synthetic for-loop harness limitation applies (as in Lote 2).

---

## 5. Risks & open questions

### R-1 (HIGH) — sweep:298 sim-time path is the trickiest in the lote
Sweep state must be published on **every (throttled) tick**, not on bar close, because `sweep_detected` is a 30s wall-window decay. Wiring this from `on_trade_tick` with `now_ts_ms = tick.ts_event // 1_000_000` is a new pattern (Aggressive published on bar close). **Mitigation**: dedicated monkeypatch test asserting the active window decays exactly at 30s of sim-time; design phase pins the publish cadence (mirror master's `SWEEP_ANALYZE_INTERVAL_MS` gate to avoid per-tick publish cost).

### R-2 (MED) — Absorption seed vs tick-accumulation interaction
The klines seed pre-loads closed-bar history; the live bar accumulates via ticks. If the seed overlaps the replay window's first bar, history could double-count. **Mitigation**: seed strictly the bars BEFORE the replay start (same boundary discipline as CVD/Delta in Lote 1); parity test asserts the first real-day bar's percentile matches master fed the same seed.

### R-3 (MED) — list[dict] parity comparison correctness
Naive `==` on zone lists can pass/fail spuriously (float rounding, dict key order). **Mitigation**: the spec defines an element-wise comparison helper (sort zones by `price`/`level`, compare fields with 1e-9 float tolerance). Reused across Imbalance and Trapped tests.

### Open questions for spec/design
- Q1: Does the Nautilus replay expose cached klines for the Absorption seed the same way Lote 1 actors got them? (Design must confirm the seed source; likely the same `data_dir` klines path used by CVD/Delta actors.)
- Q2: Confirm the sweep tick-publish cadence — publish every tick, or gate on `SWEEP_ANALYZE_INTERVAL_MS` like master's `add_trade`? (Design decision; affects perf + parity timing.)

---

## 6. Carry-forward to record

- **level_rejection** → port AFTER footprint + vwap + price_levels (+ depth/passive_absorption_active for the absorption-confirmation branch in Fase 5).
- **Eventual master fidelity fixes** (independent of this port): remove the `time.time()` fallbacks at `trapped.py:188`, `sweep.py:214`, `sweep.py:298` in master so live can't leak wall-clock either. (Same class as the carried-forward `net_positions:163` / `funding:55` fixes from Lote 2.)
- **Perf inside real BacktestEngine** (carried from Lote 1/2): the synthetic for-loop harness is not representative; measure per-Actor inside the engine once the OrderFlow super-Actor is assembled.
- **Sub-agent path discipline** (carried from Lote 1): spec/tasks/apply MUST `cd` the worktree, use absolute paths, and `git rev-parse` check before any write. A prior agent wrote to master.

---

## 7. Next recommended

`sdd-spec` and `sdd-design` can run **in parallel** (both depend only on this proposal). Spec pins per-detector key contracts + parity/monkeypatch test obligations; design pins the Actor structure, the sweep tick-publish cadence, the Absorption seed source, and the element-wise comparison helper.
