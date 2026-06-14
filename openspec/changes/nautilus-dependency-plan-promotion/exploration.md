# Exploration: Dependency Actor Plan Promotion — formalize + secure the live default

> Change: `nautilus-dependency-plan-promotion` | Phase: explore | Store: hybrid
> Engram: `sdd/nautilus-dependency-plan-promotion/explore`
> Decision (owner): **Approach B — formalize + secure** the already-live reduced-plan default.

## Key correction vs first-pass notes
The dependency-plan selection is **NOT uncommitted**. `scripts/run_backtest_nautilus.py:1314`
`actor_plan=plan if planner_mode != PlannerMode.COMPAT else None` is **committed since
2026-06-01** (commit `59a9c24`, "feat(nautilus): add streaming backtest audit trail"),
and `--planner-mode` defaults to **`warn`** (line 201). Therefore the **dependency/reduced
actor plan has been the EXECUTION DEFAULT for ~2 weeks** — the docs' "full plan is the
canonical default" claim is stale/wrong. This change formalizes, guards, and verifies the
live behavior; it does not introduce promotion from scratch.

## Current state
- Plan selection: `planner_mode = PlannerMode(args.planner_mode)` (default `warn`);
  `plan = plan_for_strategies(..., planner_mode=planner_mode)`. At line 1314 the dep-plan is
  passed to `build_raw_actors_and_strategy(actor_plan=...)` for any non-COMPAT mode.
- Seam (`engine_runner.build_raw_actors_and_strategy`): builds all 19 actors, then FILTERS to
  `set(actor_plan.actors)` via an `_include()` closure; `actor_plan=None` → all 19. Actors are
  built plan-independently — only filtered (design finding 4b: subset path cannot diverge on
  intervals/seed today).
- `validation_status`: `VALIDATED` (all referenced indicators have known actors) / `WARNING`
  (liq_*/depth referenced → those have no actor; plan stays reduced) / `BLOCKED` (strict mode).
- Parity proof (criterion 4 nightly matrix, 2026-06-13): dep-plan == full-plan BYTE-EXACT
  (per-trade + aggregate metrics), 4/4 cells, full-day, strategies diagnostic_vwap_tap /
  trapped_squeeze_long / vpoc_4h_breakout_long / VAH position, day 2026-03-10. The matrix used
  the LEGACY compat path (build_registry_and_actors + filter + run_replay_loop).

## Gaps (what makes the live default not yet trustworthy/honest)
1. **No guard**: WARNING strategies (liq_*/depth, unported actors) also run the reduced plan by
   default. They are unproven and should fall back to the FULL plan.
2. **BacktestEngine-path parity untested**: the proof used the compat/legacy path, not the
   production `build_raw_actors_and_strategy` + `engine.run()` path. Equivalent by construction,
   not directly tested.
3. **Misleading metadata**: `_resolve_actor_plan_metadata()` (~line 885) always reports
   `runtime_plan = "full_canonical"` even when the reduced plan executes → metrics.json audit lies.
4. **Docs wrong**: roadmap/completion-plan say full is the default; reality is reduced (warn).
5. **Coverage thin**: parity proven for 1 day / 4 strategies only.

## Chosen approach — B (formalize + secure)
1. **VALIDATED guard** at line 1314: pass the dep-plan only when
   `planner_mode != COMPAT AND plan.validation_status == "VALIDATED"`; otherwise `actor_plan=None`
   (full plan). → WARNING/unproven strategies fall back to the full plan automatically;
   reversible via `--planner-mode compat`.
2. **BacktestEngine-path parity test**: dep vs full via `build_raw_actors_and_strategy` +
   `engine.run()` for the proven strategies; assert byte-exact trades + aggregate metrics.
   `@pytest.mark.slow`/nightly for full-day (deselected from PR) + optionally a bounded smoke for PR.
3. **Metadata fix**: `_resolve_actor_plan_metadata()` reports the ACTUAL runtime plan
   (`dependency` vs `full_canonical`) + the validation_status that gated it.
4. **Docs**: correct roadmap + FIDELITY_GATES_STATUS to state the reduced plan is the default for
   VALIDATED strategies, full fallback for WARNING; the nightly matrix is the regression gate.

Rejected: (A) commit-as-is without VALIDATED guard (leaves WARNING strategies unguarded);
(C) revert to full default (the owner chose to keep the live speed benefit, secured).

## Risks
1. The BacktestEngine-path parity test is the BLOCKING gate — must pass before this is "safe".
2. VALIDATED guard changes behavior for WARNING strategies (they revert to full plan) — this is a
   deliberate, conservative correction; verify no VALIDATED strategy is accidentally downgraded.
3. Multi-day coverage stays 1 day — promotion is honest about this (nightly matrix expands as
   fixtures are added); do not over-claim.
4. Metadata change must not alter any executed value — annotation only.
5. Determinism + parity + wall-clock gates must still pass after the guard.

## Pointers
- `scripts/run_backtest_nautilus.py` — line 1314 (guard), `_resolve_actor_plan_metadata()` ~845-912.
- `backend_nautilus/backtest/actor_planner.py` — `plan_for_strategies`, `validation_status`.
- `backend_nautilus/backtest/engine_runner.py` — `build_raw_actors_and_strategy(actor_plan=...)`.
- `backend_nautilus/tests/test_actor_planner_parity.py` — add BacktestEngine-path parity test.
- `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`, `docs/FIDELITY_GATES_STATUS.md`.

**Next**: sdd-propose.
