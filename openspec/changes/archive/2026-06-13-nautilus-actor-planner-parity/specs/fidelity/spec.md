# Delta for Fidelity

## ADDED Requirements

### Requirement: Planner Parity at Scale Gate

The fidelity gate suite SHALL include a nightly `actor-planner-parity` gate proving the dependency-aware actor plan produces byte-exact-equivalent results to the full 19-actor plan across a matrix of strategies × days at both aggregate-metrics and per-trade levels. This gate is `@pytest.mark.slow` and MUST NOT appear in the PR/fast gate suite.

Any change touching `actor_planner.py` or actor-construction logic in `engine_runner.py` SHALL require this gate to return all-PASS on all covered matrix cells before any planner mode promotion is considered.

#### Scenario: Gate passes — all covered cells byte-exact

- GIVEN the nightly suite runs `test_actor_planner_parity.py` with real aggTrades data
- WHEN all covered (strategy, day) cells complete comparison
- THEN every cell reports PASS (metrics + per-trade byte-exact) and the gate reports `gate_status: "passed"`

#### Scenario: Divergence in any cell — gate fails with diagnostic

- GIVEN a dep-plan/full-plan comparison that diverges on any metric or per-trade field for any covered cell
- WHEN the nightly planner parity gate runs
- THEN the gate reports `gate_status: "failed"` with a diagnostic identifying the cell and diverging field; no silent pass

#### Scenario: All cells skipped due to absent data — gate not satisfied

- GIVEN all (strategy, day) cells are skipped because required parquet files are absent
- WHEN the planner parity gate evaluates overall status
- THEN gate status is `"skipped"` (not `"passed"`); this does NOT satisfy the promotion prerequisite for any future dep-plan change
