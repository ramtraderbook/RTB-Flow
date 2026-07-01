# Proposal: OrderFlow AggTrade-only Indicators (VPIN, Toxicity Gate, POI, Unfinished Auctions)

## Intent

Add four new aggTrades-only OrderFlow indicators to the **canonical Nautilus** engine
(`backend_nautilus/`), enabling flow-toxicity and footprint-imbalance signals that do NOT depend
on Módulo 3.2 Depth (DOM) or forceOrder (liq) data — both of which are still unported/debt in
Nautilus. The four indicators are:

1. **VPIN** — Volume-synchronized Probability of Informed Trading. A flow-toxicity metric built
   from fixed-volume buckets of executed aggTrades, measuring absolute buy/sell volume imbalance.
2. **VPIN Toxicity Gate** — A boolean/level gate derived from the rolling VPIN series
   (`vpin_toxicity_active`, `vpin_toxicity_level`) consumable by YAML strategies to suppress
   entries during toxic order flow.
3. **POI (Point of Imbalance)** — Trade-footprint derived imbalance zones (per `$10` price level,
   reusing the existing footprint bucket scheme) where aggressive buy/sell volume is
   disproportionately concentrated. Trade-execution semantics, NOT resting-liquidity/DOM semantics.
4. **Unfinished Auctions** — Footprint-derived unfinished high/low flags at the bar extremes,
   indicating probable two-sided activity at the bar high and bar low without clean exhaustion.

These are **aggTrades-only**: they consume `timestamp`, `price`, `quantity`, `is_buyer_maker`
(the only fields exposed by the local `TradeTick` adapter). No new data sources. No Depth 3.2.
No forceOrder.

## Scope

### In Scope

- New calculator(s) under `backend_nautilus/indicators/orderflow/` implementing VPIN,
  toxicity gate, POI, and Unfinished Auctions from aggTrades only.
- New actor seam publishing flat registry keys through `RegistryAdapter`, subscribing to
  `TradeTick` plus the canonical 5 TFs' `Bar` events, using **sim-time only**
  (`tick.ts_event` / `bar.ts_event`) — no wall-clock in any decision path.
- Wiring into both `build_registry_and_actors()` and `build_raw_actors_and_strategy()` in
  `backend_nautilus/backtest/engine_runner.py`.
- Canonical actor order/prefix mapping in `backend_nautilus/backtest/actor_planner.py`
  — updating the asserted 22-actor count to 23 and adding `vpin_` / `poi_` /
  `unfinished_auction_` prefix mappings.
- Strict TDD unit + actor parity tests for every calculator/actor.
- Docs: `docs/ORDERFLOW_COVERAGE_MATRIX.md`, `backend_nautilus/backtest/coverage_matrix.py`,
  `docs/BACKTEST_INDICATOR_TIERS.md`, `manual/INDICATOR_MODULES_3X.md`.
- Semantic/catalog metadata so the LLM Generator can offer the new keys (path to be confirmed
  in spec — see Open Decisions).

### Out of Scope

- Any implementation in legacy `backend/` engine — only generator/catalog/docs touches allowed.
- Módulo 3.2 Depth port to Nautilus (separate long-term debt).
- Redesign of existing sweep/trapped/absorption/imbalance definitions — those remain canonical
  per the archived `canonical-orderflow-coverage` change.
- Revision of existing public orderflow indicator contracts (no renames).
- Promoting a profitable strategy from these indicators — final validation uses Replay Nautilus
  if/when YAMLs are written; **Cribado is never trusted for PnL/WR**.
- Native intrabar bracket exits coupling (`native-intrabar-bracket-exits` is a separate change).

## Open Decisions (confirm before/early in spec phase)

These are PROPOSED defaults with rationale. The spec phase MUST confirm each with Ramiro
(trader) before they lock into formulas/tests, because they drive signature behavior:

1. **VPIN bucket volume (`V`)** — Proposed `V = 1/50` of an estimated daily notional volume
   bucket, i.e. a fixed BTC volume per bucket. Open: is `V` a hardcoded constant (e.g.
   `V = 50 BTC per bucket`) or derived from rolling statistics? Default proposal:
   **fixed `V = 50 BTC`** (≈ 1.7 contracts BTC-equivalent on BTCUSDT). Confirm.
2. **VPIN rolling window (`N` buckets)** — Proposed `N = 50` buckets for the rolling mean
   of `|V_buy − V_sell| / V`. Standard VPIN literature uses ~50. Confirm.
