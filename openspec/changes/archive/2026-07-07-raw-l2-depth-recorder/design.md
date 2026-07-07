# Design: raw-l2-depth-recorder

## Technical Approach

New recorder `backend/recorder/depth_l2_raw_recorder.py` modeled almost verbatim on
`DepthHFRecorder` (buffer + `run_in_executor` flush + atomic `.writer_lock` +
write-then-clear + sidecar recovery). It taps `backend/main.py`'s depth WS handler right
after `dom_processor.apply_depth_update(depth)` succeeds (`main.py:406`, beside the
existing `depth_hf_recorder.on_depth()` call at `:423-425`), captures **dual streams**
(real Binance `U`/`u`/`pu` diffs + periodic reconstructed checkpoints) to a new sibling
dir `data/btcusdt/depth_l2_raw/`, non-blocking on the hot path. Retention/cadence/cap/
format are **config**, finalized by a user-run measurement spike (`scripts/measure_l2_raw_size.py`).

## Architecture Decisions

| Decision | Choice | Rejected | Rationale |
|---|---|---|---|
| Module | New `DepthL2RawRecorder`, own dir + own `.writer_lock` | Extend `DepthHFRecorder` | Coexist without touching bucketed recorders; single-writer isolation |
| Tap args | `on_depth(diff_message, book_snapshot_or_none)` — pass the **parsed diff dict already applied** + snapshot only on checkpoint tick | Re-read book inside recorder | Zero extra book copies on hot path; diff already in hand at `:406` |
| Dual model | **Two files, two schemas** in same day-dir: `diff/YYYY-MM-DD.parquet` + `checkpoint/YYYY-MM-DD.parquet` | One merged schema | Diff rows and checkpoint rows have different keys (`U/u/pu` vs full book); separate files keep each replayable and dedup-safe |
| On-disk format | **Nested list-columns** (`bid_prices: list<float>`, `bid_qtys`, `ask_prices`, `ask_qtys`) for BOTH files; one row per event | Long/normalized (row explosion: 1000-level checkpoint = 1000 rows), capped-flat (forces truncation) | Handles variable width natively, 1 row/event, preserves sequence fields per diff row |
| Checkpoint source | `dom_processor.get_book_snapshot()` on cadence | Diff-only | Self-contained replay baselines; diffs reconstruct between them |
| Cadence/retention/cap | **Config params** (`checkpoint_interval_s`, `retention_days`, `level_cap`, `format`) w/ defaults | Hard-code | Spike sets final values without code change |
| Start | Manual-start only (mirror `DepthHFRecorder`) | Auto-start w/ supervisor | New/unproven/storage-heavy |
| Retention | Rolling-window `delete_before` prune (mirror `DepthHFRecorder.delete_before` + `DepthRecorder` 14-day precedent), applied to both subdirs | Indefinite | Bound disk |

## Format validation (pyarrow round-trip)

The nested list-column round-trip could **not** be agent-executed (no exec tool in this
context). The check is shipped as a synthetic script the user runs once (seconds); the
recommendation rests on documented pyarrow behavior: pandas list-of-float columns map to
Arrow `list<double>` and round-trip cleanly. **Two flagged gotchas** the writer must
honor: (1) list columns read back as numpy arrays, not `list` — normalize on read;
(2) `drop_duplicates` on list columns raises (unhashable) — dedup on `subset=["timestamp"]`
only, exactly as `DepthHFRecorder` already does (`:287`).

## Data Flow

    Binance @depth@100ms ─→ main.py WS handler
        │  apply_depth_update(depth)  [sequence-validated, UNTOUCHED]
        ├─ applied? no → resync (unchanged)
        └─ applied? yes →
             depth_l2_raw_recorder.on_depth(depth, snapshot?)   [O(1) buffer append]
                 ├─ diff_buffer  ← every message (U/u/pu + changed levels)
                 └─ ckpt_buffer  ← every checkpoint_interval_s (get_book_snapshot)
             run_in_executor flush → diff/…parquet + checkpoint/…parquet  (write-then-clear)

## File Changes

| File | Action | Description |
|---|---|---|
| `backend/recorder/depth_l2_raw_recorder.py` | Create | `DepthL2RawRecorder`; dual-buffer, dual-file flush, `.writer_lock`, `delete_before` prune |
| `backend/main.py` | Modify | One guarded call after `:406`: `if self.depth_l2_raw_recorder: self.depth_l2_raw_recorder.on_depth(depth, ...)` — non-blocking |
| `scripts/measure_l2_raw_size.py` | Create (done) | User-run measurement spike |
| CLI/API start hook | Create | Manual `start()/stop()/status`, mirroring `DepthHFRecorder` control surface |
| `backend/tests/test_depth_l2_raw_recorder.py` | Create | Non-blocking, round-trip, writer-lock, prune tests |

## Interfaces / Contracts

    class DepthL2RawRecorder:
        def __init__(self, data_dir="data", symbol="btcusdt", *,
                     checkpoint_interval_s=1.0, retention_days=7,
                     level_cap=0, buffer_size=2000, fmt="nested"): ...
        def on_depth(self, diff_message: dict, book_snapshot: dict | None) -> None: ...  # hot path, O(1)
        async def start()->bool; async def stop()->dict; async def shutdown()->None
        async def delete_before(date:str)->dict

Diff row: `{timestamp, U, u, pu, bid_prices[], bid_qtys[], ask_prices[], ask_qtys[]}`.
Checkpoint row: `{timestamp, bid_prices[], bid_qtys[], ask_prices[], ask_qtys[]}`.

## Testing Strategy

| Layer | What | Approach |
|---|---|---|
| Unit | Nested round-trip, variable width, empty side, qty=0 diff | Synthetic frames |
| Unit | Non-blocking hot path | Assert `on_depth` does no I/O (buffer len only) |
| Unit | Writer-lock, stale-PID sweep, sidecar recovery, prune | Mirror `DepthHFRecorder` tests |
| Integration | Diff+checkpoint reconstruct to same book | Replay diffs from checkpoint, assert equals `DOMProcessor` |

## Migration / Rollout

No migration. Manual-start; coexists with existing recorders. No hot-path behavior change
(no wall-clock in deterministic logic; `apply_depth_update` sequencing untouched).

## Blocking vs post-build config

- **Blocks the build (trivial, seconds):** run the pyarrow round-trip check to lock format=nested.
- **Post-build config tuning (does NOT block):** the hours-long market-data spike sets
  `retention_days` / `checkpoint_interval_s` / `level_cap` via config; the recorder ships
  with defaults (checkpoint 1s, retention 7d, uncapped) and is retuned after measurement.

## Open Questions

- [ ] Level cap: uncapped vs top-N — set from spike checkpoint p99. Non-blocking (config).
