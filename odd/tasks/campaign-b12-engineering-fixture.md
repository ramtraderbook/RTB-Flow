# Campaign B12 — Engineering Fixture
Status: active

## Specs

- S1: "Preparar una estrategia de diagnóstico deliberadamente adaptada al histórico, exclusivamente para recorrer todas las etapas del sistema."
- S2: "Datos reales de Binance." "Motor Nautilus real." "Base de datos aislada."
- S3: "Sin modificar los criterios de aprobación."
- S4: "Sin operaciones reales." "Estrategia identificada como fixture de ingeniería, nunca promocionable."
- S5: "No necesitamos demostrar que esa estrategia tiene edge. Necesitamos demostrar que la maquinaria funciona de principio a fin, incluyendo cálculos, transiciones, persistencia, recuperación y presentación de resultados."
- S6: "Y si algún filtro impide completar el recorrido, debemos distinguir entre una limitación de la estrategia y un defecto del sistema. y en probar todo lo que falta de /campaings"
- S7: «Corregir y verificar (recomendado)» «Guardar el resultado de los despachos verificados junto con la etapa, sin cambiar filtros, repetir cálculos ni reescribir campañas históricas.»

## Tasks

- T1 [done] Isolate and prepare the historical fixture, its binding and nonpromotion safeguards. (S1, S2, S4) Route: bounded test helpers + parent diagnostics; commits: `ee044a51` (553 lines, DB slice) and `7db08d93` (606 lines, generator slice); review separately at delivery.
- T5 [blocked] Persist the verified dispatch outcome atomically with the stage. (S7) Risk items: 1 and 3. Route: dedicated fix; blocked on independent confirmation; commit: pending (separate commit).
- T2 [pending] Validate the real campaign and classify gate outcomes. (S2, S3, S5, S6) Route: parent CLI; parameters conditionally approved, run blocked behind T5 and not run; commit: pending.
- T3 [pending] Verify uncovered integration paths and recovery. (S5, S6) Route: integration tests; synthetic probe from CRIBADO_PASSED, reopen API partial (`448fcc67`); commit: pending.
- T4 [pending] Verify presentation and document evidence. (S5, S6) Route: fixture QA; synthetic tooling (`6238bf83`) and parent browser rerun only; commit: pending.

## Log

### L1 — Original request

vamos tarbaja en:  ### ¿Qué deberíamos hacer?

 Preparar una estrategia de diagnóstico deliberadamente adaptada al histórico, exclusivamente para recorrer todas
 las etapas del sistema.

 - Datos reales de Binance.
 - Motor Nautilus real.
 - Base de datos aislada.
 - Sin modificar los criterios de aprobación.
 - Sin operaciones reales.
 - Estrategia identificada como fixture de ingeniería, nunca promocionable.

 No necesitamos demostrar que esa estrategia tiene edge. Necesitamos demostrar que la maquinaria funciona de
 principio a fin, incluyendo cálculos, transiciones, persistencia, recuperación y presentación de resultados.

 Y si algún filtro impide completar el recorrido, debemos distinguir entre una limitación de la estrategia y un
 defecto del sistema. y en probar todo lo que falta de /campaings

### L2 — Standing constraints

Prior reserved OOS was never inspected; no OOS without explicit authorization. No production writes, promotion, paper/live operation, or edits to the hashed Cribado surface.

### L3 — Tracking boundary

Boundary `f4ec6dca` after 114 commits up to `3f9f5e87`. Fresh isolated SQLite. Diagnostic IS limited to the already used window `2026-07-25..08-31`. No financial claims.

### L4 — Verified dispatch outcomes

«Corregir y verificar (recomendado)» «Guardar el resultado de los despachos verificados junto con la etapa, sin cambiar filtros, repetir cálculos ni reescribir campañas históricas.»

Diagnosis: recovered true-WFO dispatches were missing persisted outcomes.

### L5 — Independent guard recheck

Passed 14 legal transitions and 16 denial cases, including reopen. The prior invalid top-level label was replaced by the logic prefix.

### L6 — Fixture, isolation and disposable import

T1 fixture and isolation are done in separate DB and generator slices: `ee044a51` (553 lines) and `7db08d93` (606 lines); review them separately at delivery. The 77 verified hindsight closes are not fills. Standalone job50 on 26 July produced one native trade: entry 64670.2, TP 65187.6.

`is_promotable=true` in standalone raw metrics is not campaign approval. Protection is enforced only by verified disposable SQLite triggers; never export evidence for promotion.

The parent verified a fresh disposable CLI import/create: IDEA `REQUESTED_UNVERIFIED`, config `2a4e4cde38fdd330efb062dde2b6e5a212e254b3044c873a8113dfa0d5b03a2c`; YAML `15e17997500f9c74478d88f62475436ea8bd3d5b442cf807d220ea22c149c601`; `proposal/params.json` `7423232b854e96cec4f69ad8879e50786dcd42ebfc276b58dd33f349e572c8c4`. The proposal supersedes manifest selection metadata: 20 instead of 10 and margin 0.2 instead of 0; it was not approved at the time of this entry (see L7). No OOS or promotion. T5 proof remains pending.

### L7 — Diagnostic configuration decision

«Aprobar esta configuración de diagnóstico» for `b12-engfix-r2` / `b12-engfix-long-15e17997`, bound to the config, YAML and proposal hashes in L6. Approval is conditional on the verified fix, limited to `2026-07-25..08-31`, with DSR 0.95. No OOS, promotion or orders.

### L8 — Synthetic probes and pending proof

T3: synthetic probe starting at `CRIBADO_PASSED`; reopen API coverage partial in `448fcc67`. T4: synthetic tooling in `6238bf83`; the parent browser rerun passed with HTTP 200 and 409 while blocking both app sockets after harness fixes. These are preliminary synthetic probes, not completion of T3 or T4. T2 remains pending and has not run. T5 historical backfill was reproduced and then fixed; verification remains pending.

### L9 — S7 verification boundary

The historical missing-ledger backfill test failed then passed, verifying the exact committed `INCONCLUSIVE` receipt and no duplicate. Parent job58: 58 tests passed. Parent job60 expanded regression: 351 passed, 15 deprecation warnings, exit 0 in 99.41s; this overlaps job58 and is not additive. This does not change the independent verification blocker. The human authorized «Sí, solo código y pruebas (recomendado)» for minimal Git preparation.

The T5 independent recheck setup stopped with `source/index changed or copied index differs; no probes permitted`, exit 1, with zero independent probes. Static review found no new blocker; no retries. Independent verification is incomplete: T5 is blocked on confirmation, and the conditionally approved T2 run remains blocked behind T5.
