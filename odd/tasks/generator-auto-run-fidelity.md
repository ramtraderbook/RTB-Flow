# Generator AUTO — make real AUTO runs display faithfully

A real AUTO run launched from the Lab UI is stored and displayed as a manual backtest. Fix the backend label and the AUTO screens.
Branch `feat/generator-auto-run-fidelity`, worktree `.worktrees/generator-auto-fidelity` (base `f38913ef`). Backend + frontend; Lab (`D:/RTB-Flow`, `scripts/lab_supervisor.py`) restarts after merge, only with no active run.

## Specs

- **S1** — «has prueba rapidas en auto,para que tengas data que evaluar... podemos hacer la prueba por qui?» → owner then chose «Corregir frontend y backend: Etiquetar AUTO como auto en el backend y corregir las pantallas; reinicio el Lab al final, sin corridas activas.»
- **S2** (backend label) — Run `gen_1797202612593745300`, launched with `POST /api/generator/run` body `{"mode":"auto", "combinator":{…,"max_strategies":10}, "date_from":"2026-09-01","date_to":"2026-09-30", …}`, is persisted with `mode="manual"` and `run_type="manual"` (`GET /api/generator/runs`). AUTO runs must be persisted and reported as AUTO; existing MANUAL runs must keep `manual`.
- **S3** (history) — Historial «AUTO» tab shows «Sin runs registrados aun» for that run; the «Todos» row reads «gen_1797202612593745300 Modo: MANUAL | 0/10 pasaron · aprox. MANUAL … Completada». AUTO runs must appear under AUTO and be labelled AUTO, including runs already stored with the wrong label when the frontend can identify them reliably from received fields (e.g. `run_id` prefix `gen_` + combinator config) — never by guessing.
- **S4** (live after completion) — Opening that run from Historial, En vivo shows «BACKTEST MANUAL · DETENIDO · Carril: manual · Transcurrido: 0s · Run detenido manualmente · 1 TOTAL / 0 TESTEADAS / 0 PASARON / 0 FALLARON», while the API says `status:"completed"`, `total_tested:10`, `total_passed:0`, `total_failed:10`, `elapsed_seconds:87.29`. En vivo must show the run's real state and counts from its own record.
- **S5** (live during the run) — AUTO En vivo shows the raw badge «IN_PROGRESS»; it must use the shared Spanish status labels (`frontend/src/components/generator/runStatus.ts`).
- **S6** (zero-trade metrics) — AUTO Resultados lists 10 SCREENING strategies with 0 trades and shows «PF 0,00 · WR 0,0% · MaxDD 0,0% · RET/DD 0,00 · STAG 100,0% · FITNESS 0,000». Metrics that are undefined without trades must render as «—» (with an accessible explanation such as «sin trades»), not as measured zeros; real zeros stay zeros.
- **S7** (AUTO results style) — The AUTO results table still uses the old tiny monospace style while LLM results use the Neural table (readable text, sticky identity/actions). Align AUTO results with the LLM table style without losing columns, actions (View, YAML, Save, Trades, Validate fresh), VALIDAR TOP N or the save gate.

## Tasks

| ID | Specs | Route | Commit |
|---|---|---|---|
| T1 | S2 | Backend: persist and report AUTO runs as AUTO (generator routes/storage), with pytest | 9dcd1339, 40d634df |
| T2 | S3, S4, S5 | Frontend: History AUTO classification, AUTO live view from the run's own record, shared status labels | 82f764bc, a8dcd543 |
| T3 | S6, S7 | Frontend: AUTO results zero-trade metrics and Neural table style | 14d58818, a8dcd543 |
| T4 | S1 | Real AUTO rerun in Lab after merge + restart, browser check, merge | — |

## Log

- **L1** (owner, verbatim): «has prueba rapidas en auto,para que tengas data que evaluar... podemos hacer la prueba por qui?»
- **L2** (owner decision): «Corregir frontend y backend».
- **L3** (evidence, parent): Engram «AUTO generator run evaluated with real data (gen_1797202612593745300)». POST body verified correct. `backend/api/generator_routes.py` `start_run` at :1388, mode branch :1424, watcher run_type literal comment at :2069. All 10 strategies produced 0 trades in the 2026-09 window — a data/strategy question, out of scope here.
- **L4** (rules): Backend change must not touch the Cribado cache hashed surface (CLAUDE.md list) nor alter screening/metrics; label/classification only. Run backend tests with the project venv. Writers must first check `git rev-parse --show-toplevel` = `D:/RTB-Flow/.worktrees/generator-auto-fidelity`.
- **L5** (evidence): Risk: item 3 (shared run-creation storage helper; DetailPanel shared with LLM). Root cause: the storage helper hard-coded mode/run_type to `manual`. First independent verification (9dcd1339) blocked on the manual `POST /run` contract (id prefix and progress type changed), combinator-only manual rows classified as AUTO, Replay receipt PF `0,00` with zero trades and null trades rendered as 0. Fixed in a8dcd543 and 40d634df; recheck: all S2–S7 met, manual `/run` payloads byte-identical to base except additive `launch_mode`, LLM DetailPanel DOM hashes unchanged; verifier probes committed (`test_auto_launch_contract.py`, `AutoFidelity.verifier/legacy-manual.test.tsx`). Suites: frontend 215 files / 1821 tests; backend generator 1524; root `tests/` 1522 passed, 1 skipped. No build.
