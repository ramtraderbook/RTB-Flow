# Exploration: repair-nautilus-paper-runtime-fidelity-round2

## Current State

Round 1 repair (repair-nautilus-paper-unattended-findings) completed and verified — JD APPROVED. It covered runtime state safety, session containment, atomic writes, entry rollback, partial retry, graceful supervisor stop, and HALTED discovery. This round 2 addresses 10 remaining runtime fidelity gaps discovered during Judgment Day review and ongoing paper operation analysis.

The paper runtime uses native nautilus_trade_fill (SandboxExecutionClient + SimulatedExchange) — the same execution lane as backtest validation. This is enforced by a hard guard in run_live_nautilus.py that rejects compat_fixed_slippage for paper.

## Affected Areas

| # | Finding | Severity | Files Affected |
|---|---------|----------|----------------|
| 1 | SIGINT handler doesn't unblock node.run() | HIGH | `scripts/run_live_nautilus.py` L1678-1685 |
| 2 | Parity gate uses compat, not native | HIGH | `backend_nautilus/tests/test_paper_parity.py` L100-108 |
| 3 | ExitManager stale-price protection dead in live | HIGH | `backend_nautilus/signals/yaml_signal_strategy.py` L280-292, `backend_nautilus/signals/exit_manager.py` L346 |
| 4 | Native exit wedge after retry ceiling — no halt/session status | MEDIUM | `backend_nautilus/signals/yaml_signal_strategy.py` L1206-1215 |
| 5 | Stale test expectation (.yaml vs p.stem) | LOW | `backend/tests/test_paper_session_control.py` L132 |
| 6 | Snapshot `unrealized_pnl` always 0.0 when position open | WARNING | `scripts/run_live_nautilus.py` L864-878, `backend_nautilus/signals/exit_manager.py` L82-216 |
| 7 | Multi-session API gaps | MEDIUM | `backend_nautilus/api/live_routes.py` L91-94 |
| 8 | Heartbeat threshold mismatch | INFO | `live_routes._HEARTBEAT_STALE_S=6s` vs `supervisor.HEARTBEAT_STALE_S=45s` — intentional |
| 9 | live_recorder O(N) read-merge-write | MEDIUM | `backend_nautilus/live/live_recorder.py` L268-318 |
| 10 | OI seed live vs backtest parity | LOW | `backend_nautilus/backtest/engine_runner.py` L878-881 — by design |

## Detailed Analysis

### Finding 1: SIGINT handler — node.run() unblock

**Problem**: `_handle_signal()` (L1680) sets `_shutdown_requested` event but does not call `node.stop()`. The default Python SIGINT handler (KeyboardInterrupt) is replaced by this signal handler. If Nautilus's `node.run()` doesn't propagate the signal as KeyboardInterrupt, the process hangs indefinitely.

**Current mitigation**: `_StopFileWatcherThread` correctly schedules `node.stop()` on the event loop thread via `call_soon_threadsafe`. But this only fires if a stop-file exists. Direct Ctrl+C without a stop-file relies on KeyboardInterrupt propagation.

**Fix approach**: After setting `_shutdown_requested`, schedule `node.stop()` on the event loop thread (same pattern as the stop-file watcher). This makes Ctrl+C robust regardless of Nautilus's internal signal handling.

**Complexity**: Low (~10 lines)

### Finding 2: Parity gate uses compat path

**Problem**: `test_paper_parity.py::_run_replay_on_fixture()` calls `build_strategy()` without `execution_mode` parameter, defaulting to `compat_fixed_slippage`. Paper uses `nautilus_trade_fill`. The parity gate validates the WRONG execution lane.

**Fix approach**: Create a second parity test (or modify the existing one) that runs the fixture through the native execution path. This requires `build_strategy()` with `execution_mode="nautilus_trade_fill"` and a running Nautilus kernel context.

**Complexity**: Medium — requires kernel context for native order submission. May need a new fixture or a modified harness.

### Finding 3: ExitManager stale-price protection dead in live

**Problem**: `ExitManager` is constructed with `freshness_tracker=None` in ALL paths (L282, L291). The trailing-stop check at exit_manager.py L346 does `_depth_fresh = _ft is None or _ft.is_fresh("depth", now_ms)`. Since `_ft is None` is always True, `_depth_fresh` is always True — stale-depth protection is bypassed.

**Contradiction**: The comment at yaml_signal_strategy.py L280 says "ExitManager does not use freshness for stale-check" but exit_manager.py L346 explicitly checks freshness for trailing and tape exhaustion.

**Fix approach**: Wire `self._freshness_tracker` from the strategy into ExitManager for the live path. The strategy already creates a FreshnessTracker for TriggerEvaluator (L227); pass the same instance to ExitManager.

**Complexity**: Low (~5 lines) but needs a test to verify stale-depth guard activates in live mode.

### Finding 4: Native exit wedge — operational gap

**Problem**: After `_MAX_EXIT_REJECTION_RETRIES` (3) exhausted, `_pending_native_exit` stays set forever. `_evaluate()` returns early (L595), blocking all future entries. CRITICAL logged but no automatic recovery and no session-level halt status.

