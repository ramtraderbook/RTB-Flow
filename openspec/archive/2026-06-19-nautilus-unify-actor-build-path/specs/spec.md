# Spec: nautilus-unify-actor-build-path

> Persisted also in engram: topic `sdd/nautilus-unify-actor-build-path/spec`.
> Reads proposal: `sdd/nautilus-unify-actor-build-path/proposal` (obs #1763) and
> `openspec/changes/nautilus-unify-actor-build-path/proposal.md`.
> Reads exploration: `sdd/nautilus-unify-actor-build-path/explore` (obs #1762) and
> `openspec/changes/nautilus-unify-actor-build-path/explore.md`.

---

## Delta — What MUST Be True After This Change

### Scope

Two sliced PRs, stacked-to-main. PR2 MUST NOT be merged before PR1 is green and merged.

### Invariants (carry into every requirement)

- **INV-1 FULL_ACTOR_ORDER untouched**: The list `FULL_ACTOR_ORDER` in
  `backend_nautilus/backtest/actor_planner.py` is not modified by either PR.
  As a consequence, `engine_order_hash` and `actor_plan_hash` are byte-stable
  — no cache rebuild is triggered.
- **INV-2 Determinism**: Backtest output remains bit-exact. Same config + same
  data → same trade log, same metrics. `test_backtest_determinism.py` stays green.
- **INV-3 Engine internals untouched**: NautilusTrader `BacktestEngine` and
  `TradingNode` internals are not modified.
- **INV-4 OITrackerActor distinction preserved**: `date_from_ms=0` in live path
  (seed all available OI history); `date_from_ms=replay_start_ms` in backtest path.
  This is an intentional, documented behavioral difference — not a bug.
- **INV-5 Existing gates green**: All tests listed in the gating suite (see
  section "Required test gate") must pass on the Nautilus venv after each PR.

---

## PR1 — Test-Only Gate (zero live-code blast radius)

### R1.1 New test added

A test named `test_actors_list_subsequence_matches_full_actor_order` MUST exist in
`backend_nautilus/tests/test_actor_order_c1.py` after PR1 merges.

### R1.2 Test reads Site 3 actors_list from source

The test MUST extract the `actors_list` assignment body from
`scripts/run_live_nautilus.py` using the existing `_extract_list_body` helper
(same mechanism as T1.12). It MUST NOT hardcode the actor list inside the test —
the test reads the live file at runtime.

### R1.3 Test resolves instance variable names to actor class names

The `actors_list` in the live builder holds instance variables (`vwap_actor`,
`ohlcv_actor`, …), not class-name strings. The test MUST resolve each variable
name to its corresponding actor class by parsing the instantiation lines in the same
source file (pattern: `<var_name> = <ClassName>(…)`) and building a var→class map.
This is required to prevent a false-green where a variable-name comparison against
`FULL_ACTOR_ORDER` (which stores class names) vacuously passes.

### R1.4 Resolved class-name sequence is a subsequence of FULL_ACTOR_ORDER

The ordered list of resolved class names extracted from `actors_list` MUST be a
subsequence of `FULL_ACTOR_ORDER` (imported from `actor_planner`). "Subsequence"
means: every resolved class appears in `FULL_ACTOR_ORDER`, and their relative order
matches. Extra actors in `FULL_ACTOR_ORDER` not yet in the live list are allowed
(forward compatibility); actors in the live list NOT in `FULL_ACTOR_ORDER` are a
failure.

### R1.5 Failure message is symmetric with S1

On assertion failure the test MUST emit a message in the same form as S1:
listing the diverging resolved sequence and the expected canonical subset, so the
developer can immediately see which actor is out of place or missing.

### R1.6 Changed files restricted to test file only

PR1 MUST touch exactly one file: `backend_nautilus/tests/test_actor_order_c1.py`.
No live code, no scripts, no configuration, no other test file is modified.

### R1.7 New test passes against current live actors_list

The new S2 test MUST pass (green) against the current `scripts/run_live_nautilus.py`
as it exists at PR1 merge time. This confirms the current Site 3 order is correct
before PR2 touches it.

---

## PR2 — Structural Unification (live code, depends on PR1 green)

### R2.1 build_raw_actors_and_strategy handles live_mode OITrackerActor warmup seed

`build_raw_actors_and_strategy()` in `backend_nautilus/backtest/engine_runner.py`
MUST select `OITrackerActor`'s `date_from_ms` argument based on the existing
`live_mode` parameter:

```
date_from_ms = 0 if live_mode else replay_start_ms
```

A code comment at that line MUST document why: live seeds all OI history for warmup
(REST poller sends incremental updates); backtest seeds from the replay start date.

### R2.2 execution_mode threaded correctly into unified builder

When the live wrapper calls `build_raw_actors_and_strategy()`, the `execution_mode`
value MUST be the CLI-supplied value (default `"nautilus_trade_fill"`), not
overridden by any backtest-config default. The unified builder derives
`execution_mode` from the config object passed to it; the live wrapper MUST ensure
the config object it passes exposes the correct live `execution_mode` value.
The backtest path continues to derive `execution_mode` from `backtest_config`
(default `"compat_fixed_slippage"`) — no backtest regression allowed.

### R2.3 Live builder delegates to build_raw_actors_and_strategy

`_build_actors_and_strategy()` in `scripts/run_live_nautilus.py` MUST be converted
into a thin wrapper that:
1. Imports `build_raw_actors_and_strategy` from `engine_runner`.
2. Calls it with `live_mode=True` and `actor_plan=None` (live always builds all 19
   actors; no dep-plan pruning applied).
3. Maps `now_ms` → `replay_start_ms` argument (same semantic, different parameter
   name in the canonical builder).
4. Returns `(actors_list, strategy_instance)` with the same tuple shape as before.

The signature of `_build_actors_and_strategy()` in `run_live_nautilus.py` MUST
remain unchanged (single call site at the caller must not be modified).

### R2.4 Actor count and order byte-identical to pre-PR2

The live path MUST produce 19 actor instances in the same order as before PR2:

VWAPActor, OHLCVActor, BarStatsActor, GeneralAccumulatorsActor, OITrackerActor,
VolumeProfileActor, VwapMultiperiodActor, PriceLevelsActor, CVDActor, DeltaActor,
AggressiveOrderTrackerActor, AbsorptionActor, ImbalanceActor, TrappedActor,
SweepActor, FootprintActor, LevelRejectionActor, OISignalsActor,
TechnicalIndicatorsActor.

The S2 test added in PR1 MUST remain green against the PR2 code path.

### R2.5 Backtest path behavior unchanged (bit-exact)

`build_raw_actors_and_strategy()` called without `live_mode=True` (i.e., backtest
and cache calls) MUST produce bit-exact identical output to pre-PR2. The
`OITrackerActor` receives `date_from_ms=replay_start_ms` as before. All existing
parity and determinism gates MUST remain green.

### R2.6 Changed files restricted to two files

PR2 MUST touch at most two files:
- `backend_nautilus/backtest/engine_runner.py`
- `scripts/run_live_nautilus.py`

No other runtime code, YAML, configuration, or test file is modified in PR2.

---

## Acceptance Scenarios

### PR1 Scenarios

**S1.1 — S2 gate catches a future missing-actor regression (the key scenario)**

Given `FULL_ACTOR_ORDER` contains actors A1…A19 and `actors_list` in
`run_live_nautilus.py` lists all 19 in matching order,
When the test `test_actors_list_subsequence_matches_full_actor_order` runs,
Then it passes green.

Given someone adds actor A20 to `FULL_ACTOR_ORDER` and to `actor_factories` (Site 2)
but forgets to add it to `actors_list` in `run_live_nautilus.py`,
When the test runs,
Then it fails red with a message identifying A20 as missing from the resolved
live-list sequence.

**S1.2 — Variable resolution is not vacuous (false-green prevention)**

Given the test extracts variable names like `["vwap_actor", "ohlcv_actor", …]`
from `actors_list`,
When those names are compared against `FULL_ACTOR_ORDER` class names WITHOUT
resolution,
Then the comparison would vacuously find no matches (no variable name equals a class
name like `"VWAPActor"`), producing an incorrect result.
Therefore: the test MUST resolve variable names to class names before comparing.
Verification: the test's extracted class-name list MUST contain exactly 19 entries
matching all 19 entries in `FULL_ACTOR_ORDER`.

**S1.3 — Zero impact on live code**

Given PR1 is applied,
When any runtime path (backtest, live, cache build) executes,
Then behavior is identical to pre-PR1. Only the test file changes.

**S1.4 — Existing S1 gate (actor_factories) stays green**

Given PR1 is applied,
When `test_actor_factories_subsequence_matches_full_actor_order` runs,
Then it remains green (PR1 does not touch `engine_runner.py`).

### PR2 Scenarios

**S2.1 — OITrackerActor live path uses date_from_ms=0**

Given the live wrapper calls `build_raw_actors_and_strategy(…, live_mode=True, …)`,
When the function instantiates `OITrackerActor`,
Then `date_from_ms=0` is passed (live warmup seeds all OI history).

**S2.2 — OITrackerActor backtest path uses date_from_ms=replay_start_ms**

Given a backtest or cache-build call invokes
`build_raw_actors_and_strategy(…, live_mode=False, replay_start_ms=T, …)`,
When the function instantiates `OITrackerActor`,
Then `date_from_ms=T` is passed (unchanged from pre-PR2 behavior).

**S2.3 — execution_mode live default preserved**

Given the live wrapper calls `build_raw_actors_and_strategy(…)` with a config
that carries `execution_mode="nautilus_trade_fill"`,
When the builder reads `execution_mode` from the config,
Then `"nautilus_trade_fill"` is used for `YAMLSignalStrategyConfig.execution_mode`
(Sandbox fill path, not TradeSimulator legacy).

**S2.4 — execution_mode backtest default preserved**

Given a backtest call invokes `build_raw_actors_and_strategy(…)` with a
`backtest_config` where `execution_mode` is absent or `"compat_fixed_slippage"`,
When the builder reads `execution_mode`,
Then `"compat_fixed_slippage"` is used (TradeSimulator legacy bridge, no regression).

**S2.5 — ZERO cache invalidation**

Given PR2 is applied and `FULL_ACTOR_ORDER` is not modified,
When the cache key derivation logic reads `engine_order_hash` and `actor_plan_hash`,
Then both values are byte-identical to pre-PR2.
Verification: run `full_actor_plan()` and hash it before and after; values MUST match.

**S2.6 — S2 gate (PR1 test) remains green after PR2**

Given PR2 converts `_build_actors_and_strategy()` to a thin wrapper,
When `test_actors_list_subsequence_matches_full_actor_order` runs against the
updated source of `run_live_nautilus.py`,
Then it passes green (the wrapper preserves or correctly expresses the actors_list).

**S2.7 — Bit-exact determinism: backtest unchanged**

Given a known seed run of a backtest (same config, same data file) was recorded
pre-PR2,
When the same run is executed post-PR2 using the Nautilus venv,
Then the trade log, fill timestamps, and aggregated metrics are bit-identical.
Gate: `test_backtest_determinism.py` green.

---

## Required Test Gate

All of the following MUST be green on the Nautilus venv
(`C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe`)
before each PR is considered done:

**After PR1:**
- `backend_nautilus/tests/test_actor_order_c1.py` — all existing + new S2 test
- No other gates need re-execution (zero live code changed)

**After PR2:**
- `backend_nautilus/tests/test_actor_order_c1.py` — all existing (T1.9–T1.12, S1, S2)
- `backend_nautilus/tests/test_backtest_determinism.py`
- `backend_nautilus/tests/test_actor_planner_parity.py`
- `backend_nautilus/tests/test_signal_parity.py` (if applicable to venv)
- `backend_nautilus/tests/test_parity_real_day.py` (if applicable to venv)

---

## Non-Goals (Out of Scope for Both PRs)

- Site 1 (`build_registry_and_actors()`) — not touched.
- Any modification to `FULL_ACTOR_ORDER` content or ordering.
- Dependency-plan pruning for the live path (live stays full-19, `actor_plan=None`).
- Approach C (separate shared factory module).
- Multi-symbol support or any unrelated runtime change.

---

## Spec Assumptions (forced by proposal ambiguity)

1. **`actors_list` remains a plain Python list literal in `run_live_nautilus.py`
   after PR2.** The thin wrapper may build `actors_list` by calling
   `build_raw_actors_and_strategy()` and assigning its returned actor list to a
   local variable `actors_list` — which preserves the existing T1.12 extraction
   pattern. If the wrapper returns the list without assigning it to a local
   variable named `actors_list`, the S2 test's `_extract_list_body` call will
   fail. Design MUST account for this.

2. **The live `sim_config` / `LiveConfig` object already exposes `execution_mode`
   as an attribute** (the proposal flagged this as an open risk). If it does not,
   PR2 must add the attribute or thread `execution_mode` as an explicit parameter
   to `build_raw_actors_and_strategy()`. This is the one place a silent exec-path
   regression could hide — design must verify before implementation.

3. **`replay_start_ms` is an accepted keyword argument of
   `build_raw_actors_and_strategy()`.** The live wrapper maps its `now_ms`
   argument to this parameter. If the canonical builder uses a different parameter
   name, the design must reconcile the naming.
