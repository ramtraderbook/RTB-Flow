# Campaign B12 — Engineering Fixture
Status: closed (T13 deferred)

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

- S10: «claro, pues continua:  Mi recomendación es corregir la explicación de los rechazos y preparar una nueva estrategia de diagnóstico r4, con
 suficiente actividad en todas las ventanas, manteniendo intactos los criterios de aprobación.»
- S11: «esto lo ibas a hacer, ya que no tenemos una estrateiga comprobada que tenga rentabilidad, tu ibas a asumir una estrategia de papel que pase por las pruebas faltantes: Falta recorrer con datos reales sensibilidad, Monte Carlo,
 escenarios y latencia dentro de una misma campaña. También quedan pendientes dos verificaciones independientes.»

- S12: «Aprobar y ejecutar el diagnóstico aislado» to «¿Aprobás registrar y ejecutar `b12-engfix-r4` / `b12-engfix-long-r4` con la propuesta `558f84bb…`, YAML `f9956cdc…` y parámetros `06fd8b29…`? Son 500 USDT simulados, 5×, tamaño fijo 150 USDT, SL 0,40 %, TP 0,54/0,55/0,56 %, DSR > 0,95 y los demás filtros de r3 sin cambios. Las dos verificaciones independientes pendientes siguen sin certificar.» «Base nueva no promocionable. Desde optimización hasta latencia si los filtros lo permiten, con productores externos. Sin OOS, paper ni órdenes.»

- S13: «Agregar la opción y aceptar CAUTION (recomendado)» «Agrego `--accept-scenarios-caution` a la CLI, con pruebas y docs, sin cambiar umbrales. Después registro Escenarios en r4 con tu aceptación explícita, que queda en el recibo, y corro Latencia real 0/30/80 ms. Sin OOS ni órdenes.»

- S14: «continua!! resuelve:  ### Qué queda pendiente

 1. T5 — Persistencia y recuperación de despachos: continúa bloqueada, sin nuevos intentos autorizados.
 2. Completar la presentación detallada de Escenarios y Latencia.
 3. Verificar Performance por separado.
 4. Resolver la indisponibilidad de la revisión nativa RDD.
el tema del frotnend lo dejamos para el final, cuando todo el flujo de campana este perfecto funcionando al 100%!!!» «Sí, una verificación aislada (recomendado)» «Comparar los archivos con el commit base, probar persistencia y recuperación con SQLite temporal y detenerse si no hay veredicto.»

- S15: «continua!!necesito tener el flujo campana operativo en su totalidad!!» «Correr OOS real de r4 (recomendado)» «Un Replay Nautilus fresco sobre la ventana reservada, registrado con --max-steps 1. Luego compruebo que el paso a paper queda rechazado por diseño. Sin órdenes.» «Campaña sintética hasta APPROVED_FOR_REAL (recomendado)» «Base aislada, evidencia simulada y gates reales hasta APPROVED_FOR_REAL. Sin procesos live, sin órdenes y mainnet sigue apagado.»

- S16: «con que vas a contnuar o que queda pendiente?» «Endurecer gates: piso OOS + firma (recomendado)» «Ítems 1 a 3. Te propongo el umbral OOS con evidencia antes de implementarlo; firma y advertencia los hago directo, con pruebas.» «Preparar la entrega en PRs» «Integrar origin/master, resolver conflictos, dividir en PRs revisables y verificar. Push y PR quedan para tu confirmación.»

- S17: «Mínimo de trades + PnL neto > 0 (recomendado)» «Cuenta los costos de ejecución (haircut), es simple y robusta. Si faltan trades: INCONCLUSIVE. Si la estrategia pierde: FAIL.» «10 trades (recomendado)» «Es la misma convención que la optimización y que cada fold del True WFO. Con menos trades el resultado sería INCONCLUSIVE, no PASS. Con esta regla, r4 (8 trades) habría quedado INCONCLUSIVE.» «Obligatoria en campañas nuevas (recomendado)» «Una campaña nueva no se puede aprobar sin declarar la regla OOS. Las existentes siguen igual hasta que se vuelvan a aprobar.» Question context: «Se declara por campaña dentro de los parámetros aprobados. Las campañas viejas mantienen el comportamiento actual y no se reescriben.»

## Tasks

- T1 [done] Isolate and prepare the historical fixture, its binding and nonpromotion safeguards. (S1, S2, S4) Route: bounded test helpers + parent diagnostics; commits: `ee044a51` (553 lines, DB slice) and `7db08d93` (606 lines, generator slice); review separately at delivery.
- T5 [done] Persist the verified dispatch outcome atomically with the stage within the verified backend scope. (S7, S14) Risk items: 1 and 3. The earlier isolated verification returned no S7 verdict (L49); bounded correction and integrated verification are recorded in L53–L55. Feature commits: `111d5f2a`, `6761966f`. Historical r4 source remains an anchor, not certification (L52).
- T2 [done] Validate the real campaign and classify gate outcomes. (S2, S3, S5, S6, S9) Route: parent CLI; real r3 run stopped as required at terminal rejection (L23); r2 preserved at CRIBADO_PASSED.
- T6 [done] Fix observable blocking stage ownership and heartbeat in a separate worktree. (S5, S8) Risk items: 3 and 4. Commit: `216b4f00`, integrated as `013681f7`; recheck evidence in L17.
- T7 [done] Diagnose and, if proven, correct native multi-fill exit price export and downstream calculations without changing gates. (S5, S8) Independent T7 review MET; commit: `2e3b5572` in `fix/campaign-blocking-run-lifecycle`, integrated as `cbafeb12`.
- T3 [done] Verify uncovered integration paths and recovery within the validated synthetic scope. (S5, S6) Route: integration tests; synthetic scope validated (L18), not evidence of real producers; commit: `3e04968b`.
- T4 [done] Verify bounded presentation QA and document evidence. (S5, S6) Route: fixture QA; r2 commit `09f27caf`, r3 test tooling commit `a36324f5` (439 added lines); evidence and UI limitation in L24.
- T8 [done] Report verified train rejection reason and observed versus required count when proven, with API/UI tests and docs, using a runtime separate from r3. (S5, S6, S10) Route: bounded worker and parent checks; commit: `d03ce852` on isolated branch `feat/campaign-b12-reasons`.
- T9 [done] Prepare and precheck r4 real-history nonpromotable diagnostic under unchanged gates. (S1–S4, S10, S11) Route: bounded worker and parent checks; generator `745fdaab`, proposal helper `85cce4d5`; evidence in L27–L28.
- T10 [done] Run the real diagnostic under the approved bindings and limits in L27 and L29. (S5, S6, S11, S12, S13) Scenarios PASS with explicit CAUTION acceptance; latency PASS (L43). Bounded offline presentation verified with limitations (L47). Route: bounded worker and parent checks; QA commit: `65edb319`.

