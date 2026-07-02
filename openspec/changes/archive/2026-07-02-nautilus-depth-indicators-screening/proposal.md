# Proposal — Nautilus Depth Indicators for Screening (Módulo 3.2 Port, First Vertical Slice)

**Change ID:** `nautilus-depth-indicators-screening`
**Status:** PROPOSED
**Owner:** Ramiro (@ramTraderBook)
**Engine:** `backend_nautilus/` (canonical Nautilus)
**Trust tier:** SCREENING-only (Cribado) — **NOT VALIDATED-promotable**
**Program:** Phase 5, Part P2 (depth indicators). First of several chained slices.

---

## Problem

The canonical Nautilus engine runs 22 actors covering Módulo 3.0 (General), 3.1 (Order Flow) and 3.3 (Technical) — all **trade/bar-driven**. Módulo 3.2 (Depth) is **NOT ported**: DOM, walls, stacking, pulling, spoofing, layering, absorption-passive, exhaustion and the rest of the ~14 depth detectors live only in the legacy engine (`backend/indicators/depth/`, 18 files, ~3463 lines) and are unavailable to any strategy that runs in the Nautilus backtester or in live.

Concretely, this means:

- Strategies cannot express depth-based theses (wall defense, spoofing fade, stacking confirmation) in the canonical engine at all — not even for candidate screening.
- The `docs/BACKTEST_INDICATOR_TIERS.md` coverage gap for Módulo 3.2 is permanent tech debt with no first step taken.
- There is **no precedent** in the codebase for a Nautilus actor that consumes ORDER BOOK data. The existing 22 actors subscribe only to `TradeTick`/`Bar`. Any depth port must first prove a new actor pattern that subscribes to book data (`OrderBookDepth10`), and that pattern does not exist yet.

## Why it matters

Depth is a core part of the RTB-Flow thesis (Order Flow + Level 2). Leaving Módulo 3.2 stranded in the legacy engine means the canonical engine can never screen depth-dependent strategies, and the fidelity guarantee (same indicator code path live and backtest) can never extend to depth. This change takes the **smallest safe first step** that unblocks the entire Módulo 3.2 port program without touching the unsolved L2-fill parity problem.

## Scope boundary — why P2 first, and why one vertical slice

