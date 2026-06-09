# Design: Nautilus Native Execution Trustworthy (SDD-1)

Architectural design (the HOW) for promoting `nautilus_trade_fill` from
EXPERIMENTAL to VALIDATED. No new architecture is introduced — this is a
correctness-and-enforcement slice on top of the already-implemented native
event-ledger path. ~200 lines, 5 files, single PR.

## Architecture Approach

**Pattern: targeted patch on existing layering, zero new components.**

The native path already has all the moving parts: order submission
(`_submit_native_entry` / `_submit_native_exit`), an append-only
`NativeEventLedger`, deterministic equity tracking on `PositionClosed`
(`_record_native_equity_snapshot`), and a parity comparator
(`_compare_parity_metrics`). The three blocking gaps are economic-correctness
and gate-enforcement gaps, not missing structure. The design therefore:

1. Reads rolling equity that is *already tracked* instead of frozen capital
   (no new state, no portfolio API).
2. Corrects a single bookkeeping line for `pnl_gross`.
3. Wires an existing-but-unregistered parity test into the gate runner and
   tightens its acceptance threshold.
4. Confirms `signal_parity` against real data with the Nautilus venv.

### Layering / boundaries respected

- **Strategy execution path** (allowed to change): `_native_entry_quantity`,
  `native_trades_for_metrics`. These are NOT indicator logic.
- **Indicator logic** (untouched): no Actor, no calculator, no `BaseIndicatorModule`
  is modified. No `if backtest_mode` branch is added anywhere.
- **Gate runner / classification** (additive): `run_fidelity_gates.py` and
  `run_backtest_nautilus.py` gain one gate entry each; rollback is removal.

## Component / Data-Flow Map

```
_evaluate() → LONG/SHORT
  └─ _submit_native_entry(sig, price, now_ms)
       └─ _native_entry_quantity(sig, price)   ◄── DECISION 1: read self._native_current_equity
            qty = (capital_used * leverage) / price
on_position_closed(event)
  └─ _record_native_equity_snapshot(position)  (existing, deterministic)
       └─ self._native_current_equity += realized_pnl   ── feeds next entry's sizing
native_trades_for_metrics()                    ◄── DECISION 2: pnl_gross = net + fees
fidelity_gates_summary.json  ◄── DECISION 3+4: trade_parity enforced, signal_parity confirmed
```

`_native_current_equity` is initialized at `yaml_signal_strategy.py:181` to
`float(native_bt_config.initial_capital)` and only mutated inside
`_record_native_equity_snapshot` (`:813`) from `position["realized_pnl"]`. That is
the single, deterministic source the sizing fix consumes.

---

## ADR-1 — Rolling-equity sizing (Approach A: internal `_native_current_equity`)

**Decision.** In `_native_entry_quantity` (`yaml_signal_strategy.py:630-662`),
replace the frozen-capital read at line 638:

```python
# before
capital = float(getattr(cfg, "initial_capital", 0.0) or 0.0)
# after
capital = float(self._native_current_equity)
```

`leverage`, `max_pct`, and `sizing_mode_override` continue to come from `cfg`.
Only the capital BASE changes from a constant to rolling equity.

**Where state lives.**
- Init: `:181` → `self._native_current_equity = float(initial_capital)`.
- Update: `:813` inside `_record_native_equity_snapshot`, called from
  `on_position_closed` (`:763`) → `+= realized_pnl`.

**First-trade edge case (no closed positions yet).** Before any
`PositionClosed` event fires, `_native_current_equity == initial_capital`.
Therefore the FIRST entry sizes identically to today's frozen-capital behavior.
No explicit fallback branch is needed — initialization already provides it.
This guarantees zero behavior change on single-trade days and matches the compat
`TradeSimulator`, which starts from the same `initial_capital` and rolls forward.

**Why Approach A over Approach B (Nautilus portfolio API).** Approach B
(`self.portfolio.account(venue).balance_total(USDT)`) is the live-correct source
of truth but requires a populated margin account, USDT currency import, and a
Nautilus-version-specific lookup that is not reliably available in the unit
harness (strategy built without a kernel in tests). Approach A reuses state the
strategy already maintains, is testable without a kernel, and is sufficient for
backtest fidelity. Portfolio-backed sizing is deferred to a later slice
(documented non-goal).

**Determinism invariant.** `_native_current_equity` is mutated ONLY from
`PositionClosed.realized_pnl`. In a sequential backtest, `PositionClosed` events
are emitted by `SimulatedExchange` in deterministic sim-time order, so the equity
sequence — and thus every subsequent `qty` — is bit-exact reproducible across the
native 3× determinism gate. No `time.monotonic()` / `datetime.now()` is read; the
value depends only on prior fills. **No wall-clock leak, no determinism break.**

**Sim-time invariant.** Sizing reads no timestamp at all; it is a pure function
of `(equity, leverage, size_pct, price)`. Fidelity backtest↔live is preserved
because live will roll equity from the same realized-PnL events.

---

## ADR-2 — `pnl_gross` bookkeeping fix

