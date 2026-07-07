# Proposal: Imbalance AggTrade Warmup

## Intent

Improve cold-start fidelity for `imbalance_*` indicators in Nautilus by warming `ImbalanceCalculator` from prior aggTrades, not klines.

The existing manual is correct: klines cannot seed footprint imbalance because they lack price-level distribution and aggressor side. The only fidelity-safe warmup source is tick/trade data (`aggTrades`) or a cache snapshot proven equivalent to replayed aggTrades.

## Scope

### In Scope

- Define a fidelity-safe warmup path for `ImbalanceActor` using aggTrades before the requested backtest start.
- Preserve the same calculator code path used during live/replay (`add_trade()` + `close_period()`), avoiding synthetic approximations.
- Make warmup optional/configurable and bounded.
- Add tests proving warmup changes initial history without fabricating values.
- Document why klines are forbidden for imbalance seed.

### Out of Scope

- Kline-based seeding for imbalance.
- Changing imbalance formulas, thresholds, or public key names.
- Changing `FootprintActor` or POI/Unfinished Auctions.
- Trusting Cribado PnL/WR for validation.

## Approach

Use SDD before implementation because this touches replay window semantics and can affect backtest determinism. The preferred design is an **aggTrades replay warmup**:

1. Determine a warmup window before `replay_start_ms` (default: enough bars for `IMBALANCE_LOOKBACK` per TF, capped by available data/config).
2. Replay prior aggTrades through a temporary or actor-owned `ImbalanceCalculator` using the same `add_trade()` path.
3. Emit period closes at canonical TF boundaries to populate `_history` before the first strategy evaluation.
4. Continue normal replay from `replay_start_ms` with the warmed calculator state.

## Success Criteria

- No kline approximation is introduced.
- Same inputs + config produce identical warmed imbalance history across runs.
- Warmup never reads future trades beyond `replay_start_ms`.
- Existing imbalance parity tests continue to pass.
- New tests prove cold vs warm behavior at boundary and no wall-clock usage.

## Risks

| Risk | Mitigation |
|---|---|
| Replaying long warmup windows increases runtime | Bound warmup and allow disabling; consider cache later. |
| Future data leak | Strict filter `timestamp < replay_start_ms`; tests around boundary. |
| Divergence from live path | Use same calculator `add_trade()` and `close_period()`; no synthetic klines. |
| Cache/key invalidation | Include warmup config in cache hash if connected to cache builds. |
