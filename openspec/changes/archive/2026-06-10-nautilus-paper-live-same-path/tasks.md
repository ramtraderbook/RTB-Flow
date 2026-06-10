# Tasks: Paper Trading Native Fills — SDD-3 / PR1 / WU 4.4

> Change: nautilus-paper-live-same-path · Scope: PR1 · Capability: paper-execution
> Spec: sdd/nautilus-paper-live-same-path/spec · Design: sdd/nautilus-paper-live-same-path/design
> Execution client: Option A′ (SandboxExecutionClient reuse) — SPIKE-GATED. Fallback: custom PaperExecutionClient.

---

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines (A′) | ~220 |
| Estimated changed lines (A fallback) | ~350 |
| 400-line budget risk | Low (A′) / conditional Medium (A fallback) |
| Chained PRs recommended | No (A′) / Yes if fallback — split PR1a+PR1b |
| Suggested split (A′) | Single PR |
| Suggested split (A fallback) | PR1a: exec client + unit tests · PR1b: wiring + publisher + smoke |
| Delivery strategy | ask-on-risk |
| Chain strategy | stacked-to-main (if fallback split is needed) |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: stacked-to-main
400-line budget risk: Low

> **CONDITIONAL**: if the A′ spike fails and fallback to custom client is required,
> budget flips to ~350 lines. At that point stop, report to user, and re-evaluate
> whether to split into PR1a (exec client + unit tests) / PR1b (wiring + publisher + smoke).

### Suggested Work Units (A′ path — single PR)

| Unit | Goal | PR | Notes |
|------|------|----|-------|
| 1 | Spike + infra + publisher migration + tests + invariant checks | PR1 | All under 400 lines; spike is a hard internal gate before wiring |

---

## Phase 0: A′ Validation Spike (HARD GATE — nothing proceeds until PASS)

- [x] 0.1 Create `backend_nautilus/tests/spike_sandbox_exec.py`: wire `SandboxLiveExecClientFactory` on venue `BINANCE` with backtest-mirrored `SandboxExecutionClientConfig` (MARGIN, USDT, NETTING, `trade_execution=True`, `bar_execution=False`); seed cache with `make_instrument(taker_fee=fees)`; inject mocked `TradeTick`; call `submit_order`; assert `OrderFilled` + `PositionOpened` emitted on msgbus. Run under `.venv-nautilus`. **PASS → continue. FAIL → stop and report for fallback decision (custom client). Do NOT silently switch.**

---

## Phase 1: Infrastructure & Wiring (sequential after spike PASS)

- [x] 1.1 Verify `backend_nautilus/live/config.py:50-51` exposes `slippage_pct` and `taker_fee` with unit doc comments; if absent, add `paper_slippage_bps: float = 1.0` (bps, one-way adverse) and `paper_fee_rate: float = 0.0005` (taker rate on notional). Satisfies req: Slippage and Fees configurable.
- [x] 1.2 In `scripts/run_live_nautilus.py`, build `SandboxExecutionClientConfig` (venue=BINANCE, account_type=MARGIN, base_currency=USDT, `starting_balances=[f"{initial_capital} USDT"]`, default_leverage, oms_type=NETTING, `trade_execution=True`, `bar_execution=False`); pass to `TradingNodeConfig(exec_clients={"BINANCE": exec_cfg})`; call `node.add_exec_client_factory("BINANCE", SandboxLiveExecClientFactory)`. Remove `# No exec_clients` comment at `:813-814`. Satisfies req: Paper Fills From Client, Not TradeSimulator (ADR-003).
- [x] 1.3 Pre-seed instrument cache with `make_instrument(taker_fee=fees, maker_fee=fees)` before node start — same object as backtest; do NOT load live provider's real-fee instrument for the same ID. Addresses instrument-cache collision risk (design risks table).
- [x] 1.4 In `scripts/run_live_nautilus.py:1058`, set `execution_mode="nautilus_trade_fill"` in `YAMLSignalStrategyConfig`; strategy `on_start` already routes to native branch at `:258-276`. Satisfies fidelity hard constraint (no `if paper_mode:` branch needed).

