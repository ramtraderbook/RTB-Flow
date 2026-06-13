# Actor Planner Parity Specification

## Purpose

Prove that the dependency-aware (reduced) actor plan produces byte-exact-equivalent backtest results to the full 19-actor plan across a matrix of strategies and real data days — at both per-trade and aggregate-metrics levels. The full plan remains canonical; this spec defines the proof requirements, scope boundaries, and uniformity guards.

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

Strategies requiring unported actors (`liq_*`, depth L2) MUST be quarantined with a non-empty recorded reason string. Quarantined strategies MUST NOT produce test cells.

#### Scenario: Distinct actor profiles covered

- GIVEN the matrix configuration lists all non-quarantined strategies
- WHEN the test collects cells
- THEN at least three strategies with distinct actor dependency sets are present

#### Scenario: Quarantined strategy excluded with reason

- GIVEN a strategy that depends on an unported `liq_*` or depth actor
- WHEN the matrix is constructed
- THEN that strategy appears in a quarantine registry with a non-empty reason string; zero test cells are generated for it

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
