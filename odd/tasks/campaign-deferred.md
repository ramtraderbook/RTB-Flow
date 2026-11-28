# Campaign deferred items
Owner-deferred follow-ups for /campaigns after the code work closed at c4ac3573. Two bounded offline checks now have evidence; the production paths below remain distinct.

## Specs
- S1: "Reiniciar el Lab con el Generador libre, para que tome el último arreglo."
- S2: "Prueba real juntos: Generador → campaña. Una idea tuya pasa por el Generador y entra como candidata. Esa cadena nunca se probó con datos reales."
- S3: "Optimización real chica: 2 o 3 parámetros con pocos pasos. Hasta ahora solo corrió con datos simulados en los tests. Cada punto es un Replay completo de unas 2 horas, así que hay que planearla."
- S4: "Etapas posteriores al walk-forward dentro de una campaña real: sensibilidad, escenarios, latencia, prueba fuera de muestra, y después paper y testnet con la evidencia firmada." Blocked until a strategy passes WFO (Paso 7).
- S5: "Una advertencia vieja de un Día del Juicio anterior: si a la revisión previa le falta la lista de controles sin probar, la toma como vacía y no lo marca." Accepted residual (JD-A-004, `backend_nautilus/campaign/preflight.py` defaults a missing `untested_gates` to `[]`).

## Tasks
- T1 [S1]: Lab restart via `scripts/lab_supervisor.py stop` + `scripts\start_lab.cmd`, only when `/api/generator/status` is idle. No schema step needed. Status: deferred.
- T2 [S2]: Byte-exact import into a disposable Campaign as `IDEA` / `REQUESTED_UNVERIFIED` is verified for both the archived Generator fixture (L2) and a fresh provider-free AUTO diagnostic (L3). SHA mismatch was rejected without durable changes. This does not cover a newly generated operative candidate, owner parameter approval, Campaign binding beyond intake or promotion.
- T3 [S3]: Standalone real-data optimization verified: nine Cribado points, mandatory baseline Replay, no eligible neighbor or winner. Proof L2. A Campaign-integrated optimization of an eligible candidate still needs its owner-bound parameters and campaign evidence.
- T4 [S4]: Full post-WFO circuit; needs a WFO-passing strategy. Status: blocked (Paso 7).
- T5 [S5]: Accepted residual; no work planned. Status: accepted.

## Log
- L1 (2026-11-24, owner): "dejalos como diferidos: [items 1-5 above]".
- L2 (2026-11-28): See [offline follow-up evidence](initial-offline-followups.md), L3–L10. Real tape was used for the diagnostics, not simulated fixture metrics added to a Campaign. No new provider run, production DB write, holdout consumption, promotion, restart or deployment.
- L3 (2026-11-28): [Fresh AUTO diagnostic](cribado-parallel-observations.md), L8–L11. Actual local Generator router plus Nautilus worker; exported new YAML byte-for-byte, then imported into disposable Campaign. `SCREENING` and one trade did not pass activity filters. No fresh Replay, production save, mint, or owner approval.