**Decision.** In `native_trades_for_metrics` (`yaml_signal_strategy.py:303-348`),
change the export at lines 336-337:

```python
# before
"pnl_gross": trade.get("realized_pnl"),
"pnl_net": trade.get("realized_pnl"),
# after
"pnl_gross": self._native_float(trade.get("realized_pnl"))
             + self._native_float(trade.get("entry_fee"))
             + self._native_float(trade.get("exit_fee")),
"pnl_net": trade.get("realized_pnl"),
```

**Rationale.** Nautilus `PositionClosed.realized_pnl` is NET of commissions.
`pnl_net` is therefore already correct. `pnl_gross` (pre-fee) is recovered by
adding back both commissions. Fees are positive magnitudes, so gross = net + fees.

**Availability at that point.** `entry_fee` and `exit_fee` are populated on the
trade dict before export: `entry_fee` in `on_order_filled` (`:690`, aggregated at
`:807`), `exit_fee` accumulated in the exit-fill branch (`:712`). Both keys are
already read at `:338-339`, so they are present on every closed-trade row.

**Why `_native_float`.** The existing static helper (`:842`) returns `0.0` for
`None` and parses Nautilus `Money`-style strings, so a missing fee degrades
`pnl_gross` to `realized_pnl` rather than raising. Keeps the export JSON-safe.

**Scope guard.** Metrics aggregation uses `pnl_net`; this change is display/audit
attribution only and cannot move P&L totals or trip the determinism gate.

---

## ADR-3 — `trade_parity` gate wiring + threshold tightening

**Decision (three edits + one risk policy).**

1. `scripts/run_fidelity_gates.py`
   - `DEFAULT_ARGS` (`:18-24`): add `"backend_nautilus/tests/test_native_parity.py"`.
   - `GATE_BY_PATTERN` (`:25-29`): add `"test_native_parity.py": "trade_parity"`.
   `_selected_gates` and `_gate_result` then pick up `trade_parity` with no other
   changes; a skip or non-zero return marks it `untested`/`failed` automatically.

2. `scripts/run_backtest_nautilus.py:45`
   - `EXPECTED_FIDELITY_GATES = ["wall_clock", "determinism", "signal_parity", "trade_parity"]`.
   This makes a missing/legacy summary report `trade_parity` as `untested`, so
   native cannot claim VALIDATED without it.

3. `backend_nautilus/tests/test_native_parity.py:62`
   - `assert report["status"] in {"pass", "warning"}` → `assert report["status"] == "pass"`.

**Risk policy — if parity stays `"warning"` after the capital fix.** The capital
fix removes the dominant divergence source (sizing drift after trade 1). A
residual divergence can remain from the STRUCTURAL exit fill-price difference:
compat fills at `ExitManager.exit_price`; native fills at the next matched
aggTrade tick (`yaml_signal_strategy.py:716`). The principled resolution is NOT
to blindly widen tolerance:

- First confirm the capital fix alone flips `warning → pass` at the existing
  tolerance (`pnl_tol = max(|compat_pnl| * 0.01, 0.01)`, `_compare_parity_metrics:715`).
- If a residual remains, DOCUMENT the one-tick structural fill-price difference in
  a comment at `_compare_parity_metrics`, and justify the 1% band as the physical
  bound of a single-tick slippage delta — not an arbitrary loosening. Any tolerance
  change must cite the structural cause and stay within one-tick economics.
- Do not accept `"warning"` in the test under any circumstance; the gate requires
  `"pass"`. If the structural divergence genuinely exceeds one-tick economics, that
  is a real defect to escalate, not to tolerate.

---

## ADR-4 — `signal_parity` confirmation with real data

**Decision.** Run the full suite with the Nautilus venv so all four gates land in
`fidelity_gates_summary.json` with `nautilus_trader_available: true`:

```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
    scripts/run_fidelity_gates.py
```

**Data precondition.** Both `test_actor_planner_parity.py:27` and
`test_native_parity.py:22` call `resolve_data_dir(("btcusdt/aggTrades/2026-03-10.parquet",))`
at MODULE IMPORT. `resolve_data_dir` RAISES `FileNotFoundError` when the file is
absent — so a missing data file produces a pytest COLLECTION ERROR (non-zero
return), which `run_fidelity_gates._gate_result` records as `failed`, NOT a silent
skip. The original "skips silently" risk is therefore already mitigated by the
loud-failure resolver.

**Date is present.** `data/btcusdt/aggTrades/2026-03-10.parquet` exists locally
(verified; full March 2026 range present). If a future environment lacks it, the
deterministic substitute is the earliest present `btcusdt/aggTrades/YYYY-MM-DD.parquet`
by lexical date order, updated as the `DAY` constant in BOTH
`test_actor_planner_parity.py:25` and `test_native_parity.py:19` (they must stay
in lockstep). No silent date drift.

