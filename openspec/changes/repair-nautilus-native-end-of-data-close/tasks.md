# Tasks: Repair Nautilus Native END_OF_DATA Close

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~80-100 |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | Single PR |
| Delivery strategy | auto-forecast |
| Chain strategy | stacked-to-main |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: stacked-to-main
400-line budget risk: Low

## Phase 1: Track Last Bar Close in Strategy

- [x] 1.1 Add `_last_bar_close_price: Optional[float] = None` and `_last_bar_close_ms: float = 0.0` fields in `YAMLSignalStrategy.__init__()` after `_last_eval_ms`
- [x] 1.2 In `on_bar()` 5m branch, update `_last_bar_close_price = float(bar.close)` and `_last_bar_close_ms = bar.ts_event // 1_000_000` after `self._last_eval_ms = now_ms`

## Phase 2: Native END_OF_DATA Synthetic Close

- [x] 2.1 Add `_force_close_native_end_of_data_if_backtest()` method to `YAMLSignalStrategy` with the 5-condition gate (`_sim is None`, `execution_mode == "nautilus_trade_fill"`, `not live_mode`, `_native_open_trade is not None`, status `"OPEN"`)
- [x] 2.2 Implement ledger mutate inside the helper: set `exit_time`/`exit_price`/`exit_reason="END_OF_DATA"`/`status="CLOSED"`/`exit_source="native_end_of_data_synthetic"` on the existing `_native_open_trade` dict; do NOT append a second trade; reset `_native_open_trade`, `_current_position`, `_pending_native_exit`, `_pending_native_exit_reason` to None; do NOT record equity/PnL
- [x] 2.3 Wire `_force_close_native_end_of_data_if_backtest()` call at the end of the native `on_stop()` branch, after `close_all_positions` (L337-344), so it runs when Nautilus did not fire `on_position_closed`

## Phase 3: Parity Test Promotion & Live-Mode Guard

- [x] 3.1 Remove `@pytest.mark.xfail` decorator from `test_native_compat_structural_parity` (L401-409) — expected count becomes compat=3 / native=3 with final `exit_reason="END_OF_DATA"`
- [x] 3.2 Add dedicated test `test_native_end_of_data_not_recorded_in_live_mode` in `test_paper_parity.py` — instantiate native strategy with `live_mode=True`, seed OPEN native row, call `on_stop()`, assert no synthetic close and row remains OPEN
- [x] 3.3 Run `pytest backend_nautilus/tests/test_paper_parity.py -v` to confirm: structural parity passes (3==3, direction/reason match), live-mode guard passes, compat bit-exact gate passes, all 16 tests green

## Phase 4: Documentation & Gate Review

- [x] 4.1 Add docstring to `_force_close_native_end_of_data_if_backtest` documenting: bar tracking must precede early return in `on_bar`; synthetic END_OF_DATA close has no Nautilus `PositionClosed` realized PnL (PnL excluded per spec); `exit_source="native_end_of_data_synthetic"` marks the trade for ledger auditing
- [x] 4.2 Verify no wall-clock (`time.time`, `datetime.now`, `time.monotonic`) in the helper and all sources are sim-derived (`_last_bar_close_price`, `_last_bar_close_ms`, `_get_current_price`, `_last_eval_ms`)

## Additional Changes (Discovered During Implementation)

- [x] A.1 Fix `_evaluate` FR-POS-1 outer gate: only check `_pending_native_exit` in live mode (backtest fills are synchronous)
- [x] A.2 Fix `_evaluate` FR-POS-2 inner loop gate: same — only check `_pending_native_exit` in live mode
- [x] A.3 Clear `_current_position` immediately after `close_all_positions` in backtest mode (`_submit_native_exit` full close branch) to allow same-bar re-entry matching compat lane behavior
- [x] A.4 Fix `_bar_index` in parity test to normalize ns→ms for native entry_time values
- [x] A.5 Make `_get_current_price()` fallback safe when `_bridge` is None