3. **Toxicity gate thresholds** — Proposed percentile-based: `vpin_toxicity_active = True` when
   current VPIN ≥ 95th percentile of the rolling N-bucket history (warmup → None until ≥ 2×N
   buckets of history). Alternative: fixed absolute thresholds. Confirm percentile vs absolute
   and exact cutoff(s). Proposed level enum: `LOW | NORMAL | HIGH | EXTREME` at
   50/90/99 percentiles.
4. **POI semantics** — Proposed: trade-footprint POI. For each closed bar, compute per-`$10`
   price level buy/sell aggressive volume (reuse `FootprintCalculator`/`ImbalanceCalculator`
   bucket scheme); a level is a POI zone iff its dominant-side volume exceeds
   `k × median(dominant_volumes across bar levels)` with `k = 2.0`. Publish top-K (K = 20) zones
   per side per TF. **Open:** confirm `k` multiplier and whether POI should reuse
   `FootprintCalculator`'s already-published `footprint_profile_*` data (cross-actor read)
   vs. own per-level state. This affects actor ordering.
5. **Unfinished Auctions semantics** — Proposed: bar-high is `unfinished_auction_high` iff the
   `$10` bin at bar high has BOTH `buy_vol > 0` AND `sell_vol > 0` (two-sided continuation
   possible, no clean exhaustion); symmetric for low. This is a **trade-footprint** definition,
   NOT a DOM resting-liquidity definition. Confirm this maps to Ramiro's mental model of
   "unfinished auction" — escalation required if it does not match.
6. **One consolidated actor vs. family-specific actors** — Proposed: ONE calculator/actor pair
   `AggTradeOrderFlowExtrasActor` hosting all four families (tight volume/footprint reuse,
   minimal actor-count growth 22 → 23). Alternative: two actors (VPIN+gate tick-driven; POI+UA
   bar-close driven). Spec decides based on throttle/cadence differences.
7. **Catalog generation path** — `backend/llm/semantic_catalog.yaml` header says
   generated-by `_gen_catalog.py`, but `_gen_catalog.py` was NOT FOUND in this checkout. Spec
   must locate the real generation script or confirm manual-block editing is current practice
   before touching the catalog. **Escalation trigger** per context stop rules.

> These items are NOT implementation blockers for the proposal — they are decisions the spec
> must settle. The proposal locks the indicator SET, the architecture, and the contracts;
> numbers above are reasonable defaults to keep planning unblocked.

## Capabilities

### Modified Capabilities

- `orderflow-indicator-contracts` — Extends the existing public-key contract registry (from the
  archived `canonical-orderflow-coverage` change) to document the new `vpin_*`, `poi_*`, and
  `unfinished_auction_*` key contracts (name, value type, enum values, warmup/None behavior,
  deprecation status).

> No brand-new OpenSpec capability is introduced — this is an extension of the existing
> orderflow indicator contract family. Spec deltas live under
> `specs/orderflow-indicator-contracts/spec.md` (additive requirements).

## Approach

**Additive, single canonical engine, strict TDD, sim-time only.** One new calculator file per
family (or one consolidated calculator), one Nautilus `Actor` seam modeled on the existing
`ImbalanceActor` (bar-close publish) and `SweepActor` (tick-throttled publish) templates.
No code in legacy `backend/` except generator/catalog/docs touch-ups.

**PR strategy (auto-slice, ≤ 400 changed-line review budget each):**

- **Slice 1 — Spec/contract decision** (no code): lock the seven Open Decisions; finalize exact
  key names, formulas, thresholds, value types in `specs/orderflow-indicator-contracts/spec.md`.
- **Slice 2 — VPIN calculator + unit tests**: deterministic synthetic-trade tests for bucket
  formation, partial-bucket carryover across bar boundaries, warmup → `None` (NOT zero),
  percentile computation, toxicity gate transitions. No wall-clock imports.
- **Slice 3 — POI + Unfinished Auctions calculator + unit tests**: synthetic price-level
  imbalance tests; UA high/low two-sided edge cases; empty-bar / warmup → `None`.
- **Slice 4 — Actor seam + parity tests**: `AggTradeOrderFlowExtrasActor` (or family actors)
  with `TestClock`/`MessageBus`/`RegistryAdapter`, sim-time injection, throttled publishing,
  `MissingSimTimeError` on any `get_all_indicators(now_ts_ms=…)` path.
- **Slice 5 — Canonical wiring**: `engine_runner.py` (both builders), `actor_planner.py`
  (`FULL_ACTOR_ORDER` 22→23, prefix map `_actors_for_ref()`), `cache.py` hash note (intentional
  Nautilus cache rebuild), actor-order / coverage-matrix / no-wall-clock test updates.
