# Proposal: Port Lote 2 — OHLCV + BarStats + OpenInterest to Nautilus

**Change**: `port-lote-2-bars-and-oi`
**Phase**: Fase 2, Lote 2 (Módulo 3.0 General — bar-derived + OI)
**Worktree**: `C:\Users\ramir\Desktop\RTB-Flow-nautilus` (branch `migrate/nautilus`)
**Date**: 2026-05-19
**Builds on**: Lote 1 (`port-lote-1-accumulators`, archived) — `BaseAccumulatorActor` + standalone Actor pattern, 29/29 GREEN.

---

## 1. Intent

### Problem
Lote 1 ported the four simple tick accumulators (Delta, Aggressive, VolumeAnalyzer, TradeActivity) to Nautilus Actors with proven byte-exact parity. The next slice of Módulo 3.0 is the **bar-derived** family: OHLCV bars, per-bar statistics (BarStats), and the Open Interest tracker. These three are the natural next step because OHLCV and BarStats are pure tick-driven (same shape as Lote 1) and OpenInterest is the first indicator that needs a **REST-replay mechanism** — the lookup-dict pattern the old backtester already uses. Porting OI now also unblocks BarStats's `avg_oi_change` metric, which consumes raw OI through a side-channel.

### Why now
- Data is ready: aggTrades (69 days) for OHLCV/BarStats; OI history 5m parquet (26 days from 2026-02-13) for OI + `avg_oi_change`.
- The Lote 1 hybrid pattern (`BaseAccumulatorActor` + thin Actors) is validated and ready to reuse — momentum cost is low.
- OI is the LAST REST indicator with usable historical data. Funding + NetPositions have NO backfillable data (Binance 30-day retention), so deferring them keeps this lote shippable without spending on data downloads now.

### Success
- OHLCV, BarStats, OITracker run as Nautilus Actors with parity vs the old backtester.
- A single, shared `OILookup` helper feeds both BarStatsActor and OITrackerActor, producing the **identical** `{ts_ms -> oi}` mapping as `replay.py`.
- `git diff master -- backend/` is empty (master untouched; all work in `backend_nautilus/`).
- Each Actor backtests 1 day in < 5s.

---

## 2. Scope

### In scope (3 indicators)
1. **OHLCV** (`backend/indicators/general/ohlcv.py`, 96 lines) — tick-derived OHLCV bars per TF. Effort S. 6 keys x 5 TFs = 30 keys.
2. **BarStats** (`backend/indicators/general/bar_stats.py`, 304 lines) — per-bar stats + rolling-lookback window stats (avg/stddev) + OI-change-per-bar. Consumes raw OI via `update_oi()`. Effort M. 9 keys x 5 TFs = 45 keys.
3. **OpenInterest** (`backend/indicators/general/open_interest.py`, 459 lines) — OI tracker. In backtest fed from the OI lookup dict (`oi_history/*.parquet`, column `sum_open_interest`). Effort M. 12 keys.

Plus one shared infrastructure piece: **`OILookup` helper** in `backend_nautilus/` (the replay mechanism, §4).

### Out of scope (DEFERRED — do NOT port; per scope-decision #1033)
- **Funding** (`general/funding.py`) — needs a `/fapi/v1/fundingRate` download. Forward live recording later.
- **NetPositions** (`general/net_positions.py`) — real-day parity is **impossible**: Binance retains `topLongShortPositionRatio` only ~30 days, so Jan–Mar 2026 is already expired. Forward live recording only.
- Both carry **pre-existing wall-clock fidelity bugs in master** (`net_positions.py:163` `time.time()`; `funding.py:55` `datetime.now()`) to fix when they are eventually ported. NOT introduced by us.
- Live REST polling wiring (OI `poll()` loop / live integration). This lote is backtest-parity-first; live wiring follows the same path as the rest of the migration later.
- Symmetric live/backtest OI data path (Option A custom-data). Explicitly deferred — see §4 asymmetry note.

---

## 3. Approach (overview)

Reuse the Lote 1 hybrid model verbatim:
- **Calculators copied verbatim** from master into `backend_nautilus/indicators/general/` — single source of truth, zero logic edits. This is what guarantees parity.
- **Thin Actors** glue Nautilus (`TradeTick` / `Bar` / timers) to the calculators, then `publish_data(snapshot)` on bar close and write flat keys into `RegistryAdapter`.
- **Standalone Actors** (not fused) where there is no intra-bar cross-calc coupling — confirmed below by reading the sources.

---

## 4. KEY DECISION — OI replay mechanism (shared `OILookup` helper)

### Decision: Option B (pre-loaded lookup dict), extracted into ONE shared helper.