**Current behavior**: By-design — operator must intervene. The position is still open on the exchange.

**Assessment**: The retry-exhaustion CRITICAL log (L1207) already includes session context via the strategy name. However, the supervisor's halt mechanism (`_halt()` in `trading_supervisor.py` L447) only triggers on repeated *crashes*, not on exit-wedge states. The snapshot continues to report `"status": "running"` even when the strategy is logically wedged.

**Fix approach**: Add a `"status": "exit_wedged"` or similar field to the snapshot when `_native_exit_rejection_count > _MAX_EXIT_REJECTION_RETRIES`. This requires:
1. Exposing `_native_exit_rejection_count` to the publisher thread (or adding a method on the strategy).
2. Adding the wedge status to `_build_snapshot()`.
3. Frontend/supervisor can then detect and alert on this state.

**Complexity**: Low (~15 lines across strategy + publisher + snapshot schema)

### Finding 5: Stale test expectation

**Problem**: `test_paper_session_control.py` L132 asserts `"beta_strategy.yaml"` but the production endpoint (`live_routes.py`) returns `p.stem` (no extension). Test is stale since the endpoint was changed.

**Fix approach**: Update assertion to `"beta_strategy"` (no .yaml suffix).

**Complexity**: Trivial (1 line)

### Finding 6: Snapshot `unrealized_pnl` always 0.0 when position open (CORRECTED)

**Problem**: `_build_snapshot()` at L864-878 computes `unrealized_pnl` using `size_usdt` from the serialized position:

```python
size_usdt = _finite_float_or_default(position_data.get("size_usdt"), 0.0)
qty = size_usdt / entry_price
unrealized_pnl = round(qty * (price_now - entry_price) * direction, 4)
```

However, `OpenPosition` (exit_manager.py L82-216) does NOT define `size_usdt` as a field. `_serialize_open_position()` (run_live_nautilus.py L370-372) only includes `size_usdt` if `getattr(pos, "size_usdt", None)` returns a truthy value. Since `OpenPosition` has no such attribute, `size_usdt` is never included in the serialized payload during normal live operation.

**Evidence chain**:
1. `OpenPosition` dataclass (exit_manager.py L82-131): no `size_usdt` field.
2. `OpenPosition.from_signal()` (exit_manager.py L176-216): does not set `size_usdt`.
3. `reconcile_resume()` (yaml_signal_strategy.py L386-418): creates `OpenPosition(...)` without `size_usdt`.
4. `_serialize_open_position()` (run_live_nautilus.py L370-372): `size_usdt = getattr(pos, "size_usdt", None)` → None for normal positions.
5. Therefore `position_data.get("size_usdt")` → None → `_finite_float_or_default(None, 0.0)` → 0.0.
6. `qty = 0.0 / entry_price` → 0.0.
7. `unrealized_pnl = 0.0`.

**Impact**: The live snapshot always reports `unrealized_pnl = 0.0` for any open position. The frontend shows stale zero PnL while a position is open. Realized PnL (from `on_position_closed`) is correct.

**Fix approach**: Compute `unrealized_pnl` directly from the native open trade's entry quantity (from `strategy._native_open_trade["entry_quantity"]`) or from `position_size_pct * capital / entry_price`. The native ledger has `entry_quantity` which is the correct basis for unrealized PnL.

**Alternative**: Add `size_usdt` to `OpenPosition` as an optional field, populated in `from_signal()` and `reconcile_resume()`. This would make the snapshot computation work as-is.

**Complexity**: Low (~10-15 lines) — either approach is surgical.

### Finding 7: Multi-session API gaps

**Problem**: `live_routes.py` uses module-level `_paper_process` singleton (L91-94). Multiple concurrent sessions cannot be managed via the API. The CLI supports `--session-id` but the API doesn't expose multi-session start/stop/status.

**Assessment**: Design limitation, not a runtime fidelity bug. Document as known limitation. Future work: per-session process registry in the API.

### Finding 8: Heartbeat threshold mismatch

**Assessment**: `live_routes._HEARTBEAT_STALE_S=6s` checks publisher thread liveness (writes every 0.5s). `supervisor.HEARTBEAT_STALE_S=45s` checks process liveness (includes startup grace). Intentionally different thresholds for different failure modes. Not a bug.

### Finding 9: live_recorder O(N) read-merge-write

**Problem**: `_write_parquet()` (L268-318) does full read → concat → sort → write on every flush. For long-running paper sessions, parquet files grow and each flush becomes O(N). Non-atomic write with recovery file fallback (L296-314) prevents data loss but doesn't prevent performance degradation.

**Fix approach**: Use pyarrow `ParquetWriter` for append-only writes, or partition by hour instead of day. The recovery-file pattern is sound but the core write path needs architectural improvement.

**Complexity**: Medium — needs careful schema alignment with DataLoader expectations.

### Finding 10: OI seed live vs backtest

**Assessment**: `live_mode=True` → `date_from_ms=0` (seeds all available OI history). `live_mode=False` → `replay_start_ms` (seeds from replay start). This is intentional design: live gets maximum warmup, backtest gets deterministic seed. OI-dependent strategies may show different warmup behavior between live and backtest, but this is a known fidelity trade-off for cold-start.

