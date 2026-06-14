# Proposal: Dependency Actor Plan Promotion — formalize + secure the live default

## Intent

The dependency/reduced actor plan has been the Nautilus backtest EXECUTION DEFAULT since 2026-06-01 (`run_backtest_nautilus.py:1314`, committed `59a9c24`; `--planner-mode` defaults to `warn`). The docs still claim the full 19-actor plan is canonical — stale and wrong. Today the live default is (a) undocumented, (b) partially unverified on the production `BacktestEngine` path, (c) reported dishonestly in `metrics.json` (`runtime_plan` always says `full_canonical`), and (d) unguarded for WARNING strategies (`liq_*`/depth) that run reduced despite being unproven. This change makes the live default honest, safe, and conservative without giving up its screening speed benefit.

## Scope

### In Scope
- **VALIDATED guard** (`:1314`): pass dep-plan only when `planner_mode != COMPAT AND plan.validation_status == "VALIDATED"`; else `actor_plan=None` (full). WARNING/unproven → full fallback. Reversible via `--planner-mode compat`.
- **BacktestEngine-path parity test**: dep vs full via `build_raw_actors_and_strategy` + `engine.run()` for proven strategies; assert byte-exact per-trade + aggregate metrics. `@slow`/nightly full-day (deselected from PR) + optional bounded (`--max-ticks`) smoke for the PR gate.
- **Metadata fix**: `_resolve_actor_plan_metadata()` reports the ACTUAL runtime plan (`dependency` vs `full_canonical`) + gating `validation_status`. Annotation only.
- **Docs**: correct roadmap + `FIDELITY_GATES_STATUS` — reduced is default for VALIDATED, full fallback for WARNING; nightly matrix is the regression gate.

### Out of Scope
- Multi-day / multi-strategy parity over-claim (coverage stays 1 day / 4 strategies).
- Porting `liq_*`/depth L2 actors.
- Performance optimization of indicator compute.
- Any change to executed values beyond the guard's full-plan fallback for WARNING.

## Capabilities

### New Capabilities
- None

### Modified Capabilities
- `actor-planner-parity`: dep-plan promoted to default for VALIDATED (full no longer "canonical default"); add VALIDATED guard requirement + BacktestEngine-path parity requirement.
- `nautilus-native-metrics`: `runtime_plan` metadata MUST reflect the actual executed plan + gating status, not a constant.

## Approach

Approach B (owner-chosen): formalize + secure the already-live default. One-line guard at `:1314`, one parity test on the production engine path, metadata honesty fix, doc correction. Behavior change is intentional and conservative: WARNING strategies revert to full.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `scripts/run_backtest_nautilus.py:1314` | Modified | VALIDATED guard |
| `scripts/run_backtest_nautilus.py` `_resolve_actor_plan_metadata()` ~845-912 | Modified | Report actual runtime plan |
| `backend_nautilus/tests/test_actor_planner_parity.py` | Modified | BacktestEngine-path parity test |
| `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`, `docs/FIDELITY_GATES_STATUS.md` | Modified | Correct default-plan claims |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| BacktestEngine-path parity is the blocking gate | High | Must be green before merge; bounded smoke in PR, full-day nightly |
| WARNING strategies revert to full (behavior change) | Med | Deliberate/conservative; verify no VALIDATED strategy is downgraded |
| 1-day / 4-strategy coverage only | Med | State honestly in docs; matrix expands as fixtures land |
| Metadata change alters executed value | Low | Annotation-only; determinism/parity gates re-run |

## Rollback Plan

Revert the `:1314` guard commit, or run `--planner-mode compat` to force the full plan. Metadata/docs changes are non-executing and independently revertible.

## Dependencies

- Nightly parity matrix all-pass (met for 2026-03-10, criterion 4).
- `.venv-nautilus` for slow parity runs.

## Success Criteria

- [ ] VALIDATED guard in place; WARNING strategies verified to fall back to full plan.
- [ ] BacktestEngine-path parity test green (byte-exact) for proven strategies.
- [ ] `metrics.json` `runtime_plan` reflects the actual executed plan + validation_status.
- [ ] Determinism + parity + wall-clock gates still pass.
- [ ] Docs corrected (reduced default for VALIDATED, full fallback for WARNING).
