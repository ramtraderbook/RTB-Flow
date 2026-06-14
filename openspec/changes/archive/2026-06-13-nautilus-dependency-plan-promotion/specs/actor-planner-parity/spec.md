# Delta Spec: Actor Planner Parity — Dependency Plan Promotion
# Extends: openspec/specs/actor-planner-parity/spec.md
# Change: nautilus-dependency-plan-promotion
# Status: DRAFT

## Context

The dependency/reduced actor plan has been the Nautilus backtest execution default since
2026-06-01 (`scripts/run_backtest_nautilus.py:1314`, commit `59a9c24`). The existing
actor-planner-parity spec established the promotion gate prerequisite. This delta formalizes
the guard semantics, extends the parity requirement to the production BacktestEngine path,
and defines the fallback contract for WARNING strategies and COMPAT mode.

All requirements below are ADDITIVE to `openspec/specs/actor-planner-parity/spec.md`.
Nothing in that base spec is superseded.

---

## Requirements

### Requirement: VALIDATED Execution Guard

The dependency (reduced) actor plan SHALL be used as the execution plan if and only if
BOTH of the following are true at the moment `run_backtest_nautilus.py` resolves the actor plan:

1. `planner_mode` is NOT `PlannerMode.COMPAT`
2. `plan.validation_status == "VALIDATED"`

In every other case the system SHALL fall back to the full 19-actor plan (`actor_plan=None`).
The guard is the single authoritative branch at line ~1314 of `run_backtest_nautilus.py`;
no other code path may promote or suppress the dep-plan independently.

#### Scenario: VALIDATED strategy — dependency plan executes

- GIVEN `planner_mode` is `warn` (the default) AND a strategy whose `plan.validation_status` is `"VALIDATED"`
- WHEN the actor plan is resolved before the backtest engine starts
- THEN `actor_plan` is set to the reduced dependency plan; the full 19-actor plan is NOT constructed; backtest proceeds with the reduced plan

#### Scenario: WARNING strategy — full plan fallback

- GIVEN `planner_mode` is `warn` AND a strategy whose `plan.validation_status` is `"WARNING"` (e.g., because it references `liq_*` or depth-L2 indicators)
- WHEN the actor plan is resolved
- THEN `actor_plan` is set to `None`; the full 19-actor plan is constructed; a WARNING is logged naming the strategy and the reason for the fallback; no error is raised; backtest proceeds normally

#### Scenario: COMPAT mode — full plan regardless of validation_status

- GIVEN `--planner-mode compat` is passed on the command line OR `planner_mode == PlannerMode.COMPAT` is set programmatically
- WHEN the actor plan is resolved for ANY strategy, regardless of `validation_status`
- THEN `actor_plan` is set to `None`; the full 19-actor plan is used; no dep-plan is constructed; no WARNING is emitted for the override

#### Scenario: Unknown validation_status — conservative full plan fallback

- GIVEN a strategy whose `plan.validation_status` is absent, null, or any value other than `"VALIDATED"`
- WHEN the actor plan is resolved
- THEN the system treats the status as non-VALIDATED and falls back to the full plan; no silent promotion of the dep-plan occurs

---

### Requirement: BacktestEngine-Path Parity Test

The existing parity matrix test (criterion 4, nightly) was proven on the LEGACY compat
execution path (`build_registry_and_actors` + filter + `run_replay_loop`). This requirement
extends the proof to the PRODUCTION BacktestEngine path
(`build_raw_actors_and_strategy` + `engine.run()`).

A dedicated parity test on the BacktestEngine path SHALL exist (`test_actor_planner_parity.py`
or a clearly scoped fixture within it). It SHALL assert byte-exact-identical per-trade tuples
AND aggregate metrics for every covered (strategy, day) cell on the production path.

The BacktestEngine-path parity test SHALL include:
- A **bounded PR smoke** variant (`--max-ticks` or equivalent fixture limit, deselected from slow suite) that runs in CI without full aggTrades data.
- A **full-day nightly** variant tagged `@pytest.mark.slow` that runs on real parquet data.

Both variants MUST use:
- `build_raw_actors_and_strategy` (production actor construction, not the compat registry).
- `engine.run()` (Nautilus `BacktestEngine`, not `run_replay_loop`).

#### Scenario: BacktestEngine-path parity — byte-exact metrics (full-day nightly)

- GIVEN a covered (strategy, day) cell with real aggTrades parquet data
- WHEN `build_raw_actors_and_strategy` + `engine.run()` are invoked first with dep-plan then with full plan, on the same data
- THEN `total_trades`, `total_pnl`, `total_pnl_pct`, `win_rate`, `winners`, `losers`, `max_drawdown_pct`, `profit_factor`, and `final_capital` are byte-exact-identical between the two runs; if any field diverges the test MUST fail loudly with a diagnostic naming the cell and field

#### Scenario: BacktestEngine-path parity — byte-exact per-trade (full-day nightly)

- GIVEN the same covered (strategy, day) cell
- WHEN dep-plan and full-plan runs complete via `engine.run()`
- THEN per-trade tuples (side, entry_time, entry_price, exit_time, exit_price, quantity, pnl) are identical in count and order; any divergence causes a hard test failure with a diagnostic identifying the first differing tuple index

#### Scenario: BacktestEngine-path smoke (PR / fast CI)

- GIVEN a bounded fixture (e.g., 50K ticks or a synthetic fixture subset) and a VALIDATED strategy
- WHEN the bounded BacktestEngine-path parity smoke test runs via `.venv-nautilus`
- THEN the test completes without skip and produces a PASS or FAIL (never silent pass due to zero trades); this test IS collected by PR CI; `@pytest.mark.slow` is NOT applied to this variant

#### Scenario: Parity test not collected by default pytest (slow variant)

- GIVEN the default `pytest` invocation (standard venv, `testpaths = backend/tests`, no `--slow` flag)
- WHEN pytest collects tests
- THEN the `@pytest.mark.slow` full-day variant of `test_actor_planner_parity.py` is NOT collected

---

### Requirement: Promotion Gate Closure

The `nautilus-dependency-plan-promotion` change satisfies the "Promotion Gate Dependency"
requirement from `openspec/specs/actor-planner-parity/spec.md` once:

1. The VALIDATED execution guard is in place and tested.
2. The BacktestEngine-path parity smoke test is green in PR CI.
3. The BacktestEngine-path full-day nightly returns all-PASS on all covered (strategy, day) cells.
4. Determinism, wall-clock, and trade-parity gates still pass.

No additional gate passage is required for the four strategies already covered in the existing
nightly matrix (criterion 4: `05152026_diagnostic_vwap_tap_fidelity`, trapped squeeze,
VPOC breakout, VAH strategy). The matrix is not expanded by this change.

#### Scenario: Guard in place + parity green — promotion gate satisfied

- GIVEN the VALIDATED guard is committed, all four existing gate tests pass, and the BacktestEngine-path parity smoke returns PASS on the covered strategies
- WHEN the promotion gate is evaluated for `nautilus-dependency-plan-promotion`
- THEN the promotion gate is marked SATISFIED; the dep-plan default is considered formally secured

#### Scenario: Missing BacktestEngine-path smoke result — gate not satisfied

- GIVEN no BacktestEngine-path parity test result exists (test not written or all cells skipped)
- WHEN the promotion gate is evaluated
- THEN the gate is NOT marked satisfied; the dep-plan default remains informally live but unverified on the production path
