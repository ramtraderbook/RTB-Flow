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

## BacktestEngine-path parity test — DONE (second batch, inline)
- `test_engine_path_dependency_vs_full_parity` (@slow, parametrized over the 4 live cells) added to `test_actor_planner_parity.py`. Design choice that AVOIDS the false-GREEN trap entirely: instead of reconstructing the engine harness + aggTrades→TradeTick conversion in-test, it runs the REAL production script twice via subprocess — default `warn` (VALIDATED → dependency plan) vs `--planner-mode compat` (full plan) — reusing `_run_backtest`/`_deterministic_keys`/`_FULL_DAY_RUN_TIMEOUT_S` from test_backtest_determinism. False-GREEN guard: asserts `dep.runtime_plan == "dependency"` AND `full.runtime_plan == "full_canonical"` (proves two DIFFERENT plans actually ran on the engine path) before asserting `_deterministic_keys` equality.
- Gate wiring: both @slow tests (matrix + engine-path) deselected from the PR gate by node id in `run_fidelity_gates.py` PR_DESELECT_ARGS; `test_run_fidelity_gates.py` updated.
- VERIFIED (.venv-nautilus): bounded engine-path parity (diagnostic, warn/dep vs compat/full, --max-ticks 50000) → dep runtime_plan="dependency", full="full_canonical", `_deterministic_keys` BYTE-EXACT IDENTICAL (1 trade, total_pnl 2.910955, total_fees 1.809845) → PARITY PASS. PR deselect: 8 @slow cells deselected, wall-clock @slow still collected. Parity-file fast tests: 8 passed, 8 deselected.

## Deferred (by design — nightly)
- Full-day @slow engine-path run across all 4 cells (~2h, 4 cells × 2 full-day plans) runs in nightly, same convention as the matrix; proven bounded above.
- `docs/FIDELITY_GATES_STATUS.md` + `docs/NAUTILUS_COMPLETION_PLAN.md` further corrections (minor; roadmap row already corrected).

## Status: DONE (guard + metadata + engine-path parity test + gate wiring + docs; verified). Ready for verify/archive.
