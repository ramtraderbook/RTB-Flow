# Proposal: Nautilus Native Execution Trustworthy (SDD-1)

> Phase: propose · Project: rtb-flow-v1.0 · Store: hybrid
> Engram: `sdd/nautilus-native-execution-trustworthy/proposal`

## Intent

Make `nautilus_trade_fill` (native Nautilus orders/fills) trustworthy enough to promote from
`EXPERIMENTAL` to `VALIDATED`. Three bounded gaps block promotion: a frozen-capital sizing bug
that breaks compat↔native fidelity after the first trade, a `trade_parity` gate that exists but
is not enforced, and a `signal_parity` gate never confirmed with real data. SDD-1 is the fidelity
base for the 3-change sequence — correctness before speed. Default execution stays
`compat_fixed_slippage`; this is NOT a default-mode switch.

## Scope

### In Scope
- **Frozen-capital fix (CORE)**: `_native_entry_quantity()` uses `self._native_current_equity` (rolling equity, Approach A) instead of `cfg.initial_capital`.
- **`pnl_gross` audit fix**: `native_trades_for_metrics()` sets `pnl_gross = realized_pnl + entry_fee + exit_fee`; `pnl_net` stays `realized_pnl` (net).
- **`trade_parity` gate**: add `test_native_parity.py` to `run_fidelity_gates.py` DEFAULT_ARGS + `EXPECTED_FIDELITY_GATES` in `run_backtest_nautilus.py`; tighten assertion from `status in {"pass","warning"}` to `status == "pass"`.
- **`signal_parity` confirmation**: run `run_fidelity_gates.py` with the nautilus venv against a verified-present aggTrades date; persist all 4 gates to `fidelity_gates_summary.json`.
- New test: sizing-after-loss proving native quantity shrinks after a losing trade.

### Out of Scope
- Making `nautilus_trade_fill` the DEFAULT mode (SDD-2/3 promotion decision).
- Portfolio-API-backed sizing (Approach B) — deferred.
- `nautilus_l2_fill` (Phase 5).
- `exit_conditions` YAML runtime evaluation (B3 — symmetric, deferred debt).
- Speed / mass-batch work (SDD-2).

## Capabilities

### New Capabilities
None.

### Modified Capabilities
- `execution`: native sizing MUST use rolling equity, not initial capital — fidelity behavior change.
- `fidelity`: add `trade_parity` as an enforced 4th gate requiring `"pass"`; `signal_parity` MUST be confirmed with real data and persisted.
- `nautilus-native-metrics`: `pnl_gross` MUST reflect pre-fee PnL distinct from net `pnl_net`.

## Approach

Approach 1 + 3 from exploration (no new architecture): patch sizing to the already-tracked
`_native_current_equity` (updated on `PositionClosed`), wire the existing parity test into the
gate runner, tighten its tolerance to `"pass"`, fix `pnl_gross` bookkeeping, add a sizing-after-loss
test, then run the full gate suite with the nautilus venv to flip `result_class` to `VALIDATED`.
~200 lines, 5 files, single PR.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modified | `_native_entry_quantity` rolling equity; `native_trades_for_metrics` pnl_gross |
| `scripts/run_fidelity_gates.py` | Modified | Add `trade_parity` to DEFAULT_ARGS + GATE_BY_PATTERN |
| `scripts/run_backtest_nautilus.py` | Modified | Add `"trade_parity"` to `EXPECTED_FIDELITY_GATES` |
| `backend_nautilus/tests/test_native_parity.py` | Modified | Require `status == "pass"` |
| `backend_nautilus/tests/test_metrics_event_ledger.py` | New tests | Sizing-after-loss + pnl_gross |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| `signal_parity` aggTrades file (`2026-03-10.parquet`) absent → gate skips silently → promotion blocked | Med | Precondition: verify data file exists or select an available date before running gates |
| Exit fill-price structural divergence (compat at ExitManager price, native at next tick) keeps parity at `"warning"` after capital fix | Med | Document the structural difference; justify any tolerance in `_compare_parity_metrics()` with explicit rationale |
| `_process_exit_inline()` mutates position state before fill arrives | Low | Sequential backtest safe; flag for live (SDD-3) |
| Determinism regression from sizing change | Low | Native 3× exact-match gate must still pass |

## Rollback Plan

Revert the 5-file diff. Native classification returns to `EXPERIMENTAL`; default
`compat_fixed_slippage` is untouched, so no production backtest path is affected. The added gate
is additive — removing it from DEFAULT_ARGS restores the prior 3-gate runner.

## Dependencies

- Nautilus venv: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe` (strict_tdd — default python silently collects 0 tests).
- An aggTrades parquet date present for the `signal_parity` 50K-tick replay.
- Fidelity inviolable: sim-time only, no wall-clock leaks, no `if backtest_mode` branches in indicator logic.

## Success Criteria

- [ ] `_native_entry_quantity` uses rolling equity; a new test proves sizing shrinks after a loss.
- [ ] All 4 gates (`wall_clock`, `determinism`, `signal_parity`, `trade_parity`) report `gate_status: "passed"` in `fidelity_gates_summary.json`, run with the nautilus venv.
- [ ] `trade_parity` assertion requires `"pass"` (not `"warning"`).
- [ ] A `nautilus_trade_fill` run with passing gates classifies as `result_class: "VALIDATED"`.
- [ ] `pnl_gross` reflects gross (pre-fee) PnL; `pnl_net` stays net.
- [ ] Native determinism 3× exact-match still passes (no regression).
