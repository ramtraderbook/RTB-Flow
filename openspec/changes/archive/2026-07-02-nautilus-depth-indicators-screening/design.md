# Design — Nautilus Depth Indicators for Screening (Módulo 3.2 Port, Slice 1) — CORRECTED

**Change ID:** `nautilus-depth-indicators-screening`
**Phase:** design (architecture / HOW)
**Engine:** `backend_nautilus/` (canonical)
**Trust tier:** SCREENING-only
**Supersedes:** the prior design (Engram #2297), which was invalidated by finding #2300.

> **What changed and why it matters.** The prior design assumed `data/btcusdt/depth_snapshots/*.parquet` was raw 20-level L2 order book and mapped it 1:1 onto Nautilus `OrderBookDepth10`. That is **FALSE**. The parquet is **$100-bucketed DOM aggregate** data produced by `DOMProcessor._build_levels` (GROUP_SIZE=100) and dumped by `depth_hf_recorder.py:164` (`_capture_snapshot` reads `dom.get_indicators()["dom_levels"]`). Confirmed empirically (bid prices at exact $100 multiples with gaps; `bid_price_0 == ask_price_0` in the mid bucket) and by the user: **no raw-L2 historical source exists and none can be captured retroactively.** This corrected design replaces the raw-L2 data type, splits the DOM key surface into recoverable vs unrecoverable, drops BookTracker from this slice, and reshapes the whole P2 program's feasibility.

---

## Quick path (what to build, bottom-up)

1. **Custom data type** — `BucketedDepthSnapshot(Data)` via `@customdataclass` in `backend_nautilus/data/depth_data.py`: carries per-side bucket prices+qtys + `mark_price` + `ts`. **NOT** `OrderBookDepth10`.
2. **Converter** — `bucketed_depth_from_df()` in `catalog_helpers.py`: one parquet row → one `BucketedDepthSnapshot`. Pure passthrough of buckets (no re-derivation of top-of-book).
3. **Loader** — `load_depth()` / `iter_depth()` in `data_loader.py`: stream depth parquet → converter → list of `BucketedDepthSnapshot`.
4. **Actor** — `DepthSnapshotActor(Actor)` in `indicators/depth/depth_actor.py`: subscribes to the custom data type via `subscribe_data`; consumes the bucketed snapshot **directly** (no BookTracker, no trade stream); sim-time throttle.
5. **Detector** — the ported DOM transform inside the actor: publishes **8 recoverable keys** + **3 `None` keys** (with a one-time visible coverage warning) to `RegistryAdapter`.
6. **Prove it** — parity test (8 recoverable keys match legacy `DOMProcessor` on the same bucketed input; 3 keys are `None` + warning in the backtest path) + determinism test (bit-identical over two runs).

---

## The corrected fact (ground truth for every decision below)

`DOMProcessor.update(bids, asks)` computes two families of value:

| Family | Depends on | Recoverable from bucketed parquet? |
|--------|-----------|-----------------------------------|
| **Bucket aggregates** — `dom_levels`, `dom_bid_total`, `dom_ask_total`, `dom_ratio`, `dom_imbalance_pct`, `dom_pressure` | `_build_levels` ($100 buckets) | **YES** — buckets are exactly what the parquet stores |
| **Top-of-book** — `dom_best_bid`, `dom_best_ask`, `dom_spread`, `dom_spread_ticks`, `dom_mid_price` | `max(raw bids)` / `min(raw asks)` | **NO** for spread/best-price — the parquet has no raw levels; the "top" bucket on each side is the **same mid bucket** (`bid_price_0 == ask_price_0`), so spread collapses to 0/negative |

**Idempotent rebucketing (verified).** `_build_levels` buckets via `floor(price/100)*100`. Since every stored price is already an exact $100 multiple, re-feeding those prices through `_build_levels` is a **no-op** (`floor(70000/100)*100 == 70000`). Therefore driving the legacy `DOMProcessor` on the reconstructed bucketed dicts reproduces the aggregate keys **exactly** — this is what makes the parity test valid.

---

## Architecture decisions (ADR-style)

### D1 — Data type: custom `BucketedDepthSnapshot(Data)`, NOT `OrderBookDepth10`

**Decision.** Define a custom Nautilus data type and convert each parquet row into one instance:

```python
# backend_nautilus/data/depth_data.py
from nautilus_trader.model.custom import customdataclass
from nautilus_trader.model.data import Data  # base

@customdataclass
class BucketedDepthSnapshot(Data):
    instrument_id: InstrumentId
    bid_prices: list[float]   # $100 bucket floors, desc
    bid_qtys:   list[float]
    ask_prices: list[float]   # $100 bucket floors, asc
    ask_qtys:   list[float]
    mark_price: float
    # ts_event / ts_init provided by @customdataclass
```

Actor side: `self.subscribe_data(DataType(BucketedDepthSnapshot))` → delivered to `on_data(self, data)`. Backtest feed: `engine.add_data(list[BucketedDepthSnapshot])` (engine sorts by `ts_init`, interleaving with trades/bars in sim-time — same as `add_data(trade_ticks_from_df(...))` in `cache_build_core.py:186`).

**Rationale.**
- `OrderBookDepth10` **models raw L2 order levels**. Feeding bucketed DOM into it makes `dom_best_bid`/`dom_spread`/`dom_spread_ticks` **garbage** (the mid bucket is simultaneously the "best bid" and "best ask", so spread = 0 or negative). This is the exact bug finding #2300 caught in PR1.
- The data is a **1s aggregate snapshot of already-computed buckets**, not a book. A custom `Data` type that carries the buckets verbatim is an honest 1:1 model of what actually exists. No fabrication (no fake per-level counts, no invented raw levels, no synthetic sequencing).
- `@customdataclass` is confirmed in the installed package (`nautilus_trader/model/custom.py:31`); it supplies `ts_event`/`ts_init`, `to_dict`/`from_dict`, and Arrow/msgpack serialization for catalog use. `subscribe_data`/`on_data`/`add_data` are the standard custom-data plumbing.

**Consequence.** The prior PR1 converter (`depth10_from_df` → `OrderBookDepth10`) **must be discarded and reworked** into `bucketed_depth_from_df` → `BucketedDepthSnapshot`. No `BookOrder`/`bid_counts`/top-10-vs-20 truncation logic survives — the parquet has ≤20 buckets/side already, all carried as-is (no truncation needed or meaningful; a "level" here is a bucket, not a price rung).

**Rejected alternatives.**
- *Keep `OrderBookDepth10`* — rejected: it structurally lies about the data (raw levels that don't exist) and produces garbage top-of-book. This is the invalidated path.
- *`OrderBookDelta` with synthetic sequencing* — rejected: even more fabrication; there are no per-order events at all, only 1s bucket aggregates.

---

### D2 — DOM key surface: 8 recoverable + 3 `None` (loud, never phantom)

**Decision.** `DepthSnapshotActor` publishes the same 11 keys the legacy engine and frontend expect, but in **backtest** the 3 top-of-book keys degrade to `None` with a **one-time visible coverage warning** — never a phantom bucket-floor value.

| Key | Backtest value | Source | Note |
|-----|---------------|--------|------|
| `dom_levels` | recoverable | bucket list verbatim | mid→out order preserved |
| `dom_bid_total` | recoverable | Σ bid bucket qty | |
| `dom_ask_total` | recoverable | Σ ask bucket qty | |
| `dom_ratio` | recoverable | bid_total/ask_total | |
| `dom_imbalance_pct` | recoverable | (bid−ask)/total·100 | |
| `dom_pressure` | recoverable | derived from imbalance | |
| `dom_mid_price` | recoverable | **recorded `mark_price`** (not bucket-floor) | see below |
| `dom_best_ask` | recoverable* | nearest ask **bucket** {price=bucket floor, qty=bucket ask qty} | *bucket-granular, see asymmetry note |
| `dom_best_bid` | **`None`** | needs raw best bid | + coverage warning |
| `dom_spread` | **`None`** | needs raw best bid & ask | + coverage warning |
| `dom_spread_ticks` | **`None`** | derived from spread | + coverage warning |

**`dom_mid_price` from `mark_price`.** The parquet stores `mark_price` per row — a real, meaningful mid proxy. Backtest sources `dom_mid_price` from it (honest value), rather than the collapsed bucket-floor mid the naive DOM math would produce. This is a **same-shape / different-source** fidelity boundary: **live** computes mid from the raw book `(best_bid+best_ask)/2`; **backtest** uses recorded `mark_price`. Both are real mids to within a tick — documented, not phantom.

**Live vs backtest — same shape, different fidelity.** In **live** the actor is fed by the raw WS book (`btcusdt@depth@100ms`) and populates **all 11 keys** exactly as the legacy engine does today. In **backtest** it publishes **8 real values + 3 `None`**. Same actor class, same handler, same key names — only the upstream source (and therefore the achievable fidelity of 3 keys) differs. This is the fidelity contract's "same code path, source-dependent coverage" pattern, enforced loudly.

**Coverage warning.** On the first backtest snapshot, emit once (per the OI under-seeding precedent): `depth(backtest): dom_best_bid/dom_spread/dom_spread_ticks unavailable from bucketed source → None (raw L2 not recorded)`. A strategy YAML that references any of the 3 `None` keys in Cribado must resolve them to `None` (and be handled/flagged), never to a fabricated number.

**Asymmetry note — hand to spec.** Following the confirmed ground-truth split, `dom_best_ask` is retained as a **bucket-granular** aggregate while `dom_best_bid` degrades to `None`. But `dom_best_ask.price` is the **same mid bucket floor** as `dom_best_bid` would be — its *price* is not a true best ask, only its *qty* is a meaningful bucket aggregate. **Recommendation for spec:** consider degrading `dom_best_ask` to `None` too (or splitting it into `dom_near_ask_bucket_qty`) for symmetry and to avoid presenting a bucket floor as a "best ask price". Design honors the 8/3 contract as given; spec should ratify or correct this one edge.

---

### D3 — No BookTracker in this slice; the actor consumes the bucketed snapshot directly

**Decision.** Drop `BookTrackerActor` from Slice 1. `DepthSnapshotActor` reads `BucketedDepthSnapshot` and runs the DOM aggregate transform inline (ported from `dom.py`, aggregate path only).

**Rationale.** `BookTracker` exists to be the *single source of raw book-change events* (EXECUTION / PULLING / STACKING / NEW_LEVEL / REMOVED_LEVEL) by diffing consecutive **raw** snapshots and correlating with trades **at exact prices** (`book_tracker.py:_compare_side` + `_aggregate_trades_by_price`). On **$100-bucketed** data:
- "Levels" are buckets, so change classification is bucket-granular, not order-granular.
- Trade-vs-level correlation would require bucketing trades to $100 — a heavy approximation that changes the semantics of EXECUTION vs PULLING.
- **DOM needs none of this.** DOM is a pure aggregate over the current snapshot.

Introducing BookTracker now would be an abstraction that (a) doesn't earn its place for DOM and (b) would encode a raw-book semantics the historical data cannot honor. Defer it until a detector that is *feasible on bucketed data* actually needs cross-snapshot bucket diffs (see D6) — and even then, name it `BucketDeltaTracker` to avoid claiming raw-book fidelity.

**Rejected alternative.** *Keep BookTracker as the "single source of book changes" foundation* (prior D3). Rejected: it was justified by the raw-L2 assumption that finding #2300 falsified. On bucketed data it is neither needed nor faithful for this slice.

---

### D4 — No trade stream wired in this slice; single-stream actor

**Decision.** `DepthSnapshotActor` subscribes **only** to `BucketedDepthSnapshot`. It does **not** subscribe to `TradeTick`.

**Rationale.** The only reason to wire trades was BookTracker's EXECUTION/PULLING classification (D3), which is dropped. DOM does not read trades. The prior design's "dual-stream base proves the pattern" rationale is moot: the trade-correlated classification it was proving is **not meaningful on bucketed snapshots**. Wiring an unused stream now would be speculative complexity that models a fidelity we can't deliver.

**Consequence.** No `BaseDepthActor` dual-stream base and no `run_replay_loop` merge-sort plumbing for depth+trades in this slice. Depth data flows only through `engine.add_data(...)` / `subscribe_data` (native path) — the sim-time interleave is handled by the engine's `ts_init` sort, identical to how trades/bars already interleave. If a later bucket-feasible, trade-correlated detector appears, add the trade subscription then, with an honest bucket-level correlation model.

**Rejected alternative.** *Wire trades now to prove the dual-stream base* (prior D2/D3). Rejected: proves a pattern whose semantics the data cannot support; YAGNI + fidelity risk.

---

### D5 — Sim-time throttle & determinism (unchanged in principle)

**Decision.** Throttle registry publication on the **snapshot timestamp**, never wall-clock:

```python
now_s = data.ts_event / 1e9              # sim-time, never time.monotonic()
if now_s - self._last_publish_s >= DEPTH_INDICATOR_THROTTLE_S:
    self._last_publish_s = now_s
    self._publish()
```

The legacy `module.py:244` `time.monotonic()` throttle (a wall-clock leak) is **NOT** ported. At 1s cadence / 0.5s throttle every snapshot publishes, but the discipline holds for live parity. No `if backtest` branch in detector logic; the only sim-vs-wall split is the timestamp source (`_now_ms()` convention). Enforced by the no-wall-clock guard test.

**Determinism.** Bucket iteration order is deterministic (list order from the parquet, preserved into `dom_levels`); no dict-ordering nondeterminism. Two identical runs → bit-identical published DOM output.

---

### D6 — Parity + determinism test (redefined for bucketed reality)

**Location.** `backend_nautilus/tests/test_dom_parity.py`, `test_dom_determinism.py`.

**Parity harness (redefined).**
1. Load one real depth parquet window via `load_depth()` — **fixture from REAL data**, not synthetic (synthetic fixtures hid the original mismatch; finding #2300 learned this).
2. For each row, reconstruct `bids`/`asks` dicts from the bucket columns (the same shape the recorder split them into).
3. **Reference:** drive legacy `DOMProcessor.update(bids, asks)` → `get_indicators()`. By idempotent rebucketing, its aggregate keys are exact.
4. **Under test:** feed the same row as `BucketedDepthSnapshot` through `DepthSnapshotActor.on_data(...)` → published registry keys.
5. **Assert:**
   - The **8 recoverable keys** match legacy (aggregates strictly; `dom_mid_price` equals the row's `mark_price`; `dom_best_ask` matches the nearest-ask bucket).
   - The **3 unrecoverable keys** (`dom_best_bid`, `dom_spread`, `dom_spread_ticks`) are `None` **and** the coverage warning fired.
   - Structural mismatch on the 8 → **hard fail** (block merge). PnL-style numeric drift → diagnostic-only.

This keeps genuine independence (two separately-authored implementations of the same bucket math on the same bytes) per `feedback_verify_final_outputs_not_just_artifacts`, and it verifies the **producer** (the actor actually writes the keys) per `feedback_verify_producer_not_just_consumer`.

**Determinism test.** Run the actor over the same window twice; assert the full published sequence is bit-identical.

**No-wall-clock guard.** Extend `test_no_wall_clock_backtest_paths.py` to cover `depth_actor.py` and `depth_data.py`.

---

## D7 — P2 PROGRAM FEASIBILITY RESHAPING (read before scoping the rest of the port)

The bucketed-source fact does not just change Slice 1 — it **caps what the whole Módulo 3.2 port can ever deliver from historical backtest data.** Detectors that need sub-bucket / per-order / exact-price resolution **cannot be faithfully backtested**, because that resolution was never recorded and cannot be reconstructed.

| Detector | Backtest feasibility on bucketed data | Why |
|----------|--------------------------------------|-----|
| **DOM** (this slice) | **Feasible (8/11 keys)** | pure bucket aggregate; 3 top-of-book keys → `None` |
| `walls` (bucket-scale) | **Partial — bucket granularity only** | a "$100 bucket with large qty" is detectable; an exact-price wall is NOT |
| `stacking` | **Partial** | growth of a bucket's qty across snapshots is visible; per-order stacking is not |
| `pulling` | **Degraded** | bucket qty drop across snapshots visible, but EXECUTION-vs-PULLING needs exact trade↔level correlation → bucket-approx only |
| `pay_movement` / `exhaustion` | **Assess per definition** | if defined over bucket aggregates/mid movement → feasible; if over raw levels → not |
| `absorption_passive` | **Infeasible (faithfully)** | needs trades vs exact passive price level; bucketing destroys it |
| `spoofing` | **Infeasible** | needs raw order place+cancel lifecycle at exact price |
| `layering` | **Infeasible** | needs multiple orders at adjacent exact prices (sub-bucket) |
| `flipping` | **Infeasible** | needs raw order lifecycle |
| `ltht` | **Infeasible** | needs sub-bucket / hidden-order resolution |
| queue-position (P1.4) | **Infeasible** | needs per-order sequence IDs (never recorded) |
| `heatmap` | **Infeasible at price resolution** | bucket-only heat is possible but not the raw-price heatmap |
| `ob_depth`, `wall_persistence`, `passive_level_tracker` | **Live-only (unchanged)** | REST deep-OB / 14-day SQLite; no backtest source |

**Program implication (for the user to decide scope):**
1. **Feasible-now program** = DOM + bucket-granular walls/stacking + (possibly) pay_movement/exhaustion. These can ship as SCREENING indicators from historical data.
2. **Infeasible-without-raw-L2** = spoofing, layering, flipping, ltht, absorption_passive, queue-position, price-resolution heatmap. These **cannot be backtested faithfully** on existing data. Options: (a) start capturing raw L2 going forward for *future* backtests (does nothing for existing history), (b) keep them **live-only** (no backtest screening), or (c) drop them from the backtest port entirely.
3. The prior framing ("port ~14 detectors as mechanical repeats of Slice 1") **does not hold** — roughly half the deferred detectors are gated on data that doesn't exist. Recommend the user re-scope P2 to the feasible set and explicitly decide the fate of the infeasible set before planning further slices.

---

## Component map & data flow

```
data/btcusdt/depth_snapshots/*.parquet   (1s, $100-bucketed DOM, 82 cols)
        │  load_depth() / iter_depth()               [data_loader.py]
        ▼
   bucketed_depth_from_df(row) → BucketedDepthSnapshot   [catalog_helpers.py + depth_data.py]
        │
        └── native path:  engine.add_data(depth_snapshots)  (sorted by ts_init, interleaved in sim-time)
        ▼
   DepthSnapshotActor  (subscribe_data(DataType(BucketedDepthSnapshot)); sim-time throttle)
        └─ on_data → DOM aggregate transform (ported dom.py, aggregate path)
             ├─ 8 recoverable keys → RegistryAdapter.set(...)
             └─ 3 top-of-book keys → None + one-time coverage warning
        ▼
   YAML strategy reads dom_* keys in Cribado (SCREENING-only; 3 keys are None)
```

**New files**
- `backend_nautilus/data/depth_data.py` — `BucketedDepthSnapshot(Data)` (`@customdataclass`).
- `backend_nautilus/indicators/depth/__init__.py`
- `backend_nautilus/indicators/depth/depth_actor.py` — `DepthSnapshotActor` (+ ported DOM aggregate calculator).
- `backend_nautilus/tests/test_dom_parity.py`, `test_dom_determinism.py`

**Narrow edits (append-only where possible)**
- `catalog_helpers.py` — **append** `bucketed_depth_from_df()`. Discard the prior `depth10_from_df` branch if it landed.
- `data_loader.py` — **append** `load_depth()`/`iter_depth()`; leave `_AVAILABILITY_SCHEMA_COLUMNS["depth_snapshots"]` intact (L2-column awareness only inside the new loader).
- `engine_runner.py` — add `DepthSnapshotActor` to the factory (gated); feed depth via `add_data`.
- `actor_planner.py` — map `dom_*` → `{DepthSnapshotActor}`, **additive & gated**; do not alter the 22-actor canonical plan or `assert_full_canonical_plan`; surface SCREENING-only trust tier in metadata.

---

## Constraints preserved (verified against code)

- **P1.3 dead-stop guards untouched.** No edits to `ExecutionMode` (`config.py`), `run_backtest_nautilus.py` fail-fast (~1318), or `yaml_signal_strategy.py` `NotImplementedError` (~316). Indicators only; no fills.
- **Canonical 22-actor plan intact.** Depth actor is additive and gated on `dom_*` being referenced; non-depth cache builds stay exactly 22.
- **Fidelity — same code path live+backtest.** Same `DepthSnapshotActor` class both sides; only the source differs (live raw WS book → all 11 keys; backtest bucketed parquet → 8 + 3×`None`).
- **Sim-time, not wall-clock** (D5). Enforced by test.
- **Determinism** — bit-identical (D5/D6).
- **No silent degradation** — CENTRAL here: the 3 unrecoverable keys publish `None` + visible coverage warning; `dom_mid_price` uses honest `mark_price`; never a phantom bucket floor.
- **SCREENING-only trust tier** — planner metadata + docs; no promotion path.

---

## Risks & assumptions to verify in tasks

- **Prior PR1 must be reworked.** `depth10_from_df`/`OrderBookDepth10` output is discarded; converter/loader now emit `BucketedDepthSnapshot`. Any merged PR1 artifact on `feat/nautilus-depth-screening-pr1` needs revert/rewrite.
- **Custom-data runtime wiring.** Verify in a task: `engine.add_data(list[BucketedDepthSnapshot])` dispatches to `on_data` and interleaves by `ts_init` with trades/bars; `subscribe_data(DataType(BucketedDepthSnapshot))` in `on_start`. `@customdataclass` confirmed (`custom.py:31`); the `add_data`/`subscribe_data`/`on_data` triad is standard but should be smoke-tested once.
- **`dom_best_ask` asymmetry** (D2) — flagged to spec; resolve before locking the key surface.
- **`dom_mid_price` = mark_price** changes the source vs live — confirm `mark_price` is populated and sane in the parquet windows used (it is a recorded column).
- **P2 program re-scope (D7)** — the infeasible detector set is an unresolved *program-level* decision the user must make; do not plan those slices as "mechanical".
- **Spec must be updated** (flagged for the spec re-run): the `OrderBookDepth10` converter requirement, the "top-10 truncation" requirement, the dual-stream actor requirement, the BookTracker requirement, and the 11-key "all non-`None`" parity requirement all **break** under this corrected design and must be rewritten to the `BucketedDepthSnapshot` + 8/3 model.

---

## Next step

`sdd-spec` re-run (to align the spec with this corrected design), then `sdd-tasks`. Load-bearing specs: **D1** (custom data type), **D2** (8 recoverable / 3 `None`), **D7** (program feasibility). Everything else is mechanical.
