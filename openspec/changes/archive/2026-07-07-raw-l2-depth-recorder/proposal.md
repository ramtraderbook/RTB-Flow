# Proposal: raw-l2-depth-recorder

## Status
Proposed — first slice is **capture-only**. Product decisions resolved (Engram #2324); design-phase measurement spike still owes retention/cadence/format numbers.

## Problem

The only persisted depth history the project has — `data/btcusdt/depth_snapshots/*.parquet`, written by `DepthHFRecorder` — is **$100-bucketed DOM aggregate**, not raw L2. This was verified empirically (bid prices are exact $100 multiples with gaps; top bid bucket can equal top ask bucket). Because of this, the sub-bucket depth detectors — **spoofing, layering, flipping, ltht, absorption_passive** — cannot be backtested against any existing history. They operate on per-price raw levels (native $0.1 tick) plus place/hold/cancel timing, resolution the bucketed snapshots throw away.

Critically, **raw historical L2 data does not exist and cannot be reconstructed after the fact.** Binance's diff stream is only available live; once a moment passes uncaptured, its raw order-book evolution is gone forever. This is a **capture-now-or-lose-forever** asset. Every day without a raw recorder is a day of backtestable history the project can never get back.

## Why it matters

Standing up a raw L2 recorder now (even capture-only, with no downstream tooling yet) unblocks, on future data:

- **Backtesting the five deferred sub-bucket detectors** (spoofing/layering/flipping/ltht/absorption_passive) at true $0.1-tick resolution — a 1000x price-resolution upgrade over the $100 buckets, within any captured range.
- **A native Nautilus `OrderBookDelta`/`OrderBookDeltas` port later.** By preserving the genuine Binance `U`/`u`/`pu` sequence numbers from the diff stream (already tracked and validated by `backend/engine/dom.py`), future data feeds Nautilus deltas natively and correctly. The prior `nautilus-depth-indicators-screening` slice was forced into an `OrderBookDepth10` snapshot compromise precisely because the bucketed parquet had no real sequence numbers (synthetic sequencing was the only option). Capturing real sequences now future-proofs that port. **This is why "record the diff stream with real sequences" is non-negotiable even in a capture-only first slice: the sequence numbers are the capture-or-never asset.**

## Scope (first slice)

**In scope — capture-only:**

- A new recorder that taps `backend/main.py`'s depth WS handler, right after `dom_processor.apply_depth_update(depth)` succeeds (the same call site as today's `depth_hf_recorder.on_depth()`), and writes raw L2 to a new sibling directory `data/btcusdt/depth_l2_raw/`.
- **Dual capture** (resolved decision, approach 3/4 hybrid from exploration):
  - **Diff stream** — record the raw `@depth@100ms` diff messages **with their real Binance `U`/`u`/`pu` sequence numbers preserved from day one**. Source: the raw diff message received by `apply_depth_update()`.
  - **Periodic reconstructed full-book checkpoints** — record `dom_processor.get_book_snapshot()` output at a cadence, as replay baselines against which the diff stream can be reconstructed. Source: `backend/engine/dom.py::get_book_snapshot()`.
- **Reuse `DepthHFRecorder` machinery**: non-blocking in-memory buffer + `run_in_executor` flush + atomic single-writer marker (`.writer_lock` via `O_CREAT|O_EXCL`, PID-liveness check, supervisor stale-marker sweep), write-then-clear flush pattern, corrupt-file sidecar recovery.
- **Rolling-window retention** with auto-prune to bound disk (resolved decision). Exact window length is set in the design phase from measured bytes/level-counts, NOT guessed here.
- **Manual-start** (matches `DepthHFRecorder` precedent — new/unproven/storage-heavy). Does NOT auto-start with the supervisor in this slice.
- Coexistence: runs alongside the existing `DepthRecorder` (30s/SQLite) and `DepthHFRecorder` (1s/Parquet bucketed) without writer-lock conflict, owning its own directory.

**Out of scope (explicitly deferred to later changes):**

- Replay/backtest integration of the captured raw data.
- Detector backtesting (spoofing/layering/flipping/ltht/absorption_passive) — a separate change once raw capture is running and its real storage cost is measured.
- Any Nautilus wiring / `OrderBookDelta` port (the sequence-number capture ENABLES it later; it is not built now).
- **Queue-position modeling — remains IMPOSSIBLE and is NOT a goal of this change.** Binance's public depth stream is aggregated by price level and exposes no order IDs. Raw L2 does NOT unblock queue position; that would require L3 per-order data Binance does not publish, or a separate probabilistic FIFO model. Do not let "raw L2" be read as "unblocks queue position." It does not.
- No retirement or alteration of the existing bucketed recorders (`DepthHFRecorder`, `DepthRecorder`) — they still serve the DOM frontend, persistent-wall alerts, and the AI Analysis Engine.
- No change to the fidelity-critical hot path's blocking behavior — the new recorder must stay non-blocking exactly like `on_depth()`.

## Approach

