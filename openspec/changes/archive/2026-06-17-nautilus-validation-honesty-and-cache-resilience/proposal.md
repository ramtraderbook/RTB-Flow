# Proposal: nautilus-validation-honesty-and-cache-resilience

## Intent

### The problem (WHY now)

The Nautilus backtester (`backend_nautilus/`, the canonical engine per CLAUDE.md) exists to validate
strategies that will later trade **real money**. CLAUDE.md states the most important, inviolable rule of
this project plainly: *"If the backtester lies, everything else is smoke."* A dual-judge Judgment Day
review surfaced two classes of defects that directly attack that contract:

1. **Validation dishonesty** — the engine can stamp a run as `VALIDATED` (full coverage, gates passed)
   when the evidence does not support it: truncated runs (`--max-ticks`), partial day coverage
   (1 of 60 days had aggTrades), and `compat_fixed_slippage` (the explicitly legacy/baseline
   `TradeSimulator` path) all return `VALIDATED` with no coverage or fidelity gate. A strategy promoted
   to paper/real on a false `VALIDATED` is exactly the failure mode the fidelity rule exists to prevent.

2. **Operational fragility** — the indicator-cache build can lose hours of work to a single pause or
   crash, and can exit `0` (success) while silently skipping failed days. The cache underpins edge-hunting
   at scale (1000 strategies × 6 months = ~21 days without cache vs ~2 hours with it), so a build that
   stalls invisibly or reports false success poisons every downstream evaluation.

Commit `3459689` already fixed several review findings (gate staleness demotion, coverage warning lines,
parallel-path exit codes). This change closes the **remaining real bugs** the judges found, plus a
free-now hardening: the cache was just deleted, so expanding `code_hash` scope has zero migration cost.

### What success looks like

- The backtester never reports `VALIDATED` without coverage + fresh-gate + execution-mode evidence.
- `compat_fixed_slippage` is reported honestly under its own contract, never conflated with native-fill validation.
- A killed or paused cache build loses at most **one chunk** (ideally one range), resumes idempotently, and is observable via a file heartbeat.
- The cache build exits non-zero on any failure (sequential and parallel paths) and reports per-day failures.
- `code_hash` invalidates cache when the snapshot/runner capture logic changes, not just the indicator math.
- Determinism and backtest↔live fidelity remain bit-exact; no indicator pipeline values change.

This is fundamentally a **trust-contract + operational-resilience** change, not a feature.

## Scope

Delivered as **three chained PR slices**, ordered low → high risk. Slicing confirms the explorer's
recommendation, with the user's explicit decision that ALL real judge bugs are in scope (including WS-C).

### Slice 1 — Cache Resilience (low risk, no behavior change for evaluations)

- **WS-A.1** — Chunk-level skip guard at the top of `scripts/build_cache_nautilus.py:_build_chunk`,
  **before** engine construction (`build_raw_actors_and_strategy`). If ALL save-days for the chunk already
  exist in storage under the current key, return `(0, 0, 0.0)` immediately. The key MUST be computed via
  the canonical `resolve_nautilus_cache_context()` — **not** hand-rolled — so the skip verifies the same
  evaluability the evaluator relies on.
- **WS-A.2** — Range-by-range Python driver (new cross-platform script): builds one range, writes an
  atomic done-marker / manifest, exits on completion, and skips already-marked ranges on relaunch.
  Replaces the throwaway PowerShell scripts in `tmp/nautilus_cache_rebuild/`.
- **WS-A.3** — Verify gate between ranges, reusing the existing
  `backend_nautilus/backtest/cache.py:check_nautilus_cache_coverage()` (stale + missing preflight),
  plus a cache-vs-fresh spot-check before a range is marked done.
- **WS-A.4** — `cache_status.json` heartbeat in the cache dir, updated at each chunk completion
  (`last_progress_utc`, `chunks_done`, `chunks_total`, `days_cached`). Makes the "3h zero output" stall
  externally detectable.
- **WS-B.4** — Exit-code honesty on the **sequential** path (`workers == 1`): add `sys.exit(1)` when a
  chunk raises; track and report per-day failure count; exit non-zero if any day-level failures occurred.
  (Parallel path already exits 1 correctly.)
- **WS-B.5** — Expand `_compute_hash_for_backend_nautilus()` to include `backend_nautilus/backtest/`
  (at minimum `bar_snapshot_actor.py` and `engine_runner.py`; `registry/adapter.py` also candidate).
  Free to do now because the cache was deleted — zero migration cost.

### Slice 2 — Reporting / Validation Honesty (medium risk, breaking metrics contract)

- **WS-B.1** — Wire coverage shortfall into a `result_class` demotion in
  `scripts/run_backtest_nautilus.py:_classify_result`. If `days_missing` is non-empty OR `max_ticks > 0`,
  demote (native path) away from `VALIDATED`. **Reproduce-with-test-first**: write the failing test before touching code.
- **WS-B.3** — `compat_fixed_slippage` contract decision (see Key Decision below). Recommendation:
  introduce an explicit `RESULT_COMPAT` class. **Requires an audit of all downstream consumers of
  `result_class == "VALIDATED"`** (LLM Generator, batch evaluator, API/UI, tests) as part of the slice.
- **WS-B.7** — Warmup-boundary fidelity test: add a test with `chunk_days=2, warmup_days=14` over a
  2-chunk range, asserting warmup-dependent indicators (e.g. a percentile-based one, `vwap_weekly`) are
  non-None after warmup and match a single-chunk reference across the boundary.

### Slice 3 — Native Exit Timing (high risk, isolated, LAST)

