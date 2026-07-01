# Actor Planner Parity Specification

## Purpose

Prove that the dependency-aware (reduced) actor plan produces byte-exact-equivalent backtest results to the full 22-actor plan across a matrix of strategies and real data days — at both per-trade and aggregate-metrics levels. The full plan remains canonical; this spec defines the proof requirements, scope boundaries, and uniformity guards.

## Requirements

### Requirement: Parity Matrix Assertion

The system SHALL include a parity matrix test asserting that, for each (strategy, day) cell, the dependency-plan backtest produces byte-exact-identical results to the full-plan backtest at BOTH levels:
- **Aggregate metrics**: `total_trades`, `total_pnl`, `total_pnl_pct`, `win_rate`, `winners`, `losers`, `max_drawdown_pct`, `profit_factor`, `final_capital`.
- **Per-trade tuples**: side, entry time, entry price, exit time, exit price, quantity, pnl — compared in order.

Any divergence MUST emit a diagnostic naming the failing (strategy, day) cell and the first diverging field. A silent pass on diverging data is prohibited.

#### Scenario: All cells pass — byte-exact results

- GIVEN the matrix test runs dep-plan and full-plan on a covered (strategy, day) cell
- WHEN metrics dicts and per-trade tuples are compared field-by-field
- THEN every field matches exactly; the cell is marked PASS

#### Scenario: Divergence detected — diagnostic emitted

- GIVEN dep-plan and full-plan produce differing `total_pnl` on a covered cell
- WHEN the matrix test evaluates that cell
- THEN the test MUST fail and emit a diagnostic identifying the cell and the first diverging field

### Requirement: Matrix Coverage

The parity matrix SHALL cover at minimum three strategies with distinct actor dependency profiles: `05152026_diagnostic_vwap_tap_fidelity` (VWAP/general), a trapped/squeeze strategy, a VPOC breakout strategy, and `05142026_test_generator_manual_vah_position_only` (VAH).

Strategies requiring unported actors (depth L2 only — `liq_*` is now ported) MUST be quarantined with a non-empty recorded reason string. Quarantined strategies MUST NOT produce test cells.

(Previously: `liq_*` strategies were quarantined alongside depth L2; now `liq_*` is unblocked since LiquidationActor is ported.)

#### Scenario: Distinct actor profiles covered

- GIVEN the matrix configuration lists all non-quarantined strategies
- WHEN the test collects cells
- THEN at least three strategies with distinct actor dependency sets are present

#### Scenario: Quarantined strategy excluded with reason

- GIVEN a strategy that depends on an unported depth L2 actor
- WHEN the matrix is constructed
- THEN that strategy appears in a quarantine registry with a non-empty reason string; zero test cells are generated for it

#### Scenario: liq_* strategy no longer quarantined

- GIVEN a strategy that references `liq_*` indicators and LiquidationActor is ported with passing parity test
- WHEN the matrix is constructed
- THEN the strategy is NOT in the quarantine registry; test cells ARE generated for it; the strategy participates in parity validation

### Requirement: Quarantine Registry Update for liq_* Unblock

The quarantine registry SHALL remove all `liq_*` prefix entries once LiquidationActor parity test passes. The `validation_status` logic in the actor planner SHALL treat `liq_*` indicators as ported and available. Strategies previously quarantined solely due to `liq_*` dependencies SHALL transition to `VALIDATED` status (or `WARNING` only if they also reference other unported actors).

#### Scenario: liq_* removed from quarantine registry

- GIVEN LiquidationActor parity test passes
- WHEN the quarantine registry is queried for `liq_*` prefix
- THEN `liq_*` is NOT in the quarantine list; the registry returns no quarantine reason for `liq_*` indicators

#### Scenario: Strategy with only liq_* dependencies becomes VALIDATED

- GIVEN a strategy whose only unported dependency was `liq_*` (no depth L2 references)
- WHEN `validation_status` is computed after LiquidationActor port
- THEN `validation_status` is `"VALIDATED"`; the strategy is eligible for dep-plan execution

#### Scenario: Strategy with liq_* AND depth L2 remains WARNING

- GIVEN a strategy referencing both `liq_*` and depth L2 indicators
- WHEN `validation_status` is computed after LiquidationActor port
- THEN `validation_status` is `"WARNING"` with reason citing depth L2 (not `liq_*`); full plan fallback applies

### Requirement: Test Scope and Data Guard

The parity matrix test file MUST be tagged `@pytest.mark.slow` and scoped to nightly CI. It MUST NOT be collected by the default pytest invocation (`testpaths = backend/tests`, no `--slow` flag).

For each cell, the test MUST skip that cell if the required aggTrades parquet file is absent. A per-cell skip is not a pass; it MUST NOT cause an otherwise-present cell to be bypassed or the overall run to report PASS.

#### Scenario: Not collected in PR/fast suite

- GIVEN the default pytest invocation with no slow-marker flag
- WHEN pytest collects tests
- THEN `test_actor_planner_parity.py` is NOT collected

#### Scenario: Missing parquet triggers cell skip, not false pass

- GIVEN a (strategy, day) cell where the aggTrades parquet is absent
- WHEN the matrix test processes that cell
- THEN the cell is skipped with reason "no aggTrades file for {day}"; the overall run is not marked PASS solely because data was absent

### Requirement: Interval and Seed Uniformity Guard

