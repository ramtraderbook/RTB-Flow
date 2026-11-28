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
- T2 [S2]: Existing Generator-produced fixture copied byte-for-byte into a disposable Campaign as `IDEA` / `REQUESTED_UNVERIFIED`; SHA mismatch rejected without durable changes. Verified offline (proof L2). A newly generated operative candidate, owner parameter approval, Campaign binding beyond intake and promotion are not covered.
- T3 [S3]: Standalone real-data optimization verified: nine Cribado points, mandatory baseline Replay, no eligible neighbor or winner. Proof L2. A Campaign-integrated optimization of an eligible candidate still needs its owner-bound parameters and campaign evidence.
- T4 [S4]: Full post-WFO circuit; needs a WFO-passing strategy. Status: blocked (Paso 7).
- T5 [S5]: Accepted residual; no work planned. Status: accepted.

## Log
- L1 (2026-11-24, owner): "dejalos como diferidos: [items 1-5 above]".
- L2 (2026-11-28): See [offline follow-up evidence](initial-offline-followups.md), L3–L10. Real tape was used for the diagnostics, not simulated fixture metrics added to a Campaign. No new provider run, production DB write, holdout consumption, promotion, restart or deployment.