- T11 [done] Expose the existing operator scenarios CAUTION opt-in in the campaign CLI. (S13) Risk: item 2 (promotion gate opt-in). Route: bounded worker; commits: `f851a987` (test(nautilus): one-line test-double fix for test_on_stop_force_closes_native_open_position) and `6a39628f` (feat(campaign): --accept-scenarios-caution; 206 insertions / 1 deletion across `scripts/run_campaign.py`, `docs/STRATEGY_PROMOTION_WORKFLOW.md`, and new `backend_nautilus/tests/test_run_campaign_accept_caution_cli.py`).

- T12 [done] Verify Performance backend separately. (S14) Backend `/performance` verification evidence in L49; route: parent checks; evidence commit: `20d40711`.
- T13 [deferred] Native RDD review unavailability remains unresolved; no RDD operations for now. The native path has inherited ACLs and the elevated Windows PowerShell 5.1 could not perform the required non-elevated repair; no permissions changed (L49). Judgment Day is not an RDD receipt.
- T14 [done] Complete backend reporting details for Scenarios and Latency. (S14) Functional backend checks and integration verified (L50–L51); commit: `9a4b476a`.
- T16 [done] Fix Lab DB schema validation at startup with a read-only validator, never modifying the actual DB or T5. (S5, S6, S14) Risk item 3: shared contract. Functional backend checks verified (L51); separate commit: `92506ecb`. Native review remains unavailable.
- T17 [done] Correct the single failing paper test fixture and verify the filtered synthetic regression suite within the verified backend scope; no frontend, live or OOS execution. (S5, S6, S14) Fixture commit `bd4b779b`, test-double repair in `111d5f2a`; integrated verification in L55.
- T18 [done] Run real r4 OOS once and confirm paper refusal by the engineering guard (S15) Risk: item 1 (consumes the single OOS look, irreversible). Evidence: L57.
- T19 [done] Synthetic end-to-end campaign through APPROVED_FOR_REAL with real gates, no live processes or orders (S15) Risk: item 2/3. Commit: `6fe87c72`; verifier MET after one correction (L57).
- T15 [done] Complete frontend presentation last, only after the campaign workflow is verified to function fully. (S14, S15) Frontend feature commit `09914df7`; offline Chromium harness commit `1d18f2bb`; evidence in L58.
- T20 [done] Implement the owner-selected OOS profitability floor and per-campaign approved policy. (S16, S17) Risk: item 3. Commit: `dd11a083`; recheck in L61.
- T21 [done] Refuse unsigned testnet manifests in the low-level driver path (`driver.py:1238-1246`) (S16) Risk: item 2. Commit: `25604f59`; recheck in L61.
- T22 [done] Correct `robustness_gate.py:469` CAUTION attribution message (S16). Commit: `8b482df4`.
- T23 [done] Integrate origin/master into feature branch and re-verify (S16) Risk: item 5. Integration merges: `5e15b542`, `5dd38cb2`, `5e3be7af`; final tip tree equals master (L61).
- T24 [done] Split branch into chained PRs and deliver on owner confirmation (S16). Delivery and slice limitations in L61.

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

### L17 — Integrated lifecycle and runtime identity

T6 is done in `216b4f00`, integrated as `013681f7`; T7 was integrated as `cbafeb12`. The T6 recheck passed 112 tests and six independent probes; the prior baseline had four failed and two passed. Persisted `cleanup_unconfirmed` prevents a replacement claim after wrapper and owner death; a clean timeout permits retry. The probes used sequential real Windows children.

The r3 runtime is `013681f7` plus the existing uncommitted T5 product diff. `git diff -- backend_nautilus/approval/true_wfo_checkpoint.py backend_nautilus/campaign/machine.py | sha256sum` = `73c76867a206050c435398eeec2723a2b2c354be656212a32f409bb07729c8ab`. T5 remains independently unverified under L10.

### L18 — r3 progress and synthetic integration scope

r3 job75 verified the exact approved binding and preflight; job74 passed 112 integration tests. Job76 is running optimization: its first real `RUNNING` state verified the owner/child relationship and age 14476 ms. Job77 frontend passed 187 tests across 27 files.

T3 synthetic scope was validated using existing `448fcc67` and new `test_campaign_engineering_post_mc.py` (parent: 2 passed): temporary synthetic receipts for scenarios ROBUST and latency PASS/FAIL, reopen transition hashes and no extra dispatch through `LATENCY_PASSED` or `CANDIDATE_REJECTED`, with no OOS. This is not evidence of real producers. Commit remains pending until r3 runtime is stable. T4 real UI verification was pending at this point; see L19.

### L19 — Intermediate real r2 presentation

The parent observed a real pre-Replay r2 SQLite backup with `quick_check` OK; six reader tests passed. API report, run-report and transitions returned HTTP 200 on the redacted r2 copy, with no performance claimed. The browser harness initially failed on a duplicate hash locator; after scoping it, the rerun passed for the real r2 `CRIBADO_PASSED` state, optimization winner, state, YAML, transition cells and unavailable performance offline. Vite was stopped. This is distinct from the synthetic HTTP 200/409 checks in L8.

Intermediate T4 presentation is checked; r3 final presentation and campaign results remain pending. If reached, external operator scenarios and latency producers must be run separately per the runbook. No OOS.

### L20 — r3 optimization and Cribado

Job76 completed optimization in 42m34s: COMPLETE, PASS, winner `p0000`. All five metric hashes were verified. Both fresh Replay points had 77 trades, adjusted 280.95381718854253 and `max_drawdown_abs` 18.212369935351944; the full `p0000` ledger equals the corrected standalone. Engineering only, not promotion evidence.

Job79 performed six individual transitions through `CRIBADO_PASSED`; all present gates PASS. Static and smoke were linked, not integrity reverified. `YAML_HASH_MATCH`, barrier and bindings were checked, and the T5 product diff was unchanged. Job80 launched fresh dual Replay; no verdict yet.