- **Slice 6 — Docs/catalog/YAML example**: coverage matrix rows, coverage_matrix.py entries,
  tiers doc, manual section, ONE disabled example YAML (condition-evaluation test) — no
  promoted edge strategy.
- **Slice 7 — Validation pass**: new parity tests, then `test_no_wall_clock_backtest_paths.py`,
  `test_missing_sim_time_fail_loud.py`, `test_actor_planner.py`, `test_actor_order_c1.py`,
  `test_coverage_matrix.py`, `test_coverage_matrix_doc.py`, adjacent orderflow parity tests;
  optional bounded Replay Nautilus smoke (NOT Cribado PnL/WR).

## Affected Areas

| Area | Impact | Description |
| ------ | -------- | ------------- |
| `backend_nautilus/indicators/orderflow/vpin.py` | New | VPIN volume-bucket calculator + toxicity gate |
| `backend_nautilus/indicators/orderflow/poi.py` | New | POI trade-footprint zone calc + Unfinished Auctions |
| `backend_nautilus/indicators/orderflow/aggtrade_extras_actor.py` | New | Nautilus Actor seam (or two family actors per spec) |
| `backend_nautilus/backtest/engine_runner.py` | Modified | Wire new actor in both `build_registry_and_actors()` and `build_raw_actors_and_strategy()` |
| `backend_nautilus/backtest/actor_planner.py` | Modified | `FULL_ACTOR_ORDER` 22→23; `_actors_for_ref()` adds `vpin_`, `poi_`, `unfinished_auction_` |
| `backend_nautilus/backtest/cache.py` | Modified (note only) | Cache key hashes actor order — intentional invalidation; document in change |
| `backend_nautilus/backtest/coverage_matrix.py` | Modified | Add `CoverageEntry` rows for new families |
| `backend_nautilus/tests/test_vpin_parity.py` | New | VPIN calculator + actor parity |
| `backend_nautilus/tests/test_poi_unfinished_auction_parity.py` | New | POI + UA calculator + actor parity |
| `docs/ORDERFLOW_COVERAGE_MATRIX.md` | Modified | New rows under Módulo 3.1 |
| `docs/BACKTEST_INDICATOR_TIERS.md` | Modified | Tier 1 mentions new aggTrades-only OrderFlow indicators |
| `manual/INDICATOR_MODULES_3X.md` | Modified | Technical definitions for the four families |
| `backend/llm/semantic_catalog.yaml` | Modified (path TBD) | Semantic metadata IF generator path confirmed |
| `backend/generator/...` | Modified (if needed) | Only if runtime catalog doesn't auto-discover new keys |
| `openspec/changes/orderflow-aggtrade-indicators/specs/orderflow-indicator-contracts/spec.md` | New | Additive contract deltas (after Slice 1) |

**Fidelity impact:** No wall-clock leaks — all publication/decay/window logic uses
`tick.ts_event`/`bar.ts_event`; warmup publishes `None` not zero; YAML treats `None` as
non-triggering. Adding the actor changes the Nautilus cache key hash → intentional cache
rebuild (documented); Cribado PnL/WR remains unreliable (by-design) and must NOT be used to
promote these indicators.

## Risks

| Risk | Likelihood | Mitigation |
| ------ | ------------ | ------------ |
| POI/Unfinished Auction semantics don't match Ramiro's trading mental model | High | Spec-phase confirmation required; proposal provides explicit trade-footprint definitions so the gap is visible EARLY. Escalation trigger if unresolved after spec. |
| VPIN bucket size `V` and window `N` arbitrary → unverifiable edge | High | Lock defaults with rationale in spec; treat VPIN as an INFORMATIONAL/gate indicator, never as a standalone signal driver. Replay Nautilus validation only. |
| Warmup → fabricated zeros (fidelity break) | High | Tests assert `None` until ≥ 2×N buckets of history and ≥ 1 bar for footprint-based families; no zero defaults. |
| Wall-clock leak in new code | Blocker | `test_no_wall_clock_backtest_paths.py` AST scanner + runtime bounded-replay monkeypatch gate all new files; `MissingSimTimeError` guard on any `now_ts_ms` path. |
| Actor-count assertion (22) breaks | Medium | Deliberate update to 23 in `test_actor_planner.py`, `test_actor_order_c1.py`; intentional cache invalidation noted. |
| Cross-actor read of `footprint_profile_*` couples POI to `FootprintActor` ordering | Medium | If spec chooses own per-level state → no coupling; if it reuses footprint publish → update `IMPLICIT_CONTEXT_ACTORS` and `test_actor_order_c1.py`. Spec decides. |
| Semantic catalog generation path unknown (`_gen_catalog.py` missing) | Medium | Spec-phase escalation; do NOT hand-edit generated blocks unless project convention confirmed. Defer catalog/YAML to Slice 6 behind the resolution. |
| Footprint profile per-level performance under high volatility | Medium | Per-tick O(1); per-close O(levels); cap published zone lists (top K = 20); never copy full profile every tick. Parity test includes a 250k-trade perf smoke like footprint. |

