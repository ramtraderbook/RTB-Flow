# Execution mode matrix — baseline at `210ae0e1`

Phase 0 artifact of `odd/tasks/backtest-engine-audit.md`. It describes the
**effective** exit/quote/fill semantics per lane, so later audits compare like
with like. Sources are the code paths named in each row; nothing here changes
behavior.

| Lane | Exit model | Quotes | Fills | Slippage | Funding / liquidation | Promotion authority |
|---|---|---|---|---|---|---|
| Cribado (`--use-nautilus-cache`) | 5m bar-close exits on cached snapshots | none | approximate | n/a | n/a | Never (signals only) |
| Replay compat (`compat_fixed_slippage`) | bar-close heuristic | none | `TradeSimulator` | fixed in simulator | not modeled | Baseline/debug only |
| Replay Nautilus, default (`nautilus_trade_fill`) | `native_bracket` (`metrics.exit_model`, `run_backtest_nautilus.py:3609`) | synthetic bid=ask=last aggTrade, zero spread (`catalog_helpers.quotes_from_trade_ticks`) | `SimulatedExchange`; no `FillModel` unless `--prob-fill-on-limit`/`--prob-slippage` (TP LIMIT fills 100% on touch, no queue) | `--slippage-pct` is a post-hoc metrics haircut (`execution_haircut`), not a fill change | funding v1 bar-close accrual if table present; liquidation halt v1 bar-close | Fresh Replay is the evidence lane; promotion still needs the gate chain |
| Replay Nautilus `--legacy-bar-exits` | `bar_close_heuristic` (5m low→high→close) | none for exits | `SimulatedExchange` market orders | post-hoc haircut | same as above | Same as above |
| Replay `nautilus_l2_fill` | experimental | raw L2 book | L2 book, no calibrated queue | — | — | **Never** (EXPERIMENTAL, sensitivity-only) |
| Paper / testnet (`run_live_nautilus.py`) | `bar_close_heuristic` forced (`YAMLSignalStrategy` pins `_native_bracket_exits=False` when `live_mode=True`) | live venue/WS | venue (testnet) or paper engine | venue reality | venue charges funding; backtest-only models do not apply | Evidence for promotion ladder |
| Mainnet (`--real`) | as paper | venue | venue | venue | venue | Hard-gated OFF (5 fail-closed gates) |

## Known, accepted divergences (Default B)

- Backtest default (native bracket, intrabar) vs live (bar-close MARKET) resolve
  exits with **different models**: Replay Nautilus is not bit-identical to live.
- Synthetic zero-spread quotes and 100% LIMIT fill on touch are **optimistic**.
- Latency defaults to zero (`--latency-ms`/`--insert-latency-ms`/`--cancel-latency-ms` = 0.0): an assumption, not a measurement.

## Baseline evidence

- `baseline_hashes.json`: normalized hashes for `native_bracket_default` and
  `legacy_bar_exits` on the committed 2026-03-10 fixture (10k ticks), both
  deterministic across two runs. Re-check with
  `scripts/backtest_audit_baseline.py --compare docs/backtest_audit/baseline_hashes.json`.
- `baseline_manifest.json`: versions, Cribado `code_hash`, fixture hashes, limitations.
- `tests_run.json`: what ran (PASS) and what did not (NOT_RUN).
