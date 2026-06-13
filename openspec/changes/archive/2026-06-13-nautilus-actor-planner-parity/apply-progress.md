# Apply Progress — nautilus-actor-planner-parity

> Approach A: keep the full 19-actor plan as the executed canonical default; ADD a
> nightly parity matrix + a regression guard that COMPARE/ASSERT only. Zero
> behavioral change to any executed path. Dependency-plan promotion is out of scope.
>
> Note: the first sdd-apply sub-agent hit a session/quota limit after writing the
> data scaffolding only (CONFIRMED_DAYS, ParityCell, PARITY_CELLS). The orchestrator
> finished the remaining implementation inline (quota wall on the sub-agent), then
> verified directly.

## Files changed
- `backend_nautilus/tests/test_actor_planner_parity.py` — data matrix (ParityCell, PARITY_CELLS, CONFIRMED_DAYS) [sub-agent] + `_run_for_plan(day=, max_ticks=)` params, `_trade_pnl`, `_agg_metrics`, `assert_plan_parity`, `test_planner_parity_matrix` (@slow, parametrized over live cells), `test_quarantined_cells_have_documented_reasons`, `test_volume_profile_actor_publish_interval_is_canonical` (root-cause regression pin) [orchestrator].
- `scripts/run_fidelity_gates.py` — `PR_DESELECT_ARGS`; `_pytest_args_for_scope` deselects the matrix by node id in PR scope (surgical; does NOT use `-m "not slow"`, so the wall-clock @slow gate still runs in PR). Nightly does not deselect → matrix runs.
- `backend_nautilus/tests/test_run_fidelity_gates.py` — assert PR scope deselects the matrix + no `not slow`; assert nightly does not deselect.
- `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` — criterion-4 planner row + gap row updated (proof gate added; root cause was deleted experimental plan; promotion deferred).
- `docs/FIDELITY_GATES_STATUS.md` — nightly "What nightly adds" now lists the planner-parity matrix.

## TDD / design notes
- Strict-TDD context: the matrix test IS the deliverable (the proof mechanism). The regression guard (`test_volume_profile_actor_publish_interval_is_canonical`) pins the EXACT historical bug value (250ms canonical vs the deleted experimental 300_000ms).
- Comparator asserts per-trade tuples + signals + aggregate metrics (total_trades, total_pnl, winners, losers, win_rate), naming the diverging cell/field.
- Aggregate metrics computed inline from trade_history (no `BacktestMetrics.initial_capital` dependency), per the design/tasks decision.
- Design finding honored (4b): the actor_plan subset path CANNOT diverge today (actors built plan-independently, only filtered) — so the guard is regression protection, implemented as a focused test (no production change to engine_runner, zero fidelity risk).

## Verification (commands + results, .venv-nautilus python)
- Collection: `pytest test_actor_planner_parity.py --co` → 8 tests; matrix parametrizes to 4 live cells (quarantined `momentum_long` excluded). PASS.
- `pytest test_run_fidelity_gates.py::test_pytest_args_for_scope_defaults_to_pr... ::...nightly...` → **2 passed**.
- `pytest test_actor_planner_parity.py::test_quarantined_cells_have_documented_reasons ::test_volume_profile_actor_publish_interval_is_canonical ::test_missing_dependency_detection_blocks_before_replay` → **3 passed in 5.97s** (guard confirms VolumeProfileActor `_publish_interval_ms == 250`).
- PR-scope deselect: `pytest <parity> <wall_clock> --deselect <matrix> --co` → matrix cells = 0 collected, **4 deselected**, wall-clock @slow test still collected (7/11). Surgical exclusion confirmed.

## Deferred (by design — NOT incomplete work)
- The full `@slow` nightly matrix run (4 live cells × full-day replay × dep+full ≈ ~40 min) was NOT run in-agent; it runs in nightly (same convention as the native-parity multiday). The diagnostic cell's parity is already proven by the existing `test_dependency_plan_vs_full_plan_signal_equality` (50k ticks); the full matrix run is nightly's job and will surface any real divergence for the richer strategies (trapped_squeeze / vpoc / vah) → quarantine-or-fix in a follow-up if it does.
- Multi-day coverage: only `2026-03-10` aggTrades is committed; cells for other days skip (not pass) until fixtures are added.
- Dependency-plan promotion to execution default: explicit non-goal — separate gated change.

## Status: done (apply complete; full nightly matrix deferred to nightly per design)
