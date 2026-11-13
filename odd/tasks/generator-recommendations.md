# generator-recommendations
Implement the owner-accepted recommendations from docs/GENERATOR_COMPARISON.md on feat/generator-screening-gates, baseline 7e1be4729e937052f389b27e9bb161294e6f0bb9. Cache hash surface untouchable; no live services, data/results, deploys or builds.
Delivery: one verified work unit per recommendation, fast-forward to master and feature (no PR, owner policy). Tests: backend pytest, Nautilus tests via the owner-authorized read-only master .venv-nautilus interpreter, frontend Vitest + tsc + eslint.

## Specs

S1. Owner decision, verbatim: "acepto tj recomendaciones 6 → 1 → 4, y después 5 → 3. La 2, solo si usás el prefiltro. La 7 se mantiene siempre." Recommendation 2 is excluded (the financial prefilter is off by default and unused). Recommendation 7 is a standing rule: Cribado never approves and no bar-based engine replaces the fill-level Replay.

S2. (Rec 6) The UI-launched full-window Replay must use the owning run's persisted economics (fees and slippage, together with capital/leverage/window) instead of fixed 0.01% / 0.055%. The association check, tracking identity, Fresh binding and promote/approval gates must use and require those same run economics end-to-end; a mismatch fails closed with a clear reason. Runs without persisted fees/slippage keep today's documented defaults explicitly (recorded in the verdict as defaults, never silently). Docs updated.

S3. (Rec 1) An isolated lookahead/leakage audit tool for a candidate strategy YAML: run a baseline replay and replays with input data after cutoffs T (several deterministic cutoffs) removed; entry signals strictly before each T must be identical, otherwise report the first divergence. CLI + JSON report; never modifies hashed indicator/engine/data-loader files; results are evidence, not proof of absence of leakage. Tests use deterministic synthetic fixtures (a known future-dependent control must be detected; a causal control must pass).

S4. (Rec 4) A per-candidate "search risk" summary (read-only): attempts in the owning run that led to it, linked robustness receipt status (WFO/OOS, DSR, PBO) using the existing receipt contracts/checker, and sample-size warnings. Missing/stale/not-selected evidence is shown as such, never as passed. Shown in the candidate detail UI.

S5. (Rec 5) Cross-run duplicate handling: an exact canonical-YAML duplicate of a strategy already evaluated in another run is marked "duplicate of <run/strategy>" and not re-backtested; a same-thesis diversity-fingerprint match is annotated only (not blocked). The reason is visible in results.

S6. (Rec 3) An experiment registry record per run: reproducible identity from existing persisted data (canonical YAML hashes, request/config hash, model/prompt references, window/economics, artifact hashes and links to Replay/robustness evidence where available; unknown where not), plus a read-only comparison endpoint between runs.

S7. Constraints: no edits to the Cribado hash surface or new BacktestConfig fields; no change to promotion authority beyond S2's economics requirement; Judgment Day and independent verification per the project's usual rules for shared contracts/concurrency.

## Tasks

- [x] T1 — S2 — done (e31f5a0): run economics in UI Replay (frontend util + backtest association/Fresh binding + promote/approval). Route: gentle-ai-worker (parallel with T2).
- [x] T2 — S3 — done: isolated lookahead audit CLI + tests. Route: gentle-ai-worker (parallel with T1).
- [x] T3 — S4 — done: search-risk summary API + candidate detail UI.
- [x] T4 — S5 — done (fe8766e; test fix e042e62): cross-run duplicate detection and visible reason.
- [x] T5 — S6 — done: experiment registry record + comparison endpoint.
- [ ] T6 — S1-S7 — in_progress: seams, independent verification, native assess, delivery.

## Log

L1 (owner, verbatim): "acepto tj recomendaciones 6 → 1 → 4, y después 5 → 3. La 2, solo si usás el prefiltro. La 7 se mantiene" + "siempre." Context: owner first asked "trabaja en pull en tu checkout master y reinicio del supervisor ... Lugo en: analiza las 7 recomendaciones, dxplica.e sin twnto tecnicismo y dime cuales recomiendas segun los objetivos del programa y funcionamiento del mismo"; pull done (orca master checkout 88ff832 -> 7e1be47, no hashed change); restart deferred by owner ("Dejarlo para después") because the live system runs from the out-of-scope Desktop checkout.

