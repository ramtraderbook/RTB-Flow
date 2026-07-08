# Design: Liquidation (liq_*) Backtest Data Feed + Un-gate

## Technical Approach

Add an in-actor, sim-time-gated cursor to `LiquidationActor` (mirrors the `OITrackerActor`
"one calculator, two feed paths" precedent, oi_tracker_actor.py). Load the full recorded
liquidation set once as a globally-sorted list; drain events with `timestamp <= tick sim-time`
into `add_liquidation()` on each `on_trade_tick` **before** the existing throttle/publish. No
new actor, no `engine_runner` data-feed plumbing, no `actor_plan_hash` change. Satisfies spec
`liquidation-backtest-feed` (as-of, incremental cursor, deterministic, graceful-empty, un-gate).

## Architecture Decisions

### Decision: In-actor cursor over pre-loaded sorted list
**Choice**: Eager-load all events in `__init__` into `self._events` (list of dicts) + `self._next_idx=0`; drain in `on_trade_tick`.
**Alternatives**: (a) `CustomData`+`engine.add_data()` — more machinery, new `Data` type, engine_runner wiring; (b) bulk `seed_events()` — the current lookahead bug.
**Rationale**: Eager LOAD is not eager FEED — the list is passive; nothing reaches the calculator until a tick's sim-time reaches an event. Loading in `__init__` (like `OILookup`, oi_lookup.py:78) works in BOTH build paths regardless of whether `on_start()` runs (the manual `build_registry_and_actors` path seeds OI manually, not via `on_start`). O(1) amortized, monotonic pointer, never re-scanned.

### Decision: Self-discover date range — zero engine_runner touch
**Choice**: In `__init__`, glob `data/{symbol}/liquidations/*.parquet`, take min/max date, call `DataLoader(data_dir).load_liquidations(min,max,symbol)` (data_loader.py:221 → `_load_range` global mergesort, verified data_loader.py:499-504). Add `symbol="btcusdt"` default to `__init__`.
**Alternatives**: Pass `replay_start_ms`/`replay_end_ms` from engine_runner (build signatures lack `end`); build a new `LiquidationLookup` module.
**Rationale**: `OITrackerActor` is constructed with defaults (engine_runner never passes `symbol`); mirroring keeps engine_runner:1154 and :1484 **untouched**. Reuses the already-tested global sort path. ~2 days data → trivial RAM (exploration confirms).

### Decision: Demote `seed_events()` to test/live-inject only
**Choice**: Keep `seed_events()` for unit tests + a live `inject_liquidation_live(ev)` counterpart (WS forceOrder, no lookahead by construction); remove it from the production/backtest path. `on_start` must NOT eagerly consume events.
**Rationale**: Bulk feed at t=0 is the exact lookahead leak (coverage_matrix.py:56). Mirrors `inject_oi_live` (oi_tracker_actor.py:312).

## Data Flow

    data/{sym}/liquidations/*.parquet
        │ __init__: load_liquidations(min,max) → sorted list, _next_idx=0  (PASSIVE)
        ▼
    on_trade_tick(tick): sim_ts = tick.ts_event//1e6
        │ _drain_up_to(sim_ts): while events[_next_idx].ts <= sim_ts → calc.add_liquidation(); _next_idx++
        ▼ (BEFORE existing throttle at liquidations_actor.py:169)
    throttled get_all_indicators() → registry.set(liq_*)

Insertion point: new drain block at top of `on_trade_tick` (liquidations_actor.py:160), before the
`if not self._has_data` / throttle. `_has_data` becomes True on first drained event. Sim-time source:
`tick.ts_event` only (no wall-clock — INVIOLABLE).

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/indicators/orderflow/liquidations_actor.py` | Modify | Load sorted events in `__init__` (+`symbol` arg); `_drain_up_to()` + call in `on_trade_tick`; demote `seed_events`; add `inject_liquidation_live` |
| `backend/generator/nautilus_indicator_gate.py` | Modify | `_UNSUPPORTED_INDICATOR_PREFIXES = ()` (line 35); update docstring lines 9-13 |
| `backend_nautilus/tests/test_liq_regated_in_nautilus.py` | Modify | Invert: assert `liq_cascade_active` NOT flagged; update module docstring |
| `backend_nautilus/backtest/coverage_matrix.py` | Modify | Line 56 notes → "feed wired, sim-time as-of cursor; usable" (cosmetic/honesty) |
| `backend_nautilus/tests/test_liq_backtest_feed_asof.py` | Create | No-lookahead fidelity test (load-bearing) |
| `backend_nautilus/tests/test_coverage_matrix.py` / `_doc.py` | Verify-only | Already assert liq_ ready/not-unsupported (test_coverage_matrix.py:87, _doc.py:93) — must stay green, no edit expected |

engine_runner.py: **no change** (comment at :1157-1158 about external `seed_events` may be updated for accuracy).

## Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Unit | No-lookahead as-of | Synthetic `liquidations/YYYY-MM-DD.parquet` under `tmp_path` (data/ gitignored; mirror `test_data_loader_sort_stability_and_gaps.py`); events t1<t2<t3; drive `_drain_up_to(t2)` → assert published `liq_*` reflects t1+t2, NOT t3; **fails on bulk seed, passes on cursor** |
| Unit | Empty data → None | `tmp_path` with no parquet → all `liq_*` None, no error |
| Unit | Determinism | Two runs, same fixtures → bit-identical `liq_*` |
| Unit | Cursor integrity | Each event drained exactly once, none skipped when ts reached |
| Reuse | Event fixtures | `_gen_synthetic_liq_events` (test_liquidation_parity.py:43) |
| Gate | Un-gate consistency | Inverted `test_liq_regated`; coverage tests green |

`_drain_up_to(sim_ts_ms)` is extracted so tests drive it directly (no full Nautilus `TradeTick` construction needed).

## Migration / Rollout

Single PR, `git revert`-safe. Post-merge: rebuild Cribado cache (`code_hash` drift is intentional
invalidation of stale always-None entries, cache.py:272; `actor_plan_hash` unchanged —
`LiquidationActor` already in `FULL_ACTOR_ORDER`, actor_planner.py:64, selected at :547).

## Open Questions

- [ ] None blocking. Confirm build_registry_and_actors doesn't require `on_start` for the cursor — mitigated by loading in `__init__`.

## Size / Review

~1 actor rewrite + 1-line gate + 1 test invert + 1 new test + cosmetic notes. **400-line budget risk: Low.**
Single PR. The 5-file un-gate reduces to 2 functional edits + 1 new test + 1 cosmetic + 2 verify-only.
