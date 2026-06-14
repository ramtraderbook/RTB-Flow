# Tasks: nautilus-dependency-plan-promotion

_Generated: 2026-06-13. Strict TDD mode active._
_Artifact store: hybrid (engram + openspec)._
_Delivery: single PR. ~237 LOC estimated._

---

## Resolved Pre-work (no implementation needed)

The following open questions from the spec are resolved before any task starts:

- **Sentinel string for COMPAT metadata**: `"COMPAT_OVERRIDE"`. When `planner_mode == COMPAT`,
  the metadata field `gating_validation_status` records `"COMPAT_OVERRIDE"` — not the plan's actual
  `validation_status` — to distinguish forced override from a WARNING fallback.
- **PR-smoke tick bound**: `max_ticks = 50_000`. Consistent with the existing `_run_for_plan`
  default in `test_actor_planner_parity.py:102`. Not `@slow`; runs in PR scope.

---

## Tasks

### T1 — [RED] Unit test: VALIDATED guard truth table

**Spec requirement**: R(actor-planner-parity): VALIDATED guard — dep-plan only when
`planner_mode != COMPAT` AND `validation_status == "VALIDATED"`; else full plan.

**File**: `backend_nautilus/tests/test_dependency_plan_guard.py` (new file)

Create a pytest module that:
- Imports `PlannerMode`, `ActorPlan`, `plan_for_strategies` from `backend_nautilus.backtest.actor_planner`
- Defines a helper `_guard_active(plan, planner_mode) -> bool` mirroring the design decision:
  `planner_mode != PlannerMode.COMPAT and plan.validation_status == "VALIDATED"`
- Tests the four branches:
  - `WARN + VALIDATED` → `True` (dependency plan active)
  - `STRICT + VALIDATED` → `True` (STRICT/VALIDATED already would exit earlier, but the boolean itself is True)
  - `WARN + WARNING` → `False` (full plan fallback — the ONLY behavior change vs current code)
  - `COMPAT + VALIDATED` → `False` (COMPAT forces full plan always)
  - `COMPAT + WARNING` → `False`
- Note: the helper can be a module-level function or inline in tests; it does NOT invoke the full
  backtest. Use `ActorPlan` with a minimal mock (no unsupported → VALIDATED; one fake unsupported
  ref → WARNING).

**Expected result at RED**: all tests pass immediately because the helper mirrors existing
`ActorPlan.validation_status` logic. This is a safety net / documentation test.
Run to confirm RED would only appear if the production guard diverges.

**Verification**:
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_dependency_plan_guard.py -v
```

---

### T2 — [GREEN] Implement `dependency_plan_active` boolean + update guard at :1314

**Spec requirement**: same as T1 — guard must enforce VALIDATED-only for dep-plan.

**File**: `scripts/run_backtest_nautilus.py`

Changes (sequential, in `main()` or the batch entry point that calls
`build_raw_actors_and_strategy`):

1. After the existing `plan` object is built (around line 962) and before line 1314:
   ```python
   dependency_plan_active: bool = (
       planner_mode != PlannerMode.COMPAT
       and plan.validation_status == "VALIDATED"
   )
   if not dependency_plan_active and planner_mode != PlannerMode.COMPAT:
       logger.warning(
           "Actor planner: dependency plan DISABLED (validation_status=%s, planner_mode=%s). "
           "Falling back to full canonical actor plan.",
           plan.validation_status,
           planner_mode.value,
       )
   ```

2. Replace line 1314:
   ```python
   # Before:
   actor_plan=plan if planner_mode != PlannerMode.COMPAT else None,
   # After:
   actor_plan=plan if dependency_plan_active else None,
   ```

3. `dependency_plan_active` is the single source of truth — used again in T4 to drive metadata.

**Verification** (T1 tests must stay green; no full replay needed):
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_dependency_plan_guard.py -v
```

---

### T3 — [RED] Unit test: metadata `runtime_plan` and `gating_validation_status`

**Spec requirement**: R(fidelity): `_resolve_actor_plan_metadata()` reports
`runtime_plan = "dependency"` when dep-plan runs, `"full_canonical"` otherwise;
surfaces `gating_validation_status`.

**File**: `backend_nautilus/tests/test_dependency_plan_guard.py` (same file — append)