## Approaches

### Approach A: Surgical PR — runtime safety + stale test (PR1)

Fix findings #1, #5 in a single PR under 400 lines.

- **Finding #1**: Add `node.stop()` scheduling in `_handle_signal()` after setting `_shutdown_requested`, using the same `loop.call_soon_threadsafe` pattern as the stop-file watcher.
- **Finding #5**: Update test assertion from `"beta_strategy.yaml"` to `"beta_strategy"`.

| Pros | Cons | Complexity |
|------|------|------------|
| Minimal change surface | Doesn't address fidelity gaps (#2, #3, #6, #9) | Low |
| Self-contained runtime fix | | ~30 lines + test |
| No fidelity risk | | |

### Approach B: Fidelity PR — parity gate + ExitManager freshness (PR2)

Fix findings #2, #3 in a second PR.

- **Finding #2**: Add a native-path parity test that exercises `nautilus_trade_fill` through the fixture. Requires kernel context — may need `BacktestEngine` harness.
- **Finding #3**: Wire `self._freshness_tracker` into ExitManager for the live path.

| Pros | Cons | Complexity |
|------|------|------------|
| Validates the actual paper execution lane | Native parity test needs kernel context | Medium |
| Enables stale-price protection in live | ExitManager freshness wiring changes exit behavior | ~100-150 lines |

### Approach C: Snapshot + wedge status PR (PR3)

Fix findings #4, #6.

- **Finding #4**: Add `"exit_wedged"` status to snapshot when retry ceiling exhausted.
- **Finding #6**: Fix `unrealized_pnl` computation using native trade quantity or by adding `size_usdt` to `OpenPosition`.

| Pros | Cons | Complexity |
|------|------|------------|
| Fixes misleading zero PnL in live snapshot | Changes snapshot schema (frontend consumer) | Low |
| Makes wedge state visible to operator | | ~25-40 lines |
| Both fixes are surgical | | |

### Approach D: Recorder improvement (PR4, deferred)

Address finding #9 with append-only parquet writes.

| Pros | Cons | Complexity |
|------|------|------------|
| Scales for long sessions | Changes data format expectations | Medium |
| Reduces flush latency | Needs DataLoader compatibility verification | ~80-120 lines |

## Recommendation

**Execute Approach A first** (PR1: SIGINT fix + stale test, ~30 lines). Smallest, safest slice that fixes a real operational bug.

**Then Approach C** (PR2: snapshot fixes, ~30-40 lines). Fixes the misleading zero `unrealized_pnl` that the gatekeeper flagged, plus makes the exit wedge visible. This is the corrected priority — the original exploration incorrectly dismissed `unrealized_pnl` as "appears correct".

**Then Approach B** (PR3: parity gate + freshness, ~150 lines). Highest-fidelity-impact change but needs more careful design.

**Defer Approach D** (PR4: recorder) until a long-running session demonstrates actual performance issues.

## Risks

- **Finding #1 fix risk**: If Nautilus has its own SIGINT handler that conflicts with our `call_soon_threadsafe(node.stop)`, there could be a double-stop. Mitigate by checking `_shutdown_requested` before scheduling.
- **Finding #3 fix risk**: Wiring FreshnessTracker into ExitManager for live changes exit behavior for trailing/tape_exhaustion. If WS data is stale (common during reconnects), exits may be delayed. This is the INTENDED behavior but needs testing.
- **Finding #6 fix risk**: If `size_usdt` is added to `OpenPosition`, the reconciliation resume path must also set it from persisted state. If the persisted state doesn't carry `size_usdt` (currently it doesn't — `_serialize_open_position` omits it), resumed positions will still have `size_usdt=None`. The fix must be bidirectional: serialize AND deserialize.
- **Finding #2 complexity**: Native parity test requires a Nautilus kernel context, which is heavier than the current replay loop. May need a dedicated test harness.

## Cache-Safety Boundaries

All proposed changes are in the **live runtime path** (`run_live_nautilus.py`, `yaml_signal_strategy.py`, `exit_manager.py`) and **tests**. None touch:
- `backend_nautilus/indicators/` (actors)
- `backend_nautilus/backtest/simulator.py` (TradeSimulator)
- `backend_nautilus/registry/` (adapter/bridge)
- `backend/signals/strategies/` (YAML strategies)
- `data/indicator_cache/` or `data/btcusdt/`

Therefore: **no cache rebuild required**. The indicator stream cache and Nautilus Cribado cache are unaffected.

## Ready for Proposal

**Yes** — the exploration is complete. The orchestrator should:
1. Tell the user: "Exploration complete. 10 findings mapped. Key correction: `unrealized_pnl` is a real WARNING — `OpenPosition` lacks `size_usdt`, so live snapshot always reports zero unrealized PnL. Recommendation: PR1 (SIGINT fix + stale test, ~30 lines) → PR2 (snapshot fixes: unrealized_pnl + exit_wedged status, ~30-40 lines) → PR3 (parity gate + freshness, ~150 lines). Ready for proposal."
2. Ask if the user wants to proceed with proposal, or if they want to adjust scope.
