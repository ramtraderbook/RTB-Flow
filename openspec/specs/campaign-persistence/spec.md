# Campaign Persistence Specification

## Purpose

Campaign, candidate, and transition-log state must survive process
restarts and be reachable from both Python runtimes RTB-Flow already
straddles: `backend/` (async, `aiosqlite`) and `backend_nautilus/` (sync
`sqlite3` under `.venv-nautilus`, following the `nautilus_batch_worker.py`
precedent). This is a NEW capability — full spec, no prior behavior to
modify. It defines the additive-only migration convention, the dual-
runtime reachability requirement, and the concurrency-safety contract the
CAS write from `campaign-state-machine` depends on.

## Requirements

### Requirement: Additive-Only Table Creation, No Down-Migrations

New tables required by the campaign capabilities (at minimum: a campaign
record retaining the brief, frozen IS/OOS windows, and symbol; a candidate
record retaining current state, campaign linkage, and minted YAML hash;
and an append-only transition-log record retaining candidate id, campaign
id, from-state, to-state, verdict/reason, artifact reference with its
sha256, actor/gate identifier, and the caller-supplied timestamp) MUST be
created using the repo's existing `CREATE TABLE IF NOT EXISTS` +
`_reconcile_columns()` convention (`backend/storage/database.py:290`
precedent) — additive `ALTER TABLE ADD COLUMN` only, no down-migrations,
no schema-version table. No existing table's schema MAY be altered by
this capability.

#### Scenario: Fresh database gains the new tables idempotently

- GIVEN a `rtbflow.db` without any campaign tables
- WHEN the campaign module's schema initialization runs
- THEN the new tables are created, and running initialization again is a
  no-op (no error, no duplicate creation attempt)

#### Scenario: A schema-widening code change adds a column additively

- GIVEN a later code change that adds a new column to the candidate
  record
- WHEN schema initialization runs against a database with the OLD schema
- THEN the new column is added via `ALTER TABLE ADD COLUMN` and all
  existing rows retain their prior column values unchanged

#### Scenario: No existing table is modified

- GIVEN the full set of pre-existing tables in `rtbflow.db` before this
  capability is introduced
- WHEN the campaign module's schema initialization runs
- THEN none of those pre-existing tables' schemas change in any way

### Requirement: Single Shared Database, No New Database File

Campaign tables MUST live in the SAME `rtbflow.db` used by the rest of
the repo — no new database file, no new connection target.

#### Scenario: Campaign tables and pre-existing tables share one file

- GIVEN the repo's single `rtbflow.db` path
- WHEN the campaign tables are inspected
- THEN they exist inside that same file, alongside every pre-existing
  table

### Requirement: Reachable From Both `backend/` (aiosqlite) And
  `backend_nautilus/` (sync sqlite3)

Campaign persistence MUST be readable and writable from BOTH Python
runtimes: `backend/` via `aiosqlite` (async), and `backend_nautilus/`
scripts/gates via synchronous `sqlite3` under `.venv-nautilus` (where
`aiosqlite` is not installed) — mirroring the existing
`nautilus_batch_worker.py` precedent, including WAL journal mode and a
`busy_timeout` of at least 10000ms on both connection paths.

#### Scenario: A row written from `backend_nautilus/` is visible from
  `backend/`

- GIVEN a campaign gate running under `.venv-nautilus` writes a
  `transition_log` row via synchronous `sqlite3`
- WHEN that row is subsequently read via `aiosqlite` from `backend/`
- THEN the exact same row is visible, with identical field values

#### Scenario: Both connection paths use WAL and a busy timeout

- GIVEN a connection opened from either runtime against the campaign
  tables
- WHEN its journal mode and busy-timeout settings are inspected
- THEN journal mode is WAL and busy timeout is at least 10000ms on both

### Requirement: CAS Correctness Holds Across Both Access Paths

The compare-and-swap write contract defined in `campaign-state-machine`
MUST be correctly enforced regardless of which runtime performs the
write. A race between an `aiosqlite` writer (from `backend/`) and a
synchronous `sqlite3` writer (from `backend_nautilus/`) targeting the
same candidate row MUST still resolve to exactly one winner, with the
loser receiving `StaleStateError`.

#### Scenario: Cross-runtime race resolves to exactly one winner

- GIVEN a candidate snapshot held by both an `aiosqlite`-based caller and
  a sync-`sqlite3`-based caller, both attempting the same transition
  concurrently
- WHEN both writes are attempted
- THEN exactly one succeeds (its `transition_log` row is written) and the
  other raises `StaleStateError` with no partial write

#### Scenario: Same-runtime and cross-runtime races behave identically

- GIVEN the same race scenario replayed twice — once with both writers on
  `aiosqlite`, once with one writer on each runtime
- WHEN each variant is run
- THEN both variants produce the same outcome shape: exactly one winner,
  one `StaleStateError`, no partial writes in either case

### Requirement: `transition_log` Is Append-Only At The Storage Layer

No application code path MAY issue an `UPDATE` or `DELETE` against the
`transition_log` table. Once written, a row is permanent.

#### Scenario: No code path updates or deletes a transition-log row

- GIVEN the full set of campaign persistence functions
- WHEN their write operations against `transition_log` are enumerated
- THEN every one is an `INSERT`; none is an `UPDATE` or `DELETE`

### Requirement: Rollback Isolation — No Pre-Existing Reader Depends On
  New Tables

No pre-existing module outside `backend_nautilus/campaign/` (and its
tests) MAY import from or query the new campaign tables. This guarantees
the rollback plan (drop the new tables, revert the additive
`database.py` touch) is safe: no existing code path breaks.

#### Scenario: No pre-existing module references the new tables

- GIVEN the full pre-existing codebase (excluding
  `backend_nautilus/campaign/` and its tests)
- WHEN it is searched for references to the new campaign table names
- THEN no pre-existing module outside that new package references them

#### Scenario: Dropping the new tables does not break existing tests

- GIVEN the new campaign tables are dropped from a test database
- WHEN the pre-existing (non-campaign) test suite is run against that
  database
- THEN it passes exactly as it did before the campaign tables existed
