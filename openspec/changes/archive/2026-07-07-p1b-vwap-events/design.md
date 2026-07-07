# Design: p1b-vwap-events (VWAP reclaim / stretch / slope)

## Technical Approach

Add three additive keys per period (`session`, `weekly`) inside the existing
`get_indicators()` dicts. `_stretch` is a pure function; `_reclaim` and `_slope` add
bounded per-instance state initialized in `__init__` and driven **only** from
`update_trade()`/`update_with_trade()` sim-time (`_last_ts_s`). Both engine mirrors
(`backend/` + `backend_nautilus/`) change identically in the same PR. Keys read by the
actor's generic publish loop — no actor wiring. Sim-time source already exists:
session uses `_last_ts_s` (Nautilus raises `MissingSimTimeError` when `<=0`); weekly
same. Periods scoped to **session + weekly only** (monthly/annual deferred: each needs
per-period reset plumbing not worth the line budget).

## Architecture Decisions

### Slope sampling cadence (fidelity-critical)
**Choice**: Sample VWAP into `deque(maxlen=N+1)` on **sim-time bucket boundaries** inside
`update_trade`, NOT in `get_indicators`. Bucket = `int(now_s // INTERVAL)`; append current
VWAP once when bucket increments; store `(bucket, vwap)`. Session `INTERVAL=300s` (5m, the
system's decision cadence), weekly `INTERVAL=3600s` (1h, weekly's kline resolution). `N=3`
→ 15m / 3h lookback. `slope` = None until len==N+1, else sign of `(newest-oldest)/oldest*1e4`
bps vs deadzone `_SLOPE_FLAT_DEADZONE_BPS=2.0` (BTC ~$20 at $100k — filters cumulative-VWAP
micro-noise). Clear deque + last_bucket on session daily reset / weekly reset.
**Alternatives**: sample per publish-throttle cycle (rejected — publish cadence is
actor/throttle-dependent, so "N bars ago" would jitter and break determinism across
run configs); wall-clock timer (rejected — fidelity violation).
**Rationale**: bucket sampling is deterministic, sim-time-driven, decoupled from publish
jitter, one sample per bar guaranteed.

### Reclaim state machine (`_ReclaimTracker`)
**Choice**: New lightweight per-period tracker modeled on `_BreakoutTracker` but
crossing-only (no bar-close confirmation): holds `last_side ∈ {None,ABOVE,BELOW}`,
`fire_side`, `fire_s`. In `update_trade`, compute side from `price` vs `vwap`:
first obs (`last_side is None`) → set side, emit nothing (None); genuine transition
BELOW→ABOVE and cooldown elapsed → latch `fire_side=LONG_RECLAIM`, `fire_s=now_s`;
ABOVE→BELOW → `SHORT_RECLAIM`. Always update `last_side`. `get_indicators` returns
`fire_side` while `now_s - fire_s < cooldown`, else `None` (cooldown doubles as the
active-window AND the re-fire suppressor — identical semantic to `_VwapTapTracker.is_active`).
Cooldown reuses tap defaults: **session 180s, weekly 300s**. Reset `last_side=None` on
session/weekly reset (VWAP discontinuity must not fire a phantom crossing).
**Alternatives**: bool key (rejected by locked decision — directional is richer, matches
ABOVE/BELOW string convention); consume-on-read latch like breakout (rejected — session
`get_indicators` takes no ts and has no consume pattern; is_active window is the house style).
**Rationale**: reuses proven sim-time cooldown arithmetic; no false-fire on first obs.

### Stretch (pure categorization)
**Choice**: `_stretch(price, vwap, sd)` → `STRETCHED_ABOVE_2SD / _1SD / NORMAL /
BELOW_1SD / BELOW_2SD`; `None` when `vwap` is None/0 **or `sd<=0`** (warmup). Computed from
`vwap`+`sd` source values, not the published band keys.
**Rationale**: independent of reclaim (locked: may co-fire); sidesteps the band bug (below).

### Pre-existing 0.0-on-warmup band bug
**Choice**: Document, do NOT fix. `vwap.py:218-221` returns `0.0` (not None) on warmup for
`vwap_session_{1,2}sd_*`. `vwap_multiperiod.py` `_sd_bands` already returns None (no bug).
New keys MUST return None; because `_stretch` returns None on `sd<=0`, it cannot inherit the
bug. Fixing the existing band key is out of scope (keep change focused).

## File Changes
| File | Action | Description |
|------|--------|-------------|
| `backend/indicators/general/vwap.py` | Modify | session reclaim/stretch/slope + state in `__init__`/`update_trade` |
| `backend_nautilus/indicators/general/vwap.py` | Modify | mirror (sim-time already fail-loud) |
| `backend/indicators/general/vwap_multiperiod.py` | Modify | weekly reclaim/stretch/slope + reset-clear |
| `backend_nautilus/indicators/general/vwap_multiperiod.py` | Modify | mirror |
| `backend/llm/semantic_catalog.yaml` | Modify | extend `vwap_position` family (6 keys) |
| `backend/signals/strategies/*.yaml` | Create | one reference `enabled: false` strategy |
| `backend_nautilus/tests/test_vwap_cross_engine_parity.py` | Create | byte-identity for new keys (VP-parity pattern) |
| `backend_nautilus/tests/` (unit) | Create | reclaim/slope/stretch + warmup-None |

## Interfaces
New keys: `vwap_{session,weekly}_reclaim` (LONG_RECLAIM/SHORT_RECLAIM/None),
`_stretch` (5-way str/None), `_slope` (RISING/FALLING/FLAT/None). All read-only in
`get_indicators`; crossing/sampling occurs in the per-trade update methods.

## Testing Strategy
| Layer | What | Approach |
|-------|------|----------|
| Unit `_ReclaimTracker` | first-obs→None; BELOW→ABOVE→LONG_RECLAIM; cooldown suppresses re-fire; reset clears side | feed sides + advance `now_s` (never sleep) |
| Unit slope | rising/falling/flat/deadzone; <N+1 samples→None; reset clears deque | drive sim-time buckets |
| Unit stretch | each zone + None on `sd<=0`/None vwap | pure calls |
| Parity | new keys byte-identical Legacy↔Nautilus | feed identical sim-time trades to both calculators; extend `_CORE_KEYS` |
| Determinism | existing suite stays green | rerun |

## Migration / Rollout
Additive-only; no schema migration. **Post-merge: rebuild Cribado cache**
(`build_cache_nautilus.py`) — `code_hash` drifts in `backend_nautilus/indicators/general/`.

## PR-split forecast (400-line guard)
Estimate ~390 changed lines — **at budget**. If catalog+tests push over,
split: **PR1 = stretch (pure categorization, both engines) + catalog + parity**;
**PR2 = reclaim + slope (stateful) + their unit tests**. Flagged: `400-line budget risk: Medium`.

## Open Questions
- [ ] Monthly/annual extension — deferred; confirm acceptable for p1b.