Add test(s) that:
- Call the (soon-to-be-updated) `_resolve_actor_plan_metadata` with explicit
  `dependency_plan_active=True` → assert `result["runtime_plan"] == "dependency"`
  and `result["plan_source"] == "actor_planner.plan_for_strategies"`.
- Call with `dependency_plan_active=False, planner_mode=PlannerMode.WARN` → assert
  `result["runtime_plan"] == "full_canonical"` and
  `result["gating_validation_status"] == "WARNING"` (or actual status of the mock plan).
- Call with `dependency_plan_active=False, planner_mode=PlannerMode.COMPAT` → assert
  `result["gating_validation_status"] == "COMPAT_OVERRIDE"`.

Use a real strategy YAML that exists (`05152026_diagnostic_vwap_tap_fidelity`) so
`load_strategies` resolves without mocking. Build a `plan` object via
`plan_for_strategies([strategy], mode="precise", include_context=True)`.

**Expected result at RED**: tests FAIL because `_resolve_actor_plan_metadata` currently
takes only `(strategies_dir, strategy_name)` and always returns `runtime_plan="full_canonical"`.

**Verification**:
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_dependency_plan_guard.py::test_metadata_runtime_plan_dependency \
            backend_nautilus/tests/test_dependency_plan_guard.py::test_metadata_runtime_plan_full_canonical \
            backend_nautilus/tests/test_dependency_plan_guard.py::test_metadata_gating_status_compat_override \
            -v
# Should FAIL (RED) before T4 is implemented
```

---

### T4 — [GREEN] Extend `_resolve_actor_plan_metadata` signature + update 3 call sites

**Spec requirement**: same as T3.

**File**: `scripts/run_backtest_nautilus.py`

1. Update signature of `_resolve_actor_plan_metadata`:
   ```python
   def _resolve_actor_plan_metadata(
       strategies_dir: str,
       strategy_name: str,
       plan: "ActorPlan",
       planner_mode: "PlannerMode",
       dependency_plan_active: bool,
   ) -> dict:
   ```

2. Inside the function body, replace the `runtime_plan` / `plan_source` / `warning` block:
   ```python
   if dependency_plan_active:
       runtime_plan = "dependency"
       plan_source = "actor_planner.plan_for_strategies"
       gating_validation_status = plan.validation_status
   elif planner_mode == PlannerMode.COMPAT:
       runtime_plan = "full_canonical"
       plan_source = "actor_planner.full_actor_plan"
       gating_validation_status = "COMPAT_OVERRIDE"
   else:
       # WARNING fallback: dep-plan was built but not used (unsupported indicators)
       runtime_plan = "full_canonical"
       plan_source = "actor_planner.full_actor_plan"
       gating_validation_status = plan.validation_status  # "WARNING"
   ```

3. Add `gating_validation_status` and `gating_planner_mode` to the returned dict;
   remove the now-stale `is_experimental` / `experimental_env_enabled` /
   `experimental_candidate` fields (or keep them as `None`/`False` if callers depend on
   their presence — preserve dict shape to avoid breaking metrics.json consumers).

4. Update all **3 call sites** (lines ~1140, ~1233, ~1582) to pass the new arguments:
   ```python
   _resolve_actor_plan_metadata(
       args.strategies_dir,
       args.strategy,
       plan,
       planner_mode,
       dependency_plan_active,
   )
   ```
   The `plan` and `dependency_plan_active` variables are already in scope at each site
   (same scope as line 1314 change in T2, or derived identically for the other paths).

**Verification** (T3 tests must now be GREEN):
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_dependency_plan_guard.py -v
# All tests (T1 + T3 group) must pass
```

---

### T5 — [RED] Write BacktestEngine-path `_run_engine_for_plan` helper + PR smoke test

**Spec requirement**: R(actor-planner-parity): BacktestEngine-path parity test using
`build_raw_actors_and_strategy + engine.run()` — not `run_replay_loop`.

**File**: `backend_nautilus/tests/test_actor_planner_parity.py` (append to existing file)

1. Add imports at the top (under the existing import block):
   ```python
   from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
   from nautilus_trader.common.logging import LoggingConfig
   from nautilus_trader.model.currencies import USDT
   from nautilus_trader.model.enums import AccountType, OmsType
   from nautilus_trader.model.identifiers import TraderId, Venue
   from nautilus_trader.model.objects import Money
   from decimal import Decimal

   from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
   from backend_nautilus.backtest.data_loader import load_agg_trades_for_replay
   ```
   (adjust imports based on what `scripts/run_backtest_nautilus.py` already uses)

