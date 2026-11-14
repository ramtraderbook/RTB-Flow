# jd5-followups
Resolve every informational finding of Judgment Day 5 (target 7e1be47..647b966, verdict APPROVED after fixing JD-B-001 in 754cb5c) on feat/generator-screening-gates, baseline 754cb5c.
Constraints: never edit the Cribado cache hash surface or add BacktestConfig fields; no promotion-authority change; never contact the live backend on localhost:8000; no migrations that rewrite stored data.

## Specs

S1. JD-A-001 (prefilter_false_negatives.py:111): "Partial-window Replays enter the false-negative denominator and can count as APPROVED. The Replay CLI skips missing aggTrades days and exits successfully, but this caller ignores days_missing/days_covered. An isolated probe with one of three days covered counted a false negative and reported the full requested window without a skip or coverage warning." Required: a Replay that did not cover the full requested window is reported as skipped with reason, never counted in the denominator.

S2. JD-A-002 / JD-B-008 (prefilter_false_negatives.py:137-138): "The subprocess inherits RTB_FRESH_ARTIFACT_DIR and RTB_FRESH_GENERATION_ID. When present, run_backtest_nautilus.py writes checkpoints and completion artifacts into that external directory ... Unlike the lookahead runner, it does not clear these variables." Required: the child environment never carries them.

S3. JD-A-005 (scripts/audit_strategy_lookahead.py:43): "With an external --data-dir, an output inside the checkout's data/ or results/ is accepted and overwritten, even on Replay failure through the error-report path." Required: output inside the repository data/ or results/ is rejected (exit 2) before any work, including the error-report path.

S4. JD-B-009 (lookahead_audit.py:51): "clip_inputs copies or rewrites every parquet of every feed ... regardless of the requested --from/--to window ... raises 'unsupported input' on any other directory ... a large prepared root costs (cutoffs+1)x its size in temp disk. The doc ... does not state the full-copy cost". Required: only files inside the requested window are copied/clipped, and the doc states the remaining temp-disk cost and the supported input layout.

S5. JD-B-003 (iterator.py:1758): "find_cross_run_match is awaited on the iteration hot path with no try/except ... A purely observational dedup lookup can therefore kill a paid, long-running generator run instead of degrading to 'no match'." Required: lookup errors are logged and treated as no match.

S6. JD-A-006 / JD-B-004 (storage.py:1418-1459): "Exact-duplicate suppression is global across runs and compares only YAML, not evaluation window, economics, filters, or data/code identity." and "The duplicate iteration is also excluded from passed_count/failed_count (iterator.py:569), so update_run_stats totals no longer add up to iterations run". Owner decision (verbatim "si resuelve todo" accepting the proposal "que solo cuente como duplicada si coinciden la ventana de fechas, los costos y los filtros; si cambia cualquiera de esos, se vuelve a evaluar"): exact duplicate only when canonical YAML AND evaluation window AND economics AND operator filters match; otherwise the candidate is evaluated normally. Duplicates must be accounted so iteration totals reconcile (passed + failed + duplicate + other == iterations).

S7. JD-B-005 (storage.py:1420): "Every LLM iteration SELECTs ... ALL evaluated strategies of ALL other runs ... then computes two sha256 digests per row on the event loop ... The per-process cache dict is never bounded or evicted." Required: lookup bounded (context-filtered rows), no per-row hashing on the event loop, bounded cache.

S8. JD-B-002 (rejectionReason.ts:40): "a fail_fitness row shows 'Misma tesis: ...' instead of its real rejection cause ... Passing iterations now also show a 'rejection reason'." Required: same-thesis is an annotation shown separately; it never replaces or creates a rejection reason/layer.

S9. JD-B-007 (iterator.py:1762): "a duplicate iteration renders as 'SKIPPED' with the tooltip 'Iteración omitida; normalmente dry-run o control interno'". Required: duplicate has its own badge and Spanish tooltip.

S10. JD-A-004 (experiment_registry.py:55): "Experiment records omit the operator filters entirely, including fitness_targets and AUTO top-level thresholds." Required: filters recorded and compared field by field (unknown when absent).

S11. JD-B-006 (generator_routes.py:1747): "_experiment_record calls strategy_search_risk once per strategy ... O(N^2) in DB payload plus N blocking filesystem scans ... Any non-RobustnessReceiptRejected exception from one strategy's receipt check turns the whole experiment record into a 500." Required: run data loaded once, receipt checks off the event loop, one strategy's failure isolated as an explicit error state.

## Tasks

- [x] T1 — S1-S4 — done: analysis tools (prefilter, lookahead). Route: gentle-ai-worker (parallel).
- [x] T2 — S5-S9 — done: cross-run dedup context, accounting, annotation, badge. Route: gentle-ai-worker (parallel).
- [x] T3 — S10-S11 — done: experiment registry filters and performance. Route: gentle-ai-worker (parallel).
- [x] T4 — S1-S11 — done (a9d8d1b published): integration, independent verification, review, delivery, live sync.

## Log

L1 (owner, verbatim): "si resuelve todo" — answering the proposal to fix all 13 informational JD5 findings, with point 5: "Te propongo que solo cuente como duplicada si coinciden la ventana de fechas, los costos y los filtros; si cambia cualquiera de esos, se vuelve a evaluar."

