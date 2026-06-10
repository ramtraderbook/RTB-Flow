# Design: Paper Trading Native Fills (PaperExecutionClient) — SDD-3 / PR1 / WU 4.4

> Phase: design · Project: rtb-flow-v1.0 · Store: hybrid
> Engram: `sdd/nautilus-paper-live-same-path/design`
> Reads: proposal #1451, exploration #1450 · Builds on: SDD-1 (native fill path landed)
> Venv studied: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus` (nautilus_trader, Python 3.14)

## Executive Summary

Close the paper-trading fidelity seam by registering a live execution client in the
`TradingNode` so the strategy's already-built `nautilus_trade_fill` path
(`submit_order` → `OrderFilled` → `PositionOpened`/`PositionClosed`) fires live exactly
as it does in backtest, and migrate `_PublisherThread` off `TradeSimulator` (`_sim`) onto
the native ledger.

**CRITICAL DISCOVERY (corrects exploration #1450):** the installed `nautilus_trader` DOES
ship a usable sandbox execution client — `nautilus_trader/adapters/sandbox/execution.py::SandboxExecutionClient`
plus `SandboxExecutionClientConfig`, `SandboxLiveExecClientFactory`. It is a
`LiveExecutionClient` that **wraps the real `SimulatedExchange` + `BacktestExecClient`** —
i.e. the EXACT matching/fill/fee/margin engine backtest uses — driven live from the msgbus
data feed. The exploration's "no Nautilus sandbox exec client" finding is factually wrong.
This materially changes the recommended approach: reuse the sandbox client (fidelity by
construction) instead of hand-rolling fills. See ADR-001.

## Decision summary

| ADR | Decision | Status |
|-----|----------|--------|
| 001 | Execution client: **reuse `SandboxExecutionClient`** (primary), custom `PaperExecutionClient` as fallback, gated by a thin validation spike | RECOMMENDED — needs user confirm (overrides proposal's "Option A confirmed") |
| 002 | Account state: balance = initial_capital USDT on connect; sizing basis stays `_native_current_equity` (strategy-side) | Decided |
| 003 | TradingNode wiring via `LiveExecClientFactory` on venue `BINANCE`; `execution_mode="nautilus_trade_fill"` | Decided |
| 004 | `_PublisherThread` field-by-field migration `_sim` → native ledger | Decided (table below) |
| 005 | Stale-while-open = HOLD, no auto-flatten — enforced in strategy/exit gate, NOT in exec client or indicators | Decided |
| 006 | Deterministic mocked-`TradeTick` smoke test + exec-client unit tests | Decided |

---

## ADR-001 — Execution client architecture

### Context / evidence

Backtest venue config (`scripts/run_backtest_nautilus.py:1330-1338`):
```
engine.add_venue(venue=Venue("BINANCE"), oms_type=OmsType.NETTING,
    account_type=AccountType.MARGIN, base_currency=USDT,
    starting_balances=[Money(args.capital, USDT)], default_leverage=Decimal(str(args.leverage)))
