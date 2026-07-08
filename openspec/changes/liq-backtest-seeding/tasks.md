# Tasks: Liquidation (liq_*) Backtest Data Feed + Un-gate

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~180-250 (1 actor rewrite + 1-line gate + 1 test invert + 1 new test file + cosmetic notes) |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | Single PR |
| Delivery strategy | ask-on-risk |
| Chain strategy | pending |

Decision needed before apply: Yes
Chained PRs recommended: No
Chain strategy: pending
400-line budget risk: Low

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Full change: cursor feed + un-gate + tests + docs | PR 1 | Single PR, self-contained, revert-safe |

## Phase 1: Actor Load + Cursor Infrastructure

- [x] 1.1 In `backend_nautilus/indicators/orderflow/liquidations_actor.py` `__init__`, add `symbol: str = "btcusdt"` param; glob `data/{symbol}/liquidations/*.parquet` under `self._data_dir`, take min/max date.
- [x] 1.2 In `__init__`, if parquet files exist, call `DataLoader(self._data_dir).load_liquidations(min_date, max_date, symbol)` to build `self._events` (globally sorted list) and `self._next_idx = 0`; if none exist, `self._events = []`. Mirror `OITrackerActor`/`OILookup` construction pattern exactly — load only, no feed.
- [x] 1.3 Do NOT call `self._calc.add_liquidation()` or set `self._has_data = True` from `__init__` or `on_start` based on loaded events — loading is passive.

## Phase 2: Drain Method + Tick Wiring

- [x] 2.1 Add `_drain_up_to(self, sim_ts_ms: int) -> None` method: while `self._next_idx < len(self._events)` and `self._events[self._next_idx]["timestamp"] <= sim_ts_ms`, call `self._calc.add_liquidation(self._events[self._next_idx])`, set `self._has_data = True`, increment `self._next_idx`. Never re-scan from 0, never skip.
- [x] 2.2 In `on_trade_tick`, compute `sim_ts_ms = tick.ts_event // 1_000_000` as before, then call `self._drain_up_to(sim_ts_ms)` BEFORE the existing `if not self._has_data: return` check and BEFORE the throttle/publish block (insertion point: top of method, line ~160).
- [x] 2.3 Keep the existing throttled `get_all_indicators()` / `registry.set()` block unchanged after the drain call.

## Phase 3: Demote seed_events, Add Live Injection

- [x] 3.1 Update `seed_events()` docstring/comment to state it is for unit tests only, not the production/backtest feed path — do not remove it (tests still use it).
- [x] 3.2 Add `inject_liquidation_live(self, ev: dict) -> None` mirroring `inject_oi_live` (oi_tracker_actor.py:312) for the live WS forceOrder path: call `self._calc.add_liquidation(ev)`, set `self._has_data = True`, publish.
- [x] 3.3 Confirm `on_start` still subscribes to trade ticks/bars and still publishes `_publish_none()` when `not self._has_data` at start (unchanged — data hasn't drained yet at t=0).

## Phase 4: Un-gate — Functional

- [x] 4.1 In `backend/generator/nautilus_indicator_gate.py`, remove `liq_` from `_UNSUPPORTED_INDICATOR_PREFIXES` (line 35) — set to `()`.
- [x] 4.2 Update the module docstring (lines 9-13) to remove the "liq_* liquidation indicators... publish None" note; replace with a short line stating liq_* is now fed via sim-time cursor and supported.
- [x] 4.3 In `backend_nautilus/tests/test_liq_regated_in_nautilus.py`, invert the assertion: `liq_cascade_active` (and representative `liq_*` keys) must NOT appear in `find_unsupported_nautilus_indicators()` output; update module docstring to reflect "un-gated" status.

## Phase 5: Un-gate — Cosmetic / Verify

- [x] 5.1 In `backend_nautilus/backtest/coverage_matrix.py` line 56, update the note to reflect "feed wired, sim-time as-of cursor; usable" instead of the stale gated/unsupported wording.
- [x] 5.2 Run `backend_nautilus/tests/test_coverage_matrix.py:87` and confirm it passes without edits (already asserts liq_* ready).
- [x] 5.3 Run `backend_nautilus/tests/test_coverage_matrix_doc.py:93` and confirm it passes without edits (already asserts liq_* not-unsupported).

## Phase 6: Load-Bearing Fidelity Test

- [x] 6.1 Create `backend_nautilus/tests/test_liq_backtest_feed_asof.py`. Reuse `_gen_synthetic_liq_events` pattern from `test_liquidation_parity.py:43` to build synthetic forceOrder parquet fixtures under `tmp_path` (mirror `test_data_loader_sort_stability_and_gaps.py` for the parquet layout).
- [x] 6.2 Test: no-lookahead as-of — write events at `t1 < t2 < t3`; construct the actor against the `tmp_path` data dir; call `_drain_up_to(t2)` directly; assert published `liq_*` reflects `t1`+`t2` contributions only, NOT `t3`. Assert the same test FAILS if run against a bulk-seed (`seed_events(all_events)`) implementation — i.e. structure the assertion so it distinguishes cursor-gated from bulk-fed state.
- [x] 6.3 Test: empty data — `tmp_path` with no parquet files → actor loads `self._events == []`; all `liq_*` publish `None`; no exception raised.
- [x] 6.4 Test: determinism — run the same fixture set through two fresh actor instances; assert bit-identical `liq_*` output at each checkpoint sim-time.
- [x] 6.5 Test: cursor integrity — drive `_drain_up_to()` with monotonically increasing sim-times across multiple calls; assert each event is drained exactly once (track via `_next_idx` progression or a call-count spy on `add_liquidation`), and no event whose timestamp has been reached is left undrained.

## Phase 7: Docs

- [x] 7.1 Add a short note (e.g. in `docs/NAUTILUS_BACKTESTER_USAGE.md` or `docs/BACKTEST_INDICATOR_TIERS.md`, wherever the existing liq_* gated note lives) that Cribado cache rebuild is required post-merge: `code_hash` drift is intentional (invalidates stale always-None cache entries, `cache.py:272`); `actor_plan_hash` is unchanged (`LiquidationActor` already in `FULL_ACTOR_ORDER`, no new actor).