### L21 — Fresh dual Replay

Job80 completed fresh dual Replay in 36m41s: PASS, integrity checked and transition linked, with `YAML_HASH_MATCH` and barrier verified. Both models had 77 entries with identical times and prices, 63 TP1 and 14 SL each; all 77 exit prices and times differed. The native full ledger matches `p0000`; adjusted native 280.95381718854253 versus legacy 251.14592402854183. Engineering only, not promotion evidence.

Job81 fixed WFO is running; no verdict recorded yet.

### L22 — Fixed WFO

Job-81 completed in 46m53s at `WFO_PASSED`; gate integrity, transition link, both artifact hashes, approved YAML and guard were verified. Each model had 3/3 positive internal validation windows within the approved IS, with 12/16/13 trades. Native results were 17.2493/75.8825/69.7156 USDT and legacy results were 12.2375/69.7055/72.4654 USDT. Engineering evidence only, not promotion evidence.

Job-82 True WFO launched; no verdict yet.

### L23 — True WFO terminal rejection

Job82 completed in 30m35s: `true_wfo` FAIL, job COMPLETE and `CANDIDATE_REJECTED`. Integrity, transition, DB guard and YAML were verified; the copy `quick_check` was OK. The real run stopped as required at terminal rejection.

All three first-train Cribado points had 16 trades; only mandatory `p0000` Replay was VALIDATED, with 16 trades below the approved 20 despite +76.4338 adjusted. See `optimization_policy.py:158–187` and `true_wfo.py:299–327`. Folds 2/3 `p0000` had 25/27 train and 10/12 forward trades per model. The missing first winner makes both model aggregates INCONCLUSIVE and the overall verdict FAIL; DSR .934984 was not the cause.

Fourteen selection and six validation dispatch outcomes were PASS (accepted executions, not campaign verdicts); nine train/forward and three first-screen metric hashes were checked. This is not T5 independent certification. No retry, promotion or OOS.

Delivery review burden is approximately 18k lines across 129 commits. Preserve slice boundaries for the delivery decision; no publishing.

### L24 — Bounded r3 presentation QA

On isolated real r3 redacted data, three GETs returned HTTP 200 and 13 reader checks passed after resolving 409 harness-only provenance reads via an exact caller/window/path guard. Chromium offline PASS, with performance blocked; Vite was stopped. Confirmed `CANDIDATE_REJECTED`, FAIL with no first-fold winner, `p0000` in each of the latter two folds, 14 selection trials, eight DB-wide validation runs (six True WFO), 22 returns and DSR 0.9350. No live or OOS.

UI limitation: the first fold shows FAIL and unavailable but does not expose 16 versus 20; that cause was determined separately from evidence. T4 bounded presentation QA is done in `a36324f5` (439 added lines of test tooling). T5 and the prior integrated verifier remain blocked.

Current slice boundary: 18412 authored lines across 130 commits as of `a36324f5`. Preserve slice boundaries for delivery; no push.

### L25 — User request

esto lo ibas a hacer, ya que no tenemos una estrateiga comprobada que tenga rentabilidad, tu ibas a asumir una estrategia de papel que pase por las pruebas faltantes: Falta recorrer con datos reales sensibilidad, Monte Carlo,
 escenarios y latencia dentro de una misma campaña. También quedan pendientes dos verificaciones independientes.
claro, pues continua:  Mi recomendación es corregir la explicación de los rechazos y preparar una nueva estrategia de diagnóstico r4, con
 suficiente actividad en todas las ventanas, manteniendo intactos los criterios de aprobación.

No new verifier attempts are authorized by this wording.

### L26 — Rejection explanation and r4 precheck

T8 is done in `d03ce852` on isolated branch `feat/campaign-b12-reasons`. The public synthetic `/report` covered positive PnL with 16 versus 20 and absence of a reason for PnL-only rejection; 170 pytest passed with one warning. The parent differential checked the old/new verified panel on seven cases: six projections were identical after removing the additive field; 189 Vitest passed. Frozen r3 was not recertified under another source identity.

Job85: r4 fixture `65d860c4`, actual Cribado 223 signals. Fixed-window counts: 59/18, 48/73, 57/55; true-WFO counts: 42/15, 43/12, 38/39. No PnL was used. A more balanced alternative is being explored; no configuration is approved.

### L27 — Balanced r4 proposal

T9 generator `745fdaab`; proposal helper `85cce4d5`; balanced output `results/b12-engineering/r4/balanced`. Job86 produced 133 real Cribado signals (no economics): fixed counts 38/18, 41/31, 39/32; true-WFO counts 25/15, 32/12, 34/21. Jobs 87/89/90 fresh standalone native one-day runs had three identical entries and distinct TP prices across .54/.55/.56 for all three; YAML hashes were verified. Job88 standalone 38-day run is pending.

Only proposed parameter changes versus r3: optimization/OAT axis `take_profit.value` ±.01; empty `parameters` preserved, brief logic updated. Proposed, not approved: config `558f84bb8eaa651c57e30063a91f4422e85d0140de79566beadbad52ed7c71ba`, YAML `f9956cdc5f96fea78f608f13bce5e7fc9f5469cbebc24aa5116b8519ddd9e350`, params `06fd8b29604bd4d2420651aede86b80f4c985604eb3c89eea4b0ab949960724a`.

### L28 — Standalone r4 precheck

Job88 standalone 38-day native Replay completed in 17m51s, VALIDATED, with matching YAML hash. It produced 133 closed rows: 125 TP1 and 8 SL; each gross reconciled. The adapter accepted the rows; this is not an MC verdict. Counts in L27 were confirmed across 12 internal segments in one continuous Replay, not independent fold runs. The initial diagnostic used milliseconds; actual native `entry_time` is in nanoseconds, and the checking was corrected. No edge or campaign verdict is established.

### L29 — Isolated r4 authorization

«Aprobar y ejecutar el diagnóstico aislado» to «¿Aprobás registrar y ejecutar `b12-engfix-r4` / `b12-engfix-long-r4` con la propuesta `558f84bb…`, YAML `f9956cdc…` y parámetros `06fd8b29…`? Son 500 USDT simulados, 5×, tamaño fijo 150 USDT, SL 0,40 %, TP 0,54/0,55/0,56 %, DSR > 0,95 y los demás filtros de r3 sin cambios. Las dos verificaciones independientes pendientes siguen sin certificar.» «Base nueva no promocionable. Desde optimización hasta latencia si los filtros lo permiten, con productores externos. Sin OOS, paper ni órdenes.»