## Rollback Plan

Every slice is independently revertible. New calculator/actor files are additive (`git revert`
of the slice). `engine_runner.py`/`actor_planner.py` modifications are localized factory-tuple
and prefix-map additions — revert restores 22 actors. Cache rebuild cost is the only durable
side effect (intentional). No data migrations, no schema changes, no breaking indicator
contract renames. The disabled example YAML carries no promoted edge, so reverting it changes
no live/paper behavior.

## Dependencies

- Local `TradeTick` adapter exposes only `timestamp`, `price`, `quantity`, `is_buyer_maker`
  (with `AggressorSide.SELLER` when `is_buyer_maker` true, else `BUYER`) — confirmed by
  `backend_nautilus/data/catalog_helpers.py`. No new data source needed.
- Existing `FootprintCalculator`/`ImbalanceCalculator` bucket scheme (`TICK_SIZE = 10.0` mins,
  per-`$10` price levels) as reference for POI/UA per-level structure.
- `MissingSimTimeError` (`backend_nautilus/indicators/errors.py`) for sim-time guard pattern.
- Nautilus screening cache rebuild awareness (operator expectation only — not a build).

## Success Criteria

- [ ] Spec (`specs/orderflow-indicator-contracts/spec.md`) finalizes the seven Open Decisions
      with exact formulas, key names, value types, warmup/None behavior, and thresholds.
- [ ] `test_vpin_parity.py` passes: bucket formation, cross-bar carryover, warmup → `None`,
      percentile computation, toxicity gate `LOW|NORMAL|HIGH|EXTREME` transitions.
- [ ] `test_poi_unfinished_auction_parity.py` passes: POI zone detection, top-K bounding,
      UA high/low two-sided flags, empty/warmup → `None`.
- [ ] `AggTradeOrderFlowExtrasActor` publishes all `vpin_*`, `poi_*`, `unfinished_auction_*`
      flat keys via `RegistryAdapter`; YAML condition resolution resolves
      `indicator + timeframe` correctly; missing keys evaluate non-triggering.
- [ ] Wall-clock invariant: new files introduce NO banned calls
      (`time.time`, `time.monotonic`, `datetime.now`, `_time.*`); `MissingSimTimeError`
      raised on any `get_all_indicators(now_ts_ms=None)` path; `test_no_wall_clock_backtest_paths.py`
      and `test_missing_sim_time_fail_loud.py` pass.
- [ ] Actor planner/coverage: `FULL_ACTOR_ORDER` updated to 23; `_actors_for_ref()` resolves the
      three new prefixes; `test_actor_planner.py`, `test_actor_order_c1.py`,
      `test_coverage_matrix.py`, `test_coverage_matrix_doc.py` pass.
- [ ] No regression in existing orderflow parity tests
      (`test_imbalance_parity.py`, `test_footprint_parity.py`, `test_sweep_parity.py`).
- [ ] Docs updated: `ORDERFLOW_COVERAGE_MATRIX.md` rows, `coverage_matrix.py` entries,
      `BACKTEST_INDICATOR_TIERS.md` mention, `manual/INDICATOR_MODULES_3X.md` section.
- [ ] Generator catalog/YAML updated ONLY after generation-path resolution (Slice 6) —
      no promoted edge strategy, Cribado PnL/WR never used for validation.

## Notes

- Memory/Engram persistence was requested in earlier context but Engram tools are not available
  in this proposal-executor runtime. Plan + artifacts persist via OpenSpec files only. Flagged
  in this proposal so the parent orchestrator can handle memory-saving in its own session.
- Skill resolution: `injected` — no independently-loaded `SKILL.md` files were required; the
  parent-injected Project Standards block (CLAUDE.md) governed all conventions.
- The proposal deliberately does NOT lock the seven Open Decisions — they are explicit
  product/trader inputs the spec phase MUST settle before code tests bake formulas in. The
  proposal locks the indicator SET, the architecture, aggTrades-only constraint, sim-time-only
  constraint, and the additive non-breaking nature. No implementation begins in this phase.