L2 (T1, worker mwfrhs74-46-pc7n): S1 incomplete/unverifiable Replay coverage -> skipped; S2 env stripped; S3 output under repo data/results rejected before work; S4 only in-window dated files copied, doc states cost. RED 5 failed/16 passed -> 21PASS; --help exit 0 both.
L3 (T3, worker mwfrhs7c-48-gxsi): S10 filters recorded/compared; S11 run data loaded once, receipt checks via to_thread, per-strategy error isolated. RED KeyError filters / receipt on loop thread -> focused 34PASS; its broad-suite failure was the concurrent T2 S5 test in progress (T2 rerun: 654PASS).

L4 (T2, worker mwfrhs78-47-owuj -> mwfrmy41-49-5vt2 -> mwfrv08h-4a-qu6i -> mwfrw5y0-4b-uea4; surfaces extended by parent to generator_routes LLM status serialization and LLMSummaryBar after interaction_required): S5 lookup error -> warning, no match; S6 duplicate only with same YAML+window+economics+filters, unreadable prior config never duplicate, duplicate_count persisted and served, summary bar shows "duplicadas" separately (no longer counted as failures), final stats flush in finally; S7 context filter + off-loop hashing + bounded cache (eviction test); S8 same-thesis separate annotation, not a rejection; S9 DUPLICADA badge. RED (13 backend + 2 frontend failures, etc.) -> generator 667PASS, frontend 263PASS, tsc/eslint OK, api 24PASS. Open: cancellation-path reconciliation proven only via the finally flush; differential at integration.

L5 (T4, verify mwfs5mzg-4c-f0yo on clone e65a4c0): verifier executed no tests (its own probe-file preparation failed twice) but found by inspection S7 rows still globally canonicalized, S8 legacy same_thesis rows not projected to annotation and still counted in the funnel, S10 min_avg_trade_pnl_enabled not recorded; proposed regressions. Fix worker mwfscsuk-4d-la3t: context-gated duplicate canonicalization, read-time legacy projection (no migration), funnel excludes legacy same_thesis, *_enabled switches recorded; S6 cancellation reconciliation test. RED S7/S8/S10 failed -> GREEN; parent fixed an S8 fixture defect (filter_failures passed as JSON string instead of list). Generator+loop+preflight 686PASS.

L6 (re-verify mwfslrog-4e-qar2 on clone 7644fc2): 716 executions PASS; S1-S6, S8-S11 Met with executed probes (S3 exit 2 exact stderr, no bytes; S11 byte-identical single-strategy output vs baseline); S7 unmet: rows still fetched globally and thesis-parsed. Parent fix: lookup reads only runs whose evaluation context equals the current one (SQL IN over compatible run_ids, batched); same-thesis annotation scoped to the same context; unknown/unreadable context reads nothing. RED test_s7_incompatible_history_does_not_require_yaml_scan -> GREEN; three older tests updated for the new scope (runs given the same context; a key-reordered identical YAML in the same context is now correctly a duplicate; a changed context yields no match). Integration 7644fc2: 4027 py + 1100 front + 51 native, tsc/lint OK. Generator 687PASS.

L7 (native review review-85a0c0286fc4a48d on 754cb5c..38b277a: approved; advisory R1-001 update_run_stats rewrote the whole config_json from a snapshot, losing concurrent config changes). Fix: atomic json_set of $.iteration_stats only, guarded by json_valid/object. RED (concurrent key lost) -> GREEN; generator 688PASS.

L8 (correction of L7): c76fbbd was committed with its new test still failing (the commit chain did not gate on the pytest exit; the test depended on get_run_config_dict being called, which the fix removes). Test fixed to take a stale snapshot before a concurrent config write; RED against 38b277a storage (1 failed) -> GREEN; generator suites 688PASS exit 0.

L9: native review review-0b376676357bf50f (754cb5c..a9d8d1b, risk+resilience+reliability) approved with no advisories. Full python suites at a9d8d1b 4029 passed/1 skipped; frontend 1100 + tsc/lint at 7644fc2 (no frontend change since). Atomic fast-forward push 754cb5c..a9d8d1b to master and feature, confirmed by ls-remote; Desktop and orca master checkouts fast-forwarded to a9d8d1b; verification clone and scratch removed. Live backend picks it up on next restart (owner-triggered).

L10 (owner, verbatim): "porque no primero revisas /generaror y luego reinicio con todss las correcciones implementadas". Read-only Playwright QA of live /generator (frontend f83a2fb, backend still 2d14eb0): 0 console errors, API 200; no runs exist in the DB (classic 0, llm 0), so candidate-level panels cannot be seen live. Findings: Q1 LLM "MODO BACKTEST" offered Fast (default) / Precise and AUTO "MODO" the same although the legacy backtester is retired and Cribado always runs Nautilus precise; "fast" silently narrowed the indicator catalog (combinator.py, indicator_catalog.py). Q2 AUTO "REQUERIDO" tag on an unchecked General module. Q3 "INICIAR LLM" disabled with no visible reason.
L11 (fix, workers mwg9ibl2-4f-li3j -> mwg9j5oj-4g-47ps -> mwg9nnkm-4h-y1so -> mwg9sl07-4i-ez6k; surfaces extended by parent to hooks/useGenerator.ts, its test, generator_routes admission, test_classic_run_recovery.py): UI shows fixed "Cribado Nautilus (precise)" and sends precise; new AUTO/LLM/run-manual requests normalize fast/omitted to precise at admission; full still rejected; historical fast runs load unchanged; REQUERIDO tags removed; launch buttons show Spanish reasons when blocked. RED 4 frontend + admission failures -> GREEN; frontend 263, generator 676 PASS, tsc/eslint OK.
