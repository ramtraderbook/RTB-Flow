# Design: Footprint Bar Lifecycle Fix

## 1. Problem Summary

`FootprintCalculator` has **two competing authorities** for deciding when a period ends:

| Authority | Trigger | Problem |
|-----------|---------|---------|
| `_sync_live_period()` | Trade timestamp crosses period boundary | Rolls the live bucket **immediately on the next trade** — before the aggregator calls `close_period()` |
| `close_period()` | Aggregator fires the period-close callback | Arrives **after** live already rolled; finds `live_start != period_start` → falls into the empty-fp branch |

**Failure modes observed by Judgment Day:**

1. **Data loss on late close** — `_sync_live_period()` snaps the completed bucket into `_pending_rollover` (keyed by its start timestamp). `close_period()` pops it correctly **only if the key matches exactly**. If the aggregator computes `period_start` in ms but the pending key is in seconds (or vice versa), the pop misses → bucket written to `_history` as empty `{}`.

2. **Double-advance race** — If two trades arrive within the same async tick that straddles a boundary, both may call `_sync_live_period()` before the aggregator fires `close_period()`. The first trade saves the bucket to `_pending_rollover`; the second overwrites `_pending_rollover[current_start]` with a partially-accumulating new bucket (the second trade is routed to the new bucket while the first was going to the old one — units misrouted into the wrong period).

3. **Frontend state corruption** — `_live_state` flips to `AWAITING_TRADES` inside `_sync_live_period()` (trade path) and again inside `close_period()` (aggregator path). The frontend can therefore see `AWAITING_TRADES` briefly **while a bar is accumulating**, breaking the live panel timer.

**Root cause:** period identity is computed independently in two places using two different formulas (ms vs seconds, `math.floor` vs `//`).

---

## 2. Proposed Lifecycle Model

**Single source of truth: the aggregator.**

The aggregator (`TimeframeAggregator`) already owns the authoritative period boundary because it is the entity that decides when to call `close_period()`. `FootprintCalculator` must be **passive** with respect to period transitions — it only accumulates data inside a period and waits for the aggregator to tell it when that period ends.

`_sync_live_period()` becomes a **read-only validator**: it verifies that the incoming trade belongs to the period already opened by the aggregator, and **asserts** if it does not (dev-mode guard, no silent rollover).

```
Aggregator owns boundary          FootprintCalculator is passive
─────────────────────────────     ─────────────────────────────
open_period(tf, start_ms)    →    _open_active_bar(tf, start_ms)
add_trade(trade)             →    _accumulate(tf, trade)          
close_period(tf, start_ms)   →    _seal_and_archive(tf, start_ms)
```

---

## 3. State Machine

```
           open_period(tf, start)
IDLE ──────────────────────────────→ ACTIVE
                                         │
                                         │ add_trade() calls (0..N)
                                         │
                              close_period(tf, start)
                                         │
                                         ▼
                                      SEALED ──→ archived to _history
                                         │
                              open_period(tf, next_start)
                                         │
                                         ▼
                                      ACTIVE  (next bar)
```

States per TF:
- `IDLE` — initial state, no period open yet.
- `ACTIVE` — period open, accumulating trades (`footprint_live_state = ACTIVE`).
- `AWAITING_TRADES` — period open but zero trades received yet (`footprint_live_state = AWAITING_TRADES`). Sub-state of ACTIVE, purely for frontend display; resolved to ACTIVE on first trade.
- `SEALED` — `close_period()` was called; the bar is in the process of being archived. Transitions immediately back to ACTIVE via the next `open_period()`.

**Forbidden transition:** `add_trade()` must NEVER cause a state transition from ACTIVE → IDLE/SEALED. Only `close_period()` (from aggregator) may do that.

---

## 4. Data Structures

```python
@dataclass
class _ActiveBar:
    tf: str
    period_start_ms: int       # authoritative start (ms, from aggregator)
    period_end_ms: int         # = period_start_ms + duration_ms
    fp: defaultdict            # {price_level: {buy_vol, sell_vol, trade_count}}
    awaiting: bool = True      # True until first trade lands
```

```python
class FootprintCalculator:
    _active: dict[str, _ActiveBar | None]   # one per TF, None = IDLE
    _history: dict[str, deque]              # deque(maxlen=20) per TF, closed bars
    # NO _pending_rollover — eliminated
    # NO _live_period_start/_end — replaced by _active[tf].period_start_ms
```

Removing `_pending_rollover` is the key structural change: it was the buffer that allowed the two-authority problem to exist. Without it, there is nothing to buffer because only the aggregator triggers transitions.

