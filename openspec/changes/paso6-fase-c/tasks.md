# Tasks: Paso 6 Fase C — Stress Scenarios (fee-shock ×2 + slippage ×5)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~380-420 (4 new modules ~220, CLI ~110, tests ~250, doc ~30 — net additive) |
| 400-line budget risk | Medium |
| Chained PRs recommended | No |
| Suggested split | Single PR |
| Delivery strategy | ask-on-risk |
| Chain strategy | pending |

Decision needed before apply: Yes
Chained PRs recommended: No
Chain strategy: pending
400-line budget risk: Medium

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Full Fase C slice: contracts → report → runner → CLI → doc | PR 1 | Single autonomous PR; all pieces are small and sequentially dependent, no natural split boundary that stays independently mergeable |

If actual diff creeps past ~450 lines during apply, split test files (unit vs integration) into a follow-up PR rather than blocking the core module PR.

## Phase 1: Contracts (Foundation)

- [ ] 1.1 Create `backend_nautilus/analysis/scenarios/__init__.py` (package marker, no logic)
- [ ] 1.2 Create `backend_nautilus/analysis/scenarios/contracts.py`: frozen dataclasses `ScenarioSpec(name, fees_multiplier, slippage_multiplier)`, `ScenarioResult(name, fees_multiplier, slippage_multiplier, baseline_metrics, stressed_metrics, degradation_pct, retention_pct, sign_flipped, passed)`, `ScenarioRunIdentity(strategy, date_from, date_to, capital, leverage, baseline_fees_pct, baseline_slippage_pct)`, `ScenarioReport(schema_version, generated_at, run, scenarios, passed_count, failed_count, promotion_gate, inconclusive)`; `SCHEMA_VERSION = "scenarios/1"`; `class ScenarioError(Exception)`
- [ ] 1.3 In `contracts.py`, cast all numeric fields to native `float`/`int` in `__post_init__` (numpy→python parity with `wfo/contracts.py`)
- [ ] 1.4 Test `backend_nautilus/analysis/scenarios/tests/test_contracts.py`: round-trip `dataclasses.asdict` → `json.dumps(sort_keys=True, default=str)` → confirm no numpy types leak (assert `isinstance(x, (float,int,str,bool,list,dict))` recursively)

## Phase 2: Report (Pure Verdict Logic)

- [ ] 2.1 Create `backend_nautilus/analysis/scenarios/report.py` with named constants `FEE_SHOCK_MULTIPLIER=2.0`, `SLIPPAGE_MULTIPLIER=5.0`, `RETENTION_FLOOR=0.50`, `RETENTION_ROBUST=0.80`
- [ ] 2.2 Implement `_degradation(baseline_pnl, stressed_pnl) -> (degradation_pct, retention_pct, sign_flipped)` using net `total_pnl` per design Key Decision 3
- [ ] 2.3 Implement `_scenario_passed(sign_flipped, retention_pct) -> bool = (not sign_flipped) and (retention_pct >= RETENTION_FLOOR)`
- [ ] 2.4 Implement `build_report(identity, baseline_metrics, scenario_results_raw) -> ScenarioReport`: if baseline has 0 trades or `total_pnl <= 0` → `inconclusive=True`, `promotion_gate="INCONCLUSIVE"`; else compute per-scenario `passed`, then `promotion_gate`: REJECT if any `sign_flipped` or `retention < RETENTION_FLOOR` (includes fail-closed cells); ROBUST if all pass and all `retention >= RETENTION_ROBUST`; else CAUTION
- [ ] 2.5 Serialize via `dataclasses.asdict` + `json.dump(indent=2, sort_keys=True, default=str)` (byte-determinism, mirror `wfo/report.py`)
- [ ] 2.6 Test `tests/test_report_verdict.py`: table-driven cases for ROBUST (all ≥0.80), CAUTION (one in [0.50,0.80)), REJECT-sign-flip, REJECT-below-floor, INCONCLUSIVE (0 trades / baseline ≤0) — spec scenarios "Scenario passes", "fails on sign flip", "fails on insufficient retention", "Non-positive baseline is inconclusive", "All scenarios pass yields ROBUST", "Any hard fail... REJECT", "Partial retention... CAUTION"
- [ ] 2.7 Test `tests/test_report_determinism.py`: identical synthetic inputs → `build_report` called twice → byte-identical JSON output

## Phase 3: Runner (Guarded Rerun)

