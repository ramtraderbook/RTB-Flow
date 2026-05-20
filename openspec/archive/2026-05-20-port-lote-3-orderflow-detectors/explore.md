# SDD Explore — Lote 3: OrderFlow Detectors

> Backfilled from Engram observation #1042 (the explore agent had no Write tool).
> Change: `port-lote-3-orderflow-detectors` · Date: 2026-05-19

---

## 1. Detector Summary Table

| Detector | File | Lines | Bar-close? | Klines seed? | Depth dep? | Wall-clock leak | Cross-calc dep | Effort |
|---|---|---|---|---|---|---|---|---|
| AbsorptionDetector | orderflow/absorption.py | 322 | yes (close_period) | YES (seed_from_klines) | NO | None | delta (same buf, self-contained) | S |
| ImbalanceCalculator | orderflow/imbalance.py | 248 | yes (close_period) | NO | NO | None | None | S |
| TrappedTraderDetector | orderflow/trapped.py | ~289 | yes (close_period) | NO | NO | time.time() L188 (snapshot_window fallback) | None | M |
| SweepDetector | orderflow/sweep.py | 355 | snapshot only | NO | NO | time.time() L214, L298 (get_all_indicators, snapshot_window fallback) | None | M |
| LevelRejectionCalculator | orderflow/level_rejection.py | 273 | no explicit close | NO | YES (soft) | None | depth/passive_absorption_active + footprint + VWAP from registry | L |

---

## 2. Per-Detector Brief

### A. AbsorptionDetector (absorption.py, 322 lines)

**Registry keys** (all TF-suffixed, 5 TFs × 13 keys = 65 total):
- `absorption_buy_{tf}`, `absorption_sell_{tf}` — bool
- `absorption_percentile_{tf}`, `absorption_avg_delta_{tf}` — float
- `absorption_buy_cluster_{tf}`, `absorption_sell_cluster_{tf}` — bool
- `absorption_buy_streak_{tf}`, `absorption_sell_streak_{tf}` — int
- `absorption_buy_count_{tf}`, `absorption_sell_count_{tf}` — int
- `absorption_buy_strength_{tf}`, `absorption_sell_strength_{tf}` — float
- `absorption_active_{tf}` — bool
- Live (intra-bar): `absorption_buy_live_{tf}`, `absorption_sell_live_{tf}` — bool

**Inputs**: TradeTick only (add_trade). Bar close via close_period() per TF. Klines seed implemented (seed_from_klines).

**State**: deque history per TF (maxlen=ABSORPTION_LOOKBACK), current bar buffer per TF. No wall-clock. No depth.

**Vectorized backtest special path**: module.py injects buy_vol/sell_vol into `_current[tf]` before calling close_period() when in `_backtest_vectorized` mode — the Actor must replicate this injection logic (or document that tick-mode accumulation makes it unnecessary).

**Effort**: S

---

### B. ImbalanceCalculator (imbalance.py, 248 lines)

**Registry keys** (5 TFs × 17 keys = 85 total): buy/sell count, percentile, zones (list[dict]), stacked flags/counts/zones, dominant (str), diagonal buy/sell, trend (str), plus live variants.

**Inputs**: TradeTick (price-bucketed footprint per TF). Bar close via close_period(). No klines seed. No depth.

**State**: defaultdict footprint per TF, deque history per TF. No wall-clock. No resets.

**Effort**: S

---

### C. TrappedTraderDetector (trapped.py, ~289 lines)

**Registry keys** (5 TFs × 18 keys): longs/shorts active/count/volume/zones/nearest, v2.0 pct keys, severity (str), dominant (str), max_loss_pct.
NOTE: snapshot history only for 5m, 15m, 1h — pct stats return None for 4h and 1D.

**Inputs**: TradeTick (price-binned to $50). Bar close via close_period(). No klines seed. No depth.

**State**: _period_buf, _vol_map (persistent zones with bar_index), _bar_index, _vol_history, _snap_history (5m/15m/1h only). No resets.

**Wall-clock leak**: `snapshot_window()` at L188 uses `time.time()` as fallback when `now_ts_s=None`. Module passes `self._last_trade_ts_s or None`. FIX: Actor must always pass sim-time.

**Effort**: M (aging/expiry logic needs careful bar-index wiring in Actor)

---

### D. SweepDetector (sweep.py, 355 lines)

