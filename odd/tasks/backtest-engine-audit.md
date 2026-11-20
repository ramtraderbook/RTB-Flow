# Backtest engine audit — green scope (Phase 0 + 1 + 3 + T06)

Read-only audit/evidence additions to the Nautilus backtester derived from
`docs/RTB_FLOW_PLAN_MEJORAS_MOTOR_BACKTEST_V1.md` (owner copy on Desktop checkout).
Branch `feat/backtest-engine-audit`, worktree `orca/workspaces/RTB-Flow-v1.0/backtest-audit`.

## Specs

- S1 Isolation: "trabajar en una rama o worktree para no interferir con los otros trabajos de otros agentes".
- S2 Cache safety (owner): "mira si nos afecta la data cacheada". Authorized scope is the zero-cache-impact set: the Cribado `code_hash` measured before work (`0e6566fcee0db35d`) MUST be identical after every commit. No edits to `_HASHED_INDICATOR_DIRS` / `_HASHED_SPECIFIC_FILES` files, `backend_nautilus/backtest/cache.py`, nor new fields on `BacktestConfig`.
- S3 No economic change: plan §4 Fase 3 "mismo baseline económico cuando modo nuevo está desactivado". `metrics.json`/`trades.json`/`equity.json` of fixture replays (native bracket and `--legacy-bar-exits`) normalized-hash identical before and after.
- S4 Phase 0 baseline: plan "Congelar SHA de commit, versiones Python/Nautilus, configuraciones, hashes de YAML, datos y economía" and "Guardar resultados normalizados y hashes de `metrics/trades/equity/ledger` excluyendo campos volátiles (`run_id`, tiempo de generación, ruta temporal). Si no se pueden ejecutar en el entorno, marcar `NOT_RUN`, **no `PASS`**." Outputs: `baseline_manifest.json`, `baseline_hashes.json`, `execution_mode_matrix.md`, `tests_run.json` under `docs/backtest_audit/`.
- S5 Phase 1 tape integrity auditor (new files only: `backend_nautilus/audit/`, `scripts/audit_backtest_inputs.py`, tests). Plan rules: "Entradas: directorio/parquets y rango **explícitos**, sin acceso externo ni descarga de datos"; "Validar columnas obligatorias por feed, NaN/Inf, precio/cantidad, timestamps, orden estable para iguales timestamps, duplicados, IDs y salto de continuidad de L2"; "Para L2: antes de snapshot válido o tras `pu != prev.u` (cuando aplica), estado `INVALID_GAP`; después de checkpoint válido pasa a `VALID`. **No** rellenar libro con cero, interpolar niveles ni saltar gaps sin declararlo."; "Si no, `quote_source=synthetic_from_aggTrades`, `spread_observed=false`."; publish "`data_quality.json` y `source_manifest.json`". Tests: "fixture correcto; timestamp repetido con orden conservado; doble ID; cantidad negativa; gap de libro; corte antes de snapshot; recuperación tras nuevo checkpoint; período sin L2; dos runs byte-exact." Acceptance: "informes idénticos y fail-closed en evidencia inválida; outputs de backtest intactos." Not wired into `DataLoader`/runner.
- S6 Phase 3 sidecar `execution_evidence.json` written next to `metrics.json` by `scripts/run_backtest_nautilus.py` (builder in `backend_nautilus/audit/`). Plan: distinguish "`execution_mode`, `exit_model`, `quote_source`, `fill_model`, `spread_source`, `latency_source`, `data_coverage`, `raw_pnl`, `haircut_pnl`, `maker/taker`, `funding_coverage`"; "Si algún dato falta, campo `UNKNOWN/UNAVAILABLE`, no número supuesto"; "ningún reporte llama spread observado a un spread cero sintético"; "`promotion_authority=false`". Must not alter metrics/trades/equity (S3).
- S7 T06: plan "Replay continuo vs con checkpoint intermedio (sin gap) → Mismo estado final y hash de niveles/eventos relevantes". Test-only.

