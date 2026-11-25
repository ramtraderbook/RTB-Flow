# Generator follow-ups: defaults and hardening

Apply the A/B-informed Generator defaults and fix the known minor defects left by the A/B work and the shared write-path work. No paid Fable calls.

## Specs

- S1 (user, verbatim): "resuelve: 1. Configuración por defecto del Generador. No cambié nada. Según los experimentos convendría milestone, prompt v2 y DeepSeek Flash. Si me lo confirmás, lo aplico....."
- S2 (user, verbatim): "Claude Fable 5.2 directo: probablemente falle por temperature, igual que los 5.5 antes del arreglo. No se está usando." + "no quiero pruebas con fable (demasiado caro)" — offline tests only.
- S3 (user, verbatim): "Crítico LLM con Claude directo: el modo JSON no funciona. Solo afecta al crítico del carril V3."
- S4 (user, verbatim): "Pantalla del milestone: no muestra por qué terminó un run, por ejemplo «sin registro de señales»."
- S5 (user, verbatim): "Recuperación del milestone: puede reintentar para siempre en tres casos raros (falta la carpeta de datos, un timestamp fuera de rango o un tamaño de posición no numérico). Está además el caso del archivo de precios como enlace simbólico; es el punto escalado del Día del Juicio."
- S6 (user, verbatim): "Timeouts en la reparación semántica: no se cobran."
- S7 (user, verbatim): "Opción --only: ignora en silencio los valores mal escritos y cada carpeta lleva su propio tope de gasto."
- S8 (user, verbatim): "Escalados del Día del Juicio: los dos casos que sobrevivieron solo pueden darse con INSERT OR ROLLBACK o con escrituras que empiezan con WITH, y ninguna de las dos existe hoy en el código."
- S9 (user, verbatim): "Lectura grande en curso: si una lectura grande está en curso sobre la misma conexión, la escritura siguiente falla de inmediato. Ya pasaba antes del arreglo."
- S10 (user, verbatim): "Guardia de escrituras: no detecta SQL guardado en una variable antes de ejecutarse."

## Tasks

- T1 — S1, S4 — Generator defaults (milestone lane, system prompt v2, DeepSeek V4.1 Flash) in backend and UI, without changing the admission identity of runs that explicitly set values; show the milestone terminal reason in the UI — worker — commit: pending
- T2 — S2, S3 — Anthropic adapter: direct claude-fable-5-2 omits temperature (catalog); JSON mode works without the unsupported `betas` kwarg — inline — commit: pending
- T3 — S5 — milestone recovery: bounded retries for any non-deterministic preflight failure (missing data root, OSError, ArithmeticError, persistent price-evidence mismatch) ending in a one-rank rejection with a distinct reason — worker — commit: `465d64b9` (29 coordinator tests passed)
- T4 — S6, S7 — harness: charge repair-call timeouts; `--only` rejects malformed or unmatched selectors, counts other journals' spend against the cap, never overwrites the full summary — inline — commit: pending
- T5 — S8, S9, S10 — write path: fail the unit and reject subsequent statements after a SQLite abort (including CTE-prefixed writes); bounded retry of BEGIN IMMEDIATE during reader-first contention; guard resolves SQL held in variables — inline — commit: pending
- T6 — Judgment Day, suites, deploy (Lab restart) — commit: pending

## Log

- Judgment Day initial review of tree `53809a9ee60f459d521203388d68bc939570dafd` against `8ba6abbf`: three distinct critical findings are open. JD-A-001: a child task can bypass aborted-unit enforcement. JD-A-002: catching cancellation of a queued abort can make the outer unit falsely report success. JD-A-003: sibling timeout estimates are not reconciled with the active journal's pricing rule. The correction dispatch failed admission, so no fixes or re-judgment ran. Generator job-61 passed (2,417 passed, 1 skipped); Legacy job-60 passed (4,140 passed, 1 skipped, 4 warnings). Neither result resolves the critical findings.
- Owner "soluciona" (2026-11-24): fix-agent dispatch refused twice by admission; controller fixed inline with RED/GREEN. Round 1 re-judgment: JD-A-002 and JD-A-003 verified by both judges; JD-A-001 corroborated by A. Round 2: JD-A-001 corroborated by both (child released while the aborting cancelled statement is still queued) → JUDGMENT: ESCALATED. Post-escalation engineering fix: every statement of a task that inherited the unit is decided on the aiosqlite worker (FIFO) with `finalized` set only after the real commit; commit/rollback via unguarded worker submit; units ending without commit are aborted unless already finalized; `shared_write_transaction` rejects an inherited aborted unit before and after the lock. Independent verifier: S8 MET; its non-S8 cancel-after-commit case fixed with RED/GREEN. Focused 51 passed. Final full suites pending. Do not publish or restart Lab yet; Data is not to be restarted.

- L1 (user, verbatim): "resuelve: 1. Configuración por defecto del Generador. No cambié nada. Según los experimentos convendría milestone, prompt v2 y DeepSeek Flash. Si me lo confirmás, lo aplico.....Generador y proveedores: - Claude Fable 5.2 directo: probablemente falle por temperature, igual que los 5.5 antes del arreglo. No se está usando. - Crítico LLM con Claude directo: el modo JSON no funciona. Solo afecta al crítico del carril V3. - Pantalla del milestone: no muestra por qué terminó un run, por ejemplo «sin registro de señales». - Recuperación del milestone: puede reintentar para siempre en tres casos raros (falta la carpeta de datos, un timestamp fuera de rango o un tamaño de posición no numérico). Está además el caso del archivo de precios como enlace simbólico; es el punto escalado del Día del Juicio. Harness de experimentos: - Timeouts en la reparación semántica: no se cobran. - Opción --only: ignora en silencio los valores mal escritos y cada carpeta lleva su propio tope de gasto. Base de datos: - Escalados del Día del Juicio: los dos casos que sobrevivieron solo pueden darse con INSERT OR ROLLBACK o con escrituras que empiezan con WITH, y ninguna de las dos existe hoy en el código. - Lectura grande en curso: si una lectura grande está en curso sobre la misma conexión, la escritura siguiente falla de inmediato. Ya pasaba antes del arreglo. - Guardia de escrituras: no detecta SQL guardado en una variable antes de ejecutarse. Todo esto está registrado en odd/tasks/ y en Engram, para retomarlo cuando quieras. ..... no quiero pruebas con fable (demasiado caro)"
