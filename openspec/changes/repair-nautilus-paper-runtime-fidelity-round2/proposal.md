# Proposal: Repair Nautilus Paper Runtime Fidelity (Round 2)

## Intent
Round 2 closes 6 verified paper-lane fidelity gaps (native `nautilus_trade_fill`) left after Round 1: SIGINT hang, parity gate on the wrong execution lane, dead stale-price guard, always-zero `unrealized_pnl`, invisible exit-wedge state, and a stale test. Paper is the last gate before real capital — these erode operator trust and the backtest↔paper fidelity invariant.

## Scope
**In (Findings 1–6):** SIGINT graceful stop; native-lane parity gate; ExitManager freshness active in live; `exit_wedged` snapshot status; base-name test fix; real `unrealized_pnl`.
**Out / Deferred:** Finding 7 (multi-session API — documented limitation); 8 (intentional heartbeat split); 9 (recorder O(N) read-merge-write — PR4 after long-session perf proven); 10 (OI seed — by design); real/testnet capital-real execution.

## Capabilities
**New:** None.
**Modified:**
- `paper-execution` — `unrealized_pnl` correctness; `exit_wedged` snapshot status; ExitManager stale-depth guard active in live (FreshnessTracker wired, not None).
- `paper-replay-parity` — parity gate MUST run through `nautilus_trade_fill` (not `compat_fixed_slippage`).
- `paper-session-control` — runner SIGINT MUST schedule graceful `node.stop()`; strategy-listing test aligns to base-name.

## Approach — 3 chained PRs (each <400-line review budget)
- **PR1 (~30, session-control):** SIGINT `node.stop()` via `loop.call_soon_threadsafe` guarded by `_shutdown_requested`; fix base-name test.
- **PR2 (~35, paper-execution):** `unrealized_pnl` from native entry quantity (or bidirectional `size_usdt` on `OpenPosition`); `exit_wedged` in snapshot when retry ceiling exceeded.
- **PR3 (~150, parity + execution):** native-lane parity test (Nautilus kernel context); wire `self._freshness_tracker` into ExitManager for the live path.

## Affected Areas
| Area | Change |
|------|--------|
| `scripts/run_live_nautilus.py` | SIGINT handler; snapshot pnl + wedge |
| `backend_nautilus/signals/yaml_signal_strategy.py` | freshness wiring; wedge exposure |
| `backend_nautilus/signals/exit_manager.py` | `size_usdt` option; freshness param |
| `backend_nautilus/tests/test_paper_parity.py` | native-lane parity gate |
| `backend/tests/test_paper_session_control.py` | base-name assertion |

## Safety Invariants
No touch: indicator actors, strategy YAML semantics, `data/indicator_cache/`, `data/btcusdt/`, Nautilus Cribado cache, backtest data. No cache rebuild required (live runtime path + tests only). Parity/determinism suites bit-identical before/after. AI Analysis Engine isolation preserved; no Signal Engine coupling. No real/testnet capital-real work.

## Risks
| Risk | Mitigation |
|------|------------|
| SIGINT double-stop vs Nautilus handler | Guard on `_shutdown_requested` |
| Freshness guard delays exits on WS reconnect | Intended behavior; add live stale-depth test |
| `size_usdt` resume path not bidirectional | Update serialize + `reconcile_resume` |
| Native parity test needs kernel context | Dedicated Nautilus harness |
| Round-1 `paper-session-control` delta unarchived | sdd-spec reads round-1 delta; archive round-1 first |

## Rollback Plan
Revert the three patch commits. Paper returns to prior behavior (zero `unrealized_pnl`, dead freshness guard, compat parity gate, SIGINT hang risk). No data migration.

## Dependencies
- Round-1 `repair-nautilus-paper-unattended-findings` (unarchived `paper-session-control` delta) — resolve stacking before archive.
- `.venv-nautilus` (Python 3.14) for the native parity test.

## Success Criteria
- [ ] Ctrl+C on standalone runner triggers graceful `node.stop()` within bounded time.
- [ ] Open position with price movement → non-zero `unrealized_pnl` in snapshot.
- [ ] Native exit retry ceiling exhausted → `exit_wedged` status in snapshot.
- [ ] Stale WS depth → ExitManager stale-depth guard activates in live.
- [ ] Parity gate runs through `nautilus_trade_fill` and passes.
- [ ] `test_paper_session_control.py` asserts base-name (no `.yaml`).
- [ ] Fidelity/determinism/parity suites bit-identical before and after.
- [ ] No cache rebuild; no historical data mutated.

## Next Phase
Spec (sdd-spec): write delta specs for `paper-execution`, `paper-replay-parity`, `paper-session-control` per the slices above.