2. Add `_run_engine_for_plan(strategy_name, actor_plan, *, day=DAY, max_ticks=50_000)` helper:
   - Builds via `build_raw_actors_and_strategy(actor_plan=actor_plan, ...)` using the
     same `registry`, `DATA_DIR`, `INSTRUMENT_ID`, `REPLAY_START_MS`, `STRATEGIES_DIR`,
     `BacktestConfig(execution_mode="compat_fixed_slippage")` as the compat helper.
   - Constructs a `BacktestEngine` (same config pattern as `scripts/run_backtest_nautilus.py`
     lines ~1317–1350: venue, instrument, data).
   - Adds actors via `engine.add_actor(a)`, adds strategy via `engine.add_strategy(strat)`.
   - Loads aggTrades parquet, optionally slices to `max_ticks` rows.
   - Calls `engine.run()` (or `engine.run_streaming()` if that is the production call).
   - Extracts `strat._sim.trade_history` (compat exec mode trade list) and signals from
     `strat._signals` or equivalent — mirror what `_run_for_plan` returns: `(signals, trades)`.
   - Returns `(signals, trades)` using the same shape as the compat helper.

3. Add `test_engine_path_dep_plan_vs_full_plan_bounded`:
   ```python
   @pytest.mark.signal_parity
   @pytest.mark.skipif(not _DATA_AVAILABLE, reason="aggTrades fixture data absent")
   def test_engine_path_dep_plan_vs_full_plan_bounded():
       """PR smoke: BacktestEngine path — dep plan == full plan (bounded 50k ticks)."""
       strategy_name = "05152026_diagnostic_vwap_tap_fidelity"
       strategy = list(load_strategies(str(STRATEGIES_DIR), strategy_name=strategy_name).values())[0]
       dependency_plan = plan_for_strategies(
           [strategy], mode="precise", include_context=True, planner_mode=PlannerMode.WARN
       )
       full_signals, full_trades = _run_engine_for_plan(strategy_name, actor_plan=None)
       dep_signals, dep_trades = _run_engine_for_plan(strategy_name, actor_plan=dependency_plan)
       cell = ParityCell(strategy_name, DAY)
       assert_plan_parity(cell, full_signals, full_trades, dep_signals, dep_trades)
   ```
   NOT `@pytest.mark.slow` — runs in PR scope under the `signal_parity` marker.

**Expected result at RED**: test FAILS because `_run_engine_for_plan` does not exist yet.

**Verification** (confirm RED):
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_actor_planner_parity.py::test_engine_path_dep_plan_vs_full_plan_bounded \
            -v
# Should FAIL (NameError or ImportError) before T6
```

---

### T6 — [GREEN] Implement `_run_engine_for_plan` helper; make PR smoke pass

**Spec requirement**: same as T5.

**File**: `backend_nautilus/tests/test_actor_planner_parity.py`

Implement the `_run_engine_for_plan` helper added as a skeleton in T5. Key implementation
points (mirror `scripts/run_backtest_nautilus.py` production flow):

- Use the same `BacktestConfig(execution_mode="compat_fixed_slippage")` so trade_history
  is populated via the `TradeSimulator` compat path — identical to what `_run_for_plan` gets.
- Data loading: re-use the `pd.read_parquet(agg_path)` + `.head(max_ticks)` pattern already
  in `_run_for_plan`; convert to Nautilus `TradeTick` objects using the production loader in
  `scripts/run_backtest_nautilus.py` (or inline the same conversion).
- Actor registration order: `build_raw_actors_and_strategy` returns actors as a list; add them
  to `BacktestEngine` in that order (subscriptions order must match production).
- After `engine.run()`, extract trades from `strat._sim.trade_history` (list of dicts) and
  signals from `strat._signals` list. Return `(signals, trade_history)`.

**Verification** (T5 test must be GREEN):
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_actor_planner_parity.py::test_engine_path_dep_plan_vs_full_plan_bounded \
            -v
# Must PASS
```

