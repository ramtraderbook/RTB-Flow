# Design — Fase 3a: Signal parity (YAMLSignalStrategy)

Status: design
Change: `port-signal-engine-3a-signals`
Depends on: proposal (engram #1072), explore (engram #1071)
Worktree (write): `C:\Users\ramir\Desktop\RTB-Flow-nautilus`
Master (read-only): `C:\Users\ramir\Desktop\RTB-Flow-v1.0`

## 0. Executive summary

- Port the **signal interpreter** (not trades) of the Motor de Señales to a single Nautilus `Strategy` that reads the same `RegistryAdapter` the 19 Fase-2 Actors write to.
- Order of attack is **bridge-first**: write `RegistryBridge` (two-arg `get` + `get_module`) before copying any sub-component, because every sub-component depends on it.
- Copy verbatim: `models.py`, `context_state.py`, `strategy_loader.py`. Copy + sync (async→sync): `market_mode.py`, `context_evaluator.py`. Copy + adapt (bridge + `freshness=None`): `trigger_evaluator.py`.
- `YAMLSignalStrategy` is thin (~200 LOC): wires sub-components, throttles evaluation at 5 s sim-time, drives context recalc on the 4H bar, accumulates `Signal` objects into `self.signals` — **no order submission** (that is 3b/3c).
- The make-or-break invariant: `get_module("depth")` MUST return `None` in `precise`, so depth-using strategies raise `BacktestInvalidStrategyError` exactly like master. Returning a stub silently breaks error parity.
- Parity is verified by replaying the SAME aggTrades day through both the master `BacktestReplay` (signal callback capture) and the Nautilus `BacktestEngine` (19 Actors + Strategy), then matching `(strategy, direction, timestamp ±5 s)` for `05152026_diagnostic_vwap_tap_fidelity`.

## 1. File layout (`backend_nautilus/`)

Adjusted from the prompt skeleton. The package is `signals/`, with the Strategy living **inside** `signals/` (it is a signals concern and imports the sub-components by relative path). The bridge lives in `registry/` (it bridges the existing `registry/adapter.py`), matching the explore decision and keeping the registry layer cohesive.

```
backend_nautilus/
  registry/
    adapter.py                 (EXISTS — unchanged)
    bridge.py                  (NEW ~35 LOC)   ← RegistryBridge
  signals/
    __init__.py                (NEW)
    models.py                  (COPY verbatim)
    context_state.py           (COPY verbatim)
    strategy_loader.py         (COPY verbatim)
    market_mode.py             (COPY + async→sync)
    context_evaluator.py       (COPY + async→sync)
    trigger_evaluator.py       (COPY + adapt: bridge + freshness=None hard)
    yaml_signal_strategy.py    (NEW Nautilus Strategy ~200 LOC)
  tests/
    test_signal_parity.py      (NEW)
```

Decision note: the prompt put `bridge.py` under `signals/`. I keep it under `registry/` per the explore artifact (`registry/bridge.py`) and proposal (`registry/bridge.py`), because it is a property of the registry abstraction, is reusable by 3b's `exit_manager`, and avoids a circular feel (`signals` importing a registry concept that lives in `signals`). `signals/` imports it as `from backend_nautilus.registry.bridge import RegistryBridge`.

### Copy-verbatim import rewrite

Copied files import from `backend.signals.*` in master. In the worktree they must import from `backend_nautilus.signals.*`. This is the ONLY edit to "verbatim" files. `freshness.py` is NOT copied; `trigger_evaluator.py` drops the `from backend.signals.freshness import ...` line and hard-codes `freshness=None` behaviour (see §4).

## 2. RegistryBridge design (make-or-break)

Master's engine sub-components speak a two-arg registry API:
- `registry.get(module, indicator_name)` — `module ∈ {"general","orderflow","depth"}`.
- `registry.get_module(name)` — used ONLY as an existence gate (`is None` check) in `trigger_evaluator._evaluate_condition` (master lines 251–265).

The Nautilus `RegistryAdapter` is a **flat** store: `get(key)` / `set(key, value)`, no module namespace. All 19 Actors `set(flat_key, value)`. So the bridge translates two-arg → flat and synthesizes module existence.

```python
# backend_nautilus/registry/bridge.py
from __future__ import annotations
from backend_nautilus.registry.adapter import RegistryAdapter

class _ModuleStub:
    """Truthy sentinel. Master's get_module returns the BaseIndicatorModule object;
    the engine only ever does `is None` / truthiness on it, never calls methods on it
    in the signal path. A bare object() would work; a named class aids debugging."""
    __slots__ = ()

_MODULE_STUB = _ModuleStub()

class RegistryBridge:
    """Two-arg facade over the flat RegistryAdapter, replicating IndicatorRegistry's
    get(module, key) + get_module(name) contract for ported signal sub-components."""

    def __init__(self, adapter: RegistryAdapter, active_modules: frozenset[str]) -> None:
        self._adapter = adapter
        self._active = active_modules

    def get(self, module: str, key: str):
        # module is redundant in the flat store — keys are globally unique
        # (e.g. "delta_5m", "vwap_session", "cvd_4h"). Ignore module, return flat.
        return self._adapter.get(key)

    def get_module(self, name: str):
        # Existence gate. Return a truthy stub for active modules, None otherwise.
        # None for "depth" in precise → trigger_evaluator raises
        # BacktestInvalidStrategyError → error parity with master.
        return _MODULE_STUB if name in self._active else None
```

### Exact contract

| Call | Master behaviour | Bridge behaviour |
|---|---|---|
| `get("general","vwap_session")` | `modules["general"].get("vwap_session")` | `adapter.get("vwap_session")` |
| `get("orderflow","cvd_4h")` | `modules["orderflow"].get("cvd_4h")` | `adapter.get("cvd_4h")` |
| `get_module("general")` | module object (truthy) | `_MODULE_STUB` (truthy) |
| `get_module("depth")` in precise | `None` (module not registered) | `None` |
| `get_module("depth")` in full | module object | `_MODULE_STUB` |

### active_modules per mode

```python
ACTIVE_MODULES = {
    "precise": frozenset({"general", "orderflow"}),
    "full":    frozenset({"general", "orderflow", "depth"}),
    # "fast" not a target for Fase 3a (klines, synthetic OF) — not built.
}
```

Fase 3a builds only `precise`. The bridge is constructed `RegistryBridge(adapter, ACTIVE_MODULES["precise"])`.

### Why this is make-or-break (error parity)

`05152026_diagnostic_vwap_tap_fidelity` uses only `module: general`. But `momentum_long.yaml` has 4 `module: depth` conditions. In master `precise`, `get_module("depth") is None` → `_evaluate_condition` raises `BacktestInvalidStrategyError`. If the bridge returned a truthy stub for `depth`, those conditions would silently evaluate to `False` (depth keys never written by Actors in precise → `get` returns `None` → condition `False`) instead of aborting. The strategy would emit HOLD forever instead of erroring → **silent divergence**. Therefore: `get_module` MUST return `None` for inactive modules. A negative test asserts a depth-only strategy raises in precise.

## 3. YAMLSignalStrategy design

`class YAMLSignalStrategy(Strategy)` — Nautilus `Strategy` (subclass of `Actor`), synchronous lifecycle. Registered in the same `BacktestEngine` as the 19 Actors, **after** them, so the registry is populated before the Strategy reads it (single-thread deterministic ordering — same recipe as `LevelRejectionActor` cross-read).

### Construction / config

The Strategy takes the shared `RegistryAdapter`, the strategies dir, and mode. Per Nautilus convention, the adapter is passed via the strategy config object (or injected pre-`on_start`). It does NOT create its own adapter.

```python
def __init__(self, config):  # NautilusStrategyConfig holds: registry, strategies_dir, mode
    super().__init__(config)
    self._adapter = config.registry
    self._strategies_dir = config.strategies_dir
    self._mode = config.mode               # "precise"
    self.signals: list[Signal] = []        # parity harness reads this
    self._last_eval_ts_s = -EVAL_THROTTLE_S
    self._last_price = 0.0
    self._last_day = None                  # UTC date for daily reset
    # sub-components built in on_start (need bridge)
```

### on_start

```python
def on_start(self):
    self.strategies = load_strategies(self._strategies_dir)   # strategy_loader, verbatim
    bridge = RegistryBridge(self._adapter, ACTIVE_MODULES[self._mode])
    self._market_mode = MarketModeClassifier(bridge)
    self._market_mode._backtest_mode = True
    self._context_eval = ContextEvaluator(bridge, self._market_mode)
    self._context_eval._backtest_mode = True
    self._trigger = TriggerEvaluator(bridge, freshness_tracker=None)
    self._trigger._backtest_mode = True
    self._trigger._backtest_mode_str = self._mode
    self._context = ContextState()
    # subscribe to 4H bar for context recalc cadence
    self.subscribe_bars(self._bar_type_4h)
```

`_backtest_mode = True` on every sub-component matches master discipline: it routes logs to DEBUG, and on the `TriggerEvaluator` it is what makes `get_module(...) is None` **raise** instead of returning `False` (master lines 251–265: `if self._backtest_mode: raise`). This flag is REQUIRED for error parity.

### on_trade_tick

```python
def on_trade_tick(self, tick: TradeTick):
    now_ms = tick.ts_event // 1_000_000        # ALWAYS sim-time (wall-clock fix)
    now_s  = tick.ts_event / 1e9
    self._last_price = float(tick.price)        # but see price source below
    self._maybe_daily_reset(now_ms)
    if now_s - self._last_eval_ts_s < EVAL_THROTTLE_S:   # EVAL_THROTTLE_S = 5.0
        return
    self._last_eval_ts_s = now_s
    self._evaluate(now_ms)
```

Price source nuance: master's `_get_current_price()` reads `general/ohlcv_close` then falls back to `ohlcv_4h_close` from the registry — NOT the raw tick price. To preserve parity, `_evaluate` reads price the SAME way (`adapter.get("ohlcv_close")` with `ohlcv_4h_close` fallback), not `tick.price`. `tick.price` is only used to drive the throttle/last-seen; the evaluated price is whatever the General Actor published. (If `ohlcv_close` is `None` → early return, exactly like master line 328.)

### _evaluate(now_ms) — flow mapping from `engine.py:evaluate()`

Master's `evaluate()` is a 3-layer + exit pipeline. Fase 3a drops the EXIT layer (no positions) and freshness (backtest). Mapping:

| Master step (engine.py) | Fase 3a action |
|---|---|
| `now_ms = timestamp_ms or time.time()*1000` (322) | `now_ms` always from tick (no fallback) |
| `price = self._get_current_price()`; early return if `<=0` (327–329) | read `ohlcv_close`→`ohlcv_4h_close`; early return |
| Layer 0 freshness (336) | SKIPPED (`freshness=None`, backtest) |
| `_ctx_was_valid = context.is_valid && !is_stale` (362) | same |
| Layer 1: `if not valid: await _update_context(now_ms)` (365–366) | `if not valid: self._update_context(now_ms)` (sync) |
| EXIT layer (378–414) | SKIPPED (Fase 3b) |
| Layer 2: per strategy: enabled / cooldown / daily-limit (424–432) | same checks (cooldown via `self._last_signal_time`, daily via `self._daily_count`) |
| `trigger_evaluator.evaluate_strategy(strategy, context, now_ms)` (436) | identical call (sync, bridge-backed) |
| `if evaluation.signal != "HOLD": signal = _create_signal(...)` (443–444) | port `_create_signal` (small helper); append to `self.signals` |
| risk manager `can_open_position` (446) | SKIPPED (no PositionManager — explore §POSITION MANAGER) |
| `self.last_signal_time[name]=now_ms; daily_count++` (453–454) | same |
| `OpenPosition.from_signal` + `_persist_position` (456–463) | SKIPPED (Fase 3b) |
| `signal_logger.log_signal` (465) | SKIPPED (Fase 3a) |
| signal callbacks (467–471) | replaced by `self.signals.append(signal)` |

`_create_signal` (master 792–823) is ported as a private method on the Strategy verbatim except it does not touch `self.current_market_mode` for sizing — it reads `evaluation.market_mode`. `_update_context` (master 526–534) is ported sync: `next_close = ContextEvaluator.next_4h_close_ms(now_ms); self._context = self._context_eval.evaluate(now_ms, next_close)`.

### on_bar (4H)

```python
def on_bar(self, bar: Bar):
    if self._tf_from_bar(bar) != "4h":
        return
    now_ms = bar.ts_event // 1_000_000
    # Defensive recalc (replica engine.py:365): force context refresh at 4H close
    self._update_context(now_ms)
```

Ordering: the 4H bar close fires before the next trade tick of the new period (Nautilus delivers the bar-close event in timestamp order with ticks). Refreshing context here guarantees `_evaluate` on the next tick sees the new-period `ContextState` — replicating master's `on_period_close()` discipline. The defensive `if not valid` recalc inside `_evaluate` is the safety net if the bar event is somehow missed.

### Daily reset (UTC midnight)

```python
def _maybe_daily_reset(self, now_ms):
    day = int(now_ms // 86_400_000)        # UTC day index
    if self._last_day is None:
        self._last_day = day
        return
    if day > self._last_day:
        self._last_day = day
        self._daily_count.clear()          # replica engine.reset_daily() (1014–1020)
```

Cooldown and daily-limit dicts are Strategy-local (`self._last_signal_time`, `self._daily_count`), replicating `engine.last_signal_time` / `engine.daily_trade_count`.

## 4. async → sync conversion

Both methods are pure CPU (registry reads + comparisons + boundary caching) — confirmed zero I/O by reading source. Exact edits:

`market_mode.py`:
- Line 28: `async def classify(self, now_ms=None) -> MarketMode:` → `def classify(...)`. Body unchanged (no `await` inside). All reads are `self.registry.get(...)` (sync via bridge). `datetime.now()` fallback at line 77 is dead code in backtest (now_ms always passed) but kept for signature parity.

`context_evaluator.py`:
- Line 56: `async def evaluate(...)` → `def evaluate(...)`.
- Line 77: `self._cached_state = await self._calculate_context(...)` → drop `await`.
- Line 104: `async def _calculate_context(...)` → `def _calculate_context(...)`.
- Line 116: `market_mode_enum = await self.market_mode.classify(now_ms=now_ms)` → drop `await`.

No other `await` exists in either file. `trigger_evaluator.py` is already synchronous (master `evaluate_strategy` is `def`, not `async`) — only the freshness import/branch is removed and the bridge supplies `get`/`get_module`.

## 5. Signal parity harness (`tests/test_signal_parity.py`)

Two independent runs over the SAME real aggTrades day (a day already covered by Fase-2 parity data), comparing emitted signals.

**Old path (ground truth):**
- Build master `SignalEngine` in backtest mode with `freshness=None`, register a capture callback via `engine.register_signal_callback` (exists; used by `replay.py:222` and `indicator_cache.py:583`).
- Drive it through `BacktestReplay._replay_precise` (or a thin direct loop) over the day's aggTrades, collecting every `Signal` where `type ∈ {LONG, SHORT}` into `old_signals = [(strategy_name, type.value, timestamp_ms)]`.
- Only `05152026_diagnostic_vwap_tap_fidelity` loaded.

**New path (under test):**
- Build a `BacktestEngine`, register the 19 Fase-2 Actors FIRST (so they populate the shared `RegistryAdapter`), then register `YAMLSignalStrategy` LAST.
- Feed the same aggTrades day (and the bar subscriptions the Actors/Strategy need). After the run, read `strategy.signals` → `new_signals = [(strategy_name, type.value, timestamp_ms)]`.

**Same indicator values:** both paths MUST compute identical indicator values. The new path's signals are driven by the 19 Actors feeding the `RegistryAdapter` the Strategy reads — these Actors already passed Fase-2 parity (#1070). So any signal divergence is attributable to the interpreter, not the indicators.

**Match rule:**
```
For each old signal (s, dir, t_old):
    exists new signal (s, dir, t_new) with |t_new - t_old| <= 5000 ms
and vice-versa (no extra signals on either side).
```

**Tolerance ±5 s — rationale:** both engines evaluate on a 5 s sim-time throttle. A tap that goes true mid-window is observed at the next 5 s boundary; tiny differences in which tick crosses the boundary (e.g. the first tick of a 5 s bucket differs by a few ms between the two replay loops) can shift the emitted timestamp by up to one eval cadence. ±5 s = exactly one eval cycle, the documented tolerance in the explore A/B design (±1 eval cycle = 5000 ms). Direction and strategy must match exactly; only timestamp is fuzzy.

## 6. Fidelity

- **Sim-time only:** `now_ms = tick.ts_event // 1_000_000` and `now_s = tick.ts_event / 1e9` everywhere; `on_bar` uses `bar.ts_event`. No `time.time()` / `datetime.now()` in any decision path. A unit test asserts that wall-clock advancing between calls does not change output (mock or simply assert determinism across two identical runs).
- **4H ordering:** context recalc driven by the 4H bar-close event (delivered in ts order before next-period ticks) + defensive `if not valid` recalc inside `_evaluate`. Both `market_mode.classify(now_ms)` and `context_evaluator.evaluate(now_ms, next_close)` receive sim-time, so `mode_since` and boundary caching are deterministic.
- **Daily reset:** UTC-midnight crossing via `_maybe_daily_reset`, replicating `engine.reset_daily`.
- **Freshness:** `None` in backtest. `TriggerEvaluator._freshness_tracker = None` → per-condition staleness skipped (master 269); Layer-0/Layer-1 critical-stale skipped. `freshness.py` is not ported at all.
- **Determinism:** two identical runs must produce bit-identical `signals` lists. This is the project's inviolable backtest rule.

## 7. Risks + mitigations

1. **`get_module` gate (CRITICAL).** If the bridge returns a stub for an inactive module, depth strategies stop aborting → silent error-parity break. *Mitigation:* `get_module` returns `None` for modules not in `active_modules`; a negative test loads a depth-only strategy in precise and asserts `BacktestInvalidStrategyError`.
2. **Wall-clock leak.** Any `time.time()`/`datetime.now()` reaching a decision breaks determinism. *Mitigation:* `now_ms` always from tick; `_backtest_mode=True` keeps the `datetime.now()` fallback in `classify` unreachable; determinism test (two identical runs → identical signals).
3. **4H boundary ordering.** If the 4H bar event arrives after the first tick of the new period, context is stale for that tick. *Mitigation:* defensive `if not valid` recalc inside `_evaluate` (master 365) as the safety net; Nautilus delivers bar-close in ts order. Test spans ≥2 4H boundaries.
4. **Price source mismatch.** Using `tick.price` instead of registry `ohlcv_close` would shift evaluated prices vs master. *Mitigation:* `_evaluate` reads `ohlcv_close`→`ohlcv_4h_close` exactly like `_get_current_price` (master 774–780); `tick.price` only feeds throttle/last-seen.

## 8. Open questions — resolved for apply

1. **`get_module` exact return type.** Master returns the `BaseIndicatorModule` object or `None`; the engine only does `is None`/truthiness on it in the signal path (never calls methods). → Bridge returns a truthy `_MODULE_STUB` sentinel for active modules, `None` otherwise. No method surface needed.
2. **Actors in same engine vs pre-populated registry.** → Register the 19 Actors AND `YAMLSignalStrategy` in the SAME `BacktestEngine`, Actors FIRST so the shared `RegistryAdapter` is populated before the Strategy reads it (deterministic single-thread ordering, same recipe as `LevelRejectionActor` cross-read). NOT a pre-populated/snapshot registry.
3. **Signal model: reuse `models.py` verbatim?** → Yes. `models.py` is pure dataclasses with zero external deps; copy verbatim (import-path rewrite only). `Signal`, `SignalType`, `EvaluationResult`, `Strategy`, `BacktestInvalidStrategyError` all reused as-is.

## 9. Next

`sdd-tasks` — break this into ordered, testable steps (bridge → verbatim copies → sync conversions → trigger adapt → Strategy → parity test + negative depth test).
