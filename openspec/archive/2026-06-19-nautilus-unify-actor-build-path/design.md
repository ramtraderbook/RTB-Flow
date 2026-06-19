# Design: nautilus-unify-actor-build-path

> Persisted also in engram: topic `sdd/nautilus-unify-actor-build-path/design`.
> Reads proposal (#1763) + exploration (#1762). Architectural HOW for the 2-PR auto-chain.

## Architecture approach

Pattern: **collapse two parallel hand-maintained actor-build implementations into a
single canonical builder, with the live path as a thin delegating wrapper.** No new
module, no shared-factory indirection (Approach C rejected — the canonical builder
`build_raw_actors_and_strategy` is already `live_mode`-aware, so unification is
additive, not a refactor).

Sequencing is a **stacked-to-main auto-chain**: PR1 installs the CI gate that proves
Site 3 == `FULL_ACTOR_ORDER`; PR2 performs the structural collapse only after PR1 is
green and merged. The gate exists *before* the live wiring is touched, so PR2 is
*proven* safe rather than asserted.

### Boundary: what moves, what stays

`build_raw_actors_and_strategy()` (engine_runner.py:793) is the single owner of:
- the 19 actor instantiations in canonical order (`actor_factories` list),
- the `OITrackerActor` warmup-seed branch,
- the `YAMLSignalStrategyConfig` construction (incl. `execution_mode`).

`run_live_nautilus.py` keeps ALL TradingNode-specific wiring (NOT moved):
- `LiveConfig` + `sim_config` (`BacktestConfig`) construction,
- `RegistryAdapter()` creation, `now_ms` computation,
- `_OIPollerThread` / `inject_oi_live()` REST polling,
- Sandbox/exec-client setup, testnet-exec gate, `node.trader.add_actor()` loop,
  `add_strategy()`, shutdown/reporting.

What is DELETED from `run_live_nautilus.py`: the ~150 lines of per-actor
instantiation (1471-1551) and the `actors_list` literal (1568-1588). They are
replaced by a ~10-line wrapper that delegates to the canonical builder.

---

## PR1 — test-only S2 gate (base: master)

Single changed file: `backend_nautilus/tests/test_actor_order_c1.py`. Zero runtime
code touched.

### The false-green trap (why a naive check fails)

Site 2's `actor_factories` uses class-name string literals (`"VWAPActor"`), so S1
greps `re.findall(r'"(\w+Actor)"', body)`. Site 3's `actors_list` holds **instance
variables** (`vwap_actor`, `ohlcv_actor`, …), not class names. Running S1's regex on
the live list body returns `[]` → any naive subsequence check is vacuously true →
**false-green**. The S2 test MUST resolve each instance var to its actor class.

### S2 algorithm (var→class resolution via source parse)

Mirror the existing `_extract_list_body` / AST-style source parse used by T1.12.

1. `source = RUN_LIVE.read_text(...)`.
2. `body = _extract_list_body(source, "actors_list")` → ordered instance-var names.
   Parse the body into an ordered list of identifiers (split on commas, strip
   whitespace/newlines, drop empties).
3. Build a var→class map from the instantiation lines in the SAME source:
   `re.findall(r'(?m)^\s*(\w+)\s*=\s*(\w+Actor)\s*\(', source)` → `[(var, Class), …]`.
   This matches `vwap_actor = VWAPActor(` even when constructor args wrap to the next
   line (class name + `(` sit on the assignment line). `YAMLSignalStrategyConfig` /
   `YAMLSignalStrategy` / `RegistryAdapter` do not end in `Actor` and are naturally
   excluded.
4. Resolve: `live_class_order = [varmap[v] for v in ordered_vars]`. Assert every var
   resolves (fail loud with the unresolved var name if not).
5. **Assert EXACT equality**, not subsequence:
   `assert live_class_order == list(FULL_ACTOR_ORDER)`.

### Why EXACT equality (stronger than S1's subsequence) — deliberate

S1 uses a subsequence check (`found_in_canon == expected`) because Site 2 *can*
prune at runtime via `actor_plan`. The live path has **no dep-plan pruning — it
always builds all 19**. A subsequence check would pass even if the live list OMITTED
an actor (the omitted name is simply filtered out of both sides), which is exactly
the failure mode the proposal targets ("actor #20 added to backtest but forgotten in
live"). Exact equality catches all three: **reorder, omission, AND spurious
addition**. This satisfies the hard requirement: the test FAILS if `FULL_ACTOR_ORDER`
gains an actor the live list omits.

Failure message: symmetric with S1 — print `live_class_order` vs
`list(FULL_ACTOR_ORDER)` and the first divergence.

---

## PR2 — structural unification (base: PR1 branch)

Changed files: `backend_nautilus/backtest/engine_runner.py`,
`scripts/run_live_nautilus.py`, and `test_actor_order_c1.py` (S2 + T1.12 adaptation,
see below).

### Decision 1 — thin wrapper, NOT inline at call site

Keep `_build_actors_and_strategy()` as a thin delegating wrapper rather than inlining
`build_raw_actors_and_strategy(...)` at line 1038. Rationale: preserves the single
call site's signature (`now_ms`, `sim_config`, `execution_mode`, `live_mode` kwargs)
and keeps the live module's local docstring/intent. The per-actor `_info()` verbose
logging is dropped (cosmetic only — the canonical builder logs one
`"Built N raw actors"` line); this is an accepted, non-behavioral loss.

Wrapper body:
```python
def _build_actors_and_strategy(registry, data_dir, instrument_id, now_ms,
                               strategies_dir, sim_config, verbose=False,
                               execution_mode="nautilus_trade_fill", live_mode=True):
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
    return build_raw_actors_and_strategy(
        registry=registry,
        data_dir=data_dir,
        instrument_id=instrument_id,
        replay_start_ms=now_ms,          # now_ms → replay_start_ms (same semantics)
        strategies_dir=strategies_dir,
        backtest_config=sim_config,
        live_mode=live_mode,             # True
        verbose=verbose,
        actor_plan=None,                 # live always builds all 19, no pruning
        execution_mode=execution_mode,   # NEW explicit param (see Decision 3)
    )
```
`now_ms → replay_start_ms` is a pure rename — both feed
`VWAPActor/VolumeProfileActor/VwapMultiperiodActor/PriceLevelsActor/FootprintActor`
`replay_start_ms=` identically. No behavior change.

### Decision 2 — OITrackerActor warmup-seed branch (the ONE intentional difference)

engine_runner.py:860, change the unconditional constructor arg to branch on the
existing `live_mode` flag:
```python
("OITrackerActor", OITrackerActor(
    registry=registry, data_dir=data_dir,
    # live: seed ALL OI history for warmup (date_from_ms=0); live updates then
    #       arrive via _OIPollerThread.inject_oi_live() every 60s.
    # backtest: seed from the replay start reference.
    date_from_ms=(0 if live_mode else replay_start_ms),
)),
```
This is the ONLY behavioral branch on `live_mode` beyond exec-mode/logging. It is a
constructor argument, NOT actor order → does not touch `engine_order_hash`,
`actor_plan_hash`, `full_actor_plan()`, or cache keys. Backtest (`live_mode=False`)
yields `date_from_ms=replay_start_ms` — **byte-identical to today**.

### Decision 3 — execution_mode threading (the open-risk resolution)

**Critical finding from source.** The live `sim_config` is a `BacktestConfig` built at
run_live_nautilus.py:966 WITHOUT setting `execution_mode`, so it carries the dataclass
default (`config.py:30 → "nautilus_trade_fill"`). The AUTHORITATIVE live value comes
from `live_config.execution_mode` (CLI `--execution-mode`, default
`nautilus_trade_fill`) — and that override is **never copied into `sim_config`**.
Therefore, if the wrapper relied on the builder's current
`getattr(backtest_config, "execution_mode", "compat_fixed_slippage")`, a live CLI
override (e.g. `--execution-mode compat_fixed_slippage`) would be SILENTLY IGNORED.
This is exactly the spot a silent live exec regression could hide.

Resolution — add an explicit optional param to `build_raw_actors_and_strategy` and
resolve with override precedence:
```python
def build_raw_actors_and_strategy(..., execution_mode: str | None = None, ...):
    ...
    exec_mode = (
        execution_mode if execution_mode is not None
        else getattr(backtest_config, "execution_mode", "compat_fixed_slippage")
    )
    strat_config = YAMLSignalStrategyConfig(..., execution_mode=exec_mode)
```
- **Backtest** (`run_backtest_nautilus.py:1356`) passes NOTHING → `None` →
  `getattr(config)` → `config.execution_mode` — **byte-identical to today**.
- **Live** wrapper passes `execution_mode=live_config.execution_mode` explicitly →
  the CLI value is honored and CANNOT fall back to `compat_fixed_slippage`.

This makes the explicit kwarg the single source of truth for the live exec path and
removes the silent-regression trap entirely.

### Decision 4 — strategy config path for live preserved

`YAMLSignalStrategyConfig` already receives `live_mode`, `backtest_config`,
`strategy_name=getattr(backtest_config, "strategy_name", None)`. Live passes
`backtest_config=sim_config`; `sim_config.strategy_name = args.strategy`. So the live
strategy resolves identically through the unified builder (`backtest_mode="precise"`
controls active RegistryBridge modules — unchanged). No live strategy-path change.

### Decision 5 — S2 + T1.12 adaptation in PR2 (chain honesty)

PR2 DELETES the live `actors_list` literal, so the PR1 S2 test and the existing T1.12
(both parse `actors_list` from run_live source) would break. They must be transformed
IN PR2 from "parse the live list" to "assert the live path delegates to the gated
canonical builder":
- New S2 assertion: `_build_actors_and_strategy` body contains a call to
  `build_raw_actors_and_strategy(` with `live_mode=True` and `actor_plan=None`.
- T1.12 (footprint<level_rej in live): now redundant — that order is guaranteed by
  T1.11 + S1 on the single `actor_factories` list. Repoint to the delegation
  assertion or remove with a comment pointing to S1/T1.11.

After PR2 the live path SHARES the `actor_factories` list that S1 gates exactly, so
the omission risk is eliminated by construction (one list, one gate). At every commit
in the chain there is a live-path CI gate.

---

## Data flow (unchanged at runtime)

```
FULL_ACTOR_ORDER (actor_planner.py)  ← single source of truth (UNTOUCHED)
        │  gated by S1 (==) and PR1 S2 (== live)
        ▼
build_raw_actors_and_strategy.actor_factories  (19 actors, canonical order)
        ├── backtest: live_mode=False, exec=getattr(config), OI date_from=replay_start_ms
        └── live (PR2): live_mode=True, exec=live_config.execution_mode, OI date_from=0
        ▼
BacktestEngine (backtest)  /  TradingNode (live)   ← Nautilus internals UNTOUCHED
```

---

## Why byte-identical / zero cache invalidation (fidelity proof)

1. `FULL_ACTOR_ORDER` and the `actor_factories` ordering are UNCHANGED →
   `engine_order_hash` and `actor_plan_hash` byte-stable → **zero cache invalidation**
   (existing `*.pkl.gz` cache files stay HITs).
2. Backtest call path: `live_mode=False` (unchanged), `execution_mode` resolves via
   the same `getattr` it uses today (explicit param defaults to `None`), OI
   `date_from_ms=replay_start_ms` (unchanged) → **backtest output bit-exact**.
3. Live path: builds the same 19 actors in the same order, preserves OI
   `date_from_ms=0`, preserves `execution_mode=nautilus_trade_fill`.
4. NautilusTrader engine internals (BacktestEngine/TradingNode lifecycle,
   registration, dispatch) untouched.
5. `_now_ms()` sim-time discipline unaffected — no time source changes.

---

## ADR-style decisions

| # | Decision | Rationale | Rejected alternative |
|---|----------|-----------|----------------------|
| ADR-1 | Thin wrapper, keep `_build_actors_and_strategy` signature | Preserves single call site + docstring intent; minimal blast radius | Inline at call site (1038) — loses signature, churns the call path |
| ADR-2 | S2 asserts EXACT equality (not subsequence like S1) | Live has no dep-plan pruning; must catch omission, not just reorder | Subsequence — vacuously passes on omission (false-green) |
| ADR-3 | S2 resolves var→class via source-parse regex | Live list holds instance vars, not class literals | Reuse S1's `"(\w+Actor)"` regex — returns `[]` → false-green |
| ADR-4 | Add explicit `execution_mode: str\|None=None` param, override precedence | Live CLI override never reaches `sim_config`; getattr-only would silently drop it | Rely on `getattr(backtest_config, "execution_mode", …)` — silent live regression |
| ADR-5 | `date_from_ms = 0 if live_mode else replay_start_ms` | Preserve the one intentional, documented live↔backtest difference | Unconditional `replay_start_ms` — breaks live OI warmup |
| ADR-6 | No shared factory module (reject Approach C) | Builder already `live_mode`-aware; unification is additive | New `engine_runner_shared.py` — unwarranted indirection |
| ADR-7 | Transform S2/T1.12 in PR2 (parse → delegation assertion) | Live `actors_list` literal is deleted; keep a live-path gate at every commit | Leave them parsing a deleted list — chain goes red |

---

## Gate → PR mapping (Nautilus venv `.venv-nautilus`)

| Gate | PR1 | PR2 | What it proves |
|------|-----|-----|----------------|
| `test_actor_order_c1.py` (all + S1 + new S2) | ✅ S2 added (parse+equal) | ✅ S2/T1.12 → delegation form | Live actors == `FULL_ACTOR_ORDER`; footprint<level_rej |
| `test_backtest_determinism.py` | ✅ (unchanged, regression guard) | ✅ bit-exact backtest preserved | No wall-clock leak, deterministic output |
| `test_actor_planner_parity.py` | ✅ | ✅ `actor_plan_hash` stable, dep-plan==full | Cache-key + planner parity |
| `test_signal_parity.py` | ✅ | ✅ signal parity | Signals unchanged end-to-end |
| `test_parity_real_day.py` | ✅ | ✅ real-day parity | Full real-day backtest parity |

PR1 is gated primarily by the NEW S2 itself (plus regression-green of the rest).
PR2 is gated by all five, with `test_backtest_determinism` + `test_parity_real_day`
proving the structural collapse changed nothing on the backtest path.

---

## Risks / assumptions

1. **execution_mode plumbing (RESOLVED in design, verify in apply):** confirmed
   `LiveConfig.execution_mode` is the authoritative CLI-fed value and `sim_config`
   does NOT receive the CLI override. ADR-4 (explicit override param) closes the
   silent-regression hole. Apply must assert the wrapper passes
   `execution_mode=live_config.execution_mode` and add/keep a test that the live exec
   default stays `nautilus_trade_fill`.
2. **S2/T1.12 chain breakage (RESOLVED via ADR-7):** PR2 must transform both tests in
   the same commit that deletes the live list, or the chain goes red.
3. **Multi-line instantiation parse:** the var→class regex assumes `Class(` sits on
   the assignment line. True for all 19 today; if a future actor splits
   `var =\n    Class(` the regex misses it — acceptable (test fails loud, not silent).
4. **Verbose per-actor logging dropped:** cosmetic only, non-behavioral. Accepted.