Build `backend_nautilus/indicators/general/oi_lookup.py` exposing a small `OILookup` class used by **both** BarStatsActor and OITrackerActor. It is a bit-exact replica of the old replay mechanism.

**What it does (matches `replay.py:724-740` + `_get_oi_for_period` at `1385-1393`):**
```
- Load every data/btcusdt/oi_history/*.parquet (sorted by filename).
- Build dict: {int(row.timestamp) -> float(row.sum_open_interest)}.
- Lookup at a period start:
    snap_ms = (period_start_ms // 300_000) * 300_000   # snap to nearest 5m boundary
    oi = lookup.get(snap_ms, 0.0)                       # default 0.0 on miss
```

**Parity contract:** the produced `{ts -> oi}` map and the per-period lookup MUST be byte-identical to `replay.py`. Same column (`sum_open_interest`), same `int()`/`float()` casts, same 5m snapping, same `0.0` default. This is an explicit acceptance test (§7).

**Why Option B over A/C:**
- Option B is the **only** option that is byte-exact with the old backtester out of the box — and parity vs the old backtester is the whole point of the migration. Options A (custom-data) and C (replay actor) introduce new Nautilus surface and a re-derivation of the timing, which risks subtle divergence.
- Funding/NetPositions are deferred, so we don't need A's generalization right now. When they come back (forward recording), Option A is the right home for them — recorded as carry-forward.

### How each consumer uses it
- **OITrackerActor**: at each 5m boundary (or at bar close — see granularity below), reads `OILookup.get(period_start_ms)` and feeds it into the calculator's poll/update path. OI's own logic (trends, percentiles, divergence, flush) runs unchanged on the calculator.
- **BarStatsActor**: on bar close, calls `bar_stats_calc.update_oi(OILookup.get(period_start_ms))` BEFORE finalizing the bar's `oi_change`, exactly matching the old `on_period_close` injection order so `avg_oi_change` lands identically.

### Asymmetry note (documented, NOT fixed now)
In LIVE, OI arrives from a 60s REST poll callback. In BACKTEST, it arrives from `OILookup`. This live/backtest asymmetry **exists in the old system too** — the old backtester never calls `poll()`; it injects via the lookup. We preserve the asymmetry deliberately. "Fixing" it (Option A symmetric data path) is deferred and recorded as carry-forward. This is acceptable because the OI values themselves are sourced from the same Binance OI series; only the transport differs.

---

## 5. KEY DECISION — Actor granularity