The dependency-plan actor construction MUST assert that every actor in the subset plan has identical `publish_interval_ms` and `seed_window` to its counterpart in the full plan. A mismatch MUST raise an error before replay starts, naming the actor and the differing attribute.

This requirement directly closes the documented prior divergence root cause: `VolumeProfileActor` used 300,000 ms interval in the subset vs 250 ms in the full plan; `CVDActor` had a shorter seed window in the subset.

#### Scenario: Identical configuration — no error

- GIVEN dep-plan actors built with the same intervals and seed windows as the full plan
- WHEN the uniformity guard executes before replay
- THEN no error is raised and replay proceeds normally

#### Scenario: Interval mismatch — error before replay

- GIVEN a dep-plan where one actor has a different `publish_interval_ms` than its full-plan counterpart
- WHEN the uniformity guard runs
- THEN an error is raised before replay starts, naming the actor and mismatched attribute; no trades are produced

### Requirement: Promotion Gate Dependency

Any future change that promotes the dependency plan to execution default MUST reference the actor-planner-parity gate as a documented prerequisite. That change is blocked unless `test_actor_planner_parity.py` reports all-PASS on all covered cells with no quarantine overrides applied.

#### Scenario: Planner promotion blocked without gate passage

- GIVEN a proposed change to promote the dep-plan as the execution default
- WHEN gating criteria are evaluated
- THEN the change is blocked until the parity matrix returns PASS for all covered (strategy, day) cells

### Requirement: VALIDATED Execution Guard

The dependency (reduced) actor plan SHALL be used as the execution plan if and only if
BOTH of the following are true at the moment `run_backtest_nautilus.py` resolves the actor plan:

1. `planner_mode` is NOT `PlannerMode.COMPAT`
2. `plan.validation_status == "VALIDATED"`

In every other case the system SHALL fall back to the full 22-actor plan (`actor_plan=None`).
The guard is the single authoritative branch at line ~1314 of `run_backtest_nautilus.py`;
no other code path may promote or suppress the dep-plan independently.

#### Scenario: VALIDATED strategy — dependency plan executes

- GIVEN `planner_mode` is `warn` (the default) AND a strategy whose `plan.validation_status` is `"VALIDATED"`
- WHEN the actor plan is resolved before the backtest engine starts
- THEN `actor_plan` is set to the reduced dependency plan; the full 22-actor plan is NOT constructed; backtest proceeds with the reduced plan

#### Scenario: WARNING strategy — full plan fallback

- GIVEN `planner_mode` is `warn` AND a strategy whose `plan.validation_status` is `"WARNING"` (e.g., because it references depth-L2 indicators)
- WHEN the actor plan is resolved
- THEN `actor_plan` is set to `None`; the full 22-actor plan is constructed; a WARNING is logged naming the strategy and the reason for the fallback; no error is raised; backtest proceeds normally

#### Scenario: COMPAT mode — full plan regardless of validation_status

- GIVEN `--planner-mode compat` is passed on the command line OR `planner_mode == PlannerMode.COMPAT` is set programmatically
- WHEN the actor plan is resolved for ANY strategy, regardless of `validation_status`
- THEN `actor_plan` is set to `None`; the full 22-actor plan is used; no dep-plan is constructed; no WARNING is emitted for the override

#### Scenario: Unknown validation_status — conservative full plan fallback

- GIVEN a strategy whose `plan.validation_status` is absent, null, or any value other than `"VALIDATED"`
- WHEN the actor plan is resolved
- THEN the system treats the status as non-VALIDATED and falls back to the full plan; no silent promotion of the dep-plan occurs

---

### Requirement: Deferred Semantics Redesign

Semantics redesign for sweep, trapped, absorption, and imbalance indicators is explicitly deferred to `canonical-orderflow-semantics-redesign`. The current definitions are parity-proven and canonical for the `canonical-orderflow-coverage` change. This deferral is documented in `docs/ORDERFLOW_COVERAGE_MATRIX.md` and does not affect quarantine, validation, or planner logic.

#### Scenario: Deferral documented in coverage matrix

- GIVEN the completed `docs/ORDERFLOW_COVERAGE_MATRIX.md`
- WHEN sweep, trapped, absorption, or imbalance entries are inspected
- THEN each entry references `canonical-orderflow-semantics-redesign` as a future follow-up; current definitions are marked CANONICAL

#### Scenario: Semantics deferral does not change planner behavior

- GIVEN a strategy referencing `sweep_*`, `trapped_*`, `absorption_*`, or `imbalance_*` indicators
- WHEN the planner maps those indicators to actors
- THEN the mapping is unchanged; validation treats them as ported and available; no quarantine is applied due to deferred semantics redesign

### Requirement: Deferral Documentation

The actor-planner-parity spec SHALL document that semantics redesign for sweep, trapped, absorption, and imbalance indicators is explicitly deferred to `canonical-orderflow-semantics-redesign`. Current definitions are canonical (parity-proven). This deferral is recorded in `docs/ORDERFLOW_COVERAGE_MATRIX.md` and does not affect quarantine or validation logic.

#### Scenario: Deferral documented in coverage matrix

- GIVEN the completed `docs/ORDERFLOW_COVERAGE_MATRIX.md`
- WHEN sweep/trapped/absorption/imbalance entries are inspected
- THEN each entry references `canonical-orderflow-semantics-redesign` as a future follow-up; current definitions are marked CANONICAL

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
