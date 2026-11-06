# Mark-source invalidation ordering
Bounded owner-authorized correction of JD-A-001, originally MEDIUM.
Base: 7a3b81f67cf882cf00b61ff3f3b4420b23cfc013. Risk: item 4 (cross-queue ordering).

## Specs
S1. Owner selection: “Sí, corregí A001 y revalidalo”.
S2. Accepted scope: “¿Autorizás corregir únicamente JD-A-001 en el pipeline privado mark-source, agregar la regresión y revisar la corrección? Alcance: exportador/callbacks/cola de backend, tests y documentación; sin tocar la superficie hasheada de Nautilus, reconstruir cache, iniciar live/testnet ni publicar.”
S3. Accepted outcome: “Fix mínimo que bloquee la republicación atrasada y permita recuperar con un evento válido posterior; conservar los demás comportamientos.”

## Tasks
T1 [done] S1-S3 — Pin RED, implement invalidation fence and documentation; route inline; commit pending.
T2 [done] S2-S3 — Focused regression, compatibility and independent scoped assessment; route parent plus read-only reviewers; commit pending.
T3 [in_progress] S1-S3 — Consolidate the session judgment with explicit evidence limits; route parent; commit pending.

## Log
L1. Original request: “vamos con lthttf_* y la validación empírica live del Módulo 3.2. (di no requiere mi atención o data testnet) y/o skill dia del juicio para todos los trabajos de la sesion”
L2. Owner authorized S1-S3 after a synthetic HTTP reproduction: 503 invalid_event became 200 when an older valid FIFO event drained; later valid event recovered normally. Evidence: tmp/session-judgment-xc7nr51u/. Initial long-command SyntaxError and absolute-tempfile preparation guard are retained; neither was a product RED.
L3. Initial session review: 719135600ef21fc752ced6ed831d7c19c8477426..7a3b81f67cf882cf00b61ff3f3b4420b23cfc013, tree 2a385bc22af219e4c0a57a8ce06c853dbb0290a7. Frozen rows SHA256 4124679253c16bb54c6bb0163fed55c62968b17a16f4db3b9acd16fc35950235. JD-A-001 remains MEDIUM; four WARNING rows are informational and not scheduled for fixes. This ordinary owner-authorized correction does not relabel it severe.
L4. No real transport, testnet, cache access/rebuild, hashed source edits, builds or publication. Synthetic verification does not establish empirical live/fill parity. lthttf remains undefined, not implemented.
L5. Committed regression source: RED 2 failed / 1 passed (missing/bad E versus stale-generation compatibility). GREEN full mark-source suites: 132 passed in 5.51s; known pytest-asyncio unset-loop-scope warning. Implementation adds an AppState out-of-band fence and pure generation eligibility predicate; no WS manager or hashed edits.
L6. ASSESS: risk high/item4; nativeRisk unassessable because new documentation/tracker paths are untracked. No STATUS or lifecycle retry performed (RDD off). Returned plan requires self-verification plus independent verification. The generic verifier copy requirement remains incompatible; scoped independent judges will review the exact authorized correction without copies.
L7. Scoped correction inspection: A mw5lwzyx-1j-i9oz returned JD-A-001 verified. B mw5lx00c-1k-cowc failed with 'Subagent jd-judge-b failed: assistant reported an error'; not proven timeout, not a code finding. No retry/replacement. Final verification/compatibility remains unperformed after this unavailable proof. Owner decision needed: accept A alone for correction re-judgment, or authorize one bounded alternative. Both original whole-session discovery sweeps had completed. This log update is metadata after the frozen five-file manifest; product sources were not edited.
L8. Owner selected “Aceptar A y ejecutar la comprobación final”: explicitly accept one independent re-judge for this correction, not two. B failure remains disclosed, no replacement/retry.
L9. Final bounded verification: 132 passed in 4.70s; known pytest-asyncio configuration warning. One baseline/candidate differential: 9 cases / 18 HTTP observations, exact stdout/stderr/exit equality; four runtime/docs hashes unchanged. Evidence: tmp/session-judgment-xc7nr51u/final-result.json. No broad session suite rerun, live/testnet validation, build or cache operations. Scope includes S2-S3; A's independent static resolution is verified, not independent test execution.