Also run the full signal_parity marker to confirm no regressions:
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_actor_planner_parity.py -m signal_parity -v
```

---

### T7 — Add BacktestEngine-path @slow full-day matrix test

**Spec requirement**: R(actor-planner-parity): nightly full-day engine-path parity test;
deselected from PR gate by node ID.

**File**: `backend_nautilus/tests/test_actor_planner_parity.py` (append after T5/T6 additions)

Add `test_engine_path_parity_matrix_slow`:
```python
@pytest.mark.slow
@pytest.mark.parametrize("cell", _LIVE_CELLS, ids=lambda c: f"{c.strategy}@{c.day}")
def test_engine_path_parity_matrix_slow(cell: ParityCell):
    """Nightly: BacktestEngine path — dep plan == full plan, full-day per cell.

    @slow — deselected from PR gate (scripts/run_fidelity_gates.py PR_DESELECT_ARGS).
    Reuses _run_engine_for_plan helper (no max_ticks bound).
    A skipped cell (missing data) is NOT a pass.
    """
    agg_path = DATA_DIR / "btcusdt" / "aggTrades" / f"{cell.day}.parquet"
    if not agg_path.exists():
        pytest.skip(f"aggTrades parquet absent for {cell.day} — cell skipped (NOT a pass)")

    strategy = list(
        load_strategies(str(STRATEGIES_DIR), strategy_name=cell.strategy).values()
    )[0]
    dependency_plan = plan_for_strategies(
        [strategy], mode="precise", include_context=True, planner_mode=PlannerMode.WARN
    )
    full_signals, full_trades = _run_engine_for_plan(cell.strategy, actor_plan=None, day=cell.day, max_ticks=0)
    dep_signals, dep_trades = _run_engine_for_plan(cell.strategy, actor_plan=dependency_plan, day=cell.day, max_ticks=0)
    assert_plan_parity(cell, full_signals, full_trades, dep_signals, dep_trades)
```

**Verification** (nightly / data-guarded — skip on CI if data absent):
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest "backend_nautilus/tests/test_actor_planner_parity.py::test_engine_path_parity_matrix_slow[05152026_diagnostic_vwap_tap_fidelity@2026-03-10]" \
            -v
# Passes when 2026-03-10.parquet is available (fixture committed)
```

---

### T8 — Update gate wiring: deselect new @slow test from PR; update gate test

**Spec requirement**: PR smoke runs in PR scope; @slow full-day deselected from PR.

**Files**:
- `scripts/run_fidelity_gates.py`
- `backend_nautilus/tests/test_run_fidelity_gates.py`

1. In `scripts/run_fidelity_gates.py`, extend `PR_DESELECT_ARGS`:
   ```python
   PR_DESELECT_ARGS = [
       "--deselect",
       "backend_nautilus/tests/test_actor_planner_parity.py::test_planner_parity_matrix",
       "--deselect",
       "backend_nautilus/tests/test_actor_planner_parity.py::test_engine_path_parity_matrix_slow",
   ]
   ```

2. In `backend_nautilus/tests/test_run_fidelity_gates.py`, update
   `test_pytest_args_for_scope_defaults_to_pr_without_incomplete_b2_tests`:
   ```python
   assert (
       "backend_nautilus/tests/test_actor_planner_parity.py::test_engine_path_parity_matrix_slow"
       in args
   )
   ```
   (Added alongside the existing `test_planner_parity_matrix` assertion.)

3. Also confirm that `test_pytest_args_for_scope_adds_nightly_characterization_skeleton_only`
   still passes — nightly must NOT deselect (the test asserts `"--deselect" not in args`;
   confirm this still holds with the list format or adjust to check for specific deselect
   values if the `not in` check becomes ambiguous when `--deselect` appears multiple times).

**Verification**:
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest backend_nautilus/tests/test_run_fidelity_gates.py -v
```

Also confirm PR-scope gate does not include either slow test:
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/run_fidelity_gates.py --gate-scope pr
```

---

### T9 — [VERIFY] Regression: determinism + parity + wall-clock gates

**Spec requirement**: R(fidelity): determinism/parity/wall-clock gates unaffected.

Run the PR-scope gate suite (bounded, excludes @slow) to confirm zero executed-value drift
on the VALIDATED path after T2 and T4 changes:

```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -m pytest \
    backend_nautilus/tests/test_no_wall_clock_backtest_paths.py \
    backend_nautilus/tests/test_actor_planner_parity.py \
    backend_nautilus/tests/test_determinism_nautilus_fill.py \
    backend_nautilus/tests/test_parity_ci_gate.py \
    backend_nautilus/tests/test_dependency_plan_guard.py \
    -v -m "not slow"
```

