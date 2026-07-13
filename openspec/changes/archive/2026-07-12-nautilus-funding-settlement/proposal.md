# Proposal: Real Funding-Settlement Modeling (Nautilus Backtester, Native Lane)

**Engine affected**: CANÓNICO (`backend_nautilus/`) only. LEGACY untouched. Backtest only — live/paper funding is charged by the real venue.

## Intent

Binance USDT-M perps settle funding every 8h (00:00/08:00/16:00 UTC): an open position pays/receives `notional × funding_rate` (rate>0 → longs pay). The backtester models NONE of it — `metrics["funding_modeled"] = False` (scripts/run_backtest_nautilus.py:2601); the FundingActor is indicator-only. PnL is **optimistic** for any hold crossing an 8h boundary (immaterial for scalps, material for swing/multi-day: documented spikes 0,1–1%/8h). This violates fidelity for exactly the strategies whose edge lives in multi-hour holds. We model the real settlement so backtest PnL reflects what real capital would pay.

## Scope

### In Scope
- Native lane (`nautilus_trade_fill`) v1 bar-close funding accrual: detect 8h UTC boundary crossings in the 5m `on_bar` seam while a position is open; accrue `accrued_funding` on the open-trade dict (mirroring `_update_mtm_drawdown`, yaml_signal_strategy.py:3817 — visible mid-hold, no realized-equity mutation); fold into the trade's `pnl_net`/`realized_pnl` AT CLOSE alongside fees (before `_record_native_equity_snapshot`, :3781).
- `reconcile_three_way` (metrics.py:713) stays intact by construction; add symmetric `unscored_open_funding` term for the EOD-still-open edge case.
- New `scripts/download_funding_history.py` (Binance `/fapi/v1/fundingRate` → `data/btcusdt/funding_rate/*`) — **owner-run network step**, like aggTrades. Code + loader + synthetic test fixtures ship here; the historical fetch is an owner step.
- Loader `backend_nautilus/backtest/funding_rates.py` mirroring `margin_tiers.py`: versioned/validated data, `FundingTableError` fail-soft-disable (never crash, never silently wrong).
- `BacktestConfig.funding_settlement_enabled: bool = True` + CLI `--no-funding-settlement` escape hatch + disclosure metrics (`funding_modeled`, `funding_table_version`, coverage gaps) + report banner.
- **Default TRUE, graceful no-op without data**: missing rate data degrades to `funding_modeled=False` + disclosure (exactly the MMR fail-soft) — a fresh clone behaves like today, while a provisioned repo gets fidelity by default with zero footguns.
- Determinism (byte-identical), sim-time only, zero wall-clock; bit-exact preservation when disabled or data absent.

### Out of Scope
- Intrabar/mark-price-exact funding notional (same documented bar-price proxy as the liquidation halt). Funding is a scheduled point-in-time event, not price-path dependent — v1 bar-close likely needs no v2.
- Live/paper funding application (real venue charges it); live path pinned unaffected.
- Compat lane (`TradeSimulator`) — native only, like the liquidation halt.
- LEGACY engine.
- Multi-symbol; BTCUSDT only.

## Capabilities

### New Capabilities
- `backtest-funding-settlement`: 8h boundary detection, accrual, close-time booking, reconcile symmetry, config/CLI/disclosure in the native lane.
- `funding-reference-data`: owner-run downloader + versioned funding-rate table + loader with fail-soft validation.

### Modified Capabilities
- None (`backtest-metrics-honesty` has no standalone spec; disclosure requirements fold into `backtest-funding-settlement`).

## Approach

Hand-rolled strategy-side (NautilusTrader has no native funding — zero hits in installed package). Mirror the liquidation-halt pattern EXACTLY: versioned data + fail-soft loader + config flag + CLI escape hatch + disclosure metrics. Settlement times are deterministic from sim-clock (fixed 8h cadence); only the rate per window needs historical data. Sign convention: long pays when rate > 0 (standard Binance; re-verify in design).

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/signals/yaml_signal_strategy.py` (~:3781, :3817) | Modified | Boundary detection + accrual + close-time booking |
| `backend_nautilus/backtest/funding_rates.py` (+ data file) | New | Versioned rate table loader, `FundingTableError` fail-soft |
| `backend_nautilus/backtest/config.py` | Modified | `funding_settlement_enabled` flag |
| `backend_nautilus/backtest/metrics.py` (:713) | Modified | `unscored_open_funding` symmetry in `reconcile_three_way` |
| `scripts/run_backtest_nautilus.py` (:2601) | Modified | CLI flag, `funding_modeled` flip, report banner |
| `scripts/download_funding_history.py` | New | Owner-run historical fetch |
| `backend_nautilus/tests/` | New | Golden/determinism tests + PnL-booking parity (extends `test_funding_parity.py`) |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| No historical rate data at runtime (blocking prerequisite) | High (until owner runs downloader) | Fail-soft no-op + `funding_modeled=False` disclosure; synthetic fixtures make tests data-independent |
| Sign/notional convention wrong | Med | Unit-test against Binance published examples; re-verify convention in design |
| `reconcile_three_way` breakage | Low | Booking folds into pnl_net (formula unchanged); `unscored_open_funding` covers EOD-open; goldens gate it |
| Determinism regression | Low | Sim-time boundaries only; bit-exact gate on disabled/non-covered runs |
| Partial rate coverage mid-run | Med | Per-window missing-rate policy = skip + disclose (like OI under-seed), never fabricate 0 as "modeled" silently |

**Revisable defaults** (baked in, owner may change): (1) default enabled with data-absent no-op; (2) bar-close notional proxy; (3) accrue-mid-hold/book-at-close; (4) native lane only.

## Rollback Plan

Additive behind `funding_settlement_enabled`. `--no-funding-settlement` or reverting the seam/loader/config edits restores today's behavior exactly; disabled-path runs must stay bit-exact vs pre-change, so a bad revert is caught by the determinism gate. No data migration (new data dir is gitignored, owner-fetched).

## Dependencies

- **BLOCKING (owner-run)**: historical funding rates via `scripts/download_funding_history.py` (Binance `/fapi/v1/fundingRate`) — this environment has no network, same as aggTrades/MMR.
- Liquidation-halt change (merged) as the pattern source (`margin_tiers.py`, config flag, disclosure metrics).

## Success Criteria

- [ ] A multi-day hold crossing 8h boundaries shows funding deducted/credited in its `pnl_net`, changing final equity vs today.
- [ ] `reconcile_three_way` passes on funding-active runs, including EOD-open positions (`unscored_open_funding`).
- [ ] Disabled or data-absent runs stay bit-exact vs pre-change; `funding_modeled` truthfully reflects state per-run.
- [ ] Sign convention validated against Binance docs/examples in unit tests.
- [ ] Downloader + loader + versioned table + fail-soft path covered by synthetic-fixture tests (no network in CI).

## Task Breakdown (feeds spec/design/tasks)

1. Downloader script + data format + versioned loader (`funding_rates.py`) + fail-soft + fixtures.
2. Boundary detection + accrual on open trade (mirror `_update_mtm_drawdown`).
3. Close-time booking into pnl_net + `unscored_open_funding` reconcile symmetry.
4. Config flag + CLI + metrics disclosure + report banner.
5. Golden/determinism tests + PnL-booking parity test.
6. Owner runbook: run downloader, verify coverage, rebuild nothing (no cache impact — verify in design).
