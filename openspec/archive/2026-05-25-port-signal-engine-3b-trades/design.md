# Design — Fase 3b: TRADES parity (port exit path + slim simulator into YAMLSignalStrategy)

Status: design complete · Backend: openspec + engram · Master: READ-ONLY (untouched)
Depends on: proposal.md (this change), explore.md (this change), Fase 3a (signals parity, archived)

## 0. Architecture in one line

Copy `exit_manager.py` (+`OpenPosition`/`ExitSignal`) and `simulator.py` (+`TradeSimulator`/`SimulatedTrade`) **verbatim** (import edits only) into `backend_nautilus/`, then add a position gate + a per-segment exit loop inside `YAMLSignalStrategy.on_bar(5min)` that replicates `replay.py::_replay_precise` exactly — **using tick-exact `ohlcv_5m_low/high` from the registry, never Nautilus `bar.low/high`** — so the new trade history matches master byte-for-byte under A/B.

## 1. File layout

New / modified under the worktree (`C:\Users\ramir\Desktop\RTB-Flow-nautilus`):

```
backend_nautilus/backtest/__init__.py            NEW  (empty package marker)
backend_nautilus/backtest/config.py              NEW  (copy BacktestConfig verbatim — see §1.1)
backend_nautilus/backtest/simulator.py           NEW  (copy TradeSimulator + SimulatedTrade verbatim, 1 import edit)
backend_nautilus/signals/exit_manager.py         NEW  (copy ExitManager + OpenPosition + ExitSignal verbatim, drop FreshnessTracker import)
backend_nautilus/signals/yaml_signal_strategy.py MOD  (+position gate, +exit loop, +sim wiring, +on_stop force-close; ~80-110 LOC)
backend_nautilus/tests/test_trade_parity.py      NEW  (A/B trade harness)
backend_nautilus/tests/test_ohlcv_5m_extremes.py NEW  (registry extremes == numpy min/max verification)
```

CONFIRMED: `backend_nautilus/backtest/` does **not** exist yet (Glob returned nothing). It must be created as a new package with `__init__.py`.

### 1.1 `config.py` — copy, do not reuse master's

The explore note assumed `backend_nautilus/backtest/config.py` already exists; it does **not** (no `backend_nautilus/backtest/` dir at all). The worktree must NOT import `backend.backtest.config` because that pulls master into the nautilus venv and risks the `git diff master` invariant tooling. **Decision: copy `BacktestConfig` verbatim** into `backend_nautilus/backtest/config.py`. It is a pure `@dataclass` with zero imports beyond `dataclasses`/`typing` (verified) — a clean copy with no edits. `TradeSimulator.__init__(self, config)` only reads attributes (`slippage_pct`, `taker_fee`, `maker_fee`, `entry_fee_type`, `exit_fee_type`, `initial_capital`, `leverage`, sizing overrides), so the copy is sufficient.

### 1.2 import edits required on copy

- `simulator.py`: change `from backend.backtest.config import BacktestConfig` → `from backend_nautilus.backtest.config import BacktestConfig`. Nothing else (no async, no registry, pure math — verified in explore).
- `exit_manager.py`: 
  - DROP `from backend.signals.freshness import FreshnessTracker` entirely (same pattern already applied in `trigger_evaluator.py`). FreshnessTracker has **no module in the worktree** and is always `None` in backtest; with `_ft = None` the freshness gate evaluates `_price_fresh = True` (verified at exit_manager.py:273) → pure pass-through.
  - `from backend.signals.models import ExitConfig` → `backend_nautilus.signals.models`.
  - `from backend.utils.logger import get_logger` → `backend_nautilus.utils.logger`.
  - `__init__(self, registry, freshness_tracker=None)` keep the param for signature stability but type it `None` and hardcode `self._freshness_tracker = None` (mirrors trigger_evaluator.py:60-64).
  - `TYPE_CHECKING` block: repoint `Signal`, `ContextState`, `IndicatorRegistry` to `backend_nautilus.*`.

These are the ONLY edits. The body of `check_exit`, `_check_*`, `OpenPosition`, `ExitSignal`, `from_signal`, `update_extremes` stay byte-identical → guarantees logic parity.

