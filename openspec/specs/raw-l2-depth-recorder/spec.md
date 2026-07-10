# raw-l2-depth-recorder Specification

## Purpose
TBD - created by archiving change raw-l2-depth-recorder. Update Purpose after archive.
## Requirements
### Requirement: Diff-Stream Capture with Real Sequence Numbers

The recorder MUST persist each raw `@depth@100ms` diff message it receives at
the tap point, preserving the message's real Binance sequence fields (`U`,
`u`, `pu`) as received — not synthesized, re-derived, or renumbered by the
recorder.

#### Scenario: Diff row carries real Binance sequence ids

- GIVEN a `@depth@100ms` diff message arrives with `U=1000`, `u=1005`,
  `pu=999`
- WHEN the recorder captures that message
- THEN the persisted diff-stream row stores `U=1000`, `u=1005`, `pu=999`
  exactly as received
- AND no synthetic or recorder-generated sequence value is substituted

#### Scenario: Sequence chain is inspectable across consecutive diffs

- GIVEN two consecutive diff messages are captured, where the second
  message's `pu` equals the first message's `u`
- WHEN both rows are read back from the persisted diff stream
- THEN the chain linkage (`pu` of row N+1 == `u` of row N) is intact and
  verifiable without any recorder-side transformation

---

### Requirement: Periodic Full-Book Checkpoints

The recorder MUST persist reconstructed full-book snapshots (from
`DOMProcessor.get_book_snapshot()`) at a configurable cadence, to serve as
replay baselines for the diff stream.

#### Scenario: Checkpoint plus following diffs reconstruct book state

- GIVEN a full-book checkpoint is captured at time T representing the
  complete raw book state
- AND the diff stream between T and T+n is also captured with intact
  sequence chaining
