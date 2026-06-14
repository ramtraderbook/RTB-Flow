# Archive Report — nautilus-dependency-plan-promotion

**Change**: nautilus-dependency-plan-promotion (Approach B — formalize + secure the already-live reduced-plan default)
**Archived**: 2026-06-13
**Verdict**: DONE / verified (no CRITICAL). Closed inline (engram MCP disconnected; sdd-apply sub-agent hit quota walls — orchestrator implemented + verified directly).

## Scope delivered
The reduced/dependency actor plan had been the EXECUTION DEFAULT since 2026-06-01 (`--planner-mode warn`, committed 59a9c24), while docs claimed "full plan is canonical default" and metadata always reported `runtime_plan="full_canonical"`. This change formalized, guarded, and proved it:

1. **VALIDATED guard** (`scripts/run_backtest_nautilus.py`): `dependency_plan_active = (planner_mode != COMPAT and plan.validation_status == "VALIDATED")` drives the engine's actor_plan. WARNING strategies (unmapped liq_*/depth) and `--planner-mode compat` fall back to the FULL 19-actor plan automatically. Reversible. Only executed-value change = WARNING→full fallback (strictly more conservative). [commit 3b3a891]
2. **Honest audit metadata**: `_resolve_actor_plan_metadata` reports `runtime_plan` "dependency" vs "full_canonical" + `validation_status` + `dependency_plan_active`; the same boolean drives guard + metadata so they can't disagree. `plan_source` kept for audit-ref stability. [3b3a891]
3. **BacktestEngine-path parity test** (`test_engine_path_dependency_vs_full_parity`, @slow, 4 cells): runs the REAL production script via subprocess — `warn` (dependency) vs `--planner-mode compat` (full) — asserting byte-exact `_deterministic_keys`. False-GREEN guard: asserts the two runs had different `runtime_plan` before comparing. This closes the gap the in-process matrix left (run_replay_loop vs engine.run kernel lifecycle). [commit 2f7b160]
4. **Gate wiring**: both @slow planner tests (matrix + engine-path) deselected from the PR gate by node id; nightly runs them. [2f7b160]
5. **Docs**: roadmap planner row corrected (reduced plan is the guarded default for VALIDATED; full fallback for WARNING; metadata honest).

## Verified evidence (.venv-nautilus)
- Unit tests (guard logic + metadata honesty): 2 passed.
- End-to-end bounded smoke (diagnostic VALIDATED): metrics `runtime_plan="dependency"`, exit 0, VALIDATED path unchanged.
- **BacktestEngine-path parity (bounded, diagnostic, warn/dep vs compat/full, 50k ticks)**: dep `runtime_plan="dependency"`, full `runtime_plan="full_canonical"`, `_deterministic_keys` BYTE-EXACT IDENTICAL (1 trade, total_pnl 2.910955, total_fees 1.809845) → PARITY PASS.
- PR deselect surgical: 8 @slow cells deselected, wall-clock @slow still collected. Parity-file fast tests: 8 passed.
- CI: "Nautilus Fidelity Gates" green on 3b3a891.

## Specs merged (append-only)
- `openspec/specs/actor-planner-parity/spec.md`: +3 requirements (VALIDATED Execution Guard, BacktestEngine-Path Parity Test, Promotion Gate Closure). 5→8.
- `openspec/specs/fidelity/spec.md`: +4 requirements (Audit Metadata Honesty, Determinism & Parity Gates Unaffected, Documentation Correctness, Non-Goals). 17→21.

## Deferred (by design — nightly)
- Full-day @slow engine-path run across all 4 cells (~2h) runs in nightly, same convention as the matrix; proven bounded above.
- Minor doc corrections in FIDELITY_GATES_STATUS / NAUTILUS_COMPLETION_PLAN.

## Out of scope (explicit non-goals)
- No liq_*/depth actor porting (those strategies stay on the full plan via the guard).
- No compute perf optimization. No result_class changes. No executed-value change beyond WARNING→full.

## Commits
- 3b3a891 feat(nautilus): VALIDATED guard + honest metadata for dependency-plan default
- 2f7b160 test(nautilus): BacktestEngine-path dep-vs-full parity (engine.run kernel lifecycle)