## 2. Exit loop design in `on_bar(5min)` — THE CORE (load-bearing order)

Master truth = `replay.py::_replay_precise` lines 842-852:

```python
if sim.position_open:
    for check_price, check_ts in [
        (seg_low, ts_first), (seg_high, ts_last), (seg_close, ts_last),
    ]:
        sim.on_price_update(check_price, check_ts)
        if signal_engine._current_position is not None:
            fully_closed = await self._check_exit_at_price(signal_engine, sim, check_price, check_ts)
            if fully_closed:
                break
```

and `_check_exit_at_price` (replay.py:371-391):

```python
pos = signal_engine._current_position
if pos is None: return False
pos.update_extremes(price)
exit_sig = signal_engine.exit_manager.check_exit(position=pos, current_price=price, context=signal_engine._context, now_ms=float(timestamp))
if exit_sig is None: return False
self._exit_guard = True
sim.on_exit_signal(exit_sig, price, timestamp)
await signal_engine._process_exit(exit_sig, price, float(timestamp))   # clears _current_position on full close
self._exit_guard = False
return exit_sig.close_pct >= 100.0
```

### 2.1 Where this runs in the Strategy

In master, the exit check runs **per segment, before** evaluate(). In the Nautilus harness, `on_bar(5min)` fires once per completed 5-min segment, after all Actors processed the segment's ticks. So the exit loop goes in `on_bar(5min)` **before `_evaluate(now_ms)`**, in the same control flow as today's price guard. New `on_bar(5min)` structure:

```
on_bar(5min):
    now_ms = bar.ts_event // 1_000_000
    price = registry.get("ohlcv_close")              # existing guard (unchanged)
    if price invalid: return
    # NEW — exit loop (replaces nothing; runs before evaluate)
    self._run_exit_loop(now_ms)                       # §2.2
    self._last_eval_ms = now_ms
    self._evaluate(now_ms)                            # gate added inside (§4)
```

### 2.2 `_run_exit_loop(now_ms)` — exact replication

```python
def _run_exit_loop(self, now_ms: float) -> None:
    if not self._sim.position_open:
        return
    seg_low  = self._registry.get("ohlcv_5m_low")    # tick-exact (§3)
    seg_high = self._registry.get("ohlcv_5m_high")
    seg_close= self._registry.get("ohlcv_5m_close")
    if not _valid(seg_low) or not _valid(seg_high) or not _valid(seg_close):
        return  # defensive; cannot happen after first 5m bar
    ts_first = ts_last = now_ms   # see §2.3 on timestamp choice
    for check_price in (seg_low, seg_high, seg_close):   # ORDER IS LOAD-BEARING
        self._sim.on_price_update(check_price, now_ms)
        if self._current_position is not None:
            if self._check_exit_at_price(check_price, now_ms):
                break
```

