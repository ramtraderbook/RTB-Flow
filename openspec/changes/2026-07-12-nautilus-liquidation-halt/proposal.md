# Proposal: Real Maintenance-Margin Liquidation Halt (Nautilus Backtester)

**Engine affected**: CANÓNICO (`backend_nautilus/`) only. LEGACY untouched.

## Intent

The backtester floors equity at 0 post-hoc (`metrics.py` `equity_floor_masked`/`liquidated`) but never HALTS execution when an open position breaches Binance USDT-M maintenance margin intrabar. A wide-SL / high-leverage strategy can "survive" a price excursion Binance would have liquidated, then recover on the same bar → **fabricated edge**. This violates the project's inviolable fidelity rule: a backtester that lets a strategy survive a real liquidation is validating capital that would already be gone. We add a real intrabar margin-breach halt so backtest results reflect what real capital would actually experience.

## Scope

### In Scope
- Native lane (`nautilus_trade_fill`) v1 intrabar liquidation halt at the existing `_update_mtm_drawdown` seam.
- Static, versioned BTCUSDT USDT-M tiered MMR reference table (notional brackets → maintenance_rate + maintenance_amount) as config/data.
- Cross-margin liquidation-price formula, breach trigger vs bar.low (LONG) / bar.high (SHORT), forced synthetic close at liquidation price with normal taker exit fee, blocking further orders on that bar.
- Reconcile existing `liquidated` / `equity_floor_masked` / `mtm_liquidation_breach` flags as "real halt occurred" confirmations (not removed).
- New golden/determinism tests for liquidating scenarios; bit-exact preservation on non-liquidating runs.

### Out of Scope
- LEGACY engine (retiring; live/paper/testnet already use a real venue margin engine).
- Isolated-per-position margin (bigger architecture change; repo already models cross via one rolling equity pool).
- Compat lane (`TradeSimulator`) mirror → **fast-follow** (deferred; keeps parity gate green, see Risks).
- Mark-price series (none exists in backtest — last-price proxy documented).
- Feeding Nautilus's own native margin engine (re-plumbing sizing = large blast radius).

## Capabilities

### New Capabilities
- `backtest-liquidation-halt`: intrabar maintenance-margin breach detection, liquidation-price computation, forced-close synthesis, and post-halt order suppression in the Nautilus backtester.
- `margin-reference-data`: versioned BTCUSDT USDT-M tiered MMR table + accessor.

### Modified Capabilities
- `backtest-metrics-honesty` (if a spec exists; else fold into new): repurpose `liquidated`/`equity_floor_masked`/`mtm_liquidation_breach` from post-hoc relabeling to reconciliation with an upstream real halt.

## Approach

Bespoke margin check (NOT Nautilus's native engine). Reuse `yaml_signal_strategy.py:_update_mtm_drawdown` (native seam already computing worst-case intrabar unrealized equity from bar.low/high vs the open position, called in `on_bar` 5m). Steps: (1) resolve position notional → MMR tier from the static table; (2) compute cross-margin liquidation price; (3) if bar.low (LONG) / bar.high (SHORT) breaches it, synthesize a forced close at the liquidation price with normal taker fee BEFORE the SL/TP exit loop for that bar; (4) suppress subsequent orders that bar; (5) set `_native_current_equity` accordingly and reconcile the existing flags. Compat lane gets a mirrored per-bar low/high seam later (fast-follow).

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/signals/yaml_signal_strategy.py` (~:3648, :950) | Modified | Breach check + forced close at `_update_mtm_drawdown` seam |
| `backend_nautilus/backtest/config.py` | Modified | MMR/margin config fields, table reference |
| `backend_nautilus/backtest/` (new MMR data/module) | New | Versioned BTCUSDT USDT-M tier table + accessor |
| `backend_nautilus/backtest/metrics.py` (:100-177) | Modified | Reconcile flags with real halt |
| `backend_nautilus/backtest/simulator.py` | Deferred | Compat lane mirror (fast-follow) |
| `backend_nautilus/tests/` | New | Golden + determinism tests for halt path |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Determinism/parity regression | Med | Bar OHLC is sim data (no wall-clock); gate bit-exact non-liquidating runs; native-first keeps parity test (non-liquidating strategy) green |
| Wrong liquidation price (cross vs isolated; last vs mark proxy) | Med | Document as revisable defaults; unit-test formula vs Binance published examples; last-price approximation disclosed |
| MMR table drift (Binance updates tiers) | Med | Versioned table in config/data, dated source; not scattered literals |
| Native/compat divergence until fast-follow | Low | Compat is baseline/debug per CLAUDE.md; scope native-first, flag gap |
| Over-halting on noise bars | Low | Golden scenarios for boundary cases; formula matches venue |

**Revisable default decisions** (baked into approach, owner may change): (1) cross margin; (2) last-price trigger (bar.low/high) as mark proxy; (3) close at liquidation price with normal taker fee, no separate liquidation clearance fee; (4) static versioned MMR table; (5) native lane first, compat fast-follow; (6) existing flags become halt confirmations.

## Rollback Plan

Feature is additive behind the new margin config. Revert the seam edits in `yaml_signal_strategy.py`, config fields, and MMR module; metrics flags revert to prior post-hoc behavior. No data migration. Non-liquidating goldens must remain bit-exact, so a bad revert is caught by the determinism gate.

## Dependencies

- Binance published BTCUSDT USDT-M maintenance-margin tier schedule (static, versioned into repo).

## Success Criteria

- [ ] A wide-SL/high-leverage strategy that breaches maintenance margin intrabar is HALTED at the liquidation price, changing the downstream trade sequence (not just final numbers).
- [ ] Non-liquidating runs stay bit-exact vs pre-change (determinism/parity gates green).
- [ ] MMR table lives in versioned config/data, not scattered literals.
- [ ] Existing `liquidated`/`equity_floor_masked`/`mtm_liquidation_breach` flags reconcile with (confirm) the real halt.
- [ ] New golden + determinism tests cover the liquidating path.

## Task Breakdown (feeds spec/design/tasks)

1. MMR reference data: source, model, version, accessor + tests.
2. Liquidation-price formula (cross): unit tests vs Binance examples.
3. Native seam integration: breach check + forced close + order suppression.
4. Metrics reconciliation with existing flags.
5. Golden + determinism tests (liquidating + non-liquidating bit-exact).
6. Fast-follow (separate slice): compat `TradeSimulator` intrabar mirror + parity.
