# Generator fidelity refresh

Make fidelity evidence visible and refreshable without bypassing the gate.
Start a missing or stale verification in the background when Lab starts.

## Specs

- S1: «En la web: cuando falte la evidencia, mostrar "Verificación de fidelidad pendiente" en español y un botón "Ejecutar verificación (~15 min)". Ese botón usaría el mecanismo existente, mostraría el avance y habilitaría el lanzamiento al terminar.»
- S2: «Al actualizar Lab: iniciar esa verificación automáticamente en segundo plano.»
- S3: «El control no se saltea: solo se vuelve visible y fácil de ejecutar.»

## Tasks

- T1 (S1, S3): Backend/API fidelity status and existing refresh integration.
- T2 (S1): Frontend launch readiness and refresh controls.
- T3 (S2): Non-blocking Lab startup refresh.

## Log

- L1: «ok acepto, lo haces y verificas que funcione correctamente», accepting: «1. En la web: cuando falte la evidencia, mostrar "Verificación de fidelidad pendiente" en español y un botón "Ejecutar verificación (~15 min)". Ese botón usaría el mecanismo existente, mostraría el avance y habilitaría el lanzamiento al terminar. 2. Al actualizar Lab: iniciar esa verificación automáticamente en segundo plano. El control no se saltea: solo se vuelve visible y fácil de ejecutar.»
- L2: Approved generic POST `/api/generator/fidelity-gates` reusing the existing service and lock; candidate POST and GET unchanged.
- L3: RED preflight: 1 failed (missing fidelity field); GREEN 19 passed. RED UI: 2 failed (missing controls); GREEN 14 passed. RED startup: 1 failed (missing startup helper); GREEN 4 passed. Additional POST concurrency and ready evidence: 8 backend tests passed; typecheck passed. No real suite or service was started.
- L4: Correction RED: first passing evidence did not initialize coordinator; sound toggles disabled launch. GREEN focused: backend 12 passed and UI state tests passed. Broader backend verification 47 passed; frontend scope 446 passed, 3 failed: existing brief-only launch expectation conflicts with required preflight gating, and two baseline hash checks use an unconfirmed fixture (scalping gives 1375 bytes but SHA-256 a65ad01d…, not 412bcc75…). Typecheck passed. The baseline fixture and resolution of the out-of-scope existing test remain unverified.
- L5: Restored no-preflight launch semantics, retaining blocking for an existing non-ready result or active/failed refresh. Replaced unverified hashes with literal Classic/Milestone/AUTO bodies; AUTO uses the UI and mocked POST. Serialized lazy binding with launch and recovery using the start lock. RED: brief test 1 failed/8 passed and binding race 1 failed; GREEN: race 1 passed and focused UI 15 passed. Required backend set 116 passed; frontend 448 passed across 67 files; frontend typecheck passed. Root-directory `npm run typecheck` failed because no root package.json; rerun in frontend passed. No real fidelity suite or service was started. Base body comparison remains for coordinator verification. Pre-existing logs/ remains.
- L6: Kept the refresh panel mounted across request edits so polling and failures survive invalidation, and successful refresh rechecks the edited request. RED 2 failed/6 passed; GREEN focused 8 passed. Identity test moved to standalone base-import-compatible file. Frontend set 450 passed across 68 files, frontend typecheck passed, backend set 116 passed. Base comparison remains coordinator-owned; no real suite or service was started.
- L7: Coordinator binding failures now use a separate readiness message rather than config_errors; milestone launch retains its base 503 and the UI displays the message. RED backend 1 failed, frontend 1 failed; GREEN backend 1 passed and frontend 8 passed. The first focused backend run revealed an unwanted null field (1 failed/11 passed); omitting it when absent restored the existing ready response. Final checks: launch config 14 passed, focused backend 117 passed, generator suite 1516 passed, frontend 451 passed in 68 files, frontend typecheck passed. Test-created logs/ left for parent cleanup.
- L8: T1 (S1, S3) and T2 (S1) are together in local commit `e7852d95` (~532 changed lines including tests): web readiness and its backend response must ship together. T3 (S2) is in local commit `917fb48a` (77 changed lines). Staged diff checks passed for both commits.
- L9: Final job-29 exited 0: 3,122 backend passed, 1 skipped, 1 warning; 193 frontend files / 1,600 tests and TypeScript passed; tree stable. A subsequent EOF-only correction passed the standalone identity test (1/1). Base and candidate request-body identity each passed 1/1; independent recheck passed 4 backend and 8 UI, and baseline passed 2 UI (6 outside filter). RDD status was unresolvable due to clone-local ACL; no ACL changes were made. No remote delivery or live verification yet; a paid run was active at last observation.
