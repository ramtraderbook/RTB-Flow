# Milestone recovery: `database is locked` loop

Fix the Lab defect where milestone recovery failed with `database is locked` every second for 5 hours until a Lab restart. Root cause first, then a tested fix; no Cribado cache hash surface edits.

## Specs

- S1 (user, verbatim): "luego soluciona: Queda un defecto abierto: el bloqueo de la base (database is locked) que trabó la recuperación de un milestone durante 5 horas. Solo se resolvió reiniciando el Lab y la causa no está identificada. Sospecho de las conexiones de escritura separadas en storage.py."
- S2 (incident evidence): run `llm_7e9698f5bb7f` (Exp2, brief S04) finished generation at 09:13 UTC on 2026-11-24. From 09:12:10 to 14:12 UTC, logs/lab.log recorded `Milestone recovery failed for llm_7e9698f5bb7f: database is locked` every second (17,884 lines). `GET /api/generator/status` returned 500. `rtbflow.db-wal` was not written after 09:12. The Data backend log had no lock errors. A Lab restart released the lock, and the milestone reached COMPLETED_NO_VALIDATED_CANDIDATE (empty_shortlist) at 14:12:29.

- S3 (user, verbatim): "es decir el milestonr resulto mejor que el clasico con todas las mejoras implementadas? a que te refieres con:Pendiente: hay unas 40 escrituras más en esa conexión compartida que pueden dejarla dentro de una transacción si fallan o se cancelan. Corregirlas toca mucho código, así que no lo hice sin tu aprobación. ¿Querés que lo haga?.. conexion comartida?" + owner choice: "Sí, corregilo ahora" (one safe write path for the whole Generator, with tests and Judgment Day).

- S4 (user, verbatim): "resuelve: que conviene mirarlo. Lo que queda, informativo y sin urgencia: - Escritura anidada: si una escritura del Generador queda dentro de otra escritura de Database, confirma también el bloque de afuera. - Tarea hija: una tarea hija que escriba mientras su tarea madre tiene el turno se trabaría. Hoy no existe ese caso en el código. - Worker: el worker del Generador sigue escribiendo por su propia conexión, como antes."

## Tasks

- T1 — S1, S2 — identify the lock holder — partial: mechanism proven (a failed shared write leaves the connection in a transaction), 5-hour holder not proven ✅
- T2 — S1 — fix — 634e544d ✅
- T3 — S1 — Judgment Day APPROVED (round 1, 62a32187; final 2391 passed, 1 skipped); deployed with a Lab restart at 19:23 UTC on 2026-11-24 ✅
- T4 — S3 — one serialized write path for the shared connection. Slices: 073aab9e (Database.write_transaction + 19 Database methods + GeneralModule), e536f423 (@shared_write on 44 GeneratorStorage methods + AST guard), and the final commit (queued rollback + shutdown handling). Judgment Day APPROVED (L10); final suites: Generator 2383 passed, Legacy 4100 passed. Deployed to the Lab by a restart. Data picks it up only at its next restart ✅

- T5 — S4 — DONE: 712e3e3e on master, Lab restarted 23:34 UTC 2026-11-24; Judgment Day ESCALATED (L14); suites Generator 2387, Legacy 4113. Owner decision: Data (PID 465580, running since 2026-11-19) is NOT restarted now and picks up the new write path at its next natural restart. Watch that first start: errors, 'database is locked', write latency ✅
- T5 (original plan) — nested units roll back only their own work (outer unit opens with an explicit BEGIN; decorated methods use SAVEPOINTs and drop their own commit/rollback); a child task joins an open unit and waits its turn once the unit has ended; one lock per connection shared by every Database wrapper (the worker wraps one connection twice) and the worker's direct writes go through it; a load test of Data-style writers; the Data restart is the owner's decision — in progress

## Log

