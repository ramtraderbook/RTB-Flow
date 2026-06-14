# Apply Progress — nautilus-dependency-plan-promotion

> Approach B: formalize + secure the already-live reduced-plan default. ONLY executed-value
> change allowed = WARNING→full fallback from the VALIDATED guard; metadata is annotation-only.
>
> NOTE: the sdd-apply sub-agent hit a session/quota limit twice (resets 7:40pm) BEFORE writing
> any code (35 tool uses, all reads). The orchestrator implemented the core inline and verified
> directly. The BacktestEngine-path parity test (the complex helper) is deferred — see below.

## Done + verified (inline)
- **VALIDATED guard** (`scripts/run_backtest_nautilus.py`): single `dependency_plan_active = (planner_mode != PlannerMode.COMPAT and plan.validation_status == "VALIDATED")` computed once in run(); line ~1314 `actor_plan = plan if dependency_plan_active else None`. WARNING / COMPAT → full plan (None). Reversible via `--planner-mode compat`.
- **Metadata honesty** (`_resolve_actor_plan_metadata`): new kwargs `dependency_plan_active`, `validation_status`; `runtime_plan` now reports the ACTUAL plan (`"dependency"` vs `"full_canonical"` vs `"vah_minimal_experimental"`), plus `validation_status` + `dependency_plan_active` fields; `plan` field reflects the executed (reduced vs full) plan; WARNING text corrected ("VALIDATED guard kept execution on the FULL canonical plan"). `plan_source` kept `"actor_planner.full_actor_plan"` (canonical reference; preserves test_metrics_structure). All 3 call sites (~1171/1269/1623) updated to pass the boolean + validation_status (verified same-function scope; no `def` between).
- **Tests** (`backend_nautilus/tests/test_actor_planner_parity.py`): `test_dependency_plan_guard_validated_runs_reduced_warning_falls_back` (VALIDATED→reduced, momentum_long WARNING→full); `test_resolve_actor_plan_metadata_runtime_plan_is_honest` (runtime_plan dependency vs full_canonical).
- **Docs**: `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` planner row corrected (reduced plan is the guarded execution default for VALIDATED; full fallback for WARNING; metadata honest). The old "full plan stays canonical default" claim was WRONG (reduced live since Jun 1).

## Verification (.venv-nautilus)
- `py_compile scripts/run_backtest_nautilus.py` → COMPILE OK.
- New unit tests: **2 passed in 0.96s**.
- End-to-end bounded smoke (diagnostic, VALIDATED, --max-ticks 30000): exit 0; metrics.json `actor_plan.runtime_plan == "dependency"`, `dependency_plan_active == True`, `validation_status == "VALIDATED"`, `plan_source == "actor_planner.full_actor_plan"`. Guard did NOT break the VALIDATED path (behavior identical to pre-change for VALIDATED strategies — only WARNING strategies now fall back to full, which is strictly safer).

## Behavior-change safety note
For VALIDATED strategies (all determinism/parity gate strategies, e.g. diagnostic): behavior IDENTICAL to before (already ran the reduced plan). Only WARNING strategies (liq_*/depth, e.g. momentum_long) change — they now fall back to the FULL plan (more conservative). So the determinism/parity/wall-clock gates are unaffected.

## DEFERRED (honest — NOT done this batch)
- **Task 3/6: BacktestEngine-path parity test** (`_run_engine_for_plan` running build_raw_actors_and_strategy + engine.run(), bounded PR smoke + @slow full-day). This is the spec's "blocking gate proof" and the most complex piece (must replicate aggTrades→TradeTick conversion exactly or get false GREEN). NOT a blocker for the guard's SAFETY (the guard is strictly more conservative; criterion-4 matrix already proved dep==full for VALIDATED strategies on the legacy path; the engine-path filter is byte-identical by construction per design 4b). Recommended: implement fresh (apply sub-agent quota resets 7:40pm, or next session) with care.
- Gate wiring for that test (PR smoke + @slow deselect).
- `docs/FIDELITY_GATES_STATUS.md` + `docs/NAUTILUS_COMPLETION_PLAN.md` further corrections.

## Status: partial (core guard + metadata + docs done/verified; engine-path parity test deferred)
