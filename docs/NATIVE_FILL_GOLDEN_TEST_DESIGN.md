# Design: Independent Golden Test for the Native Fill Lane (`nautilus_trade_fill`)

Status: **IMPLEMENTED** — G1/G2/G3 shipped and green, each in its own process
(`backend_nautilus/tests/test_native_fill_golden_long.py`,
`..._short.py`, `..._partial_split.py`). G4 (fee-side discovery) remains
deferred by D2/the scenario list below — do NOT hard-code maker≠taker
classification until it is verified empirically.

The header previously read "DESIGN ONLY (no code)" long after the tests landed,
which made the repo look like it had no independent money-path oracle when it
did. Originally drafted on branch `test/native-fill-golden-and-redphase-cleanup`.

## Why

All existing `test_native_*` fidelity tests are either parity tests (compat vs native — two
outputs that can be wrong together) or scenario regressions. The only hand-computed oracles
today are `_analytic_faithful_pnl()` in
`backend_nautilus/tests/test_native_bracket_latency_sl_overfill_real_engine.py` (loose tol 0.05,
scenario-specific) and the liquidation golden. There is NO golden that pins the end-to-end
MONEY path of a clean native trade: fill → `native_trade_history` → `native_trades_for_metrics()`
→ `BacktestMetrics.calculate_from_event_ledger` → `reconcile_three_way` against an independent
hand-computed oracle.

## Verified mechanics (read from code, cite before changing)

- **Fills**: entry is a MARKET order submitted from the strategy; exits are native bracket
  orders (ADR-0009): SL `STOP_MARKET`, TP1/TP2 reduce-only `LIMIT`, filled by NT's
  `SimulatedExchange` against QuoteTicks. Passive LIMIT fills at the limit price when the
  quote touches it (no queue model, `prob_fill_on_limit=1.0` default).
- **PnL contract** (`yaml_signal_strategy.py` ~1047-1067, 4143-4145):
  `pnl_net = Position.realized_pnl` (NT, NET of commissions).
  `pnl_gross = realized_pnl + entry_fee + exit_fee − accrued_funding` (price-only).
  NT nets the FULL entry commission into the FIRST close; the ledger attributes the
  `entry_fee` field the same way (full to first-closed leg, 0 to later legs; ~3339-3355).
- **Metrics**: runner (native lane, `scripts/run_backtest_nautilus.py` ~2665-2722) feeds
  `strat.native_trades_for_metrics()` + `strat._native_ledger.equity_snapshots` into
  `BacktestMetrics.calculate_from_event_ledger(trades, initial_capital, equity_curve)`.
  `total_fees = Σ(entry_fee + exit_fee)` over ALL rows. `final_capital` = last equity snapshot.
- **Slippage**: NOT applied to native fill prices. `--slippage-pct` (default 0.01 per side =
  2 bps roundtrip) is a post-hoc metrics haircut:
  `cost = (entry_notional + exit_notional) * slippage_pct/100` (`metrics.py::execution_haircut`).
- **Fees**: instrument-level. `make_instrument(taker_fee=..., maker_fee=...)`
  (`backend_nautilus/data/catalog_helpers.py`). Price precision 0.1, size precision 0.001.
- **Setup pattern to copy**: `test_native_bracket_latency_sl_overfill_real_engine.py` —
  probe subclass overriding ONLY `on_start` + entry bootstrapping (`_pending_native_entry`,
  `_current_position` SimpleNamespace, market order); ALL fill/ledger handling is production
  code. One `BacktestEngine` per process (NT Rust logger panics on a second engine).

## Golden scenario G1 (primary): LONG, single full TP2 exit

Fixed parameters (all exact under price prec 0.1 / size prec 0.001):

| Param | Value |
|---|---|
| capital (`BacktestConfig.initial_capital`) | 1000.0 USDT |
| leverage | 5 (irrelevant to PnL — fixed qty, no liq/margin event) |
| quantity | 0.010 BTC |
| maker_fee = taker_fee | 0.0004 (EQUAL by design — see Decision D2) |
| entry | MARKET BUY @ 50,000.0 (quotes bid=ask, fat 1.000 size) |
| brackets | SL 49,000 (never touched) · tp1_close_pct=0 (TP1 not submitted, fix8) · TP2 LIMIT 52,000 full |
| latency model | none · funding table: none (run spans ~20s, no 8h boundary) |

Tick script (TradeTick + QuoteTick pairs, bid=ask=price, size 1.000, 1s apart, ts0=1.7e18 ns):
`50_000 ×3 (entry+settle) → 51_000 → 52_000 ×3 (TP2 fills, settle) → end`.

### Hand-computed oracle (copy into the test as comments + expected values)

```
entry_notional = 0.010 × 50_000 = 500.0 USDT
exit_notional  = 0.010 × 52_000 = 520.0 USDT
entry_fee      = 500.0 × 0.0004 = 0.200 USDT
exit_fee       = 520.0 × 0.0004 = 0.208 USDT
pnl_gross      = 0.010 × (52_000 − 50_000) = 20.000 USDT   (price-only)
pnl_net        = 20.000 − 0.200 − 0.208    = 19.592 USDT
final_capital  = 1000 + 19.592             = 1019.592 USDT
total_fees     = 0.408 USDT
haircut(slip 0.01%/side) = (500 + 520) × 0.0001 = 0.102 USDT
```

