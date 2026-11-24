# Milestone recovery: `database is locked` loop

Fix the Lab defect where milestone recovery failed with `database is locked` every second for 5 hours until a Lab restart. Root cause first, then a tested fix; no Cribado cache hash surface edits.

## Specs

- S1 (user, verbatim): "luego soluciona: Queda un defecto abierto: el bloqueo de la base (database is locked) que trabó la recuperación de un milestone durante 5 horas. Solo se resolvió reiniciando el Lab y la causa no está identificada. Sospecho de las conexiones de escritura separadas en storage.py."
- S2 (incident evidence): run `llm_7e9698f5bb7f` (Exp2, brief S04) finished generation at 09:13 UTC on 2026-11-24. From 09:12:10 to 14:12 UTC, logs/lab.log recorded `Milestone recovery failed for llm_7e9698f5bb7f: database is locked` every second (17,884 lines). `GET /api/generator/status` returned 500. `rtbflow.db-wal` was not written after 09:12. The Data backend log had no lock errors. A Lab restart released the lock, and the milestone reached COMPLETED_NO_VALIDATED_CANDIDATE (empty_shortlist) at 14:12:29.

## Tasks

- T1 — S1, S2 — identify the lock holder and the code path that leaves a write transaction open; reproduce it in a test — inline/explore — commit: pending
- T2 — S1 — fix with RED/GREEN tests, regression suite — inline — commit: pending
- T3 — S1 — Judgment Day plus deploy (Lab restart) — commit: pending

## Log

- L3 (fix): T2 has three parts. (1) `GeneratorStorage._shared_write` rolls the shared connection back when a write fails; claim/release/mark_milestone_exhausted use it (RED: `in_transaction` stayed True after a failed write). (2) The six dedicated `aiosqlite.connect` transactions use `timeout=10 s`, the shared connection's busy_timeout, instead of the 5 s default. (3) `run_milestone_recovery_pass` tracks how long each milestone has failed with `database is locked` (`_recovery_clock`, infrastructure timing only). After `MILESTONE_LOCK_HEAL_AFTER_S` = 300 s it logs CRITICAL with the shared connection's `in_transaction`. If that flag is set it rolls that transaction back, which a restart did on 2026-11-24. Other errors never touch the connection. Tests: `backend/tests/generator/test_milestone_shared_conn_lock.py` (7). This is mitigation plus diagnosis: the 5-hour lock holder is still unproven, and the CRITICAL log will name the state next time.
- L2 (evidence): corrected timeline. `ls` shows local time (UTC-5): `rtbflow.db-wal` was written until 14:12 UTC, so the database was not frozen for every writer. The worker wrote iterations 6-8 successfully after the first lock error (09:12:10 UTC) and finished at 09:13:54 UTC. The stuck operation ended with terminal_reason `empty_shortlist`, written by `persist_shortlist` (dedicated BEGIN IMMEDIATE), so the lock blocked the dedicated writer and was held inside the Lab process (the restart released it). Proven: a shared-connection write that fails under contention leaves `in_transaction=True` (no rollback in claim/release/mark_milestone_exhausted). Refuted by a probe: a stale WAL snapshot that blocks the shared connection forever (the retries succeeded). The actual 5-hour holder is not proven.

- L1 (user, verbatim): "reinicia LAB, es decir el generator llm mas eficiente resulto ser el milestone? el clasico con las mejoras, no???? la diferencia es grande? luego soluciona: Queda un defecto abierto: el bloqueo de la base (database is locked) que trabó la recuperación de un milestone durante 5 horas. Solo se resolvió reiniciando el Lab y la causa no está identificada. Sospecho de las conexiones de escritura separadas en storage.py. Si querés, lo investigo como tarea aparte.... ya quedo libre el motor cierto?"