### L30 — r4 registration, optimization and Cribado

Job91 explicitly registered r4 in protected DB `b12-fixture-r4.db`; preflight and approval hashes matched exactly. Job92 COMPLETE PASS in 41m21s; five metrics hashes checked. Replay `p0000` had 133 trades, adjusted 401.06890294168005, with an exact native ledger match versus the independent run; `p0001` had 133 trades, adjusted 391.52626661168114. Winner `p0000`, no config switch. Engineering only, not promotion evidence.

Job93 checked six individual transitions through `CRIBADO_PASSED`, `YAML_HASH_MATCH`, and Cribado integrity/link. Static and smoke were linked, not integrity reverified. Job94 dual Replay launched.

Correction to L20–L23: the earlier reusable guard command referred to the r2 DB rather than r3. The actual `b12-fixture-r3.db` guard was successfully rechecked after r3 rejection; r4 uses a DB argument and verifies the exact filename.

### L31 — r4 dual Replay and fixed WFO

Job94 dual Replay PASS in 35m31s. Both models had 133 trades, 125 TP and 8 SL, with identical entries and all exit times and prices different. The native ledger matches the standalone run. The MC adapter accepted both; this is not an MC verdict.

Job95 fixed WFO completed in 53m50s; both hashes, integrity/link and guard were verified. Both models had 3/3 positive validation windows with 18/31/32 trades: native 40.09/107.26/109.91 and legacy 29.63/104.21/102.09. Job96 true WFO launched.

### L32 — r4 True WFO

Job96 reached `TRUE_WFO_PASSED` in 45m03s. Both aggregates PASS; `p0000` was selected in each fold, achieving 25/15, 32/12 and 34/21 train/forward trades. DSR 0.9914868349273869, 48 returns, 15 trials. Fifteen Replay metrics hashes were verified; SQLite recorded 15 selection and 9 validation outcomes as PASS; guard and link OK. This is not independent T5 certification.

The migration peer was notified before job97 sensitivity/OAT in the same C: environment. No sensitivity verdict yet.

### L33 — r4 sensitivity and pause

Job97 reached `SENSITIVITY_PASSED` in 1h03m. Integrity/link and sealed artifact hash were checked; guard and bindings OK. DSR 0.9999894480232207 with 18 trials from the ledger (> approved 0.95). OAT PASS at threshold 0.5: 2/2 robust neighbours, 0 invalid. `p0000`: 133 trades, 401.0689; TP .54: 133 trades, 391.5263; TP .56: 130 trades, 383.6761. Bootstrap PnL median 401.49, CI 356.36–438.89; what-if high fee 362.31, missed signal 378.26. Engineering only, not promotion evidence.

No campaign subprocess remains. T10 is paused awaiting migration session release before Monte Carlo; no D:.

### L34 — Migration and Monte Carlo

Migration: common Git `D:/RTB-Flow/.git`, same worktree `feat/campaign-post-wfo-e2e` at `541f70ab`; Python `D:/RTB-Flow/.venv-nautilus/Scripts/python.exe` with Nautilus 1.231.0. The 27-slot hash `c8a6bfa8ef1f62c8`, replay identity and engine provenance matched sealed True WFO. The five pre-existing T5 files were preserved; no independent verdict, retry or commit was authorized.

Job-98 official dual Monte Carlo PASS in ~9s: 133 trades per model, `MONTE_CARLO_PASSED`, DSR minimum 0.95. Snapshot seal `cbeee494c8e44650d091577898479d397d08e8a660eaa97f0f528bc488823c40` verified.

### L35 — Scenario and fidelity blocker

Job-99 real scenarios aborted at baseline with exit 5 after 25m47s: `summary_environment_mismatch` referred to the old Python path. No receipt or gate verdict; preserve outputs. Job-100 replacement PR fidelity summary `r4/fidelity-post-migration.json` failed with exit 1: 189 passed, 1 failed, 18 deselected. `test_on_stop_force_closes_native_open_position` lacked `_last_bar_close_ms` on its test double. No production edit; test-only correction and full gate rerun remain pending. No Escenarios retry until fidelity is green; no promotion or real/paper/testnet orders.

Owner resumed: «con mi autorizacion inicia!!!»

### L36 — Fidelity correction and gate rerun

A one-line test-double-only fix initialized `_last_bar_close_ms=0.0`. RED: `AttributeError`; GREEN: 5 passed. Differential: 4 before/after. Job-1 PR fidelity: 190 passed, 18 deselected, 11 warnings, exit 0; `get_gate_status` passed without forced CI data.

### L37 — Real scenarios and stop

Job-2 ran three fresh real Replays with approved bindings in 1h, validation `VALIDATED`, native. Baseline adjusted 401.0689; fee shock 341.87 (85.24%); 5x slippage 319.63 (79.70%). Both scenarios passed the 50% floor (2 passed, 0 failed), but the latter was below the 80% ROBUST requirement: valid `CAUTION`, exit 4.

Receipt `r4/results/scenarios_campaign_458bcd4a31a73ee716c4fcf3ac55d2076b8116e01eccd17d9dddb6129ffed68e_fidelity01/scenarios.json`, SHA256 `32b27fe9f4f52b7b745daed9c2e049e35f9132526bfe462f6dd775663dacb262`, matches the approved YAML, window and economics. SQLite remains `MONTE_CARLO_PASSED`, with no persisted scenario or latency runs. Stopped under authorization pending owner direction: no latency, OOS, gate changes or retries. This is diagnostic evidence, not promotion evidence.

### L38 — CLI acceptance diagnosis and owner choice

`StageInputs.accept_scenarios_caution` (backend_nautilus/campaign/driver.py:491, used at :1763/:1772 by ScenariosGate, recorded as details.accept_caution_opt_in) exists but scripts/run_campaign.py builds StageInputs (~line 137) without any way to set it, so a bound fresh CAUTION receipt can only map to FAIL from the CLI.