**Tap point.** In `backend/main.py`'s depth WS handler, immediately after `dom_processor.apply_depth_update(depth)` returns successfully, hand two things to the new recorder: (1) the raw diff message just applied (with its `U`/`u`/`pu` fields intact), and (2) — on the checkpoint cadence — the reconstructed full book from `dom_processor.get_book_snapshot()`. This is upstream of the scheduler's single-slot `_pending_depth` buffer, so the recorder captures strictly more fidelity (up to full 100ms cadence) than live detectors currently see (~2s effective).

**Non-blocking discipline (fidelity-critical).** The recorder must copy `DepthHFRecorder`'s pattern: append to an in-memory buffer on the hot path (O(1), no I/O), flush to Parquet via `run_in_executor` on periodic + buffer-full triggers, guard concurrent flushes with a lock, and never add a blocking call to the WS handler. The depth WS handler is on the fidelity-critical path; a latency regression there is a fidelity regression.

**Single-writer safety.** Reuse the atomic `.writer_lock` marker discipline (`O_CREAT|O_EXCL` create, PID-liveness check, supervisor sweep of stale markers) so two recorder instances can't corrupt the same directory via read-modify-write races. New directory `data/btcusdt/depth_l2_raw/` avoids any shared-resource conflict with the other recorders' paths.

**Variable-width format — needs validation, not a default.** Raw L2 breaks `DepthHFRecorder`'s flat `bid_price_0..19` schema because level count varies per snapshot and per diff message. The candidate formats are long/normalized rows (one row per `(ts, side, price, qty)`; simple but row-count explosion), nested list-columns (`bid_prices: list<float>`, etc.; avoids explosion but is a pyarrow pattern not currently used anywhere in this codebase — needs a pandas/pyarrow round-trip validation before committing), or capped flat columns (reuses the existing pattern but reintroduces a truncation decision). The format choice is a **design-phase decision** informed by the spike, not settled here.

**Measurement spike (design phase, before locking anything).** The exploration's storage numbers are an order-of-magnitude model, NOT measured — plausibly anywhere from ~0.1 GB/day (capped 1s snapshots) to 5-40 GB/day (uncapped 100ms), roughly 100x uncertainty, because real level-count-per-snapshot depends on live market conditions that can't be derived from code. The design phase runs a short (few-hour to day-long) live capture of the real `get_book_snapshot()` + diff payloads to measure actual bytes and level-count distribution, then sets the retention window, checkpoint cadence, format, and any level cap from that data. **Do not lock those numbers before the spike.**

## Success criteria

1. Raw L2 lands on disk under `data/btcusdt/depth_l2_raw/`: both the diff stream **with real Binance `U`/`u`/`pu` sequence numbers** and periodic reconstructed full-book checkpoints.
2. Capture is **non-blocking** on the depth WS hot path — no measurable latency regression versus running without the recorder (buffer + executor-flush pattern, verified).
3. The recorder runs **alongside** `DepthHFRecorder` and `DepthRecorder` with no writer-lock conflict and no interference with their outputs.
4. Determinism/fidelity of the hot path is preserved — no wall-clock leaks, no blocking I/O, no change to `apply_depth_update` sequencing.
5. Rolling-window auto-prune keeps disk bounded (window length set from the spike).
6. Manual-start only; does not auto-start with the supervisor in this slice.

## Review Workload Forecast

- **Estimated changed lines:** ~150-300 (one new recorder module modeled on `depth_hf_recorder.py`, a small tap-in edit in `backend/main.py`, a manual-start CLI/entry hook, and tests). Well under the 400-line budget.
- **Chained PRs recommended:** No. Capture-only single slice.
- **400-line budget risk:** Low, assuming the format decision doesn't balloon the writer. If the spike forces the untested nested-Parquet path plus round-trip validation tooling, revisit at tasks time.
- **Decision needed before apply:** No delivery decision. But the design-phase spike (retention/cadence/format) MUST complete before tasks/apply lock the writer schema.

## Risks

- **Unmeasured storage cost (~100x uncertainty).** The design spike must measure real bytes/level-counts before retention/cadence/format are locked, or disk budget could be wildly wrong.
- **Hot-path latency.** Adding a consumer to the depth WS critical handler risks a fidelity-relevant latency regression if the non-blocking buffer+executor discipline isn't followed exactly.
- **Untested nested-Parquet schema.** Variable-width raw levels may need a pyarrow list-column pattern not used anywhere in this codebase — needs a pandas/pyarrow round-trip check before committing.
- **Over-promising.** Raw L2 does NOT unblock queue-position modeling (no order IDs in Binance's public stream). Must stay stated plainly so downstream work isn't mis-scoped.
- **Dual-schema sync.** Diff-stream rows and checkpoint rows are two schemas that must stay reconstructable against each other; validation cost lands in design/tasks.

## Open questions for design (do NOT decide here)

1. **Retention window length** — set from the measurement spike (real GB/day).
2. **Checkpoint cadence** — every 100ms / 1s / 5s? Cost scales with cadence.
3. **Exact on-disk format** — long/normalized vs nested list-columns vs capped flat; validate pyarrow round-trip first.
4. **Snapshot level cap, if any** — uncapped full book vs top-N per side; affects both storage and how far-out walls layering/spoofing can see.