engine.add_instrument(make_instrument(taker_fee=args.fees_pct/100, maker_fee=args.fees_pct/100))
```
Fills come from the `SimulatedExchange` matching engine; fees are embedded in the instrument
(`MakerTakerFeeModel`); precise mode matches against `TradeTick`s.

Live instrument/venue (`scripts/run_live_nautilus.py:740`): `InstrumentId.from_str("BTCUSDT-PERP.BINANCE")`,
`data_clients={"BINANCE": BinanceDataClientConfig}`, currently **no** `exec_clients`
(`:813-814`).

Two viable implementations — both are `LiveExecutionClient` subclasses:

**Option A′ — reuse `SandboxExecutionClient` (RECOMMENDED).**
`adapters/sandbox/execution.py:58-231`. On `connect()` it subscribes to `data.*.{venue}.*`
on the msgbus and routes every tick into a live `SimulatedExchange`
(`process_trade_tick` + `process(ts_init)`), `initialize_account()` from
`starting_balances`. `submit_order/cancel_order/...` delegate to the embedded
`BacktestExecClient` (`:195-208`). The exchange emits the identical
`OrderFilled → PositionOpened/Closed` chain the strategy already consumes — because it IS
the backtest engine. Fee/fill/margin math is shared code, not re-implemented.
- Pros: fidelity **by construction**; partial fills, reduce-only, position-IDs, NETTING
  margin, account accounting all handled by the same Rust core as backtest; ~0 fill logic
  to write; smallest fidelity-risk surface — the dimension this project treats as inviolable.
- Cons: integration nuances to nail (below): single instrument object per `BTCUSDT-PERP.BINANCE`
  (the sandbox needs OUR `make_instrument` with matching fees in the cache, not the live
  provider's real-fee instrument); internal `TestClock` advanced by `data.ts_init`; the
  sandbox `SimulatedExchange` config must MIRROR the backtest venue (oms NETTING, account
  MARGIN, USDT, starting balance, leverage, `trade_execution=True`, `bar_execution=False`).

**Option A — custom `PaperExecutionClient(LiveExecutionClient)` (CONFIRMED FALLBACK).**
The proposal's confirmed plan. Self-generate events on each order. Fully specified below so
tasks can execute it without re-design. Higher fidelity risk: re-implements fill/fee logic
the SimulatedExchange already does correctly.

### Decision

Adopt **Option A′ (sandbox reuse) as primary**, gated by a **validation spike** (first task
of PR1, ~½ day): wire `SandboxLiveExecClientFactory` on venue `BINANCE` with a backtest-mirrored
`SandboxExecutionClientConfig`, seed the cache with `make_instrument(...)`, and assert a mocked
`TradeTick` drives `submit_order → OrderFilled → PositionOpened`. If the spike passes, ship A′
(less code, less risk). If the venue/clock/instrument-cache integration fights back within the
spike timebox, fall back to the **fully-specified custom `PaperExecutionClient`** (Option A) —
no re-design needed.

Rationale: the project rule is "FIDELITY backtest ↔ live is INVIOLABLE." Option A′ reuses the
exact matching engine, so paper fills cannot subtly diverge from backtest. The proposal chose
Option A only because exploration #1450 wrongly concluded no sandbox client exists; that premise
is corrected here, so the decision must be revisited. This is surfaced to the user as the #1
decision item.

### Custom `PaperExecutionClient` spec (fallback path — exact Nautilus API)

File: `backend_nautilus/live/paper_exec_client.py`. Extends
`nautilus_trader.live.execution_client.LiveExecutionClient`.

Async lifecycle (override the abstract coroutines from `execution_client.py:598-636`):
- `async _connect(self)`:
  1. `self._set_account_id(AccountId("BINANCE-001"))`.
  2. Subscribe to data: `self._msgbus.subscribe(f"data.{venue}.*", handler=self._on_data)`
     and cache `self._last_px = tick.price` for each `TradeTick` (mirrors sandbox `on_data`,
     `execution.py:210-230`).
  3. Emit initial account state (ADR-002).
  4. Base `connect()` (`:239-249`) calls `_set_connected(True)` via the task callback.
- `async _disconnect(self)`: unsubscribe, clear state. **MUST NOT close positions** (ADR-005).
- `async _submit_order(self, command: SubmitOrder)`: the fill engine. Using base
  `ExecutionClient` event factories (signatures verified in `execution/client.pyx`):
  - `generate_order_submitted(strategy_id, instrument_id, client_order_id, ts_event)`
    (`:411`).
  - compute `last_px = self._last_px * (1 ± slippage_pct/100)` (+ for BUY, − for SELL);
    `commission = Money(last_px * qty * taker_fee, USDT)`;
    `venue_order_id = VenueOrderId(f"PAPER-{counter}")`; `trade_id = TradeId(UUID4)`.
  - `generate_order_filled(strategy_id, instrument_id, client_order_id, venue_order_id,`
    `venue_position_id=None, trade_id, order_side, order_type, last_qty=order.quantity,`
    `last_px, quote_currency=USDT, commission, liquidity_side=LiquiditySide.TAKER,`
    `ts_event=self._clock.timestamp_ns())` (`:820`). `venue_position_id=None` lets the
    NETTING OMS resolve position IDs (matches backtest). The reduce-only exit order nets the
    open position → engine emits `PositionClosed` → strategy `on_position_closed`.
- `ts_event` = `self._clock.timestamp_ns()` (LiveClock wall-clock). This is **live-correct**:
  it timestamps the fill, not any indicator/decision value. It never enters the indicator
  pipeline (those read embedded `TradeTick` timestamps via actors), so it is NOT a fidelity
  leak.
- Implement `generate_*_report` coroutines as `return None`/`[]` (no reconciliation in paper),
  mirroring sandbox (`execution.py:171-193`).

---

## ADR-002 — Account-state registration

On connect, emit ONE `AccountState` so the portfolio/OMS accept orders:
- `balance = AccountBalance(total=Money(initial_capital, USDT), locked=Money(0, USDT),`
  `free=Money(initial_capital, USDT))`.
- `generate_account_state(balances=[balance], margins=[], reported=True,`
  `ts_event=self._clock.timestamp_ns())` (`execution/client.pyx:329`).
- Account type MARGIN, base_currency USDT — mirrors backtest venue.

**Sizing basis is independent of the Nautilus account balance.**
`_native_entry_quantity` (`yaml_signal_strategy.py:655-688`) sizes from
`self._native_current_equity`, which seeds from `initial_capital`
(`:181`) and rolls by `realized_pnl` on each `on_position_closed`
(`:843-848`). So:
- Option A′: SimulatedExchange keeps a real account AND strategy equity rolls — both consistent.
- Option A: the custom client emits only the initial account state (no per-fill account
  debits); sizing is still correct because it uses strategy-side `_native_current_equity`,
  not the Nautilus balance. Document this explicitly so a future reader doesn't "fix" a
  non-bug. Equity-roll reuses SDD-1's `_record_native_equity_snapshot` — no new code.

---

## ADR-003 — TradingNode wiring

`scripts/run_live_nautilus.py`:
- Build the exec config. Option A′:
  ```
  exec_cfg = SandboxExecutionClientConfig(
      venue="BINANCE", account_type="MARGIN", base_currency="USDT",
      starting_balances=[f"{initial_capital} USDT"],
      default_leverage=Decimal(str(args.leverage)),
      oms_type="NETTING", trade_execution=True, bar_execution=False)
  node_config = TradingNodeConfig(..., exec_clients={"BINANCE": exec_cfg})
  node.add_exec_client_factory("BINANCE", SandboxLiveExecClientFactory)
  ```
  Pre-seed the cache with `make_instrument(taker_fee=fees, maker_fee=fees)` (same object the
  backtest uses) so sandbox fees == backtest fees; do NOT also load the live provider's
  real-fee instrument for the same id.
  Option A (fallback): a `PaperLiveExecClientFactory(LiveExecClientFactory)` whose `create()`
  (signature `loop, name, config, msgbus, cache, clock`, per `live/factories.py:69-100`)
  returns `PaperExecutionClient(...)`; register with `node.add_exec_client_factory("BINANCE", ...)`.
- Swap `execution_mode`: pass `execution_mode="nautilus_trade_fill"` into
  `YAMLSignalStrategyConfig` at `:1058`. The strategy `on_start` already routes this to the
  no-`_sim` native branch (`yaml_signal_strategy.py:258-276`); `submit_order` then routes to
  the registered `BINANCE` exec client.
- Remove the `# No exec_clients` comment (`:814`).

