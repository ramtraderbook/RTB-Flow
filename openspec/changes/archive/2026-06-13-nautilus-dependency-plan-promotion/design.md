# Design: Dependency Actor Plan Promotion — formalize + secure the live default

## Technical Approach

Approach B from the proposal: keep the already-live reduced plan as the default for VALIDATED strategies, but (1) gate it so WARNING/unproven strategies fall back to full, (2) prove the gate on the production `BacktestEngine` path, and (3) make `metrics.json` report the actually-executed plan. Single source of truth: one boolean `dependency_plan_active` computed in `run()` drives BOTH the line-1314 selection AND the metadata. Executed values change in exactly one cell (WARN+WARNING → full), which is a conservative superset, so determinism/parity gates stay green.

## Architecture Decisions

### Decision: VALIDATED guard at line 1314
**Choice**: `actor_plan = plan if dependency_plan_active else None`, where
`dependency_plan_active = (planner_mode != PlannerMode.COMPAT and plan.validation_status == "VALIDATED")`.
`plan` is already in scope (built at :962); STRICT+BLOCKED already exits at :969 before reaching here.
**Alternatives considered**: keep `!= COMPAT` only (leaves WARNING unguarded); revert to full default (loses screening speed).
**Rationale**: minimal diff, reversible via `--planner-mode compat`, only downgrades unproven strategies.

**Behavior matrix (after guard):**

| planner_mode | validation_status | actor_plan | executed | change? |
|---|---|---|---|---|
| COMPAT | any | None | full | no |
| STRICT | BLOCKED | (exits :969) | no run | no |
| STRICT | VALIDATED | plan | dependency | no |
| WARN | VALIDATED | plan | dependency | no |
| WARN | WARNING | None | full | **YES (was dependency)** |

Only WARN+WARNING flips — the intended conservative fallback. (STRICT can never be WARNING: `validation_status` returns BLOCKED for unsupported under STRICT.)

### Decision: metadata reflects the actual executed plan
**Choice**: extend `_resolve_actor_plan_metadata(...)` to receive `plan`, `planner_mode`, and `dependency_plan_active`; set `runtime_plan = "dependency" if dependency_plan_active else "full_canonical"`, `plan_source` accordingly, and surface the gating `validation_status`/`planner_mode`. Keep the advisory dep-plan + experimental annotations.
**Alternatives considered**: recompute the gating decision inside the metadata fn (risks drift from :1314).
**Rationale**: pass the same boolean used at :1314 → audit can never disagree with execution. Annotation-only, zero executed-value change.

### Decision: parity test runs the PRODUCTION BacktestEngine path
**Choice**: new helper `_run_engine_for_plan(strategy, actor_plan, day, max_ticks)` builds via `build_raw_actors_and_strategy(actor_plan=...)` + `BacktestEngine.add_actor/add_strategy` + `engine.run(streaming=True)`, then extracts trades from `strat._sim.trade_history` (compat exec mode) → `to_dict()`. Reuse `_normalize_trade`, `_agg_metrics`, `assert_plan_parity`.
**Alternatives considered**: trust the existing compat-path matrix (`build_registry_and_actors` + `run_replay_loop`).
**Rationale**: see Decision 4 — the kernel lifecycle is untested by the compat path.

### Decision: equivalence claim is only PARTIALLY proven by the compat path (finding 4b)
**Finding**: the actor FILTER is byte-identical between paths — both build the same 19 factories in `FULL_ACTOR_ORDER` and select by class-name subset (`_include`). So plan-vs-full cannot diverge on *which* actors run. BUT the compat path exercises `run_replay_loop` (manual `register_base`/seed + manual dispatch); the production path lets `BacktestEngine` own lifecycle, subscriptions, and `on_start()`. A plan-dependent divergence under the real kernel (subscription ordering, message-bus cross-reads when an actor is absent) is *possible in principle* and currently UNTESTED. The new test guards exactly this.
**Rationale**: documents what the gate must catch so the test is not a redundant copy of the matrix.

## Data Flow

    plan_for_strategies(...) ─▶ plan (validation_status)
                                  │
              dependency_plan_active = (mode != COMPAT and status == VALIDATED)
                 │                                   │
                 ▼                                   ▼
    build_raw_actors_and_strategy            _resolve_actor_plan_metadata
      (actor_plan = plan | None)               (runtime_plan = dependency | full_canonical)
                 │                                   │
            engine.run() ───▶ strat._sim.trade_history ───▶ metrics.json

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `scripts/run_backtest_nautilus.py` :1314 | Modify | VALIDATED guard via `dependency_plan_active` |
| `scripts/run_backtest_nautilus.py` `_resolve_actor_plan_metadata()` ~845-912 + 3 call sites (1140/1233/1582) | Modify | Report actual plan; pass `plan`/`planner_mode`/`dependency_plan_active` |
| `backend_nautilus/tests/test_actor_planner_parity.py` | Modify | Add `_run_engine_for_plan` + PR smoke (`signal_parity`) + `@slow` engine-path matrix |
| `scripts/run_fidelity_gates.py` `PR_DESELECT_ARGS` | Modify | Deselect the new `@slow` engine-path matrix by node id |
| `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`, `docs/FIDELITY_GATES_STATUS.md` | Modify | Reduced=default for VALIDATED, full fallback for WARNING |

## Interfaces / Contracts

```python
# single source of truth in run()
dependency_plan_active = (
    planner_mode != PlannerMode.COMPAT and plan.validation_status == "VALIDATED"
)
actor_plan = plan if dependency_plan_active else None

def _resolve_actor_plan_metadata(
    strategies_dir, strategy_name, *,
    plan, planner_mode, dependency_plan_active,
) -> dict: ...
```

## Testing Strategy

| Layer | What | Approach |
|---|---|---|
| Unit | guard boolean truth-table; metadata `runtime_plan` value per branch | fast, no replay; assert dependency vs full_canonical |
| Integration (PR) | engine-path dep==full, bounded `--max-ticks` | `signal_parity` marker, runs in PR gate |
| Integration (nightly) | engine-path dep==full, full-day, in-scope strategies | `@slow`, deselected from PR by node id |
| Regression | determinism + parity + wall-clock gates | unchanged; re-run to confirm VALIDATED unaffected |

## Migration / Rollout

No data migration. Reversible: revert the :1314 commit, or run `--planner-mode compat`. Docs/metadata are non-executing and independently revertible.

## Open Questions

- [ ] None blocking. Coverage stays 1 day / 4 strategies (proposal non-goal); state honestly in docs.

## Review Workload Forecast

1-line guard + metadata refactor (~30 LOC) + 2 tests (~80 LOC) + 1 deselect line + docs (~40 LOC). Estimated < 200 changed lines. `400-line budget risk: Low`. Single PR. No chaining needed.
