# Proposal: Liquidation (liq_*) Backtest Data Feed + Un-gate

## Intent

The 145 `liq_*` keys (`LiquidationActor` + `LiquidationCalculator`) are fully ported and
parity-tested, but in Nautilus backtests they **always publish `None`** — nothing feeds recorded
forceOrder events to the actor, so the generator gate re-blocks `liq_` (`_UNSUPPORTED_INDICATOR_PREFIXES`).
This change feeds the recorded liquidations parquet to the actor **sim-time-ordered (as-of, no
lookahead)** and un-gates `liq_` so strategies can finally reference cascade/liquidation signals in
the canonical engine. Scope is **Nautilus backtest only** (legacy is en retiro).

## Scope

### In Scope
- Add an in-actor **sim-time cursor** to `LiquidationActor` (OITrackerActor/`OILookup` precedent):
  load `DataLoader.load_liquidations(from,to)` (already day-sorted ascending) once, keep a monotonic
  `_next_idx`, and in `on_trade_tick` drain events with `timestamp <= sim_ts_ms` into
  `add_liquidation()` **before** the existing throttle/publish. O(1) amortized, never re-scanned.
- Restrict bulk `seed_events()` to **unit-test / live-injection** use only (never the production feed).
- Un-gate `liq_` consistently across: `nautilus_indicator_gate.py`, `test_liq_regated_in_nautilus.py`
  (invert to assert NOT flagged), `coverage_matrix.py` notes, `test_coverage_matrix.py`,
  `test_coverage_matrix_doc.py`.
- **Load-bearing acceptance test** using synthetic forceOrder parquet fixtures (`tmp_path`, since
  `data/` is gitignored): (a) `liq_*` non-`None` once events reach sim-time; (b) NO event with
  `timestamp > sim-time` influences the published value.

### Out of Scope (non-goals)
- `net_*` / `funding_*` actors — structurally identical unwired-feed pattern, different data sources; separate future change.
- Pre-replay-window liquidation warmup — no such mechanism exists; **deferred**. Early bars will have
  thin liq history until events accumulate within the replay window.
- Backfilling historical liquidations — Binance serves none (forward-only; ~2 days recorded so far).
  Real usefulness is data-capped and accrues forward; stated honestly, not solved here.
- CustomData / `engine.add_data()` route — rejected (more machinery; actor already subscribes to `TradeTick`).
- Any legacy `backend/` engine behavior change (gate file touch only).

## Capabilities

### New Capabilities
- `liquidation-backtest-feed`: sim-time-ordered (as-of, no-lookahead) feed of recorded forceOrder
  liquidations into `LiquidationActor` during Nautilus backtest, plus the generator un-gate contract.

### Modified Capabilities
- `orderflow-indicator-contracts`: `liq_*` keys move from "gated/always-None in backtest" to
  "supported, wired, as-of" status.

## Approach

In-actor monotonic cursor over pre-loaded, day-sorted liquidation events, drained per `on_trade_tick`
against `tick.ts_event` sim-time — never bulk-fed. Mirrors `OITrackerActor`'s "one calculator, two
feed paths (backtest parquet vs live WS)" pattern. No new actor, no engine_runner data-feed plumbing,
no `actor_plan_hash` change (`LiquidationActor` already in `FULL_ACTOR_ORDER`).

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/indicators/orderflow/liquidations_actor.py` | Modified | Cursor feed in `on_trade_tick`; `seed_events()` demoted to test/live-inject |
| `backend_nautilus/backtest/coverage_matrix.py` | Modified | Notes: wired/as-of status |
| `backend/generator/nautilus_indicator_gate.py` | Modified | Remove `"liq_"` from unsupported; docstring |
| `backend_nautilus/tests/test_liq_regated_in_nautilus.py` | Modified | Invert: `liq_` NOT flagged |
| `backend_nautilus/tests/test_coverage_matrix*.py` | Modified | Match new notes |
| `backend_nautilus/tests/test_liq_backtest_feed_asof.py` | New | Non-None + no-lookahead fidelity test |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Re-introducing bulk/eager consumption (lookahead) | Med | No-lookahead as-of test is the load-bearing guard — must not be skipped/weakened |
| 5 gate/matrix/test files drift into contradictory CI state | Med | Update all five in one PR |
| Thin real data (~2 days) → weak e2e validation | High | Synthetic parquet fixtures carry test burden; documented as data-capped |
| Stale Cribado cache built vs always-None actor | Low | `code_hash` changes → intentional cache invalidation (expected, not a defect) |

## Rollback Plan

Single, contained PR: `git revert`. Reverting restores the `"liq_"` gate and the always-`None`
backtest behavior. No schema change, no data migration, no actor_plan change. Only durable side
effect is a Cribado cache rebuild (code_hash drift), which is idempotent.

## Dependencies

- `DataLoader.load_liquidations()` / `has_liquidations()` (already present, day-sorted ascending).
- Recorded `data/{symbol}/liquidations/YYYY-MM-DD.parquet` for real runs (synthetic fixtures for tests).
- Post-merge Cribado cache rebuild (`build_cache_nautilus.py`).

## Success Criteria

- [ ] `liq_*` publish non-`None` in a Nautilus backtest once recorded events reach sim-time.
- [ ] No-lookahead as-of test proves future events never influence the published value (fails on bulk seed, passes on cursor).
- [ ] `liq_` accepted by the generator gate; all 5 gate/matrix/test files consistent, CI green.
- [ ] Sim-time only, deterministic, no wall-clock; `seed_events()` unused in production path.