## Tasks

| ID | Specs | Route | Commit |
|---|---|---|---|
| T1 | S1,S2,S3,S4 | inline | 0e7f6a05 |
| T2 | S2,S5 | worker + parent fixes | 730cf921 |
| T3 | S2,S3,S6 | worker + parent fix | 4f8dc3a6 |
| T4 | S2,S7 | inline | 46c5f8a0 |
| T5 | S2,S3 | inline (final hash + baseline re-check) | verification only |

## Log

- L1 (user, verbatim): "te voy a compartir un documento apra que lo interpetes y veas que nos conviene aplicar para mejorar el backster sin corromperlo o sobre optimisarlo... mira si nos afecta la data cacheada y si nos afecta si vale la pena hacerlo y perder esos dias de data cacheada.... o separa lo que nos conviene y afecta y noa efecta la data cacheada.... C:\Users\Administrator\Desktop\RTB-Flow-v1.0\docs RTB_FLOW_PLAN_MEJORAS_MOTOR_BACKTEST_V1   . trbajar en una rama o worktree para no interferir con los otros trabajos de otros agentes.. empeiza con el analisis y con mi autorizacion empieza"
- L2 (user decision): selected "Recomendado: Fase 0 + 1 + 3 + test T06".
- L3 Evidence: existing `scripts/compare_fills_vs_backtest.py` already covers Phase 2 harness; no real `fills.jsonl` exists → Phase 2 deferred. Phase 4/5/6 deferred. Local cache dir holds only `cache_build_report.json` (39 days 2026-07-25..09-01), no day artifacts.
- L4 Baseline `code_hash` at 210ae0e1: `0e6566fcee0db35d`.
- L5 Final evidence: code_hash `0e6566fcee0db35d` unchanged; `backtest_audit_baseline.py --compare` IDENTICAL for both variants; 51 tests passed (determinism, paper parity, L2 translation/determinism, T06, sidecar, auditor). Real-data sanity: aggTrades 2026-10-26 PASS (1,223,983 rows, 0 anomalies); L2 2026-11-18 0 pu gaps, 826,713 diffs applied, 692 ms before first checkpoint; aggTrades 2026-11-18 not downloaded → UNKNOWN (exit 3), as designed.
- L6 Slice boundary: 4 commits, ~1062 authored lines, past the ~400-line slice; publish as chained PRs per commit (T1/T2/T3/T4) if split.
- L7 (user): "ñanza los rjns necesarios de la skill dia del juicio. luego invesrifa a profundidad la fase 5 y el tema de los preads..... si tenemosnjn cuello de botell y es el tiempo de backtesting de replay... que tiempo demoras un backtesting con 300 dias de data"
- L8 Judgment Day on PR #272 (210ae0e1..1de6e87d): 2 blind judges, 14 severe rows frozen (ledger 16eb8700...), round 1 fixed 8, round 2 (ledger 8cb572ef...) verified the remaining 6 -> JUDGMENT: APPROVED. WARNING rows informational (compat-lane quotes/latency labels, funding coverage, stale sidecar in reused dirs, L2 audit memory).
- L9 Post-JD correction with real data + Binance docs: USD-M futures continuity is pu == previous u (U == previous u + 1 is the Spot rule) and events with u <= snapshot lastUpdateId are dropped. Auditor now follows that; real L2 2026-11-18: 843,376 diffs applied, 6 dropped as folded, 5 real pu gaps (FAIL, honest). Production raw-L2 lane (l2_manifest.iter_continuous_bound_cycles) applies the Spot rule and has no folded-event drop: it would reject 841,404 of those diffs (reported as replay_lane_rejects) -> separate defect of the EXPERIMENTAL nautilus_l2_fill lane, not fixed here.
- L10 Baseline: gate_metadata/gate_status are environmental (copied from the last run_fidelity_gates.py report) and are now excluded; trades/equity hashes unchanged from the original baseline.