### Asserts (tolerance `abs < 1e-9`; expected values exact at ≤3 dp, USDT Money is 8 dp)

On the exported row (`native_trades_for_metrics()`, exactly 1 row, status CLOSED):
`direction=="LONG"`, `entry_price==50_000.0`, `exit_price==52_000.0`,
`exit_reason=="take_profit_2"`, `entry_fee==0.2`, `exit_fee==0.208`, `pnl_gross==20.0`,
`pnl_net==19.592`, `position_size_usdt==500.0`, `accrued_funding==0.0`, `is_partial is False`.

NT cache transcription cross-check (NOT an independent PnL model -- both this
figure and the ledger row's `pnl_net` ultimately read NT's SAME
`Position.realized_pnl`, `yaml_signal_strategy.py:1047-1049`, just via
different access paths; it verifies the project ledger faithfully
TRANSCRIBES that value, e.g. catching a strategy-side baseline-delta
bookkeeping bug, and is NOT a second independent oracle -- the genuine
independent oracle is the hand-computed literal above):
`sum(p.realized_pnl for p in engine.cache.positions()) == 19.592`.

On `calculate_from_event_ledger(rows, 1000.0, ledger.equity_snapshots)`:
`total_trades==1`, `winners==1`, `total_fees==0.408`, `final_capital==1019.592`,
`total_pnl==19.592`, `liquidation_halts==0`, `liquidated is False`.

Structural: `reconcile_three_way(metrics, rows, 1000.0)["ok"] is True`; net position 0.0 at
end; no open orders (SL sibling cancelled on TP2 terminal fill); no orphan fills.
Haircut: `execution_haircut(rows, 0.01, 1000.0)["cost_usdt"] == 0.102` (sided "roundtrip").

## Additional scenarios (each in its OWN test file/process)

- **G2 SHORT mirror** (recommended): SELL 0.010 @ 50,000, TP2 BUY LIMIT 48,000.
  `pnl_gross = 20.0`, `exit_fee = 480×0.0004 = 0.192`, `pnl_net = 19.608`, final 1019.608.
- **G3 partial TP1 50% + TP2** (optional, pins the ledger split): entry 0.010 @ 50,000,
  TP1 51,000 (0.005), TP2 52,000 (0.005). Leg1: `pnl_net = 5.0 − 0.2 − 0.102 = 4.698`
  (full entry fee on first-closed leg), leg2: `pnl_net = 10.0 − 0.104 = 9.896`.
  Σ = 14.594, `total_fees = 0.406`, final 1014.594. Per-leg `pnl_gross` 5.0 / 10.0.
  Haircut = leg1 (250+255)×0.0001 + leg2 (250+260)×0.0001 = 0.0505 + 0.0510 = **0.1015**
  (per-leg `entry_quantity` 0.005 each at entry 50,000 — the two legs' entry notionals
  sum to the original 500 exactly once, no double-count). NT cache cross-check: the single
  netting Position's cumulative `realized_pnl` = Σ pnl_net = 14.594 (transcription check,
  not an independent oracle).
- **G4 fee-side discovery** (deferred): distinct maker≠taker to pin NT's liquidity-side
  classification on LIMIT TP fills. Do NOT hard-code until verified empirically (D2).

## Decisions

| # | Decision | Alternative rejected | Rationale |
|---|---|---|---|
| D1 | Probe subclass + real `BacktestEngine` (copy overfill-test pattern) | Full YAML strategy via runner | YAML signal evaluation needs indicator warmup/data; the golden targets the MONEY path (fill→ledger→metrics), which runs 100% production code in the probe pattern |
| D2 | maker_fee == taker_fee == 0.0004 | Distinct fees | Removes maker/taker classification ambiguity on the LIMIT TP fill from the oracle; classification is pinned separately by G4 after empirical verification |
| D3 | Exit via TP2 with tp1_close_pct=0 | SL exit / TP1 partial | Single entry + single terminal exit = simplest exact arithmetic; partial split is G3 |
| D4 | Assert exported rows + metrics + NT cache realized_pnl | Only ledger rows | The NT cache figure re-reads NT's SAME `Position.realized_pnl` via a different access path — it verifies the ledger's faithful TRANSCRIPTION (catches per-leg split/bookkeeping bugs), NOT an independent PnL model. The genuine independent oracle is the hand-computed literal; metrics/reconcile pin the full chain |

## Risks / honest caveats

- **Fee arithmetic exactness**: NT rounds commissions to USDT Money precision (8 dp). All
  expected values are exact at ≤3 dp so rounding is a no-op. If a float-rounding drift
  appears, a tolerance bump to 1e-8 is NOT pre-authorized by this note alone -- it MUST be
  accompanied by a fresh re-derivation of the oracle confirming the discrepancy is
  genuinely ~1-ULP float representation noise (not a real money difference) before the
  bump is made. Citing this bullet is not sufficient justification on its own.
- **One engine per process**: G1/G2/G3 must be separate files (Rust logger panic, F3).
- **Scope honesty**: this golden does NOT validate signal timing, YAML evaluation, funding,
  liquidation, latency, or live parity — only the clean-trade money path. Named accordingly,
  e.g. `test_native_fill_golden_long.py`.
- **Fill-price assumption**: passive LIMIT fills exactly at limit price with L1 bid=ask quotes
  and fat size (verified pattern in existing real-engine tests). If NT ever price-improves,
  the golden fails loudly — that is desired.
