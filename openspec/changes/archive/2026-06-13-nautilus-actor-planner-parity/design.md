# Design: Actor Planner Parity Proven at Scale (Criterion 4)

## Technical Approach

Approach A (canonical full plan stays the executed default; the matrix only COMPARES and the
guard only ASSERTS). Extend `test_actor_planner_parity.py` with a `@pytest.mark.slow`,
data-guarded matrix that proves dependency-plan == full-plan byte-exact on per-trade tuples AND
aggregate metrics across strategies × days. Add a regression assertion in `engine_runner` that the
actor subset is constructed identically to the full plan. Zero behavioral change to any executed path.

## Architecture Decisions

| Decision | Choice | Alternatives rejected | Rationale |
|----------|--------|-----------------------|-----------|
| 1. In-test run mechanism | In-process via existing `build_registry_and_actors` + classname filter (the pattern `_run_for_plan` already uses) | Subprocess of `run_backtest_nautilus.py`; in-process `build_raw_actors_and_strategy(actor_plan=)` | The current parity test is ALREADY in-process (the proposal's "subprocess" framing was inaccurate). In-process gives direct access to `trade_history`/`signals` without JSON parsing, runs on one `TestClock` (deterministic), and avoids ~30 subprocess cold-starts. Stay on the proven path. |
| 2. Matrix data structure | List of `Cell(strategy, day, required_files, quarantine_reason)`; `pytest.mark.parametrize` over the product | Hardcoded nested loops; external YAML matrix | Parametrization yields one named test id per cell, per-cell skip, and isolated failures. |
| 3. Comparison contract | One `assert_plan_parity(cell, full_result, dep_result)` comparator: compares ordered per-trade tuples (reuse `_normalize_trade`) then the aggregate metrics subset; raises naming the cell + FIRST diverging field/index | Bare `assert a == b`; full metrics-dict equality | Actionable diagnostics; metrics subset (`total_trades, total_pnl, win_rate, max_drawdown, profit_factor`) catches float-accumulation drift that per-trade tuples miss. |
| 4. Uniformity guard location | Assertion inside `build_raw_actors_and_strategy` (active only when `actor_plan is not None`) | Planner-level check; new validation module | The risk lives where actors are constructed; an in-situ assert fails loudly at the exact regression site. |
| 5. Nightly scoping | `@pytest.mark.slow` on the matrix; deselect via `-m "not slow"` in PR scope, select in nightly scope of `run_fidelity_gates.py` | New test file; always-on | `test_actor_planner_parity.py` is ALREADY in `BASE_GATE_ARGS` (PR suite). The matrix MUST be marker-gated so the fast PR run stays fast. |

## Audit Finding (Decision 4b)

`build_raw_actors_and_strategy` builds `actor_factories` with constructor args independent of
`actor_plan`; `_include(name)` only filters the list. **The subset path CANNOT diverge on
publish-interval or seed-window today** — construction is plan-independent. The historical
divergence came from now-deleted experimental classes (`MinimalCVD4hActor`, `MinimalOHLCVActor`,
`MinimalBarStats4hActor`) behind `RTB_NAUTILUS_EXPERIMENTAL_MINIMAL_PLAN`, never on the
`actor_plan` path. The guard is therefore REGRESSION protection, not a live bug fix: assert each
included actor's `publish_interval_ms`/`_last_publish_ts_ms` reference and seed-window attributes
match a full-plan construction. Scope kept minimal — no new machinery invented.

## Data Flow

    matrix cell ─→ build_registry_and_actors ─→ [full plan]  ─┐
              └──→ build_registry_and_actors + filter ─→ [dep] ┘
                              │
                       run_replay_loop (per leg, shared day parquet)
                              │
                  assert_plan_parity(trades + metrics subset)
                              │
                  quarantine? ─→ xfail/skip w/ reason   pass ─→ green

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/tests/test_actor_planner_parity.py` | Modify | Add `@slow` parametrized matrix + `assert_plan_parity` comparator + quarantine list |
| `backend_nautilus/backtest/engine_runner.py` | Modify | Add subset-uniformity assertion in `build_raw_actors_and_strategy` (guarded by `actor_plan is not None`) |
| `scripts/run_fidelity_gates.py` | Modify | PR scope adds `-m "not slow"`; nightly scope selects the matrix |
| `docs/FIDELITY_GATES_STATUS.md` | Modify | Document nightly planner-parity gate intent + required data days |

## Interfaces

```python
@dataclass(frozen=True)
class ParityCell:
    strategy: str
    day: str            # e.g. "2026-03-10"
    quarantine: str | None = None  # reason if liq_*/depth/unported

def assert_plan_parity(cell, full, dep) -> None: ...  # raises w/ cell id + first diff
```

Matrix strategies (distinct footprints): `05152026_diagnostic_vwap_tap_fidelity`,
`trapped_squeeze_long`, `vpoc_4h_breakout_long`, `05142026_test_generator_manual_vah_position_only`.
Days: committed `2026-03-10` + any other present aggTrades parquet (per-cell `skipif`).
Quarantine: `liq_*`/`depth` strategies — no `LiquidationActor`/depth actors ported yet.

## Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Unit | Subset-uniformity guard | Assert included actors carry full-plan intervals/seed windows |
| Integration | dep==full per cell | `@slow` matrix; per-trade tuples + metrics subset; data-guarded |
| Gate | Nightly enforcement | `run_fidelity_gates.py --gate-scope nightly` selects matrix; PR deselects `slow` |

## Migration / Rollout

No migration. Full plan canonical throughout. Rollback = revert test + guard commits; zero behavioral risk.

## Determinism / Fidelity Preservation

Nothing alters the executed full-plan path: the matrix only COMPARES legs; the guard only ASSERTS
(active only when `actor_plan` is passed, which production real runs never do). Byte-exact-safe.

## Review Workload Forecast

Estimated changed lines ~250-330 (matrix ~150, comparator ~60, guard ~40, gate wiring ~20, docs ~30).
- 400-line budget risk: Low
- Chained PRs recommended: No
- Decision needed before apply: No

## Open Questions

- [ ] Confirm the aggregate-metrics source of truth (reuse `backend_nautilus/backtest/metrics.py` vs derive from `trade_history`) — resolve in tasks.
