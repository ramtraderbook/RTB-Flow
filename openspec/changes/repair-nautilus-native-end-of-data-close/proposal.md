# Proposal: Repair Nautilus Native END_OF_DATA Close (backtest parity)

## Intent

Native `nautilus_trade_fill` backtest lane drops the final `END_OF_DATA` close trade
that the compat lane records, producing a trade-count divergence (compat=3 / native=2)
kept alive by `test_native_compat_structural_parity` xfail. Root cause: native
`on_stop()` submits an async `close_all_positions()` order to `SimulatedExchange`, but
the engine ends before any further tick/dispatch delivers the fill, so
`on_position_closed` never fires and the native ledger never closes the open position.
The compat lane closes synchronously via `TradeSimulator.force_close_all()` recorder an
`END_OF_DATA` trade.

## Scope

### In Scope
- Force-close reconciliation for the **native backtest lane only**: after engine run,
  any still-OPEN `_native_open_trade` is closed in the native ledger with
  `exit_reason="END_OF_DATA"` at last-known close price.
- Promotion of `test_native_compat_structural_parity` from `xfail` to enforce parity
  (compat=3 / native=3) once the fix lands.
- Determinism guard: force-close price derived from sim-time / bar close, never wall-clock.

### Out of Scope
- Live/paper/testnet `on_stop()` semantics — UNCHANGED. Real capital positions keep
  being closed by the real exchange; a synthetic ledger close is forbidden there.
- Entry-fill mechanics, partial-close (TP1) ledger, PnL/portfolio extraction slices.
- Cache rebuild, fixture regeneration, YAML strategy changes.

## Capabilities

> Research of `openspec/specs/` performed. Existing spec `native-exit-timing` governs
> native exit ordering; this change ADDS a backtest lane requirement (net-NEW) rather
> than MODIFYING an existing requirement (compat bit-exactness is already covered by
> NET-2 and MUST NOT be touched).

### New Capabilities
- `native-end-of-data-close`: Ensures the native backtest lane records a final
  `END_OF_DATA` close trade when the engine terminates with an open position, so
  native trade_count matches the compat lane. Gated to backtest only.

### Modified Capabilities
- None. (`native-exit-timing` requirements NET-1/NET-2/NET-3 remain intact; NET-2
  contractually guarantees compat stays bit-exact, which this change must preserve.)

## Approach

Add a backtest-gated reconciliation invoked after `engine.run()` in the native backtest
harness (`run_backtest_nautilus.py` / `engine_runner` test path), OR a backtest-only
branch in `YAMLSignalStrategy.on_stop()` native section (guarded by
`not self._config.live_mode`). When `_native_open_trade` is still OPEN after the
`close_all_positions()` submit, record a synthetic `END_OF_DATA` close in the native
ledger using `_last_eval_ms` (sim-time) and the last bar close price — mirroring compat's
`force_close_all(price, "END_OF_DATA")` trade. No wall-clock. Live path skips this
branch entirely (real exchange owns the close).

Downselect between harness-level vs on_stop-branch during design; both preserve live
semantics. Recommendation: on_stop branch — single site, testable with existing kernel
fixture.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modified | Backtest-gated END_OF_DATA ledger close in native on_stop branch |
| `backend_nautilus/tests/test_paper_parity.py` | Modified | Remove `@pytest.mark.xfail` on `test_native_compat_structural_parity`; assert 3==3 |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Synthetic close leaks into live/paper runtime | Low | Hard `not live_mode` gate + test asserting live on_stop records no END_OF_DATA trade |
| Compat bit-exactness broken (NET-2) | Low | Change touches native lane only; compat path code untouched; NET-3 parity suite gates merge |
| Force-close PnL differs from a real fill | Med | Out of scope: structural parity (count/direction/reason) is the gate; PnL assertion intentionally excludes (per test header) |
| Force-close price uses stale `_last_eval_ms` | Low | Sim-time only; derives from last bar close, deterministic across runs |

## Rollback Plan

Revert the on_stop native branch addition and re-apply `@pytest.mark.xfail` with the
existing reason string. Single-file revert in `yaml_signal_strategy.py` plus one-line
decorator restore in `test_paper_parity.py`. No cache/data touched.

## Dependencies

- Existing fixture `backend_nautilus/tests/fixtures/expected_trades.json` already
  encodes the compat `END_OF_DATA` trade as trade #3 — no fixture regeneration needed.
- Nautilus kernel context for the parity native test harness already exists.

## Success Criteria

- [ ] `test_native_compat_structural_parity` passes (no xfail) — compat=3 / native=3,
      direction + exit_reason sequences match, bar-window within tolerance.
- [ ] Compat parity gate (`test_paper_replay_parity`) unchanged — 6 passed.
- [ ] No native END_OF_DATA trade recorded when `live_mode=True` (dedicated test).
- [ ] No wall-clock introduced — backtest determinism untouched.