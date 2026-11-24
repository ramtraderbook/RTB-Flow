# Campaign minor fixes (Judgment Day informational rows)

Fix the six informational findings left by the recent Judgment Days on /campaigns.
Branch `feat/campaign-minor-fixes` from origin/master, worktree `campaign-operational`.

## Specs

- S1: "Una sesión de testnet vieja, sin firma, impide armar la evidencia de testnet de esa candidata."
- S2: "Si se pierde la clave de firma, se crea una nueva sin avisar."
- S3: "En vivo, si la firma falla, solo se registra en el log; el snapshot queda sin firmar y recién se nota al cargar la evidencia."
- S4: "La pantalla muestra \"no declarado\" cuando la sensibilidad por parámetros tuvo un error o todavía no corrió."
- S5: "La sensibilidad por parámetros y la optimización comparten el tiempo límite de un solo proceso, así que hay que subir --run-timeout-s a mano."
- S6: "En el informe, el conteo de puntos descartados mezcla los que filtró el Cribado con los que quedaron fuera de la lista corta."

## Tasks

- T1 [S1, S2] evidence_ingest/evidence_signing. Route: worker. Commit: pending.
- T2 [S3] run_live_nautilus snapshot signing status. Route: worker. Commit: pending.
- T3 [S4, S6] reporting + StatusReportPanel. Route: worker. Commit: pending.
- T4 [S5] per-stage long-child timeouts. Route: worker. Commit: pending.

## Log

- L1 (2026-11-24, user): "trabaja en solucionar: 3. Mejoras menores (de las advertencias de los Días del Juicio): [the six items above]"
- L2 (decisions): S1 legacy unsigned testnet rows are EXCLUDED from the candidate's testnet evidence (listed as excluded with reason), never counted, never blocking when enough signed sessions exist. S2 verification never creates a key: missing key → explicit reason `key_missing`; key creation only by the signer at session start, logged at WARNING with the new key_id. S3 every snapshot carries an additive `evidence_signing` block {enabled, key_id, last_error} written BEFORE signing so the signed bytes include it; ingest refuses with the clear reason; failures also logged at ERROR once per error kind. S4 "no declarado" only for a completed PASS/FAIL sensitivity row without OAT; not run → "pendiente"; ENGINE_ERROR/INCONCLUSIVE → "no verificable". S5 the long single children get their own per-process budget: default = run_timeout_s × planned Replays (OAT: points + 1; optimization: shortlist_k + 1 plus run_timeout_s × ceil(grid points / 10) for Cribado), overridable with --sensitivity-timeout-s / --optimization-timeout-s. S6 report separates `discarded_by_prefilter` and `not_shortlisted`.