«Agregar la opción y aceptar CAUTION (recomendado)» «Agrego `--accept-scenarios-caution` a la CLI, con pruebas y docs, sin cambiar umbrales. Después registro Escenarios en r4 con tu aceptación explícita, que queda en el recibo, y corro Latencia real 0/30/80 ms. Sin OOS ni órdenes.»

### L39 — Exact CLI opt-in spelling

Independent verification found argparse accepted abbreviated CAUTION opt-ins and could persist PASS without the full explicit flag; baseline rejected them. The CLI now rejects uniquely resolving partial spellings while preserving other option abbreviations. Focused tests cover rejection without execution or SQLite/receipt mutation. T11 remains in progress pending independent disposition. Advisory follow-up outside this slice: `backend_nautilus/live/robustness_gate.py:469` warns that the environment variable is set even when acceptance came from the CLI.

### L40 — Approval resume compatibility

Independent verification found that strategy approval resume forwards a namespace without `accept_scenarios_caution`, causing `AttributeError` in `run_candidate`; the same case passed on baseline `541f70ab`. The adapter now defaults an absent attribute to `False`, without adding an approval CLI flag. A stubbed regression verifies the default. Locally the approval CLI changed from 17 passed/1 failed to 18 passed; the five-file regression changed from 295 passed/1 failed to 297 passed (one new test). T11 remained in progress pending independent disposition at this point; no campaign was run.

### L41 — T11 independent verification

Round 1 found abbreviation `--accept-scenarios-cautio` opting in (fixed, L39); round 2 found the approval-resume caller crash (fixed, L40). Round 3 in a clean worktree at `541f70ab` with only T11 applied: claims 1–5 MET. Compatibility includes approval resume with `accept_scenarios_caution` False; CAUTION passes only with the full flag and recorded `accept_caution_opt_in` true, and fails without it; REJECT and INCONCLUSIVE never pass. Exact spelling and existing abbreviation parity hold across all subcommands; thresholds, identities and Cribado hashes are unchanged; docs are accurate. Parent baseline RED: 5 failed, 2 passed; candidate: 297 passed across five campaign/approval test files.

Advisories: the private argparse hook works on Python 3.14.4 but is not a public contract; recheck on Python upgrades. `backend_nautilus/live/robustness_gate.py:469` names `ROBUSTNESS_GATE_ACCEPT_CAUTION` even when acceptance came from the CLI (follow-up; frozen during r4). Native review (RDD) was unavailable: `gentle-ai review mode status` reported the clone-local review mode path unsafe (ACL) after migration; not fixed.

### L42 — r4 Scenarios registration

Protected SQLite backup `r4/backups/pre-scenarios-step.db` had `quick_check` OK before the step. One official `run_campaign.py run ... --max-steps 1 --dsr-min 0.95 --accept-scenarios-caution` advanced r4 to `SCENARIOS_PASSED`; status shows scenarios present, integrity_checked, linked_to_transition, verdict PASS. Gate artifact SHA256 `32b27fe9f4f52b7b745daed9c2e049e35f9132526bfe462f6dd775663dacb262`, details `{"accept_caution_opt_in": true}`. Owner explicitly accepted CAUTION (S13).

Real latency sweep 0/30/80 ms (legacy bar exits, 500 USDT, 5x, same IS window and staged YAML) launched to `r4/results/<staged>_latency01`; no latency verdict yet. T5 product diff hash unchanged `73c76867...`. Slice boundary: 19,283 authored changed lines in 138 commits on `feat/campaign-post-wfo-e2e` since `origin/master`; delivery shape to be chosen with the owner, no push.

### L43 — r4 latency and preliminary presentation QA

Parent-reported real latency registration: one official step exit 0 `STEP_LIMIT`, state `LATENCY_PASSED`; `pre-latency-step.db` quick_check OK; latency receipt SHA256 `e5fbbc4187e42de60c1b235bce3097e21b3f31ab42ba3631d3278a7d64903fa7`, integrity_checked and linked_to_transition true, six guards present. T10 execution is done; presentation remains pending.

The protected r4 SQLite backup had quick_check OK; source SHA256 `fcf83505d34c975ca4bd13dc0b752740fd9553fe44c6b5d9048127c0e00e78a7` was unchanged before and after. Source `-wal` and `-shm` sidecars were present afterward and were not removed; their prior presence was not checked. r2/r3 preservation checks passed before and after (6 + 7 tests each).

The first bounded r4 reader attempt reached transitions HTTP 200, but report and run-report returned HTTP 409: `invalid true WFO dispatch evidence`, caused by `progress identity mismatch` (`backend_nautilus/campaign/machine.py:341–356`). The cause of the mismatch is not yet isolated; this may reflect the QA runtime rather than corrupted evidence. No successful bundle or browser presentation is claimed, and no Vite server was started.

### L44 — r4 presentation diagnosis, incomplete

With the authorized Rust runtime, a sanitized in-memory diagnostic observed all three GETs HTTP 200, followed by fail-closed `forbidden read attempted` and no bundle. The rejected read originates in Monte Carlo evaluation via `funding_rates.table_meta()` → `load_table()` (`backend_nautilus/backtest/funding_rates.py:135`): that loader reads the whole funding table, whose date coverage was not inspected under the no-OOS boundary. It was not preloaded to evade the observer. The temporary exception-reporting patch was removed; no browser verification is claimed. Reader tests: r4 1 passed; r2+r3 13 passed. Presentation, redaction and stage-detail verification remain pending.

### L45 — Unavailable-funding presentation capture, browser pending

Owner approved an isolated presentation-only absent-funding path, without changing observer, identity or gate checks. The real loader used a verified nonexistent QA-local path and restored its singleton. With the Rust 27 runtime, real report, run-report and transitions returned HTTP 200; the observer completed without a violation and emitted a redacted bundle. This is unavailable-funding presentation evidence only, not a funding assessment. The report shows LATENCY_PASSED, 12 PASS gates and scenarios `accept_caution_opt_in=true`; later promotion gates are absent. MC reports funding stress not applied for lack of verified exposure. R4 tests: 3 passed; r2+r3: 13 passed. Initial test-first run failed at collection because the new helper did not exist, not a behavioral RED.

Offline browser remains unverified: the authorized Python lacks Playwright (`ModuleNotFoundError`). The attempted Vite process exited because port 5199 was already occupied by another process; the readiness response belonged to that existing server, which was not stopped. The failed Vite log also announced dependency re-optimization before the port error; any Vite-owned cache effect was not inspected or removed. No screenshot or UI omission finding is claimed. No OOS or promotion was performed.

