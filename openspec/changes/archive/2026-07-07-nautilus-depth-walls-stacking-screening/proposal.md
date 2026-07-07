# Proposal — Nautilus Depth WALLS + STACKING for Screening (Módulo 3.2 Port, Slice 2)

**Change ID:** `nautilus-depth-walls-stacking-screening`
**Status:** PROPOSED
**Owner:** Ramiro (@ramTraderBook)
**Engine:** `backend_nautilus/` (canonical Nautilus)
**Trust tier:** SCREENING-only (Cribado) — **NOT VALIDATED-promotable**
**Program:** Phase 5, Part P2 (depth indicators). Slice 2, following the DOM slice.
**Delivery:** TWO CHAINED PRs (`auto-chain`, `stacked-to-main`) — PR1 = walls, PR2 = stacking.

---

## Problem

Slice 1 (`nautilus-depth-indicators-screening`) proved the depth-port pattern end-to-end: a
`BucketedDepthSnapshot` custom data type, a converter/loader, a stateless `DepthSnapshotActor`
that publishes to the Indicator Registry, a registry-publish + coverage-warning discipline
(`_UNRECOVERABLE_KEYS` + one-time warning on first `None`), and a real-data structural parity test
against the legacy engine. DOM landed cleanly with that machinery.

**WALLS** (`backend/indicators/depth/walls.py::WallDetector`) and **STACKING**
(`backend/indicators/depth/stacking.py::StackingDetector`) are the next two detectors and — per the
exploration — the next ones that are **bucket-feasible** on the existing `$100`-bucketed 1s depth
data (walls 13/13 keys, stacking 11/14 keys). They remain stranded in the legacy engine, so no
strategy running in the canonical Nautilus backtester (or live) can express a wall-defense or
stacking-confirmation thesis, not even for candidate screening. The `docs/BACKTEST_INDICATOR_TIERS.md`
Módulo 3.2 coverage gap stays open for two of the most-used order-flow depth theses.

## Why it matters

Walls (resting institutional liquidity that defends a level) and stacking (passive liquidity being
*added* into a zone, i.e. accumulating intent) are **core Order-Flow / Level-2 theses** in RTB-Flow.
DOM alone gives the book shape; walls and stacking give the two most actionable structural reads on
top of it. Porting them extends canonical-engine screening coverage over the depth theses that
strategies actually want to encode, and does so as a **clean mechanical repeat of the proven DOM
pattern** — the expensive, no-precedent actor work was already paid down in slice 1. This is the
cheapest high-value increment of the Módulo 3.2 program.

## Scope — combined change, two chained slices

This is ONE change delivered as TWO chained, independently-reviewable PRs. They are split because
walls and stacking have **different architectural shapes**: walls is single-snapshot (stateless,
extends the existing DOM actor pattern verbatim), stacking needs cross-snapshot bucket-delta state
(a new lightweight component). Bundling both into one PR would double the review surface
(new actor state + new tracker + two threshold decisions) past the 400-line budget in a single diff —
exactly the reviewer-load risk the DOM program was scoped to avoid.

### PR1 — WALLS (stateless actor extension)

- Port `WallDetector` as a **stateless extension of the `DepthSnapshotActor` pattern**. Wall
  membership and threshold are both derived from the **current** `BucketedDepthSnapshot` alone (no
  previous-snapshot comparison), exactly like DOM's aggregate computation — so no new cross-snapshot
  abstraction is required, only the persistent-instance-attrs the actor already uses.
