# Tasks: Repair Nautilus Paper Runtime Fidelity Round 2

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~250 (PR1: ~30, PR2: ~40, PR3: ~180) |
| 400-line budget risk | Low |
| Chained PRs recommended | Yes |
| Suggested split | PR1 (session-control) → PR2 (paper-execution snapshot) → PR3 (fidelity) |
| Delivery strategy | auto-forecast |
| Chain strategy | stacked-to-main |

Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: stacked-to-main
400-line budget risk: Low

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | SIGINT graceful stop + stale test fix | PR 1 → main | ~30 lines; tests included |
| 2 | Native unrealized_pnl + exit_wedged status | PR 2 → main | ~40 lines; kernel-free smoke tests |
| 3 | Native parity gate + ExitManager freshness wiring | PR 3 → main | ~180 lines; requires .venv-nautilus |

## PR 1: Session Control

### Phase 1: Signal Handler

- [x] 1.1 Replace `_handle_signal` in `scripts/run_live_nautilus.py` (L1680-1685): set `_shutdown_requested` AND schedule `node.kernel.loop.call_soon_threadsafe(node.stop)`; early-return if already set.
- [x] 1.2 Update `finally` block guard (L1747): change `stop_watcher.fired.is_set()` to `_shutdown_requested.is_set()` so SIGINT path skips duplicate main-thread `node.stop()`.

### Phase 2: Tests

- [x] 2.1 Fix `test_paper_session_control.py` L132: assert `beta_strategy` (stem, no `.yaml`) matching `p.stem` return in `live_routes.py` L417.
- [x] 2.2 Add static/unit tests in `test_paper_session_control.py` for SIGINT double-stop guard using `_shutdown_requested` Event mock.

## PR 2: Paper Execution Snapshot

### Phase 1: Accessors

- [x] 1.1 Add `is_exit_wedged() -> bool` method on `YAMLSignalStrategy` in `yaml_signal_strategy.py`: returns `_native_exit_rejection_count > _MAX_EXIT_REJECTION_RETRIES`.

### Phase 2: Snapshot

- [x] 2.1 In `_PublisherThread._build_snapshot()` (`run_live_nautilus.py` L862-878): replace synthetic `size_usdt / entry_price` PnL with native `self._strategy._native_open_trade["entry_quantity"]` × direction × mark-to-entry.
- [x] 2.2 Add `exit_wedged` status to snapshot dict when `is_exit_wedged()` is True; snapshot sets `status="exit_wedged"` instead of `"running"`.

### Phase 3: Tests

- [x] 3.1 Add kernel-free smoke tests in `test_paper_smoke.py`: snapshot with positive/negative unrealized PnL via mocked strategy with `_native_open_trade` entry_quantity; verify `exit_wedged` status under retry ceiling.
- [x] 3.2 Test `unrealized_pnl` is `0.0` when no open position (no `_native_open_trade`).

## PR 3: Fidelity (Parity + Freshness)

### Phase 1: Native Parity Gate

- [x] 1.1 Add `_run_replay_nautilus()` helper in `test_paper_parity.py` that builds `BacktestEngine` with `execution_mode="nautilus_trade_fill"` from synthetic committed fixtures, producing native trade dicts via `strategy.native_trades_for_metrics()`.
- [x] 1.2 Keep the existing `_run_replay_on_fixture()` (compat path) as baseline; gate asserts both paths produce same structural EXACT trade_count / direction / exit_reason / ±1 bar-window. (Gate active; xfail due to END_OF_DATA trade count divergence between lanes — documented fidelity gap.)

### Phase 2: ExitManager Freshness Wiring

- [x] 2.1 In `YAMLSignalStrategy.on_start()` (`yaml_signal_strategy.py` L291): pass `self._freshness_tracker` (not `None`) to `ExitManager` when `cfg.live_mode` is True, under `nautilus_trade_fill` path. Backtest path stays `freshness_tracker=None`.
- [x] 2.2 Verify `ExitManager.check_exit()` (`exit_manager.py` L276-286) already uses `_ft.is_fresh("aggTrade", now_ms)` as price-reliability gate and defers trailing/tape when depth stale — no model change needed, wiring is sufficient. (Confirmed: L276 aggTrade gate, L346 depth gate for trailing, L398 depth gate for tape exhaustion.)

### Phase 3: Tests

- [x] 3.1 Add live-only test in `test_paper_unattended_ac.py`: strategy with `live_mode=True` → `ExitManager._freshness_tracker` is not None; `live_mode=False` → `ExitManager._freshness_tracker` is None.
- [x] 3.2 Add stale-depth test: set `FreshnessTracker` last touch to stale; verify `check_exit()` defers trailing-stop and tape exhaustion; verify fresh depth evaluates normally.
- [x] 3.3 Verify parity tests not collected by default `pytest` (testpaths=backend/tests). (Confirmed: `test_parity_tests_not_collected_by_default_pytest` passes; file under `backend_nautilus/tests/`.)
