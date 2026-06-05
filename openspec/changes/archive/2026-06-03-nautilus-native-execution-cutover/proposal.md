# Proposal: Nautilus-Native Execution Cutover

## Intent

`nautilus_trade_fill` mode exists but is experimental-gated with incomplete metrics. Close the gap: equity from events, parity vs compat, fidelity gates green, gate removable.

Affects **CANÓNICO** (`backend_nautilus/`) only.

## Scope

### In Scope
- Equity curve from Nautilus events (not single-endpoint approximation)
- Parity test: native vs compat — trade count exact, PnL ±1%, entry/exit ±1 bar
- Determinism x3 + no wall-clock leak for `nautilus_trade_fill`
- Metrics from `native_trade_history` with fee/PnL reconciliation
- Remove `--allow-native-experimental` gate after parity green
- CLI output consistency (native prints same summary fields as compat)

### Out of Scope
- `nautilus_l2_fill`, indicator cache, multi-strategy batch, performance optimization
- Live real-money, paper trading cutover, `TradeSimulator` removal

## Capabilities

### New
- `nautilus-native-metrics`: PnL/fees/equity from Nautilus event ledger

### Modified
- `execution` (delta): remove experimental gate, add equity-from-events scenario, add parity-vs-compat scenario
- `fidelity` (delta): add native determinism x3 + parity gate scenarios

## Approach

1. Track cumulative PnL per fill; emit equity snapshots on `on_position_closed`
2. Parity gate: same strategy+data both modes; compare count/timing/PnL/win-rate
3. Wire `BacktestMetrics` to native trade dicts; add fee breakdown from commission events
4. Gate removal: single CLI change after parity green

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modified | Equity snapshots, fee reconciliation |
| `scripts/run_backtest_nautilus.py` | Modified | Gate removal, equity wiring, parity helper |
| `backend_nautilus/tests/test_native_parity.py` | New | Native vs compat parity |
| `backend_nautilus/tests/test_determinism_native.py` | New | Triple-run determinism |
| `openspec/specs/execution/spec.md` | Modified | Delta: equity, parity scenarios |
| `openspec/specs/fidelity/spec.md` | Modified | Delta: native gate scenarios |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| PnL diverges from fill model differences | High | Tolerance-based parity, not exact match |
| Fee differences skew parity | Medium | Match Nautilus instrument fee to CLI taker_fee |
| Event lifecycle ordering differs | Medium | Extend existing event sanity tests |
| Dirty workspace conflicts | Low | New files only |

## Rollback Plan

`compat_fixed_slippage` remains default. Revert = remove `--execution-mode nautilus_trade_fill`. Gate removal is one CLI line. New test files are additive.

## Dependencies

- Existing native tests (`test_native_order_creation`, `test_exit_lifecycle`, `test_fill_order_correspondence`) must pass first
- Delta specs only (execution + fidelity specs already exist)

## Success Criteria

- [ ] Equity curve from events (not single-endpoint)
- [ ] Parity: native vs compat — count exact, PnL ±1%, timing ±1 bar
- [ ] Determinism x3 for `nautilus_trade_fill`
- [ ] No wall-clock leak in native paths
- [ ] CLI allows native without `--allow-native-experimental`
- [ ] Fee breakdown from Nautilus commission events