`backend_nautilus/live/config.py`: `slippage_pct` and `taker_fee` already exist
(`config.py:50-51`) — no new fields needed for A′. Option A consumes them in the fill calc.
(Proposal estimated ~15 lines here; A′ needs ~0, A needs the read wiring.)

---

## ADR-004 — `_PublisherThread` migration (`_sim` → native ledger)

The strategy in native mode sets `_sim = None` (`:274`) but still sets the shared
`_current_position` (`:496`), so the position block needs no source change. Trade history,
capital, and rolling metrics must move to the native ledger. `_current_position` is a shared
`OpenPosition` in both modes — its `side/entry_price/size_usdt/entry_time_ms` attributes stay
valid. Exhaustive field-by-field map:

| # | Site (`run_live_nautilus.py`) | Current `_sim` read | Native replacement |
|---|------|------|------|
| 1 | `_build_snapshot` :347-349 | `sim = self._strategy._sim; capital = sim.capital` | `capital = float(self._strategy._native_current_equity)` |
| 2 | `_build_snapshot` :349 | `trade_history = list(sim.trade_history)` | `trade_history = self._strategy.native_trades_for_metrics()` (JSON-safe dicts; `yaml_signal_strategy.py:303`) |
| 3 | `_build_snapshot` :362-363 | `pnl_total = capital - initial` | unchanged (now native equity) |
| 4 | `_build_snapshot` :368-390 (position) | `pos = self._strategy._current_position` + getattr | **unchanged** — `_current_position` is shared `OpenPosition` |
| 5 | `_build_snapshot` :355-357 (equity buffer) | sample `capital` | unchanged (now samples native equity; rolls only on close — same as compat) |
| 6 | `_build_snapshot` :394-425 (trade serialization) | `getattr(t, "pnl_net"/"entry_price"/...)` on `SimulatedTrade` objects | read dict keys from `native_trades_for_metrics()` output; map `pnl_net←realized_pnl (net)`, `exit_reason`, `entry_time/exit_time` (ns→ms), `entry_price/exit_price`, `direction`, `entry_quantity`. Add a small adapter `_native_trade_to_snapshot(dict)` |
| 7 | `_rolling_metrics` :268-311 | `getattr(t, "pnl_net"/"duration_seconds")` | accepts dicts now → change to `t.get("pnl_net")` / `t.get("duration_seconds")`, or pre-map at the call site (:481) |
| 8 | `_build_snapshot` :500 | `signals_today = len(trade_history)` | `len(native_trade_history)` (closed-trade count) |
| 9 | shutdown :894-895 | `sim = strategy_inst._sim; final_capital = sim.capital` | `final_capital = strategy_inst._native_current_equity` |
| 10 | shutdown :913-914 | `len(strategy_inst._sim.trade_history)` | `len(strategy_inst.native_trade_history)` |
| 11 | shutdown :896-904 (position_data) | `_current_position` getattr | **unchanged** (shared) |

