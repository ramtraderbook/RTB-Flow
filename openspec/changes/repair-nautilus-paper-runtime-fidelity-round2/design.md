# Design: Repair Nautilus Paper Runtime Fidelity Round 2

## Technical Approach

Implement three reviewable slices that only touch paper runtime/test code: PR1 session-control, PR2 snapshot observability, PR3 native fidelity gates. Preserve cache safety by avoiding indicator actors, strategy YAML semantics, historical data, and cache builders. Freshness behavior changes only for `cfg.live_mode`; backtest keeps `freshness_tracker=None` to avoid behavior drift.

## Architecture Decisions

| Decision | Choice | Alternatives considered | Rationale |
|---|---|---|---|
| Signal stop | Schedule `node.kernel.loop.call_soon_threadsafe(node.stop)` from SIGINT/SIGTERM after `Event` guard set | Rely on `KeyboardInterrupt`; direct cross-thread `node.stop()` | Matches `_StopFileWatcherThread`; wakes `node.run()` safely on the loop thread and prevents double-stop. |
| Snapshot PnL source | Read native open-trade quantity via `strategy._native_open_trade_quantity()` or `_native_open_trade["entry_quantity"]` | Add `size_usdt` to `OpenPosition` | Native ledger is already authoritative for `nautilus_trade_fill`; avoids incomplete bidirectional resume serialization. |
| Wedge visibility | Expose strategy method/property like `is_exit_wedged()`; snapshot sets `status="exit_wedged"` plus optional details | Auto-clear/retry forever | Wedge means exchange position may remain open; operator must intervene, not hidden auto-recovery. |
| Freshness wiring | Pass `self._freshness_tracker` to `ExitManager` only when `cfg.live_mode` is true | Wire tracker in all modes | Backtest replay is deterministic and should retain existing no-freshness behavior. |
| Native parity | Add a BacktestEngine-based helper for `execution_mode="nautilus_trade_fill"` in `test_paper_parity.py` | Keep manual `run_replay_loop` | Manual helper wires `TradeSimulator`; native lane needs Nautilus kernel order/fill dispatch. |

## Data Flow

```text
Nautilus OrderFilled ─→ YAMLSignalStrategy._native_open_trade.entry_quantity
                                      │
                                      ├─→ _native_open_trade_quantity()
                                      │
_PublisherThread._build_snapshot ─────┴─→ qty × (mark - entry) × direction
                                                └─→ position.unrealized_pnl

SIGINT/SIGTERM ─→ _shutdown_requested.set() ─→ loop.call_soon_threadsafe(node.stop)
                         │                         └─→ state save → recorder flush → dispose
                         └─ second stop becomes no-op
```

## File Changes

| File | Action | Description |
|---|---|---|
| `scripts/run_live_nautilus.py` | Modify | Signal handler schedules loop-safe `node.stop`; `_build_snapshot()` computes native unrealized PnL and reports `exit_wedged`. |
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modify | Live-only `ExitManager` freshness wiring; add read-only wedge/quantity accessors if needed. |
| `backend_nautilus/signals/exit_manager.py` | Modify | No model migration planned; comments/tests may verify freshness behavior. |
| `backend_nautilus/tests/test_paper_smoke.py` | Modify | Add snapshot tests for positive/negative unrealized PnL and wedge status. |
| `backend_nautilus/tests/test_paper_unattended_ac.py` | Modify | Add live-only freshness wiring and stale-depth exit tests. |
| `backend_nautilus/tests/test_paper_parity.py` | Modify | Replace/add native BacktestEngine harness using offline fixture, no network, no cache writes. |
| `backend/tests/test_paper_session_control.py` | Modify | Base-name expectation (`beta_strategy`, no `.yaml`) and SIGINT double-stop unit/static guard. |

## Interfaces / Contracts

Snapshot contract additions/changes:

```python
snapshot["status"]  # "running" | "offline" | "exit_wedged"
snapshot["position"]["unrealized_pnl"]  # float USDT from native quantity, 0.0/null if unavailable
```

Suggested strategy accessors:

```python
def native_open_trade_quantity(self) -> float: ...
def is_exit_wedged(self) -> bool: ...  # count > _MAX_EXIT_REJECTION_RETRIES
```

## Testing Strategy

| Slice | What to Test | Approach |
|---|---|---|
| PR1/session-control | SIGINT schedules one `node.stop`; stop-file + SIGINT do not double-stop; strategy listing base-name | Unit/static tests in `backend/tests/test_paper_session_control.py`; no process/build. |
| PR2/snapshot | PnL positive/negative/flat from native quantity; `exit_wedged` status after retry ceiling | Kernel-free `_PublisherThread._build_snapshot()` tests with `SimpleNamespace` strategy. |
| PR3/fidelity | Native parity uses `nautilus_trade_fill`; FreshnessTracker reaches ExitManager in live only; stale depth defers trailing/tape | `.venv-nautilus` parity test with synthetic committed fixtures/BacktestEngine; unit tests for live/backtest wiring and stale-depth behavior. |

## Migration / Rollout

No data migration required. Roll back by reverting PR1, PR2, then PR3 independently. Cache-safety boundary: do not touch/rebuild `data/indicator_cache/`, Nautilus Cribado cache, `data/btcusdt/`, actor code, or historical parquet.

## Explicit Deferrals

Multi-session API redesign, `live_recorder` O(N) rewrite, OI seed parity, real/testnet capital-real execution, and recorder/cache rebuilds remain out of scope.

## Open Questions

None.
