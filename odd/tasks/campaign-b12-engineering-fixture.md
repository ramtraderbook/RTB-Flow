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
- S8: «ok vamos soluciona todo y deja operativa todo el flujo de campaña»
- S9: «Nueva campaña con el motor corregido (recomendado)» «Autorizás `b12-engfix-r3` / `b12-engfix-long-r3` en otra base protegida, con la misma configuración 2a4e4cde…, YAML 15e17997… y parámetros 7423232b… (DSR 0,95). Repetir desde optimización tras verificar las correcciones. Preservar r2. Sin OOS, promoción ni órdenes.»

## Tasks

- T1 [done] Isolate and prepare the historical fixture, its binding and nonpromotion safeguards. (S1, S2, S4) Route: bounded test helpers + parent diagnostics; commits: `ee044a51` (553 lines, DB slice) and `7db08d93` (606 lines, generator slice); review separately at delivery.
- T5 [blocked] Persist the verified dispatch outcome atomically with the stage. (S7) Risk items: 1 and 3. Route: dedicated fix; blocked on independent confirmation; commit: pending (separate commit).
- T2 [in progress] Validate the real campaign and classify gate outcomes. (S2, S3, S5, S6, S9) Route: parent CLI; r2 preserved at CRIBADO_PASSED, r3 authorized under L16 conditions; commit: pending.
- T6 [in progress] Fix observable blocking stage ownership and heartbeat in a separate worktree. (S5, S8) Risk items: 3 and 4. Route: separate worktree; commit: pending.
- T7 [done] Diagnose and, if proven, correct native multi-fill exit price export and downstream calculations without changing gates. (S5, S8) Independent T7 review MET; commit: `2e3b5572` in `fix/campaign-blocking-run-lifecycle`.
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

### L10 — Updated diagnostic authorization

«continúa pyes, porque te detiene»

«Sí, ejecutar el diagnóstico aislado» «Usar exclusivamente la configuración aprobada 7423232b…, sin OOS, promoción ni órdenes. La corrección seguirá sin certificación independiente.»

The owner updated authorization for T2 based on local evidence. No results were available at this point; see L11. T5 remains blocked on independent confirmation; L9 records the prior boundary.

### L11 — Campaign flow and diagnostic progress

«ok vamos soluciona todo y deja operativa todo el flujo de campaña»

T2: job61 registration, hashes and preflight OK. Job62 rejected invalid intraday acceptance bounds at IDEA; corrected via `116aaf10`. Job63 is ongoing. The first 38-day p0000 native run produced 77/77 timed entries, 63 TP and 14 SL, net 292.76666917854254 and haircut-adjusted 280.95381743854256. Maximum per-trade price-vs-gross discrepancy is 0.0008 and remains under investigation; this is not promotion evidence.

Confirmed jobs remain `SPAWNING`, stale for 1418142 ms, with no child recorded despite active descendant Python processes. T6 tracks the observable blocking stage ownership and heartbeat fix in a separate worktree.

### L12 — Multi-fill price discrepancy

Trade #30: entry 64477.29166666667, quantity 0.012, exit 64219.2, gross -3.0963 versus arithmetic -3.0971. The hypothesis at this point was that the exported exit price is the last slice rather than the per-leg VWAP; see L13 for reproduction. T7 tracks diagnosis and correction only if proven. T2 remains in flight.

### L13 — Native multi-fill reproduction

Verified fresh standalone August 6 native job65 raw events: exit at 1786058528187 ms, same order, 0.008@64219.3 and 0.004@64219.2. `PositionClosed` reports `last_px` 64219.2 and `avg_px_close` 64219.26666666667. The export uses the last price, not VWAP; gross -3.0963 is correct. T7 reproduction is established; correction and verification remain pending.

The parent directly ran an MC `_adapt` diagnostic on the unmodified optimizer replay p0000, 77 rows: ambiguous liquidity side only for #30, rate 0.0005500005709611248. This is not an official MC gate.

### L14 — Lifecycle and native price fixes: local evidence

In isolated worktree `campaign-b12-lifecycle`, T6 uses the original deadline with synchronous heartbeats, a controlled timeout regression and real child cleanup. Suites of 156 and 53 passed; the parent focused run passed 7. T7 passed 14 tests including deferred, stashed, invalid and overflow cases.

Fresh August 6 jobs65/66 matched the same slices; fixed price 64219.26666666667. Six rows were unchanged except `exit_price`, `exit_fill_delta`, `exit_signal_fill_delta` and `haircut_cost_usdt`, with the latter verified against notional; equity bytes were identical. Net -14.245571905351937; funding -0.066505205352. The adapter changed from ambiguous to accepted; this is not an MC verdict. Job67, a corrected fresh 38-day comparison, was in flight at this point; see L15. Separate isolated review of T6 and T7 was pending at this point; see L15.

### L15 — r2 results and fix verification

Job63 COMPLETE: optimization winner `p0000`; all five metric hashes verified; `p0000` = `p0001`, 77 trades. Static, smoke, both semantic checks, mint `YAML_HASH_MATCH`, and Cribado PASS including integrity and transition binding. r2 is preserved at `CRIBADO_PASSED`.

T7 is done in `2e3b5572` on `fix/campaign-blocking-run-lifecycle`; independent T7 review MET. Job67's corrected fresh 38-day IS differential had identical equity bytes and 77 net, fee, funding and other records; only stop exits 7, 26, 30, 33, 36, 40 and 48 and associated deltas/haircut changed. Net 292.76666917854254, funding -0.939986041458, corrected adjusted 280.95381718854253. The MC adapter accepts all 77; this is not an MC gate.

T6's initial independent review found a blocker: cleanup failure allowing retry. The local fix passed 24 tests; recheck remains pending.

### L16 — New corrected-engine campaign decision

«Nueva campaña con el motor corregido (recomendado)» «Autorizás `b12-engfix-r3` / `b12-engfix-long-r3` en otra base protegida, con la misma configuración 2a4e4cde…, YAML 15e17997… y parámetros 7423232b… (DSR 0,95). Repetir desde optimización tras verificar las correcciones. Preservar r2. Sin OOS, promoción ni órdenes.»