**How the result lands.** `_environment_metadata` (`run_fidelity_gates.py:62`)
stamps `nautilus_trader_available`, version, `python_executable`; `_gate_result`
writes `gate_status` + `failed/untested_gates`. With all four passing,
`get_gate_status` (`run_backtest_nautilus.py:230`) returns `passed`, and
`_classify_result` (`:295`) promotes a `nautilus_trade_fill` run to `VALIDATED`.

---

## ADR-5 — Test additions

Both tests run ONLY under the Nautilus venv (strict_tdd: `YAMLSignalStrategy`
subclasses the Nautilus `Strategy`; default python collects 0):
`C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest`.

**Test A — sizing shrinks after a loss** (`test_metrics_event_ledger.py`, new).
Reuse the kernel-free builder pattern from `test_native_order_creation.py:11`:
`YAMLSignalStrategy(YAMLSignalStrategyConfig(strategies_dir=..., registry=RegistryAdapter(),
backtest_config=BacktestConfig(strategy_file="", initial_capital=1000.0, leverage=5),
execution_mode="nautilus_trade_fill"))`.

1. Build a `Signal(type=LONG, position_size_pct=100.0, sizing_mode="convergence")`.
2. `qty_before = strat._native_entry_quantity(sig, price=50_000.0)`
   (equity == 1000 → `qty_before = 1000*5/50000 = 0.1`).
3. Simulate a losing closed position deterministically:
   `strat._record_native_equity_snapshot({"realized_pnl": -200.0, "ts_event": 1})`
   (equity → 800).
4. `qty_after = strat._native_entry_quantity(sig, price=50_000.0)`.
5. Assert `qty_after < qty_before` and `qty_after == pytest.approx(qty_before * 0.8)`.

No kernel, no order submission, no Actors — pure sizing math against rolling
equity. This is the success-criterion test proving the frozen-capital bug is gone.

**Test B — `pnl_gross` reflects pre-fee PnL** (`test_metrics_event_ledger.py`, new).
Build the same kernel-free strategy, append a synthetic closed trade to
`strat.native_trade_history`:
`{"realized_pnl": 10.0, "entry_fee": 0.4, "exit_fee": 0.5, "status": "CLOSED",
"entry_time": 1, "exit_time": 2, ...}`. Call `strat.native_trades_for_metrics()`
and assert on the exported row: `pnl_gross == pytest.approx(10.9)` and
`pnl_net == 10.0`. Add a None-fee row to prove `pnl_gross` degrades to
`realized_pnl` via `_native_float` (no raise).

Fixtures/fakes: none beyond `RegistryAdapter()` and `BacktestConfig`; both tests
are fully offline (no parquet, no subprocess).

---

## Design Invariants (restated as hard constraints)

- **Fidelity backtest↔live INVIOLABLE.** Sizing fix lives in the strategy
  execution path, never in indicator logic. No `if backtest_mode` branch added.
- **Sim-time only / no wall-clock.** Sizing reads no clock; equity rolls from
  deterministic `PositionClosed` events.
- **Determinism preserved.** Native 3× exact-match gate must still pass; equity
  sequence is event-ordered and reproducible.
- **strict_tdd TRUE.** All `backend_nautilus` tests run only with the
  `.venv-nautilus` interpreter.
- **Budget.** ~200 lines across 5 files, single PR; gate wiring is additive and
  trivially reversible.

## Files Touched (design-level)

| File | Function / line | Change |
|------|-----------------|--------|
| `backend_nautilus/signals/yaml_signal_strategy.py` | `_native_entry_quantity` `:638` | capital base → `self._native_current_equity` |
| `backend_nautilus/signals/yaml_signal_strategy.py` | `native_trades_for_metrics` `:336-337` | `pnl_gross = net + entry_fee + exit_fee` |
| `scripts/run_fidelity_gates.py` | `DEFAULT_ARGS` `:18`, `GATE_BY_PATTERN` `:25` | register `trade_parity` |
| `scripts/run_backtest_nautilus.py` | `EXPECTED_FIDELITY_GATES` `:45` | append `"trade_parity"` |
| `backend_nautilus/tests/test_native_parity.py` | `:62` | require `status == "pass"` |
| `backend_nautilus/tests/test_metrics_event_ledger.py` | new | sizing-after-loss + pnl_gross tests |
| (optional) `scripts/run_backtest_nautilus.py` | `_compare_parity_metrics` `:715` | comment justifying one-tick tolerance IF residual warning |

## Risks → Mitigations

1. **Parity stays `"warning"` after capital fix (Med).** Mitigate per ADR-3:
   confirm capital fix flips it; if residual, document one-tick structural
   fill-price divergence and justify (never blindly widen) tolerance; gate still
   requires `"pass"`.
2. **`signal_parity` data absent (Low — already mitigated).** `resolve_data_dir`
   fails loudly at collection; date present locally; deterministic substitute rule
   defined (update `DAY` in both files in lockstep).
3. **Determinism regression (Low).** Equity rolls only from ordered
   `PositionClosed` events; sizing is clock-free; 3× gate enforces it.
4. **`_process_exit_inline` mutates state before fill (Low).** Sequential
   backtest-safe; flagged for live SDD-3, out of scope here.