- [ ] 3.1 Create `backend_nautilus/analysis/scenarios/runner.py` importing `run_segment`, `WfoError` from `backend_nautilus.analysis.wfo.fold_runner` / `wfo.contracts`, and `load_run` from `backend_nautilus.analysis.loader`
- [ ] 3.2 Implement `run_baseline(identity, output_dir) -> SegmentMetrics` calling `run_segment` with baseline `fees_pct`/`slippage_pct` unmodified; output to `results/scenarios_<run_id>/baseline/`
- [ ] 3.3 Implement `run_scenario(spec: ScenarioSpec, identity, output_dir) -> SegmentMetrics` calling `run_segment(..., fees_pct=identity.baseline_fees_pct*spec.fees_multiplier, slippage_pct=identity.baseline_slippage_pct*spec.slippage_multiplier)`; output to `results/scenarios_<run_id>/{fee_shock,slippage_5x}/`
- [ ] 3.4 Wrap both calls: catch `WfoError`, re-raise as `ScenarioError` (explicit `raise ... from e`, never bare `assert`) — run aborts entirely, no partial report
- [ ] 3.5 Implement `run_all_scenarios(identity, specs, output_root) -> tuple[SegmentMetrics, list[ScenarioResult]]` orchestrating baseline + each spec, computing `degradation_pct`/`retention_pct`/`sign_flipped`/`passed` per result via `report._degradation`/`_scenario_passed`
- [ ] 3.6 Define default specs: `ScenarioSpec("fee_shock", fees_multiplier=FEE_SHOCK_MULTIPLIER, slippage_multiplier=1.0)`, `ScenarioSpec("slippage_5x", fees_multiplier=1.0, slippage_multiplier=SLIPPAGE_MULTIPLIER)`
- [ ] 3.7 Test `tests/test_runner_argv_guard.py`: mock ONLY `subprocess.run`; assert every scenario argv includes `--execution-mode nautilus_trade_fill` and `--mode precise`; assert `--use-nautilus-cache` NEVER present; assert `--fees-pct`/`--slippage-pct` equal `base × multiplier` per scenario — spec "Argv guard enforced", "fee/slippage multipliers"
- [ ] 3.8 Test `tests/test_runner_readback_guard.py`: mock `subprocess.run` to write `metrics.json` with `validation_status != "VALIDATED"` (and separately with mismatched strategy/date) → assert `ScenarioError` raised and run aborts before producing any report — spec "Read-back guard rejects stale metrics", "Non-VALIDATED cell surfaced and excluded"
- [ ] 3.9 Test `tests/test_runner_isolation.py`: all subprocess mocks write outputs under `tmp_path`; assert no writes occur under repo `results/`

## Phase 4: CLI Entry Point

- [ ] 4.1 Create `scripts/run_scenarios_nautilus.py` mirroring `run_wfo_nautilus.py`/`latency_stress_sweep.py` argparse: `--strategy --from --to --capital --leverage --slippage-pct --fees-pct --fee-multiplier(default 2.0) --slippage-multiplier(default 5.0) --symbol --data-dir --strategies-dir --seconds-per-day --fixed-overhead-s --timeout-safety --output --dry-run --yes --verbose`
- [ ] 4.2 Implement dry-run estimate: `(N+1) * (fixed_overhead_s + days * seconds_per_day)` where N = number of scenarios (2 default); print plan and estimated wall-time; exit before any subprocess when `--dry-run`
- [ ] 4.3 Implement confirmation gate (skip if `--yes`) before launching real replays
- [ ] 4.4 On completion: call `runner.run_all_scenarios`, then `report.build_report`, write `scenarios.json` (deterministic JSON) and an ASCII `SUMMARY.md` to `--output` dir
- [ ] 4.5 Map exit codes: `ROBUST=0`, `REJECT=1`, arg-parse error=2, `INCONCLUSIVE=3`, `CAUTION=4`
- [ ] 4.6 Test `tests/test_cli_dry_run.py`: `--dry-run` prints plan/estimate, exit 0, no subprocess launched (assert `subprocess.run` not called)
- [ ] 4.7 Test `tests/test_cli_exit_codes.py`: mock full pipeline (runner + report) for each verdict, assert process exit code matches table above; assert arg-parse error path returns 2 without touching subprocess

## Phase 5: Documentation

- [ ] 5.1 Edit `docs/STRATEGY_PROMOTION_WORKFLOW.md`: add `## Step 2c — Stress Scenarios (Finalists Only)` immediately after Step 2b — purpose, run command, exit-code table, verdict rule (2.0×/5.0× multipliers, 50%/80% retention bands), explicit note this is a documented pre-paper check, NOT server-enforced
- [ ] 5.2 Update the ladder ASCII diagram (near line 24) to insert `[2c] STRESS ─── GATE: fee-shock + slippage-×5 (no sign flip, retention ≥ 50%)` after `[2b]`
- [ ] 5.3 Verify no changes made to `generator_routes.py` (`_classify_result`, `save_strategy_to_production`, `record_fresh_promotion`) — grep-confirm zero diff in that file

## Phase 6: Final Verification

- [ ] 6.1 Run full `scenarios` test suite (`pytest backend_nautilus/analysis/scenarios/tests/ -v`) — all green
- [ ] 6.2 Grep-confirm `scenarios/` module imports only `backend_nautilus.analysis.contracts`, `backend_nautilus.analysis.loader`, `backend_nautilus.analysis.wfo.fold_runner`/`wfo.contracts`, and stdlib — no new third-party deps (spec "Restricted imports")
- [ ] 6.3 Confirm zero modifications to `backend_nautilus/analysis/wfo/*` (frozen seam) via `git diff --stat`
- [ ] 6.4 Manual dry-run smoke: `python scripts/run_scenarios_nautilus.py --strategy <existing VALIDATED strategy> --from <date> --to <date> --dry-run` prints plan without launching subprocess
