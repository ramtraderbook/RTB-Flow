# campaign-post-wfo-e2e

Branch `feat/campaign-post-wfo-e2e` in worktree `.worktrees/campaign-post-wfo`.
Two parallel units: (A) a forced Campaign run that gets past WFO on a temp DB copy, in order to exercise the post-WFO stages with real data; (B) a read-only gap review against RTB-MT5's current pipeline.

## Specs

- S1 (user, verbatim from the proposal they accepted): "Probar las etapas posteriores al WFO: como en noviembre con e2etest_trend_long_a, correr una campaña forzada en una copia temporal de la base. Se usaría una estrategia de prueba armada sobre una ventana alcista conocida, nunca una estrategia real. Así se prueban las herramientas con datos reales sin aprobar nada. Son varias horas de cómputo."
- S2 (user, verbatim): "mirar que nos falta adaptar o.implementar o incorporar de pipeline de https://github.com/ramtraderbook/RTB-MT5 desde la ultuma revisión hemos mejorsdo algunas cosas"
- S3 (user, verbatim): "trabaja en worktree"
- S5 (derived from S1, orchestrator, L4): the scenarios and latency evidence producers must be runnable for a minted Campaign candidate whose YAML lives in the Campaign staging directory: `scripts/latency_stress_sweep.py` must accept the strategies directory to load the YAML from (forwarded to its Replay runs), and `scripts/run_scenarios_nautilus.py` must accept where it writes its replay artifacts. Defaults stay unchanged when the new options are not passed.
- S6 (derived from S1 evidence, orchestrator, L7): when the two exit models of a dual Replay or dual WFO disagree, the combined verdict must be the most severe one (FAIL > ENGINE_ERROR > INCONCLUSIVE > PASS), so a genuine FAIL under either model rejects the candidate instead of leaving it retryable.
- S4 (constraints from CLAUDE.md, binding): no edits to the Cribado hashed surface; never touch the production DB `C:/Users/Administrator/Desktop/RTB-Flow-v1.0/rtbflow.db` except copying it; no mainnet, no orders, no paper/testnet sessions; nothing is approved for real use; no app builds.

## Tasks

- T1 — S1, S3, S4 — worker (operational run, evidence only) — commit: pending
- T2 — S2, S3 — worker (read-only review, report in `odd/tasks/rtb-mt5-pipeline-gap.md`) — commit: pending
- T3 — S1, S5 — worker (code: candidate-bound scenario/latency producers) — commit: d9e41f64 (done)
- T4 — S6 — worker (code: dual exit-model verdict uses worst verdict by severity) — commit: pending
- T2 report commit: 8d0dfcfc (done)

## Log

- L1 (2026-12-09, user): "que hacemos: Resolver primero: - Probar las etapas posteriores al WFO: como en noviembre con e2etest_trend_long_a, correr una campaña forzada en una copia temporal de la base. Se usaría una estrategia de prueba armada sobre una ventana alcista conocida, nunca una estrategia real. Así se prueban las herramientas con datos reales sin aprobar nada. Son varias horas de cómputo...... o mirar que nos falta adaptar o.implementar o incorporar de pipeline de https://github.com/ramtraderbook/RTB-MT5 desde la ultuma revisión hemos mejorsdo algunas cosas.... que hacemos primero.... trabaja en worktree"
- L2 (decision, orchestrator): run both in parallel. T1 is mostly background compute; T2 is read-only. If T2 finds pipeline stages worth porting, those come after T1 proves the existing post-WFO tools.
- L3 (context): the November forced run (odd/tasks/campaign-final-open-items.md L15) used e2etest_trend_long_a, IS 2026-08-08..09-03, OOS 09-04..09-18, and reached WFO FAIL (median decay −102% < −40%). To exercise the stages after WFO, this run needs a candidate that passes WFO.
- L4 (evidence, worker mxgnxd2k): `scripts/run_scenarios_nautilus.py:440-461` always writes replay artifacts to `results/scenarios_<run_id>/` even with `--output`; `scripts/latency_stress_sweep.py:55-68,87-114,125-135` resolves the YAML from the fixed repository strategies directory and forwards no `--strategies-dir` to Replay, so it cannot bind a minted staged candidate. Scenarios gate: `backend_nautilus/campaign/gates/analysis_gates.py:670`; latency gate: `:780`. Decision: fix both producers (T3) so the Campaign ladder is operable after WFO. Parent provisioned `data` as a junction to production data (read-only by rule).
- L5 (evidence, parent): T3 done (d9e41f64): `--strategies-dir` on latency_stress_sweep.py, `--work-root` on run_scenarios_nautilus.py; 35 + 47 focused tests green; six tests prove both staged receipts pass the Campaign gates and mismatches return INCONCLUSIVE. Slice boundary: 537 authored lines in 2 commits.
- L6 (evidence, parent): inputs authored under results/e2e-post-wfo/inputs (April 2026 IS, May 1-15 OOS, hindsight-contaminated; RSI pullback long variants a/b/c). DB copied via SQLite backup API; import-yaml/create/approve-parameters exit 0 (config f889850b…). Finding: preflight without `RTB_NATIVE_ENGINE` rejects the Rust-built Cribado cache as stale (expected code_hash 58fcc43c vs cache c8a6bfa8); with the 27-slot selection Lab uses, preflight ok. The CLI runbook does not tell the operator to export that selection: doc gap. WFO thresholds (>=2 profitable folds, median decay > -0.40) are fixed in backend_nautilus/analysis/wfo/report.py, not configurable per campaign.