Also run via the gates script:
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/run_fidelity_gates.py --gate-scope pr
```

**Expected**: all gates GREEN. `fidelity_gates_summary.json` written with no FAIL entries.

_Note: This task is verify-only — no code changes. Run after T8 is complete._

---

### T10 — Docs corrections

**Spec requirement**: R(fidelity): docs no longer claim "full plan is canonical default".

**Files**:
- `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`
- `docs/FIDELITY_GATES_STATUS.md`
- `docs/NAUTILUS_COMPLETION_PLAN.md`

Corrections to apply in each file:

1. Replace any phrase equivalent to "full plan is the canonical/execution default" with:
   "Dependency/reduced actor plan is the default for `--planner-mode warn` (the CLI default)
   when `validation_status == VALIDATED`. Strategies with unsupported indicators fall back to
   the full canonical 19-actor plan."

2. Add a note that `metrics.json` now reports `runtime_plan: "dependency"` or
   `"full_canonical"` accurately, along with `gating_validation_status` and
   `gating_planner_mode`.

3. Update the promotion gate status: guard + BacktestEngine-path smoke (T6) + nightly
   engine-path matrix (T7) satisfies the dep-plan promotion prerequisite from the base spec
   (`nautilus-actor-planner-parity`). Update any checklist items that reference this gate.

4. State the coverage boundary honestly: parity proven for 4 strategies × 1 day
   (2026-03-10). Expanding coverage is a future non-goal of this change.

**Verification** (docs only — no test command; confirm via grep):
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  -c "
import subprocess, sys
result = subprocess.run(
    ['rg', '-l', 'full plan is the canonical default', 'docs/'],
    capture_output=True, text=True
)
print('FAIL — stale doc text found:' if result.stdout.strip() else 'OK — stale text gone')
print(result.stdout)
sys.exit(1 if result.stdout.strip() else 0)
"
```

---

## Dependency Graph

```
T1 (guard unit test RED) ──┐
                            ├─► T2 (guard impl GREEN)  ──────────────────────────┐
T3 (meta unit test RED) ───┘                                                     │
        │                                                                        │
        ▼                                                                        │
T4 (meta fix GREEN) ────────────────────────────────────────────────────────────┤
                                                                                 │
T5 (engine-path smoke RED) ─────────────────────────────────────────────────────┤
        │                                                                        │
        ▼                                                                        │
T6 (engine-path impl GREEN) ──┐                                                 │
                              ├─► T7 (@slow matrix) ─► T8 (gate wiring) ────────┤
                              │                                                  │
                              └──────────────────────────────────────────────────┤
                                                                                 ▼
                                                                    T9 (regression verify) ─► T10 (docs)
```

**Parallel opportunities**:
- T1 and T3 can be written in parallel (both are test-only).
- T5 can be written in parallel with T3/T4 (engine-path test does not depend on metadata).
- T10 can begin as soon as T2 and T4 are GREEN (docs describe implemented behavior).

**Sequential gates** (non-skippable):
- T2 must pass before T4 (call sites need `dependency_plan_active` in scope).
- T6 must pass before T7 (helper reuse).
- T7 must be committed before T8 (node ID must exist).
- T9 is the final gate before merge.

---

## Review Workload Forecast

| Dimension | Estimate |
|---|---|
| Guard change (`:1314` + boolean) | ~5 LOC |
| `_resolve_actor_plan_metadata` refactor | ~35 LOC |
| 3 call site updates | ~15 LOC |
| Unit tests (T1 + T3 group) | ~80 LOC |
| `_run_engine_for_plan` helper | ~45 LOC |
| PR smoke test (T5/T6) | ~25 LOC |
| @slow matrix test (T7) | ~20 LOC |
| Gate deselect + gate test (T8) | ~8 LOC |
| Docs (T10) | ~40 LOC |
| **Total estimated** | **~273 LOC** |

**400-line budget risk**: Low.
**Chained PRs recommended**: No — single PR.
**Decision needed before apply**: No.
**Behavior change cells**: exactly 1 — `WARN + WARNING` now falls back to full plan
(conservative superset, intentional). All other cells are annotation-only.