- **WS-C** — In `backend_nautilus/signals/yaml_signal_strategy.py`, delay clearing `_current_position`
  until fill confirmation (`on_position_closed`) instead of synchronously in `_process_exit_inline`.
  Closes the window where the strategy thinks it is flat but the Nautilus ledger still has an open trade
  — real and dangerous for LIVE/async fills, operationally zero in current backtest scope.
- **Gating**: must preserve bit-exact compat output; gated on the full `test_native_parity*.py` suite +
  `test_backtest_determinism.py` + `test_determinism_nautilus_fill.py` passing identically before/after.
  Isolated as its own PR because it touches the fidelity-critical execution path.

## Approach

### Methodology principle: REPRODUCE-WITH-TEST-FIRST

Every behavioral fix begins with a test that **proves the bug is still live** before any code changes.
This is not ceremony — the exploration confirmed that:

- Commit `3459689` already fixed several findings (WS-B.2 gate staleness, parallel exit codes), so blindly
  "fixing" them again would churn already-correct code.
- The gate-metadata tests (WS-B.6) were checked and are **current, not stale** — the previous concern is unconfirmed.

A reproduction test is the only reliable signal that a finding is still actionable. It also doubles as the
regression guard. Strict TDD is active for all `backend_nautilus/` work (sdd-init #811).

### Why this slicing

The three slices separate three different kinds of risk so review and rollback stay clean:

- Slice 1 changes no evaluation output — pure resilience/observability. Safe to ship first, and unlocks
  the cache rebuild with the corrected `code_hash`.
- Slice 2 changes the **meaning** of `result_class` — a breaking metrics contract that demands a consumer audit.
- Slice 3 touches the fidelity-critical execution path and must be proven bit-exact in isolation.

A combined mega-PR would conflate operational, contract, and fidelity concerns into one un-reviewable diff.

### Key Decision — WS-B.3 compat result class

**Question**: When `execution_mode == "compat_fixed_slippage"`, what should `result_class` be?
Today it returns `RESULT_VALIDATED` unconditionally (no gate, no coverage, no freshness).

**Recommendation**: introduce a new explicit `RESULT_COMPAT` class rather than silently labeling the
legacy `TradeSimulator` path as `VALIDATED` or collapsing it into `EXPERIMENTAL`.

- Rationale: CLAUDE.md describes `TradeSimulator` as "legacy/compat-only para backtest regression".
  Reporting it as `VALIDATED` is the exact dishonesty this change exists to eliminate, and it could let a
  strategy be promoted to paper without native-fill validation. `RESULT_COMPAT` is the most honest and is
  consistent with the fidelity-first ethos: it says "this is a baseline regression number, not a
  validated native-fill result."
- **Mandatory condition**: because this is a breaking change to the metrics contract, the slice MUST audit
  every downstream consumer of `result_class == "VALIDATED"` (LLM Generator, batch evaluator, API/UI,
  tests) and update them coherently. `RESULT_COMPAT` must NOT be silently treated as `VALIDATED` by any consumer.

This is the one product/architecture decision that needs sign-off; sdd-design should finalize the enum
shape and the consumer-audit checklist.

## Non-Goals

- Do NOT change any indicator pipeline values. Indicator math is out of scope entirely.
- Do NOT break determinism or backtest↔live fidelity. Every touched path must remain bit-exact.
- Do NOT change the meaning of cache files beyond the deliberate `code_hash` expansion (WS-B.5).
- Do NOT re-fix items already fixed by commit `3459689` (WS-B.2 gate staleness, parallel exit codes) or
  items confirmed current (WS-B.6 gate-metadata tests). A reproduction test gates any work on these.
- Do NOT touch the legacy `backend/` engine. All changes are in `backend_nautilus/` and `scripts/`.

## Risks

1. **CONTRACT RISK (WS-B.3)** — Changing `compat_fixed_slippage` from `VALIDATED` to `RESULT_COMPAT` is a
   breaking metrics-contract change. Mitigation: mandatory audit + coherent update of ALL `result_class`
   consumers (Generator, batch evaluator, API/UI, tests) within the slice. No silent `COMPAT → VALIDATED`
   coercion anywhere downstream.
2. **FIDELITY RISK (WS-C isolation)** — The native exit fix touches the fidelity-critical execution path.
   Mitigation: isolate as the LAST PR; gate on the full `test_native_parity*.py` suite +
   `test_backtest_determinism.py` + `test_determinism_nautilus_fill.py` passing bit-identical before/after;
   compat path must remain unchanged.
3. **OPERATIONAL RISK (WS-A.1)** — The chunk-skip guard must use the SAME key computation as the evaluator
   (`resolve_nautilus_cache_context()`). A divergent key would create a skip that doesn't actually verify
   the cached day is evaluable. Mitigation: reuse the canonical resolver, test the skip path against it.
4. **REBUILD-FREQUENCY (WS-B.5, accepted)** — Expanding `code_hash` to include `backend_nautilus/backtest/`
   means future changes there auto-invalidate cache more often. This is the DESIRED, correct behavior;
   operators must simply know rebuilds may trigger more frequently. Not a defect — a correctness gain.

### Open questions for sdd-spec / sdd-design

- WS-B.3: confirm `RESULT_COMPAT` (recommended) vs reusing `RESULT_EXPERIMENTAL`; finalize enum + consumer-audit list.
- WS-A.2: range driver as a new script (recommended) vs a mode flag in `build_cache_nautilus.py`.
- WS-B.1: coverage demotion applies to native fresh runs; cache runs are already `SCREENING`, so no change there — confirm.
- `_GATE_STALENESS_DAYS = 7` value: appropriate if gates run CI-daily; revisit only if run manually (likely out of scope here).
