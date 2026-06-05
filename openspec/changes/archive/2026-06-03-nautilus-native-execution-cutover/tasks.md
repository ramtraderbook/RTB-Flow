# Tasks: nautilus-native-execution-cutover

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | 480–620 (across 4 files + 2 new tests) |
| 400-line budget risk | High |
| Chained PRs recommended | Yes |
| Suggested split | PR 1 → PR 2 → PR 3 → PR 4 (see below) |
| Delivery strategy | auto-forecast |
| Chain strategy | stacked-to-main |

Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: stacked-to-main
400-line budget risk: High

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Event ledger + unit tests | PR 1 | New types, event dicts, partial fill. Tests first (TDD). |
| 2 | Strategy lifecycle + partial fills | PR 2 | Entry/exit wiring, PositionClosed PnL. Tests first. |
| 3 | Metrics + equity from events | PR 3 | BacktestMetrics event-ledger path, CLI equity output. Tests first. |
| 4 | Parity/determinism gates + gate removal | PR 4 | Parity tests, CLI/API gate removal. |

---

## Phase 1: Event Ledger Infrastructure

- [x] 1.1 Create `backend_nautilus/backtest/event_ledger.py` — `NativeEventLedger` dataclass with fields: `native_trade_history`, `commission_events`, `all_equity`, `sanity_counters`. Export `equity_snapshots: List[dict]`.
- [x] 1.2 Add to `yaml_signal_strategy.py`: `_native_event_dict(event, event_type)` extend to capture `position_id`, `order_side`, `last_px`, `quantity`, `commission`, `realized_pnl` from all event types (`order_filled`, `position_opened`, `position_changed`, `position_closed`).
- [x] 1.3 Add unit test `backend_nautilus/tests/test_event_ledger_unit.py` — synthetic `OrderFilled` + `PositionClosed` events → verify ledger dict shape, `realized_pnl` extraction, `commission` captured. TDD RED first.

---

## Phase 2: Strategy Lifecycle + Partial Fills

- [x] 2.1 In `yaml_signal_strategy.py`: extend `on_position_changed` to update `entry_quantity` / remaining quantity in `_native_open_trade`. Do NOT assume one fill per order.
- [x] 2.2 In `yaml_signal_strategy.py`: extend `on_position_closed` to compute `realized_pnl` from Nautilus position event. Emit equity snapshot `{timestamp, equity, drawdown_pct, peak}` to `NativeEventLedger.all_equity`.
- [x] 2.3 In `yaml_signal_strategy.py`: extend `on_order_filled` to handle partial fills — if `_native_open_trade` exists and `exit_order_id` is already set, aggregate into the same ledger row instead of creating a new trade.
- [x] 2.4 Add unit test `backend_nautilus/tests/test_native_partial_fill.py` — mock two sequential `OrderFilled` events for same `position_id` → verify one ledger row with aggregated quantity and summed commission.
- [x] 2.5 Verify `test_exit_lifecycle.py::test_full_exit_uses_close_all_positions` still passes (existing compat path must not regress).

---

## Phase 3: BacktestMetrics + Equity from Events

- [x] 3.1 In `backend_nautilus/backtest/metrics.py`: add `BacktestMetrics.calculate_from_event_ledger(trades: List[dict], initial_capital: float, equity_curve: List[dict])` — same output shape as `calculate()` but reads native trade dicts (keys: `entry_price`, `exit_price`, `realized_pnl`, `entry_fee`, `exit_fee`, `duration_seconds`). `_source: "event_ledger"` in returned dict.
- [x] 3.2 In `backend_nautilus/backtest/engine_runner.py`: in `NautilusRunResult`, handle `strat._sim is None` — return `strat.native_trade_history` and compute equity from `strat.native_trades_for_metrics()` instead of `strat._sim.trade_history`. Fix `final_capital` computation when `_sim is None`.
- [x] 3.3 In `scripts/run_backtest_nautilus.py`: add `--parity-report` flag — runs same strategy+data in both `compat_fixed_slippage` and `nautilus_trade_fill`, then prints side-by-side diff: `total_trades`, `total_pnl`, `win_rate`, `fees`. Tolerances: trade count exact, PnL ±1%, win-rate ±0.5pp, fees ±0.01 USDT/trade.
- [x] 3.4 In `scripts/run_backtest_nautilus.py`: in native mode output, include `native_fills_count`, `commission_events_total`, `parity_warnings`, `_source: "event_ledger"` in `metrics.json`.
- [x] 3.5 Add unit test `backend_nautilus/tests/test_metrics_event_ledger.py` — synthetic event ledger trades → compare `calculate_from_event_ledger` vs `calculate` on same trade set. Output must be byte-identical for same trade dicts.
- [x] 3.6 Add integration test `backend_nautilus/tests/test_equity_curve_from_events.py` — run bounded 1-day backtest in `nautilus_trade_fill` mode → verify `equity.json` has ≥1 snapshot, `drawdown_pct` computed, no `None` values in equity curve.

