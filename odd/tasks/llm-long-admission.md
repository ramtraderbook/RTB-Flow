# LLM long-window admission — `fix/llm-long-admission` (base `b7597214`)
Independent of live strategy searches; no deployment.

## Specs
- S1: “También resolvería el bloqueo de las ventanas largas.”
- S2: “ok acepto tu recomendaciones,  continua!!!”

## Tasks
- T1 [S1–S2]: Worker — prevent Lab from blocking during LLM admission and cover the behavior with tests; complete, commit `d135828e`.
- T2 [S1–S2]: Independent verifier — local verification completed on frozen `0993fb52`, implementing `d135828e`.

## Log
- L1: ok acepto tu recomendaciones,  continua!!!
- L2: Six-month preflight took 98 s. The POST connection reset after 42 s, and the supervisor logged three 5 s health-check failures. The prior admission was not persisted.
- L3: Initial RED: 5 failures. Final differential against base `b7597214`: RED 12 (6 event loop, 6 cancellation); GREEN 12 on modified code. The same 22 preservation selectors passed on both versions; the parent reported 30 focused tests passed. No deployment.
- L4: Full scoped generator and preflight: 1407 tests passed, exit 0. Independent verifier found S1 and S2 met: 30 focused tests and 12 SQLite probes in isolated scratch (base: 9 failed, 3 passed). HTTP 200 while slow synthetic six-month coverage ran; 400 unchanged; single spawn on success; SQLite/WAL unchanged on rejection or cancellation. A cancelled read-only thread may finish after the lock is released. No deployment; no production timing or socket proof.
- Risk: item 3 (shared LLM) and item 4 (concurrent admission), independently checked.
- Scope: The writer of this tracking document makes no edits beyond this tracking document.
- Test-first exception: This tracking document changes no behavior, so RED/GREEN does not apply to the tracking edit.