---

## 5. Event Flow

```
Aggregator                         FootprintCalculator
──────────                         ───────────────────
open_period(tf, start_ms)  ──────→ _active[tf] = _ActiveBar(tf, start_ms, end_ms)
                                    state → AWAITING_TRADES

process_trade(trade)
  for each tf:
    buf.add_trade(trade)   ──────→ _accumulate(tf, trade)
                                    assert trade.ts_ms in [start_ms, end_ms)
                                    _active[tf].fp[level] += qty
                                    _active[tf].awaiting = False
                                    state → ACTIVE

_close_period(buf)         ──────→ close_period(tf, buf.period_start_ms)
                                    bar = _active[tf]
                                    result = _build_profile(bar.fp)
                                    _history[tf].append(result)
                                    _active[tf] = None  # SEALED → IDLE momentarily

open_period(tf, next_start)──────→ _active[tf] = _ActiveBar(...)  # ACTIVE / AWAITING
```

The aggregator/replay loop calls `open_period()` as the **first** action when it resets a buffer (before adding the boundary trade). This guarantees the footprint has an open bar ready before any trade is accumulated into it.

**`add_trade()` guard (assertion in dev, log+drop in prod):**
```python
if self._active[tf] is None or not (
    bar.period_start_ms <= trade_ts_ms < bar.period_end_ms
):
    logger.error("Trade ts %d outside active bar %s — dropped", trade_ts_ms, tf)
    return
```

---

## 6. Invariants

| # | Invariant |
|---|-----------|
| I-1 | `_active[tf]` is `None` only between `close_period()` and the next `open_period()` — a window measured in microseconds, never visible to external callers |
| I-2 | Every trade ts that the aggregator routes to timeframe `tf` falls within `[period_start_ms, period_end_ms)` of `_active[tf]` |
| I-3 | `_history[tf]` grows by exactly 1 entry per `close_period()` call — no empty entries, no duplicates |
| I-4 | `footprint_live_state` transitions: IDLE → AWAITING_TRADES → ACTIVE → (AWAITING_TRADES after close) |
| I-5 | The `period_start_ms` passed to `close_period()` always equals `_active[tf].period_start_ms`; mismatch is a hard error |

---

## 7. Migration Plan

**Blast radius: low** — `footprint.py` changes plus explicit open-period calls from the aggregator/replay paths.

| Step | Change | File | Risk |
|------|--------|------|------|
| 1 | Add `open_period(tf, start_ms)` method | `footprint.py` | None — additive |
| 2 | Replace `_sync_live_period()` with passive guard | `footprint.py` | Medium — remove rollover logic |
| 3 | Replace `_pending_rollover` dict with `_active` dataclass | `footprint.py` | Medium — structural |
| 4 | Add `on_period_open()` so callers can open the footprint explicitly | `module.py` | Low — additive |
| 5 | Update `TimeframeAggregator.process_trade()` to open the footprint on first init and rollover | `aggregator.py` | Low — hook already exists |
| 6 | Update replay fast path to open the footprint when a new period starts | `replay.py` | Low — local helper |
| 7 | Remove `_live_period_start/end` and `_last_trade_ts` from `FootprintCalculator` — read from `_active[tf]` | `footprint.py` | Low — internal only |

**Backward compatibility:** `get_live_indicators()`, `get_all_indicators()`, `get_current_vpoc()` keep their exact signatures and return shapes — zero frontend/signal-engine impact.

**Backtest path:** `replay.py` calls `close_period()` directly; it must also call `open_period()` before routing the first trade of the next bar. In fast replay this happens in the boundary-detection loop.

---

## 8. Risks / Tradeoffs

| Risk | Probability | Mitigation |
|------|-------------|-----------|
| Aggregator calls `add_trade()` before `open_period()` on first startup | Medium | Initialize all TFs to IDLE; first `open_period()` is triggered by first trade in aggregator's `process_trade()` before `buf.add_trade()` |
| `open_period()` called twice without `close_period()` (bug in caller) | Low | Assert: log error and overwrite — safer than silent corruption |
| Backtest replay missing `open_period()` call | Low | Add assertion in `_accumulate()` that fails fast in tests |
| Transition window (SEALED → next ACTIVE) exposes `_active[tf] = None` to concurrent reads | Low | Python GIL + asyncio single-thread model; no true concurrency within the event loop |

**Tradeoff accepted:** The aggregator now has slightly more responsibility (must call `open_period()`). This is correct — the entity that owns period boundaries should own period lifecycle. The alternative (keeping `_sync_live_period()`) trades correctness for convenience and has been proven unsafe.
