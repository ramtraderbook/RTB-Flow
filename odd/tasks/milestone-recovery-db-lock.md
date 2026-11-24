# Milestone recovery: `database is locked` loop

Fix the Lab defect where milestone recovery failed with `database is locked` every second for 5 hours until a Lab restart. Root cause first, then a tested fix; no Cribado cache hash surface edits.

## Specs

- S1 (user, verbatim): "luego soluciona: Queda un defecto abierto: el bloqueo de la base (database is locked) que trabó la recuperación de un milestone durante 5 horas. Solo se resolvió reiniciando el Lab y la causa no está identificada. Sospecho de las conexiones de escritura separadas en storage.py."
- S2 (incident evidence): run `llm_7e9698f5bb7f` (Exp2, brief S04) finished generation at 09:13 UTC on 2026-11-24. From 09:12:10 to 14:12 UTC, logs/lab.log recorded `Milestone recovery failed for llm_7e9698f5bb7f: database is locked` every second (17,884 lines). `GET /api/generator/status` returned 500. `rtbflow.db-wal` was not written after 09:12. The Data backend log had no lock errors. A Lab restart released the lock, and the milestone reached COMPLETED_NO_VALIDATED_CANDIDATE (empty_shortlist) at 14:12:29.

- S3 (user, verbatim): "es decir el milestonr resulto mejor que el clasico con todas las mejoras implementadas? a que te refieres con:Pendiente: hay unas 40 escrituras más en esa conexión compartida que pueden dejarla dentro de una transacción si fallan o se cancelan. Corregirlas toca mucho código, así que no lo hice sin tu aprobación. ¿Querés que lo haga?.. conexion comartida?" + owner choice: "Sí, corregilo ahora" (one safe write path for the whole Generator, with tests and Judgment Day).

## Tasks

- T1 — S1, S2 — identify the lock holder — partial: mechanism proven (a failed shared write leaves the connection in a transaction), 5-hour holder not proven ✅
- T2 — S1 — fix — 634e544d ✅
- T3 — S1 — Judgment Day APPROVED (round 1, 62a32187; final 2391 passed, 1 skipped); deployed with a Lab restart at 19:23 UTC on 2026-11-24 ✅
- T4 — S3 — one serialized write path for the shared connection. Slices: 073aab9e (Database.write_transaction + 19 Database methods + GeneralModule), e536f423 (@shared_write on 44 GeneratorStorage methods + AST guard), and the final commit (queued rollback + shutdown handling). Judgment Day APPROVED (L10); final suites: Generator 2383 passed, Legacy 4100 passed. Deployed to the Lab by a restart. Data picks it up only at its next restart ✅

## Log

- L10 (Judgment Day on 073aab9e+e536f423): one severe row frozen. JD-A-001 CRITICAL (judge B rated the same defect WARNING, JD-B-001): a write cancelled while its INSERT was queued behind a read skipped the rollback, because `in_transaction` was still False, and left an orphan transaction that the next write committed. Round 1 always queues a shielded rollback (FIFO after the cancelled statement) while the lock is held. Judge B verified; judge A found a shutdown race: a queued close turned the CancelledError into ProgrammingError. Round 2: a closed or closing connection during cleanup re-raises the original exception. Judge B verified with probes. Judge A first answered regression, then withdrew it: its own unreleased probe cursor caused that result. Informational WARNING/SUGGESTION rows (not fixed):
  - a decorated Generator write nested inside a Database write_transaction commits the outer unit;
  - the redundant commit after a decorated method adds a cancellation point (claim_classic_resume CLI reservation);
  - `update_run_stats(commit=False)` now commits (no production caller);
  - `Database.close` does not wait for queued writers;
  - the AST guard covers only GeneratorStorage commit/rollback calls (not Database, not commit-less writers, `tx` exempt by name);
  - a child task writing while its parent holds the unit deadlocks (no current call site);
  - worker.py writes on its own connection outside the lock.

- L9 (T4 unit 3, inline): the worker stalled three times on backend/generator/storage.py (~4,100 lines) without making progress, so I changed the approach instead of retrying. A module-level `@shared_write` decorator wraps a whole GeneratorStorage method in `Database.write_transaction()`. The methods' existing commits stay valid (the helper's final commit is a no-op), the helper rolls back only that method's uncommitted work if it fails or is cancelled, and nested decorated calls in the same task join the outer unit. Applied by AST to the 44 methods that commit or roll back the shared connection (excluded: `initialize`, which runs at startup, and `tx` dedicated connections). Test doubles without a real Database fall back to a direct call. RED (backend/tests/generator/test_shared_write_path.py): request_llm_stop joined another coroutine's open transaction instead of waiting; a cancelled stop did not raise CancelledError; the AST guard listed 45 undecorated writers. GREEN: 19 focused tests passed.

- L8: T4 unit 2: 19 Database methods + GeneralModule migrated.