**Registry keys** (NOT TF-suffixed — sliding windows by wall duration): sweep_detected, direction, volume, price_range, levels, score, intensity, recent_list, count/buy/sell/dominant per 5m/15m/1h, percentile per window (dict).

**Inputs**: TradeTick (timestamp-driven sliding window, 100ms detection window). No bar close. No klines seed.

**State**: deque buffer (last 500ms), _recent_sweeps, _window_5m/_15m/_1h (time-based sliding), _snap_history (5m/15m/1h). State PURELY time-driven by trade timestamps. No daily/weekly resets.

**Wall-clock leaks**:
- L214: `snapshot_window()` — `time.time()` fallback (same pattern as trapped)
- L298: `get_all_indicators()` — `time.time() * 1000` fallback for `now_ts_ms`. CRITICAL: the SWEEP_ACTIVE_WINDOW_MS (30s) check uses this. In backtest the sweep appears active indefinitely unless sim-time is passed.

**IMPORTANT**: In vectorized mode, module.py sets sweep_detected=None explicitly (sweep requires tick-by-tick). The Actor works fully only in precise/full mode where process_trade_sync is called.

**Effort**: M

---

### E. LevelRejectionCalculator (level_rejection.py, 273 lines) — DEFERRED

**DEPTH DEPENDENCY** (soft): `update()` reads `passive_absorption_active` from the DEPTH registry (Module 3.2).

**Cross-indicator dependencies**: footprint (VPOC/VAH/VAL), naked_vpoc (price_levels/oi_signals), vwap_session (general), passive_absorption_active (depth/Fase 5).

DEFERRED to a later lote AFTER its dependencies are ported. Without them, real-day parity is meaningless.

**Effort**: L

---

## 3. Dependency Graph

```
TradeTick
  ├── AbsorptionDetector     (self-contained, klines seed)
  ├── ImbalanceCalculator    (self-contained, no seed)
  ├── TrappedTraderDetector  (self-contained, bar-index aging)
  └── SweepDetector          (self-contained, timestamp-driven)

BarClose (on_period_close)
  ├── AbsorptionDetector.close_period(tf)    — needs vectorized injection (eval)
  ├── ImbalanceCalculator.close_period(tf)
  ├── TrappedTraderDetector.close_period(tf) — bar-index advance + snapshot_window
  └── SweepDetector.snapshot_window(tf)      — for 5m/15m/1h only
```

---

## 4. Red Flags

- **RF-1**: LevelRejection depth dependency (SOFT but structural) → DEFERRED.
- **RF-2**: time.time() fallbacks in trapped + sweep snapshot_window → Actor always passes sim-time.
- **RF-3**: sweep.get_all_indicators() time.time() fallback (L298) → Actor always passes now_ts_ms=sim_time_ms. Critical for the 30s active window.
- **RF-4**: AbsorptionDetector vectorized-backtest injection → evaluate whether tick-mode accumulation makes it unnecessary in Nautilus.
- **RF-5**: Imbalance complex payload (list[dict]). RegistryAdapter (in-memory dict) handles natively; parity tests must compare element-wise.

---

## 5. Recommended Port Order

1. ImbalanceCalculator (S) — simplest, no deps, no leaks
2. AbsorptionDetector (S) — klines seed already patterned from CVD/Delta
3. TrappedTraderDetector (M) — bar-index aging + snapshot wall-clock fix
4. SweepDetector (M) — timestamp-driven sliding windows + two wall-clock fixes
5. ~~LevelRejectionCalculator (L)~~ — DEFERRED (cross-module deps not ported)

---

## 6. Actor Granularity Recommendation

All detectors: **standalone actors** (NOT BaseAccumulatorActor). None has daily/weekly/quarterly resets. Absorption is borderline: standalone with optional klines-seed initialization (mirror CVD seed but without inheriting reset machinery).

---

## 7. Parity Test Strategy

| Detector | Synthetic test | Real-day test |
|---|---|---|
| Imbalance | Feed price-bucketed volumes → assert stacked/dominant/zones | < 1e-9 on counts, element-wise zones |
| Absorption | Feed N bars via add_trade+close_period → assert percentile + cluster | < 1e-9 on percentile |
| Trapped | Feed trades at known bins, advance bar, advance price past threshold → assert zones | compare zone counts + loss_pct |
| Sweep | Feed trades in 100ms windows with price progression → assert detected | compare count/direction per window |