### L46 — Reader preservation check; browser still pending

`D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B -m pytest -p no:cacheprovider --tb=short backend_nautilus/tests/test_engineering_r4_reader.py` exited 0: 3 passed. The programmatic Vite/Node harness, browser assertions, screenshot, UI omission assessment and port-closure check remain pending; no browser presentation is claimed.

### L47 — Bounded r4 offline presentation verified

Superseding the pending presentation notes in L43–L46: parent job-4 Node Playwright Chromium passed against isolated programmatic Vite at `127.0.0.1:15249`, exit 0, with the port closed afterward. An independent verifier PASS covered the recorded offline presentation. Reader checks: r4 3 passed, r2/r3 13 passed; Node 6 passed. Three redacted responses were HTTP 200: `LATENCY_PASSED`, 12 PASS gates and 13 transitions, `p0000` and the correct minted hash. Static and smoke were not integrity reverified.

Monte Carlo shows both models PASS, 133 trades each and 1000 simulations; funding stress was not applied. The unavailable funding loader was presentation-only: `replay_identity` still hashes the whole funding file, so this is not proof of byte isolation. Scenarios show PASS and opt-in true; Latency shows PASS and age_days only. The API omits the original CAUTION, individual scenarios and 0/30/80 metrics. The latency sweep used `bar_close_heuristic`, not native. Performance, websockets and external fonts were deliberately blocked. `results/b12-engineering-ui/r4/campaign-r4.png` shows IS/transition panels only.

QA tooling commit `65edb319` is a separate 365-line slice; immediately after it, 19,648 authored changed lines in 139 commits lay since `origin/master`. Preserve slice boundaries; no publish. This is neither promotion nor T5 proof; no OOS execution.

### L48 — User request and isolated verification choice

continua!! resuelve:  ### Qué queda pendiente

 1. T5 — Persistencia y recuperación de despachos: continúa bloqueada, sin nuevos intentos autorizados.
 2. Completar la presentación detallada de Escenarios y Latencia.
 3. Verificar Performance por separado.
 4. Resolver la indisponibilidad de la revisión nativa RDD.
el tema del frotnend lo dejamos para el final, cuando todo el flujo de campana este perfecto funcionando al 100%!!!

«Sí, una verificación aislada (recomendado)» «Comparar los archivos con el commit base, probar persistencia y recuperación con SQLite temporal y detenerse si no hay veredicto.»

Exactly one new independent isolated T5 verification is authorized for the current five changes, using file contents at `79fd6244` as baseline, not the mutable Git index. Stop if no verdict. T12–T15 track the remaining work; frontend is last after the workflow is verified. RDD requires non-elevated Windows PowerShell 5.1; the current session is elevated. No new OOS or production authorization; routes and commits remain pending.

### L49 — Verification and backend Performance

The single T5 verification `mxm0fro4-10-ousd` was marked completed but delivered only: 'Verification is still running. No S7 verdict yet.' T5 is blocked: no relaunch, no proof and no T5 commit.

Backend `/performance` was verified separately: pytest on `test_campaign_performance.py`, `test_campaign_performance_hardening.py` and `test_campaign_jd4_performance.py` passed 91 tests with one Starlette deprecation warning. A minimal TestClient used the protected r4 snapshot with its hash unchanged, the r4 inventory guard, r2 `observe_reads` only, and `campaign_actions._RESULTS_ROOT` set to r4 results. GET `/performance` returned HTTP 200; no OOS verdict. Replay and WFO were PASS, with three WFO folds.

The native-bracket `nautilus_trade_fill` run used 500 USDT and 5×. `snapshot_verified` rows: 133 (125 winners); equity points: 449; `total_pnl` 421.42742215168; `total_pnl_pct` 84.28548443033601; WR 93.98496240601504; last equity 921.42742215168; residual 5.68e-14. All entry and exit prices and quantities were positive, exits were at or after entries, and equity was ordered. This is separate from the legacy latency sweep and is not promotion evidence.

T13 remains blocked: the native path has inherited ACLs; elevated Windows PowerShell 5.1 cannot run the required non-elevated repair. No permission changes were made. T14 is investigating; T15 remains deferred.

### L50 — Stress details and Lab schema validation

T14 targeted implementation: initial RED had 11 failures from the missing route and 12 passes. Independent checks found three false HTTP 409s: custom multiplier names, nullable inconclusive latency, and INCONCLUSIVE without a transition. Correction RED: 4 failed; GREEN: 29 passed. Performance preservation: 48 passed. Independent rechecks: 3/3 MET. Integration remains pending.

Protected r4 GET `/stress-details` returned HTTP 200 with the snapshot unchanged. Scenarios CAUTION was separate from gate PASS, with opt-in true and ratios 0.8523852492782029 and 0.7969573900077677. Latency used bar-close at 0/30/80 ms, 133 trades each, with 80 ms judged.

Combined Lab check: 125 passed, 2 failed. At `backend/storage/database.py:700`, startup reported `Lab database schema incomplete: campaign_dispatch_ledger missing columns: (outcome, CHECK; initialize with Data`. T16 tracks the read-only validator fix; never modify the actual DB or T5. Separate commit pending.

### L51 — T14 and T16 functional backend verification

T16 RED: 3 failed, 8 passed; GREEN: 11 passed. The first independent setup excluded T14 but found Lab import drift and ran zero probes. A fresh isolated `D:/RTB-Flow/.worktrees/b12-t16-check` used only the two T16 files on `20d40711`, byte-compared: independent baseline 4 failed/4 passed versus candidate 8 passed; suite 11 passed. No migrations; usual WAL was preserved. Existing DELETE-to-WAL behavior remains.

Combined integration now passed 131 tests with one Starlette deprecation warning. T14 functional backend commit `9a4b476a` and T16 commit `92506ecb` are separate slices, 444 and 56 diff lines respectively. T12 evidence commit is `20d40711`.

Native T16 assess was high; inspect was blocked `authority-unavailable` by unsafe clone-local ACL. No mutation or automatic retry; supported non-elevated repair is required. Before the tracker, there were 20,267 lines in 143 commits. No push, no T5 verification, frontend unchanged.

### L52 — Owner direction, historical anchor and remaining corrections