---

## Phase 2: _PublisherThread Migration (_sim → native ledger, ADR-004)

Guard all 11 sites with `getattr(strategy, "_sim", None) is None` to keep compat rollback zero-touch.

- [x] 2.1 [RED] Add failing assertion in `backend_nautilus/tests/test_paper_smoke.py` that calls `_build_snapshot()` after a closed trade and asserts `capital`, `trade_history`, and `rolling_metrics` are populated from native ledger (`_sim` is None, no `AttributeError`). Runner: `.venv-nautilus python -m pytest backend_nautilus/tests/test_paper_smoke.py`.
- [x] 2.2 [GREEN] In `run_live_nautilus.py _build_snapshot()`, apply migration sites 1–5 and 8–10: `capital` ← `_native_current_equity` (site 1); `trade_history` ← `native_trades_for_metrics()` (site 2); `signals_today` ← `len(native_trade_history)` (site 8); shutdown sites 9–10 (`:894-913`) similarly. `_current_position` (sites 4/11) is unchanged (shared `OpenPosition`). Satisfies req: `_PublisherThread` reads native ledger.
- [x] 2.3 [GREEN] Add `_native_trade_to_snapshot(t: dict) -> dict` adapter in `run_live_nautilus.py` mapping keys `pnl_net←realized_pnl`, `entry_time/exit_time` (ns→ms), `entry_price/exit_price`, `direction`, `entry_quantity`, `exit_reason`. Update trade serialization loop (sites 6–7, `:394-425` and `:268`); change `getattr(t, "pnl_net")` → `t.get("pnl_net")` in `_rolling_metrics` (site 7). Main regression risk per design.
- [x] 2.4 [GREEN] Confirm smoke test from 2.1 now passes end-to-end: fills from exec client, `_sim is None`, snapshot JSON has non-empty `trade_history` + rolled `capital` + populated `rolling_metrics`. This is the ADR-004 regression net.

---

## Phase 3: Unit Tests (strict TDD, .venv-nautilus)

Runner for all: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_paper_exec_client.py -v`. Default `pytest` collects 0 of these — expected.

- [x] 3.1 [RED] Create `backend_nautilus/tests/test_paper_exec_client.py` with 5 failing tests: (1) account state on connect: USDT balance == initial_capital; (2) submit→fill: BUY `last_px = last_tick * (1 + slippage)`, `commission = px*qty*fee`, `liquidity_side=TAKER`; (3) slippage sign: BUY fills above, SELL fills below; (4) entry+exit lifecycle: BUY→`PositionOpened`, reduce-only SELL→`PositionClosed` with `realized_pnl` net of fees; (5) no-flatten on disconnect: open position survives `_disconnect()`. Satisfies reqs: fills, account state, slippage/fees, no auto-flatten.
- [x] 3.2 [GREEN] Wire `SandboxExecutionClient` (A′) in test harness (reuse backtest kernel/msgbus/clock); run tests; all 5 must pass under `.venv-nautilus`. Spec acceptance scenarios: entry fill price, exit `PositionClosed`, partial exit, initial balance, equity roll.

---

## Phase 4: Invariant & Wall-Clock Checks

- [x] 4.1 `rg "close_all_positions|force_close"` on `scripts/run_live_nautilus.py` and `backend_nautilus/strategies/yaml_signal_strategy.py`; confirm zero results reachable from freshness/disconnect path (only `on_stop` end-of-data and real SL/TP may close). Add inline comment near `_disconnect` noting the invariant. Satisfies spec: stale-while-open = HOLD, no auto-flatten (ADR-005).
- [x] 4.2 `rg "time\.time\(\)|time\.monotonic\(\)|datetime\.now\(\)"` on `backend_nautilus/indicators/` and `backend_nautilus/signals/`; must return 0 results in paths that influence indicator values, throttle resets, or signal output. Result documented as a passing assertion or inline comment. Satisfies spec: no wall-clock in decision path (hard constraint 2).