- L14 (Judgment Day on bc001df9): 4 CRITICAL rows frozen.
  - JD-A-001 = JD-B-001: the explicit deferred BEGIN let a read pin a stale WAL snapshot, so a write failed at once with 'database is locked' when another connection had committed. This is the mechanism first suspected for the incident, now reproduced.
  - JD-A-002 / JD-A-003: a child task joining a unit corrupted or escaped the parent's transaction.
  - Round 1: `BEGIN IMMEDIATE`; a write from a non-owner task while the unit is active fails fast with a clear RuntimeError (the child-joins contract from L11 is dropped); `unit.active` flips before COMMIT. Both judges verified all 4; judge A first mislabeled the pre-existing reader-first case.
  - Judge A then found a round-1 regression: a nested statement that makes SQLite roll back the whole transaction (INSERT OR ROLLBACK, SQLITE_FULL) was swallowed as 'no such savepoint', and a parent that kept writing committed partial work.
  - Round 2: such a unit is marked aborted, later nested entries fail, and the outer exit rolls back and raises 'write unit aborted'. Judge B verified.
  - JUDGMENT: ESCALATED. Two round-2 survivors, unreachable in production today (no INSERT OR ROLLBACK and no CTE-prefixed writes in backend/, checked by rg and AST): (a) judge A: after an abort, a `WITH ... INSERT` autocommits, because Python's legacy transaction mode opens no implicit transaction for CTE-prefixed statements; (b) judge B: a nested body that swallows the OR ROLLBACK error and exits normally gets 'no such savepoint' on RELEASE without marking the unit aborted.
  - Pre-existing, unchanged: a reader statement queued first on the same connection makes the next write fail at once (identical on HEAD~1).
  - Informational warnings: a nested multi-connection unit hides the outer one (deadlock with A->B->A); guard bypass via SQL in variables; `update_run_stats(commit=False)` is a no-op.

- L13 (T5, Judgment Day round 2, JD-A-002): if SQLite rolls back the whole transaction during a nested failure, mark the outer unit aborted, reject subsequent nested entries, and roll back rather than commit at outer exit. Regression covers `INSERT OR ROLLBACK` followed by a caught error and another direct write; no rows may persist.

- L12 (T5, Judgment Day round 1): use BEGIN IMMEDIATE to wait for foreign writers before reads; reject child writes during an active parent unit, retaining same-task savepoints and serializing late children.

- L11 (T5, inline): `Database.write_transaction` rewritten.
  - One lock per aiosqlite connection (`conn._rtb_write_state`), shared by every Database wrapper of that connection.
  - The outer unit opens with an explicit `BEGIN` and ends with `COMMIT`; on any failure it queues a shielded ROLLBACK.
  - A nested unit (same task, or a child task while the unit is still active, through a module contextvar `_WRITE_UNIT`) uses `SAVEPOINT`/`RELEASE`; a failure there runs `ROLLBACK TO`, so it undoes only its own work and never commits the outer unit. Savepoint sections of different child tasks are serialized inside the unit.
  - A child task that outlives its unit waits its turn on the lock.
  - `_finish` waits with `asyncio.wait` (a shield await had propagated the cleanup's own closed-connection error).
  - The 48 `commit()`/`rollback()` calls inside the 44 `@shared_write` methods were removed by AST; the helper owns them.
  - Worker: its 3 direct writes go through `_shared(conn).write_transaction()`.
  - Guards: DML-based (GeneratorStorage, Database, no shared commit/rollback outside the helper, worker); checked by mutation. While editing, the tool turned a regex `\b` into a literal backspace and the guard silently matched nothing; a scan of the 21 touched files found no other control characters.
  - Changed requirement: `test_database_method_serializes_and_rolls_back_failure` used to expect a child task to wait for its parent's unit; with S4 it joins the unit.
  - Tests: backend/tests/test_write_transaction_nesting.py (6, including a Data-style load of 20 writers x 100 writes) and test_shared_write_path.py (7).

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