resuelve lo que sea competncia de nuestro proyecto!!! si no funciona rdd por el momento, pues dejlo ahi.... para eso tenemos agrente verify y la skill dia del juicio!!! que mas falta o ya esta todo 100% funcional?

Owner choices: «Anclar r4 y corregir T5 (recomendado)» and «Aceptarlo como diseño (recomendado)». The archive `archive/b12-r4-replay` at commit `86bf234c84fb4424a74e41ebce87085eaab30012` and frozen source diff SHA256 `73c76867a206050c435398eeec2723a2b2c354be656212a32f409bb07729c8ab` are a historical reproducibility anchor only, not a pass or independent T5 certification. T5 remains in progress; T13 is deferred, with no RDD operations. Judgment Day is not an RDD receipt.

Judgment Day A-001/B-001 identity incompatibility was explicitly accepted unchanged. A-002 unverified forward trades and B-002 repeated DSR under the writer lock belong to the first correction batch. A-004/B-003 missing ENGINE_ERROR warning was not part of that Judgment Day batch; it was separately authorized in the previous choice description. A-003 is a duplicate lower-severity observation. None of these statements marks a correction or check done.

Job-8 filtered synthetic regression summary: 2967 passed, 1 failed, 4 skipped, 8306 deselected, 380 warnings; shell tail masked the pytest failure. Isolated selector `backend_nautilus/tests/test_paper_smoke.py::TestMoneyStringRegression::test_native_trades_for_metrics_converts_money_strings` exited 1: the `SimpleNamespace` fixture is missing `native_order_events` in `native_trades_for_metrics`. T17 tracks the fixture correction and filtered synthetic regression; neither was verified at this point (see L53). No frontend, live or OOS execution is authorized by T17.

### L53 — Bounded Judgment Day corrections and Paper fixture

Round 1: RED three failed, then 30 passed. Both judges verified JD-A-002; for JD-B-002 Judge A verified but Judge B found a regression: a sealed artifact could change while waiting for the writer lock. Round 2 reproduced synthetic tampering and deletion. The isolated fix rechecks verified digests and dispatch bindings at finalization without DSR under the lock; both judges verified JD-B-002. Final parent job-9: 42 passed, exit 0.

JUDGMENT: APPROVED for the bounded fixes on `976f8c24e888212c8736b8fa42c6bf3be9c5875d`, not for cross-revision compatibility or ENGINE_ERROR. Filesystem mutation after the final recheck is outside the SQLite guarantee. The owner accepted the Replay policy limitation; historical anchor `86bf234c84fb4424a74e41ebce87085eaab30012` is retained. The separate ENGINE_ERROR correction is in progress; T5 is not done.

T17 fixture fix: `bd4b779b`. The exact selector in L52 was RED with exit 1 / 1 failed and GREEN with exit 0 / 1 passed; the parent verified the full synthetic Paper file with 26 passed and 2 warnings. The filtered synthetic suite remains pending on the final combined candidate. No RDD, frontend, actual OOS or promotion.

### L54 — ENGINE_ERROR follow-up and combined regression

ENGINE_ERROR follow-up `f8c41cde` was verified in isolation: a confirmed nonzero persisted and was preserved after reopen/retry; unknown stayed unset; the logical invocation timestamp was preserved (injected `123456789`). Verify recheck: 2 passed. Seven files were integrated byte-identically onto the campaign feature branch at `bd4b779b`; archive `86bf234c` remains intact.

Job-10 filtered synthetic regression: 2985 passed, 1 failed, 4 skipped, 8306 deselected, 380 warnings; pytest exit 1. Its only failure was `test_campaign_events.py::test_checkpoint_event_and_gate_are_atomic[PASS-true_wfo-WFO_PASSED]`: DID NOT RAISE `IntegrityError` because the test double lacked the capture keyword. A one-line test-double-only fix retained identical assertions; the exact selector was RED then GREEN, and the parent checked 22 event tests passed.

Job-11 filtered synthetic regression is running; no verdict yet. T5 and T17 are not done. No RDD, frontend, actual OOS or promotion.

### L55 — Integrated backend verification and slice boundaries

Job-11 integrated filtered synthetic suite: 2986 passed, 4 skipped, 8306 deselected, 380 warnings in 566.88s; actual pytest exit 0. T5 and T17 are done for the verified backend scope.

Feature slice `111d5f2a`: 301 insertions / 23 deletions, atomic verification including the event test double. Feature slice `6761966f`: 58 insertions / 1 deletion, confirmed failures and contract. Seven files match verified `f8c41cde` byte-for-byte, with the additional test-only signature repair. T17's fixture is in `bd4b779b` and its test-double repair in `111d5f2a`. Preserve these slice boundaries. Before this tracker, the feature branch contained 20620 authored changed lines across 147 commits; no push.

Historical archive `86bf234c` and the accepted policy remain unchanged: previous revisions are not valid on newer Replay code. T13 remains deferred and T15 pending. No actual OOS, paper, testnet, promotion or market executions, nor builds, were performed as part of this final verification.

### L56 — Full campaign flow and bounded owner choices

«continua!!necesito tener el flujo campana operativo en su totalidad!!»

«Correr OOS real de r4 (recomendado)» «Un Replay Nautilus fresco sobre la ventana reservada, registrado con --max-steps 1. Luego compruebo que el paso a paper queda rechazado por diseño. Sin órdenes.»

«Campaña sintética hasta APPROVED_FOR_REAL (recomendado)» «Base aislada, evidencia simulada y gates reales hasta APPROVED_FOR_REAL. Sin procesos live, sin órdenes y mainnet sigue apagado.»

The six `b12_eng_*` triggers refuse `APPROVED_FOR_PAPER` and later states by design (S4). This supersedes the earlier no-OOS constraint only for r4's single real OOS look. No paper, testnet or mainnet execution and no orders are authorized. T18 and T19 are pending; T15 remains last.

### L57 — Real OOS and synthetic full ladder

The r4 OOS ran from anchor worktree `D:/RTB-Flow/.worktrees/b12-r4-anchor` at `86bf234c`; replay identity equal to r4 true WFO evidence: True. Data coverage was 56/56 days for aggTrades, klines, OI and liquidations. Backup `pre-oos-step.db` had `quick_check` ok. One official step exited 0 with `STEP_LIMIT`, advancing to `OOS_PASSED`: gate id 13 PASS, artifact SHA verified, transition `LATENCY_PASSED` -> `OOS_PASSED` linked, and the OOS look consumed with verdict PASS and `gate_result_id` 13.

