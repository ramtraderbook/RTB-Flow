# Design: Net Positions (net_*) Backtest Data Feed + Un-gate

## Technical Approach

Mirror the just-shipped `liq-backtest-seeding` fix ~1:1. `NetPositionsCalculator` is a
**streaming append-to-deque** calculator (`feed()` appends to `_history_short`/`_history_week`
per poll row) — structurally identical to `LiquidationCalculator.add_liquidation()`. So the
liq-style passive-load + monotonic `_drain_up_to()` cursor is the exact fit (NOT the OILookup
point-value pattern, which does not build rolling history). Add a downloader, load recorded
top-trader ratio parquet once in `__init__`, drain per-tick against sim-time, scope to
`replay_start_ms`, and un-gate `net_` in the generator catalog. No new actor, no
`actor_plan_hash` change (`NetPositionsActor` already in `FULL_ACTOR_ORDER`,
actor_planner.py:48,545).

## Architecture Decisions

| Decision | Choice | Alternatives rejected | Rationale |
|---|---|---|---|
| Feed pattern | liq-style `_load_recorded_events()` + `_drain_up_to(sim_ts)` cursor | OILookup point lookup | Calc builds rolling deques → needs every row fed in order; OILookup returns one period value, wrong shape |
| Missing `price` in endpoint | Inject current `tick.price` at drain (track via `self._current_price`, set at top of `on_trade_tick`) | Store `price=0.0` (divergence dead); persist price in parquet | Endpoint returns no price; OI solves the same gap the same way (oi_tracker_actor.py:244 `update_price`, :290 inject). Current sim-tick price = no lookahead, matches live poll-price attach |
| No-lookahead scoping | Thread `replay_start_ms`, drop rows `timestamp < replay_start_ms` (inclusive at `==`) | Bulk `seed_events()` at t=0 | Exact liq_ CRITICAL: pre-window backlog would false-fire the opening bar; live starts cold |
| `seed_events()` | Demote to tests/live-inject only (docstring), add `inject_net_live()` | Keep as feed path | Bulk feed = lookahead; parity tests still use it standalone |
| Downloader | Clone `download_oi_history` (data_downloader.py:244) | New bespoke fetch loop | Same endpoint family, same windowed retention, `_validate_parquet` idempotency reused |

## Data Flow

    download_top_position_ratio ─→ data/{sym}/net_positions/YYYY-MM-DD.parquet
                                          │  (cols: timestamp,longAccount,shortAccount,longShortRatio)
        __init__: DataLoader.load_net_positions() ─→ self._events (sorted, ts>=replay_start_ms)
                                          │  LOAD ≠ FEED
        on_trade_tick(tick):
          self._current_price = tick.price
          _drain_up_to(sim_ts): while ev.ts <= sim_ts → feed(ev + price) ─→ NetPositionsCalculator
          throttled publish ─→ RegistryAdapter ─→ net_* keys

## File Changes

| File | Action | Description |
|---|---|---|
| `backend/backtest/data_downloader.py` | Modify | New `download_top_position_ratio` cloned from `download_oi_history:244`; endpoint `/futures/data/topLongShortPositionRatio`; write `net_positions/*.parquet` (cols int64 timestamp + 3 float64) |
| `scripts/download_history.py` | Modify | Invoke `download_top_position_ratio` alongside OI in both `fast`/`precise` branches (:144,:153) |
| `backend_nautilus/backtest/data_loader.py` | Modify | New `load_net_positions()` — one-line `_load_range(..., "net_positions", "timestamp")` (mirror `load_oi_history:142`) |
| `backend_nautilus/indicators/general/net_positions_actor.py` | Modify | Add `symbol`, `replay_start_ms` params; `_load_recorded_events()` + `_drain_up_to()` cursor + `self._current_price` tracking + price injection; `on_bar` defensive drain; demote `seed_events`; add `inject_net_live` |
| `backend_nautilus/backtest/engine_runner.py` | Modify | Pass `replay_start_ms=replay_start_ms` to `NetPositionsActor` at BOTH sites: build_registry_and_actors:996 and build_raw_actors_and_strategy:1467 (mirror LiquidationActor:1488) |
| `backend/generator/combinator.py` | Modify | Un-remove `net_` `_add(...)` at :715-717 (mirror `oi_trend_*`/`oi_percentile_*` shape :700-713) |
| `backend/llm/semantic_catalog.yaml` | Modify | Restore `net_*` entries (replace REMOVED note :9944-9952) |
| `backend_nautilus/backtest/coverage_matrix.py` | Modify | Update `:42` note → "feed wired, sim-time as-of cursor, replay_start_ms-scoped" |
| `tests/test_funding_net_removed_from_catalog.py` | Modify | SPLIT: `net_` asserted PRESENT; `funding_`/`next_funding_` stay ABSENT |
| `backend_nautilus/tests/test_net_backtest_feed_asof.py` | New | No-lookahead fidelity test (synthetic parquet, `tmp_path`) |

## Interfaces / Contracts

`NetPositionsActor.__init__(registry, data_dir, symbol="btcusdt", replay_start_ms=None)`.
Parquet schema: `timestamp:int64, longAccount:float64, shortAccount:float64, longShortRatio:float64`.
`feed()` event enriched with `price=self._current_price` at drain. Absent-data contract unchanged
(no parquet → all 8 keys `None`).

## Testing Strategy

| Layer | What | Approach |
|---|---|---|
| Unit (fidelity) | as-of (t2 sees t1+t2 not t3); pre-replay-start drop; `ts==replay_start_ms` kept; empty→None; determinism; cursor integrity | Synthetic `net_positions/*.parquet` in `tmp_path`; mirror `test_liq_backtest_feed_asof.py` classes; MUST fail against bulk-seed |
| Unit (parity) | Existing `test_net_positions_parity.py` still green | `seed_events` retained for standalone parity |
| Contract | `net_` present / `funding_` absent | Split `test_funding_net_removed_from_catalog.py` |

## Migration / Rollout

Single contained PR; `git revert` restores catalog removal + always-`None`. Only durable side
effect: Cribado cache rebuild (`code_hash` drift, idempotent). No schema/data migration, no
`actor_plan_hash` change. ~30-day endpoint retention is inherent (like OI) — stated, not solved.

## Open Questions

- [ ] Exact original `net_*` `_add(...)` arg set for combinator.py — recover from the removal commit `git show` (tasks-phase mechanical detail; keys/shape known from calculator).
- [ ] Confirm `build_raw_actors_and_strategy` passes `replay_start_ms` in live_mode without dropping needed rows — mirror LiquidationActor (unconditional); live feeds via `inject_net_live`, not the parquet drain.