The exploration (Engram `sdd/phase5-l2-depth-queue/explore`, obs #2290) recommends **P2-first** (depth indicators before L2 fills) because it is decoupled from the hardest unsolved problem — **book-aware fill parity** (P1.3), for which no independent source of L2 truth exists today. Depth **indicators** can be surfaced as SCREENING signals without any change to execution/fills, exactly as bar/trade indicators work today in Cribado.

Because there is zero precedent for a book-data-consuming actor, this change does **not** attempt the whole ~14-detector port. It ships the **smallest vertical slice that proves the pattern end-to-end**, so every follow-up detector becomes mechanical.

### In scope (this slice)

1. **Catalog converter** — new `OrderBookDepth10` builder in `backend_nautilus/data/catalog_helpers.py` that converts the RTB-owned 1s/20-level depth parquet (`data/btcusdt/depth_snapshots/*.parquet`, 82 flat cols: `timestamp, mark_price, bid_price_0..19, bid_qty_0..19, ask_price_0..19, ask_qty_0..19`) into Nautilus book data. `OrderBookDepth10` carries 10 levels/side; the source has 20 — document the top-10 truncation as a visible, deliberate slice decision (not silent loss).
2. **Depth loader** — `load_depth`/`iter_depth` in `backend_nautilus/backtest/data_loader.py` to stream depth snapshots into the backtest catalog alongside the existing aggTrade replay.
3. **New depth actor base** — a base/mixin (extending the existing actor conventions in `backend_nautilus/indicators/`) that subscribes to `OrderBookDepth10` AND `TradeTick` on the same actor. Depth detectors need both streams interleaved (legacy `process_trade_sync` feeds `book_tracker.add_trade()` and price setters together), which the 22 trade/bar-only actors never do.
4. **BookTracker actor** — port `backend/indicators/depth/book_tracker.py` (the core single-source-of-book-changes) as the first depth actor. Everything else in Módulo 3.2 is a listener on its output, so it is the correct foundation.
5. **ONE detector — DOM** — port `dom.py` (DOMProcessor) as the first pure-transform detector, wired through the Indicator Registry (`backend_nautilus/registry/`) so a strategy YAML can read DOM keys in Cribado.
6. **Structural parity test** — legacy-DOM vs Nautilus-DOM on the **same** 1s/20-level parquet window, asserting indicator-value structural parity (bucket structure, level counts, top-of-book, group-100 aggregation). This is indicator-value parity, which **is** achievable here — it is NOT the unsolved L2-FILL parity.
7. **Trust-tier + coverage docs** — mark DOM SCREENING-only in `docs/BACKTEST_INDICATOR_TIERS.md`; note the top-10 truncation and the SCREENING-only boundary.

### Out of scope (documented, deliberate)

- **P1.3 book-aware fills (`nautilus_l2_fill`)** — stays **blocked**. This change does NOT touch `ExecutionMode`, the `run_backtest_nautilus.py` fail-fast guard (~line 1318), or the `yaml_signal_strategy.py` `NotImplementedError` (~line 316). Those intentional dead-stop guards prevent silent fidelity-violating fallback and must remain intact. Separate future change.
- **P1.4 queue-position model** — separate future change; likely blocked on a data-capture upgrade (1s snapshots lack per-order sequence IDs). Not touched here.
- **The remaining ~13 detectors** — `walls`, `pulling`, `stacking`, `layering`, `pay_movement`, `absorption_passive`, `exhaustion`, then wall-dependent 2nd-order (`ltht`, `spoofing`, `flipping`), and `heatmap`. Deferred to follow-up chained slices once the pattern is proven by this slice.
- **Live-only components — EXCLUDED with documented fallbacks:**
  - `ob_depth.py` (OBDepthCalculator) — depends on REST polling (`rest_client`, `_periodic_ob_depth_refresh` every 30s) for deep OB beyond top levels. No REST poll exists in backtest. Excluded; when a later ported detector needs deep-OB inputs, it publishes `None` + a **visible coverage warning** (the OI under-seeding precedent), never a silent stub.
  - `wall_persistence.py` and `passive_level_tracker.py` — depend on 14-day rolling SQLite history (`depth_history.db`, live-only). No backtest equivalent. Excluded; any dependent detector degrades to `None` + visible coverage warning, never silent.
- **VALIDATED promotion of depth strategies** — a strategy using these depth indicators CANNOT be promoted to Replay Nautilus finalist / paper / testnet / real until P1.3 (L2 fills + parity gate) exists. This slice produces SCREENING signals only.

## Approach

Build the vertical slice bottom-up so each layer is testable before the next:

1. **Data in** — catalog converter (parquet → `OrderBookDepth10`) + depth loader. Prove a snapshot round-trips into the Nautilus catalog with correct top-of-book and level structure.
2. **Actor pattern** — new depth actor base subscribing to `OrderBookDepth10` + `TradeTick`. This is the load-bearing novelty: it establishes the book-data-consuming actor precedent the whole Módulo 3.2 port depends on.
3. **Core** — BookTracker actor as the single source of book-changes, emitting bids/asks dicts + changes to listeners (matching the legacy `register_listener` shape).
4. **First detector** — DOMProcessor as a BookTracker listener, publishing to the registry with the same keys the frontend/YAMLs already expect (group-100 DOM buckets).
5. **Prove it** — structural parity test vs legacy DOM on identical data; determinism check (same data + config → bit-identical DOM output, per the inviolable determinism rule).

### Fidelity contract (inviolable)

- **Same code path live and backtest.** The depth actor consumes `OrderBookDepth10` in both; only the data source differs (live WS depth vs replayed parquet). No `if backtest` branches in detector logic — only in time/IO helpers, per `_now_ms()`.
- **Sim-time, not wall-clock.** All throttling/windowing uses the trade/book timestamp, never `time.monotonic()`/`datetime.now()`.
- **No silent degradation.** Excluded live-only inputs surface `None` + a visible coverage warning, never a quiet zero/stub. This matches the OI under-seeding precedent and the project rule that fidelity gaps must be loud.
- **Trust tier stated explicitly.** DOM (and every Módulo 3.2 indicator from this program) is SCREENING-only until P1.3 lands. This does not claim VALIDATED status and cannot gate promotion to real capital.

## Success criteria

1. The 1s/20-level depth parquet loads into the Nautilus backtest catalog as `OrderBookDepth10`, with correct top-of-book and level ordering (top-10 truncation documented).
2. A depth actor subscribed to `OrderBookDepth10` + `TradeTick` receives interleaved book+trade updates in sim-time order — establishing the reusable book-data-actor pattern.
3. BookTracker publishes book-changes; DOMProcessor consumes them and publishes DOM keys to the registry, readable by a strategy YAML in Cribado.
4. **Structural parity:** Nautilus DOM matches legacy DOM on the same data (bucket structure, level counts, group-100 aggregation) — hard-blocking; any PnL-style numeric divergence is diagnostic-only, but structural DOM shape must match.
5. **Determinism:** two identical runs produce bit-identical DOM output.
6. Docs mark DOM SCREENING-only; excluded live-only components documented with their fallback contract.

## Review Workload Forecast

- **This first slice (only):** estimated **~450–650 changed lines** — new catalog converter (~120), depth loader (~80), depth actor base (~120), BookTracker actor (~180 ported/trimmed from legacy `book_tracker.py`), DOMProcessor actor (~150 ported from `dom.py`), parity + determinism tests (~150), registry wiring + docs (~80). This will likely **exceed the 400-line budget** → **chained/stacked PR recommended: Yes**. Decision needed before apply.
- **Full P2 program:** multi-slice, multi-week. This slice is slice 1 of ~5–7 (remaining detectors + wall-dependent 2nd-order + live-only fallbacks). The Review Workload Guard will fire on subsequent slices too — treat the whole port as a chained-PR program, not one change.

## Risks

- **No-precedent actor pattern** — no existing actor consumes book data; the `OrderBookDepth10`-vs-`OrderBookDelta` subscription choice and the dual-stream (book+trade) actor base are genuinely new design. Mitigation: this slice's entire purpose is to de-risk the pattern before the bulk port.
- **Hot-file coordination** — `catalog_helpers.py`, `data_loader.py`, and `registry/` are touched by the ongoing indicator/backtester work. Coordinate with the indicator agent to avoid "file modified since last read" conflicts; keep each slice's edits narrow.
- **Top-10 truncation** — `OrderBookDepth10` holds 10 levels/side vs the source's 20. DOM/near-book detectors are unaffected, but deeper detectors (walls/stacking further out) may need a richer book type or documented depth cap in a later slice. Flag now; decide per-detector.
- **Live-only fallbacks** — `ob_depth`/`wall_persistence`/`passive_level_tracker` must degrade loudly (`None` + warning). Silent stubbing would repeat the OI under-seeding failure mode. Enforced by the no-silent-degradation contract.
- **Screening-only limbo** — depth strategies built on these indicators cannot be promoted until P1.3 exists. Accepted, explicit tradeoff: value now is candidate screening, not validated execution.
- **Program framing** — multi-week; must be delivered as chained slices, not one PR.

## Open questions (for spec/design)

- `OrderBookDepth10` vs `OrderBookDelta` as the Nautilus data type for the converter — depth10 fits the 1s-snapshot cadence naturally; deltas would need synthetic sequencing. Design phase to confirm.
- Exact DOM registry key parity surface with the legacy engine (group-100 buckets) — spec to enumerate the keys asserted in the parity test.
- Whether BookTracker needs the trade stream in THIS slice or only when the trade-correlated detectors (absorption_passive) land — lean toward wiring both now to prove the dual-stream base.

See `spec.md` and `design.md` for the detailed requirements and architecture.