The validated native-bracket `nautilus_trade_fill` Replay used 500 USDT and 5x: 8 trades, total PnL -1.139 USDT (-0.228%), win rate 50%, PF 0.927 and max drawdown 1.595%. FINDING (owner decision, not changed): `OosGate` passes on VALIDATED classification without a profitability threshold, so a losing OOS still yields `OOS_PASSED`. IS 133 trades +84% versus OOS 8 trades -0.23% shows the hindsight fixture has no edge, as declared.

On protected copy `paper-guard-probe.db`, the paper guard probe with `--accept-scenarios-caution` evaluated `approved_for_paper`; the trigger aborted with `engineering database refuses paper-or-later advancement`, exit 2. State remained `OOS_PASSED`, with no new gate row or transition (14). Backup `post-oos-step.db` was ok.

T19 synthetic ladder commit `6fe87c72`: verifier MET after one correction. Unsigned/legacy evidence through `execute_library` leaves DB/WAL unchanged; the signed ladder reaches `APPROVED_FOR_REAL`; the mainnet guard refuses with exit 2. Advisory: the low-level driver accepts unsigned testnet manifests only from internal callers, not CLI/API (`driver.py:1238-1246`). T15 is now in progress.

### L58 — Frontend stress presentation

T15 is done: frontend `campaignApi`, `useCampaignData`, `StressPanel`, `CampaignReportPage` and tests are in `09914df7`; the offline Chromium harness is in `1d18f2bb`. Focused Vitest RED: 7 failed, 183 passed; GREEN: 190 passed. Broad campaign and pages: 255 passed after the identity test was updated to assert that the fifth `stress-details` request uses the same encoded IDs. Full frontend Vitest: 155 files, 1412 passed.

Real r4 `stress-details` captured from the protected snapshot returned HTTP 200; snapshot SHA remained unchanged (`c066e4fe...`). Offline Chromium using programmatic Vite at `127.0.0.1:15249`, deny-by-default with websockets and performance blocked: 7/7 unit tests and browser PASS. Screenshot `campaign-r4-stress.png` shows gate PASS versus receipt CAUTION, opt-in Sí, fee_shock 85,24% and slippage_5x 79,70% (project format, no space before %); latency 0/30/80 ms, 133 trades, `bar_close_heuristic`, judged 80 ms. The initial browser failure was a wrong parent expectation of a space before %, not a UI defect.

Open owner decisions: an OOS profitability floor (`OosGate` passes losing OOS); the low-level driver's acceptance of unsigned testnet manifests from internal callers only; RDD remains deferred; and delivery shape for 21072 authored lines across 153 commits. No push.

### L59 — Owner request and delivery choices

«con que vas a contnuar o que queda pendiente?»

«Endurecer gates: piso OOS + firma (recomendado)» «Ítems 1 a 3. Te propongo el umbral OOS con evidencia antes de implementarlo; firma y advertencia los hago directo, con pruebas.»

«Preparar la entrega en PRs» «Integrar origin/master, resolver conflictos, dividir en PRs revisables y verificar. Push y PR quedan para tu confirmación.»

Edits under `backend_nautilus` change Replay identity for future campaigns only; r4 remains anchored at `86bf234c`.

### L60 — OOS policy evidence and integration verification

Explorer evidence: `OosGate` (`backend_nautilus/campaign/backtest_gates.py:96-124,632-744`) has no profitability check. Apply the floor after `_replay_verdict` only when it returns PASS; never turn INCONCLUSIVE into FAIL. The policy belongs in approved parameters via `backend_nautilus/campaign/authoring.py:443-567`, bound to `approved_params_sha256`, and must be resolved before reveal (`backend_nautilus/campaign/driver.py:1443-1479`). Absent policy means historical no-floor behavior. Reporting re-derivation (`backend_nautilus/campaign/reporting.py:378-393,691,1609`) must match. PF Infinity is irrelevant to the chosen design; use `total_pnl_haircut` and `total_trades`.

Job-13 integration: filtered Nautilus suite 2989 passed, 4 skipped, exit 0; frontend 207 files and 1734 tests passed. Backend Legacy collection produced `ModuleNotFoundError: requests` under `.venv-nautilus` on both `origin/master` and feature (environmental); rerun with system Python pending. Cribado hashes unchanged after merge on feature, integrate and master: Python `58fcc43c78e8010e`, Rust `c8a6bfa8ef1f62c8`.

### L61 — Gate hardening and delivery

T21 had one correction batch after verifier findings on changed-and-restored bytes and invalid policy `ValueError`; recheck MET. T20 reserves `campaign_oos_policy` and requires at least 10 trades and `total_pnl_haircut > 0`: fewer trades are INCONCLUSIVE and nonpositive PnL fails. The policy is mandatory for new approvals at authoring, intake, revised approval, CLI and HTTP raw-body boundaries; duplicate keys are rejected. Legacy behavior is unchanged: the eight-trade losing legacy case still passes. One correction batch addressed five blockers; recheck 5/5 MET.

Route baselines gained observability; `LAB_ONLY_ROUTES` stress-details is pinned Lab-only. `POST /api/generator/fidelity-gates` was added at Generator session `01a26dca-224c`'s request (their #376). Generator sessions `01a26dc9` and `01a26dca-224c` both approved merging; Lab was not restarted. Generator CLI m8 failures under `.venv-nautilus` were a wrong-interpreter false positive: 26/28 passed with system Python.

Final integrated-tip verification: fidelity gates PR GATE_PASS (190 passed); Nautilus campaign/OOS/driver 2591 passed; frontend 1869 passed. Cribado hashes unchanged: Python `58fcc43c78e8010e`, Rust `c8a6bfa8ef1f62c8`. Backend Legacy system-Python environment failures from missing `nautilus_trader` were identical to master.

Stacked-to-main PRs #378–#384 merged with merge commits, last `f69ee5e7`; final tip tree equals master. Slices exceeded 400 lines after one slicing pass over contiguous history ranges. Merged remote branches were deleted. Remaining: `test_fidelity_refresh [9-needed]` is flaky under load and owned by the Generator session; RDD remains deferred; local `archive/b12-r4-replay` anchor is retained and was not pushed.