Applying the Lote 1 rule: **fuse Actors ONLY if there is intra-bar cross-calc coupling** (one calc reads another's output mid-bar). I read all three sources to decide.

### Finding: OHLCV and BarStats are INDEPENDENT
- `OHLCVCalculator.update()` accumulates from `trade["price"]` / `trade["quantity"]` (no buy/sell split).
- `BarStatsCalculator.update_trade()` accumulates from `is_buyer_maker` to split buy/sell volume, and computes its own open/high/low/close internally (`_BarAccumulator.add_trade`).
- **BarStats does NOT read OHLCV output.** They overlap conceptually (both derive OHLC), but each recomputes from raw ticks independently. No cross-calc coupling.
- Therefore: **keep them SEPARATE** Actors. Fusing would couple two independent parity surfaces and complicate per-indicator perf profiling for no benefit.

### Decision matrix

| Actor | Base class | Inputs | Rationale |
|---|---|---|---|
| `OHLCVActor` | `BaseAccumulatorActor` | TradeTick + Bar subs | Pure tick accumulator, identical shape to Lote 1. Reuses warmup/bar-type scaffolding. |
| `BarStatsActor` | `BaseAccumulatorActor` | TradeTick + Bar subs + `OILookup` injection at bar close | Tick accumulator like Lote 1, PLUS OI side-channel on close. Base class fits; OI is an extra dependency injected in `on_bar`. |
| `OITrackerActor` | **Standalone `Actor`** (does NOT inherit `BaseAccumulatorActor`) | `OILookup` (5m driven) + TradeTick (price only, for divergence) | OI is NOT tick-accumulated — it is lookup-driven on a 5m cadence. The base class's tick-accumulate + kline-warmup scaffolding does not apply (OI warms from OI parquet, not klines). A thin standalone Actor is cleaner than bending the base class. |

### Why OITrackerActor is standalone
`BaseAccumulatorActor` exists to share **tick accumulation + kline-resample warmup + bar-type subscription**. OITracker does none of those: it is driven by 5m OI snapshots, warms from OI parquet (not klines), and only needs `TradeTick` for the current price used in divergence/flush. Forcing it under the base class would mean overriding most of the base behavior — a worse fit than a clean standalone Actor. This mirrors Lote 1's "standalone when the shape doesn't match" judgment.

### Driving cadence for OITrackerActor
The old backtester injects OI at every `on_period_close` (per TF), but the lookup snaps to 5m boundaries, so the effective resolution is 5m. The Actor should drive OI updates on a deterministic 5m cadence (a 5m bar subscription or 5m timer) so the trend/percentile deques fill exactly as in the old system. Exact cadence wiring is a design-phase decision; the constraint is: **same number of OI updates at the same timestamps as the old backtester** so the rolling deques (short=30, long=48, week=336) match.

---

## 6. Parity test date windows (data constraints)

| Indicator | Synthetic parity | Real-day parity | Notes |
|---|---|---|---|
| OHLCV | byte-exact | < 1e-9 on ANY date with aggTrades (full 2026-01-01...2026-03-10) | No OI dependency. |
| BarStats (tick metrics) | byte-exact | < 1e-9 on ANY date | volume/delta/stddev/avg_volume/avg_delta independent of OI. |
| BarStats `avg_oi_change` | synthetic w/ injected OI | only testable >= **2026-02-13** | OI data starts 2026-02-13. Before that, `oi_change=None` -> `avg_oi_change=None` in BOTH systems (matches by construction). Document the cut: pick a real-day parity date in [2026-02-13, 2026-03-10]. |
| OpenInterest | synthetic w/ injected OI series | < 1e-9 on a date in [**2026-02-13**, 2026-03-10] | Needs OI deques pre-filled; cannot parity-test before OI data start. |
| `OILookup` map | exact equality | the `{ts->oi}` dict and per-period lookup MUST equal `replay.py`'s output exactly | Standalone unit test, no date window needed. |

---

## 7. Acceptance criteria

- **OHLCV**: all 30 keys byte-exact on synthetic; < 1e-9 vs old backtester on any aggTrades date.
- **BarStats**: 45 keys byte-exact on synthetic; < 1e-9 real-day; `avg_oi_change` validated on a date >= 2026-02-13 with `OILookup` injection.
- **OpenInterest**: 12 keys < 1e-9 real-day on a date >= 2026-02-13, matching the old backtester's OI lookup behavior exactly (trends, percentiles, divergence, flush, change-pct).
- **OILookup**: produces an identical `{ts -> oi}` mapping AND identical per-period 5m-snapped lookup (incl. `0.0` default) as `replay.py`.
- `git diff master -- backend/` is empty.
- Each Actor backtests 1 day in < 5s.
- Calculators are copied verbatim (no logic edits) — only Actor glue is new.

---

## 8. Risks & mitigations

1. **OI 5m-snapping / boundary mismatch** — if the Actor's period-start computation diverges from `(period_start_ms // 300_000) * 300_000`, deque fill timestamps drift and percentiles/trends diverge. *Mitigation*: `OILookup` owns the snapping; Actors pass raw `period_start_ms` only. Dedicated equality test vs `replay.py`.
2. **OITrackerActor cadence drift** — wrong number/timing of OI updates breaks the rolling deques (short=30/long=48/week=336) and 1h/4h/day change lookups. *Mitigation*: drive on a deterministic 5m cadence; design phase pins exact wiring; parity test asserts deque contents at a known timestamp.
3. **`avg_oi_change` ordering on bar close** — BarStats must inject `update_oi()` BEFORE finalizing the closed bar's `oi_change`, exactly as the old `on_period_close` order. Wrong order shifts OI change by one bar. *Mitigation*: replicate injection order in `on_bar`; parity test covers a date >= 2026-02-13.

---

## 9. Carry-forward (record at archive)

- **Funding + NetPositions**: forward live recording setup (download/record tooling) + fix the pre-existing wall-clock fidelity bugs (`net_positions.py:163`, `funding.py:55`) when ported. Consider Option A (custom-data) as their symmetric replay home.
- **Symmetric OI data path** (Option A) to remove the live/backtest transport asymmetry — optional future hardening.
- **Per-indicator perf profiling**, especially BarStats rolling-lookback window stats (cache already exists in master; verify it carries over with parity).

---

## 10. Next phase

Run `sdd-spec` and `sdd-design` in parallel:
- **spec**: per-indicator FRs, the 87 registry keys, the `OILookup` parity contract, acceptance gates with the date windows above.
- **design**: Actor class designs (OHLCVActor, BarStatsActor, OITrackerActor), `OILookup` API, OI driving cadence wiring, snapshot payload shapes, warmup sources (klines for OHLCV/BarStats vs OI parquet for OITracker).