- L7: T4 unit 1: write_transaction helper + tests.

- L6 (design, T4): the inventory shows that the Lab's shared connection is written by GeneratorStorage (backend/generator/storage.py, many methods) AND by Database methods (backend/storage/database.py: AI/probability/signals persistence). Database is also used by the Data process (24/7). Design:
  - One serialized write path at the Database level: an async context manager (e.g. `Database.write_transaction()`) that takes an asyncio.Lock owned by the Database instance, yields the shared connection and commits on success. On any BaseException (including CancelledError) it rolls back ONLY its own work before releasing; commit and rollback are shielded so cancellation cannot interrupt cleanup.
  - It is reentrant per task (contextvar): a nested call joins the outer transaction and only the outermost commits, which preserves batches such as save_run -> _bulk_insert_trades.
  - Every write through the shared connection in both files goes through it (read-only SELECTs stay outside).
  - A static test fails if any `.commit()`/`.rollback()` on the shared connection remains outside the helper in those two files.
  - Dedicated-connection transactions are untouched.
  - Data picks the change up only at its next restart (not restarted by this task); the legacy `pytest` suite (backend/tests) must pass because Data shares the class.

- L5 (Judgment Day on 634e544d): 3 CRITICAL rows frozen. JD-A-001: a cancelled claim rolled back an operator's pending stop write on the shared connection. JD-A-002: the 300 s self-heal rolled back a fresh, unrelated transaction. JD-A-003: a cancelled queued claim left the write lock held. Root lesson: the shared aiosqlite connection is used concurrently by every coroutine, so no single caller may roll it back. Round 1 moved claim, release and mark_milestone_exhausted to dedicated connections (closed in finally, cancellation-safe), removed every shared rollback, and made the persistent-lock handler diagnostic only (CRITICAL, no rollback). Both judges re-judged all 3 verified; judge A first reported regressions and then, with evidence, classified them as verified plus two side issues. (a) Lock classification matched any 'locked' substring: fixed with an exact 'database is locked' match and a test. (b) Pre-existing and out of scope: a cancelled or failed write on one of the ~40 other shared-connection writes (e.g. request_llm_stop) can still leave the shared connection in a transaction and block dedicated writers until the next shared commit. Informational WARNING/SUGGESTION rows: test coverage of interleavings, the dict leak in `_milestone_lock_since`, and elapsed time measured across gaps between passes.

- Judgment Day round 1: isolated milestone writes on dedicated connections and made persistent-lock reporting diagnostic only; added cancellation and transaction-preservation regression tests. The original five-hour lock holder remains unproven.

- L3 (fix): T2 has three parts. (1) `GeneratorStorage._shared_write` rolls the shared connection back when a write fails; claim/release/mark_milestone_exhausted use it (RED: `in_transaction` stayed True after a failed write). (2) The six dedicated `aiosqlite.connect` transactions use `timeout=10 s`, the shared connection's busy_timeout, instead of the 5 s default. (3) `run_milestone_recovery_pass` tracks how long each milestone has failed with `database is locked` (`_recovery_clock`, infrastructure timing only). After `MILESTONE_LOCK_HEAL_AFTER_S` = 300 s it logs CRITICAL with the shared connection's `in_transaction`. If that flag is set it rolls that transaction back, which a restart did on 2026-11-24. Other errors never touch the connection. Tests: `backend/tests/generator/test_milestone_shared_conn_lock.py` (7). This is mitigation plus diagnosis: the 5-hour lock holder is still unproven, and the CRITICAL log will name the state next time.
- L2 (evidence): corrected timeline. `ls` shows local time (UTC-5): `rtbflow.db-wal` was written until 14:12 UTC, so the database was not frozen for every writer. The worker wrote iterations 6-8 successfully after the first lock error (09:12:10 UTC) and finished at 09:13:54 UTC. The stuck operation ended with terminal_reason `empty_shortlist`, written by `persist_shortlist` (dedicated BEGIN IMMEDIATE), so the lock blocked the dedicated writer and was held inside the Lab process (the restart released it). Proven: a shared-connection write that fails under contention leaves `in_transaction=True` (no rollback in claim/release/mark_milestone_exhausted). Refuted by a probe: a stale WAL snapshot that blocks the shared connection forever (the retries succeeded). The actual 5-hour holder is not proven.

- L1 (user, verbatim): "reinicia LAB, es decir el generator llm mas eficiente resulto ser el milestone? el clasico con las mejoras, no???? la diferencia es grande? luego soluciona: Queda un defecto abierto: el bloqueo de la base (database is locked) que trabó la recuperación de un milestone durante 5 horas. Solo se resolvió reiniciando el Lab y la causa no está identificada. Sospecho de las conexiones de escritura separadas en storage.py. Si querés, lo investigo como tarea aparte.... ya quedo libre el motor cierto?"