L2 (design defaults, parent): explorer mwf71pcf-3e-ko6r mapped seams; none of the five needs the hash surface. Technical defaults chosen (owner delegated): Rec 1 multiple deterministic cutoffs, data after T removed, compare pre-T entries, evidence not proof; Rec 4 attempts counted within the owning run, missing robustness evidence shown as missing; Rec 5 exact canonical-YAML duplicate across runs skips the backtest and is marked, same diversity fingerprint only annotated; Rec 3 records available identity, unknown for missing historical evidence. T1 and T2 have disjoint surfaces and run in parallel; T3-T5 follow in order (shared generator_routes/storage seams).

L3 (T1 Rec 6 done, worker mwf74lzs-3f-q3z3 -> mwf76m1b-3h-mcmn): owner-approved extra surface backend/tests/generator/test_promote_validated_gate.py (fixture now carries run economics; assertions kept). UI launch uses persisted run economics; association, tracking, recovery and Fresh binding carry them; promote fails closed on mismatch and records defaulted fields in the verdict. RED observed for persisted frontend economics, missing promotion economics, maker-fee association mismatch; default-verdict and non-default recovery tests were written after implementation (no RED). Checks: native 166PASS, backend 68PASS + promote gate 12PASS, frontend 45PASS, tsc/eslint 0. T2 Rec 1 (mwf74lzv-3g-gmn8 -> mwf76m1g-3i-cb6c): pure comparison, temp-only clipping with source hash proof, mocked orchestration, CLI exit codes 0/1/2, docs/LOOKAHEAD_AUDIT.md; RED collection errors then 5PASS; --help exit 0. Real smoke on a temp capture copy running (parent).

L4 (Rec 1 real smoke + fix): parent real smoke on a temp copy of the tracked capture failed: exit 2 "data collection was empty" and no report written (synthetic tests had not covered real data). Root cause (worker mwf7efux-3j-est8): cutoffs were spread over the calendar window while the capture covers part of the day, producing empty clipped inputs. Fix: cutoffs derived from the observed aggTrade timestamp range; error runs write report.json with status error. RED 2 failed/4 passed -> 6PASS (incl. a test on a tmp copy of the real capture with source hash check). Real smoke: exit 0, status clean, 2 cutoffs, 1 baseline signal (weak evidence: few signals). Temp dirs cleaned.

L5 (Rec 4 done, worker mwf7hakm-3k-i1zw -> mwf7ih95-3l-idmy): the existing checker validates only Fase C stress receipts (not WFO/OOS, DSR, PBO) and can report a fresh rejected verdict; parent chose option A: Fase C states validated/rejected/stale_or_unbound/missing, WFO/OOS/DSR/PBO shown as missing ("sin evidencia vinculada") absent a demonstrable binding, plus run attempts, sample warnings and Replay approval status; GET /api/generator/strategies/{id}/search-risk read-only. RED (missing service/card/fetch) -> backend 64PASS, frontend 5PASS, tsc/eslint 0; receipt-state and SQLite tests added after GREEN (no separate RED). Advisory: card does not auto-refresh after a Replay completes while open.

L7 (Rec 3 done, worker continuation mwf855a1-3q-te4p): robustness per strategy reuses search_risk classification (no invented bindings); comparison reports run-level field differences and strategy buckets (only A / only B / shared by canonical YAML hash, with differing Replay verdict or robustness state); read-only, 404/400 contracts, DB bytes unchanged. RED 1 failed/32 passed (robustness unknown) -> 33PASS; generator 584PASS. Next: seams, independent verification, native assess, delivery.

L8 (independent verify, clone at 9751ae0, task mwf8faji-3s-su7z): S3-S7 Met; S2 blocker: persisted taker_fee/maker_fee=False became 0 fees and was accepted (bool before numeric check). Fix: reject non-numeric/bool fractional fees before scaling; regression test_run_economics_invalid_types.py RED 2 failed/30 passed -> 32PASS; generator+rec6+replay 637PASS. Integration vs 7e1be47: backend/tests+tests 3909 passed, 0 candidate-only failures; native seams 545PASS; frontend 118 files/1096PASS, tsc and eslint OK. S1 advisory (pre-existing, not introduced here): financial_prefilter is forced True at generator_routes.py:1174 and iterator dispatch, so the Rec 2 exclusion rationale "prefilter off" is inaccurate; reported to the owner.