Guard everything with `getattr(self._strategy, "_sim", None) is None` so a compat run still
works (publisher reads `_sim` when present, native ledger when `_sim is None`). This keeps the
rollback (revert to `compat_fixed_slippage`) zero-touch on the publisher. **Main regression
risk** — sites 6 and 7 (object→dict shape change); covered by the smoke test asserting the
snapshot JSON has populated `trade_history`, `capital`, `rolling_metrics` after a closed trade.

---

## ADR-005 — Stale-while-open = HOLD, no auto-flatten (USER DECISION)

Enforcement is in the **strategy/exit gate, NOT the exec client and NOT indicators**:
- **New entries while stale** are already blocked: the live `FreshnessTracker` is wired into
  the `TriggerEvaluator` (`yaml_signal_strategy.py:209-213`), and `on_aggTrade` touches it
  (`:372-373`). When stale, triggers do not emit entries. No change needed.
- **No auto-flatten**: there is no stale-triggered close anywhere today, and we add none. The
  exec client's `_disconnect` MUST NOT close positions; the live wiring MUST NOT force-close on
  stale. The exit loop (`:404-423`) reads `ohlcv_5m_*` from the registry; while stale those
  values stop updating (no new ticks), so no spurious SL/TP fires — exits naturally resume when
  ticks resume.