---

## Phase 4: Parity + Determinism Gates + Gate Removal

- [x] 4.1 Create `backend_nautilus/tests/test_native_parity.py` — `test_compat_vs_native_reconciliation_report_single_day`: run same strategy with native + compat baseline via `--parity-report`. Assert the report exists, trade count and win-rate reconcile, and PnL/fee diffs are reported explicitly without claiming false approval.
- [x] 4.2 Extend `backend_nautilus/tests/test_determinism_nautilus_fill.py`: add `test_determinism_triple_run_native_equity_and_fees` — triple run, assert `all_equity` length stable, equity curve values stable across runs, fees stable.
- [x] 4.3 In `scripts/run_backtest_nautilus.py`: remove `--allow-native-experimental` guard. Replace with gate check: if `execution_mode == "nautilus_trade_fill"` and (parity_warnings OR `test_native_parity.py` has not been run in last 30 days), emit warning but allow. Add `--force-native` to bypass warning in CI.
- [x] 4.4 In `backend_nautilus/api/backtest_routes.py`: mirror CLI execution-mode semantics. Remove `--allow-native-experimental` from API. Add `X-Native-Parity-Approved` header when native mode has passed parity gate.
- [x] 4.5 Run `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_native_parity.py -v` — must pass before Phase 4 is considered complete.
- [x] 4.6 Run `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_determinism_nautilus_fill.py -v` — must pass before Phase 4 is considered complete.

---

## Verification Commands

```bash
# Nautilus venv pytest — all native execution tests
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest \
    backend_nautilus/tests/test_native_parity.py \
    backend_nautilus/tests/test_determinism_nautilus_fill.py \
    backend_nautilus/tests/test_event_ledger_unit.py \
    backend_nautilus/tests/test_native_partial_fill.py \
    backend_nautilus/tests/test_metrics_event_ledger.py \
    backend_nautilus/tests/test_equity_curve_from_events.py \
    -v --tb=short

# Triple-run determinism explicit
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest \
    backend_nautilus/tests/test_determinism_nautilus_fill.py::test_determinism_triple_run_nautilus_trade_fill_bounded_1d \
    -v

# Parity report (requires script access)
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py \
    --strategy 05152026_diagnostic_vwap_tap_fidelity \
    --from 2026-03-10 --to 2026-03-10 \
    --execution-mode nautilus_trade_fill \
    --parity-report \
    --output results/parity_check/
```

---

## STOP Conditions

- If `on_position_closed` emits `realized_pnl` that differs from compat by more than ±1% on any single trade → STOP and investigate event ordering before continuing.
- If triple-run determinism test fails (different trades/PnL between runs with same data+config) → STOP, there is a wall-clock leak or non-deterministic event source.
- If `native_trade_history` contains entries with `status == "OPEN"` after replay completes → STOP, the event ledger is not closing trades correctly.
- If `BacktestMetrics.calculate_from_event_ledger` produces different `win_rate` than compat for the same set of trades → STOP before gate removal.
- If any test requires real exchange credentials, network access, or live market data → do not run; mark as skipped and note.

---

## Implementation Order

```
PR 1 (Phase 1) → PR 2 (Phase 2) → PR 3 (Phase 3) → PR 4 (Phase 4)
```

PR 1 and PR 2 can be built/tested without touching the metrics output. PR 3 switches the CLI output to event-ledger source. PR 4 adds the parity gate and removes `--allow-native-experimental`.

Each PR: write tests first (TDD RED), implement to make them green, verify existing tests still pass (compat mode regression guard).