- WHEN the checkpoint is combined with the intervening diffs (replaying diffs
  atop the checkpoint per Binance's documented diff-apply algorithm)
- THEN the reconstructed book state at T+n is fully derivable from data on
  disk, with no gap requiring data that was never captured

#### Scenario: Checkpoint cadence is configurable, not hard-coded

- GIVEN the recorder is configured with a checkpoint interval value
- WHEN the recorder runs
- THEN checkpoints are emitted at that configured interval
- AND changing the configured interval changes checkpoint frequency without
  a code change

---

### Requirement: Non-Blocking Hot-Path Capture

Capture on the depth WS handler MUST be O(1) in-memory buffering only. The
recorder MUST NOT introduce any blocking I/O call into `backend/main.py`'s
depth WS handler. Flush to disk MUST happen off the hot path (executor/async
offload), mirroring `DepthHFRecorder`'s established pattern.

#### Scenario: Hot-path call adds no blocking I/O

- GIVEN the depth WS handler invokes the raw recorder's capture hook after
  `dom_processor.apply_depth_update(depth)` succeeds
- WHEN that hook executes
- THEN it only appends to an in-memory buffer and returns
- AND no file write, disk flush, or other blocking I/O call occurs inline on
  that handler's call stack

#### Scenario: Flush happens off the hot path

- GIVEN the in-memory buffer reaches a flush trigger (size threshold or
  periodic timer)
- WHEN the flush is executed
- THEN the write happens via an executor/background task
- AND the depth WS handler is not blocked waiting for that write to complete

---

### Requirement: Coexistence and Single-Writer Safety

The recorder MUST run alongside `DepthHFRecorder` and `DepthRecorder`
without interfering with their outputs, writing to its own directory
(`data/btcusdt/depth_l2_raw/`). It MUST enforce single-writer access to that
directory via the same atomic marker discipline `DepthHFRecorder` uses.

#### Scenario: Existing recorders unaffected

- GIVEN `DepthHFRecorder` and `DepthRecorder` are running normally
- WHEN the raw L2 recorder starts and captures data
- THEN `DepthHFRecorder`'s and `DepthRecorder`'s outputs are unchanged in
  content, location, and timing versus running without the raw recorder

#### Scenario: Second writer instance is refused

- GIVEN an active raw-recorder instance holds the `.writer_lock` marker in
  `data/btcusdt/depth_l2_raw/`
- WHEN a second instance attempts to start and write to the same directory
- THEN the second instance is refused (does not begin writing) and reports
  the conflict

#### Scenario: Stale writer marker is swept

- GIVEN a `.writer_lock` marker exists in `data/btcusdt/depth_l2_raw/` whose
  owning process is no longer alive
- WHEN a new instance starts
- THEN it detects the stale marker via PID-liveness check, sweeps it, and
  proceeds to acquire the lock safely

---

### Requirement: Rolling-Window Retention

The recorder MUST auto-prune data older than a configurable retention
window to bound disk usage. The window length MUST be a configuration
parameter, not a hard-coded constant, so it can be set from the design-phase
measurement spike without a spec/code change to the pruning logic itself.

#### Scenario: Old data is pruned

- GIVEN captured data exists older than the configured retention window
- WHEN the retention/prune routine runs
- THEN data older than the window is removed from
  `data/btcusdt/depth_l2_raw/`

#### Scenario: Recent data is retained

- GIVEN captured data exists within the configured retention window
- WHEN the retention/prune routine runs
- THEN that data remains on disk untouched

#### Scenario: Retention window is configurable

- GIVEN the recorder is configured with a retention window value (e.g. N
  days)
- WHEN the configured value is changed
- THEN the prune routine applies the new window on its next run without
  requiring a code change

---

### Requirement: Sharded Per-Flush Storage with Bounded Flush Memory

The recorder MUST persist each flush as a NEW parquet shard under a per-day
directory (`{diff,checkpoint}/YYYY-MM-DD/{first_ts:013d}-{last_ts:013d}.{time_ns}.parquet`)
and MUST NOT read existing on-disk data back at write time. Flush cost
(transient memory and wall time) MUST be bounded by the batch size, never by
the amount of data already persisted for the day. Global ordering and
deduplication are a READ-time responsibility (`DepthL2Reconstructor`), which
sorts diffs by `(ts, u, U, pu)`, checkpoints by `(ts, last_u)`, and drops
adjacent duplicates so cross-flush duplicate rows (possible when a partially
failed write is requeued and re-flushed) can never fabricate a false sequence
gap.

#### Scenario: Flush memory peak does not grow with the day

- GIVEN a day already holding N persisted rows, for increasing N
- WHEN one buffer flush of fixed batch size runs
- THEN the transient allocation peak of the flush stays flat across the N
  sweep (batch-bounded), instead of growing linearly with N

#### Scenario: Partial write failure duplicates rows without corrupting reads

- GIVEN a flush whose diff-dir shards persisted but whose checkpoint-dir
  write failed, causing the whole batch to be requeued and re-flushed
- WHEN the day is read back through the reconstructor
- THEN duplicated diff rows exist on disk across shards
- AND the reconstructed book states equal a no-failure run, with `gap: false`

#### Scenario: Legacy flat day files remain readable without migration

- GIVEN a day holding both a legacy flat `YYYY-MM-DD.parquet` file (e.g.
  frozen partial data from deploy day) and a shard directory for the same day
- WHEN the reconstructor loads a window covering that day
- THEN rows from both layouts are merged, ordered, and deduplicated
  seamlessly, with no format flag or migration step

#### Scenario: Retention and size-cap cover both layouts

- GIVEN a mixed tree of legacy flat day files and shard day directories
- WHEN the size-cap purge or `delete_before` runs
- THEN shard day directories count toward the disk budget and are purged
  oldest-first alongside legacy files (respecting the newest-days floor),
  emptied day directories are removed, and atomic-write temp files inside
  day directories are ignored

---

### Requirement: Manual-Start Only

The recorder MUST NOT auto-start when the supervisor starts the backend in
this slice. It MUST be startable only via an explicit manual entry point
(CLI or equivalent), matching the `DepthHFRecorder` precedent.

#### Scenario: Supervisor start does not launch the recorder

- GIVEN the supervisor starts the backend normally (`supervisor.py start`)
- WHEN startup completes
- THEN the raw L2 recorder is not running and has not acquired its writer
  lock

#### Scenario: Explicit start launches the recorder

- GIVEN the backend is already running
- WHEN an operator invokes the recorder's explicit manual start entry point
- THEN the recorder begins capturing and acquires its writer lock

---

### Requirement: Deterministic, Fidelity-Preserving Capture

Capture logic MUST NOT introduce any wall-clock dependency into a path that
affects what is persisted or when retention/pruning decisions are made in a
way inconsistent with message/event time. The recorder MUST NOT alter
`DOMProcessor.apply_depth_update()`'s existing sequencing or validation
behavior.

#### Scenario: apply_depth_update sequencing is untouched

- GIVEN the recorder taps in immediately after
  `dom_processor.apply_depth_update(depth)` succeeds
- WHEN the recorder is added, enabled, or disabled
- THEN `apply_depth_update`'s gap-detection, sequence validation, and
  resync behavior is unchanged in all cases

#### Scenario: No wall-clock leak in retention decisions

- GIVEN the retention/prune routine evaluates which data to remove
- WHEN it determines "older than window"
- THEN it uses persisted event/message timestamps (or file timestamps
  derived from captured event time), not `time.monotonic()` or an
  otherwise non-reproducible wall-clock source, for any decision that must
  be deterministically testable

---

### Requirement: Queue-Position Modeling Is Explicitly Out of Scope

This recorder MUST NOT be represented, documented, or implemented as
enabling per-order queue-position modeling. Binance's public depth stream
carries no order IDs; capturing raw L2 price-level data does not change
that.

#### Scenario: No queue-position capability is claimed or built

- GIVEN the recorder's capture output (diff stream + checkpoints)
- WHEN inspected for queue-position (per-order FIFO) information
- THEN no per-order identifiers or queue-position data are present, and
  none are expected — this is consistent with the documented non-goal

---

### Requirement: Replay, Detector Backtesting, and Nautilus Wiring Are Out of Scope

This slice MUST NOT include replay tooling that reconstructs book state
from captured data for consumption by any detector, backtester, or
Nautilus actor/adapter. It MUST NOT modify any existing detector, the
Nautilus indicator/actor stack, or `YAMLSignalStrategy`.

#### Scenario: No replay or detector integration ships in this slice

- GIVEN the raw L2 recorder is implemented and running
- WHEN the codebase is inspected for consumers of
  `data/btcusdt/depth_l2_raw/`
- THEN no replay module, detector backtest harness, or Nautilus
  actor/adapter reads from that directory as part of this change

---

### Requirement: Scenario-Level Test Coverage

The implementation MUST include scenario-level tests covering each
requirement above, exercising the non-blocking hot-path contract, the
single-writer marker discipline, the retention/prune logic, and sequence-
field fidelity of captured diff rows.

#### Scenario: All tests pass

- GIVEN the implementation is complete
- WHEN the raw L2 recorder's test module runs
- THEN all scenario tests pass with no regressions in the existing
  `backend/tests` suite (in particular no regression in
  `DepthHFRecorder`/`DepthRecorder`-related tests)