- **Invariant to assert in review**: no `close_all_positions` / `force_close` call is reachable
  from a freshness/disconnect path. Only `on_stop` end-of-data force-close (`:294-296`) and real
  SL/TP/context exits may close. This keeps fidelity (no `if backtest_mode`; no live-only
  flatten that backtest can't reproduce).

---

## ADR-006 — Test strategy (strict_tdd=TRUE, `.venv-nautilus`)

`backend_nautilus/tests/test_paper_exec_client.py`:
1. **Account state on connect**: build client/sandbox via a minimal kernel harness (reuse the
   backtest test harness that already builds `cache/msgbus/clock`); assert one `AccountState`
   with USDT balance == initial_capital is published.
2. **submit → fill**: feed a mocked `TradeTick` (deterministic px/ts), submit a `MarketOrder`
   BUY, assert exactly one `OrderSubmitted` then one `OrderFilled` with `last_px` ==
   last-trade px ± slippage and `commission` == px·qty·taker_fee, `liquidity_side=TAKER`.
3. **slippage sign**: BUY fills above, SELL below, by `slippage_pct`.
4. **entry+exit lifecycle**: BUY fill → `PositionOpened`; reduce-only SELL fill →
   `PositionClosed` with `realized_pnl` net of commissions; assert strategy
   `native_trade_history` has one CLOSED row.
5. **no-flatten on disconnect**: open a position, call `disconnect()`, assert position still
   open (no `PositionClosed`).

`backend_nautilus/tests/test_paper_smoke.py` — deterministic mocked-`TradeTick` end-to-end
(USER DECISION: mocked feed, no live network):
- Drive a tiny `TradeTick` sequence through the `TradingNode`/exchange that forces ONE entry
  and ONE exit (e.g. price path crossing a trivial always-true YAML's SL/TP). Assert: fills
  came from the exec client (native event ledger non-empty, `_sim is None`), and a
  `_PublisherThread._build_snapshot()` call returns JSON with non-empty `trade_history`,
  rolled `capital`, and populated `rolling_metrics`. This is the regression net for ADR-004.

Both tests are deterministic (fixed ticks, fixed slippage/fees) — no wall-clock dependence in
assertions (fill `ts_event` is checked for monotonicity, not exact value).

---

## Component / data-flow map

```
Binance WS ─► BinanceLiveDataClient ─► msgbus "data.BINANCE.*"
                                          │
              ┌───────────────────────────┼────────────────────────────┐
              ▼                            ▼                            ▼
        Indicator Actors            Exec client (A′ Sandbox            YAMLSignalStrategy
        (read embedded TradeTick    SimulatedExchange | A custom)      (nautilus_trade_fill)
         ts → registry)             caches last px / matches orders     │ submit_order(entry/exit)
              │                            ▲           │                 ▼
              ▼                            └───────────┘        order_factory.market(...)
        RegistryBridge                  OrderFilled / Position*  ──►  on_order_filled /
              │                                                        on_position_opened/closed
              ▼                                                        │
       _PublisherThread ◄── native_current_equity / native_trade_history ◄── NativeEventLedger
              │                                                        └─ _native_current_equity roll
              ▼
       logs/live_state_snapshot.json ─► FastAPI ─► frontend
```

Decision path (indicators → triggers → signal) is untouched and identical to backtest. The
ONLY new wall-clock value is the fill `ts_event`, confined to the execution leg.

---

## Risks & mitigations

| Risk | Lk | Mitigation |
|------|----|-----------|
| Sandbox venue/instrument-cache collision: live provider loads real-fee `BTCUSDT-PERP.BINANCE`, sandbox needs our `make_instrument` fee | Med | Spike asserts the cached instrument carries `taker_fee=args.fees`; seed `make_instrument` and skip provider instrument load for that id |
| Sandbox internal `TestClock` advanced by `data.ts_init` vs node `LiveClock` for account events | Med | Spike validates account state + fills under a mocked tick stream; if clock interplay misbehaves, fall back to custom client (its own LiveClock) |
| Custom client async lifecycle wrong → silent drops / phantom fills | High (A only) | Use base `generate_*` factories verbatim (signatures cited); unit tests assert exactly-one submitted+filled; mirror sandbox `_connect` subscription pattern |
| `_PublisherThread` object→dict shape change (sites 6,7) → live-UI regression | Med | `_native_trade_to_snapshot` adapter + `_rolling_metrics` dict access; smoke test asserts populated snapshot |
| Account/sizing basis confusion (Nautilus balance vs `_native_current_equity`) | Med | ADR-002: sizing uses strategy equity; document so it's not "fixed" later |
| PR1 budget creep | Med | See below |

## PR1 budget (~250–300 lines target)

- **Option A′ (recommended)**: spike + factory/config wiring (~40) + `make_instrument` cache
  seed (~15) + `execution_mode` swap (~5) + `_PublisherThread` migration (~40) + tests
  (~120) ≈ **~220 lines**. Comfortably under budget — A′ is *smaller* because no fill logic.
- **Option A (fallback)**: `paper_exec_client.py` (~120) + factory (~25) + wiring (~45) +
  publisher (~40) + tests (~120) ≈ **~350 lines** — over the 300 soft target. If A is chosen,
  split: PR1a = exec client + factory + unit tests; PR1b = wiring + publisher migration +
  smoke. Flagged for the Review Workload Guard.

## Open decision for user (must confirm before tasks)

The exploration's "no sandbox client" premise is wrong; `SandboxExecutionClient` exists and is
the higher-fidelity, lower-code path. Confirm: proceed with **A′ sandbox-reuse (spike-gated,
custom client as fallback)**, or hold to the originally confirmed custom `PaperExecutionClient`?
Recommendation: A′.

## Next

`sdd-tasks` (after spec is ready). Tasks should lead with the Option-A′ validation spike, then
branch to A′ ship or A fallback per the spike result.
