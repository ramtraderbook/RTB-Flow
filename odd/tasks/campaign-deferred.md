# Campaign deferred items
Owner-deferred follow-ups for /campaigns after the code work closed at c4ac3573. Nothing here is a known code defect.

## Specs
- S1: "Reiniciar el Lab con el Generador libre, para que tome el último arreglo."
- S2: "Prueba real juntos: Generador → campaña. Una idea tuya pasa por el Generador y entra como candidata. Esa cadena nunca se probó con datos reales."
- S3: "Optimización real chica: 2 o 3 parámetros con pocos pasos. Hasta ahora solo corrió con datos simulados en los tests. Cada punto es un Replay completo de unas 2 horas, así que hay que planearla."
- S4: "Etapas posteriores al walk-forward dentro de una campaña real: sensibilidad, escenarios, latencia, prueba fuera de muestra, y después paper y testnet con la evidencia firmada." Blocked until a strategy passes WFO (Paso 7).
- S5: "Una advertencia vieja de un Día del Juicio anterior: si a la revisión previa le falta la lista de controles sin probar, la toma como vacía y no lo marca." Accepted residual (JD-A-004, `backend_nautilus/campaign/preflight.py` defaults a missing `untested_gates` to `[]`).

## Tasks
- T1 [S1]: Lab restart via `scripts/lab_supervisor.py stop` + `scripts\start_lab.cmd`, only when `/api/generator/status` is idle. No schema step needed. Status: done (L3).
- T2 [S2]: Local Generator AUTO → Campaign byte-exact intake is verified for a fresh diagnostic `IDEA / REQUESTED_UNVERIFIED` (L2). A productive eligible candidate, owner parameter approval and Campaign validation remain deferred.
- T3 [S3]: Small real optimization; schedule after the backtester/cache sessions settle (engine changes invalidate optimization/OAT resume). Status: deferred.
- T4 [S4]: Full post-WFO circuit; needs a WFO-passing strategy. Status: blocked (Paso 7).
- T5 [S5]: Accepted residual; no work planned. Status: accepted.

## Log
- L1 (2026-11-24, owner): "dejalos como diferidos: [items 1-5 above]".
- L2 (2026-11-28): [Offline AUTO diagnostic](cribado-parallel-observations.md), L8–L11. Real Generator worker exported new `SCREENING` YAML bytes; the disposable Campaign accepted the exact hash, and a mismatched hash was rejected without changing the DB. One trade did not meet the minimum of ten; no native Replay, approval, mint or promotion.
- L3 (2026-11-29): The running Lab had started with an empty environment (`lab_supervisor_state.json`), so only 1 of 80 routes belonged to the Generator and `/api/campaigns` failed for lack of an absolute `RTB_DB_PATH`. Stopped the Lab supervisor, fast-forwarded the operational checkout `84e249b9` → `6b409315` while preserving untracked owner files, and confirmed the cache hash stayed `ccbd18b643bcba36`. Restarted through `scripts\start_lab.cmd`, launched by WMI so the daemon is outside any job object. Result: 51 Generator routes, `/api/campaigns` 200 against `rtbflow.db`, Generator `idle`, AI active, and the full environment recorded. Data was not restarted; its health stayed OK.
