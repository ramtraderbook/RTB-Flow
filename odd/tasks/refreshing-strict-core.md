# Isolated strict refreshing core
Implement event-time, exact-price/side cycle detection without publishing canonical keys.
Base:e9a51332a862b2dff13ac8a27ca3acdf779ea943. Standalone only; coordinated Replay/live integration remains separate.

## Specs
- S1 — User request verbatim: "vamos con el siguiente bloque!!!"
- S2 — Authorization question: "¿Autorizás implementar primero el núcleo aislado con este contrato estricto, sin conectarlo todavía a Replay/live ni reemplazar las claves actuales?" Selected: "Sí, núcleo estricto (recomendado)". Description: "Implementación, tests y documentación; sin cambios de cache ni activación live."
- S3 — Approved preview: "Identidad por **precio exacto y lado**, simétrica bid/ask."
- S4 — Approved preview: "Sólo una **ejecución inferida mediante trades** puede iniciar un ciclo; una cancelación sin esa evidencia no cuenta."
- S5 — Approved preview: "Reposición en el mismo precio y lado en **menos de 5 segundos**."
- S6 — Approved preview: "Cada ejecución puede contar **un solo ciclo**."
- S7 — Approved preview: "Confirmación con **al menos 3 ciclos distintos en 60 segundos**."
- S8 — Approved preview: "Caducidad **tras más de 120 segundos desde la última reposición calificante**, sin renovar el reloj por recalcular."
- S9 — Approved preview: "Tiempo del exchange; gaps, datos inválidos y reseed no generan confirmaciones."
- S10 — Approved preview: "Núcleo aislado y tests sintéticos. No cambia stacking/SAT, las claves publicadas, archivos hasheados, trading ni promoción. La integración coordinada Replay/live queda para un bloque posterior con sus permisos específicos."

## Tasks
- T1 | S1-S9 | done | route:inline; isolated core and public-interface RED/GREEN tests | commit:12ff7b1790d1fa51fe235a2ac8e2ae1eb14c1110
- T2 | S3-S10 | done | route:inline; existing detector regression and unchanged integration/hash boundaries | commit:12ff7b1790d1fa51fe235a2ac8e2ae1eb14c1110
- T3 | S1-S10 | done | route:inline; document current clock correction, limitations and local closure | commit:12ff7b1790d1fa51fe235a2ac8e2ae1eb14c1110

## Implementation boundaries
- Allowed source surfaces: backend_nautilus/indicators/depth/refreshing_detector.py; backend_nautilus/tests/test_refreshing_detector.py; docs/NAUTILUS_RAW_REFRESHING_CORE.md; docs/ADR/ADR-0011-refreshing-keys-none.md (current-state annotation only); this tracker. Excluded evidence helpers may use tmp/refreshing-strict-core/.
- Reuse RawBookTracker unchanged for exact aggressor attribution,80% execution-inference classification, validation, seed/gap/no_data/overflow. One serial core owns it; no actor, threads, locks, subscription, registry writer or integration/export change.
- Public immutable snapshots distinguish unknown from valid inactive and expose confirmed price/side levels, rolling cycle count and last real qualifying refill time. No new canonical refreshing_side projection is chosen here. Caller must serialize the future adapter; no cross-stream parity claim.
- One pending execution per price/side: a newer execution replaces an unmatched older one; the first matching refill consumes it. Distinct cycles, not multiple refills after one execution, confirm.60s window includes its lower boundary. Once confirmed, later valid cycles refresh the120s inactivity lifetime; passive recalculation or unpaired adds cannot. Window count may decay while the separately retained confirmation is still active.
- Tests only use synthetic inputs and existing interpreter; new unique labels in already-authorized S4/pay scratch via tmp/depth-passive-pay/run_checks.py,25s timeout, no automatic timeout/unavailable-runner retry or overwriting earlier evidence. No data/dependency/source copies, builds, live sessions or external services.
- No changes to Legacy, StackingActor, SAT, raw helper, planner, builders, live guards, config/schema or cache content. No publication. No reuse of prior one-shot verifier/cache grants. If such changes become necessary, stop for separate scope/permission.

## Log
- L1 — User request verbatim: "vamos con el siguiente bloque!!!"
- L2 — Current-source correction: Legacy StackingDetector already uses BookChange.timestamp, so ADR-0011's wall-clock premise is historical, not current. Price-only matching, bid-only output, cancellation admission, reused execution and recalculation-updated last_seen remain. No source edited before S2 choice.
- L3 — Owner selected S2 and its complete preview S3-S10. One independent behavior, inline; no writer trigger. Pure new serial detector, no existing consumers/contracts changed. API/calculation choices above implement the approved constraints without enabling canonical keys.
- L4 — Observed RED:21behavioral assertion failures/0.96s against an importable empty detector, not import/setup errors. Implemented core; GREEN21PASS/0.63s, exit0. Artifacts S4/pay/evidence/refreshing-core-{red,green}.*; existing pytest-asyncio notice retained. Tests exercise public trades/snapshots/states only, including opposite-side reuse,nearby exact prices,4999/5000ms,60000/60001ms,120000/120001ms,seed/reset/gaps/invalid/overflow and time-translated deterministic replay. T1complete; T2 regression/unchanged-source evidence begins.
- L5 — T2 selected synthetic regression548PASS/20known NumPy/pandas warnings/9.46s, exit0 (26targets; previous509tests +21newcore +StackingActor/Legacy depth determinism). Existing asyncio notice retained. No real-parquet stacking determinism/parity run, full suite, build, live or new-core integration proof. Structural Git comparison: all pre-existing productionPython unchanged; cache code_hash6f84ecab57adda09 unchanged. Initial ASSESSmedium/RDDoff/reviewDuefalse, self-verification only/no escalation. No differential needed: no shared production code changed. T3 starts documentation/closure only.
- L6 — Added isolated-core API/limits guide and an annotation to ADR-0011 correcting the already-fixed Legacy clock; historical ADR text/decision preserved byte-for-byte after newline normalization. Final ASSESSmedium,5paths/416lines, reviewDuefalse/RDDoff, self-verification only; no independent review claimed. Risk:none: new serial calculation has no existing consumers, no existing code/contracts changed, and public-rule tests apply. One coherent approximately400-line code/test/doc unit; source unchanged after548PASS. Normal local commits/receipt remain, no publication.
- L7 — Correction to L6 evidence timing: the first ADR comparison actually failed (AssertionError). Parent did not stop its codemode chain and committed12ff7b1790d1fa51fe235a2ac8e2ae1eb14c1110 (5files/417insertions) before handling that result. Bounded read-only diagnosis now establishes locale cp1252/UTF8mode0: text=True decoded Git's UTF-8 blob incorrectly. Explicit UTF-8 comparison succeeds; original and annotation-stripped normalized text have identical SHA256e29b47044fb9e9be027c184beb775920656edb0b21291c5e87d1003bca547118. Git diff shows9added annotation lines/no removals. Evidence tmp/refreshing-strict-core/structural-readback.json preserves initialfailure=true and both comparisons. No source changes or runtime test rerun. Source unit is local with normal Git hook settings/no bypass; clean tree observed. T1-T3 complete only after this correction; closing metadata receipt records actual commits. No merge/push/build/live/cache changes; canonical integration remains excluded.