- All **13 wall keys recoverable** (bucket-floor price granularity, same real-qty / bucket-floor-price
  asymmetry as DOM's `dom_best_ask`): `bid_walls`, `ask_walls`, `bid_wall_count`, `ask_wall_count`,
  `bid_wall_near_price`, `ask_wall_near_price`, `nearest_bid_wall`, `nearest_ask_wall`,
  `wall_dominant`, `thick_wall_bid`, `thick_wall_ask`, `wall_total_bid_qty`, `wall_total_ask_qty`.
  (`thick_wall_*` means 3+ consecutive `$100` buckets above threshold — materially coarser than
  legacy consecutive raw ticks, documented, not degraded.)
- **Threshold: adaptive z-score-MAD** as the DEFAULT (see Approach), NOT the legacy static
  `WALL_THRESHOLD_ABS=5.0` + `avg+2σ` constants.
- Real-data structural parity test (walls) + determinism check + registry wiring + coverage/trust-tier
  docs.

### PR2 — STACKING (new stateful `BucketDeltaTracker` + stateful actor)

- Add a **new lightweight `BucketDeltaTracker`**: bucket-keyed prev/curr qty dict that yields
  `qty_delta > 0` per `$100` bucket across consecutive `BucketedDepthSnapshot`s (same `BIN_SIZE=100`
  as legacy). It is a scoped-down analogue of legacy `BookTracker.prev_bids/prev_asks` — **no trade
  buffer, no `BookChange` dataclass, no EXECUTION/PULLING classification** (all of which exist in
  legacy only to serve the 3 out-of-scope `refreshing_*` keys).
- Port `StackingDetector`'s **11 recoverable keys** via that tracker:
  `stacking_bid_volume_5m`, `stacking_ask_volume_5m`, `stacking_bid_count_5m`,
  `stacking_ask_count_5m`, `stacking_dominant`, `stacking_significant_last`, `stacking_near_price`,
  `stacking_zones`, `stacking_direction_signal` (9 via bucket-delta only) + `sat_on_bid`,
  `sat_on_offer` (2 via recent-stacking-event window + `mark_price`).
- **3 keys degrade to `None` + one-time coverage warning** (DOM `_UNRECOVERABLE_KEYS` idiom):
  `refreshing_levels`, `refreshing_active`, `refreshing_side`. These require EXECUTION detection via
  trade-volume correlation at a bucket (legacy `BookTracker._classify`'s `trade_vol >= abs(delta)*0.8`
  rule), which needs a `TradeTick` subscription the depth actor deliberately excludes. Adding that
  subscription "just for 3 keys" is **explicitly rejected** (see Non-goals) — it is a new capability,
  not a bucket-granularity degradation, and belongs to the raw-L2 future slice.
- **Threshold: adaptive z-score-MAD** default (same rationale as walls; legacy
  `STACKING_SIGNIFICANT_BTC=0.5` is a raw-per-level constant with the same bucket-population mismatch).
- Real-data structural parity test (stacking, recoverable keys only) + determinism check +
  `None`-degradation assertions for the 3 keys + registry wiring + coverage/trust-tier docs.

### In scope

- Both detectors, delivered as the two chained PRs above.
- Reuse (unchanged): `BucketedDepthSnapshot` type, converter/loader, `DepthSnapshotActor` stateless
  pattern, `RegistryAdapter.set()` publish + coverage-warning discipline, sim-time throttle
  (`DEPTH_INDICATOR_THROTTLE_S`, `data.ts_event`-based).
- New: bucket-wall state class + adaptive threshold model (PR1); `BucketDeltaTracker` + stateful
  stacking actor + `None`-degradation path for 3 keys (PR2); fresh parity fixtures/assertions for
  each detector (the DOM parity harness SHAPE is reused, its CONTENT is authored new).

### Out of scope (documented, deliberate)

- **Exact-price walls / exact-price stacking growth** — bucket-floor granularity only. The just-merged
  raw-L2 recorder is the FUTURE upgrade path (exact-price walls + true EXECUTION detection without
  bucket heuristics); noted, NOT scoped here. This slice targets only the bucket-granular version on
  EXISTING bucketed data (available now, zero new recording work).
- **`refreshing_*` (3 stacking keys)** — `None` + coverage warning. No trade correlation in scope.
- **Any `TradeTick` subscription** on the depth actor — explicitly rejected this slice.
- **The remaining Módulo 3.2 detectors** — `pulling`, `layering`, `pay_movement`, `absorption_passive`,
  `exhaustion`, and the wall-dependent 2nd-order (`ltht`, `spoofing`, `flipping`), plus `heatmap`.
  Follow-up chained slices.
- **VALIDATED promotion** — a strategy using walls/stacking keys CANNOT be promoted to Replay Nautilus
  finalist / paper / testnet / real until P1.3 (book-aware fills + parity gate) exists. SCREENING only.
- **DOM actor, recorders, catalog schema** — not retired, not altered. This slice is purely additive.

## Approach

Build each PR bottom-up on the already-proven slice-1 machinery.

- **PR1 walls** — extend `DepthSnapshotActor`'s persistent-instance-attrs pattern with a bucket-wall
  state map (analogous to legacy `WallInfo` per bucket). Membership + threshold computed from the
  current snapshot's bucket-qty population. No prev-snapshot comparison, no new tracker.
- **PR2 stacking** — introduce `BucketDeltaTracker` (prev/curr bucket-qty dict, `qty_delta > 0`), feed
  a stateful stacking actor holding the rolling 5-min event window keyed by `$100` zone. Publish 11
  keys; publish 3 as `None` + warning.

### Threshold model — adaptive z-score-MAD (chosen direction, rationale)

The **default threshold for both detectors is the adaptive z-score-MAD model already validated in the
live "Passive Levels" panel** (`docs/DOM_PANEL.md`: `sigma_eq = 1.4826 × MAD`, computed per band),
NOT the legacy static constants. Rationale: the legacy `WALL_THRESHOLD_ABS=5.0` / `avg+2σ` and
`STACKING_SIGNIFICANT_BTC=0.5` were tuned on a **raw per-price population** (~thousands of small
levels). Applied to `$100`-bucket **sums**, that same formula changes population shape fundamentally
and will over/under-flag trivially (a degenerate threshold). The Passive Levels panel already
abandoned the flat/static threshold for exactly this reason (near-price liquidity dominates a global
threshold and buries deep walls) — that is direct in-codebase prior art that a verbatim constant port
is statistically unsound on bucketed data. Design phase confirms and finalizes the per-band
parameters; the proposal fixes the DIRECTION (adaptive, not static).

### Fidelity contract (inviolable)

- **Same code path live and backtest** — the actors consume `BucketedDepthSnapshot` in both; only the
  source differs. No `if backtest` branches in detector logic.
- **Sim-time, not wall-clock** — all windowing/throttling uses `data.ts_event`, never
  `time.monotonic()`/`datetime.now()`. Critical for the stateful stacking window/tracker determinism.
- **No silent degradation** — the 3 `refreshing_*` keys surface `None` + a visible one-time coverage
  warning, never a quiet zero/stub.
- **Trust tier stated explicitly** — walls + stacking are SCREENING-only until P1.3.

## Success criteria

1. **Walls (PR1):** all 13 keys published to the registry and readable by a strategy YAML in Cribado;
   real-data structural parity vs legacy `WallDetector` per key (bucket structure, wall counts,
   nearest/dominant, totals) — allowing for the documented bucket-floor-price vs raw-price granularity.
2. **Stacking (PR2):** the 11 recoverable keys published with structural parity vs legacy
   `StackingDetector`; the 3 `refreshing_*` keys published as `None` with a coverage warning emitted
   once (asserted).
3. **Adaptive threshold** applied as default for both; no degenerate over/under-flagging on real
   bucketed data (parity test catches trivial-flag regressions).
4. **Determinism:** two identical runs → bit-identical walls output (PR1) and bit-identical stacking
   output including the tracker state (PR2).
5. **Canonical plan intact / additive-gated:** DOM actor, recorders, catalog schema, and execution
   path unchanged; no promotion path implied; SCREENING-only marked in
   `docs/BACKTEST_INDICATOR_TIERS.md` for both detectors.

## Review Workload Forecast

- **Chained PRs recommended: Yes** (already resolved: `auto-chain`, `stacked-to-main`).
- **PR1 walls:** ~250–380 changed lines — wall state class + threshold model (~120 incl. adaptive
  z-score-MAD adaptation), actor extension + registry wiring (~90), fresh parity + determinism tests
  (~120), docs (~30). Likely within/near the 400-line budget as its own PR.
- **PR2 stacking:** ~300–420 changed lines — `BucketDeltaTracker` (~90), stateful stacking actor +
  11-key publish + 3-key `None`-degradation (~140), fresh parity + determinism + degradation tests
  (~130), docs (~30). May approach/exceed 400 as its own PR.
- Splitting into two PRs keeps each diff reviewable; combined would clearly exceed budget and mix two
  distinct architectural shapes in one review.

## Risks

- **Threshold recalibration (bucket-vs-raw)** — the central design risk. Legacy constants are unsound
  on bucket sums. Mitigation: adaptive z-score-MAD default (validated prior art); parity test guards
  against degenerate flagging. Design must finalize per-band parameters.
- **Scope creep — TradeTick for the 3 `refreshing_*` keys** — explicitly rejected. Adding a trade
  subscription breaks the DOM actor's no-trade-subscription precedent and is a new capability, not a
  degradation. Kept as `None` + warning; belongs to the raw-L2 future slice.
- **Stateful-actor determinism (PR2)** — `BucketDeltaTracker` + rolling 5-min window introduce
  cross-snapshot state; a wall-clock leak or unordered snapshot would break the inviolable determinism
  rule. Mitigation: strictly sim-time (`data.ts_event`) windowing + a determinism test that exercises
  the tracker state.
- **Parity fixtures are new work** — only the DOM harness shape is reusable; fixtures/assertions for
  walls and for stacking are authored fresh per detector.
- **Trust-tier ceiling unchanged** — SCREENING-only; no design work should imply promotion readiness.

## Open questions (for spec / design)

- Finalize the adaptive z-score-MAD parameters for bucket-scale walls and stacking (per-band `k`,
  distance-band boundaries, minimum-population guards) — confirm reuse of the Passive Levels panel
  parameterization or adapt for the bucket population.
- Exact stateful-actor shape for stacking: where `BucketDeltaTracker` lives (standalone vs actor
  attr), how the 5-min zone window is keyed/evicted in sim-time.
- Exact parity-key surface asserted per detector (walls 13; stacking 11 recoverable) and the tolerance
  for bucket-floor-price vs raw-price structural comparison.

See `spec.md` and `design.md` for the detailed requirements and architecture.