`_check_exit_at_price` is a **sync** local method (master's is async only because `_process_exit` is async for DB persistence — we skip DB, so ours is sync):

```python
def _check_exit_at_price(self, price, ts) -> bool:
    pos = self._current_position
    if pos is None: return False
    pos.update_extremes(price)
    exit_sig = self._exit_manager.check_exit(position=pos, current_price=price,
                                             context=self._context, now_ms=float(ts))
    if exit_sig is None: return False
    self._sim.on_exit_signal(exit_sig, price, ts)
    self._process_exit_inline(exit_sig, price, ts)     # §4.2 — clears/decrements position
    return exit_sig.close_pct >= 100.0
```

**Why low-before-high matters (load-bearing):** within a single 5-min bar both the SL and a TP can be touched. Master checks `seg_low` first, so for a LONG a stop below entry is hit before a profit target above — SL wins the bar. Reversing the order would flip the realized exit on those bars and cascade (a position that "should" be stopped instead takes profit, stays alive into later bars → entirely different trade sequence). The new loop MUST iterate `(low, high, close)` in that exact order and `break` on full close. No `_exit_guard` is needed here because there is no signal-callback re-entrancy path in the Strategy (we call `_process_exit_inline` directly, not via a registered callback).

### 2.3 Timestamp parity note

Master uses `ts_first` (first tick ts of the segment) for the `seg_low` check and `ts_last` for `seg_high`/`seg_close`. The Strategy only has `bar.ts_event` (= segment close ≈ `ts_last`). The timestamp affects `now_ms` passed to `check_exit`, which uses it ONLY for `max_hold_time` and logging (no freshness in backtest). For `max_hold_time` the difference is at most one 5-min bar (300s) on the low-check leg. **Decision for parity: use `bar.ts_event` for all three legs** AND record this as an A/B tolerance: `exit_time` matches within ±300s (already the proposal's stated tolerance). If a `max_hold_time` boundary trade diverges, document it as an expected sub-bar timestamp artifact, not a logic bug. (3c real matching engine resolves this with true tick timestamps.)

## 3. `ohlcv_5m_low/high` source — PRIMARY RISK, resolved

VERIFIED published. `OHLCVActor.on_trade_tick` (ohlcv_actor.py:105-111) calls `self._ohlcv_calc.update(trade)` and writes **every** returned key to the registry. `OHLCVCalculator.update` (ohlcv.py:77-84) returns `ohlcv_5m_low`, `ohlcv_5m_high`, `ohlcv_5m_open`, `ohlcv_5m_close`, `ohlcv_5m_volume`, `ohlcv_5m_current` from `current` (the in-progress `_Bar`). `_Bar.update` (ohlcv.py:24-31) keeps `high = max`, `low = min` over every tick — **identical to master's numpy `price_arr.min()/max()`**.

**Timing at `on_bar(5min)`:** Actors are registered before the Strategy, so the Actor processes ALL ticks of segment N before the Strategy's `on_bar(5min)` for segment N fires, and BEFORE any tick of segment N+1. At that instant `current` is still segment N's bar (it only rolls over on the first tick of N+1, ohlcv.py:69-72). Therefore `ohlcv_5m_low/high` in the registry hold **segment N's completed tick-exact extremes** — exactly the source proven byte-exact for `ohlcv_close` in 3a.

**Do NOT use `bar.low/high`** from the Nautilus `Bar` object: Nautilus bar aggregation can differ by a tick from the raw aggTrade extremes, and a one-tick diff flips SL/TP and cascades. The registry path sidesteps this entirely.

### 3.1 Verification test `test_ohlcv_5m_extremes.py`

For one real day of aggTrades (e.g. an already-validated 3a day), drive `OHLCVActor` tick-by-tick. At each 5-min boundary capture `registry.ohlcv_5m_low/high`. Independently compute `numpy` `price_arr[s:e].min()/max()` per 5-min segment (same segmentation as `_replay_precise`: `(ts//300_000)*300_000`). Assert per-segment equality `abs(reg - np) < 1e-9` for low and high. If ANY segment diverges → fix the root cause (segmentation off-by-one, rollover timing), do NOT loosen tolerance. This is the make-or-break gate before trusting the exit loop.

## 4. Position lifecycle

New Strategy field: `self._current_position: Optional[OpenPosition] = None` (mirrors master `engine._current_position`).

### 4.1 Open (entry) — gate + set

In `_evaluate`, replicate engine.py:411-426 + 456-459:
- **Top-level gate** (engine.py:412): at the start of `_evaluate`, after price read, `if self._current_position is not None: return` (no new entries while in a position). This is the gate that kills the 2 extra signals/day from 3a.
- **In-loop gate** (engine.py:425-426): inside the per-strategy loop, `if self._current_position is not None: break` (a signal earlier in the loop opened a position → stop scanning more strategies this bar).
- **Set on signal** (engine.py:456-459): after appending a LONG/SHORT signal, `exit_config = self._load_exit_config(strategy); self._current_position = OpenPosition.from_signal(sig, exit_config)`. Then feed the simulator: `self._sim.on_signal(sig, sig.price, sig.timestamp)` (master does this via the `_on_signal` callback in replay.py:212-215; in the Strategy we call it inline since there is no callback bus).
- **No PositionManager**: backtest runs PM=None (engine.py:446-461 PM branch skipped). No `can_open_position`, no `set_position`, no `_persist_position` (DB crash-recovery only — out of scope).

`_load_exit_config(strategy)` must be ported from engine.py (small helper that builds `ExitConfig` from the strategy YAML). Check its body during apply; it has no async/registry coupling.

### 4.2 Close — `_process_exit_inline`

Port engine.py:700-757 minus DB/callbacks/logging-bus:

```python
def _process_exit_inline(self, exit_sig, price, now_ms) -> None:
    pos = self._current_position
    if pos is None: return
    if exit_sig.close_pct >= 100.0:
        self._current_position = None                       # full close
    else:
        pos.remaining_pct = max(0.0, pos.remaining_pct - exit_sig.close_pct)
        if exit_sig.reason == "take_profit_1":
            pos.tp1_hit = True                              # partial (TP1)
```

The simulator side (`on_exit_signal`) already handled the partial/full SimulatedTrade emission; this method only mutates `OpenPosition` state. No `_clear_persisted_position` (no DB).

### 4.3 Force-close at end (`on_stop`)

Master closes any open position at the end of replay (replay.py:264-265): `if sim.position_open and sim.current_price > 0: sim.force_close_all(sim.current_price, last_ts)`. Replicate in `on_stop`:

```python
def on_stop(self):
    if self._sim is not None and self._sim.position_open and self._sim.current_price > 0:
        self._sim.force_close_all(self._sim.current_price, self._last_eval_ms)
    ...existing log...
```

`sim.current_price` is updated by every `on_price_update` (last = last segment close), matching master's `sim.current_price` at end. `last_ts` = `self._last_eval_ms` (last 5m bar ts) ≈ master `_last_timestamp` within ±300s tolerance.

### 4.4 Daily reset interaction

`_maybe_daily_reset` already clears daily counters (yaml_signal_strategy.py:274-288). Master also calls `signal_engine.reset_daily()` per day (replay.py:944-945) which resets counters but does NOT touch `_current_position` — a position can survive a day boundary. Our position lifecycle is independent of daily reset → no change needed. Confirm `reset_daily` parity is already covered by 3a (it is — counters only).

## 5. Slim simulator integration

In `on_start`, after building the bridge: `self._sim = TradeSimulator(self._build_backtest_config())`. The Strategy needs a `BacktestConfig`; add to `YAMLSignalStrategyConfig` an optional `backtest_config: Optional[BacktestConfig] = None` (default → `BacktestConfig(strategy_file="", **defaults)` so slippage/fees match master defaults). The A/B harness passes the SAME `BacktestConfig` instance used by master's `TradeSimulator` → identical slippage_pct/fees/sizing → identical entry/exit prices.

Strategy → simulator call sequence (mirrors master):
- entry: `_sim.on_signal(signal, signal.price, signal.timestamp)` (in `_evaluate`, §4.1)
- per-bar marks + exits: `_sim.on_price_update(price, ts)` then `_sim.on_exit_signal(exit_sig, price, ts)` (in `_run_exit_loop`, §2.2)
- teardown: `_sim.force_close_all(...)` (in `on_stop`, §4.3)

Output exposed for A/B: `strategy._sim.trade_history` (list of `SimulatedTrade`) and `strategy._sim.equity_curve`.

## 6. A/B trade harness (`test_trade_parity.py`)

> **Historical note:** the `_ab_capture_old.py` / `_ab_capture_new.py` / `_ab_compare.py` scripts referenced below were later removed with the legacy backtester retirement (LB-08). This section is the original design record and is kept unaltered.

Extend the existing real-day A/B approach (the `_ab_capture_old.py` / `_ab_capture_new.py` / `_ab_compare.py` trio used for 3a signals). Add a trades comparison:

1. **OLD side**: run master `BacktestReplay.run(config, strategies_dir)` in the master venv (subprocess, like `_ab_capture_old`). Dump `result["trades"]` (already `SimulatedTrade.to_dict()`). One strategy, `mode="precise"`, a real validated day, fixed `BacktestConfig`.
2. **NEW side**: run the Nautilus harness (BacktestEngine + Actors + `YAMLSignalStrategy`) over the same day with the SAME `BacktestConfig`. Dump `strategy._sim.trade_history` via `to_dict()`.
3. **Pair**: sort both by `(entry_time, direction)`. For each pair assert:
   - `exit_reason` exact match
   - `exit_time` within ±300s (sub-bar timestamp artifact, §2.3)
   - `pnl_pct` within ±0.001% (float)
   - `exit_price` within ±0.01
   - `entry_price` exact (same slippage source)
   - `len(old) == len(new)` (gate eliminated the 3a extras)
4. **TP1 two-leg handling**: a TP1 exit emits TWO `SimulatedTrade`s (`is_partial=True` leg + remainder leg, simulator.py:558/422). Pair BOTH legs by `(entry_time, direction, is_partial)`. The remainder leg's `exit_reason` is whatever finally closed it (TP2/SL/trailing/context). Assert both legs present on both sides.
5. **Re-run signal A/B**: assert NEW signal count == OLD signal count (0 extras) — confirms the position gate. Reuse the 3a signal comparison directly.

## 7. Risks + mitigations

| Risk | Sev | Mitigation |
|---|---|---|
| Using Nautilus `bar.low/high` (one-tick diff flips SL/TP → cascade) | HIGH | Read `ohlcv_5m_low/high` from registry (tick-exact, §3); `test_ohlcv_5m_extremes.py` proves equality vs numpy before trusting the loop. |
| Exit order (low must precede high) | MED | Hard-code `(low, high, close)` tuple + `break` on full close (§2.2); covered by A/B on a real day with both-touched bars. |
| TP1 two-leg pairing miscount | MED | Pair by `(entry_time, direction, is_partial)`; assert both legs on both sides (§6.4). |
| `_load_exit_config` / `ExitConfig` build divergence | MED | Port the helper verbatim from engine.py; the YAML→ExitConfig mapping is shared logic; A/B exit_reason mismatch surfaces any drift immediately. |
| Sub-bar exit timestamp (`max_hold_time` boundary) | LOW | Use `bar.ts_event` for all legs; ±300s `exit_time` tolerance; documented as expected, resolved in 3c. |
| Bridge/context signature mismatch | LOW | Pre-verified: `RegistryBridge.get(module,key)` two-arg ✓, `ContextState.allows_direction` exists ✓. |

## 8. Open questions — RESOLVED for apply

1. **Does `backend_nautilus/backtest/` exist? reuse config?** — NO, it does not exist. Create the package; **copy** `BacktestConfig` verbatim into `backend_nautilus/backtest/config.py` (pure dataclass, zero risky imports). Do NOT import `backend.backtest.config`.
2. **`ohlcv_5m_low/high` published & valid at on_bar?** — YES. Published every tick by `OHLCVActor`; at `on_bar(5min)` they hold the completed segment's tick-exact min/max (same source as 3a `ohlcv_close`). Gated by `test_ohlcv_5m_extremes.py`.
3. **Force-close timing?** — In `on_stop`, `sim.force_close_all(sim.current_price, self._last_eval_ms)`; `current_price` = last segment close; ts within ±300s tolerance.
4. **FreshnessTracker import on exit_manager copy?** — DROP it (no worktree module; always None in backtest; freshness gate becomes pass-through). Same pattern as `trigger_evaluator.py`.
5. **`_process_exit` async?** — Make the Strategy's `_process_exit_inline` SYNC (master is async only for DB persistence, which we skip). No `_exit_guard` needed (no callback re-entrancy in the Strategy).
6. **PositionManager?** — None in backtest; skip `can_open_position`/`set_position`/persist entirely.

## 9. LOC estimate (for tasks/review forecast)

- `backtest/config.py` copy: ~60 LOC (verbatim)
- `backtest/simulator.py` copy: ~620 LOC (verbatim, 1 import edit)
- `backtest/__init__.py`: ~1 LOC
- `signals/exit_manager.py` copy: ~740 LOC (verbatim, ~6 import edits)
- `yaml_signal_strategy.py` additions: ~90-110 LOC (gate, exit loop, `_check_exit_at_price`, `_process_exit_inline`, `_load_exit_config`, sim wiring, on_stop)
- `test_trade_parity.py`: ~150 LOC
- `test_ohlcv_5m_extremes.py`: ~80 LOC

Net NEW/hand-written (excluding verbatim copies): ~430 LOC. The ~1420 LOC of verbatim copies are low-review (diff vs master is import-only). Review forecast: borderline 400-line hand-written budget — flag for delivery-strategy decision at tasks→apply boundary, but copies should be reviewed as "verbatim + import diff" not line-by-line.
